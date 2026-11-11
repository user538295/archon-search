"""The services container: the one factory per service that builds a :class:`SearchService`, an :class:`ExplainService`, a :class:`RouteService` or a :class:`JobsService`.

There is no lifespan instance.  REST and the OpenAI shim build the search service per request from ``request.app.state``
(:func:`build_search_service_from_state`, so an object swapped on the state is seen by the next request); the explain,
route and jobs services have the same per-request builders (:func:`build_explain_service_from_state`,
:func:`build_route_service_from_state`, :func:`build_jobs_service_from_state`).  The MCP factory (lazy build on its first
``search`` call, BE-15) calls the same factory from its own arguments (:func:`build_search_service`);
:func:`build_explain_service`, :func:`build_route_service` and :func:`build_jobs_service` are its explain, route and jobs
counterparts.  Every caller builds the same class, so there is one code path.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from archon_search.services.explain_service import ExplainService
from archon_search.services.jobs_service import JobsService
from archon_search.services.route_service import RouteService
from archon_search.services.search_service import SearchService

if TYPE_CHECKING:
    from collections.abc import Callable

    from archon_search.config import SearchConfig
    from archon_search.embedder_cache import EmbedderCache
    from archon_search.hyde import HyDEGenerator
    from archon_search.jobs.store import JobStore
    from archon_search.pipeline import SearchPipeline
    from archon_search.rag_fusion import RAGFusionGenerator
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
