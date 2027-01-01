"""MCP ``ingest_file`` and ``ingest_directory`` load server paths by REST's rules (S11, S18, S21, S22, S33-S37), list a
busy write with its path and reason (S25), and ``add_collection`` records ``mcp`` (S38)."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from archon_search.pipeline import SearchPipeline
from archon_search.store import StoreBusyError
from tests.integration._collection_helpers import make_folder, persisting, stored_rows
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
_POLL_SECONDS = 0.05
_CALL_ID = 7
_ONE_SLOT = "[ingest]\nmax_concurrent_tasks = 1\n"
_CLOCK_SLACK = timedelta(seconds=5)
_TOOLS = ("ingest_file", "ingest_directory", "ingest_documents")


def _tables(client: Any) -> Any:
    return client.portal.call(client.app.state.search_store.table_names)


def _folder(tmp_path: Path, name: str) -> Path:
    folder = tmp_path / name
    folder.mkdir()
    for number in (1, 2):
        (folder / f"{number}.txt").write_text(f"{name} file {number} text.\n")
    return folder


def _rpc_lines(client: Any, key: str, session: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    """Every SSE message of one ``tools/call``: the notifications and then the result."""
    response = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": params},
        headers=mcp_headers(key, session),
    )
    return [json.loads(line[5:]) for line in response.text.split("\n") if line.startswith("data:") and line[5:].strip()]


def test_mcpPathIngest_restTexts_nothingChanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _folder(tmp_path, "folder")
    file = folder / "1.txt"
    missing = str(tmp_path / "absent")
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _, key):
        session = mcp_initialize(client, key)
        auth = {"Authorization": f"Bearer {key}"}
        before = _tables(client)

        def call(tool: str, path: str, **arguments: Any) -> Any:
            return mcp_tool_call(client, key, session, tool, {"collection": "docs", "path": path, **arguments})

        def rest_detail(body: dict[str, Any]) -> str:
            response = client.post("/ingest", json={"collection": "docs", **body}, headers=auth)
            assert response.status_code == 400, response.text
            return response.json()["detail"]

        for tool in ("ingest_file", "ingest_directory"):
            [refused] = _rpc_lines(client, key, session, {"name": tool, "arguments": {"path": str(file)}})
            assert refused["result"]["isError"] is True
            assert "collection" in refused["result"]["content"][0]["text"]
            not_found = f"path does not exist or is not a file/directory: {missing}"
            assert call(tool, missing) == {"error": not_found, "code": "path_not_found"}
            assert call(tool, "relative/x") == {"error": rest_detail({"path": "relative/x"}), "code": "path_unsafe"}

        assert call("ingest_file", str(folder)) == {"error": "path is not a file", "code": "validation_error"}
        assert call("ingest_directory", str(file)) == {"error": "path is not a directory", "code": "validation_error"}
        assert call("ingest_directory", str(folder), glob_pattern="/abs/*") == {
            "error": "glob_pattern is unsafe: glob_absolute",
            "code": "path_unsafe",
        }
        assert _tables(client) == before
        assert client.get("/collections/docs/documents", headers=auth).status_code == 404


def test_mcpPathIngest_ttlScopesAndMcpRecorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _folder(tmp_path, "folder")
    loose = tmp_path / "loose.txt"
    loose.write_text("loose text\n")
    added = make_folder(tmp_path, "added")
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _, key):
        persisting(client, tmp_path, key)
        session = mcp_initialize(client, key)
        options = {"chunk_ttl_seconds": 3600, "chunk_scopes": ["team-a"]}

        refused = mcp_tool_call(
            client, key, session, "ingest_file",
            {"collection": "one", "path": str(loose), "chunk_ttl_seconds": True},
        )
        assert refused == {
            "error": "chunk_ttl_seconds must be an integer, not a boolean",
            "code": "invalid_parameter",
        }

        before = datetime.now(UTC)
        single = mcp_tool_call(
            client, key, session, "ingest_file", {"collection": "one", "path": str(loose), **options}
        )
        messages = _rpc_lines(
            client, key, session,
            {
                "name": "ingest_directory",
                "arguments": {"collection": "many", "path": str(folder), **options},
                "_meta": {"progressToken": "p"},
            },
        )
        after = datetime.now(UTC)

        assert (single["status"], single["source_path"]) == ("ok", str(loose.resolve()))
        *notifications, answer = messages
        assert [(n["params"]["progress"], n["params"]["total"]) for n in notifications] == [(1, 2), (2, 2)]
        assert [r["status"] for r in json.loads(answer["result"]["content"][0]["text"])] == ["ok", "ok"]
        hour = timedelta(seconds=3600)
        for collection, count in (("one", 1), ("many", 2)):
            rows = stored_rows(client, collection)
            assert len(rows) == count
            for row in rows:
                assert (row["ingested_by"], row["scopes"]) == ("mcp", ["team-a"])
                expires = datetime.fromisoformat(row["expires_at"])
                assert before + hour - _CLOCK_SLACK <= expires <= after + hour + _CLOCK_SLACK

        job = mcp_tool_call(client, key, session, "add_collection", {"path": added})
        wait_for_job_done(client, job["job_id"], what="collection add")
        assert {row["ingested_by"] for row in stored_rows(client, job["collection"])} == {"mcp"}


def test_mcpFolder_busyWrite_listedWithPathAndReason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _folder(tmp_path, "folder")
    busy = str((folder / "2.txt").resolve())
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _, key):
        store = client.app.state.search_store
        write = store.ingest_chunks

        async def ingest_chunks(collection: str, records: list[Any], **kwargs: Any) -> Any:
            if records[0].source_path == busy:
                raise StoreBusyError(timeout_s=1.0)
            return await write(collection, records, **kwargs)

        monkeypatch.setattr(store, "ingest_chunks", ingest_chunks)
        results = mcp_tool_call(
            client, key, mcp_initialize(client, key), "ingest_directory", {"collection": "docs", "path": str(folder)}
        )

    assert [(r["source_path"], r["status"], r["error"]) for r in results] == [
        (str((folder / "1.txt").resolve()), "ok", None),
        (busy, "error", "the collection was busy with another write; retry later"),
    ]


def _hold_writes(monkeypatch: pytest.MonkeyPatch, method: str) -> tuple[threading.Event, threading.Event]:
    """Stop the next ``SearchPipeline.<method>`` call until the second event is set; a later hold wraps this one, whose
    own event stays set."""
    entered, release = threading.Event(), threading.Event()
    write = getattr(SearchPipeline, method)

    async def held_write(self: SearchPipeline, *args: Any, **kwargs: Any) -> Any:
        if not entered.is_set():
            entered.set()
            while not release.is_set():
                await asyncio.sleep(_POLL_SECONDS)
        return await write(self, *args, **kwargs)

    monkeypatch.setattr(SearchPipeline, method, held_write)
    return entered, release


@contextmanager
def _held_call(
    base_url: str, key: str, session: str, params: dict[str, Any], entered: threading.Event
) -> Iterator[httpx.Response]:
    """A ``tools/call`` whose answer stream is still open while its ingest is held."""
    call = {"jsonrpc": "2.0", "id": _CALL_ID, "method": "tools/call", "params": params}
    with (
        httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS) as caller,
        caller.stream("POST", "/mcp/", json=call, headers=mcp_headers(key, session)) as response,
    ):
        assert response.status_code == 200
        assert entered.wait(_DEADLINE_SECONDS), "the ingest never reached the pipeline"
        yield response


def _wait_until_free(client: httpx.Client, key: str, session: str, path: Path) -> dict[str, Any]:
    """The answer of the first ingest the one slot lets in."""
    arguments = {"collection": "other", "path": str(path)}
    deadline = time.monotonic() + _DEADLINE_SECONDS
    while (answer := mcp_tool_call(client, key, session, "ingest_file", arguments)).get("code") == "ingest_busy":
        assert time.monotonic() < deadline, answer
        time.sleep(_POLL_SECONDS)
    return answer


def test_mcpIngest_sessionEndAndCancel_completeAndFreeSlot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _folder(tmp_path, "folder")
    loose = tmp_path / "loose.txt"
    loose.write_text("loose text\n")
    next_file = tmp_path / "next.txt"
    next_file.write_text("next text\n")

    with (
        serve_real_app(tmp_path, monkeypatch, toml_content=_ONE_SLOT, mcp_enabled=True) as (base_url, _, key),
        httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS, follow_redirects=True) as client,
    ):
        auth = {"Authorization": f"Bearer {key}"}

        def total(collection: str) -> int:
            return client.get(f"/collections/{collection}/documents", headers=auth).json()["total"]

        # An explicit cancel: the client is answered at once, the ingest goes on.
        entered, release = _hold_writes(monkeypatch, "ingest_file")
        session = mcp_initialize(client, key)
        params = {"name": "ingest_file", "arguments": {"collection": "one", "path": str(loose)}}
        with _held_call(base_url, key, session, params, entered) as response:
            cancel = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": _CALL_ID}}
            assert client.post("/mcp/", json=cancel, headers=mcp_headers(key, session)).status_code == 202
            answer = next(line for line in response.iter_lines() if line.startswith("data:") and line[5:].strip())
            assert "error" in json.loads(answer[5:]), answer
        release.set()
        assert _wait_until_free(client, key, session, next_file)["status"] == "ok"
        assert total("one") == 1

        # The session ends while a folder, whose progress is being reported, is ingested.
        entered, release = _hold_writes(monkeypatch, "ingest_file")
        session = mcp_initialize(client, key)
        params = {
            "name": "ingest_directory",
            "arguments": {"collection": "many", "path": str(folder)},
            "_meta": {"progressToken": "p"},
        }
        with _held_call(base_url, key, session, params, entered) as response:
            assert client.delete("/mcp/", headers=mcp_headers(key, session)).status_code == 200
            for _ in response.iter_lines():  # the server ends the stream of the session's call
                pass
        release.set()
        assert _wait_until_free(client, key, mcp_initialize(client, key), next_file)["status"] == "ok"
        assert total("many") == 2


def test_mcpIngest_deleteBusy_foreignCollectionRefused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _folder(tmp_path, "folder")
    loose = tmp_path / "loose.txt"
    loose.write_text("loose text\n")
    arguments: dict[str, dict[str, Any]] = {
        "ingest_file": {"path": str(loose)},
        "ingest_directory": {"path": str(folder)},
        "ingest_documents": {"documents": [{"text": "prepared text", "source_path": str(tmp_path / "doc.md")}]},
    }
    foreign_key = "f" * 64
    with (
        serve_real_app(
            tmp_path, monkeypatch, mcp_enabled=True, namespaces={foreign_key: "tenant"}
        ) as (base_url, _, key),
        httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS, follow_redirects=True) as client,
    ):
        auth = {"Authorization": f"Bearer {key}"}
        session = mcp_initialize(client, key)
        foreign_session = mcp_initialize(client, foreign_key)

        def call(caller_key: str, caller_session: str, tool: str) -> Any:
            return mcp_tool_call(
                client, caller_key, caller_session, tool, {"collection": "docs", **arguments[tool]}
            )

        def documents() -> Any:
            return client.get("/collections/docs/documents", headers=auth).json()

        call(key, session, "ingest_file")  # the collection exists, so a delete has something to remove
        for tool in _TOOLS:
            entered, release = _hold_writes(monkeypatch, tool)
            params = {"name": tool, "arguments": {"collection": "docs", **arguments[tool]}}
            with _held_call(base_url, key, session, params, entered) as response:
                try:
                    refused = client.delete("/collections/docs", headers=auth)
                finally:
                    release.set()
                for _ in response.iter_lines():
                    pass
            assert (refused.status_code, refused.json()["code"]) == (503, "store_busy"), tool

        stored = documents()
        for tool in _TOOLS:
            assert call(foreign_key, foreign_session, tool) == {
                "error": "collection name is not available to this namespace",
                "code": "collection_unavailable",
            }, tool
        assert documents() == stored
