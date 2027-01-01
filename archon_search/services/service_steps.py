"""The steps ``SearchService`` and ``ExplainService`` share, as module functions; ``RouteService`` reuses the failure log,
the telemetry enqueue and the stage timings.

Each step takes what differs between the services as an argument, so there is one implementation per behaviour: the
fallback kind of :func:`map_failures`, the kind a HyDE failure raises and the timeout of :func:`resolve_hyde` (each service
passes its own module's value at call time), the logger and the log texts of :func:`log_failure` (the event text and
``event_type`` come from the caller), and whether :func:`run_with_stage_timings` logs a failed run.  Nothing here knows the
caller's wire format; every failure is a :class:`ServiceError`, and the exception that caused it is its ``__cause__``.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from archon_search._diagnostics import ScoredSearchCandidate
from archon_search._types import SearchResult
from archon_search.constants import VALID_ACL_SOURCES
from archon_search.embedder_cache import EmbedderNotReadyError
from archon_search.observability import StageRecorder, bind_stage_recorder
from archon_search.observability import correlation_id as _correlation_id
from archon_search.pipeline import (
    CollectionNotFoundError,
    FanoutTimeoutError,
    GraphCommunitiesNotBuiltError,
    MetadataLookupError,
)
from archon_search.services.request_hyde import RequestHyDE
from archon_search.services.search_budget import SearchBudgetExceeded
from archon_search.services.service_error import (
    ServiceError,
    ServiceErrorKind,
    quarantined_error,
)
from archon_search.store import StoreQuarantinedError, is_valid_collection_name
from archon_search.telemetry.entry import EndpointKind, TelemetryEntry

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Sequence

    from archon_search.collection_meta import CollectionMeta
    from archon_search.config import SearchConfig
    from archon_search.embedder import Embedder
    from archon_search.hyde import HyDEGenerator
    from archon_search.pipeline import SearchPipeline
    from archon_search.services.request_hyde import HyDEOutcome
    from archon_search.telemetry.writer import TelemetryWriter

_MILLISECONDS_PER_SECOND: Final = 1000.0


@dataclass(frozen=True, slots=True)
class AclGate:
    """The ACL provenance envelope of one hit, built once here.

    A search hit carries it only when ``acl_context`` was requested; an explain result always carries it.

    ``allowed_principals`` is ``None`` when no ACL applies to the chunk; ``source`` is ``None`` when no provenance is stored
    or the stored value is not one of ``VALID_ACL_SOURCES``; ``warnings`` is always a list.
    """

    allowed_principals: list[str] | None
    source: str | None
    sidecar_path: str | None
    warnings: list[str]


def build_acl_gate(hit: SearchResult | ScoredSearchCandidate) -> AclGate:
    """The :class:`AclGate` of a search hit or of a scored candidate (both carry the same four ACL fields)."""
    return AclGate(
        allowed_principals=None if hit.acl is None else list(hit.acl),
        source=hit.acl_source if hit.acl_source in VALID_ACL_SOURCES else None,
        sidecar_path=hit.acl_sidecar_path,
        warnings=list(hit.acl_warning),
    )


def elapsed_ms(start: float) -> float:
    """Milliseconds since *start*, a ``time.monotonic()`` value."""
    return (time.monotonic() - start) * _MILLISECONDS_PER_SECOND


async def lookup_collection(pipeline: SearchPipeline, collection: str, namespace: str) -> CollectionMeta:
    """The collection's metadata in *namespace*; an invalid name or an unknown collection is ``not_found``.

    The name is checked before any store call: the real store raises ``ValueError`` for an invalid name, which is not a
    metadata-store outage.
    """
    if not is_valid_collection_name(collection):
        raise ServiceError(ServiceErrorKind.NOT_FOUND)
    try:
        meta = await pipeline.get_collection_meta(collection, namespace=namespace)
    except Exception as exc:
        raise ServiceError(ServiceErrorKind.METADATA_STORE_ERROR) from exc
    if meta is None:
        raise ServiceError(ServiceErrorKind.NOT_FOUND)
    return meta


@asynccontextmanager
async def refusing_quarantined(
    pipeline: SearchPipeline, collections: Sequence[str], namespace: str
) -> AsyncIterator[None]:
    """Answer the block's refused read of a quarantined collection as ``store_busy``.

    A quarantined name that *namespace* does not see is ``not_found``, as without the quarantine.
    """
    try:
        yield
    except StoreQuarantinedError as exc:
        for name in collections:
            if pipeline.store.model_switch.is_quarantined(name):
                await lookup_collection(pipeline, name, namespace)
        raise quarantined_error() from exc


async def map_failures[T](run: Awaitable[T], *, fallback: ServiceErrorKind) -> T:
    """Await *run*, turning every exception it raises into the one :class:`ServiceError` that describes it.

    An exception this function does not know becomes *fallback* (``search`` passes ``internal``).
    """
    try:
        return await run
    except ServiceError:
        raise
    except EmbedderNotReadyError as exc:
        raise ServiceError(ServiceErrorKind.EMBEDDER_NOT_READY) from exc
    except GraphCommunitiesNotBuiltError as exc:
        raise ServiceError(
            ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT,
            GraphCommunitiesNotBuiltError.MESSAGE_TEMPLATE.format(collection=exc.collection),
        ) from exc
    except (SearchBudgetExceeded, FanoutTimeoutError) as exc:
        raise ServiceError(ServiceErrorKind.TIMEOUT) from exc
    except CollectionNotFoundError as exc:
        raise ServiceError(ServiceErrorKind.NOT_FOUND) from exc
    except MetadataLookupError as exc:
        raise ServiceError(ServiceErrorKind.METADATA_STORE_ERROR) from exc
    except Exception as exc:
        raise ServiceError(fallback) from exc


async def resolve_hyde(
    query: str,
    embedder: Embedder,
    *,
    hyde: bool,
    rag_fusion: bool,
    graph_mode: str | None,
    fts_only: bool,
    config: SearchConfig,
    generator: HyDEGenerator | None,
    timeout: float,
    failure_kind: ServiceErrorKind,
) -> HyDEOutcome:
    """Resolve the request's HyDE vector with *embedder*, the one the request embeds with.

    Resolved only once that embedder is known, so the hypothesis lands in the searched vector space.  An FTS-only request
    (a cold embedder, or a placeholder for a pending load) skips it.  An ``EmbedderNotReadyError`` stays as it is (it is
    retryable and mapped by the caller); any other failure is *failure_kind*.  The caller passes its own *timeout*, read
    from its own module at call time.
    """
    request_hyde = RequestHyDE.for_request(
        query,
        requested=hyde,
        rag_fusion=rag_fusion,
        rag_fusion_enabled=config.rag_fusion.enabled,
        graph_mode=graph_mode,
        generator=generator,
        config=config.hyde,
        timeout=timeout,
    )
    try:
        return await request_hyde.resolve(embedder, embedder_warm=not fts_only)
    except EmbedderNotReadyError:
        raise
    except Exception as exc:
        raise ServiceError(failure_kind) from exc


@dataclass(frozen=True, slots=True)
class FailureLogLine:
    """One failure log record, as its caller words it.

    *message* is a ``%``-format filled from *args* and then from ``args_from_error(error)`` when one is given (use
    :func:`cause_type_name` or :func:`cause_text`, or a callable of the caller's own for a typed cause).  *event_type* and
    *extra* become the record's ``extra`` fields; *with_traceback* attaches the error's cause as ``exc_info``.  The query is
    never an argument.
    """

    level: int
    message: str
    args: tuple[object, ...] = ()
    args_from_error: Callable[[ServiceError], tuple[object, ...]] | None = None
    event_type: str | None = None
    extra: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}))
    with_traceback: bool = False


type FailureLogs = Mapping[ServiceErrorKind, FailureLogLine]


def cause_type_name(error: ServiceError) -> tuple[object, ...]:
    """The class name of *error*'s cause, never its text (which can carry a path or the query)."""
    return (type(error.__cause__).__name__,)


def cause_text(error: ServiceError) -> tuple[object, ...]:
    """*error*'s cause itself, for a message that formats its text (only where that text cannot carry the query)."""
    return (error.__cause__,)


def log_failure(log: logging.Logger, error: ServiceError, lines: FailureLogs) -> None:
    """Log *error* on *log* where its cause is in hand (a :class:`ServiceError` carries no exception text).

    The caller's *lines* say what each kind logs; a kind without a line is not logged.
    """
    line = lines.get(error.kind)
    if line is None:
        return
    args = line.args if line.args_from_error is None else (*line.args, *line.args_from_error(error))
    extra = {**({} if line.event_type is None else {"event_type": line.event_type}), **line.extra}
    log.log(
        line.level,
        line.message,
        *args,
        extra=extra or None,
        exc_info=error.__cause__ if line.with_traceback else None,
    )


def report_failure(
    log: logging.Logger,
    writer: TelemetryWriter | None,
    endpoint: EndpointKind,
    error: ServiceError,
    lines: FailureLogs,
    latency_ms: float,
) -> None:
    """Log *error* where its cause is in hand and enqueue its error entry when the kind is recorded."""
    log_failure(log, error, lines)
    recorded = error.telemetry
    if recorded is None:
        return
    enqueue(
        log,
        writer,
        lambda: TelemetryEntry.from_error(
            endpoint=endpoint,
            status=recorded.status,
            error_kind=recorded.error_kind,
            latency_ms=latency_ms,
            correlation_id=_correlation_id.get(),
        ),
    )


def enqueue(log: logging.Logger, writer: TelemetryWriter | None, build_entry: Callable[[], TelemetryEntry]) -> None:
    """Build and enqueue one entry; telemetry never breaks a request, a failure is logged by its exception type only."""
    if writer is None:
        return
    try:
        writer.enqueue(build_entry())
    except Exception as exc:  # noqa: BLE001 — telemetry must never break the request
        log.warning("telemetry enqueue failed: %s", type(exc).__name__)


def log_stage_timings(
    log: logging.Logger, recorder: StageRecorder | None, started: float, endpoint: EndpointKind, collection: str | None
) -> dict[str, float] | None:
    """Close *recorder*'s ``total`` since *started* (a ``perf_counter()`` value), log the timings and return them.

    ``None`` (nothing recorded, nothing logged) when the feature is off and there is no recorder.
    """
    if recorder is None:
        return None
    recorder.record_total(started)
    timings = recorder.stage_timings_ms
    log.info(
        "stage timings",
        extra={
            "event_type": "stage_timings",
            "correlation_id": _correlation_id.get(),
            "endpoint": endpoint.value,
            "collection": collection,
            "stage_timings_ms": timings,
        },
    )
    return timings


@dataclass(frozen=True, slots=True)
class StageTimed[T]:
    """What :func:`run_with_stage_timings` returns: the run's result and its timings (``None`` when the feature is off)."""

    result: T
    stage_timings_ms: dict[str, float] | None


async def run_with_stage_timings[T](
    log: logging.Logger,
    *,
    enabled: bool,
    endpoint: EndpointKind,
    collection: str | None | Callable[[T], str],
    run: Awaitable[T],
    log_on_failure: bool,
) -> StageTimed[T]:
    """Await *run* under a stage recorder when *enabled*, log its timings and return them with the result.

    *collection* is the label of the log record: a name, ``None`` for an endpoint with no collection (route), or a
    callable of the result for a run that only learns its collection on the way (a routed explain).  A run that raises
    an ``Exception`` logs its timings only when
    *log_on_failure* (the exception propagates either way); a callable label cannot name a failed run, so it needs
    ``log_on_failure=False``.
    """
    if callable(collection) and log_on_failure:
        raise ValueError("a label derived from the result cannot name a failed run: pass log_on_failure=False")
    with ExitStack() as stack:
        recorder = stack.enter_context(bind_stage_recorder()) if enabled else None
        stages_start = time.perf_counter()
        try:
            result = await run
        except Exception:
            if log_on_failure and not callable(collection):
                log_stage_timings(log, recorder, stages_start, endpoint, collection)
            raise
        label = collection(result) if callable(collection) else collection
        return StageTimed(result, log_stage_timings(log, recorder, stages_start, endpoint, label))
