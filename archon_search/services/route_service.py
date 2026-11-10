"""``RouteService``: the one implementation of a collection route that every interface shares.

A route reads the caller's namespace collections through ``SearchPipeline.get_all_collections_meta`` (the namespace is the
boundary), keeps the configured pinned collections that exist in it (config order), builds **one**
:class:`~archon_search.router.MultiCollectionRouter` per call seeded with those collections (an empty list included, so the
router never fetches over HTTP) and the pipeline's global embedder, and asks it for the pre-context under the routing limit.
The listing, the router build and the wait run as one timed run: a ``TimeoutError`` anywhere in it is
``ROUTING_TIMED_OUT`` and any other exception is ``ROUTE_FAILED``; ``CancelledError`` and every other ``BaseException`` pass
through.  Every failure is a :class:`ServiceError`; nothing transport-specific is accepted or raised.

One outcome is recorded per call under the label ``route`` (success, timeout, internal error, and a validation error by the
rule that failed); the run is timed as one stage-timings record with a null collection.  A telemetry failure is logged by its
exception type and never breaks the call; the query is never an argument of an entry or a log line.

The service returns a :class:`RouteOutcome` (the four fields REST answers); each adapter renders its own wire schema from it.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from archon_search.constants import ROUTING_TIMEOUT_SECONDS as _ROUTING_TIMEOUT_SECONDS
from archon_search.embedder import Embedder, ModelEmbedder
from archon_search.observability import correlation_id as _correlation_id
from archon_search.router import MultiCollectionRouter
from archon_search.services.route_command import (
    RouteCommand,
    check_route_query,
    check_route_slots,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.services.service_steps import (
    FailureLogLine,
    FailureLogs,
    cause_type_name,
    elapsed_ms,
    enqueue,
    report_failure,
    run_with_stage_timings,
)
from archon_search.sync import path_to_collection_name
from archon_search.telemetry.entry import (
    EndpointKind,
    ErrorKind,
    Status,
    TelemetryEntry,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from archon_search.collection_meta import CollectionMeta
    from archon_search.config import SearchConfig
    from archon_search.pipeline import SearchPipeline
    from archon_search.services.authz import AuthIdentity
    from archon_search.telemetry.writer import TelemetryWriter

logger = logging.getLogger(__name__)

_ENDPOINT: Final = EndpointKind.route

# An internal error keeps REST's line (the exception type in the message) and now carries the traceback; a timeout and a
# validation error log nothing.  The query is never an argument.
_FAILURE_LOGS: Final[FailureLogs] = {
    ServiceErrorKind.ROUTE_FAILED: FailureLogLine(
        level=logging.ERROR,
        message="route handler failed: %s",
        args_from_error=cause_type_name,
        with_traceback=True,
    ),
}


@dataclass(frozen=True, slots=True)
class RouteOutcome:
    """What a route leaves the adapter with: REST's four response fields.

    ``pre_context`` is the ``<search_collections>`` block, or ``None`` when no decomposer is needed;
    ``decomposer_invoked`` says whether the block was built for one.
    """

    pre_context: str | None
    pinned_names: list[str]
    routable_names: list[str]
    decomposer_invoked: bool


def _build_router(
    config: SearchConfig,
    shortlist_size: int,
    embedder: Embedder | None = None,
    initial_metadata: list[CollectionMeta] | None = None,
) -> MultiCollectionRouter:
    """Build a MultiCollectionRouter from config. Extracted for test injection.

    ``initial_metadata`` seeds the router's collection cache so it ranks over the
    caller's namespace-scoped meta rows directly instead of issuing a self-call
    HTTP fetch (which posts to the bare REST root, not ``/mcp``, and returns []).
    """
    if embedder is None:
        backend = ModelEmbedder(config.embedding_model, device=config.device)
        embedder = Embedder(backend)
    search_url = f"http://{config.host}:{config.port}"
    return MultiCollectionRouter(
        search_url=search_url,
        embedder=embedder,
        shortlist_size=shortlist_size,
        confidence_threshold=config.routing_confidence_threshold,
        embedding_model=config.embedding_model,
        initial_metadata=initial_metadata,
        strategy=config.routing_strategy,
        description_weight=config.routing_description_weight,
    )


class RouteService:
    """Runs a route for a resolved caller.  One class and one code path; each adapter builds its own instance."""

    def __init__(
        self, pipeline: SearchPipeline, config: SearchConfig, *, telemetry_writer: TelemetryWriter | None = None
    ) -> None:
        self._pipeline = pipeline
        self._config = config
        self._telemetry_writer = telemetry_writer

    async def route(self, command: RouteCommand, caller: AuthIdentity) -> RouteOutcome:
        """Route *command*'s query inside *caller*'s namespace.

        Raises :class:`ServiceError`: ``VALIDATION`` for a blank query or ``slots`` below one, ``ROUTING_TIMED_OUT`` for a
        ``TimeoutError`` anywhere in the run, ``ROUTE_FAILED`` for any other exception (attached as ``__cause__``, never
        copied into the detail).  Every outcome but a cancelled run is recorded once, measured from the call's start.
        """
        request_start = time.monotonic()
        self._validate(command, request_start)
        try:
            timed = await run_with_stage_timings(
                logger,
                enabled=self._config.observability.stage_timings_enabled,
                endpoint=_ENDPOINT,
                collection=None,
                run=self._mapped(command, caller.namespace),
                log_on_failure=True,
            )
        except ServiceError as error:
            report_failure(logger, self._telemetry_writer, _ENDPOINT, error, _FAILURE_LOGS, elapsed_ms(request_start))
            raise
        self._record_success(timed.result, elapsed_ms(request_start))
        return timed.result

    def _validate(self, command: RouteCommand, request_start: float) -> None:
        """Run REST's two checks in order; a failure is recorded by the rule that failed (never by its text) and re-raised."""
        self._checked(lambda: check_route_query(command.query), ErrorKind.empty_query, request_start)
        self._checked(lambda: check_route_slots(command.slots), ErrorKind.slot_out_of_range, request_start)

    def _checked(self, check: Callable[[], None], error_kind: ErrorKind, request_start: float) -> None:
        try:
            check()
        except ServiceError:
            latency_ms = elapsed_ms(request_start)
            enqueue(
                logger,
                self._telemetry_writer,
                lambda: TelemetryEntry.from_error(
                    endpoint=_ENDPOINT,
                    status=Status.validation_error,
                    error_kind=error_kind,
                    latency_ms=latency_ms,
                    correlation_id=_correlation_id.get(),
                ),
            )
            raise

    def _record_success(self, outcome: RouteOutcome, latency_ms: float) -> None:
        """Enqueue the ``route`` entry: pinned names then routable names and the decomposer flag, never the query."""
        enqueue(
            logger,
            self._telemetry_writer,
            lambda: TelemetryEntry.from_route_response(
                collections=[*outcome.pinned_names, *outcome.routable_names],
                decomposer_invoked=outcome.decomposer_invoked,
                latency_ms=latency_ms,
                correlation_id=_correlation_id.get(),
            ),
        )

    async def _mapped(self, command: RouteCommand, namespace: str) -> RouteOutcome:
        """Run the route, translating a ``TimeoutError`` to ``ROUTING_TIMED_OUT`` and any other exception to ``ROUTE_FAILED``."""
        try:
            return await self._run(command, namespace)
        except TimeoutError as exc:
            raise ServiceError(ServiceErrorKind.ROUTING_TIMED_OUT) from exc
        except Exception as exc:
            raise ServiceError(ServiceErrorKind.ROUTE_FAILED) from exc

    async def _run(self, command: RouteCommand, namespace: str) -> RouteOutcome:
        shortlist_size = command.slots if command.slots is not None else self._config.routing_shortlist_size
        # Already namespace-filtered, which is the collection-level ACL boundary: routing never sees another tenant's.
        namespace_meta = await self._pipeline.get_all_collections_meta(namespace)
        namespace_names = {meta.name for meta in namespace_meta}
        # Seeded with the namespace's meta rows so collections created by single-file ingest (meta row only, never a
        # config path) are visible; without the seed the router would fetch over HTTP and get nothing.
        col_router = _build_router(
            self._config,
            shortlist_size,
            embedder=self._pipeline.global_embedder,
            initial_metadata=namespace_meta,
        )
        all_pinned = [path_to_collection_name(path) for path in self._config.pinned_collections]
        pinned_names = [name for name in all_pinned if name in namespace_names]
        pre_context = await asyncio.wait_for(
            col_router.get_pre_context(
                query=command.query,
                pinned_names=pinned_names,
                available_slots=shortlist_size,
            ),
            timeout=_ROUTING_TIMEOUT_SECONDS,
        )
        return RouteOutcome(
            pre_context=pre_context,
            pinned_names=pinned_names,
            routable_names=list(col_router.last_routable_names),
            decomposer_invoked=col_router.decomposer_was_invoked,
        )
