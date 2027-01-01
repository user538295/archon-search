"""BE-8 — MCP ``reindex_collection`` against the real app: REST's refusals and visibility, the job and its follow-up,
and a client that goes away."""
from __future__ import annotations

import asyncio
import dataclasses
import functools
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from archon_search.jobs.model import JobStatus
from archon_search.server import mcp_disconnect
from archon_search.services import reindex_service
from archon_search.sync import path_to_collection_name
from tests.integration.conftest import (
    ingest_doc,
    ingest_file_via_path,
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


def _listed_folder(tmp_path: Path, config: Any, name: str) -> tuple[str, list[str]]:
    """Put a folder of two files on the config's collection list; return its collection name and the file paths."""
    folder = tmp_path / name
    folder.mkdir()
    paths = [folder / "a.md", folder / "b.md"]
    for path in paths:
        path.write_text(f"# {path.stem}\n\nText about {name} {path.stem}.\n", encoding="utf-8")
    config.collections.append(str(folder))
    return path_to_collection_name(str(folder)), [str(path) for path in paths]


def test_restAndMcpReindex_sameRefusalsAndVisibility(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A non-admin key may ingest by path only under the operator's roots.
    roots = f"[ingest]\nallowed_roots = ['{tmp_path.resolve()}']\n"
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, toml_content=roots) as (client, config, key):
        state = client.app.state
        ingest_doc(client, "docs", "Some text about retrieval.", "/virtual/docs.txt", api_key=key)
        create_key = functools.partial(state.key_store.create, "tenant", None, None)
        tenant = client.portal.call(create_key).token
        sessions = {token: mcp_initialize(client, token) for token in (key, tenant)}
        session = sessions[tenant]
        folder, files = _listed_folder(tmp_path, config, "listed")
        note = tmp_path / "note.md"
        note.write_text("# note\n\nLoose.\n", encoding="utf-8")

        def rows() -> Any:
            return client.portal.call(state.search_store.get_all_collections_meta)

        def refused(name: str, status: int, code: str, token: str = tenant, error: str | None = None) -> None:
            before = (state.job_store.list(), rows())
            answer = mcp_tool_call(client, token, sessions[token], "reindex_collection", {"collection": name})
            rest = client.post(f"/collections/{name}/reindex", headers={"Authorization": f"Bearer {token}"})

            assert rest.status_code == status, rest.text
            assert answer == {"error": error or rest.json()["detail"], "code": code}
            assert (state.job_store.list(), rows()) == before

        refused("missing", 404, "not_found")
        refused("docs", 404, "not_found")
        refused(folder, 422, "validation_error", key)  # listed, never indexed
        refused(folder, 404, "not_found")  # another namespace has no row to see it by

        ingest_file_via_path(client, "loose", str(note), api_key=tenant)
        refused("loose", 422, "validation_error")  # no source folder, no pending model

        ingest_file_via_path(client, folder, files[0], api_key=tenant)
        [meta] = [row for row in rows() if row.name == folder]
        running = state.job_store.create_reindex(folder, namespace=meta.namespace)
        refresh = state.job_store.create_metadata_reindex(folder, namespace=meta.namespace)
        client.portal.call(
            state.search_store.update_collection_meta,
            dataclasses.replace(meta, reindex_job_id=running.job_id, metadata_reindex_job_id=refresh.job_id),
        )
        refused(folder, 409, "conflict")
        state.job_store.update(running.job_id, status=JobStatus.CANCELLED)
        # MCP has no Retry-After header, so its text does not name one.
        refused(folder, 503, "store_busy", error="collection is busy with another write; retry later")
        state.job_store.update(refresh.job_id, status=JobStatus.DONE)

        # A non-admin key reindexes a collection it sees, on both interfaces.
        ticket = mcp_tool_call(client, tenant, session, "reindex_collection", {"collection": folder})
        assert (ticket["job_type"], ticket["collection"]) == ("reindex", folder)
        wait_for_job_done(client, ticket["job_id"], what="MCP reindex")
        rest = client.post(f"/collections/{folder}/reindex", headers={"Authorization": f"Bearer {tenant}"})
        assert rest.status_code == 202, rest.text
        wait_for_job_done(client, rest.json()["job_id"], what="REST reindex")


@pytest.mark.parametrize("sessionless", [False, True], ids=["session", "sessionless"])
def test_mcpReindex_jobFollowedByGetJob_disconnectCompletes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sessionless: bool
) -> None:
    # Held before the job exists: a cancelled tool would never create it.
    hold, entered, release = threading.Event(), threading.Event(), threading.Event()
    lookup = reindex_service.lookup_visible

    async def held_lookup(*args: Any, **kwargs: Any) -> Any:
        if hold.is_set():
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
        parsed = parse(body)
        if hold.is_set():
            abandoned.append(parsed)
        return parsed

    async def spy_handle(self: Any, scope: Any, receive: Any, send: Any) -> None:
        await handle(self, scope, receive, send)
        # Any cancel the middleware sends has been delivered by the time it returns.
        if abandoned:
            disconnect_handled.set()

    monkeypatch.setattr(mcp_disconnect, "_tool_call", spy_parse)
    monkeypatch.setattr(mcp_disconnect.CancelMcpToolOnDisconnectMiddleware, "__call__", spy_handle)

    with serve_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (base_url, config, key):
        auth = {"Authorization": f"Bearer {key}"}
        name, files = _listed_folder(tmp_path, config, "listed")
        with httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS, follow_redirects=True) as client:
            for path in files:
                ingest_file_via_path(client, name, path, api_key=key)
            session = mcp_initialize(client, key)

            def reindex_jobs() -> list[dict[str, Any]]:
                items = client.get("/jobs", headers=auth).json()["items"]
                return [job for job in items if job["job_type"] == "reindex"]

            def ended(count: int) -> None:
                deadline = time.monotonic() + _DEADLINE_SECONDS
                while [job["status"] for job in reindex_jobs()] != ["DONE"] * count:
                    assert time.monotonic() < deadline, f"timed out waiting for reindex jobs: {reindex_jobs()}"
                    time.sleep(_POLL_SECONDS)

            ticket = mcp_tool_call(client, key, session, "reindex_collection", {"collection": name})
            assert (ticket["status"], ticket["job_type"], ticket["collection"]) == ("PENDING", "reindex", name)
            ended(1)
            job = mcp_tool_call(client, key, session, "get_job", {"job_id": ticket["job_id"]})
            assert (job["status"], job["result"]) == ("DONE", {"unit": "files", "succeeded": 2, "failed": 0})

            params: dict[str, Any] = {"name": "reindex_collection", "arguments": {"collection": name}}
            if sessionless:
                call, headers = mcp_sessionless_request(key, params, 7)
            else:
                call = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": params}
                headers = mcp_headers(key, session)
            hold.set()
            with (
                httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS) as caller,
                caller.stream("POST", "/mcp/", json=call, headers=headers) as response,
            ):
                assert response.status_code == 200
                assert entered.wait(_DEADLINE_SECONDS), "the reindex never started"
            assert disconnect_handled.wait(_DEADLINE_SECONDS), "the server never saw the client go"
            assert len(reindex_jobs()) == 1
            release.set()

            ended(2)
    assert abandoned[0] == ("reindex_collection", 7)
