"""BE-5 — MCP ``reindex_metadata`` against the real app: the job and its follow-up, REST's visibility rule and a client
that goes away."""
from __future__ import annotations

import asyncio
import functools
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from archon_search.server import mcp_disconnect
from archon_search.services import reindex_service
from archon_search.store import SearchStore
from tests.integration.conftest import (
    ingest_doc,
    make_real_app,
    mcp_headers,
    mcp_initialize,
    mcp_sessionless_request,
    mcp_tool_call,
    serve_real_app,
    wait_for_job_done,
)

pytestmark = pytest.mark.integration

_DEADLINE_SECONDS = 30.0
_POLL_SECONDS = 0.01
def test_mcpRefresh_previewAndNormalize_jobFollowedByGetJob(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[bool, bool]] = []
    refresh = SearchStore.reindex_metadata

    async def spy_refresh(self: SearchStore, collection: str, *, dry_run: bool, normalize_timestamps: bool) -> Any:
        asked.append((dry_run, normalize_timestamps))
        return await refresh(self, collection, dry_run=dry_run, normalize_timestamps=normalize_timestamps)

    monkeypatch.setattr(SearchStore, "reindex_metadata", spy_refresh)
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _, key):
        ingest_doc(client, "docs", "Some text about retrieval.", "/virtual/docs.txt", api_key=key)
        session = mcp_initialize(client, key)

        for arguments, flags in (
            ({"dry_run": True}, (True, True)),
            ({"normalize_timestamps": False}, (False, False)),
        ):
            ticket = mcp_tool_call(client, key, session, "reindex_metadata", {"collection": "docs", **arguments})
            assert (ticket["status"], ticket["job_type"], ticket["collection"]) == (
                "RUNNING", "metadata_reindex", "docs",
            )
            wait_for_job_done(client, ticket["job_id"], what="metadata reindex")
            job = mcp_tool_call(client, key, session, "get_job", {"job_id": ticket["job_id"]})

            assert (job["status"], job["result"]["processed"]) == ("DONE", 1)
            assert asked[-1] == flags


def test_mcpRefresh_foreignNamespaceAndUnknownName_notFound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _, key):
        ingest_doc(client, "docs", "Some text about retrieval.", "/virtual/docs.txt", api_key=key)
        create_key = functools.partial(client.app.state.key_store.create, "tenant", None, None)
        tenant = client.portal.call(create_key).token
        session = mcp_initialize(client, tenant)
        jobs_before = [job.job_id for job in client.app.state.job_store.list()]

        for name in ("docs", "missing"):
            answer = mcp_tool_call(client, tenant, session, "reindex_metadata", {"collection": name})
            rest = client.post(
                f"/collections/{name}/reindex-metadata", json={}, headers={"Authorization": f"Bearer {tenant}"}
            )

            assert rest.status_code == 404
            assert answer == {"error": rest.json()["detail"], "code": "not_found"}
        assert [job.job_id for job in client.app.state.job_store.list()] == jobs_before


def _await(predicate: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + _DEADLINE_SECONDS
    while not predicate():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(_POLL_SECONDS)


@pytest.mark.parametrize("sessionless", [False, True], ids=["session", "sessionless"])
def test_mcpRefresh_disconnect_jobCreatedAndRuns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sessionless: bool
) -> None:
    # Held before the job exists: a cancelled tool would never create it.
    entered, release = threading.Event(), threading.Event()
    lookup = reindex_service.lookup_visible

    async def held_lookup(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        while not release.is_set():
            await asyncio.sleep(_POLL_SECONDS)
        return await lookup(*args, **kwargs)

    monkeypatch.setattr(reindex_service, "lookup_visible", held_lookup)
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

    with serve_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (base_url, _, key):
        auth = {"Authorization": f"Bearer {key}"}
        with httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS, follow_redirects=True) as client:
            ingest_doc(client, "docs", "Some text about retrieval.", "/virtual/docs.txt", api_key=key)

            def refresh_jobs() -> list[dict[str, Any]]:
                items = client.get("/jobs", headers=auth).json()["items"]
                return [job for job in items if job["job_type"] == "metadata_reindex"]

            params: dict[str, Any] = {"name": "reindex_metadata", "arguments": {"collection": "docs"}}
            if sessionless:
                call, headers = mcp_sessionless_request(key, params, 7)
            else:
                call = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": params}
                headers = mcp_headers(key, mcp_initialize(client, key))
            with (
                httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS) as caller,
                caller.stream("POST", "/mcp/", json=call, headers=headers) as response,
            ):
                assert response.status_code == 200
                assert entered.wait(_DEADLINE_SECONDS), "the refresh never started"
            assert disconnect_handled.wait(_DEADLINE_SECONDS), "the server never saw the client go"
            assert refresh_jobs() == []
            release.set()

            _await(lambda: [job["status"] for job in refresh_jobs()] == ["DONE"], "the abandoned refresh")
    assert abandoned[0] == ("reindex_metadata", 7)
