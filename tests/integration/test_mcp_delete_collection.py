"""BE-3 — MCP ``delete_collection`` against the real app: REST's outcomes and texts, and a client that goes away."""
from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from archon_search import constants
from archon_search.server import mcp_disconnect
from archon_search.store import SearchStore
from archon_search.types import IngestJob, JobStatus
from tests.integration._collection_helpers import (
    collections_toml,
    list_entries,
    make_folder,
    persisting,
)
from tests.integration.conftest import (
    ingest_doc,
    make_real_app,
    mcp_headers,
    mcp_initialize,
    mcp_tool_call,
    serve_real_app,
)

pytestmark = pytest.mark.integration

_DEADLINE_SECONDS = 30.0
_POLL_SECONDS = 0.01


def test_mcpDelete_sameOutcomeAndTextsAsRest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    listed = make_folder(tmp_path, "listed")
    team = "a" * 64
    with make_real_app(
        tmp_path, monkeypatch, toml_content=collections_toml([listed]), mcp_enabled=True, namespaces={team: "team"}
    ) as (client, _, key):
        persisting(client, tmp_path, key)
        user = client.portal.call(client.app.state.key_store.create, "default", None, None).token
        for name in ("rest_own", "mcp_own"):
            ingest_doc(client, name, "own text", str(tmp_path / f"{name}.txt"), api_key=key)
        sessions = {token: mcp_initialize(client, token) for token in (key, user, team)}
        store = client.app.state.search_store

        def over_rest(name: str, token: str = key) -> dict[str, Any]:
            return client.delete(f"/collections/{name}", headers={"Authorization": f"Bearer {token}"}).json()

        def over_mcp(name: str, token: str = key) -> dict[str, Any]:
            return mcp_tool_call(client, token, sessions[token], "delete_collection", {"collection": name})

        # "mcp_own" exists, but in the default namespace: the other namespace does not see it.
        for name, token, code in (("nope", key, "not_found"), ("mcp_own", team, "not_found"), ("listed", user, "forbidden")):
            assert over_mcp(name, token) == {"error": over_rest(name, token)["detail"], "code": code}

        with client.portal.wrap_async_context_manager(store.collection_writer("mcp_own", "default")):
            busy_rest, busy_mcp = over_rest("mcp_own"), over_mcp("mcp_own")
        assert busy_mcp == {"error": busy_rest["detail"], "code": busy_rest["code"]}
        assert busy_rest["code"] == "store_busy"
        assert client.app.state.config.collections == [listed]

        assert over_rest("rest_own") == {"name": "rest_own", "deleted": True}
        assert over_mcp("mcp_own", user) == {"name": "mcp_own", "deleted": True}
        assert over_mcp("listed") == {"name": "listed", "deleted": True}
        assert client.app.state.config.collections == []
        assert list_entries(client) == {}
        assert Path(listed, "doc.txt").exists()


@contextmanager
def _pinned_only(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    client.app.state.config.collections = []
    client.app.state.config.pinned_collections = [client.app.state.folder]
    yield


@contextmanager
def _job_in_progress(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    client.app.state.job_store.create_job(
        IngestJob(
            job_id="running-ingest",
            status=JobStatus.RUNNING,
            created_at="2024-01-01T00:00:00Z",
            updated_at="2999-01-01T00:00:00Z",
            namespace="default",
            collection="listed",
        )
    )
    yield


@contextmanager
def _lock_held(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(constants, "INGEST_LOCK_TIMEOUT_S", 0.05)
    lock = client.app.state.search_store.lock_for("listed")
    client.portal.call(lock.acquire)
    try:
        yield
    finally:
        client.portal.call(lock.release)


def _failing(target: str, *, on_store: bool) -> Callable[..., Any]:
    @contextmanager
    def arrange(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        def fail(*args: Any, **kwargs: Any) -> None:
            raise OSError("/secret/store/path")

        async def fail_async(*args: Any, **kwargs: Any) -> None:
            fail()

        if on_store:
            monkeypatch.setattr(client.app.state.search_store, target, fail_async)
        else:
            monkeypatch.setattr(target, fail)
        yield

    return arrange


_BUSY = "collection is busy with another write; retry later"


@pytest.mark.parametrize(
    ("arrange", "code", "mcp_text"),
    [
        pytest.param(_pinned_only, "conflict", None, id="pinned-only"),
        pytest.param(_job_in_progress, "store_busy", None, id="job-in-progress"),
        # Transport-only wording: REST's lock-timeout body names its Retry-After header.
        pytest.param(_lock_held, "store_busy", _BUSY, id="lock-timeout"),
        pytest.param(
            _failing("archon_search.services.collection_registry_service.save_config", on_store=False),
            "config_persist_failed",
            None,
            id="config-persist-failed",
        ),
        pytest.param(_failing("drop_collection", on_store=True), "collection_drop_failed", None, id="drop-failed"),
        pytest.param(_failing("get_collection_meta", on_store=True), "metadata_store_error", None, id="metadata"),
    ],
)
def test_mcpDelete_refusalCodesAndTextsMatchRest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    arrange: Callable[..., Any],
    code: str,
    mcp_text: str | None,
) -> None:
    listed = make_folder(tmp_path, "listed")
    with make_real_app(tmp_path, monkeypatch, toml_content=collections_toml([listed]), mcp_enabled=True) as (
        client, _, key,
    ):
        persisting(client, tmp_path, key)
        client.app.state.folder = listed
        session = mcp_initialize(client, key)

        with arrange(client, monkeypatch):
            rest = client.delete("/collections/listed").json()
            answer = mcp_tool_call(client, key, session, "delete_collection", {"collection": "listed"})

        assert answer == {"error": mcp_text or rest["detail"], "code": code}
        assert rest.get("code", code) == code
        if code == "store_busy" and mcp_text is None:
            assert "running-ingest" in answer["error"]
        assert "/secret" not in answer["error"]


def _await(predicate: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + _DEADLINE_SECONDS
    while not predicate():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(_POLL_SECONDS)


#: The protocol revision whose requests carry no session: the MCP library itself cancels them on a disconnect.
_SESSIONLESS_PROTOCOL = "2026-07-28"


@pytest.mark.parametrize("sessionless", [False, True], ids=["session", "sessionless"])
def test_mcpDelete_disconnectMidCall_completes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sessionless: bool
) -> None:
    entered, release, disconnect_handled = threading.Event(), threading.Event(), threading.Event()
    drop = SearchStore.drop_collection
    handle = mcp_disconnect.CancelMcpToolOnDisconnectMiddleware.__call__
    parse = mcp_disconnect._tool_call
    abandoned: list[tuple[str, int | str] | None] = []

    async def held_drop(self: SearchStore, *args: Any, **kwargs: Any) -> Any:
        entered.set()
        while not release.is_set():
            await asyncio.sleep(_POLL_SECONDS)
        return await drop(self, *args, **kwargs)

    def spy_parse(body: bytes) -> tuple[str, int | str] | None:
        abandoned.append(parse(body))
        return abandoned[-1]

    async def spy_handle(self: Any, scope: Any, receive: Any, send: Any) -> None:
        await handle(self, scope, receive, send)
        # Any cancel the middleware sends has been delivered by the time it returns.
        if abandoned:
            disconnect_handled.set()

    monkeypatch.setattr(SearchStore, "drop_collection", held_drop)
    monkeypatch.setattr(mcp_disconnect, "_tool_call", spy_parse)
    monkeypatch.setattr(mcp_disconnect.CancelMcpToolOnDisconnectMiddleware, "__call__", spy_handle)

    with serve_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (base_url, _, key):
        auth = {"Authorization": f"Bearer {key}"}
        document = tmp_path / "own.txt"
        document.write_text("own text\n")
        with httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS, follow_redirects=True) as client:
            job = client.post("/ingest", json={"collection": "own", "path": str(document)}, headers=auth).json()
            _await(
                lambda: client.get(f"/jobs/{job['job_id']}", headers=auth).json()["status"] == "DONE", "the ingest job"
            )
            call: dict[str, Any] = {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "delete_collection", "arguments": {"collection": "own"}},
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
                    "Mcp-Name": "delete_collection",
                }
            else:
                headers = mcp_headers(key, mcp_initialize(client, key))
            with (
                httpx.Client(base_url=base_url, timeout=_DEADLINE_SECONDS) as caller,
                caller.stream("POST", "/mcp/", json=call, headers=headers) as response,
            ):
                assert response.status_code == 200
                assert entered.wait(_DEADLINE_SECONDS), "the delete never reached the store"
            assert disconnect_handled.wait(_DEADLINE_SECONDS), "the server never saw the client go"
            release.set()

            _await(lambda: client.get("/collections/own", headers=auth).status_code == 404, "the delete to finish")
    assert abandoned == [("delete_collection", 7)]
