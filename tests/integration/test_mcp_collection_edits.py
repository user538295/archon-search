"""MCP ``update_collection`` and the description tools on a real app: they answer REST's detail after the write."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from archon_search.constants import DEFAULT_NAMESPACE, INGEST_LOCK_TIMEOUT_S
from archon_search.model_specs import EMBEDDER_SPECS
from archon_search.model_validation import (
    ModelValidationError,
    validate_embedding_model,
)
from archon_search.server.mcp import NO_AUTH_CONTEXT_DETAIL
from archon_search.store import StoreBusyError
from archon_search.types import JobStatus
from tests._fake_model_server import unreachable_port
from tests.integration.conftest import _await_startup_sync, make_real_app
from tests.integration.test_be26_mcp_description_fields import _description_toml
from tests.integration.test_collections_rest_list import (
    _OTHER_KEY,
    _auth,
    _folder,
    _store_row,
)
from tests.integration.test_mcp_roundtrip_t2 import (
    _extract_tool_text,
    _mcp_call_tool,
    _mcp_initialize,
)

pytestmark = pytest.mark.integration

_SET = "set_collection_description"
_CLEAR = "clear_collection_description"
_UPDATE = "update_collection"
_TEXT = "Hand written note about the planning documents."
_OTHER_MODEL = "other-model"


@contextmanager
def _app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **kwargs: Any
) -> Iterator[tuple[TestClient, Any, str]]:
    """A real app with MCP, ``[description]`` on (so a lifecycle exists) and one synced folder ``synced``."""
    synced = _folder(tmp_path, "synced")
    with unreachable_port() as port:
        toml = f'[collections]\ncollections = ["{synced}"]\n' + _description_toml(f"http://127.0.0.1:{port}")
        with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, toml_content=toml, **kwargs) as app:
            client, config, key = app
            _await_startup_sync(client.app)
            # No background description may write a row while a test compares rows or details.
            client.portal.call(client.app.state.description_lifecycle.drain)
            monkeypatch.setattr("archon_search.services.collections_service.validate_embedding_model", AsyncMock(return_value=384))
            yield client, config, key


def _call(client: TestClient, key: str, session: str, tool: str, **arguments: str) -> dict[str, Any]:
    return _extract_tool_text(_mcp_call_tool(client, key, session, tool, arguments), tool)


def _get(client: TestClient, key: str, name: str) -> dict[str, Any]:
    response = client.get(f"/collections/{name}", headers=_auth(key))
    assert response.status_code == 200, response.text
    return response.json()


def _overlay_pending(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client.app.state.description_lifecycle, "overlay_status", lambda name, stored: "pending")


def test_mcpUpdate_equalsFollowingGet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _app(tmp_path, monkeypatch) as (client, config, key):
        config.collections = [*config.collections, _folder(tmp_path, "empty")]
        _store_row(client, "empty")
        session = _mcp_initialize(client, key)
        _overlay_pending(client, monkeypatch)
        current = _get(client, key, "synced")["active_embedding_model"]

        steps = [
            ("synced", current, current, None),  # no change
            ("empty", _OTHER_MODEL, _OTHER_MODEL, None),  # no chunks: immediate switch
            ("synced", _OTHER_MODEL, current, _OTHER_MODEL),  # pending reindex
            ("synced", current, current, None),  # revert
        ]
        for name, requested, active, pending in steps:
            answer = _call(client, key, session, _UPDATE, collection_name=name, embedding_model=requested)
            assert answer == _get(client, key, name), (name, requested)
            assert (answer["active_embedding_model"], answer["pending_embedding_model"]) == (active, pending)
            assert answer["needs_reindex"] is (pending is not None)
            assert answer["description_status"] == "pending"


def test_mcpSetClear_reportStoredStatus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _app(tmp_path, monkeypatch) as (client, _config, key):
        _store_row(client, "stored")
        session = _mcp_initialize(client, key)

        def without_timestamp(detail: dict[str, Any]) -> dict[str, Any]:
            return {field: value for field, value in detail.items() if field != "last_described"}

        for in_flight in (False, True):
            if in_flight:
                _overlay_pending(client, monkeypatch)
            url = "/collections/stored/description"

            mcp_set = _call(client, key, session, _SET, collection_name="stored", description=_TEXT)
            following = _get(client, key, "stored")
            rest_set = client.put(url, json={"description": _TEXT}, headers=_auth(key)).json()
            assert (mcp_set["description_source"], mcp_set["description_status"]) == ("manual", rest_set["description_status"])
            assert without_timestamp(mcp_set) == without_timestamp(rest_set)
            if not in_flight:
                assert mcp_set == following

            mcp_clear = _call(client, key, session, _CLEAR, collection_name="stored")
            following = _get(client, key, "stored")
            rest_clear = client.delete(url, headers=_auth(key)).json()
            assert (mcp_clear["description"], mcp_clear["description_status"]) == ("", None)
            assert without_timestamp(mcp_clear) == without_timestamp(rest_clear)
            if in_flight:
                assert following["description_status"] == "pending"
            else:
                assert mcp_clear == following


def test_mcpEdits_unidentifiedCall_nothingRead(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _app(tmp_path, monkeypatch) as (client, _config, key):
        session = _mcp_initialize(client, key)
        reads = AsyncMock(return_value=None)
        for method in ("get_collection_meta", "get_all_collections_meta", "count_chunks"):
            monkeypatch.setattr(client.app.state.search_store, method, reads)

        def no_request() -> None:
            raise RuntimeError("no request")

        monkeypatch.setattr("archon_search.server.mcp.get_http_request", no_request)

        for tool, arguments in (
            (_UPDATE, {"collection_name": "synced", "embedding_model": _OTHER_MODEL}),
            (_SET, {"collection_name": "synced", "description": _TEXT}),
            (_CLEAR, {"collection_name": "synced"}),
        ):
            result = _mcp_call_tool(client, key, session, tool, arguments)["result"]
            assert result["isError"], tool
            assert NO_AUTH_CONTEXT_DETAIL in result["content"][0]["text"]
        reads.assert_not_awaited()


def test_mcpEdits_refusalsUnchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _app(tmp_path, monkeypatch, namespaces={_OTHER_KEY: "team"}) as (client, config, key):
        config.collections = [*config.collections, _folder(tmp_path, "configured")]
        _store_row(client, "unlisted")
        session = _mcp_initialize(client, key)
        other_session = _mcp_initialize(client, _OTHER_KEY)
        store = client.app.state.search_store

        def rows() -> Any:
            return client.portal.call(store.get_all_collections_meta)

        before = rows()

        def not_found(name: str) -> dict[str, str]:
            return {"error": f"Collection '{name}' not found", "code": "not_found"}

        def update(name: str, api_key: str = key, api_session: str = session) -> dict[str, Any]:
            return _call(client, api_key, api_session, _UPDATE, collection_name=name, embedding_model=_OTHER_MODEL)

        assert update("unknown") == not_found("unknown")
        # stored but not in the config: visible, with nothing for a reindex to read
        assert update("unlisted") == {
            "error": "collection has no source folder, so a reindex has nothing to read; "
            "the embedding model cannot be changed",
            "code": "validation_error",
        }
        assert update("synced", _OTHER_KEY, other_session) == not_found("synced")
        for name in ("unknown", "configured"):
            assert _call(client, key, session, _SET, collection_name=name, description=_TEXT) == not_found(name)
            assert _call(client, key, session, _CLEAR, collection_name=name) == not_found(name)
        assert _call(client, _OTHER_KEY, other_session, _CLEAR, collection_name="synced") == not_found("synced")

        invalid = _call(client, key, session, _SET, collection_name="synced", description="two\nlines")
        assert invalid["code"] == "validation_error"

        with monkeypatch.context() as patched:
            patched.setattr(
                "archon_search.services.collections_service.validate_embedding_model",
                AsyncMock(side_effect=ModelValidationError("unknown model")),
            )
            assert update("synced") == {
                "error": f"unsupported model {_OTHER_MODEL!r}; supported: {', '.join(sorted(EMBEDDER_SPECS))}",
                "code": "validation_error",
            }

        with monkeypatch.context() as patched:
            patched.setattr(store, "get_stored_vector_dimension", AsyncMock(return_value=768))
            assert update("synced") == {
                "error": f"dimension mismatch: stored vectors have dimension 768, but model {_OTHER_MODEL!r} "
                "produces dimension 384",
                "code": "validation_error",
            }

        assert rows() == before

        jobs = client.app.state.job_store
        row = client.portal.call(store.get_collection_meta, "synced", DEFAULT_NAMESPACE)
        job = jobs.create_reindex("synced")
        jobs.update(job.job_id, status=JobStatus.RUNNING)
        row.reindex_job_id = job.job_id
        client.portal.call(store.update_collection_meta, row)
        before = rows()
        assert update("synced") == {
            "error": "reindex in progress; wait for job to complete before changing embedding model",
            "code": "conflict",
        }

        busy = {"error": "collection is busy with another write; retry later", "code": "store_busy"}
        with monkeypatch.context() as patched:
            patched.setattr(store, "get_collection_meta", AsyncMock(return_value=row))

            class _Busy:
                async def __aenter__(self) -> None:
                    raise StoreBusyError(timeout_s=INGEST_LOCK_TIMEOUT_S)

                async def __aexit__(self, *exc: object) -> None:
                    return None

            patched.setattr(store, "locked_collection_meta", lambda *args, **kwargs: _Busy())
            assert update("synced") == busy

        assert rows() == before


def test_mcpEdits_countFailureAfterWrite_succeed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _app(tmp_path, monkeypatch) as (client, _config, key):
        session = _mcp_initialize(client, key)
        store = client.app.state.search_store
        assert _get(client, key, "synced")["chunk_count"] > 0
        for method in ("count_chunks", "count_documents", "get_acl_stats"):
            monkeypatch.setattr(store, method, AsyncMock(side_effect=OSError("count failed")))

        for tool, arguments in (
            (_SET, {"description": _TEXT}),
            (_CLEAR, {}),
            (_UPDATE, {"embedding_model": _get(client, key, "synced")["active_embedding_model"]}),
        ):
            answer = _call(client, key, session, tool, collection_name="synced", **arguments)
            assert "error" not in answer, (tool, answer)
            assert (answer["doc_count"], answer["chunk_count"]) == (0, 0), tool
            assert (answer["acl_protected_count"], answer["acl_open_count"]) == (0, 0), tool


def test_mcpUpdate_matchesRest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _app(tmp_path, monkeypatch) as (client, _config, key):
        # The real check, so both interfaces meet the registry's sizes and unknown names.
        monkeypatch.setattr(
            "archon_search.services.collections_service.validate_embedding_model", validate_embedding_model
        )
        _store_row(client, "unlisted")
        session = _mcp_initialize(client, key)
        store = client.app.state.search_store

        def rows() -> Any:
            return client.portal.call(store.get_all_collections_meta)

        def patch_detail(name: str, body: dict[str, Any], status: int) -> str:
            response = client.patch(f"/collections/{name}", json=body, headers=_auth(key))
            assert response.status_code == status, response.text
            return response.json()["detail"]

        def update(name: str, **arguments: Any) -> dict[str, Any]:
            return _call(client, key, session, _UPDATE, collection_name=name, **arguments)

        before = rows()
        same_size = "sentence-transformers/all-MiniLM-L6-v2"
        for name, model, status, code in (
            ("unknown", same_size, 404, "not_found"),
            ("synced", "no-such-model", 422, "validation_error"),
            ("synced", "BAAI/bge-base-en-v1.5", 422, "validation_error"),
            ("unlisted", same_size, 422, "validation_error"),
        ):
            detail = patch_detail(name, {"embedding_model": model}, status)
            assert update(name, embedding_model=model) == {"error": detail, "code": code}, (name, model)

        # neither setting
        for arguments in ({}, {"embedding_model": None}):
            assert update("synced", **arguments) == _get(client, key, "synced")
        assert rows() == before

        answer = update("synced", embedding_model=same_size, default_ttl_seconds=3600)
        assert answer == _get(client, key, "synced")
        assert (answer["pending_embedding_model"], answer["default_ttl_seconds"]) == (same_size, 3600)
        removed = update("synced", default_ttl_seconds=None)
        assert removed == _get(client, key, "synced")
        assert (removed["pending_embedding_model"], removed["default_ttl_seconds"]) == (same_size, None)

        reads = AsyncMock(return_value=None)
        for method in ("get_collection_meta", "get_all_collections_meta", "count_chunks"):
            monkeypatch.setattr(store, method, reads)

        def no_request() -> None:
            raise RuntimeError("no request")

        monkeypatch.setattr("archon_search.server.mcp.get_http_request", no_request)
        result = _mcp_call_tool(client, key, session, _UPDATE, {"collection_name": "synced"})["result"]
        assert result["isError"] and NO_AUTH_CONTEXT_DETAIL in result["content"][0]["text"], result
        reads.assert_not_awaited()
