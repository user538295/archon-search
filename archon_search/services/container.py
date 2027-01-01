"""The services container: the one factory per service that builds a :class:`SearchService`, an :class:`ExplainService`, a :class:`RouteService`, a :class:`JobsService`, a :class:`KeysService`, a :class:`CollectionsService`, a :class:`DocumentsService`, a :class:`CollectionRegistryService`, an :class:`IngestService` or a :class:`ReindexService`.

There is no lifespan instance.  REST and the OpenAI shim build the search service per request from ``request.app.state``
(:func:`build_search_service_from_state`, so an object swapped on the state is seen by the next request); the explain,
route, jobs, keys, collections, documents, collection registry, ingest and reindex services have the same per-request builders (:func:`build_explain_service_from_state`,
:func:`build_route_service_from_state`, :func:`build_jobs_service_from_state`, :func:`build_keys_service_from_state`,
:func:`build_collections_service_from_state`, :func:`build_documents_service_from_state`,
:func:`build_collection_registry_service_from_state`, :func:`build_ingest_service_from_state`,
:func:`build_reindex_service_from_state`).  The MCP factory (lazy build on its first
``search`` call, BE-15) calls the same factory from its own arguments (:func:`build_search_service`);
:func:`build_explain_service`, :func:`build_route_service`, :func:`build_jobs_service`, :func:`build_keys_service` and
:func:`build_collections_service` and :func:`build_documents_service` are its explain, route, jobs, keys, collections
and documents counterparts.  Every caller builds
the same class, so there is one code path.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from archon_search.config import ConfigError
from archon_search.key_manager import load_or_generate_key, peek_key
from archon_search.services.collection_registry_service import CollectionRegistryService
from archon_search.services.collections_service import CollectionsService
from archon_search.services.documents_service import DocumentsService
from archon_search.services.explain_service import ExplainService
from archon_search.services.ingest_service import IngestService
from archon_search.services.jobs_service import JobsService
from archon_search.services.keys_service import KeysService
from archon_search.services.reindex_service import ReindexService
from archon_search.services.route_service import RouteService
from archon_search.services.search_service import SearchService

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from archon_search.collection_meta import DescriptionStatusOverlay
    from archon_search.config import SearchConfig
    from archon_search.embedder_cache import EmbedderCache
    from archon_search.hyde import HyDEGenerator
    from archon_search.jobs.store import JobStore
    from archon_search.key_manager import KeyStore
    from archon_search.pipeline import SearchPipeline
    from archon_search.progress import IndexingStateStore
    from archon_search.rag_fusion import RAGFusionGenerator
    from archon_search.store import SearchStore
    from archon_search.telemetry.writer import TelemetryWriter


def build_search_service(
    pipeline: SearchPipeline,
    config: SearchConfig,
    *,
    embedder_cache: EmbedderCache | None = None,
    hyde_generator: HyDEGenerator | None = None,
    rag_fusion_generator: RAGFusionGenerator | None = None,
    telemetry_writer: TelemetryWriter | None = None,
    doc_id_hasher: Callable[[str], str] | None = None,
) -> SearchService:
    """Build a :class:`SearchService` from its collaborators."""
    return SearchService(
        pipeline,
        config,
        embedder_cache=embedder_cache,
        hyde_generator=hyde_generator,
        rag_fusion_generator=rag_fusion_generator,
        telemetry_writer=telemetry_writer,
        doc_id_hasher=doc_id_hasher,
    )


def build_search_service_from_state(state: Any) -> SearchService:
    """Build a :class:`SearchService` from an application state object (``request.app.state``), read afresh on every call.

    ``pipeline`` and ``config`` are required; the cache, the generators, the writer and the hasher are optional and
    default to ``None`` when absent from *state*.
    """
    return build_search_service(
        state.pipeline,
        state.config,
        embedder_cache=getattr(state, "embedder_cache", None),
        hyde_generator=getattr(state, "hyde_generator", None),
        rag_fusion_generator=getattr(state, "rag_fusion_generator", None),
        telemetry_writer=getattr(state, "telemetry_writer", None),
        doc_id_hasher=getattr(state, "doc_id_hasher", None),
    )


def build_explain_service(
    pipeline: SearchPipeline,
    config: SearchConfig,
    *,
    embedder_cache: EmbedderCache | None = None,
    hyde_generator: HyDEGenerator | None = None,
    rag_fusion_generator: RAGFusionGenerator | None = None,
    telemetry_writer: TelemetryWriter | None = None,
) -> ExplainService:
    """Build an :class:`ExplainService` from its collaborators."""
    return ExplainService(
        pipeline,
        config,
        embedder_cache=embedder_cache,
        hyde_generator=hyde_generator,
        rag_fusion_generator=rag_fusion_generator,
        telemetry_writer=telemetry_writer,
    )


def build_explain_service_from_state(state: Any) -> ExplainService:
    """Build an :class:`ExplainService` from an application state object (``request.app.state``), read afresh on every call.

    ``pipeline`` and ``config`` are required; the cache, the generators and the writer are optional and default to ``None`` when
    absent from *state*.
    """
    return build_explain_service(
        state.pipeline,
        state.config,
        embedder_cache=getattr(state, "embedder_cache", None),
        hyde_generator=getattr(state, "hyde_generator", None),
        rag_fusion_generator=getattr(state, "rag_fusion_generator", None),
        telemetry_writer=getattr(state, "telemetry_writer", None),
    )


def build_route_service(
    pipeline: SearchPipeline, config: SearchConfig, *, telemetry_writer: TelemetryWriter | None = None
) -> RouteService:
    """Build a :class:`RouteService` from its collaborators."""
    return RouteService(pipeline, config, telemetry_writer=telemetry_writer)


def build_route_service_from_state(state: Any) -> RouteService:
    """Build a :class:`RouteService` from an application state object (``request.app.state``), read afresh on every call.

    ``pipeline`` and ``config`` are required; a missing ``telemetry_writer`` means telemetry is off.
    """
    return build_route_service(state.pipeline, state.config, telemetry_writer=getattr(state, "telemetry_writer", None))


def build_jobs_service(job_store: JobStore) -> JobsService:
    """Build a :class:`JobsService` from its one collaborator, the job store."""
    return JobsService(job_store)


def build_jobs_service_from_state(state: Any) -> JobsService:
    """Build a :class:`JobsService` from an application state object (``request.app.state``), read afresh on every call.

    ``job_store`` is required: a state without one raises ``AttributeError`` rather than defaulting.
    """
    return build_jobs_service(state.job_store)


def build_collections_service(
    search_store: SearchStore,
    config: SearchConfig | None = None,
    state_store: IndexingStateStore | None = None,
    *,
    job_store: JobStore | None = None,
    description_lifecycle: DescriptionStatusOverlay | None = None,
) -> CollectionsService:
    """Build a :class:`CollectionsService`.

    Without a ``config`` there are no configured folders and no global model; without a ``state_store`` there is no
    recorded progress; without a ``job_store`` an update consults no job.
    """
    return CollectionsService(
        search_store, config, state_store, job_store=job_store, description_lifecycle=description_lifecycle
    )


def build_collections_service_from_state(state: Any) -> CollectionsService:
    """Build a :class:`CollectionsService` from an application state object (``request.app.state``), read afresh on every call.

    ``search_store`` is required; the config, the state store, the job store and the description lifecycle are optional
    and default to ``None`` when absent from *state*.
    """
    return build_collections_service(
        state.search_store,
        getattr(state, "config", None),
        getattr(state, "state_store", None),
        job_store=getattr(state, "job_store", None),
        description_lifecycle=getattr(state, "description_lifecycle", None),
    )


def build_collection_registry_service_from_state(state: Any) -> CollectionRegistryService:
    """Build a :class:`CollectionRegistryService` from an application state object, read afresh on every call.

    ``search_store``, ``config``, ``state_store`` and ``job_store`` are required; ``config_path`` defaults to ``None``
    when absent from *state*, and the config lists are then kept in memory only.  ``ingest_path_policy`` and
    ``collection_sync``, which only ``add`` uses, and ``collection_runtime``, which ``add`` needs and ``delete`` uses to
    stop watching, default to ``None``.
    """
    return CollectionRegistryService(
        state.search_store,
        state.config,
        state.state_store,
        state.job_store,
        config_path=getattr(state, "config_path", None),
        path_policy=getattr(state, "ingest_path_policy", None),
        runtime=getattr(state, "collection_runtime", None),
        collection_sync=getattr(state, "collection_sync", None),
    )


def build_ingest_service_from_state(state: Any) -> IngestService:
    """Build an :class:`IngestService` from an application state object (``request.app.state``), read afresh on every call.

    ``config``, ``collection_runtime`` and ``ingest_path_policy`` are required. ``submit`` also needs ``job_store``,
    ``ingest`` and ``run`` also ``search_store``, ``pipeline`` and ``embedder_cache``; each is ``None`` when absent.
    """
    return IngestService(
        getattr(state, "search_store", None),
        state.config,
        getattr(state, "pipeline", None),
        getattr(state, "embedder_cache", None),
        state.collection_runtime,
        state.ingest_path_policy,
        getattr(state, "job_store", None),
    )


def build_reindex_service_from_state(state: Any) -> ReindexService:
    """Build a :class:`ReindexService` from an application state object (``request.app.state``), read afresh on every call.

    ``search_store``, ``config``, ``job_store`` and ``collection_runtime`` are required. ``pipeline`` and
    ``embedder_cache``, ``None`` until the server is ready, are needed by a reindex only.
    """
    return ReindexService(
        state.search_store,
        state.config,
        state.job_store,
        state.collection_runtime,
        pipeline=getattr(state, "pipeline", None),
        embedder_cache=getattr(state, "embedder_cache", None),
        state_store=getattr(state, "state_store", None),
    )


def build_documents_service(
    search_store: SearchStore, config: SearchConfig | None = None, *, pipeline: SearchPipeline
) -> DocumentsService:
    """Build a :class:`DocumentsService`; without a ``config`` there are no configured folders."""
    return DocumentsService(search_store, config, pipeline=pipeline)


def build_documents_service_from_state(state: Any) -> DocumentsService:
    """Build a :class:`DocumentsService` from an application state object (``request.app.state``), read afresh on every call.

    ``search_store`` and ``pipeline`` are required; the config is optional and defaults to ``None`` when absent from
    *state*.
    """
    return build_documents_service(state.search_store, getattr(state, "config", None), pipeline=state.pipeline)


def build_keys_service(
    store: KeyStore,
    default_grace_seconds: int,
    read_current_token: Callable[[], Awaitable[str]],
    peek_current_token: Callable[[], Awaitable[str | None]],
    publish_new_token: Callable[[str], None],
) -> KeysService:
    """Build a :class:`KeysService` from the one key store, the default rotation grace and the three token callables (C4)."""
    return KeysService(store, default_grace_seconds, read_current_token, peek_current_token, publish_new_token)


def build_keys_service_from_state(state: Any) -> KeysService:
    """Build a :class:`KeysService` from an application state object (``request.app.state``), read afresh on every call.

    ``key_store`` is required: a state without one raises ``AttributeError``.  The default grace is
    ``config.auth.rotate_grace_seconds``, ``0`` when the state holds no ``config``.

    A state holding a live ``api_key`` (REST's ``app.state``, or the state a mounted MCP shares with it) is the one source
    of the current default key: the reader, the read-only peek and the publisher all work on ``state.api_key``, so a
    rotation through either interface is seen by the next call of both and no key file is touched.  A state without one
    (a stand-alone MCP app) falls back to the files: the rotation reader re-reads ``.search.env`` through
    ``load_or_generate_key`` (a rotation there may create it), the peek wraps ``peek_key`` (it never generates, writes or
    changes the permissions of a file, so a revoke can never create or alter ``.search.env``; a bad
    ``ARCHON_SEARCH_API_KEY`` reads as ``None``, so nothing is guarded) and a publish has nowhere to go.

    Which of the two applies is decided here, from the state as it is now: a caller that keeps a service across calls
    keeps that choice, so a transport builds one per call.
    """
    store = state.key_store
    config = getattr(state, "config", None)
    default_grace_seconds = config.auth.rotate_grace_seconds if config is not None else 0
    if getattr(state, "api_key", None) is None:
        return build_keys_service(store, default_grace_seconds, _read_token_from_files, _peek_token_from_files, _discard_token)

    async def read_state_token() -> str:
        return state.api_key

    def publish_new_token(new_token: str) -> None:
        state.api_key = new_token

    # On a live state the rotation reader and the read-only peek are the same read.
    return build_keys_service(store, default_grace_seconds, read_state_token, read_state_token, publish_new_token)


async def _read_token_from_files() -> str:
    """The rotation reader of a state without a live key: the key from the environment or ``.search.env`` (generated when absent)."""
    token, _ = await asyncio.to_thread(load_or_generate_key)
    return token


async def _peek_token_from_files() -> str | None:
    """The read-only peek of a state without a live key: ``None`` when there is no key or the variable is unusable."""
    try:
        return await asyncio.to_thread(peek_key)
    except ConfigError:
        return None


def _discard_token(new_token: str) -> None:
    """The publisher of a state without a live key: the files already hold the new token, nothing is shared in memory."""
    del new_token
