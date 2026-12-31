"""BE-5 — ``DELETE /collections/{name}/documents/{doc_id}`` against the real app."""
from __future__ import annotations

import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import quote

import pytest

from archon_search.services.service_error import DOCUMENT_NOT_FOUND_DETAIL
from archon_search.store import SearchStore
from tests.integration.conftest import ingest_doc, make_real_app

pytestmark = pytest.mark.integration

_COLLECTION = "be5docs"
_LONG_TEXT = "alpha paragraph about lighthouses and harbours.\n\n" * 200
_UNKNOWN_DOC_ID = "0" * 64


@dataclass
class _World:
    client: Any
    key: str
    alpha: str
    beta: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.key}"}

    def delete(self, doc_id: str, collection: str = _COLLECTION, headers: dict[str, str] | None = None):
        url = f"/collections/{collection}/documents/{quote(doc_id, safe='')}"
        return self.client.delete(url, headers=self.headers if headers is None else headers)

    def listed(self) -> dict[str, int]:
        """``doc_id`` → chunk count, as the list answers."""
        response = self.client.get(f"/collections/{_COLLECTION}/documents", headers=self.headers)
        assert response.status_code == 200, response.text
        return {item["doc_id"]: item["chunk_count"] for item in response.json()["items"]}

    def searched(self) -> set[str]:
        response = self.client.post(
            "/search", json={"query": "lighthouses", "collection": _COLLECTION, "top_k": 50}, headers=self.headers
        )
        assert response.status_code == 200, response.text
        return {result["doc_id"] for result in response.json()["results"]}

    def counts(self) -> tuple[int, int]:
        response = self.client.get(f"/collections/{_COLLECTION}", headers=self.headers)
        assert response.status_code == 200, response.text
        body = response.json()
        return body["doc_count"], body["chunk_count"]


@pytest.fixture
def world(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_World]:
    """A real app where the non-admin key of ``ns-a`` owns two documents, ``alpha`` of several chunks."""
    key = secrets.token_hex(32)
    with make_real_app(tmp_path, monkeypatch, namespaces={key: "ns-a"}) as (client, _cfg, _admin):
        result = _World(client, key, "", "")
        ingest_doc(client, _COLLECTION, _LONG_TEXT, "/notes/alpha.md", api_key=key)
        [result.alpha] = result.listed()
        ingest_doc(client, _COLLECTION, "beta text about lighthouses", "/notes/beta.md", api_key=key)
        [result.beta] = result.listed().keys() - {result.alpha}
        yield result


def test_restDeleteDocument_removesAllChunks(world: _World) -> None:
    chunks = world.listed()
    assert chunks[world.alpha] > 1
    assert world.searched() == {world.alpha, world.beta}

    response = world.delete(world.alpha)

    assert (response.status_code, response.json()) == (200, {"deleted": chunks[world.alpha]})
    assert world.listed() == {world.beta: chunks[world.beta]}
    assert world.searched() == {world.beta}
    assert world.counts() == (1, chunks[world.beta])

    assert world.delete(world.beta).status_code == 200
    assert world.listed() == {}
    assert world.counts() == (0, 0)


def test_restDeleteDocument_refusals(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    before = world.listed()

    unknown_collection = world.delete(world.alpha, collection="nosuch")
    unknown_document = world.delete(_UNKNOWN_DOC_ID)
    unauthenticated = world.delete(world.alpha, headers={})

    assert (unknown_collection.status_code, unknown_collection.json()) == (
        404,
        {"detail": "Collection 'nosuch' not found"},
    )
    assert (unknown_document.status_code, unknown_document.json()) == (404, {"detail": DOCUMENT_NOT_FOUND_DETAIL})
    assert unauthenticated.status_code == 401
    assert world.listed() == before

    store_delete = AsyncMock()
    with monkeypatch.context() as patched:
        patched.setattr(SearchStore, "delete_document", store_delete)
        for malformed in ("abc", "A" * 64, "g" * 64, f"{world.alpha}\n"):
            response = world.delete(malformed)
            assert (response.status_code, response.json()) == (404, {"detail": DOCUMENT_NOT_FOUND_DETAIL}), repr(malformed)
    store_delete.assert_not_awaited()
    assert world.listed() == before


def test_restDeleteDocument_busyAndMetadataFailure(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    store = world.client.app.state.pipeline.store
    before = world.listed()
    with monkeypatch.context() as patched:
        patched.setattr("archon_search.constants.INGEST_LOCK_TIMEOUT_S", 0.05)
        patched.setattr("archon_search.store.INGEST_LOCK_TIMEOUT_S", 0.05)
        with world.client.portal.wrap_async_context_manager(store.locked_collection(_COLLECTION)):
            busy = world.delete(world.alpha)
    with monkeypatch.context() as patched:
        patched.setattr(SearchStore, "get_collection_meta", AsyncMock(side_effect=OSError("/private/meta.lance")))
        unreadable = world.delete(world.alpha)

    assert (busy.status_code, busy.json()) == (
        503,
        {"detail": "collection is busy with another write; retry later", "code": "store_busy"},
    )
    assert busy.headers["Retry-After"] == "1"
    assert unreadable.status_code == 503
    assert unreadable.json()["code"] == "metadata_store_error"
    assert "/private" not in unreadable.text
    assert world.listed() == before
