"""A started MCP ingest outlives its caller on a real socket (S33): the client of a sessionless request disconnects, or a
session is ended; the ingest completes and only then frees its slot.

A plain disconnect on the session protocol cancels nothing, so it would pass without any shielding and is not tried.
"""
from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp.server import _streamable_http_modern

from archon_search.server import mcp as mcp_module
from tests.integration.conftest import (
    hold_pipeline_write,
    mcp_headers,
    mcp_initialize,
    mcp_sessionless_request,
    mcp_tool_call,
    serve_real_app,
    signal_sessionless_call_end,
)

pytestmark = pytest.mark.integration

_DEADLINE_SECONDS = 30.0
_POLL_SECONDS = 0.05
_ONE_SLOT = "[ingest]\nmax_concurrent_tasks = 1\n"
_CALL_ID = 7
#: A sessionless call answers no headers before its first notification or keep-alive (the library waits 15 s for one).
_PING_SECONDS = 0.1


@dataclass(frozen=True)
class _Tool:
    name: str
    arguments: Callable[[Path], dict[str, Any]]
    held_write: str
    held_call: int
    #: Reads the call's stream while the write is held.
    while_held: Callable[[Iterator[str]], None]
    documents: int


def _file_arguments(tmp_path: Path) -> dict[str, Any]:
    loose = tmp_path / "loose.txt"
    loose.write_text("loose text\n")
    return {"path": str(loose)}


def _folder_arguments(tmp_path: Path) -> dict[str, Any]:
    folder = tmp_path / "folder"
    folder.mkdir()
    for number in (1, 2):
        (folder / f"{number}.txt").write_text(f"folder file {number} text.\n")
    return {"path": str(folder)}


def _document_arguments(tmp_path: Path) -> dict[str, Any]:
    return {"documents": [{"text": "prepared text", "source_path": str(tmp_path / "doc.md")}]}


def _no_reading(lines: Iterator[str]) -> None:
    """A single write has no progress to report before it ends."""


def _first_file_reported(lines: Iterator[str]) -> None:
    for line in lines:
        if line.startswith("data:") and line[5:].strip():
            message = json.loads(line[5:])
            assert message.get("method") == "notifications/progress", message
            assert (message["params"]["progress"], message["params"]["total"]) == (1, 2)
            return
    pytest.fail("the call's stream ended without a progress notification")


_TOOLS = (
    _Tool("ingest_file", _file_arguments, "ingest_file", 1, _no_reading, 1),
    # Held on the second file, so the ingest has progress both behind it and still to report.
    _Tool("ingest_directory", _folder_arguments, "ingest_file", 2, _first_file_reported, 2),
    _Tool("ingest_documents", _document_arguments, "ingest_documents", 1, _no_reading, 1),
)


@dataclass(frozen=True)
class _Ending:
    #: ``(client, key, params)`` to the body and headers of the call.
    request: Callable[[httpx.Client, str, dict[str, Any]], tuple[dict[str, Any], dict[str, str]]]
    #: ``(client, headers, lines)``, run while the call's stream is open.
    leave_open: Callable[[httpx.Client, dict[str, str], Iterator[str]], None]
    #: ``(call_ended)``, run once the client has closed the stream.
    after_close: Callable[[threading.Event], None]


def _session_request(client: httpx.Client, key: str, params: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    body = {"jsonrpc": "2.0", "id": _CALL_ID, "method": "tools/call", "params": params}
    return body, mcp_headers(key, mcp_initialize(client, key))


def _sessionless_request(
    client: httpx.Client, key: str, params: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, str]]:
    return mcp_sessionless_request(key, params, _CALL_ID)


def _delete_session(client: httpx.Client, headers: dict[str, str], lines: Iterator[str]) -> None:
    assert client.delete("/mcp/", headers=headers).status_code == 200
    for _ in lines:  # the server ends the stream of the session's call
        pass


def _stay(client: httpx.Client, headers: dict[str, str], lines: Iterator[str]) -> None:
    """A sessionless client leaves by closing its stream."""


def _nothing_to_await(call_ended: threading.Event) -> None:
    """The session ``DELETE`` was answered and the call's stream ended: the cancel is already delivered."""


def _await_call_end(call_ended: threading.Event) -> None:
    assert call_ended.wait(_DEADLINE_SECONDS), "the server never saw the client go"


_ENDINGS = (
    pytest.param(_Ending(_session_request, _delete_session, _nothing_to_await), id="sessionDelete"),
    pytest.param(_Ending(_sessionless_request, _stay, _await_call_end), id="sessionlessDisconnect"),
)


@pytest.mark.parametrize("tool", _TOOLS, ids=[tool.name for tool in _TOOLS])
@pytest.mark.parametrize("ending", _ENDINGS)
def test_e2e_mcpDisconnectAndSessionEnd_ingestCompletes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ending: _Ending, tool: _Tool
) -> None:
    next_file = tmp_path / "next.txt"
    next_file.write_text("next text\n")
    arguments = tool.arguments(tmp_path)
    monkeypatch.setattr(_streamable_http_modern, "_SSE_PING_INTERVAL", _PING_SECONDS)
    call_ended = signal_sessionless_call_end(monkeypatch)
    # Attached to a write only when its tool was cancelled: without it, a library that stopped cancelling would pass.
    cancelled = threading.Event()
    log_abandoned_write = mcp_module._log_abandoned_write

    def spy_abandoned(task: Any) -> None:
        cancelled.set()
        log_abandoned_write(task)

    monkeypatch.setattr(mcp_module, "_log_abandoned_write", spy_abandoned)

    with (
        serve_real_app(tmp_path, monkeypatch, toml_content=_ONE_SLOT, mcp_enabled=True) as (base_url, _, key),
        httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS, follow_redirects=True) as client,
    ):
        auth = {"Authorization": f"Bearer {key}"}
        follow_up_session = mcp_initialize(client, key)

        def follow_up() -> Any:
            next_arguments = {"collection": "other", "path": str(next_file)}
            return mcp_tool_call(client, key, follow_up_session, "ingest_file", next_arguments)

        params = {
            "name": tool.name,
            "arguments": {"collection": "docs", **arguments},
            "_meta": {"progressToken": "p"},
        }
        call, headers = ending.request(client, key, params)
        entered, release = hold_pipeline_write(monkeypatch, tool.held_write, tool.held_call)
        try:
            with (
                httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS) as caller,
                caller.stream("POST", "/mcp/", json=call, headers=headers) as response,
            ):
                assert response.status_code == 200
                lines = response.iter_lines()
                assert entered.wait(_DEADLINE_SECONDS), "the ingest never reached the pipeline"
                tool.while_held(lines)
                ending.leave_open(client, headers, lines)
            ending.after_close(call_ended)
            # The caller is gone and the ingest is not: it still holds the one slot.
            assert follow_up().get("code") == "ingest_busy"
        finally:
            release.set()

        deadline = time.monotonic() + _DEADLINE_SECONDS
        while (answer := follow_up()).get("code") == "ingest_busy":
            assert time.monotonic() < deadline, "the abandoned ingest never freed its slot"
            time.sleep(_POLL_SECONDS)
        assert answer["status"] == "ok", answer
        assert cancelled.wait(_DEADLINE_SECONDS), "the tool call was never cancelled"
        assert client.get("/collections/docs/documents", headers=auth).json()["total"] == tool.documents
