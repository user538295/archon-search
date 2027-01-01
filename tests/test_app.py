"""Tests for FastAPI app factory ."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI

from archon_search.config import SearchConfig
from archon_search.jobs.store import JobStore
from archon_search.model_switch_store import ModelSwitchStore
from archon_search.server.app import create_app
from archon_search.sync import path_to_collection_name


@pytest.fixture(autouse=True)
def _stub_anthropic_module(monkeypatch: pytest.MonkeyPatch) -> None:
    """anthropic is an optional extra absent from the test env. create_app's
    provider guard (_check_provider_deps) now imports it when anthropic-backed
    HyDE/RAG Fusion is enabled, so provide a bare stub for these startup-path
    tests. No test in this file asserts anthropic-absence behavior."""
    import sys
    import types
    stub = types.ModuleType("anthropic")
    monkeypatch.setitem(sys.modules, "anthropic", stub)


@pytest.fixture
def config(tmp_path: Path) -> SearchConfig:
    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    return cfg


@pytest.fixture
def job_store(tmp_path: Path) -> JobStore:
    return JobStore(path=tmp_path / "jobs.json")


#: Default ceiling for ``wait_for_warmup`` and ``wait_for_models_check_to_settle`` —
#: only a broken build reaches it, so it is sized for a loaded xdist host, not the happy path.
MODELS_CHECK_SETTLE_TIMEOUT_SECONDS = 30.0

#: Poll interval while waiting for the lifespan's warm-up and validation tasks.
_MODELS_CHECK_POLL_INTERVAL_SECONDS = 0.01


def wait_for_warmup(app: FastAPI, timeout: float = MODELS_CHECK_SETTLE_TIMEOUT_SECONDS) -> None:
    """Block the calling thread until the backgrounded model warm-up has finished.

    The lifespan hands warm-up to ``asyncio.create_task`` so lifespan startup
    returns immediately (uvicorn binds the port only afterwards), which means its
    effects are not observable the moment ``TestClient.__enter__`` returns. The
    task runs on the TestClient portal thread's loop, so it cannot be awaited from
    here — poll it instead.
    """
    import time

    task = getattr(app.state, "_warmup_task", None)
    assert task is not None, (
        "warm-up task was never created — the asyncio.create_task() call was "
        "removed from the lifespan"
    )
    deadline = time.monotonic() + timeout
    while not task.done() and time.monotonic() < deadline:
        time.sleep(_MODELS_CHECK_POLL_INTERVAL_SECONDS)
    assert task.done(), "model warm-up task did not finish within the timeout"


def wait_for_models_check_to_settle(
    app: FastAPI, timeout: float = MODELS_CHECK_SETTLE_TIMEOUT_SECONDS
) -> None:
    """Block until ``checks.models`` can leave ``pending``: warm-up settled AND a
    ``model_validation`` result stored.

    ``/ready`` answers ``503`` while ``checks.models`` is pending, which lasts until both
    the lifespan's background warm-up and its background model validation finish (S631).
    Neither is awaited by the lifespan, so a test asserting on any other readiness
    signal must let both settle first or it asserts on a race. Both tasks run on the
    TestClient portal thread's loop, so poll from here instead of awaiting.

    Raises ``AssertionError`` naming whichever of the two did not settle in time.
    """
    import time

    from archon_search.server.schemas import WarmupResult

    deadline = time.monotonic() + timeout
    while True:
        warmup_settled = getattr(app.state, "warmup_result", None) != WarmupResult.PENDING
        validation_stored = getattr(app.state, "model_validation", None) is not None
        if warmup_settled and validation_stored:
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(_MODELS_CHECK_POLL_INTERVAL_SECONDS)
    unsettled = [
        name
        for name, settled in (
            ("model warm-up", warmup_settled),
            ("model validation", validation_stored),
        )
        if not settled
    ]
    raise AssertionError(f"{' and '.join(unsettled)} did not settle within {timeout}s")


def test_create_app_returns_fastapi_instance(config: SearchConfig, job_store: JobStore) -> None:
    app = create_app(config, job_store)
    assert isinstance(app, FastAPI)


def test_app_state_has_config(config: SearchConfig, job_store: JobStore) -> None:
    app = create_app(config, job_store)
    assert app.state.config is config


def test_app_state_has_job_store(config: SearchConfig, job_store: JobStore) -> None:
    app = create_app(config, job_store)
    assert app.state.job_store is job_store


def test_app_title_is_archon_search(config: SearchConfig, job_store: JobStore) -> None:
    app = create_app(config, job_store)
    assert app.title == "archon-search"


# ---------------------------------------------------------------------------
# server startup collection derivation 
# ---------------------------------------------------------------------------


def test_server_main_derives_collection_from_history_dir() -> None:
    """Server startup derives collection names from history directory via path_to_collection_name.

    When archon-search is used with a history directory path, the collection name is
    derived from the last path component of the directory, sanitized to a valid name.
    This mirrors what archon.cli.search_cmd._path_to_collection_name does on the client side.
    """
    history_dir = "/home/user/.archon/history"
    sessions_path = str(Path(history_dir) / "sessions")

    col = path_to_collection_name(sessions_path)

    # The last component is "sessions" → sanitized → "sessions"
    assert col == "sessions"


def test_server_collection_derivation_uses_last_path_component() -> None:
    """path_to_collection_name uses the last path component regardless of parent directories.

    Different base directories with the same last component produce the same collection name.
    """
    col1 = path_to_collection_name("/alpha/sessions")
    col2 = path_to_collection_name("/beta/sessions")
    assert col1 == "sessions"
    assert col2 == "sessions"


# ---------------------------------------------------------------------------
# telemetry router registration 
# ---------------------------------------------------------------------------


@pytest.fixture
def telemetry_config(tmp_path: Path) -> SearchConfig:
    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.telemetry.enabled = True
    cfg.telemetry.log_dir = str(tmp_path / "telemetry-logs")
    return cfg


def test_telemetry_stats_route_registered(telemetry_config: SearchConfig, job_store: JobStore) -> None:
    """GET /telemetry/stats must be registered (not 404) when telemetry is enabled."""
    from starlette.testclient import TestClient

    app = create_app(telemetry_config, job_store)
    with TestClient(app) as client:
        response = client.get("/telemetry/stats")
    assert response.status_code != 404, f"Route not registered — got {response.status_code}"


def test_telemetry_entries_route_registered(telemetry_config: SearchConfig, job_store: JobStore) -> None:
    """GET /telemetry/entries must be registered (not 404) when telemetry is enabled."""
    from starlette.testclient import TestClient

    app = create_app(telemetry_config, job_store)
    with TestClient(app) as client:
        response = client.get("/telemetry/entries")
    assert response.status_code != 404, f"Route not registered — got {response.status_code}"


# ---------------------------------------------------------------------------
# startup migrations lifespan wiring (BE-6: consolidated into _run_startup_migrations)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lifespan_calls_startup_migrations(config: SearchConfig, job_store: JobStore) -> None:
    """lifespan startup calls _run_startup_migrations() after connect().

    BE-6 consolidated the five direct migrate_*() calls into _run_startup_migrations().
    This test verifies the call order: connect → _run_startup_migrations → disconnect.
    """
    from unittest.mock import patch

    from archon_search.store import SearchStore

    call_order: list[str] = []

    async def fake_connect(self: SearchStore) -> None:  # type: ignore[override]
        call_order.append("connect")

    async def fake_run_startup_migrations(self: SearchStore) -> None:  # type: ignore[override]
        call_order.append("_run_startup_migrations")

    async def fake_settle(self: ModelSwitchStore) -> list[str]:
        call_order.append("settle")
        return []

    async def fake_disconnect(self: SearchStore) -> None:  # type: ignore[override]
        call_order.append("disconnect")

    with (
        patch.object(SearchStore, "connect", new=fake_connect),
        patch.object(SearchStore, "_run_startup_migrations", new=fake_run_startup_migrations),
        patch.object(ModelSwitchStore, "settle_interrupted_switches", new=fake_settle),
        patch.object(SearchStore, "disconnect", new=fake_disconnect),
    ):
        app = create_app(config, job_store)
        from starlette.testclient import TestClient

        with TestClient(app):
            pass

        assert "connect" in call_order
        assert "_run_startup_migrations" in call_order
        # A switch is settled before the migrations: a restore after them would drop the columns they added.
        assert call_order.index("connect") < call_order.index("settle") < call_order.index("_run_startup_migrations")


# ---------------------------------------------------------------------------
# create_app passes namespaces to middleware 
# ---------------------------------------------------------------------------


def test_create_app_passes_namespaces_to_middleware(tmp_path: Path, job_store: JobStore) -> None:
    """create_app() with non-empty config.namespaces passes that dict to APIKeyMiddleware.

    FastAPI stores middleware kwargs at add_middleware() time (lazy instantiation), so we
    inspect app.user_middleware to verify the correct kwargs were registered.
    """
    from archon_search.server.middleware_auth import APIKeyMiddleware

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.namespaces = {"abc123": "tenantA", "def456": "tenantB"}

    app = create_app(cfg, job_store)

    # Find the APIKeyMiddleware entry in the registered middleware stack
    middleware_entry = next(
        (m for m in app.user_middleware if m.cls is APIKeyMiddleware),
        None,
    )
    assert middleware_entry is not None, "APIKeyMiddleware not registered"
    assert middleware_entry.kwargs.get("namespaces") == {"abc123": "tenantA", "def456": "tenantB"}


def test_create_app_empty_namespaces_no_error(tmp_path: Path, job_store: JobStore) -> None:
    """create_app() with config.namespaces == {} creates middleware without error; existing key still works."""
    from unittest.mock import AsyncMock, patch

    from starlette.testclient import TestClient

    from archon_search.store import SearchStore

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    # namespaces defaults to {} — no [namespaces] section

    with (
        patch.object(SearchStore, "connect", new=AsyncMock()),
        patch.object(SearchStore, "_run_startup_migrations", new=AsyncMock()),
        patch.object(ModelSwitchStore, "settle_interrupted_switches", new=AsyncMock(return_value=[])),
        patch.object(SearchStore, "disconnect", new=AsyncMock()),
    ):
        app = create_app(cfg, job_store)
        # Retrieve the api_key that was generated so we can use it in the request
        from archon_search.key_manager import load_or_generate_key
        _api_key, _ = load_or_generate_key()
        with TestClient(app) as client:
            response = client.get("/health")
    # /health is public — must be 200 regardless of auth
    assert response.status_code == 200


def test_health_endpoint_unauthenticated_200(tmp_path: Path, job_store: JobStore) -> None:
    """GET /health with NO Authorization header returns 200 even when namespaces is non-empty."""
    from unittest.mock import AsyncMock, patch

    from starlette.testclient import TestClient

    from archon_search.store import SearchStore

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.namespaces = {"abc123": "tenantA"}

    with (
        patch.object(SearchStore, "connect", new=AsyncMock()),
        patch.object(SearchStore, "_run_startup_migrations", new=AsyncMock()),
        patch.object(ModelSwitchStore, "settle_interrupted_switches", new=AsyncMock(return_value=[])),
        patch.object(SearchStore, "disconnect", new=AsyncMock()),
    ):
        app = create_app(cfg, job_store)
        with TestClient(app) as client:
            # No Authorization header
            response = client.get("/health")

    assert response.status_code == 200


# ---------------------------------------------------------------------------
# X-Request-ID header tests — Task 2.2 (B1)
# ---------------------------------------------------------------------------

import re as _re

_REQUEST_ID_RE = _re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _make_test_client(tmp_path: Path, job_store: JobStore):  # type: ignore[no-untyped-def]
    from unittest.mock import AsyncMock, patch

    from starlette.testclient import TestClient

    from archon_search.store import SearchStore

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    with (
        patch.object(SearchStore, "connect", new=AsyncMock()),
        patch.object(SearchStore, "_run_startup_migrations", new=AsyncMock()),
        patch.object(ModelSwitchStore, "settle_interrupted_switches", new=AsyncMock(return_value=[])),
        patch.object(SearchStore, "disconnect", new=AsyncMock()),
    ):
        app = create_app(cfg, job_store)
        return TestClient(app)


def test_health_has_request_id(tmp_path: Path, job_store: JobStore) -> None:
    from unittest.mock import AsyncMock, patch

    from starlette.testclient import TestClient

    from archon_search.store import SearchStore

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    with (
        patch.object(SearchStore, "connect", new=AsyncMock()),
        patch.object(SearchStore, "_run_startup_migrations", new=AsyncMock()),
        patch.object(ModelSwitchStore, "settle_interrupted_switches", new=AsyncMock(return_value=[])),
        patch.object(SearchStore, "disconnect", new=AsyncMock()),
    ):
        app = create_app(cfg, job_store)
        with TestClient(app) as client:
            resp = client.get("/health")
    assert _REQUEST_ID_RE.match(resp.headers.get("x-request-id", ""))


def test_401_has_request_id(tmp_path: Path, job_store: JobStore) -> None:
    from unittest.mock import AsyncMock, patch

    from starlette.testclient import TestClient

    from archon_search.store import SearchStore

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    with (
        patch.object(SearchStore, "connect", new=AsyncMock()),
        patch.object(SearchStore, "_run_startup_migrations", new=AsyncMock()),
        patch.object(ModelSwitchStore, "settle_interrupted_switches", new=AsyncMock(return_value=[])),
        patch.object(SearchStore, "disconnect", new=AsyncMock()),
    ):
        app = create_app(cfg, job_store)
        with TestClient(app, raise_server_exceptions=False) as client:
            resp = client.get("/search")  # no auth
    assert resp.status_code == 401
    assert _REQUEST_ID_RE.match(resp.headers.get("x-request-id", ""))


def test_options_preflight_has_request_id(tmp_path: Path, job_store: JobStore) -> None:
    from unittest.mock import AsyncMock, patch

    from starlette.testclient import TestClient

    from archon_search.store import SearchStore

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    with (
        patch.object(SearchStore, "connect", new=AsyncMock()),
        patch.object(SearchStore, "_run_startup_migrations", new=AsyncMock()),
        patch.object(ModelSwitchStore, "settle_interrupted_switches", new=AsyncMock(return_value=[])),
        patch.object(SearchStore, "disconnect", new=AsyncMock()),
    ):
        app = create_app(cfg, job_store)
        with TestClient(app, raise_server_exceptions=False) as client:
            resp = client.options("/search", headers={"Origin": "http://example.com"})
    assert _REQUEST_ID_RE.match(resp.headers.get("x-request-id", ""))


def test_run_server_calls_configure_logging(monkeypatch):
    """configure_logging must be called before anything else in run_server."""
    import archon_search.server.app as app_module

    calls = []

    def spy_configure_logging(cfg):
        calls.append(cfg)

    def noop_uvicorn_run(*args, **kwargs):
        pass

    monkeypatch.setattr(app_module, "configure_logging", spy_configure_logging)
    monkeypatch.setattr(app_module.uvicorn, "run", noop_uvicorn_run)

    cfg = SearchConfig()
    app_module.run_server(cfg)

    assert len(calls) == 1
    assert calls[0] is cfg


# ---------------------------------------------------------------------------
# EmbedderCache in app.state — Task 2.2
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_embedder_cache_in_app_state(config: SearchConfig, job_store: JobStore) -> None:
    """After lifespan startup, app.state.embedder_cache is an EmbedderCache instance."""
    from unittest.mock import AsyncMock, patch

    from starlette.testclient import TestClient

    from archon_search.embedder_cache import EmbedderCache
    from archon_search.store import SearchStore

    with (
        patch.object(SearchStore, "connect", new=AsyncMock()),
        patch.object(SearchStore, "_run_startup_migrations", new=AsyncMock()),
        patch.object(ModelSwitchStore, "settle_interrupted_switches", new=AsyncMock(return_value=[])),
        patch.object(SearchStore, "disconnect", new=AsyncMock()),
        patch.object(SearchStore, "get_all_collections_meta", new=AsyncMock(return_value=[])),
    ):
        app = create_app(config, job_store)
        with TestClient(app):
            assert isinstance(app.state.embedder_cache, EmbedderCache)


@pytest.mark.asyncio
async def test_eager_load_embedders_false_preloads_only_the_default_model(
    tmp_path: Path, job_store: JobStore
) -> None:
    """eager_load_embedders=False: only the global default model is warmed (S279).

    Warm-up itself is unconditional — ``/ready`` may not report ready while the
    models a search needs are still cold. The flag only widens its *scope*: with
    it off, a collection's pinned model is left for lazy loading; with it on,
    every per-collection model is preloaded too
    (``test_eager_load_embedders_true_preloads_collection_models``).
    """
    from unittest.mock import AsyncMock, MagicMock, patch

    from starlette.testclient import TestClient

    from archon_search.collection_meta import CollectionMeta
    from archon_search.store import SearchStore

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.eager_load_embedders = False

    pinned_meta = MagicMock(spec=CollectionMeta)
    pinned_meta.active_embedding_model = "model-X"

    with (
        patch.object(SearchStore, "connect", new=AsyncMock()),
        patch.object(SearchStore, "_run_startup_migrations", new=AsyncMock()),
        patch.object(ModelSwitchStore, "settle_interrupted_switches", new=AsyncMock(return_value=[])),
        patch.object(SearchStore, "disconnect", new=AsyncMock()),
        patch.object(SearchStore, "get_all_collections_meta", new=AsyncMock(return_value=[pinned_meta])),
    ):
        app = create_app(cfg, job_store)
        with TestClient(app):
            wait_for_warmup(app)
            assert app.state.embedder_cache.cached_models() == [cfg.embedding_model]


@pytest.mark.asyncio
async def test_eager_load_embedders_true_preloads_collection_models(tmp_path: Path, job_store: JobStore) -> None:
    """eager_load_embedders=True: a collection's pinned model reaches preload().

    ``preload`` is replaced so no model is really loaded; the assertion is on the
    model-name set app.py hands it — the caching itself is EmbedderCache's contract
    and is covered by ``test_eager_load_embedders_preloads_default_model``.
    """
    from unittest.mock import AsyncMock, MagicMock, patch

    from starlette.testclient import TestClient

    from archon_search.collection_meta import CollectionMeta
    from archon_search.embedder_cache import EmbedderCache
    from archon_search.store import SearchStore

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.eager_load_embedders = True

    fake_meta = MagicMock(spec=CollectionMeta)
    fake_meta.active_embedding_model = "model-X"

    preloaded: list[list[str]] = []

    async def fake_preload(self: EmbedderCache, model_names: list[str]) -> list[str]:
        preloaded.append(model_names)
        return []

    with (
        patch.object(SearchStore, "connect", new=AsyncMock()),
        patch.object(SearchStore, "_run_startup_migrations", new=AsyncMock()),
        patch.object(ModelSwitchStore, "settle_interrupted_switches", new=AsyncMock(return_value=[])),
        patch.object(SearchStore, "disconnect", new=AsyncMock()),
        patch.object(SearchStore, "get_all_collections_meta", new=AsyncMock(return_value=[fake_meta])),
        patch.object(EmbedderCache, "preload", new=fake_preload),
    ):
        app = create_app(cfg, job_store)
        with TestClient(app):
            wait_for_warmup(app)
    assert any("model-X" in names for names in preloaded)


@pytest.mark.asyncio
async def test_eager_load_embedders_preloads_default_model(tmp_path: Path, job_store: JobStore) -> None:
    """S485: a collection on the default model (active_embedding_model == "") is preloaded.

    ``routes_search`` resolves ``meta.active_embedding_model or config.embedding_model``,
    so a collection with an empty ``active_embedding_model`` searches with the global
    default model. Eager loading must therefore warm that default model too, otherwise
    such collections still pay the first-query load penalty.

    ``EmbedderCache.preload`` runs for real here (the model backends are stubbed by the
    autouse ``_stub_model_backends`` fixture, so no weights are loaded): merely caching an
    ``Embedder`` is not enough — the backend model must actually be constructed, i.e.
    ``is_warm`` is True.
    """
    from unittest.mock import AsyncMock, patch

    from starlette.testclient import TestClient

    from archon_search.collection_meta import CollectionMeta
    from archon_search.store import SearchStore

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.eager_load_embedders = True

    # Collection using the global default model — active_embedding_model is "".
    default_model_meta = CollectionMeta(name="docs")
    assert default_model_meta.active_embedding_model == ""

    with (
        patch.object(SearchStore, "connect", new=AsyncMock()),
        patch.object(SearchStore, "_run_startup_migrations", new=AsyncMock()),
        patch.object(ModelSwitchStore, "settle_interrupted_switches", new=AsyncMock(return_value=[])),
        patch.object(SearchStore, "disconnect", new=AsyncMock()),
        patch.object(
            SearchStore, "get_all_collections_meta", new=AsyncMock(return_value=[default_model_meta])
        ),
    ):
        app = create_app(cfg, job_store)
        with TestClient(app):
            wait_for_warmup(app)
            cache = app.state.embedder_cache
            assert cfg.embedding_model in cache.cached_models()
            # Cached AND warm: get_or_load returns the cached instance on a hit.
            assert (await cache.get_or_load(cfg.embedding_model)).is_warm is True


@pytest.mark.asyncio
async def test_eager_load_warns_when_models_exceed_cache_size(
    tmp_path: Path, job_store: JobStore, caplog: pytest.LogCaptureFixture
) -> None:
    """S485: preloading more per-collection models than the cache holds evicts just-warmed models — warn."""
    import logging
    from unittest.mock import AsyncMock, MagicMock, patch

    from starlette.testclient import TestClient

    from archon_search.collection_meta import CollectionMeta
    from archon_search.embedder_cache import EmbedderCache
    from archon_search.store import SearchStore

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.eager_load_embedders = True
    cfg.embedder_cache_size = 1  # model-X + model-Y > 1; the pinned default model does not count

    fake_meta = MagicMock(spec=CollectionMeta)
    fake_meta.active_embedding_model = "model-X"
    other_meta = MagicMock(spec=CollectionMeta)
    other_meta.active_embedding_model = "model-Y"

    with (
        patch.object(SearchStore, "connect", new=AsyncMock()),
        patch.object(SearchStore, "_run_startup_migrations", new=AsyncMock()),
        patch.object(ModelSwitchStore, "settle_interrupted_switches", new=AsyncMock(return_value=[])),
        patch.object(SearchStore, "disconnect", new=AsyncMock()),
        patch.object(SearchStore, "get_all_collections_meta", new=AsyncMock(return_value=[fake_meta, other_meta])),
        patch.object(EmbedderCache, "preload", new=AsyncMock(return_value=[])),
        caplog.at_level(logging.WARNING, logger="archon_search.server.app"),
    ):
        app = create_app(cfg, job_store)
        with TestClient(app):
            pass

    assert "distinct models exceed embedder_cache_size (embedder_cache_size=1" in caplog.text


@pytest.mark.asyncio
async def test_eager_load_does_not_warn_when_models_exactly_fill_cache(
    tmp_path: Path, job_store: JobStore, caplog: pytest.LogCaptureFixture
) -> None:
    """S485 boundary: per-collection models == embedder_cache_size fit — no eviction, no warning."""
    import logging
    from unittest.mock import AsyncMock, MagicMock, patch

    from starlette.testclient import TestClient

    from archon_search.collection_meta import CollectionMeta
    from archon_search.embedder_cache import EmbedderCache
    from archon_search.store import SearchStore

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.eager_load_embedders = True
    cfg.embedder_cache_size = 1  # model-X fits next to the pinned default model

    fake_meta = MagicMock(spec=CollectionMeta)
    fake_meta.active_embedding_model = "model-X"

    with (
        patch.object(SearchStore, "connect", new=AsyncMock()),
        patch.object(SearchStore, "_run_startup_migrations", new=AsyncMock()),
        patch.object(ModelSwitchStore, "settle_interrupted_switches", new=AsyncMock(return_value=[])),
        patch.object(SearchStore, "disconnect", new=AsyncMock()),
        patch.object(SearchStore, "get_all_collections_meta", new=AsyncMock(return_value=[fake_meta])),
        patch.object(EmbedderCache, "preload", new=AsyncMock(return_value=[])),
        caplog.at_level(logging.WARNING, logger="archon_search.server.app"),
    ):
        app = create_app(cfg, job_store)
        with TestClient(app):
            pass

    assert "exceed embedder_cache_size" not in caplog.text


@pytest.mark.asyncio
async def test_warmup_does_not_block_lifespan_startup(tmp_path: Path, job_store: JobStore) -> None:
    """Eager model warm-up must NOT be awaited inside the lifespan startup.

    uvicorn's ``Server.startup()`` runs ``lifespan.startup()`` to completion *before*
    it binds the listening socket, so every second spent warming ONNX weights is a
    second in which the port is closed and clients get ``ConnectError``. Warm-up
    takes 3-5 minutes on a cold model cache.

    Oracle: both model warm-up calls (``EmbedderCache.preload`` and
    ``SearchPipeline.warmup_models``) are replaced with coroutines that park on an
    event this test controls. Startup must still complete while they are parked —
    i.e. warm-up has to be handed to ``asyncio.create_task`` rather than awaited.
    The second assertion keeps the test honest: warm-up must still actually run,
    so deleting it outright cannot make this test pass.
    """
    import asyncio
    from unittest.mock import AsyncMock, patch

    from archon_search.embedder_cache import EmbedderCache
    from archon_search.pipeline import SearchPipeline
    from archon_search.store import SearchStore

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.eager_load_embedders = True

    release = asyncio.Event()
    warmup_started = asyncio.Event()

    async def parked_preload(self: EmbedderCache, model_names: list[str]) -> list[str]:
        warmup_started.set()
        await release.wait()
        return []

    async def parked_warmup_models(self: SearchPipeline, embedder: object | None = None) -> None:
        warmup_started.set()
        await release.wait()

    with (
        patch.object(SearchStore, "connect", new=AsyncMock()),
        patch.object(SearchStore, "_run_startup_migrations", new=AsyncMock()),
        patch.object(ModelSwitchStore, "settle_interrupted_switches", new=AsyncMock(return_value=[])),
        patch.object(SearchStore, "disconnect", new=AsyncMock()),
        patch.object(SearchStore, "get_all_collections_meta", new=AsyncMock(return_value=[])),
        patch.object(EmbedderCache, "preload", new=parked_preload),
        patch.object(SearchPipeline, "warmup_models", new=parked_warmup_models),
    ):
        app = create_app(cfg, job_store)
        startup_done = asyncio.Event()
        shutdown = asyncio.Event()

        # Enter and exit the lifespan inside ONE task: the mounted FastMCP lifespan
        # resets a ContextVar on exit and raises if entry/exit run in different
        # contexts (as they do when only __aenter__ is wrapped in a task).
        async def run_lifespan() -> None:
            async with app.router.lifespan_context(app):
                startup_done.set()
                await shutdown.wait()

        lifespan_task = asyncio.create_task(run_lifespan())
        waiter = asyncio.create_task(startup_done.wait())
        try:
            # The timeout elapses only on the FAILURE path (a blocking startup never
            # sets the event), so a generous budget costs nothing when green and keeps
            # the test off the flake list under -n 8 contention.
            await asyncio.wait(
                {waiter, lifespan_task}, timeout=30.0, return_when=asyncio.FIRST_COMPLETED
            )
            startup_completed_while_warmup_parked = startup_done.is_set()
        finally:
            waiter.cancel()
            release.set()
            shutdown.set()
            await lifespan_task

    assert startup_completed_while_warmup_parked, (
        "lifespan startup blocked on model warm-up — uvicorn cannot bind the port "
        "until it returns, so clients get ConnectError for the whole warm-up window; "
        "warm-up must run via asyncio.create_task()"
    )
    assert warmup_started.is_set(), "warm-up never ran at all"


def test_eager_warmup_failure_is_contained_and_logged(
    tmp_path: Path, job_store: JobStore, caplog
) -> None:
    """A raising warm-up must log a WARNING and never escape the task.

    Warm-up now runs detached from the lifespan, so an exception has no caller to
    propagate to — it would surface as an "exception was never retrieved" noise line
    and silently lose the diagnostic. The ``except BaseException`` branch has to
    absorb it, and the server has to keep serving.
    """
    import logging
    from unittest.mock import AsyncMock, patch

    from starlette.testclient import TestClient

    from archon_search.embedder_cache import EmbedderCache
    from archon_search.store import SearchStore

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.eager_load_embedders = True

    with (
        patch.object(SearchStore, "connect", new=AsyncMock()),
        patch.object(SearchStore, "_run_startup_migrations", new=AsyncMock()),
        patch.object(ModelSwitchStore, "settle_interrupted_switches", new=AsyncMock(return_value=[])),
        patch.object(SearchStore, "disconnect", new=AsyncMock()),
        patch.object(SearchStore, "get_all_collections_meta", new=AsyncMock(return_value=[])),
        patch.object(
            EmbedderCache, "preload", new=AsyncMock(side_effect=RuntimeError("onnx exploded"))
        ),
        caplog.at_level(logging.WARNING, logger="archon_search.server.warmup"),
    ):
        app = create_app(cfg, job_store)
        with TestClient(app) as client:
            wait_for_warmup(app)
            # The failure must not take the server down with it.
            assert client.get("/health").status_code == 200

    task = app.state._warmup_task
    assert task.exception() is None, "warm-up exception escaped the task instead of being logged"
    assert "model warm-up failed" in caplog.text
    assert "onnx exploded" in caplog.text


@pytest.mark.asyncio
async def test_eager_warmup_cancelled_on_shutdown_is_logged(
    tmp_path: Path, job_store: JobStore, caplog
) -> None:
    """Shutting down mid-warm-up cancels the task cleanly and logs it.

    The lifespan shutdown cancels everything in ``_background_tasks``; the warm-up
    task must re-raise ``CancelledError`` (so the gather sees a real cancellation)
    rather than swallowing it into the generic failure branch.
    """
    import asyncio
    import logging
    from unittest.mock import AsyncMock, patch

    from archon_search.embedder_cache import EmbedderCache
    from archon_search.server.schemas import WarmupResult
    from archon_search.store import SearchStore

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.eager_load_embedders = True

    warmup_started = asyncio.Event()

    async def never_finishes(self: EmbedderCache, model_names: list[str]) -> None:
        warmup_started.set()
        await asyncio.Event().wait()  # parked until cancelled

    with (
        patch.object(SearchStore, "connect", new=AsyncMock()),
        patch.object(SearchStore, "_run_startup_migrations", new=AsyncMock()),
        patch.object(ModelSwitchStore, "settle_interrupted_switches", new=AsyncMock(return_value=[])),
        patch.object(SearchStore, "disconnect", new=AsyncMock()),
        patch.object(SearchStore, "get_all_collections_meta", new=AsyncMock(return_value=[])),
        patch.object(EmbedderCache, "preload", new=never_finishes),
        caplog.at_level(logging.INFO, logger="archon_search.server.warmup"),
    ):
        app = create_app(cfg, job_store)
        async with app.router.lifespan_context(app):
            await asyncio.wait_for(warmup_started.wait(), timeout=10.0)
            task = app.state._warmup_task
            assert not task.done(), "warm-up should still be parked at this point"

    assert task.cancelled(), "shutdown must cancel the warm-up task, not leave it running"
    assert app.state.warmup_result == WarmupResult.FAILED, (
        "a cancelled warm-up never finishes, so it must not be left reading 'pending'"
    )
    assert "model warm-up cancelled during shutdown" in caplog.text
    assert "model warm-up failed" not in caplog.text, (
        "cancellation must not be reported through the generic failure branch"
    )


def test_warmup_task_attribute_exists_when_eager_load_disabled(
    tmp_path: Path, job_store: JobStore
) -> None:
    """``app.state._warmup_task`` must be readable even with eager_load_embedders off.

    The lifespan only assigns it inside the eager branch; without a construction-time
    default any reader on the lazy path gets an AttributeError.
    """
    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.eager_load_embedders = False

    app = create_app(cfg, job_store)
    assert app.state._warmup_task is None


def test_embedder_cache_receives_configured_device(tmp_path: Path, job_store: JobStore) -> None:
    """[database].device must reach the cache — every search embeds through it, not app.state.embedder.

    The default model is seeded with the global embedder, so the cache builds only a collection's
    own model.
    """
    from unittest.mock import AsyncMock, MagicMock, patch

    from starlette.testclient import TestClient

    from archon_search.collection_meta import CollectionMeta
    from archon_search.store import SearchStore

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.device = "mps"
    cfg.eager_load_embedders = True
    collection_model = "BAAI/bge-base-en-v1.5"
    assert collection_model != cfg.embedding_model

    stub = MagicMock()
    stub.embed = AsyncMock(return_value=[[0.0]])

    with (
        patch.object(SearchStore, "connect", new=AsyncMock()),
        patch.object(SearchStore, "_run_startup_migrations", new=AsyncMock()),
        patch.object(ModelSwitchStore, "settle_interrupted_switches", new=AsyncMock(return_value=[])),
        patch.object(SearchStore, "disconnect", new=AsyncMock()),
        patch.object(
            SearchStore,
            "get_all_collections_meta",
            new=AsyncMock(return_value=[CollectionMeta(name="c", active_embedding_model=collection_model)]),
        ),
        patch("archon_search.embedder_cache.make_embedder", return_value=stub) as mock_make,
    ):
        app = create_app(cfg, job_store)
        with TestClient(app):
            wait_for_warmup(app)

    assert mock_make.call_args.args == (collection_model,)
    assert mock_make.call_args.kwargs["device"] == "mps"


def test_collection_sync_receives_configured_device(tmp_path: Path, job_store: JobStore) -> None:
    """[database].device must reach SearchCollectionSync — sync/reindex re-embeds too."""
    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.device = "mps"

    app = create_app(cfg, job_store)

    assert app.state.collection_sync._device == "mps"


def test_inbound_id_echoed(tmp_path: Path, job_store: JobStore) -> None:
    from unittest.mock import AsyncMock, patch

    from starlette.testclient import TestClient

    from archon_search.store import SearchStore

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    with (
        patch.object(SearchStore, "connect", new=AsyncMock()),
        patch.object(SearchStore, "_run_startup_migrations", new=AsyncMock()),
        patch.object(ModelSwitchStore, "settle_interrupted_switches", new=AsyncMock(return_value=[])),
        patch.object(SearchStore, "disconnect", new=AsyncMock()),
    ):
        app = create_app(cfg, job_store)
        with TestClient(app) as client:
            resp = client.get("/health", headers={"X-Request-ID": "myid-abc123"})
    assert resp.headers.get("x-request-id") == "myid-abc123"


# ---------------------------------------------------------------------------
# Task 4.1 — HyDEGenerator in app.state + pyproject.toml optional dep
# ---------------------------------------------------------------------------


def test_app_state_has_hyde_generator(config: SearchConfig, job_store: JobStore) -> None:
    """create_app() must set app.state.hyde_generator to a HyDEGenerator instance."""
    from archon_search.hyde import HyDEGenerator

    app = create_app(config, job_store)
    assert hasattr(app.state, "hyde_generator")
    assert isinstance(app.state.hyde_generator, HyDEGenerator)


def test_hyde_optional_dep_in_pyproject() -> None:
    """pyproject.toml must declare anthropic under [project.optional-dependencies].hyde."""
    import tomlkit

    pyproject_path = Path(__file__).parent.parent / "pyproject.toml"
    doc = tomlkit.loads(pyproject_path.read_text())
    optional_deps = doc["project"]["optional-dependencies"]  # type: ignore[index]
    assert "hyde" in optional_deps, "hyde extra missing from [project.optional-dependencies]"
    hyde_deps = list(optional_deps["hyde"])
    assert any("anthropic" in dep for dep in hyde_deps), (
        f"anthropic not found in hyde deps: {hyde_deps}"
    )


def test_app_startup_logs_info_when_hyde_enabled(
    tmp_path: Path, job_store: JobStore, caplog: pytest.LogCaptureFixture
) -> None:
    """When config.hyde.enabled=True, create_app must log an INFO about HyDE and the provider."""
    import logging

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.hyde.enabled = True

    with caplog.at_level(logging.INFO, logger="archon_search.server.app"):
        create_app(cfg, job_store)

    messages = [r.message for r in caplog.records if r.levelno == logging.INFO]
    hyde_msgs = [m for m in messages if "HyDE" in m and cfg.hyde.provider in m]
    assert hyde_msgs, (
        f"Expected INFO message about HyDE and provider, got: {messages}"
    )
    # Must include the model name
    assert any(cfg.hyde.model in m for m in hyde_msgs)


def test_app_startup_no_log_when_hyde_disabled(
    tmp_path: Path, job_store: JobStore, caplog: pytest.LogCaptureFixture
) -> None:
    """When config.hyde.enabled=False (default), no HyDE INFO message is logged."""
    import logging

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.hyde.enabled = False

    with caplog.at_level(logging.INFO, logger="archon_search.server.app"):
        create_app(cfg, job_store)

    hyde_msgs = [
        r.message for r in caplog.records
        if r.levelno == logging.INFO and "HyDE" in r.message and "Anthropic" in r.message
    ]
    assert not hyde_msgs, f"Unexpected HyDE INFO message when disabled: {hyde_msgs}"


# ---------------------------------------------------------------------------
# Task 4.1 — RAGFusionGenerator in app.state + pyproject.toml optional dep
# ---------------------------------------------------------------------------


def test_app_state_has_rag_fusion_generator(config: SearchConfig, job_store: JobStore) -> None:
    """create_app() must set app.state.rag_fusion_generator to a RAGFusionGenerator instance."""
    from archon_search.rag_fusion import RAGFusionGenerator

    app = create_app(config, job_store)
    assert hasattr(app.state, "rag_fusion_generator")
    assert isinstance(app.state.rag_fusion_generator, RAGFusionGenerator)


def test_rag_fusion_optional_dep_in_pyproject() -> None:
    """pyproject.toml must declare anthropic under [project.optional-dependencies].rag_fusion."""
    import tomlkit

    pyproject_path = Path(__file__).parent.parent / "pyproject.toml"
    doc = tomlkit.loads(pyproject_path.read_text())
    optional_deps = doc["project"]["optional-dependencies"]  # type: ignore[index]
    assert "rag_fusion" in optional_deps, "rag_fusion extra missing from [project.optional-dependencies]"
    rag_fusion_deps = list(optional_deps["rag_fusion"])
    assert any("anthropic" in dep for dep in rag_fusion_deps), (
        f"anthropic not found in rag_fusion deps: {rag_fusion_deps}"
    )


def test_app_startup_logs_info_when_rag_fusion_enabled(
    tmp_path: Path, job_store: JobStore, caplog: pytest.LogCaptureFixture
) -> None:
    """When config.rag_fusion.enabled=True, create_app must log an INFO about RAG Fusion and the provider."""
    import logging

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.rag_fusion.enabled = True

    with caplog.at_level(logging.INFO, logger="archon_search.server.app"):
        create_app(cfg, job_store)

    messages = [r.message for r in caplog.records if r.levelno == logging.INFO]
    rag_fusion_msgs = [m for m in messages if "RAG Fusion" in m and cfg.rag_fusion.provider in m]
    assert rag_fusion_msgs, (
        f"Expected INFO message about RAG Fusion and provider, got: {messages}"
    )
    # Must include the model name
    assert any(cfg.rag_fusion.model in m for m in rag_fusion_msgs)


def test_app_startup_no_log_when_rag_fusion_disabled(
    tmp_path: Path, job_store: JobStore, caplog: pytest.LogCaptureFixture
) -> None:
    """When config.rag_fusion.enabled=False (default), no RAG Fusion INFO message is logged."""
    import logging

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.rag_fusion.enabled = False

    with caplog.at_level(logging.INFO, logger="archon_search.server.app"):
        create_app(cfg, job_store)

    rag_fusion_msgs = [
        r.message for r in caplog.records
        if r.levelno == logging.INFO and "RAG Fusion" in r.message and "Anthropic" in r.message
    ]
    assert not rag_fusion_msgs, f"Unexpected RAG Fusion INFO message when disabled: {rag_fusion_msgs}"


def test_create_app_hyde_enabled_anthropic_missing_raises(
    tmp_path: Path, job_store: JobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """create_app must raise ConfigError when HyDE is enabled + anthropic absent (guard is wired in)."""
    import sys

    from archon_search.config import ConfigError
    monkeypatch.setitem(sys.modules, "anthropic", None)
    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    cfg.hyde.enabled = True
    with pytest.raises(ConfigError, match="anthropic"):
        create_app(cfg, job_store)


def test_create_app_hyde_disabled_anthropic_missing_ok(
    tmp_path: Path, job_store: JobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Default install (HyDE disabled) must NOT require anthropic even though it is the default provider."""
    import sys
    monkeypatch.setitem(sys.modules, "anthropic", None)
    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")
    app = create_app(cfg, job_store)
    assert app is not None


def _post_paths_whose_body_takes(spec: dict, properties: set[str]) -> set[str]:
    """The POST paths of an OpenAPI *spec* whose JSON request body declares any of *properties*."""
    schemas = spec["components"]["schemas"]
    paths: set[str] = set()
    for path, operations in spec["paths"].items():
        body = operations.get("post", {}).get("requestBody", {}).get("content", {}).get("application/json", {})
        reference = body.get("schema", {}).get("$ref")
        if reference is not None and properties & schemas[reference.rsplit("/", 1)[1]].get("properties", {}).keys():
            paths.add(path)
    return paths


def test_create_app_installs_cancel_on_disconnect_outermost_for_every_route_that_can_call_a_provider(tmp_path: Path, job_store: JobStore) -> None:
    """T-2: an aborted search must stop its HyDE call; the middleware has to see the server's own ``receive``.

    The covered paths are derived from the published API: every POST route whose request body can switch HyDE or RAG Fusion
    on is covered, so a new such route (or a renamed one) fails here instead of silently keeping its provider call after
    an abort.
    """
    from archon_search.server.disconnect import CancelOnDisconnectMiddleware

    cfg = SearchConfig()
    cfg.db_path = str(tmp_path / "search")

    app = create_app(cfg, job_store)

    outermost = app.user_middleware[0]
    assert outermost.cls is CancelOnDisconnectMiddleware
    assert outermost.kwargs["method"] == "POST"
    provider_routes = _post_paths_whose_body_takes(app.openapi(), {"hyde", "rag_fusion"})
    assert provider_routes == {"/search", "/explain", "/search-with-context"}, "the routes that take a hyde or rag_fusion flag"
    assert set(outermost.kwargs["paths"]) == provider_routes
