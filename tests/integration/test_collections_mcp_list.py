"""MCP ``list_collections`` answers the entries of REST ``GET /collections/``, from the same service."""
from __future__ import annotations

import importlib
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from archon_search.collection_meta import CollectionMeta
from archon_search.progress import CollectionProgress, IndexingState, IndexingStatus
from tests._fake_model_server import unreachable_port
from tests.integration.conftest import _await_startup_sync, ingest_doc, make_real_app
from tests.integration.test_mcp_roundtrip_t2 import (
    _extract_tool_text,
    _mcp_call_tool,
    _mcp_headers,
    _mcp_initialize,
)

pytestmark = pytest.mark.integration

_SETTLE_SECONDS = 30.0


def _call_list(client: TestClient, key: str, session: str) -> Any:
    return _extract_tool_text(_mcp_call_tool(client, key, session, "list_collections", {}), "list_collections")


def _store_row(client: TestClient, name: str, **fields: Any) -> None:
    meta = CollectionMeta(name=name, namespace="default", **fields)
    client.portal.call(client.app.state.search_store.update_collection_meta, meta)


def test_mcpList_equalsRestBody(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "corpora" / "zeta"
    folder.mkdir(parents=True)
    described = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

    with unreachable_port() as port:
        toml = (
            '[description]\nenabled = true\nprovider = "ollama"\nmodel = "description-model"\n'
            f'ollama_base_url = "http://127.0.0.1:{port}"\nollama_context_tokens = 8192\n'
        )
        with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, toml_content=toml) as (client, config, key):
            _await_startup_sync(client.app)
            ingest_doc(client, "mid", "Some text about retrieval.", "/virtual/mid.txt", api_key=key)
            _store_row(client, "absent")
            _store_row(
                client,
                "broken",
                description="Older text.",
                description_source="generated",
                description_status="failed",
                last_described=described,
            )
            _store_row(client, "waiting", description_source="generated")
            config.collections = [str(folder.resolve())]
            client.app.state.state_store.write(
                IndexingState(collections={"absent": CollectionProgress(status=IndexingStatus.FAILED)})
            )
            lifecycle = client.app.state.description_lifecycle
            # The ingest asked for a description of "mid"; a run that ends between the two reads would change its status.
            deadline = time.monotonic() + _SETTLE_SECONDS
            while lifecycle.is_pending("mid"):
                assert time.monotonic() < deadline, "the ingest-triggered generation did not settle"
                time.sleep(0.02)
            monkeypatch.setattr(lifecycle, "is_pending", lambda collection: collection == "waiting")
            session = _mcp_initialize(client, key)

            rest = client.get("/collections/", headers={"Authorization": f"Bearer {key}"})
            assert rest.status_code == 200, rest.text
            listed = _call_list(client, key, session)

            assert listed == rest.json()
            assert [list(entry) for entry in listed] == [list(entry) for entry in rest.json()]
            by_name = {entry["name"]: entry for entry in listed}
            assert list(by_name) == ["absent", "broken", "mid", "waiting", "zeta"]
            assert (by_name["absent"]["description"], by_name["absent"]["status"]) == ("", "failed")
            assert by_name["broken"]["description_status"] == "failed"
            assert by_name["broken"]["last_described"] == "2026-01-02T03:04:05+00:00"
            assert by_name["waiting"]["description_status"] == "pending"
            assert by_name["mid"]["last_indexed"].endswith("+00:00")
            assert (by_name["zeta"]["searchable"], by_name["zeta"]["path"]) == (False, str(folder.resolve()))


def test_mcpList_metadataFailure_codedError(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _config, key):
        _await_startup_sync(client.app)
        session = _mcp_initialize(client, key)

        async def fail() -> None:
            raise OSError("/secret/store/path is unreadable")

        monkeypatch.setattr(client.app.state.search_store, "get_all_collections_meta", fail)

        assert _call_list(client, key, session) == {
            "error": "service unavailable: metadata store could not be reached",
            "code": "metadata_store_error",
        }


def test_mcpList_invalidResponse_fixedText(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _config, key):
        _await_startup_sync(client.app)
        _store_row(client, "alpha")
        session = _mcp_initialize(client, key)

        def fail(record: Any) -> None:
            raise ValidationError.from_exception_data(
                "CollectionSummary", [{"type": "missing", "loc": ("name",), "input": "/secret/store/path"}]
            )

        monkeypatch.setattr(
            importlib.import_module("archon_search.server.mcp"), "render_collection_summary", fail
        )

        assert _call_list(client, key, session) == {
            "error": "list_collections response failed schema validation",
            "code": "schema_validation_error",
        }


def test_mcpList_unidentifiedCall_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _config, key):
        _await_startup_sync(client.app)
        _store_row(client, "alpha")
        session = _mcp_initialize(client, key)
        headers = _mcp_headers(key, session)
        del headers["Authorization"]

        response = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_collections"}},
            headers=headers,
        )

        assert response.status_code == 401, response.text
        assert "alpha" not in response.text
