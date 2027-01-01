"""BE-6 — MCP ``add_collection`` against the real app: REST's refusals and texts, the job ticket, a client that goes
away and an add by REST and MCP at once."""
from __future__ import annotations

import asyncio
import functools
import json
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest

from archon_search.server import mcp_disconnect
from archon_search.services.service_error import TOO_MANY_INGEST_JOBS_DETAIL
from archon_search.store import SearchStore
from tests.integration._collection_helpers import (
    collections_toml,
    make_folder,
    persisting,
)
from tests.integration.conftest import (
    ingest_doc,
    make_real_app,
    mcp_headers,
    mcp_initialize,
    mcp_tool_call,
    search,
    serve_real_app,
    wait_for_job_done,
)

pytestmark = pytest.mark.integration

_DEADLINE_SECONDS = 30.0
_POLL_SECONDS = 0.01
#: The protocol revision whose requests carry no session: the MCP library itself cancels them on a disconnect.
_SESSIONLESS_PROTOCOL = "2026-07-28"
_LONG_NAME = "x" * 65


def test_mcpAdd_sameRefusalTextsAsRest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    listed = make_folder(tmp_path, "listed")
    taken = make_folder(tmp_path, "taken")
    invalid = make_folder(tmp_path, _LONG_NAME)
    fresh = make_folder(tmp_path, "fresh")
    denied = make_folder(tmp_path, ".ssh")
    loose = tmp_path / "loose.txt"
    loose.write_text("loose text\n")
    toml = collections_toml([listed]) + "[ingest]\nmax_concurrent_tasks = 1\n"
    with make_real_app(tmp_path, monkeypatch, toml_content=toml, mcp_enabled=True) as (client, _, key):
        persisting(client, tmp_path, key)
        user = client.portal.call(client.app.state.key_store.create, "default", None, None).token
        ingest_doc(client, "taken", "own text", str(tmp_path / "own.txt"), api_key=key)
        sessions = {token: mcp_initialize(client, token) for token in (key, user)}

        def state() -> tuple[list[str], list[str], list[str]]:
            names = [entry["name"] for entry in client.get("/collections/").json()]
            jobs = [job.job_id for job in client.app.state.job_store.list()]
            return list(client.app.state.config.collections), names, jobs

        def both(arguments: dict[str, Any], token: str = key) -> tuple[Any, dict[str, Any]]:
            rest = client.post("/collections/", json=arguments, headers={"Authorization": f"Bearer {token}"})
            return rest, mcp_tool_call(client, token, sessions[token], "add_collection", arguments)

        before = state()
        for arguments, token, code in (
            ({"path": fresh}, user, "forbidden"),
            ({"path": "relative/docs"}, key, "path_unsafe"),
            ({"path": denied}, key, "path_unsafe"),
            ({"path": listed}, key, "conflict"),
            ({"path": taken}, key, "conflict"),
            ({"path": invalid}, key, "conflict"),
            ({"path": fresh, "embedding_model": "nope/model"}, key, "validation_error"),
        ):
            rest, answer = both(arguments, token)
            assert answer == {"error": rest.json()["detail"], "code": code}, arguments
            assert state() == before

        gate = threading.Event()

        async def gated_pipeline(*args: Any, **kwargs: Any) -> None:
            await asyncio.to_thread(gate.wait, _DEADLINE_SECONDS)

        client.app.state.ingest_pipeline = gated_pipeline
        running = client.post("/ingest", json={"collection": "loose", "path": str(loose)})
        assert running.status_code == 202, running.text
        before = state()
        rest, answer = both({"path": fresh})
        # Transport-only wording: REST's busy body names its Retry-After header.
        assert answer == {"error": TOO_MANY_INGEST_JOBS_DETAIL, "code": rest.json()["code"]}
        assert answer["code"] == "ingest_busy"
        assert state() == before
        gate.set()
        wait_for_job_done(client, running.json()["job_id"], what="gated ingest")


def test_mcpAdd_callersNamespace_chunksRecordedMcp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = make_folder(tmp_path, "docs")
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _, key):
        persisting(client, tmp_path, key)
        create_key = functools.partial(client.app.state.key_store.create, "tenant", None, None, admin=True)
        admin = client.portal.call(create_key).token

        ticket = mcp_tool_call(client, admin, mcp_initialize(client, admin), "add_collection", {"path": folder})

        assert ticket["namespace"] == "tenant"
        wait_for_job_done(client, ticket["job_id"], what="collection add")
        hits = search(client, "docs", "docs document text", api_key=admin)
        assert [hit["ingested_by"] for hit in hits] == ["mcp"]


def test_mcpAdd_jobListsItemsNotAdded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = make_folder(tmp_path, "docs")
    # Not blank by its bytes (they are not all ASCII whitespace), yet no chunk comes out of it.
    textless = Path(folder) / "textless.md"
    textless.write_text("\u3000\u00a0\n", encoding="utf-8")
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _, key):
        persisting(client, tmp_path, key)

        ticket = mcp_tool_call(client, key, mcp_initialize(client, key), "add_collection", {"path": folder})
        job = wait_for_job_done(client, ticket["job_id"], what="collection add")

    [listed] = job.result["file_results"]
    assert (listed["source_path"], listed["error"]) == (str(textless.resolve()), "no text to index")


def _await(predicate: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + _DEADLINE_SECONDS
    while not predicate():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(_POLL_SECONDS)


def _hold_first_stub_write(monkeypatch: pytest.MonkeyPatch) -> tuple[threading.Event, threading.Event]:
    """Stop the first metadata write (the add's stub row, before its job) until the second event is set."""
    entered, release = threading.Event(), threading.Event()
    write = SearchStore.update_collection_meta

    async def held_write(self: SearchStore, *args: Any, **kwargs: Any) -> Any:
        if not entered.is_set():
            entered.set()
            while not release.is_set():
                await asyncio.sleep(_POLL_SECONDS)
        return await write(self, *args, **kwargs)

    monkeypatch.setattr(SearchStore, "update_collection_meta", held_write)
    return entered, release


def _tool_text(response: httpx.Response) -> dict[str, Any]:
    data = [line[5:] for line in response.text.split("\n") if line.startswith("data:")]
    return json.loads(json.loads(data[-1])["result"]["content"][0]["text"])


@pytest.mark.parametrize("sessionless", [False, True], ids=["session", "sessionless"])
def test_mcpAdd_jobTicket_disconnectCompletes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sessionless: bool
) -> None:
    folder = make_folder(tmp_path, "docs")
    other = make_folder(tmp_path, "other")
    entered, release = _hold_first_stub_write(monkeypatch)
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

    with serve_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (base_url, cfg, key):
        auth = {"Authorization": f"Bearer {key}"}
        with httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS, follow_redirects=True) as client:
            call: dict[str, Any] = {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "add_collection", "arguments": {"path": folder}},
            }
            if sessionless:
                call["params"]["_meta"] = {
                    "io.modelcontextprotocol/protocolVersion": _SESSIONLESS_PROTOCOL,
                    "io.modelcontextprotocol/clientCapabilities": {},
                }
                headers = {
                    **mcp_headers(key),
                    "MCP-Protocol-Version": _SESSIONLESS_PROTOCOL,
                    "Mcp-Method": "tools/call",
                    "Mcp-Name": "add_collection",
                }
            else:
                headers = mcp_headers(key, mcp_initialize(client, key))
            with (
                httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS) as caller,
                caller.stream("POST", "/mcp/", json=call, headers=headers) as response,
            ):
                assert response.status_code == 200
                assert entered.wait(_DEADLINE_SECONDS), "the add never reached the store"
            assert disconnect_handled.wait(_DEADLINE_SECONDS), "the server never saw the client go"
            release.set()

            session = mcp_initialize(client, key)

            def jobs() -> list[dict[str, Any]]:
                return client.get("/jobs", headers=auth).json()["items"]

            _await(lambda: bool(jobs()), "the abandoned add's job")
            [abandoned_job] = jobs()

            def follow(job_id: str) -> dict[str, Any]:
                return mcp_tool_call(client, key, session, "get_job", {"job_id": job_id})

            _await(lambda: follow(abandoned_job["job_id"])["status"] == "DONE", "the abandoned add")

            # A caller that stays gets the job at once and follows it the same way.
            ticket = mcp_tool_call(client, key, session, "add_collection", {"path": other})
            assert (ticket["status"], ticket["collection"], ticket["namespace"]) == ("PENDING", "other", "default")
            _await(lambda: follow(ticket["job_id"])["status"] == "DONE", "the second add")

            documents = client.get("/collections/docs/documents", headers=auth).json()
            assert documents["total"] == 1
        assert cfg.collections == [folder, other]
    assert abandoned[0] == ("add_collection", 7)


@pytest.mark.parametrize("first", ["rest", "mcp"])
def test_restAndMcpAddAtOnce_oneJobOneListEntry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    folder = make_folder(tmp_path, "docs")
    entered, release = _hold_first_stub_write(monkeypatch)
    with serve_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (base_url, cfg, key):
        auth = {"Authorization": f"Bearer {key}"}
        with httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS, follow_redirects=True) as client:
            session = mcp_initialize(client, key)

            def add(interface: str) -> dict[str, Any]:
                if interface == "rest":
                    return client.post("/collections/", json={"path": folder}, headers=auth).json()
                call = {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "add_collection", "arguments": {"path": folder}},
                }
                return _tool_text(client.post("/mcp/", json=call, headers=mcp_headers(key, session)))

            second = "mcp" if first == "rest" else "rest"
            with ThreadPoolExecutor(max_workers=1) as pool:
                running = pool.submit(add, first)
                assert entered.wait(_DEADLINE_SECONDS), "the first add never reached the store"
                try:
                    refused = add(second)
                finally:
                    release.set()
                ticket = running.result(_DEADLINE_SECONDS)

            refusal = "collection already registered"
            assert refused == ({"detail": refusal} if second == "rest" else {"error": refusal, "code": "conflict"})
            assert [job["job_id"] for job in client.get("/jobs", headers=auth).json()["items"]] == [ticket["job_id"]]
            _await(
                lambda: client.get(f"/jobs/{ticket['job_id']}", headers=auth).json()["status"] == "DONE", "the add job"
            )
        assert cfg.collections == [folder]
