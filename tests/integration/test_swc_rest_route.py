"""``POST /search-with-context`` on the real app: real store, real pipeline, a multi-chunk document (BE-9).

Run with:
    uv run pytest tests/integration/test_swc_rest_route.py --no-cov
"""
from __future__ import annotations

import secrets
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from archon_search.embedder_cache import EMBEDDER_NOT_READY_CODE, EmbedderNotReadyError
from archon_search.pipeline import (
    METADATA_STORE_UNAVAILABLE_CODE,
    METADATA_STORE_UNAVAILABLE_DETAIL,
)
from archon_search.server.schemas import ErrorDetail
from archon_search.services.service_error import RETRY_AFTER_SECONDS
from tests.integration.conftest import ingest_file_via_path, make_real_app

pytestmark = pytest.mark.integration

_COLLECTION = "swc-rest-docs"
_ROUTE = "/search-with-context"
_PARAGRAPHS = 12
_WORDS_PER_PARAGRAPH = 450
_QUERY = "keyword0 keyword5 keyword9"
_TOP_K = 3
_WIDE_WINDOW = 2
_PLAIN_500_BODY = "Internal Server Error"
_BAD_DATE = "not-a-date"
_FIRST_NAMESPACE = "ns-first"
_FIRST_COLLECTION = "swc-first"
_SECOND_COLLECTION = "swc-second"
_SECOND_NAMESPACE = "ns-second"


def _document(path: Path, marker: str = "keyword") -> Path:
    paragraphs = [
        " ".join(f"{marker}{index} word{n}" for n in range(_WORDS_PER_PARAGRAPH // 2)) for index in range(_PARAGRAPHS)
    ]
    path.write_text("\n\n".join(paragraphs), encoding="utf-8")
    return path


def _ingest(
    client: TestClient,
    api_key: str,
    tmp_path: Path,
    *,
    name: str = "doc.txt",
    marker: str = "keyword",
    collection: str = _COLLECTION,
) -> None:
    ingest_file_via_path(client, collection, str(_document(tmp_path / name, marker)), api_key=api_key)


def _auth(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def _swc(client: TestClient, api_key: str, **body: Any) -> Any:
    return client.post(_ROUTE, json={"collection": _COLLECTION, "query": _QUERY, **body}, headers=_auth(api_key))


def _chunks_of(response: Any) -> list[dict[str, Any]]:
    return [
        chunk
        for item in response.json()["results"]
        for chunk in (item["result"], *item["context_before"], *item["context_after"])
    ]


def _chunk_index(chunk: dict[str, Any]) -> int:
    return int(chunk["chunk_id"].split("-")[-1])


def test_swc_rest_returns_the_same_hits_as_search_and_neighbours_for_the_same_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S1, S2: the hits (order, ids, derived fields) equal ``POST /search``'s; only the neighbours are added."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)

        plain = client.post(
            "/search", json={"collection": _COLLECTION, "query": _QUERY, "top_k": _TOP_K}, headers=_auth(api_key)
        )
        with_context = _swc(client, api_key, top_k=_TOP_K, context_window=_WIDE_WINDOW)

        assert plain.status_code == 200, plain.text
        assert with_context.status_code == 200, with_context.text
        body = with_context.json()
        assert [item["result"] for item in body["results"]] == plain.json()["results"]
        shared = body.keys() & plain.json().keys() - {"results"}
        assert shared >= {"acl_filtered", "embedding_model", "hyde_applied", "rag_fusion_applied", "applied_filters"}
        assert {key: body[key] for key in shared} == {key: plain.json()[key] for key in shared}
        assert any(item["context_before"] or item["context_after"] for item in body["results"])
        for item in body["results"]:
            centre = _chunk_index(item["result"])
            assert all(chunk["doc_id"] == item["result"]["doc_id"] for chunk in (*item["context_before"], *item["context_after"]))
            assert len(item["context_before"]) <= _WIDE_WINDOW and len(item["context_after"]) <= _WIDE_WINDOW
            assert all(_chunk_index(chunk) < centre for chunk in item["context_before"])
            assert all(_chunk_index(chunk) > centre for chunk in item["context_after"])


def test_swc_rest_default_window_is_one_and_acl_gate_appears_only_with_acl_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S4, S11: an omitted window is 1 chunk each side; ``acl_gate`` is null unless ``acl_context`` is on."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)

        default = _swc(client, api_key, top_k=_TOP_K)
        gated = _swc(client, api_key, top_k=_TOP_K, acl_context=True)

        assert default.status_code == 200 and gated.status_code == 200
        assert any(item["context_before"] or item["context_after"] for item in default.json()["results"])
        for item in default.json()["results"]:
            assert len(item["context_before"]) <= 1 and len(item["context_after"]) <= 1
            assert item["result"]["acl_gate"] is None
            assert all("acl_gate" not in chunk for chunk in (*item["context_before"], *item["context_after"]))
        gated_results = gated.json()["results"]
        assert gated_results
        for item in gated_results:
            assert isinstance(item["result"]["acl_gate"], dict)
            assert item["result"]["acl_gate"]["source"]


def test_swc_rest_callers_in_two_namespaces_see_only_their_own_hits_and_neighbours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S32: each caller sees only the hits and neighbours of its own namespace's collection; the other's is a 404.

    One collection name cannot exist in two namespaces (ingest refuses it), so the isolation shown is: own documents only
    in hits and neighbours, and the other namespace's collection is not found."""
    first_key, second_key = secrets.token_hex(32), secrets.token_hex(32)
    namespaces = {first_key: _FIRST_NAMESPACE, second_key: _SECOND_NAMESPACE}
    with make_real_app(tmp_path, monkeypatch, namespaces=namespaces) as (client, _cfg, _default_key):
        _ingest(client, first_key, tmp_path, name="first.txt", marker="alpha", collection=_FIRST_COLLECTION)
        _ingest(client, second_key, tmp_path, name="second.txt", marker="omega", collection=_SECOND_COLLECTION)

        for key, collection, own, other_collection in (
            (first_key, _FIRST_COLLECTION, "alpha", _SECOND_COLLECTION),
            (second_key, _SECOND_COLLECTION, "omega", _FIRST_COLLECTION),
        ):
            own_hits = _swc(client, key, collection=collection, query=f"{own}0 {own}5", context_window=_WIDE_WINDOW)
            foreign = _swc(client, key, collection=other_collection, query=f"{own}0 {own}5")

            assert own_hits.status_code == 200, own_hits.text
            chunks = _chunks_of(own_hits)
            assert chunks
            assert all(own in chunk["text"] for chunk in chunks)
            assert foreign.status_code == 404


def test_swc_rest_missing_or_invalid_key_is_the_generic_401_and_a_malformed_body_is_the_422_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S34: the same 401 body ``POST /search`` sends, and the framework's 422 list for a malformed body."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        body = {"collection": _COLLECTION, "query": _QUERY}
        reference = client.post("/search", json=body)

        missing = client.post(_ROUTE, json=body)
        invalid = client.post(_ROUTE, json=body, headers=_auth("0" * 64))
        malformed = client.post(_ROUTE, json={"collection": _COLLECTION}, headers=_auth(api_key))

        assert reference.status_code == 401
        for rejected in (missing, invalid):
            assert (rejected.status_code, rejected.text) == (401, reference.text)
        assert malformed.status_code == 422
        assert isinstance(malformed.json()["detail"], list)
        assert all({"loc", "msg", "type"} <= item.keys() for item in malformed.json()["detail"])


def _declared_models(client: TestClient, api_key: str, status: int) -> list[str]:
    spec = client.get("/openapi.json", headers=_auth(api_key)).json()
    content = spec["paths"][_ROUTE]["post"]["responses"][str(status)]["content"]["application/json"]["schema"]
    return [member["$ref"].rsplit("/", 1)[1] for member in content.get("anyOf", [content])]


def test_swc_rest_error_bodies_match_the_openapi_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S25, S28, S46: store failure, a stub cache that is not ready, a plain 500 and a per-hit store ``ValueError``."""
    with make_real_app(tmp_path, monkeypatch, raise_server_exceptions=False) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)
        state = client.app.state
        real_meta, real_cache = state.pipeline.get_collection_meta, state.embedder_cache
        real_fetch = state.pipeline.store.fetch_adjacent_chunks

        state.pipeline.get_collection_meta = AsyncMock(side_effect=RuntimeError("lancedb is down"))
        store_failure = _swc(client, api_key)
        state.pipeline.get_collection_meta = real_meta

        cache = MagicMock()
        cache.get_or_load = AsyncMock(side_effect=EmbedderNotReadyError("still loading"))
        state.embedder_cache = cache
        not_ready = _swc(client, api_key)
        state.embedder_cache = real_cache

        state.pipeline.search_with_context = AsyncMock(side_effect=RuntimeError("/srv/store: boom"))
        unexpected = _swc(client, api_key)
        del state.pipeline.search_with_context

        state.pipeline.store.fetch_adjacent_chunks = AsyncMock(side_effect=ValueError("corrupt row"))
        corrupt_row = _swc(client, api_key, top_k=1)
        state.pipeline.store.fetch_adjacent_chunks = real_fetch

        assert store_failure.status_code == 503
        assert store_failure.json() == {"detail": METADATA_STORE_UNAVAILABLE_DETAIL, "code": METADATA_STORE_UNAVAILABLE_CODE}
        assert ErrorDetail.__name__ in _declared_models(client, api_key, 503)
        assert not_ready.status_code == 503
        assert not_ready.headers["Retry-After"] == str(RETRY_AFTER_SECONDS)
        assert not_ready.json()["code"] == EMBEDDER_NOT_READY_CODE
        ErrorDetail.model_validate(not_ready.json())
        for failure in (unexpected, corrupt_row):
            assert failure.status_code == 500
            assert failure.text == _PLAIN_500_BODY
            assert "boom" not in failure.text and "corrupt" not in failure.text
            assert failure.headers["content-type"].startswith("text/plain")


def test_swc_rest_invalid_filters_are_a_422_and_applied_filters_echo_the_parsed_filters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S30: a bad date in the filters (alone, or beside a valid filter) is the framework 422 ``/search`` gives; ``applied_filters`` is null without filters."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        _ingest(client, api_key, tmp_path)

        flat = _swc(client, api_key, filters={"indexed_after": _BAD_DATE})
        nested = _swc(client, api_key, filters={"indexed_before": _BAD_DATE, "file_type": "txt"})
        reference = client.post(
            "/search",
            json={"collection": _COLLECTION, "query": _QUERY, "filters": {"indexed_after": _BAD_DATE}},
            headers=_auth(api_key),
        )
        filtered = _swc(client, api_key, filters={"file_type": ".TXT", "indexed_after": "2020-01-02"}, top_k=1)
        unfiltered = _swc(client, api_key, top_k=1)

        for rejected in (flat, nested):
            assert rejected.status_code == 422
            assert isinstance(rejected.json()["detail"], list)
        assert flat.json() == reference.json()
        assert filtered.status_code == 200, filtered.text
        assert filtered.json()["applied_filters"]["file_type"] == "txt"
        assert filtered.json()["applied_filters"]["indexed_after"].startswith("2020-01-02")
        assert unfiltered.json()["applied_filters"] is None
