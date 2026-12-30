"""MCP ``get_collection_meta`` on a real app: REST's detail and coded errors."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from archon_search.server.mcp import NO_AUTH_CONTEXT_DETAIL
from tests._fake_model_server import unreachable_port
from tests.integration.conftest import (
    _await_startup_sync,
    ingest_doc,
    make_real_app,
    mcp_headers,
)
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

_SETTLE_SECONDS = 30.0
_POLL_SECONDS = 0.02


def _detail(client: TestClient, key: str, session: str, name: str) -> dict[str, Any]:
    result = _mcp_call_tool(client, key, session, "get_collection_meta", {"name": name})
    return _extract_tool_text(result, "get_collection_meta")


def test_getCollectionsMeta_unknownTool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _config, key):
        session = _mcp_initialize(client, key)
        listed = client.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers=mcp_headers(key, session),
        )
        payload = json.loads([line[5:] for line in listed.text.split("\n") if line.startswith("data:")][-1])
        names = {tool["name"] for tool in payload["result"]["tools"]}
        assert "get_collection_meta" in names
        assert "get_collections_meta" not in names

        called = _mcp_call_tool(client, key, session, "get_collections_meta", {})["result"]
        assert called["isError"] is True
        assert "Unknown tool" in called["content"][0]["text"], called


def test_mcpDetail_equalsRestBody(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    synced = _folder(tmp_path, "synced")
    with unreachable_port() as port:
        toml = f'[collections]\ncollections = ["{synced}"]\n' + _description_toml(f"http://127.0.0.1:{port}")
        with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, toml_content=toml) as (client, config, key):
            _await_startup_sync(client.app)
            ingest_doc(client, "direct", "Some document text about retrieval.", "/virtual/direct.txt", api_key=key)
            _store_row(client, "waiting", description="Old.", description_source="generated", description_status="ok")
            _store_row(client, "broken", description_status="ok")
            config.collections = [*config.collections, _folder(tmp_path, "configured")]
            lifecycle = client.app.state.description_lifecycle
            deadline = time.monotonic() + _SETTLE_SECONDS
            while lifecycle.is_pending("synced") or lifecycle.is_pending("direct"):
                assert time.monotonic() < deadline, "the ingest-triggered generations did not settle"
                time.sleep(_POLL_SECONDS)
            overlaid = {"waiting": "pending", "broken": "failed"}
            monkeypatch.setattr(lifecycle, "overlay_status", lambda name, stored: overlaid.get(name, stored))
            session = _mcp_initialize(client, key)

            details = {}
            for name in ("synced", "configured", "direct", "waiting", "broken"):
                rest = client.get(f"/collections/{name}", headers=_auth(key))
                assert rest.status_code == 200, rest.text
                details[name] = _detail(client, key, session, name)
                assert details[name] == rest.json(), name
                assert len(details[name]) == 21

            assert (details["synced"]["path"], details["synced"]["doc_count"]) == (synced, 1)
            assert details["direct"]["path"] == ""
            assert details["configured"]["searchable"] is False
            assert details["waiting"]["description_status"] == "pending"
            assert details["broken"]["description_status"] == "failed"


def test_mcpDetail_codedErrors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, namespaces={_OTHER_KEY: "team"}) as (client, config, key):
        _await_startup_sync(client.app)
        _store_row(client, "stored")
        config.collections = [_folder(tmp_path, "configured")]
        session = _mcp_initialize(client, key)
        other_session = _mcp_initialize(client, _OTHER_KEY)

        refused = [("unknown", key, session), ("_hidden", key, session), ("m" * 65, key, session)]
        refused += [(name, _OTHER_KEY, other_session) for name in ("stored", "configured")]
        for name, api_key, api_session in refused:
            assert _detail(client, api_key, api_session, name) == {
                "error": f"Collection '{name}' not found",
                "code": "not_found",
            }

        monkeypatch.setattr(
            client.app.state.search_store, "get_collection_meta", AsyncMock(side_effect=OSError("/secret/path"))
        )
        assert _detail(client, key, session, "stored") == {
            "error": "service unavailable: metadata store could not be reached",
            "code": "metadata_store_error",
        }


def test_mcpDetail_invalidNamedConfiguredFolder_returned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    long_name = "n" * 65
    over_long, hand_named = _folder(tmp_path, long_name), _folder(tmp_path, "hand")
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, config, key):
        _await_startup_sync(client.app)
        (Path(config.db_path) / "folder_names.json").write_text(json.dumps({hand_named: "_bad"}))
        config.collections = [over_long, hand_named]
        session = _mcp_initialize(client, key)

        for name, path in ((long_name, over_long), ("_bad", hand_named)):
            detail = _detail(client, key, session, name)
            assert (detail.get("name"), detail.get("path"), detail.get("searchable")) == (name, path, False), detail


def test_mcpDetail_unidentifiedCall_nothingRead(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _config, key):
        _await_startup_sync(client.app)
        session = _mcp_initialize(client, key)
        store = client.app.state.search_store
        reads = AsyncMock(return_value=None)
        monkeypatch.setattr(store, "get_collection_meta", reads)
        monkeypatch.setattr(store, "get_all_collections_meta", reads)
        monkeypatch.setattr(
            "archon_search.server.mcp.get_http_request", lambda: (_ for _ in ()).throw(RuntimeError("no request"))
        )

        result = _mcp_call_tool(client, key, session, "get_collection_meta", {"name": "docs"})["result"]

        assert result["isError"]
        assert NO_AUTH_CONTEXT_DETAIL in result["content"][0]["text"]
        reads.assert_not_awaited()
