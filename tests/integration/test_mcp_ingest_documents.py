"""BE-3 — MCP ``ingest_documents`` against the real app: per-document results, refusals, the shared ingest slot and a
client that goes away."""
from __future__ import annotations

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from archon_search.embedder_cache import EmbedderNotReadyError
from archon_search.pipeline import SearchPipeline
from archon_search.server import mcp_disconnect
from tests.integration._collection_helpers import make_folder, persisting
from tests.integration.conftest import (
    make_real_app,
    mcp_headers,
    mcp_initialize,
    mcp_tool_call,
    serve_real_app,
    wait_for_job_done,
)

pytestmark = pytest.mark.integration

_DEADLINE_SECONDS = 30.0
_POLL_SECONDS = 0.01
#: The protocol revision whose requests carry no session: the MCP library itself cancels them on a disconnect.
_SESSIONLESS_PROTOCOL = "2026-07-28"
#: ``expires_at`` may be stored with whole seconds.
_CLOCK_SLACK = timedelta(seconds=1)
_ONE_SLOT = "[ingest]\nmax_concurrent_tasks = 1\n"


def _stored(client: Any, table_name: str) -> list[dict[str, Any]]:
    async def rows() -> list[dict[str, Any]]:
        store = client.app.state.search_store
        if table_name not in await store.table_names():
            return []
        table = await store._require_connected().open_table(table_name)
        return await table.query().to_list()

    return client.portal.call(rows)


def _documents(tmp_path: Path, *texts: str) -> list[dict[str, str]]:
    return [{"text": text, "source_path": str(tmp_path / "absent" / f"{i}.md")} for i, text in enumerate(texts)]


def _rpc(client: Any, key: str, session: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
    response = client.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 5, "method": method, "params": params}, headers=mcp_headers(key, session)
    )
    data = [line[5:] for line in response.text.split("\n") if line.startswith("data:")]
    return json.loads(data[-1])["result"]


def _hold_first_write(monkeypatch: pytest.MonkeyPatch) -> tuple[threading.Event, threading.Event]:
    """Stop the first pipeline write of documents until the second event is set."""
    entered, release = threading.Event(), threading.Event()
    write = SearchPipeline.ingest_documents

    async def held_write(self: SearchPipeline, *args: Any, **kwargs: Any) -> Any:
        if not entered.is_set():
            entered.set()
            while not release.is_set():
                await asyncio.sleep(_POLL_SECONDS)
        return await write(self, *args, **kwargs)

    monkeypatch.setattr(SearchPipeline, "ingest_documents", held_write)
    return entered, release


def test_mcpDocuments_resultPerDocument_inListOrder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    documents = _documents(tmp_path, "first text", "   ", "third text")
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _, key):
        session = mcp_initialize(client, key)

        results = mcp_tool_call(
            client, key, session, "ingest_documents", {"collection": "docs", "documents": documents}
        )

        assert [r["source_path"] for r in results] == [d["source_path"] for d in documents]
        assert [r["status"] for r in results] == ["ok", "error", "ok"]
        assert results[1]["error"] == "no text to index"
        assert not (tmp_path / "absent").exists()
        rows = _stored(client, "docs")
        assert sorted((row["text"], row["ingested_by"]) for row in rows) == [
            ("first text", "mcp"),
            ("third text", "mcp"),
        ]

        [tool] = [t for t in _rpc(client, key, session, "tools/list", {})["tools"] if t["name"] == "ingest_documents"]
        assert set(tool["inputSchema"]["required"]) == {"collection", "documents"}
        assert tool["annotations"] == {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
            "openWorldHint": False,
        }


def test_mcpDocuments_missingCollectionAndEmptyList_writeNothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _, key):
        session = mcp_initialize(client, key)
        before = client.portal.call(client.app.state.search_store.table_names)

        refused = _rpc(
            client, key, session, "tools/call",
            {"name": "ingest_documents", "arguments": {"documents": _documents(tmp_path, "some text")}},
        )
        empty = mcp_tool_call(client, key, session, "ingest_documents", {"collection": "docs", "documents": []})

        assert refused["isError"] is True
        assert "collection" in refused["content"][0]["text"]
        assert empty == {"error": "documents must not be empty", "code": "validation_error"}
        assert client.portal.call(client.app.state.search_store.table_names) == before


def test_mcpDocuments_slotSharedWithRestAndAdd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = make_folder(tmp_path, "folder")
    loose = tmp_path / "loose.txt"
    loose.write_text("loose text\n")
    documents = _documents(tmp_path, "prepared text")
    with make_real_app(tmp_path, monkeypatch, toml_content=_ONE_SLOT, mcp_enabled=True) as (client, _, key):
        persisting(client, tmp_path, key)
        session = mcp_initialize(client, key)
        arguments = {"collection": "docs", "documents": documents}
        busy = {"error": "too many ingest jobs are running; retry later", "code": "ingest_busy"}

        # REST holds the only slot: MCP is refused and nothing is written.
        gate = threading.Event()

        async def gated_pipeline(*args: Any, **kwargs: Any) -> None:
            await asyncio.to_thread(gate.wait, _DEADLINE_SECONDS)

        client.app.state.ingest_pipeline = gated_pipeline
        running = client.post("/ingest", json={"collection": "loose", "path": str(loose)})
        assert running.status_code == 202, running.text
        assert mcp_tool_call(client, key, session, "ingest_documents", arguments) == busy
        assert _stored(client, "docs") == []
        gate.set()
        wait_for_job_done(client, running.json()["job_id"], what="gated ingest")
        del client.app.state.ingest_pipeline

        # MCP holds the only slot: REST and add_collection are refused.
        entered, release = _hold_first_write(monkeypatch)
        # Its own session: a second call with the same request id would take over the first one's answer stream.
        other_session = mcp_initialize(client, key)
        with ThreadPoolExecutor(max_workers=1) as pool:
            holding = pool.submit(mcp_tool_call, client, key, session, "ingest_documents", arguments)
            try:
                assert entered.wait(_DEADLINE_SECONDS), "the MCP ingest never reached the pipeline"
                rest = client.post("/ingest", json={"collection": "loose", "path": str(loose)})
                add = mcp_tool_call(client, key, other_session, "add_collection", {"path": folder})
            finally:
                release.set()
            [result] = holding.result(_DEADLINE_SECONDS)

        assert (rest.status_code, rest.json()["code"]) == (503, "ingest_busy")
        assert add == busy
        assert result["status"] == "ok"


def test_mcpDocuments_disconnectMidCall_completesAndFreesSlot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sessionless only: there the MCP library itself cancels the tool of a client that goes away."""
    entered, release = _hold_first_write(monkeypatch)
    disconnect_handled = threading.Event()
    handle = mcp_disconnect.CancelMcpToolOnDisconnectMiddleware.__call__
    parse = mcp_disconnect._tool_call
    abandoned: list[tuple[str, int | str] | None] = []

    def spy_parse(body: bytes) -> tuple[str, int | str] | None:
        abandoned.append(parse(body))
        return abandoned[-1]

    async def spy_handle(self: Any, scope: Any, receive: Any, send: Any) -> None:
        await handle(self, scope, receive, send)
        # Any cancel the middleware sends has been delivered by the time it returns.
        if abandoned:
            disconnect_handled.set()

    monkeypatch.setattr(mcp_disconnect, "_tool_call", spy_parse)
    monkeypatch.setattr(mcp_disconnect.CancelMcpToolOnDisconnectMiddleware, "__call__", spy_handle)

    with (
        serve_real_app(tmp_path, monkeypatch, toml_content=_ONE_SLOT, mcp_enabled=True) as (base_url, _, key),
        httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS, follow_redirects=True) as client,
    ):
        call: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {
                "name": "ingest_documents",
                "arguments": {"collection": "docs", "documents": _documents(tmp_path, "abandoned text")},
            },
        }
        call["params"]["_meta"] = {
            "io.modelcontextprotocol/protocolVersion": _SESSIONLESS_PROTOCOL,
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        headers = {
            **mcp_headers(key),
            "MCP-Protocol-Version": _SESSIONLESS_PROTOCOL,
            "Mcp-Method": "tools/call",
            "Mcp-Name": "ingest_documents",
        }
        with (
            httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS) as caller,
            caller.stream("POST", "/mcp/", json=call, headers=headers) as response,
        ):
            assert response.status_code == 200
            assert entered.wait(_DEADLINE_SECONDS), "the ingest never reached the pipeline"
        assert disconnect_handled.wait(_DEADLINE_SECONDS), "the server never saw the client go"
        release.set()

        # The one slot frees once the abandoned ingest ends, and its document is stored.
        session = mcp_initialize(client, key)
        auth = {"Authorization": f"Bearer {key}"}

        def follow_up() -> Any:
            return mcp_tool_call(
                client, key, session, "ingest_documents",
                {"collection": "other", "documents": _documents(tmp_path, "next text")},
            )

        async def wait_until_free() -> Any:
            async with asyncio.timeout(_DEADLINE_SECONDS):
                while isinstance(answer := await asyncio.to_thread(follow_up), dict):
                    assert answer["code"] == "ingest_busy", answer
                    await asyncio.sleep(_POLL_SECONDS)
                return answer

        assert [r["status"] for r in asyncio.run(wait_until_free())] == ["ok"]
        assert client.get("/collections/docs/documents", headers=auth).json()["total"] == 1
    assert abandoned[0] == ("ingest_documents", 7)


def test_mcpDocuments_ttlScopesOnRecords_badSourcePathAndColdEmbedder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = _documents(tmp_path, "tagged text")
    with make_real_app(tmp_path, monkeypatch, toml_content=_ONE_SLOT, mcp_enabled=True) as (client, _, key):
        session = mcp_initialize(client, key)

        def call(documents: list[dict[str, str]], **arguments: Any) -> Any:
            return mcp_tool_call(
                client, key, session, "ingest_documents",
                {"collection": "docs", "documents": documents, **arguments},
            )

        bad = [*good, {"text": "x", "source_path": "relative/doc.md"}]
        rest = client.post(
            "/ingest", json={"collection": "docs", "documents": bad}, headers={"Authorization": f"Bearer {key}"}
        )
        assert rest.status_code == 400, rest.text
        assert call(bad) == {"error": rest.json()["detail"], "code": "path_unsafe"}
        assert call(good, chunk_ttl_seconds=True) == {
            "error": "chunk_ttl_seconds must be an integer, not a boolean",
            "code": "invalid_parameter",
        }

        cache = client.app.state.embedder_cache
        load = cache.get_or_load

        async def cold(model: str) -> Any:
            raise EmbedderNotReadyError(model)

        monkeypatch.setattr(cache, "get_or_load", cold)
        assert call(good) == {
            "error": "service unavailable: embedding model still loading",
            "code": "embedder_not_ready",
        }
        monkeypatch.setattr(cache, "get_or_load", load)
        assert _stored(client, "docs") == []

        # The one slot is free again after the refusals.
        before = datetime.now(UTC)
        [result] = call(good, chunk_ttl_seconds=3600, chunk_scopes=["team-a"])
        after = datetime.now(UTC)

        assert result["status"] == "ok"
        [row] = _stored(client, "docs")
        assert row["scopes"] == ["team-a"]
        hour = timedelta(seconds=3600)
        assert before + hour - _CLOCK_SLACK <= datetime.fromisoformat(row["expires_at"]) <= after + hour + _CLOCK_SLACK
