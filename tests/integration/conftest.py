"""Shared helpers for integration and e2e tests.

New file — do NOT modify the existing ``tests/conftest.py``.

``make_real_app`` is a context manager that yields ``(TestClient, config,
api_key)`` backed by real ``SearchStore`` + ``SearchPipeline`` in
``tmp_path``.  All env vars are set via ``monkeypatch`` so they auto-revert
after each test.  Usage::

    with make_real_app(tmp_path, monkeypatch) as (client, cfg, api_key):
        ...

``serve_real_app`` yields ``(base_url, config, api_key)`` of the same app behind a real uvicorn socket
(``tests/_uvicorn_server.py``), for tests that must close a real connection mid-request.

``ingest_doc`` POSTs to /ingest and polls GET /jobs/{id} until done.

``search`` POSTs to /search and returns the result items.

``make_real_pipeline`` creates an async store+pipeline pair for tests that
call async pipeline/store methods directly without going through TestClient.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import sys
import threading
import time
import types
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search.paths import GRAPH_NER_MODEL_NAME, GRAPH_NER_MODEL_REVISION

# Resolved once at import time, before any test's monkeypatch overrides
# ARCHON_SEARCH_DATA_DIR — this is the real, developer-machine cache location a
# one-off `GLiNER.from_pretrained(..., cache_dir=get_graph_models_dir())` run
# populates. Every graph_enabled=True make_real_app() call isolates
# ARCHON_SEARCH_DATA_DIR under tmp_path, so without this every such test would
# re-download the ~1.2GB checkpoint from Hugging Face from scratch.
_GRAPH_MODEL_SEGMENT = f"{GRAPH_NER_MODEL_NAME.replace('/', '--')}-{GRAPH_NER_MODEL_REVISION}"
_SHARED_GRAPH_MODEL_CACHE = Path.home() / ".archon-search" / "models" / "graph" / _GRAPH_MODEL_SEGMENT

#: File name of the ``make_real_app`` job store, under the test's ``tmp_path``.
JOBS_FILE_NAME = "jobs.json"

#: Private data-dir subdirectory of ``make_real_app``: ingest refuses paths under the data dir, so corpora live beside it.
REAL_APP_DATA_SUBDIR = "data"

#: Job scheduler tick of a ``make_real_app`` app, in seconds (production: 5).
REAL_APP_SCHEDULER_TICK_SECONDS = 0.1


def _reuse_shared_graph_model_cache(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Symlink the pre-downloaded GLiNER checkpoint into a graph-enabled test's
    data directory, so GLiNER.from_pretrained finds it locally instead of
    re-downloading it. No-op when the shared cache isn't present on this
    machine — those tests still hit the network exactly as before. Only called
    for graph_enabled=True callers, never for the general tmp_path used by
    every other test in the suite.
    """
    if not _SHARED_GRAPH_MODEL_CACHE.is_dir():
        return
    target_dir = data_dir / "models" / "graph"
    target_dir.mkdir(parents=True, exist_ok=True)
    link = target_dir / _GRAPH_MODEL_SEGMENT
    if not link.is_symlink():  # a second app over the same data directory: a restart
        link.symlink_to(_SHARED_GRAPH_MODEL_CACHE, target_is_directory=True)
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")


@pytest.fixture(autouse=True)
def _stub_anthropic_module(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real anthropic package is an optional extra (the dev group installs it, but every integration test gets a stub
    module instead, so none depends on it). create_app's
    provider guard (_check_provider_deps) imports it when anthropic-backed
    HyDE/RAG Fusion is enabled, so provide a bare stub for every integration test
    (make_real_app enables features with the default anthropic provider). No
    integration test asserts anthropic-absence behavior — those unit tests live
    in tests/test_extra_install_hints.py / tests/test_rag_fusion.py and are unaffected.

    The stub replaces the module the session guard `_block_model_providers`
    patched, so it carries the same refusal: AnthropicClient builds
    ``anthropic.AsyncAnthropic`` on its first call, and a test that reaches it
    either patches that attribute (which needs it to exist) or gets the
    refusal, never a real endpoint. AnthropicClient maps every error through
    the three exception classes below, so the refusal reaches the caller as an
    LlmCallFailure and not as an AttributeError of the stub."""
    from tests._model_host_guard import ANTHROPIC_REFUSAL

    stub = types.ModuleType("anthropic")
    stub.APIError = type("APIError", (Exception,), {})  # type: ignore[attr-defined]
    stub.APIConnectionError = type("APIConnectionError", (stub.APIError,), {})  # type: ignore[attr-defined]
    stub.APITimeoutError = type("APITimeoutError", (stub.APIConnectionError,), {})  # type: ignore[attr-defined]
    stub.APIStatusError = type("APIStatusError", (stub.APIError,), {})  # type: ignore[attr-defined]

    def _refuse_async_anthropic(*args: object, **kwargs: object) -> None:
        raise RuntimeError(ANTHROPIC_REFUSAL)

    stub.AsyncAnthropic = _refuse_async_anthropic  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "anthropic", stub)


def _assemble_real_app(
    tmp_path,
    monkeypatch,
    *,
    backup_enabled: bool = False,
    maintenance_enabled: bool = False,
    mcp_enabled: bool = False,
    telemetry_enabled: bool = False,
    hash_doc_ids_enabled: bool = False,
    namespaces: dict[str, str] | None = None,
    hyde_enabled: bool = False,
    rag_fusion_enabled: bool = False,
    max_fanout: int | None = None,
    top_k_max: int | None = None,
    toml_content: str | None = None,
    graph_enabled: bool = False,
    openai_shim_enabled: bool = False,
) -> tuple[Any, Any, str]:
    """Build the real app over real stores in ``tmp_path`` and return ``(app, config, api_key)``, not yet started.

    The shared half of ``make_real_app`` (in-process ``TestClient``) and ``serve_real_app`` (a real uvicorn socket); see
    ``make_real_app`` for what each option does.
    """
    import secrets

    from archon_search.config import SearchConfig, load_config
    from archon_search.jobs.scheduler import JobScheduler
    from archon_search.jobs.store import JobStore
    from archon_search.server.app import create_app

    if toml_content is not None and (max_fanout is not None or top_k_max is not None):
        raise ValueError(
            "Pass toml_content OR max_fanout/top_k_max kwargs, not both. "
            "Encode the values inside the TOML string instead."
        )

    api_key = secrets.token_hex(32)
    # Env vars must be set before load_config so _apply_env_overrides picks them up.
    # The data dir is a private subdirectory: ingest refuses paths under it, and tests write their corpora in
    # ``tmp_path`` itself.
    data_dir = tmp_path / REAL_APP_DATA_SUBDIR
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ARCHON_SEARCH_DATA_DIR", str(data_dir))
    monkeypatch.setenv("ARCHON_SEARCH_API_KEY", api_key)

    if toml_content is not None:
        toml_path = tmp_path / "archon-search.toml"
        toml_path.write_text(toml_content, encoding="utf-8")
        cfg = load_config(path=toml_path)
    else:
        cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "db")
    cfg.backup.interval_hours = 0  # disabled by default; trigger loop self-exits immediately
    # MCP is mounted only when explicitly requested; default off keeps unrelated
    # integration tests fast and avoids the FastMCP session-manager startup cost.
    cfg.mcp.enabled = mcp_enabled
    # Always point telemetry log_dir to tmp_path so any accidental write is caught
    # in the test's temp dir, not the developer's home directory.
    cfg.telemetry.log_dir = str(tmp_path / "search-logs")

    if backup_enabled:
        cfg.backup.interval_hours = 1
        cfg.backup.output_dir = str(tmp_path / "backups")

    if maintenance_enabled:
        cfg.maintenance.interval_hours = 1  # enabled; manual trigger still fires immediately

    cfg.telemetry.enabled = telemetry_enabled
    if hash_doc_ids_enabled:
        cfg.telemetry.hash_doc_ids = True

    if namespaces is not None:
        cfg.namespaces = namespaces
        # A namespace token is a non-admin key: it may ingest a server path only when the operator set
        # ``[ingest].allowed_roots``. Tests write their corpora in ``tmp_path``, so that is the root.
        if not cfg.ingest.allowed_roots:
            cfg.ingest.allowed_roots = [str(tmp_path)]

    if hyde_enabled:
        cfg.hyde.enabled = True

    if rag_fusion_enabled:
        cfg.rag_fusion.enabled = True

    if max_fanout is not None:
        cfg.max_fanout = max_fanout

    if top_k_max is not None:
        cfg.top_k_max = top_k_max

    if graph_enabled:
        cfg.graph.enabled = True
        _reuse_shared_graph_model_cache(data_dir, monkeypatch)

    if openai_shim_enabled:
        cfg.openai_shim.enabled = True

    job_store = JobStore(path=tmp_path / JOBS_FILE_NAME)
    scheduler = JobScheduler(
        store=job_store,
        max_concurrent=cfg.jobs.max_concurrent_bulk,
        dispatch_fn=lambda job: None,  # replaced in lifespan startup
        # A queued job (export, import, migration, ...) starts on the next tick, 5 s apart in production.
        tick_seconds=REAL_APP_SCHEDULER_TICK_SECONDS,
    )

    return create_app(cfg, job_store, scheduler=scheduler), cfg, api_key


@contextmanager
def make_real_app(
    tmp_path,
    monkeypatch,
    *,
    backup_enabled: bool = False,
    maintenance_enabled: bool = False,
    mcp_enabled: bool = False,
    telemetry_enabled: bool = False,
    hash_doc_ids_enabled: bool = False,
    namespaces: dict[str, str] | None = None,
    hyde_enabled: bool = False,
    rag_fusion_enabled: bool = False,
    max_fanout: int | None = None,
    top_k_max: int | None = None,
    toml_content: str | None = None,
    graph_enabled: bool = False,
    openai_shim_enabled: bool = False,
    raise_server_exceptions: bool = True,
) -> Iterator[tuple[TestClient, Any, str]]:
    """Context manager yielding ``(TestClient, config, api_key)`` backed by real store+pipeline.

    Uses ``monkeypatch.setenv`` for env vars so they auto-revert after each test.
    Pass ``backup_enabled=True`` only in Task 2.2 backup tests.
    Pass ``maintenance_enabled=True`` to enable the MaintenanceLoop with interval_hours=1.
    Pass ``telemetry_enabled=True`` to enable the TelemetryWriter (writes JSONL to
    ``tmp_path/search-logs/``).  The log_dir is always set to ``tmp_path/search-logs``
    so any accidental write in a disabled-telemetry test is caught in the temp dir.
    Pass ``hash_doc_ids_enabled=True`` to enable HMAC hashing of result_doc_ids in telemetry
    (D8 / BE-4). Requires ``telemetry_enabled=True`` to produce JSONL output.
    Pass ``namespaces={'key_hex': 'ns-name', ...}`` for multi-namespace tests.
    Pass ``hyde_enabled=True`` to enable HyDE in config (E0b / BE-8, T-3).
    Pass ``rag_fusion_enabled=True`` to enable RAG Fusion in config (E0b / BE-8, T-3).
    Pass ``toml_content='[section]\\nkey = value\\n'`` to exercise the full TOML loading path
    (write TOML → load_config(path) → create_app).  Env vars are set before load_config so
    ARCHON_SEARCH_API_KEY is picked up by _apply_env_overrides.  Note: db_path and
    telemetry.log_dir are always force-overridden after load_config by this helper so
    test isolation is guaranteed regardless of what TOML specifies.
    Cannot be combined with ``max_fanout`` / ``top_k_max`` kwargs; pass those values via
    the TOML string instead.
    Pass ``graph_enabled=True`` to enable the graph feature (``config.graph.enabled=True``).
    Callers must patch gliner in sys.modules BEFORE entering the context manager (create_app
    calls _check_graph_deps which imports gliner synchronously).
    Pass ``raise_server_exceptions=False`` to receive an unhandled route exception as a 500
    response instead of having the TestClient re-raise it.
    The TestClient lifespan (startup + shutdown) is managed by the context block.
    """
    app, cfg, api_key = _assemble_real_app(
        tmp_path,
        monkeypatch,
        backup_enabled=backup_enabled,
        maintenance_enabled=maintenance_enabled,
        mcp_enabled=mcp_enabled,
        telemetry_enabled=telemetry_enabled,
        hash_doc_ids_enabled=hash_doc_ids_enabled,
        namespaces=namespaces,
        hyde_enabled=hyde_enabled,
        rag_fusion_enabled=rag_fusion_enabled,
        max_fanout=max_fanout,
        top_k_max=top_k_max,
        toml_content=toml_content,
        graph_enabled=graph_enabled,
        openai_shim_enabled=openai_shim_enabled,
    )
    with TestClient(app, raise_server_exceptions=raise_server_exceptions) as client:
        _await_startup_sync(app)
        yield client, cfg, api_key


@contextmanager
def serve_real_app(
    tmp_path,
    monkeypatch,
    *,
    toml_content: str | None = None,
    mcp_enabled: bool = False,
    namespaces: dict[str, str] | None = None,
) -> Iterator[tuple[str, Any, str]]:
    """Context manager yielding ``(base_url, config, api_key)`` of the real app on a real uvicorn socket.

    The same real store+pipeline as ``make_real_app``, but behind ``tests/_uvicorn_server.py``: a test can close a real
    connection mid-request, which an in-process ``TestClient`` cannot. Talk to it with ``httpx`` (loopback only; the
    session guard refuses anything else) or a raw socket. ``toml_content``, ``mcp_enabled`` and ``namespaces`` mean what
    they do for ``make_real_app``.
    """
    from tests._uvicorn_server import LOOPBACK, serving

    app, cfg, api_key = _assemble_real_app(
        tmp_path, monkeypatch, mcp_enabled=mcp_enabled, toml_content=toml_content, namespaces=namespaces
    )
    with serving(app) as port:
        _await_startup_sync(app)
        yield f"http://{LOOPBACK}:{port}", cfg, api_key


def _await_startup_sync(app, timeout_s: float = 30.0) -> None:
    """Block until the lifespan's background startup sync has finished.

    The lifespan hands ``collection_sync.sync()`` to ``asyncio.create_task`` so uvicorn
    can bind the port immediately. That makes the sync concurrent with the first
    requests, which every integration test would otherwise race — the sync ingests the
    same configured directories the tests ingest explicitly. The task lives on
    TestClient's portal-thread loop, so it cannot be awaited from here; poll ``.done()``.
    """
    task = getattr(app.state, "_startup_sync_task", None)
    if task is None:
        return
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if task.done():
            return
        time.sleep(0.01)
    raise TimeoutError(f"startup sync did not finish within {timeout_s}s")


def ingest_doc(
    client: TestClient,
    col: str,
    text: str,
    path: str,
    *,
    api_key: str,
    timeout_s: float = 10.0,
    extra_headers: dict[str, str] | None = None,
) -> str:
    """POST /ingest with inline documents, poll until done. Returns job_id.

    The ``documents`` payload is really ingested (``SearchPipeline.ingest_documents``):
    ``path`` here is the document's logical source path and need not exist on disk,
    but the route requires it to be absolute and ``..``-free (400 otherwise).
    """
    headers = {"Authorization": f"Bearer {api_key}"}
    if extra_headers:
        headers.update(extra_headers)
    body = {
        "collection": col,
        "documents": [{"text": text, "source_path": path}],
    }
    resp = client.post("/ingest", json=body, headers=headers)
    assert resp.status_code == 202, f"ingest POST failed: {resp.status_code} {resp.text}"
    job_id = resp.json()["job_id"]

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        r = client.get(f"/jobs/{job_id}", headers=headers)
        assert r.status_code == 200
        status = r.json()["status"]
        if status == "DONE":
            return job_id
        if status == "FAILED":
            pytest.fail(f"ingest job failed (job_id={job_id}): {r.json()}")
        time.sleep(0.1)
    pytest.fail(f"ingest did not complete in {timeout_s}s (job_id={job_id})")


def ingest_file_via_path(
    client: TestClient,
    col: str,
    file_path: str,
    *,
    api_key: str,
    timeout_s: float = 10.0,
    extra_headers: dict[str, str] | None = None,
) -> str:
    """POST /ingest with a file path, poll until done. Returns job_id."""
    headers = {"Authorization": f"Bearer {api_key}"}
    if extra_headers:
        headers.update(extra_headers)
    body = {"collection": col, "path": file_path}
    resp = client.post("/ingest", json=body, headers=headers)
    assert resp.status_code == 202, f"ingest POST failed: {resp.status_code} {resp.text}"
    job_id = resp.json()["job_id"]

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        r = client.get(f"/jobs/{job_id}", headers=headers)
        assert r.status_code == 200
        status = r.json()["status"]
        if status == "DONE":
            return job_id
        if status == "FAILED":
            pytest.fail(f"ingest job failed (job_id={job_id}): {r.json()}")
        time.sleep(0.1)
    pytest.fail(f"ingest did not complete in {timeout_s}s (job_id={job_id})")


_JOB_POLL_INTERVAL_S = 0.05


def wait_for_job_done(client: TestClient, job_id: str, *, what: str, timeout_s: float = 30.0) -> Any:
    """Poll the app's job store until *job_id* is terminal; fail unless it is DONE. Returns the job.

    Reads ``app.state.job_store`` directly rather than ``GET /jobs/{id}``: the test needs
    the job object (``result``, ``error``) and the store is what that route serves, so
    polling it skips per-poll auth and serialization without changing what is observed.
    """
    from archon_search.jobs.store import _TERMINAL_STATUSES
    from archon_search.types import JobStatus

    job_store = client.app.state.job_store
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        job = job_store.get(job_id)
        if job is not None and job.status in _TERMINAL_STATUSES:
            if job.status != JobStatus.DONE:
                pytest.fail(f"{what} job {job_id} ended in {job.status}: {job.error}")
            return job
        time.sleep(_JOB_POLL_INTERVAL_S)
    pytest.fail(f"{what} job {job_id} did not reach a terminal status in {timeout_s}s")


_MAINTENANCE_POLL_INTERVAL_S = 0.1
#: Generous: a triggered pass sweeps every collection, and a loaded parallel run slows each one.
_MAINTENANCE_WAIT_TIMEOUT_S = 30.0


def _maintenance_block(client: TestClient, headers: dict[str, str]) -> dict[str, Any]:
    """The ``maintenance`` block of GET /status (empty when the loop is absent)."""
    status = client.get("/status", headers=headers)
    assert status.status_code == 200, f"GET /status failed: {status.status_code} {status.text}"
    return status.json().get("maintenance") or {}


def _is_newer_run(run_at: str | None, previous_run_at: str | None) -> bool:
    """Whether the pass that wrote *run_at* started after the one that wrote *previous_run_at*."""
    if run_at is None:
        return False
    if previous_run_at is None:
        return True
    return datetime.fromisoformat(run_at) > datetime.fromisoformat(previous_run_at)


def trigger_maintenance_and_wait_for_orphans(
    client: TestClient, col: str, *, api_key: str, timeout_s: float = _MAINTENANCE_WAIT_TIMEOUT_S
) -> tuple[dict[str, Any], dict[str, Any]]:
    """POST /maintenance/trigger, then poll GET /status for a pass newer than the pre-trigger one.

    The loop exposes no completion signal for a triggered pass, so the status surface it writes is polled
    until ``maintenance.last_run_at`` moves past its pre-trigger value and *col* reports
    ``orphans_removed_last_run`` > 0 — an earlier pass's health entry never satisfies the wait.
    Returns *col*'s ``collection_health`` entry and the whole ``maintenance`` block; fails on timeout.
    """
    headers = {"Authorization": f"Bearer {api_key}"}
    previous_run_at = _maintenance_block(client, headers).get("last_run_at")
    trigger = client.post("/maintenance/trigger", headers=headers)
    assert trigger.status_code == 202, f"trigger failed: {trigger.status_code} {trigger.text}"
    assert trigger.json().get("status") == "triggered", trigger.json()

    deadline = time.monotonic() + timeout_s
    maintenance_block: dict[str, Any] = {}
    while time.monotonic() < deadline:
        maintenance_block = _maintenance_block(client, headers)
        if not _is_newer_run(maintenance_block.get("last_run_at"), previous_run_at):
            time.sleep(_MAINTENANCE_POLL_INTERVAL_S)
            continue
        for entry in maintenance_block.get("collection_health", []):
            if entry.get("collection") == col and entry.get("orphans_removed_last_run", 0) > 0:
                return entry, maintenance_block
        time.sleep(_MAINTENANCE_POLL_INTERVAL_S)
    pytest.fail(f"no orphan removed from {col!r} within {timeout_s}s; last maintenance block: {maintenance_block}")


def search(
    client: TestClient,
    col: str,
    query: str,
    *,
    api_key: str,
    **filters: Any,
) -> list[dict]:
    """POST /search, assert 200, return items."""
    headers = {"Authorization": f"Bearer {api_key}"}
    body: dict[str, Any] = {"collection": col, "query": query}
    if filters:
        body["filters"] = filters
    resp = client.post("/search", json=body, headers=headers)
    assert resp.status_code == 200, f"search failed: {resp.status_code} {resp.text}"
    return resp.json()["results"]


async def make_real_pipeline(tmp_path, monkeypatch, *, graph_store=None):
    """Create a real SearchStore + SearchPipeline for async pipeline tests.

    Callers must be ``async def`` and call ``await make_real_pipeline(...)``.
    Returns ``(store, pipeline)``. ``graph_store`` is passed to ``SearchPipeline`` (default: no graph).

    Uses stub embedder (same stubs as the test suite's ``install_stubs()``).
    Calls ``await store.connect()`` before returning — missing this is the
    most likely failure since ``SearchStore`` raises ``RuntimeError("not
    connected")`` without it.
    """
    from archon_search.chunker import DocumentChunker
    from archon_search.embedder import Embedder
    from archon_search.parser import DocumentParser
    from archon_search.pipeline import SearchPipeline
    from archon_search.reranker import Reranker
    from archon_search.store import SearchStore

    monkeypatch.setenv("ARCHON_SEARCH_DATA_DIR", str(tmp_path))

    store = SearchStore(str(tmp_path / "db"))
    await store.connect()

    class _MockEmbedderBackend:
        model_name: str = "mock-embedder"
        is_warm: bool = False

        def encode(self, texts: list[str]) -> list[list[float]]:
            return [[0.1, 0.2, 0.3, 0.4] for _ in texts]

    class _MockRerankerBackend:
        is_warm: bool = False

        def predict(self, pairs: list[tuple[str, str]]) -> list[float]:
            return [0.5] * len(pairs)

    pipeline = SearchPipeline(
        store=store,
        embedder=Embedder(_MockEmbedderBackend()),
        reranker=Reranker(_MockRerankerBackend()),
        chunker=DocumentChunker(chunk_size=128),
        parser=DocumentParser(),
        top_k_retrieve=10,
        top_k_return=5,
        graph_store=graph_store,
    )
    return store, pipeline


# ---------------------------------------------------------------------------
# Graph-engine stub helpers — used by graph-related e2e tests (T-1..T-4).
# ---------------------------------------------------------------------------


def install_graph_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub the gliner-backed extraction engine to recognize entity names.

    Recognises: "Alice" → person, "Bob" → person, "Google" → concept — only
    where the name literally occurs in a chunk's text (content-aware).

    Must be called BEFORE make_real_app(graph_enabled=True): it patches the
    class GraphExtractor.__init__ constructs, so it must run before that
    construction.

    Usage::
        install_graph_stub(monkeypatch)
        with make_real_app(..., graph_enabled=True) as (client, cfg, api_key):
            ...
    """
    from tests._graph_engine_stub import install_graph_engine_stub

    install_graph_engine_stub(
        monkeypatch,
        entities=[("Alice", "person"), ("Bob", "person"), ("Google", "concept")],
        content_aware=True,
    )


# ---------------------------------------------------------------------------
# MCP JSON-RPC test-client helpers — generic across fixtures/tool names, used
# by graph-related e2e tests (e.g. T-3's graph_impact e2e test).
# ---------------------------------------------------------------------------


def mcp_headers(token: str, session_id: str | None = None) -> dict:
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if session_id is not None:
        headers["mcp-session-id"] = session_id
    return headers


def mcp_tool_descriptions(client: TestClient, token: str, session_id: str) -> dict[str, str]:
    """``tools/list`` of the MCP mount, parsed from its SSE answer: ``{tool name: description}``."""
    listed = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        headers=mcp_headers(token, session_id),
    )
    data = [line[5:] for line in listed.text.split("\n") if line.startswith("data:")]
    return {tool["name"]: tool.get("description", "") for tool in json.loads(data[-1])["result"]["tools"]}


def mcp_initialize(client: TestClient, token: str) -> str:
    resp = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "integration-test", "version": "1.0"},
            },
        },
        headers=mcp_headers(token),
    )
    assert resp.status_code == 200, f"MCP initialize failed: {resp.status_code} {resp.text[:300]}"
    session_id = resp.headers.get("mcp-session-id")
    assert session_id is not None, "MCP initialize did not return mcp-session-id header"

    resp = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        headers=mcp_headers(token, session_id),
    )
    assert resp.status_code in (200, 202), (
        f"MCP notifications/initialized failed: {resp.status_code} {resp.text[:300]}"
    )
    return session_id


def mcp_tool_call(
    client: TestClient, token: str, session_id: str, tool_name: str, arguments: dict
) -> dict:
    resp = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        },
        headers=mcp_headers(token, session_id),
    )
    assert resp.status_code == 200, (
        f"MCP tools/call {tool_name} failed: {resp.status_code} {resp.text[:300]}"
    )
    data_lines = [
        line[5:].strip() for line in resp.text.split("\n") if line.startswith("data:")
    ]
    assert data_lines, f"No data: line in SSE response for {tool_name}: {resp.text[:300]!r}"
    body = json.loads(data_lines[-1])
    assert body.get("jsonrpc") == "2.0"

    rpc_result = body.get("result", {})
    assert not rpc_result.get("isError"), f"Tool '{tool_name}' returned isError: {rpc_result!r}"
    content = rpc_result.get("content", [])
    assert content, f"Tool '{tool_name}' returned empty content list: {rpc_result!r}"
    text = content[0].get("text", "")
    assert text, f"Tool '{tool_name}' returned empty text: {content!r}"
    return json.loads(text)


def install_k8s_synonym_graph_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub the gliner-backed extraction engine for K8s/Kubernetes synonym e2e tests.

    Returns "K8s" (label "system") only when "K8s" appears in text.
    Returns "Kubernetes" (label "system") only when "Kubernetes" appears.
    Both entities get the same entity_type so SynonymDetector groups them together.
    The engine's own label ("system") is set directly — there is no mapping
    table. Must be called BEFORE make_real_app(graph_enabled=True): it patches
    the class GraphExtractor.__init__ constructs, so it must run before that
    construction.

    Used by T-1 (synonym_search_e2e), T-2 (alias_file_manual_synonym_edge), and
    T-3 (health_metrics_synonym_e2e).

    Usage::
        install_k8s_synonym_graph_stub(monkeypatch)
        with make_real_app(..., graph_enabled=True) as (client, cfg, api_key):
            ...
    """
    from tests._graph_engine_stub import install_graph_engine_stub

    install_graph_engine_stub(
        monkeypatch,
        entities=[("K8s", "system"), ("Kubernetes", "system")],
        content_aware=True,
    )


# ---------------------------------------------------------------------------
# Holding a write, and an MCP caller that goes away mid-call (real-socket e2e tests).
# ---------------------------------------------------------------------------

_HELD_POLL_SECONDS = 0.05
#: The MCP protocol that has no sessions: each request carries its version, and a disconnect cancels the tool.
MCP_SESSIONLESS_PROTOCOL = "2026-07-28"


def hold_pipeline_write(
    monkeypatch: pytest.MonkeyPatch, method: str, number: int = 1
) -> tuple[threading.Event, threading.Event]:
    """Stop the *number*-th ``SearchPipeline.<method>`` call from now until the second event is set; the first event says
    the call is held."""
    from archon_search.pipeline import SearchPipeline

    entered, release = threading.Event(), threading.Event()
    write = getattr(SearchPipeline, method)
    calls = itertools.count(1)

    async def held_write(self: SearchPipeline, *args: Any, **kwargs: Any) -> Any:
        if next(calls) == number:
            entered.set()
            while not release.is_set():
                await asyncio.sleep(_HELD_POLL_SECONDS)
        return await write(self, *args, **kwargs)

    monkeypatch.setattr(SearchPipeline, method, held_write)
    return entered, release


def signal_sessionless_call_end(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Set when the server is through with a sessionless ``tools/call``, any cancel of its tool delivered.

    Only those requests carry ``Mcp-Name``.
    """
    from archon_search.server.mcp_disconnect import CancelMcpToolOnDisconnectMiddleware

    ended = threading.Event()
    handle = CancelMcpToolOnDisconnectMiddleware.__call__

    async def spy(self: Any, scope: Any, receive: Any, send: Any) -> None:
        await handle(self, scope, receive, send)
        if any(name == b"mcp-name" for name, _ in scope.get("headers", ())):
            ended.set()

    monkeypatch.setattr(CancelMcpToolOnDisconnectMiddleware, "__call__", spy)
    return ended


def mcp_sessionless_request(token: str, params: dict[str, Any], request_id: int) -> tuple[dict, dict]:
    """``(body, headers)`` of one sessionless ``tools/call`` with *params* (``name``, ``arguments``, ``_meta``)."""
    meta = {
        **params.get("_meta", {}),
        "io.modelcontextprotocol/protocolVersion": MCP_SESSIONLESS_PROTOCOL,
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    body = {"jsonrpc": "2.0", "id": request_id, "method": "tools/call", "params": {**params, "_meta": meta}}
    headers = {
        **mcp_headers(token),
        "MCP-Protocol-Version": MCP_SESSIONLESS_PROTOCOL,
        "Mcp-Method": "tools/call",
        "Mcp-Name": params["name"],
    }
    return body, headers
