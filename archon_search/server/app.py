"""FastAPI app factory for archon-search REST control plane."""
from __future__ import annotations

import asyncio
import functools
import logging
import secrets
from collections.abc import AsyncGenerator, Coroutine
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from starlette.datastructures import State

    from archon_search.description_lifecycle import DescriptionLifecycle
    from archon_search.llm_client.protocol import LlmClient
    from archon_search.services.collection_runtime import CollectionRuntime

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi

from archon_search._durable_io import ensure_private_dir
from archon_search._privacy import configure_query_fingerprint_salt
from archon_search.chunker import ASTChunker, DocumentChunker
from archon_search.config import (
    ConfigError,
    DescriptionConfig,
    GraphConfig,
    SearchConfig,
    get_default_config_path,
    resolve_active_model,
    warn_gc_cpu_priority,
    warn_if_legacy_config_ignored,
)
from archon_search.constants import BYTES_PER_MIB, DEFAULT_NAMESPACE
from archon_search.description_writer import DescriptionWriter
from archon_search.embedder import (
    Embedder,
    EmbedderBackend,
    ModelEmbedder,
    UnsupportedModelEmbedder,
)
from archon_search.embedder_cache import EmbedderCache
from archon_search.graph_store import check_and_warn_legacy_graph_tables
from archon_search.ingest_path_policy import (
    ingest_path_policy,
    log_if_non_admin_path_ingest_is_refused,
)
from archon_search.jobs.backup_loop import BackupLoop
from archon_search.jobs.maintenance_loop import MaintenanceLoop
from archon_search.jobs.scheduler import JobScheduler
from archon_search.jobs.store import JobStore
from archon_search.key_manager import (
    KeyRecord,
    KeyStore,
    KeyStoreUnreadableError,
    get_keys_file,
    hash_token,
    load_or_generate_key,
)
from archon_search.logging_setup import build_uvicorn_log_config, configure_logging
from archon_search.memory_budget import warn_if_models_exceed_memory
from archon_search.model_specs import UnsupportedModelError
from archon_search.model_validation import validate_models_async
from archon_search.parser import DocumentParser
from archon_search.paths import get_data_dir, get_fasttext_models_dir
from archon_search.pipeline import SearchPipeline
from archon_search.progress import IndexingStateStore
from archon_search.reranker import (
    ModelReranker,
    Reranker,
    RerankerBackend,
    UnsupportedModelReranker,
)
from archon_search.server._collection_runtime import ServerCollectionRuntime
from archon_search.server.description_backfill import (
    run_description_backfill,
    run_description_probe,
)
from archon_search.server.description_startup import (
    log_description_startup,
    warn_hybrid_without_descriptions,
)
from archon_search.server.disconnect import CancelOnDisconnectMiddleware
from archon_search.server.graph_view_token import GRAPH_VIEW_SECRET_BYTES
from archon_search.server.llm_composition import (
    FeatureClient,
    build_llm_client,
    resolve_context_windows,
)
from archon_search.server.middleware_auth import (
    _EXEMPT_PATHS,
    DOCS_PATHS,
    APIKeyMiddleware,
)
from archon_search.server.middleware_body_limit import install_body_size_limit
from archon_search.server.middleware_context import RequestContextMiddleware
from archon_search.server.provider_dependency import check_provider_package
from archon_search.server.schemas import StartupSyncResult, WarmupResult
from archon_search.server.warmup import run_model_warmup, run_warmup_recovery
from archon_search.services.container import build_reindex_service_from_state
from archon_search.store import SearchStore, refresh_fts
from archon_search.sync import reserve_configured_names
from archon_search.sync_suppression import (
    get_sync_suppressed_file,
    write_sync_suppressed_sentinel,
)
from archon_search.types import JobStatus
from archon_search.uv_tool import extra_install_hint

try:
    from importlib.metadata import PackageNotFoundError
    from importlib.metadata import version as _pkg_version
    _VERSION = _pkg_version("archon-search")
except PackageNotFoundError:
    _VERSION = "dev"

from archon_search.server.routes_backup import router as backup_router
from archon_search.server.routes_collections import router as collections_router
from archon_search.server.routes_explain import router as explain_router
from archon_search.server.routes_export import router as export_router
from archon_search.server.routes_graph import router as graph_router
from archon_search.server.routes_health import router as health_router
from archon_search.server.routes_jobs import (
    _track_background_task,
    make_retry_dispatcher,
)
from archon_search.server.routes_jobs import router as jobs_router
from archon_search.server.routes_keys import router as keys_router
from archon_search.server.routes_maintenance import router as maintenance_router
from archon_search.server.routes_ready import router as ready_router
from archon_search.server.routes_route import router as route_router
from archon_search.server.routes_search import router as search_router
from archon_search.server.routes_search_with_context import (
    router as search_with_context_router,
)
from archon_search.server.routes_state import router as state_router
from archon_search.server.routes_status import router as status_router
from archon_search.server.routes_sync import router as sync_router
from archon_search.server.routes_telemetry import router as telemetry_router
from archon_search.telemetry.hasher import hash_doc_id, load_or_create_salt
from archon_search.telemetry.pruner import Pruner
from archon_search.telemetry.writer import TelemetryWriter

logger = logging.getLogger(__name__)

# Terminal ceiling for the startup collection sync. A full corpus (re)index is
# legitimately slower than a model load, so this is set well above the warm-up
# ceiling (``_WARMUP_TASK_TIMEOUT_SECONDS`` in server/warmup.py). Docker's
# HEALTHCHECK (Dockerfile) uses --start-period=600s --interval=15s --retries=3
# against /ready, i.e. ~645s of grace before the container is marked unhealthy;
# an unbounded sync exceeding that boot-loops under an orchestrator that
# restarts unhealthy containers (the sync restarts from the top every time,
# never converging on a large corpus). Bounding the sync here and marking
# ``sync: "fail"`` (which does NOT gate /ready — see _sync_check_status in
# routes_ready.py) breaks that loop: the container reports healthy and the
# operator still sees the failure on /ready and in the log.
_STARTUP_SYNC_TIMEOUT_SECONDS: float = 1800.0

# What a configured CORS origin (``[server].cors_origins``) may send: the methods the REST API uses and the headers
# a Bearer-authenticated JSON client needs. Nothing broader is ever allowed.
_CORS_ALLOWED_METHODS: list[str] = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
_CORS_ALLOWED_HEADERS: list[str] = ["Authorization", "Content-Type", "X-Request-ID", "X-Ingested-By"]

# Sanitized, wire-facing ``error`` values for the SyncJob that backs the startup
# sync — it is readable through GET /jobs, so no exception text goes in here.
_STARTUP_SYNC_ERROR_PARTIAL = "startup sync completed with per-collection errors"
_STARTUP_SYNC_ERROR_TIMEOUT = "startup sync exceeded its time limit"
_STARTUP_SYNC_ERROR_FAILED = "startup sync failed"


def _start_startup_sync_job(job_store: JobStore) -> str | None:
    """Create the RUNNING SyncJob that backs the startup sync; return its id.

    This is what makes the crash-loop guard self-arming. ``collection_sync.sync()``
    writes no job row of its own, so a process killed *during the startup sync*
    used to leave nothing behind and the next boot re-entered the same workload —
    the exact loop the guard exists to break. A RUNNING SyncJob on disk is
    rewritten to ``FAILED / "process_restart"`` by ``JobStore._load()`` on the
    next boot, which is the marker ``crashed_ingest_on_load`` keys on.

    Returns ``None`` when the job store could not be written: the sync then runs
    unmarked (exactly the previous behavior) rather than failing startup.

    The job is created RUNNING in one write, never QUEUED: ``QUEUED`` is
    non-terminal, so a QUEUED row whose claim failed would never be evicted
    (``JobStore._evict_old``) and every such boot would leak another row.

    Residual: ``atomic_write_json`` can raise after its rename, leaving the
    RUNNING row on disk although the create raised; ``create_job`` then rewrites
    the file without it. Only if that corrective rewrite fails too does the row
    stay, and the next boot reloads it as ``FAILED / "process_restart"`` — a
    false crash signal for the crash-loop guard although no sync was marked.
    """
    try:
        job = job_store.create_sync(namespace=DEFAULT_NAMESPACE)
    except Exception:
        logger.warning(
            "startup sync: could not record a job; running unmarked (a crash during "
            "this sync will not be detected on the next boot)",
            exc_info=True,
        )
        return None
    return job.job_id


def _finish_startup_sync_job(job_store: JobStore, job_id: str | None, **fields: Any) -> None:
    """Drive the startup-sync job to a terminal status. Never raises into the task."""
    if job_id is None:
        return
    try:
        job_store.update(job_id, **fields)
    except Exception:  # noqa: BLE001 — "never raises into the task": a failed status write is logged, not propagated
        logger.warning(
            "startup sync: could not persist the terminal status for job %s", job_id
        )


async def _sync_watched_collection(app: FastAPI, col_name: str, source_path: str) -> None:
    """Run the watcher-triggered sync of collection *col_name* over *source_path* (the lifespan's watcher callback).

    Skipped while the startup sync is suppressed: the corpus may be stale for a reason an operator has not yet
    addressed, and re-entering ingest here would defeat the crash-loop guard through a side door. Keys on the SAME live
    state a manual POST /sync clears (``app.state.sync_result``), not ``job_store.crashed_ingest_on_load`` (boot-time
    only) — otherwise a successful manual sync would clear GET /status while the watcher stayed blocked forever.

    The sync creates no job, so it registers as a writer of the collection (``SearchStore.collection_writer``) for its
    whole run: ``DELETE /collections/{name}`` refuses meanwhile instead of dropping a collection the sync would
    re-create. The watcher holds the path each name had when it was recorded, which may be stale, so the name and path
    are checked against the live config after the registration (made under the collection lock the DELETE holds while
    it edits the config): a collection deleted meanwhile — or earlier — is ignored, not re-created from changes its
    stale indexing state still reports, and a folder added back under another name is not written under the old one.

    Raises:
        StoreBusyError: if the collection lock is not acquired within ``INGEST_LOCK_TIMEOUT_S``; the change is
            not synced (the watcher logs it), and the next change triggers a sync again.
    """
    if app.state.sync_result == StartupSyncResult.SUPPRESSED:
        logger.warning(
            "watcher: ingest for collection %r SKIPPED — the "
            "startup sync is suppressed (the previous run died "
            "mid-ingest). Resume manually with POST /sync or "
            "`archon-search sync` once the cause is addressed.",
            col_name,
        )
        return
    async with app.state.search_store.collection_writer(col_name):
        if not await app.state.collection_sync.is_configured(col_name, source_path):
            logger.info(
                "watcher: change in %r ignored — that folder is no longer configured as collection %r (deleted)",
                source_path,
                col_name,
            )
            return
        await app.state.collection_sync.sync_collection(col_name, Path(source_path))


async def _run_startup_sync(
    job_store: JobStore,
    app_state: State,
    cols: list[str],
) -> None:
    """Run the lifespan's startup collection sync, job-backed and lock-held.

    Hoisted to module level (fix-brief-C item 5): this used to be a closure
    over ``job_store``/``app``/``all_cols`` inside ``create_app``'s lifespan,
    which directly caused the app.py boundary bug where a shutdown mid-sync
    was misclassified — a closure hides its captured state from anything
    outside the enclosing function, including tests and reviewers. Every
    dependency is now an explicit parameter instead of a capture.

    Job-backed so the crash-loop guard arms itself — see
    ``_start_startup_sync_job``. The job row is written here, not in the
    lifespan body: startup must not do file I/O before it yields, or the port
    stays closed while it happens.

    ``job_id`` starts ``None`` and is assigned inside the ``try:`` — belt-and-
    braces so a non-``Exception`` ``BaseException`` out of
    ``_start_startup_sync_job`` still leaves ``job_id`` defined for the
    ``except`` handlers below (they would otherwise hit ``UnboundLocalError``
    instead of failing loudly and coherently).
    """
    job_id: str | None = None
    try:
        job_id = _start_startup_sync_job(job_store)
        # A wedged/oversized sync must not leave /ready gated at 503 for the
        # process lifetime — see _STARTUP_SYNC_TIMEOUT_SECONDS.
        async with asyncio.timeout(_STARTUP_SYNC_TIMEOUT_SECONDS):
            # Held for the whole sync so a POST /sync arriving during startup
            # gets a 409 instead of starting a second, concurrent sync over
            # the same collections.
            async with app_state.sync_lock:
                result = await app_state.collection_sync.sync(cols)
            if result.errors:
                # sync() does not raise on a per-collection failure — it
                # accumulates messages in SyncResult.errors and returns
                # normally, so this is the common failure mode (missing path,
                # ingest error, chunk-size reindex failure).
                app_state._startup_sync_failed = True
                app_state.sync_result = StartupSyncResult.FAILED
                logger.warning(
                    "startup sync completed with %d error(s): %s",
                    len(result.errors),
                    result.errors,
                )
                _finish_startup_sync_job(
                    job_store,
                    job_id,
                    status=JobStatus.FAILED,
                    error=_STARTUP_SYNC_ERROR_PARTIAL,
                )
            else:
                logger.info("startup sync complete (%d collection(s))", len(cols))
                app_state.sync_result = StartupSyncResult.DONE
                _finish_startup_sync_job(
                    job_store,
                    job_id,
                    status=JobStatus.DONE,
                    result={
                        "added": result.added,
                        "removed": result.removed,
                        "unchanged": result.unchanged,
                        "errors": result.errors,
                        "skipped": result.skipped,
                        "updated": result.updated,
                    },
                )
    except asyncio.CancelledError:
        logger.info("startup sync cancelled during shutdown")
        app_state.sync_result = StartupSyncResult.FAILED
        # CANCELLED, not FAILED: an ordinary clean shutdown is not a failure, and
        # the job row is the ledger operators read during an incident. Mirrors
        # routes_sync._sync_task, which records the same event the same way.
        _finish_startup_sync_job(job_store, job_id, status=JobStatus.CANCELLED)
        raise
    except TimeoutError:
        logger.warning(
            "startup sync timed out after %.0fs; marking sync failed so /ready "
            "can recover instead of gating forever",
            _STARTUP_SYNC_TIMEOUT_SECONDS,
        )
        app_state._startup_sync_failed = True
        app_state.sync_result = StartupSyncResult.FAILED
        _finish_startup_sync_job(
            job_store,
            job_id,
            status=JobStatus.FAILED,
            error=_STARTUP_SYNC_ERROR_TIMEOUT,
        )
    except BaseException as exc:
        logger.warning("startup sync failed: %s", exc, exc_info=True)
        app_state._startup_sync_failed = True
        app_state.sync_result = StartupSyncResult.FAILED
        _finish_startup_sync_job(
            job_store,
            job_id,
            status=JobStatus.FAILED,
            error=_STARTUP_SYNC_ERROR_FAILED,
        )


def _multilingual_model_path() -> Path:
    """Return the lid.176.ftz model path, resolved lazily on every call.

    Derived from ``get_fasttext_models_dir()`` so ``ARCHON_SEARCH_DATA_DIR``
    redirects the model lookup at call time, not at import time. Imports
    ``FASTTEXT_MODEL_FILENAME`` lazily to avoid an eager ``language_detector``
    import at module load.
    """
    from archon_search.language_detector import FASTTEXT_MODEL_FILENAME

    return get_fasttext_models_dir() / FASTTEXT_MODEL_FILENAME


def _import_fasttext() -> Any:
    """Import fasttext; raises ImportError if the package is not installed."""
    import fasttext  # type: ignore[import-untyped]
    return fasttext


def _check_multilingual_deps(config: SearchConfig) -> None:
    """Check that multilingual dependencies are present when multilingual=True.

    Called synchronously in ``create_app()`` before ``SearchPipeline`` is
    constructed.  Raises ``RuntimeError`` with an actionable message when:

    - ``fasttext-predict`` is not installed, or
    - ``lid.176.ftz`` model file is absent.

    No-ops when ``config.multilingual`` is ``False``.
    """
    if not config.multilingual:
        return

    # Check 1 — package availability
    try:
        _import_fasttext()
    except ImportError:
        raise RuntimeError(
            "multilingual=true but fasttext-predict is not installed; "
            f"run: {extra_install_hint('multilingual')}"
        )

    # Check 2 — model file presence
    if not _multilingual_model_path().exists():
        raise RuntimeError(
            "multilingual=true but lid.176.ftz model is missing; "
            "run: archon-search wizard --multilingual"
        )


def _check_provider_deps(config: SearchConfig) -> None:
    """Check that provider package deps are present for HyDE / RAG Fusion.

    Firing is provider-specific: the ``ollama`` and ``openai`` guards fire
    unconditionally (any configured non-default provider is an explicit opt-in),
    but the ``anthropic`` guard fires ONLY when the feature is enabled —
    ``anthropic`` is the default provider (config.py), so an unconditional import
    guard would require ``archon-search[hyde]`` on every install and break the
    optional-extras model. ``claude_cli`` is never guarded (no pip package;
    availability is the ``claude`` binary on PATH with graceful runtime degradation).
    ``llama_cpp`` is never guarded either: httpx is a core dependency (no optional
    import), llama-server needs no API key, and reachability is a runtime concern
    handled by the non-blocking probe in ``model_validation.py`` — warn, never
    raise, at ``create_app()`` time.
    """
    # Per-provider firing rule: ollama/openai unconditional; anthropic enabled-gated;
    # claude_cli never (see docstring). `enabled` is consumed only by the anthropic branch.
    for label, enabled, provider, model in (
        ("hyde", config.hyde.enabled, config.hyde.provider, config.hyde.model),
        ("rag_fusion", config.rag_fusion.enabled, config.rag_fusion.provider, config.rag_fusion.model),
    ):
        if provider == "ollama":
            try:
                import ollama  # type: ignore[import-untyped]  # noqa: F401
            except ImportError:
                raise ConfigError(
                    f"[{label}] provider='ollama' but the 'ollama' package is not installed; "
                    f"run: {extra_install_hint('ollama')}"
                )
            # _apply_toml already rejects empty model via ConfigError for the TOML path;
            # this guard covers programmatic construction with model=''.
            if not model:
                raise ConfigError(
                    f"[{label}] provider='ollama' requires a non-empty model name; "
                    f"set [{label}].model in archon-search.toml"
                )
        elif provider == "openai":
            try:
                import openai  # type: ignore[import-untyped]  # noqa: F401
            except ImportError:
                raise ConfigError(
                    f"[{label}] provider='openai' but the 'openai' package is not installed; "
                    f"run: {extra_install_hint('openai-provider')}"
                )
            # _apply_toml already rejects empty model via ConfigError for the TOML path;
            # this guard covers programmatic construction with model=''.
            if not model:
                raise ConfigError(
                    f"[{label}] provider='openai' requires a non-empty model name; "
                    f"set [{label}].model in archon-search.toml"
                )
        elif provider == "anthropic" and enabled:
            # Enabled-gated, unlike ollama/openai above: 'anthropic' is the default
            # provider (config.py), so an unconditional import guard would require the
            # package on every server start and break the optional-extras philosophy.
            # Only enforce it when the feature is actually turned on.
            try:
                import anthropic  # noqa: F401
            except ImportError:
                raise ConfigError(
                    f"[{label}] enabled=true with provider='anthropic' but the 'anthropic' "
                    f"package is not installed; run: {extra_install_hint('hyde')}"
                )
        # provider='claude_cli' is intentionally not guarded: it has no pip package
        # and resolves availability via the `claude` binary on PATH, which the shared client
        # (llm_client/claude_cli_client.py) reports as a call failure at runtime.
        # provider='llama_cpp' is intentionally not guarded: httpx is a core
        # dependency (no optional import) and llama-server needs no API key.
        # Unreachability is warned-not-blocked by the async startup probe in
        # model_validation.py, not by this synchronous, network-free check.


def _check_graph_deps(config: SearchConfig) -> None:
    """Check that graph dependencies are present when graph.enabled=True.

    Called synchronously in ``create_app()`` before ``SearchPipeline`` is
    constructed.  Raises ``ConfigError`` with an actionable message when
    ``gliner`` is not installed.

    No-ops when ``config.graph.enabled`` is ``False``.
    """
    # 2026-08-19-030: delegates to the single implementation shared with
    # `pipeline.create_pipeline`, so the two construction-time guards cannot drift.
    from archon_search.graph_extractor import ensure_graph_engine_importable

    ensure_graph_engine_importable(config.graph)


def _missing_graph_package(graph: GraphConfig) -> str | None:
    """The WARNING text when the enabled graph's provider package cannot be imported, else ``None`` (C12, S16).

    Unlike HyDE and RAG Fusion (``_check_provider_deps`` refuses to start), a missing graph package is no startup error:
    ``create_app`` logs this text, ``_build_graph_client`` composes no client (graph enrichment stays off: no community
    summary, no model call) and the server starts. A graph that is off needs no package, so it is never reported.
    """
    problem = check_provider_package(graph.provider) if graph.enabled else None
    if problem is None:
        return None
    prefix = f"[graph] provider={problem.package!r} but the {problem.package!r} package {problem.detail}"
    consequence = "graph enrichment stays off (communities are built without summaries)"
    return f"{prefix}; {consequence}" + (f"; run: {problem.install_hint}" if problem.install_hint else "")


def _configure_openapi(app: FastAPI) -> None:
    """Override app.openapi with a closure that adds BearerAuth security scheme
    and per-path security annotations to all non-public endpoints."""

    def custom_openapi() -> dict:
        if app.openapi_schema:
            return app.openapi_schema
        schema = get_openapi(
            title="archon-search",
            version=_VERSION,
            description="REST API for archon-search document search and collection management",
            routes=app.routes,
        )
        schema.setdefault("components", {})
        schema["components"].setdefault("securitySchemes", {})
        schema["components"]["securitySchemes"]["BearerAuth"] = {
            "type": "http",
            "scheme": "bearer",
        }
        # _EXEMPT_PATHS: only /health is a real schema exemption (appears in paths);
        # /docs, /openapi.json, /redoc are defensive — FastAPI never includes them in the schema.
        for path, path_item in schema.get("paths", {}).items():
            if path in _EXEMPT_PATHS:
                continue
            for operation in path_item.values():
                if isinstance(operation, dict):
                    operation["security"] = [{"BearerAuth": []}]
        app.openapi_schema = schema
        return schema

    app.openapi = custom_openapi  # type: ignore[method-assign]


def _embedder_backend(model_name: str, device: str) -> EmbedderBackend:
    """The configured embedder; a name outside the registry yields a backend that fails every encode.

    The failure surfaces through warm-up / model validation as ``checks.models == "fail"`` with the
    ``unsupported model ...; supported: ...`` text logged, so startup is not aborted (S750).
    """
    try:
        return ModelEmbedder(model_name, device=device)
    except UnsupportedModelError as exc:
        logger.warning("%s", exc)
        return UnsupportedModelEmbedder(exc)


def _reranker_backend(model_name: str, device: str) -> RerankerBackend:
    """The configured reranker; a name outside the registry yields a backend that fails every predict (S750)."""
    try:
        return ModelReranker(model_name, device=device)
    except UnsupportedModelError as exc:
        logger.warning("%s", exc)
        return UnsupportedModelReranker(exc)


def _build_graph_client(graph: GraphConfig, *, rate_limit_rpm: int | None) -> LlmClient | None:
    """The shared LLM client of the graph feature, from ``[graph]`` alone.

    ``None`` when no provider is configured, or when the graph is enabled and its package is missing (C12: graph
    enrichment stays off).
    *rate_limit_rpm* is ``[graph].extraction_rate_limit_rpm`` for the production client (the client layer applies it to
    ``anthropic`` and ``claude_cli``) and ``None`` for the startup probe's throwaway client.
    """
    if graph.provider is None or _missing_graph_package(graph) is not None:
        return None
    return build_llm_client(
        provider=graph.provider,
        model=graph.extraction_model or "",
        ollama_base_url=graph.ollama_base_url,
        llama_cpp_base_url=graph.llama_cpp_base_url,
        ollama_context_tokens=graph.ollama_context_tokens,
        rate_limit_rpm=rate_limit_rpm,
    )


def _build_description_client(description: DescriptionConfig) -> LlmClient | None:
    """The shared LLM client of the description feature, from ``[description]`` alone.

    ``None`` while ``[description]`` is disabled (the default): no client is built and no provider can be touched (S19).
    ``claude_cli`` retries nothing (the prompt holds excerpts a retry would send twice). The lifespan resolves this
    client's context window with the other features' and the lifecycle's generator calls it.
    """
    if not description.enabled:
        return None
    return build_llm_client(
        provider=description.provider,
        model=description.model,
        ollama_base_url=description.ollama_base_url,
        llama_cpp_base_url=description.llama_cpp_base_url,
        ollama_context_tokens=description.ollama_context_tokens,
    )


def _build_description_lifecycle(
    description: DescriptionConfig,
    client: LlmClient,
    store: SearchStore,
    writer: DescriptionWriter,
) -> DescriptionLifecycle:
    """The description lifecycle (C5): the generator on *client* and the service that owns the generation tasks, writing
    through the shared guarded *writer*."""
    # Imported here, not at module level: only a server with ``[description]`` enabled builds a lifecycle, and the other
    # features' generators are composed the same way.
    from archon_search.description_generator import DescriptionGenerator
    from archon_search.description_lifecycle import DescriptionLifecycle

    generator = DescriptionGenerator(description, client, store)
    return DescriptionLifecycle(store, generator, writer)


def _spawn_background(state: Any, coroutine: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
    """Run *coroutine* as a task tracked in ``state._background_tasks``, so shutdown cancels and awaits it."""
    task = asyncio.create_task(coroutine)
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
    return task


async def _refresh_switched_fts(store: SearchStore, collections: list[str]) -> None:
    """Refresh the full-text index of each collection whose model switch the start found landed (best-effort: search
    scans the rows the index does not cover)."""
    for collection in collections:
        try:
            await refresh_fts(store, collection)
        except Exception:
            logger.warning("Full-text refresh after the model switch of %r failed", collection, exc_info=True)


def _start_description_startup_tasks(app: FastAPI, description: DescriptionConfig) -> None:
    """Start the reachability probe and, with ``backfill_on_startup``, the backfill as background tasks (C5).

    Both are tracked in ``_background_tasks``, so shutdown cancels and awaits them with the other tasks, before the
    lifecycle drains. The probe's health finding (the unreachable WARNING and ``/status`` reachability) does not depend
    on the backfill or on how the startup sync ended, so it always starts. It sends no prompt and no document text; a
    suppressed startup sync only skips the backfill (S86: no generation call, one INFO).
    """
    state = app.state
    track = functools.partial(_spawn_background, state)

    state._description_probe_task = track(run_description_probe(state, description))
    if description.backfill_on_startup:
        state._description_backfill_task = track(
            run_description_backfill(state, state.search_store, state.description_lifecycle)
        )


def create_app(
    config: SearchConfig,
    job_store: JobStore,
    config_path: Path | str | None = None,
    scheduler: JobScheduler | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    _check_multilingual_deps(config)
    _check_graph_deps(config)
    _check_provider_deps(config)

    # C12 (S16): a missing graph provider package is a WARNING, never a refusal (HyDE and RAG Fusion refuse above);
    # `_build_graph_client` then composes no graph client, so graph enrichment stays off.
    graph_package_warning = _missing_graph_package(config.graph)
    if graph_package_warning is not None:
        logger.warning("%s", graph_package_warning)

    # C5: the description feature's startup findings (package, key, `think`, restricted chunks, privacy, off-notice);
    # silent while `[description]` is disabled apart from the off-notice, never raises.
    log_description_startup(config.description, section_present=config.description_section_present)

    api_key, key_source = load_or_generate_key()
    if api_key in config.namespaces:
        # The managed-key path resolves a TOML token first, so it would shadow the default key and silently
        # demote it from admin. The message names no token.
        raise ConfigError(
            f"[namespaces] the token for namespace {config.namespaces[api_key]!r} is not usable: "
            "it equals the default API key; give every namespace its own token"
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        # Startup: persist TOML synthetic KeyRecord objects into keys.json so that
        # GET /keys (BE-6) can surface them and active_keys() includes them.
        # This replaces synthetic records from previous runs with the current TOML state.
        # An unreadable keys.json is left untouched (S17): the server still starts, and TOML
        # tokens stay accepted through the middleware's namespaces fallback.
        try:
            await app.state.key_store.load_synthetic_records(_synthetic_records)
        except KeyStoreUnreadableError:
            logger.error("keys.json is unreadable — TOML namespace keys not persisted; keys.json left unchanged")
        await log_if_non_admin_path_ingest_is_refused(config, app.state.key_store)

        # Startup: connect search store
        await app.state.search_store.connect()
        # Before any request is served: a configured folder's name is kept from other namespaces.
        await asyncio.to_thread(reserve_configured_names, app.state.search_store, config)
        # A model switch the previous process did not finish is undone or kept before any request is served, and before
        # the migrations: a restore must not drop columns they added.
        kept_switches = await app.state.search_store.model_switch.settle_interrupted_switches()
        await app.state.search_store._run_startup_migrations()
        # Before the watcher and the startup sync, which would read a switched folder again.
        landed_switches = await build_reindex_service_from_state(app.state).reconcile_interrupted()
        # A switch cut off before its full-text refresh leaves no trace of that, so each one found landed is refreshed.
        if switched := list(dict.fromkeys(kept_switches + landed_switches)):
            _spawn_background(app.state, _refresh_switched_fts(app.state.search_store, switched))

        # Startup: warn when gc_rebuild_cpu_priority is non-normal on non-Linux platforms
        # (CPU priority reduction via os.nice() is Linux-only).
        warn_gc_cpu_priority(config)

        # Startup: warn once if legacy graph tables (pre-E2d naming) exist in the DB.
        # This check runs unconditionally so operators are notified even when
        # graph.enabled = false.  Never raises — startup continues regardless.
        try:
            await check_and_warn_legacy_graph_tables(app.state.search_store._db)
        except Exception:
            logger.warning("Legacy graph table scan failed; skipping", exc_info=True)

        # Startup: connect graph store (if graph is enabled)
        if app.state.graph_store is not None:
            try:
                await app.state.graph_store.connect()
            except Exception:
                logger.warning(
                    "Graph store failed to connect; graph extraction will be disabled",
                    exc_info=True,
                )
                app.state.graph_store = None

        # Startup: publish the embedder cache (built in create_app) and warm the models the first search needs.
        embedder_cache = shared_embedder_cache
        app.state.embedder_cache = embedder_cache
        if config.eager_load_embedders:
            metas = await app.state.search_store.get_all_collections_meta()
            # Seed with the global default: collections that pin no model resolve to it.
            distinct_models: set[str] = {config.embedding_model} | {
                resolve_active_model(m, config) for m in metas
            }
            # The default model is pinned in the cache (it is the pipeline's own embedder), so only the others compete.
            evictable_models = distinct_models - {config.embedding_model}
            if len(evictable_models) > config.embedder_cache_size:
                logger.warning(
                    "eager_load_embedders: %d distinct models exceed embedder_cache_size "
                    "(embedder_cache_size=%d non-default slots; the default model is pinned and counted in N) "
                    "— some preloaded models will be evicted before first use",
                    len(distinct_models),
                    config.embedder_cache_size,
                )
        else:
            # Warm-up runs for every deployment, not just eager_load_embedders ones
            # (S279): the cross-encoder and the default embedder are built lazily on
            # the first search, so a heavyweight profile (e.g. "max", where the cold
            # model build of BAAI/bge-reranker-base measured 91 s) blocks that request
            # past any client read timeout — the caller sees no response at all.
            # ``eager_load_embedders`` still decides the *scope*: every per-collection
            # model when on, only the global default when off.
            distinct_models = {config.embedding_model}

        warn_if_models_exceed_memory(config, distinct_models)

        # Warm-up must never be awaited here: uvicorn binds the listening socket
        # only after lifespan startup returns, so a cold model cache (3-5 min)
        # would keep the port closed for the whole window. ``warmup_result`` is
        # set to "pending" BEFORE the task starts so /ready never reports models
        # as ready during the gap between startup returning and the task running.
        app.state.warmup_result = WarmupResult.PENDING
        warmup_task = asyncio.create_task(
            run_model_warmup(
                set_result=functools.partial(setattr, app.state, "warmup_result"),
                pipeline=app.state.pipeline,
                embedder_cache=embedder_cache,
                config=config,
                model_names=sorted(distinct_models),
            )
        )
        app.state._warmup_task = warmup_task
        app.state._background_tasks.add(warmup_task)
        warmup_task.add_done_callback(app.state._background_tasks.discard)

        # All startup migrations complete before the lifespan context yields control to the request loop

        # Startup: spawn background model validation (D6 / BE-4). Never blocks
        # startup — the lazy-load contract is hard. The result is stored on
        # ``app.state.model_validation`` (None while pending) and surfaced via
        # ``GET /status`` and ``GET /ready``. The probe runs the pipeline's own embedder
        # and cross-encoder, after the warm-up has finished building them: a throwaway
        # copy of each would hold the weights twice at the startup peak. A model the
        # warm-up could not build is retried by the probe, which reports the failure.
        app.state.model_validation = None

        async def _validate_pipeline_models() -> None:
            pipeline = app.state.pipeline
            app.state.model_validation = await validate_models_async(
                config,
                timeout_seconds=config.validation_timeout_seconds,
                embedder=pipeline.global_embedder.backend,
                reranker=pipeline.reranker.backend if pipeline.reranker is not None else None,
                # A fresh, unthrottled client: the probe must not take a slot of the production graph rate limit.
                graph_client_factory=lambda: _build_graph_client(config.graph, rate_limit_rpm=None),
            )

        async def _run_model_validation() -> None:
            try:
                # Inside the try: a raise here would otherwise leave model_validation
                # None — ``checks.models: pending`` and /ready 503 forever (S631).
                await asyncio.wait({warmup_task})
                await _validate_pipeline_models()
            except asyncio.CancelledError:
                logger.info("validation cancelled during shutdown")
                raise
            except BaseException as exc:
                logger.warning("model validation task failed unexpectedly: %s", exc, exc_info=True)
                from archon_search.model_validation import (
                    VALIDATION_TASK_FAILED_WARNING,
                    failed_result,
                )

                app.state.model_validation = await failed_result(
                    VALIDATION_TASK_FAILED_WARNING, config
                )

        validation_task = asyncio.create_task(_run_model_validation())
        app.state._background_tasks.add(validation_task)
        validation_task.add_done_callback(app.state._background_tasks.discard)

        # Startup: a failed warm-up heals itself (H2). Without a timer-driven retry only a
        # search or an ingest warmed the models again, so a replica an orchestrator kept
        # traffic away from stayed 503 for the process lifetime. Runs after the warm-up and
        # re-runs the model validation once the default models are warm: the stored result
        # describes the failure, which would otherwise outlive it.
        async def _recover_failed_warmup() -> None:
            await asyncio.wait({warmup_task})
            if app.state.warmup_result != WarmupResult.FAILED:
                return
            await run_warmup_recovery(
                set_result=functools.partial(setattr, app.state, "warmup_result"),
                pipeline=app.state.pipeline,
                embedder_cache=embedder_cache,
                config=config,
                model_names=sorted(distinct_models),
                on_recovered=_validate_pipeline_models,
            )

        recovery_task = asyncio.create_task(_recover_failed_warmup())
        app.state._background_tasks.add(recovery_task)
        recovery_task.add_done_callback(app.state._background_tasks.discard)

        # Startup: resolve the context window of every enabled feature's shared LLM client and log the window
        # WARNINGs (unset or oversized Ollama window, failed llama_cpp probe; BE-10, C1). A background task, like
        # the validation above: a provider host that does not answer must never hold the port closed. Always
        # created, so the task is awaitable even when no feature is enabled.
        window_features = [
            FeatureClient(feature, client)
            for feature, enabled, client in (
                ("hyde", config.hyde.enabled, app.state.hyde_client),
                ("rag_fusion", config.rag_fusion.enabled, app.state.rag_fusion_client),
                ("graph", config.graph.enabled, app.state.graph_client),
                ("description", config.description.enabled, app.state.description_client),
            )
            if enabled and client is not None
        ]
        app.state._llm_window_task = asyncio.create_task(resolve_context_windows(window_features))
        app.state._background_tasks.add(app.state._llm_window_task)
        app.state._llm_window_task.add_done_callback(app.state._background_tasks.discard)

        # Startup: install the real export/import dispatch closure on the
        # scheduler and start it. The placeholder dispatch passed to
        # ``JobScheduler(...)`` in ``run_server()`` is replaced here, once
        # ``app.state.search_store``, ``pipeline``, and ``embedder_cache`` are
        # ready. Without this reassignment the scheduler would either fail
        # outright or mark every dispatched job FAILED.
        if scheduler is not None:
            from archon_search.server.routes_export import (
                _export_task,
                _import_task,
            )
            from archon_search.types import ExportJob, ImportJob, MigrationJob

            def _real_dispatch(job: ExportJob | ImportJob | MigrationJob) -> None:
                if isinstance(job, ExportJob):
                    if job.source == "backup":
                        # For backup-sourced jobs, call _drain_completed() immediately
                        # after the export task finishes so that rotation happens
                        # synchronously with the backup completion rather than waiting
                        # for the _completion_loop's 60-second poll (S476).
                        _bl = app.state.backup_loop
                        _j = job

                        async def _backup_export_with_rotation(
                            export_job: ExportJob = _j,
                            backup_loop: BackupLoop = _bl,
                        ) -> None:
                            await _export_task(
                                export_job,
                                app.state.job_store,
                                app.state.search_store,
                                config,
                            )
                            backup_loop._drain_completed()

                        task = asyncio.create_task(_backup_export_with_rotation())
                    else:
                        task = asyncio.create_task(
                            _export_task(
                                job,
                                app.state.job_store,
                                app.state.search_store,
                                config,
                            )
                        )
                elif isinstance(job, ImportJob):
                    task = asyncio.create_task(
                        _import_task(
                            job,
                            app.state.job_store,
                            app.state.search_store,
                            app.state.pipeline,
                            app.state.embedder_cache,
                            config,
                        )
                    )
                elif isinstance(job, MigrationJob):
                    from archon_search.server.routes_collections import _migration_task
                    task = asyncio.create_task(
                        _migration_task(
                            job=job,
                            job_store=app.state.job_store,
                            search_store=app.state.search_store,
                            # spec=None: _migration_task fetches the pending REWRITE spec itself
                        )
                    )
                else:
                    raise TypeError(
                        f"_real_dispatch: unsupported job type {type(job).__name__}"
                    )
                scheduler.register_task(task)

            scheduler.dispatch_fn = _real_dispatch
            scheduler_task = asyncio.create_task(scheduler.run())
            app.state._background_tasks.add(scheduler_task)
        app.state.scheduler = scheduler

        # Startup: instantiate BackupLoop and start it as a background task.
        # The trigger loop self-exits when ``backup.interval_hours == 0``; the
        # completion loop always runs to drain any in-flight jobs left from a
        # previous session. Always present on ``app.state`` so observability
        # endpoints (``GET /status``) can read its state unconditionally.
        backup_loop = BackupLoop(
            job_store=app.state.job_store,
            search_store=app.state.search_store,
            config=config.backup,
            data_dir=get_data_dir(),
        )
        app.state.backup_loop = backup_loop
        backup_task = asyncio.create_task(backup_loop.run())
        app.state._background_tasks.add(backup_task)
        backup_task.add_done_callback(app.state._background_tasks.discard)

        # Startup: instantiate MaintenanceLoop and start it as a background task.
        # Always present on app.state so trigger routes and status endpoints can
        # reach it unconditionally, even when interval_hours == 0 (disabled schedule).
        maintenance_loop = MaintenanceLoop(
            job_store=app.state.job_store,
            search_store=app.state.search_store,
            config=config.maintenance,
            data_dir=get_data_dir(),
            graph_store=_graph_store,
            graph_config=config.graph,
            graph_client=app.state.graph_client,
            # Failed-ingest retries run through POST /ingest's ingest task (jobs/ never imports server/).
            dispatch_retry=make_retry_dispatcher(app.state),
            # A pass that removes documents (orphan sweep, expiry) may regenerate a description (no-op without a lifecycle).
            on_documents_removed=app.state.pipeline.finalize_after_removal,
        )
        app.state.maintenance_loop = maintenance_loop
        # Removing a collection's graph tables first stops the loop's graph tasks for it (the store imports no jobs/).
        app.state.search_store.stop_graph_work = maintenance_loop.stop_graph_work
        maintenance_task = asyncio.create_task(maintenance_loop.run())
        app.state._background_tasks.add(maintenance_task)
        maintenance_task.add_done_callback(app.state._background_tasks.discard)

        # E2f BE-5: wire post-ingest synonym enrichment callback.
        # Both SearchPipeline (created in create_app, sync) and MaintenanceLoop
        # (created above in lifespan, async) are siblings — the wiring happens here,
        # after both exist.  pipeline.py holds only a Callable — no MaintenanceLoop import.
        app.state.pipeline.on_synonym_edges_written = (
            maintenance_loop.schedule_synonym_enrichment
        )

        # E2g BE-7: wire post-ingest PageRank recompute callback. Same
        # sibling-construction-order rationale as the synonym-enrichment wiring
        # above — both SearchPipeline and MaintenanceLoop already exist here.
        app.state.pipeline.on_defref_edges_written = (
            maintenance_loop.schedule_pagerank_recompute
        )

        # Startup: initialise telemetry if enabled
        if config.telemetry.enabled:
            log_dir = Path(config.telemetry.log_dir).expanduser()
            ensure_private_dir(log_dir)
            pruner = Pruner(log_dir, config.telemetry.retention_days)
            await asyncio.to_thread(pruner.prune_once)
            writer = TelemetryWriter(log_dir)
            app.state._background_tasks.add(await writer.start())
            app.state._background_tasks.add(await pruner.start())
            app.state.telemetry_writer = writer
        else:
            app.state.telemetry_writer = None

        # Startup: load or create the HMAC salt for telemetry doc_id hashing (D8 / BE-2).
        # ``load_or_create_salt`` is synchronous (file I/O); run it in a thread so
        # the event loop is not blocked. The result is stored on app.state in two forms:
        # - ``app.state.salt_bytes``: raw bytes (or None), read by _build_telemetry_status (BE-5)
        # - ``app.state.doc_id_hasher``: a Callable[[str], str] closure (or None),
        #   injected into routes and the MCP sub-app at construction time (BE-4).
        # Both are unconditional (mirrors backup_loop / model_validation pattern).
        salt_path = get_data_dir() / ".telemetry-salt"
        app.state.salt_bytes = None
        app.state.doc_id_hasher = None
        app.state.salt_bytes = await asyncio.to_thread(
            load_or_create_salt,
            config.telemetry.hash_doc_ids,
            salt_path,
        )
        if app.state.salt_bytes is not None:
            app.state.doc_id_hasher = functools.partial(hash_doc_id, app.state.salt_bytes)
        # The same salt keys the log fingerprints of query text (``_privacy._query_fingerprint``); without
        # one, they stay keyed by a random per-process secret.
        configure_query_fingerprint_salt(app.state.salt_bytes)

        # Startup: mount the MCP HTTP app at /mcp on the existing FastAPI app
        # (D9 / BE-2). Done here — inside the lifespan, after all REST objects are
        # ready — so create_mcp_http_app() receives fully-constructed dependencies.
        # FastMCP's StreamableHTTPSessionManager task group only starts when the
        # sub-app's own lifespan is entered, so the mount is wrapped in an explicit
        # lifespan delegation (mcp_starlette.router.lifespan_context). The mount
        # itself happens AFTER that context has entered, so a failed startup never
        # leaves a zombie /mcp route (Starlette has no app.unmount()). See ADR 09.
        # Always present on app.state so _build_mcp_status can read it
        # unconditionally (mirrors backup_loop / maintenance_loop / model_validation).
        app.state.mcp_bound = False
        try:
            async with AsyncExitStack() as _mcp_stack:
                if config.mcp.enabled:
                    try:
                        from archon_search.server.mcp import create_mcp_http_app
                        mcp_starlette = create_mcp_http_app(
                            pipeline=app.state.pipeline,
                            writer=app.state.telemetry_writer,
                            config=config,
                            embedder_cache=app.state.embedder_cache,
                            job_store=app.state.job_store,
                            state_store=app.state.state_store,
                            hyde_generator=app.state.hyde_generator,
                            rag_fusion_generator=app.state.rag_fusion_generator,
                            key_store=app.state.key_store,
                            doc_id_hasher=app.state.doc_id_hasher,
                            graph_store=app.state.graph_store,
                            # One current default key for both transports: MCP auth and
                            # rotate_key read app.state.api_key; rotate_key publishes to it. The collection
                            # tools build their service from the same state.
                            app_state=app.state,
                            description_lifecycle=app.state.description_lifecycle,
                            description_writer=app.state.description_writer,
                        )
                        await _mcp_stack.enter_async_context(
                            mcp_starlette.router.lifespan_context(app)
                        )
                        app.mount("/mcp", mcp_starlette)
                        logger.info("MCP HTTP endpoint mounted at /mcp")
                        app.state.mcp_bound = True
                    except Exception:
                        logger.warning(
                            "MCP server failed to start; continuing without MCP", exc_info=True
                        )

                # Startup: record the names of the configured folders and drop those the config no longer holds. It
                # runs before the watcher and the startup sync name the folders (the sync rewrites its manifest,
                # which may hold the only copy of a name), watching or not. Awaited although startup never awaits slow
                # work: it is two small reads and one atomic write, in a thread to keep the loop free.
                from archon_search.sync import remember_folder_names

                try:
                    await asyncio.to_thread(remember_folder_names, config)
                except Exception:
                    logger.warning(
                        "Could not record the configured folder names; continuing without",
                        exc_info=True,
                    )

                # Startup: create filesystem watcher when watch=True, also with no
                # configured folder, so a folder added later can be watched.
                # The WatcherManager fires a callback when files change in a
                # collection's source directory; the callback calls
                # collection_sync.sync_collection(), which tags the resulting
                # chunks ingested_by="watcher" unless it detects a genuine
                # reindex trigger, in which case it uses "reindex" (S276).
                if config.watch:
                    try:
                        from archon_search.watcher import WatcherManager
                        all_collections = (
                            list(config.pinned_collections) + list(config.collections)
                        )
                        desired = app.state.collection_sync.build_desired(all_collections)

                        async def _watch_callback(col_name: str) -> None:
                            # Resolved now, not from a startup snapshot: folders come and go at run time.
                            source_path = wm.path_of(col_name)
                            if source_path is None:
                                logger.info(
                                    "Watcher fired for unknown collection %r; skipping",
                                    col_name,
                                )
                                return
                            # Crash-loop guard, watcher half, and the collection-writer registration: see
                            # _sync_watched_collection.
                            await _sync_watched_collection(app, col_name, str(source_path))

                        wm = WatcherManager(
                            on_change=_watch_callback,
                            loop=asyncio.get_running_loop(),
                        )
                        for col_name, path_str in desired.items():
                            wm.add(col_name, Path(path_str))
                        app.state.watcher_manager = wm
                        logger.info(
                            "Filesystem watcher started for %d collection(s): %s",
                            len(desired),
                            sorted(desired),
                        )
                    except Exception:
                        logger.warning(
                            "Filesystem watcher failed to start; continuing without watching",
                            exc_info=True,
                        )

                # Startup: sync collections (detects chunk_size changes, auto-reindex).
                # Never awaited here: uvicorn binds the listening socket only after
                # lifespan startup returns, so a full corpus sync would keep the port
                # closed — clients would get ConnectError instead of a 503.
                all_cols = list(config.pinned_collections) + list(config.collections)
                # Sticky suppression (fix-brief-C item 1): suppress when EITHER
                # loading the job store just rewrote an ingest-family job to
                # FAILED/"process_restart" (a fresh crash detected THIS boot) OR
                # a previous boot already suppressed and the operator has not
                # yet run a clean POST /sync (the sentinel file from that boot
                # still exists). Without the second half, suppression lasted
                # exactly one boot: by the boot after the crash the job row is
                # already terminal (FAILED, not RUNNING), so
                # crashed_ingest_on_load alone would silently re-arm the loop
                # under any supervisor that restarts more than once. Read only
                # — .exists() is not slow work, so this stays safe before yield.
                # A watching server with no folder counts too: a folder added at run time is watched, and the watcher
                # reads the same state.
                sync_suppressed = (all_cols or app.state.watcher_manager is not None) and (
                    job_store.crashed_ingest_on_load
                    or get_sync_suppressed_file().exists()
                )
                if sync_suppressed:
                    # No task is created, so /ready stays 200 — the state is
                    # degraded-but-ready, surfaced on GET /status.
                    logger.warning(
                        "startup sync SUPPRESSED for %d collection(s): the previous run "
                        "died mid-ingest (job marked 'process_restart'). The index may be "
                        "stale — resume manually with POST /sync or `archon-search sync` "
                        "once the cause is addressed.",
                        len(all_cols),
                    )
                    # Fail-open: a write failure must not fail startup — see
                    # write_sync_suppressed_sentinel's own docstring.
                    write_sync_suppressed_sentinel()
                    app.state.sync_result = StartupSyncResult.SUPPRESSED
                elif all_cols:
                    app.state.sync_result = StartupSyncResult.PENDING
                    sync_task = asyncio.create_task(
                        _run_startup_sync(job_store, app.state, all_cols)
                    )
                    app.state._startup_sync_task = sync_task
                    app.state._background_tasks.add(sync_task)
                    sync_task.add_done_callback(app.state._background_tasks.discard)

                # Startup: the hybrid-routing finding (S37). It reads every collection row, so it is a tracked
                # background task: it never raises and never delays the socket.
                app.state._description_hybrid_task = _spawn_background(
                    app.state,
                    warn_hybrid_without_descriptions(config.routing_strategy, app.state.search_store),
                )

                # Startup: the description feature's own tasks (C5), after the sync decision above so the backfill can
                # wait for the sync and be skipped when it is suppressed. Neither blocks boot.
                if config.description.enabled:
                    _start_description_startup_tasks(app, config.description)

                yield
        finally:
            # Shutdown: stop filesystem watcher before disconnecting the store.
            if app.state.watcher_manager is not None:
                try:
                    await app.state.watcher_manager.stop_all()
                except Exception:
                    logger.warning("Filesystem watcher stop_all() raised", exc_info=True)

            # Shutdown ordering is load-bearing in three directions at once:
            # - the telemetry writer must drain BEFORE its own background task is
            #   cancelled — drain_and_stop() cancels writer._task internally, so
            #   cancelling app.state._background_tasks first would leave
            #   queue.join() unsatisfiable and every buffered entry would be lost.
            # - background tasks (startup sync, model warm-up, model validation)
            #   must be cancelled and drained BEFORE the stores disconnect, or an
            #   in-flight task keeps calling into a closed store.
            # - the description lifecycle shuts down in two phases around the cancel: closed BEFORE it (a cancelled
            #   ingest asking late is refused) and drained AFTER it (every generation is cancelled and awaited).
            # Draining telemetry first, then closing the lifecycle and cancelling the rest, then draining the lifecycle,
            # then disconnecting the stores last satisfies all three.
            if app.state.telemetry_writer is not None:
                await app.state.telemetry_writer.drain_and_stop()

            # Description lifecycle phase 1: refuse every request from now on. An ingest task cancelled below asks for a
            # generation as its last act; it must find the service closed and start nothing (S85).
            if app.state.description_lifecycle is not None:
                app.state.description_lifecycle.close()

            tasks = list(app.state._background_tasks)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

            # Description lifecycle phase 2: cancel and await every generation, after the tasks above are gone and before
            # the stores disconnect, so no description is half written and no provider call outlives the store (S35).
            if app.state.description_lifecycle is not None:
                await app.state.description_lifecycle.drain()

            # The cloud wrappers hold a pooled SDK client for the life of the process (the other providers have nothing
            # to close); with the generations and the maintenance loop's rebuilds gone, close each shared client here
            # instead of leaving it to be closed on a dead event loop. A client that is off is None; one failing close
            # must not skip the others.
            for client_state in ("hyde_client", "rag_fusion_client", "graph_client", "description_client"):
                aclose = getattr(getattr(app.state, client_state), "aclose", None)
                if aclose is not None:
                    try:
                        await aclose()
                    except Exception:
                        logger.debug("%s aclose() failed", client_state, exc_info=True)

            # Shutdown: disconnect search store
            await app.state.search_store.disconnect()

            # Shutdown: disconnect graph store (if enabled)
            if app.state.graph_store is not None:
                await app.state.graph_store.disconnect()

    # Instantiate the key store pointing to keys.json under the data directory.
    # The mounted MCP app receives this same instance (app.state.key_store), so REST and
    # MCP rotations share its rotation_lock; cross-process visibility is achieved because
    # active_keys() re-reads from disk on every call.
    key_store = KeyStore(get_keys_file())

    # Build synthetic KeyRecord objects from the TOML [namespaces] map once at
    # construction time. The actual write to keys.json happens inside the lifespan
    # (async context). Synthetic records have id=None and no expires_at.
    _synthetic_records = [
        KeyRecord(
            id=None,
            token_hash=hash_token(raw_token),
            namespace=ns,
            label=ns,  # label mirrors the TOML namespace name for operator identification
            created_at=datetime.now(UTC),
            expires_at=None,
            status="active",
            admin=False,  # TOML [namespaces] tokens are never admin keys
        )
        for raw_token, ns in config.namespaces.items()
    ]

    # ``/docs`` and ``/redoc`` exist only when ``[server].docs_enabled``; ``/openapi.json`` always exists but
    # needs a bearer token unless docs are enabled (the Swagger UI page fetches it without credentials).
    app = FastAPI(
        title="archon-search",
        lifespan=lifespan,
        docs_url="/docs" if config.docs_enabled else None,
        redoc_url="/redoc" if config.docs_enabled else None,
    )
    # ``namespaces=config.namespaces`` is kept for backward compatibility. TOML
    # tokens are also registered as synthetic KeyRecord objects (path 1, above),
    # so the TOML namespace dict (path 2) is a defense-in-depth fallback that
    # activates only if the synthetic write failed. The managed-key path always
    # wins on early-exit, making path 2 redundant in normal operation, but
    # removing it would silently break any direct construction of APIKeyMiddleware
    # without a key_store — the plan requires backward-compat to be unchanged.
    app.add_middleware(
        APIKeyMiddleware,
        api_key=api_key,
        namespaces=config.namespaces,
        key_store=key_store,
        exempt_paths=_EXEMPT_PATHS | DOCS_PATHS if config.docs_enabled else _EXEMPT_PATHS,
    )
    # OpenAI401Middleware must be added AFTER APIKeyMiddleware (Starlette LIFO —
    # last-added is outermost) so it wraps the 401 response before it leaves the
    # server.  Guard: only registered when openai_shim.enabled = true.
    if config.openai_shim.enabled:
        from archon_search.server.routes_openai_shim import OpenAI401Middleware
        app.add_middleware(OpenAI401Middleware)
    # Outside authentication and routing (an oversized body is refused before either sees it), inside CORS (so the
    # 413 carries the CORS headers and a browser client of a configured origin can read it) and inside
    # RequestContextMiddleware (so it carries the request id).
    install_body_size_limit(app, config.max_request_body_mb * BYTES_PER_MIB)
    # Cross-origin browser access is opt-in: the API authenticates with a Bearer header (never cookies), so with no
    # ``[server].cors_origins`` no CORS header is sent and a page on another origin cannot use it. Never ``*``,
    # never credentials.
    if config.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=config.cors_origins,
            allow_methods=_CORS_ALLOWED_METHODS,
            allow_headers=_CORS_ALLOWED_HEADERS,
            allow_credentials=False,
        )
    app.add_middleware(
        RequestContextMiddleware,
        header_name=config.observability.request_id_header,
    )
    # The outermost middleware of the application: a client that aborts a search, a search with context or an explain stops the work it started
    # (S12: a ``claude`` child must not outlive it). It has to read the server's own ``receive``; behind
    # ``BaseHTTPMiddleware`` a disconnect is never seen. The MCP tools (``/mcp``) are covered by their own middleware inside
    # the mounted MCP app (``mcp_disconnect``): they are not plain request/response routes.
    app.add_middleware(CancelOnDisconnectMiddleware, method="POST", paths=("/search", "/explain", "/search-with-context"))
    logger.info("API key authentication enabled (source: %s)", key_source)
    app.state.key_store = key_store
    # The server's current default key: POST /keys/rotate and the mounted MCP rotate_key
    # read the key to retire from it and publish the new key to it after a successful
    # rotation; both auth middlewares accept it on the legacy path.
    app.state.api_key = api_key
    # Keys the graph-viewer view tokens (see ``graph_view_token``); random per process, so tokens die on restart.
    app.state.graph_view_secret = secrets.token_bytes(GRAPH_VIEW_SECRET_BYTES)
    app.state.config = config
    app.state.job_store = job_store
    app.state.config_path = Path(config_path) if config_path is not None else None
    # What a client-supplied ingest path may read: never the server's own state or credential files, and inside
    # ``[ingest].allowed_roots`` when that is set (SecReview #3).
    app.state.ingest_path_policy = ingest_path_policy(config, app.state.config_path)
    app.state._background_tasks: set = set()
    # What adding a collection needs from this process; set here so an app without a lifespan has it.
    collection_runtime: CollectionRuntime = ServerCollectionRuntime(
        app.state,
        track=functools.partial(_track_background_task, app.state),
    )
    app.state.collection_runtime = collection_runtime
    # Set to a Task by the lifespan's model warm-up; the None default keeps the
    # attribute readable before the lifespan has run.
    app.state._warmup_task = None
    # Set to a Task by the lifespan only when at least one collection is configured;
    # the None default keeps the attribute readable on every path.
    app.state._startup_sync_task = None
    # Set to a Task by the lifespan, which resolves the context windows of the enabled features' LLM clients; the
    # None default keeps the attribute readable before the lifespan has run.
    app.state._llm_window_task = None
    # Set to Tasks by the lifespan only when `[description]` is enabled (the probe always; the backfill: only with
    # `backfill_on_startup`); the None defaults keep them readable on every path.
    app.state._description_probe_task = None
    app.state._description_backfill_task = None
    # Set to a Task by the lifespan: the hybrid-routing check of the startup validator (it reads every collection row, so
    # it never delays the boot). Settles within moments; the None default keeps it readable before the lifespan has run.
    app.state._description_hybrid_task = None
    # The description provider's reachability as of the startup probe (`DescriptionReachability`); None until probed
    # and never refreshed (C7).
    app.state.description_reachability = None
    # Set to True by _run_startup_sync when the sync crashed (except branch) or
    # completed with per-collection errors (result.errors non-empty); the False
    # default keeps the attribute readable on every path.
    app.state._startup_sync_failed = False
    # Warm-up progress for /ready and /status: set to "pending"/"done"/"failed" by
    # the lifespan on every startup; None means the lifespan has not run yet.
    app.state.warmup_result = None
    # Startup-sync progress for GET /status: set to "pending"/"done"/"failed" by the
    # lifespan when at least one collection is configured; None means no startup
    # sync was ever run (mirrors warmup_result above).
    app.state.sync_result = None
    app.state.state_store = IndexingStateStore(config.db_path)
    app.state.search_store = SearchStore(config.db_path, config=config)
    app.state.watcher_manager = None
    app.state.embedder = Embedder(_embedder_backend(config.embedding_model, config.device))

    # C2: instantiate LanguageDetector for production path when multilingual=True.
    # _check_multilingual_deps() has already passed at this point, so imports are safe.
    if config.multilingual:
        from archon_search.language_detector import LanguageDetector
        _lang_detector = LanguageDetector(_multilingual_model_path())
    else:
        _lang_detector = None

    # BE-15: the shared LLM client of graph community summaries, built once from [graph] with the graph rate limit
    # (regardless of graph.enabled -- a disabled graph gets one too, and CommunityBuilder is also reachable via the
    # rebuild-communities route independently of the extractor below). None when [graph].provider is None (air-gap default)
    # or when the graph is enabled and its provider package cannot be imported (C12); the guard runs again here, so the
    # client decision never depends on the WARNING logged above.
    app.state.graph_client = _build_graph_client(config.graph, rate_limit_rpm=config.graph.extraction_rate_limit_rpm)
    # The per-collection embedder cache. The default model is seeded with the global embedder, so the cache and the
    # pipeline share one copy of its weights instead of each loading its own. Built here, not in the lifespan, because the
    # description writer embeds with it and the lifecycle must exist before the pipeline that asks it; the lifespan
    # publishes it as ``app.state.embedder_cache`` (routes treat its absence as "not started yet").
    shared_embedder_cache = EmbedderCache(
        config.embedder_cache_size,
        device=config.device,
        preloaded={config.embedding_model: app.state.embedder},
    )
    # The one guarded writer of the description fields (C11), built whatever ``[description]`` says: setting or clearing a
    # description by hand needs no provider (manual wins), only the embedder cache for the text's routing vector. The
    # PUT and DELETE routes read it from ``app.state``; the lifecycle (below) writes generated text through the same one.
    app.state.description_writer = DescriptionWriter(
        app.state.search_store, shared_embedder_cache, default_embedding_model=config.embedding_model
    )
    # The shared LLM client of the description feature, from [description] alone (BE-25); ``None`` while the feature is
    # off, so nothing is built and no provider can be touched (S19). The lifespan resolves its context window.
    app.state.description_client = _build_description_client(config.description)
    # The lifecycle (C5) owns every generation task: given to the pipeline (the ingest rule) and to the MCP app, closed
    # and drained by the lifespan's shutdown. ``None`` while the feature is off: nothing is built, no task can start.
    app.state.description_lifecycle = (
        _build_description_lifecycle(
            config.description,
            app.state.description_client,
            app.state.search_store,
            app.state.description_writer,
        )
        if app.state.description_client is not None
        else None
    )

    if config.graph.enabled:
        from archon_search.defref_extractor import DefRefExtractor as _DefRefExtractor
        from archon_search.graph_expander import GraphExpander as _GraphExpander
        from archon_search.graph_extractor import GraphExtractor as _GraphExtractor
        from archon_search.graph_store import GraphStore as _GraphStore
        from archon_search.ppr_walker import PPRWalker as _PPRWalker
        _graph_store = _GraphStore(config.db_path)
        _graph_extractor = _GraphExtractor(config.graph)
        _graph_expander = _GraphExpander(_graph_store, naive_max_expansion_terms=config.graph.naive_max_expansion_terms)
        _defref_extractor = _DefRefExtractor(_graph_store)
        _ppr_walker = _PPRWalker(_graph_store)
    else:
        _graph_store = None
        _graph_extractor = None
        _graph_expander = None
        _defref_extractor = None
        _ppr_walker = None
    app.state.graph_store = _graph_store

    app.state.pipeline = SearchPipeline(
        store=app.state.search_store,
        embedder=app.state.embedder,
        reranker=(
            Reranker(_reranker_backend(config.reranker_model, config.device))
            if config.reranker_model
            else None
        ),
        chunker=DocumentChunker(config.chunk_size),
        ast_chunker=ASTChunker(config.chunk_size),
        parser=DocumentParser.from_config(config.ingest),
        top_k_retrieve=config.top_k_retrieve,
        top_k_return=config.top_k_return,
        fanout_leg_trim=config.fanout_leg_trim,
        fanout_timeout_seconds=config.fanout_timeout_seconds,
        language_detector=_lang_detector,
        language_detection_confidence_threshold=config.language_detection_confidence_threshold,
        max_file_mb=config.ingest.max_file_mb,
        max_discovered_files=config.ingest.max_discovered_files,
        path_policy=app.state.ingest_path_policy,
        graph_extractor=_graph_extractor,
        graph_store=_graph_store,
        graph_config=config.graph,
        graph_expander=_graph_expander,
        defref_extractor=_defref_extractor,
        ppr_walker=_ppr_walker,
        description_lifecycle=app.state.description_lifecycle,
    )
    from archon_search.sync import SearchCollectionSync

    # asyncio.Lock() is created here (in create_app's synchronous body, matching
    # the established app.state.* pattern). On Python 3.12+ the lock binds to
    # the running loop lazily on first use, so construction here is correct.
    app.state.sync_lock = asyncio.Lock()
    app.state.collection_sync = SearchCollectionSync(
        pipeline=app.state.pipeline,
        state_store=app.state.state_store,
        pinned_collections=config.pinned_collections,
        chunk_size=config.chunk_size,
        auto_reindex_on_chunk_size_change=config.auto_reindex_on_chunk_size_change,
        device=config.device,
        job_store=job_store,
        configured_paths=lambda: (*config.pinned_collections, *config.collections),
    )

    from archon_search.hyde import HyDEGenerator
    from archon_search.rag_fusion import RAGFusionGenerator

    # The shared LLM client of HyDE, composed from [hyde] (BE-10) and injected into the generator (BE-11).
    app.state.hyde_client = build_llm_client(
        provider=config.hyde.provider,
        model=config.hyde.model,
        ollama_base_url=config.hyde.ollama_base_url,
        llama_cpp_base_url=config.hyde.llama_cpp_base_url,
        ollama_context_tokens=config.hyde.ollama_context_tokens,
        retry_on_nonzero_exit=True,
    )
    app.state.hyde_generator = HyDEGenerator(config=config.hyde, client=app.state.hyde_client)
    if config.hyde.enabled:
        logger.info(
            "HyDE is enabled — search query text will be sent to %s (model: %s)",
            config.hyde.provider,
            config.hyde.model,
        )

    # The shared LLM client of RAG Fusion, composed from [rag_fusion] and injected into the generator (BE-12).
    app.state.rag_fusion_client = build_llm_client(
        provider=config.rag_fusion.provider,
        model=config.rag_fusion.model,
        ollama_base_url=config.rag_fusion.ollama_base_url,
        llama_cpp_base_url=config.rag_fusion.llama_cpp_base_url,
        ollama_context_tokens=config.rag_fusion.ollama_context_tokens,
        retry_on_nonzero_exit=True,
    )
    app.state.rag_fusion_generator = RAGFusionGenerator(
        config=config.rag_fusion, client=app.state.rag_fusion_client
    )
    if config.rag_fusion.enabled:
        logger.info(
            "RAG Fusion is enabled — search query text will be sent to %s (model: %s)",
            config.rag_fusion.provider,
            config.rag_fusion.model,
        )

    app.include_router(collections_router)
    app.include_router(export_router, prefix="/collections")
    app.include_router(graph_router)
    app.include_router(health_router)
    app.include_router(ready_router)
    app.include_router(jobs_router)
    app.include_router(status_router)
    app.include_router(state_router)
    app.include_router(route_router)
    app.include_router(search_router)
    app.include_router(search_with_context_router)
    app.include_router(explain_router)
    app.include_router(telemetry_router)
    app.include_router(backup_router)
    app.include_router(maintenance_router)
    app.include_router(sync_router)
    app.include_router(keys_router)
    # OpenAI-compatible shim routes — guarded separately from the middleware guard
    # above (they live in different regions of create_app).  When disabled, no
    # /v1/* routes are registered and the app behaves as if the feature does not
    # exist.
    if config.openai_shim.enabled:
        from fastapi.exception_handlers import request_validation_exception_handler
        from fastapi.exceptions import RequestValidationError

        from archon_search.server.routes_openai_shim import _openai_error
        from archon_search.server.routes_openai_shim import router as openai_shim_router

        @app.exception_handler(RequestValidationError)
        async def _openai_validation_error_handler(request: Request, exc: RequestValidationError):
            if not request.url.path.startswith("/v1/"):
                return await request_validation_exception_handler(request, exc)
            # RequestValidationError.errors() always returns at least one entry.
            # Filter "body" from the loc tuple — body-validated fields carry it as a
            # prefix; query/path/header params do not, so filtering by value (not position)
            # is safe for all current /v1/* routes (body-only validation today).
            errors = exc.errors()
            loc = [str(x) for x in errors[0]["loc"] if x != "body"]
            field = ".".join(loc) if loc else "unknown"
            return _openai_error(422, f"Invalid value for field '{field}'.", "invalid_request_error")

        app.include_router(openai_shim_router, prefix="/v1")
    _configure_openapi(app)
    return app


def run_server(config: SearchConfig, config_path: Path | str | None = None) -> None:
    """Create JobStore, build the app, and start the uvicorn server.

    ``config_path`` defaults to ``get_default_config_path()`` and is forwarded to
    ``create_app`` as ``app.state.config_path``. This is what makes runtime config
    persistence effective — ``collection add`` and ``remove``
    (``CollectionRegistryService``) save nothing when it is ``None`` (the S07 / S252 root cause).

    When no ``config_path`` is given, the ignored-legacy-config WARNING
    (``warn_if_legacy_config_ignored``) is emitted right after
    ``configure_logging`` so it reaches the configured ``log_file`` / format.
    """
    effective_config_path = config_path or get_default_config_path()
    configure_logging(config)
    warn_if_legacy_config_ignored(config_path)
    job_store = JobStore()

    # Defensive placeholder dispatch: the lifespan handler in ``create_app()``
    # reassigns ``scheduler.dispatch_fn`` to the real export/import closure as
    # soon as app state is ready. This placeholder should never run in practice
    # — if it does, something dispatched before startup completed.
    from archon_search.types import ExportJob, ImportJob, MigrationJob

    def _placeholder_dispatch(job: ExportJob | ImportJob | MigrationJob) -> None:
        logger.warning(
            "JobScheduler placeholder dispatch invoked before lifespan startup "
            "completed for job %s; this should not happen",
            job.job_id,
        )

    scheduler = JobScheduler(
        store=job_store,
        max_concurrent=config.jobs.max_concurrent_bulk,
        dispatch_fn=_placeholder_dispatch,
    )
    app = create_app(config, job_store, scheduler=scheduler, config_path=effective_config_path)
    uvicorn_kwargs: dict = {
        "host": config.host,
        "port": config.port,
        "timeout_graceful_shutdown": config.graceful_shutdown_seconds,
    }
    log_config = build_uvicorn_log_config(config)
    if log_config is not None:
        uvicorn_kwargs["log_config"] = log_config
    uvicorn.run(app, **uvicorn_kwargs)
