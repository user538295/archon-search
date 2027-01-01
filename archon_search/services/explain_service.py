"""``ExplainService``: the one implementation of an explain that every interface shares.

An explain runs the canonical flow once: normalise and validate the :class:`ExplainCommand`, then (the pinned path) check the
collection name and look the collection up in the caller's namespace, select its embedder through the cache, resolve HyDE
and run ``SearchPipeline.explain``, deriving the response fields once.  A fan-out (``collections``) skips lookup and
the cache: HyDE and the pipeline use the global embedder, and names the pipeline cannot use come back as excluded.  A call
that pins nothing is routed: the namespace's collections are ranked by centroid similarity to the query (embedded with the global
embedder) and the best-scored one is explained like a pinned collection, its embedder selected through the cache.  Explain is a debugging tool, so a slow answer beats a
failure: the embedder wait has **no budget** (the cache call returns a lazy embedder at once, the first embed loads the weights
and nothing here bounds it; a call that waits for another call's ``make_embedder`` gives up after the cache's own 120 s) and
never degrades to keyword-only, and HyDE runs warm, capped only at its own 30 s.

Each read of chunks runs through the store's ``read_consistent`` (a routed call for the chosen collection only), so the
query vector and the stored vectors are of one model however a model switch falls: a run that crossed one is repeated.

Every failure is a :class:`ServiceError`; nothing transport-specific is accepted or raised (``CancelledError`` and every other
``BaseException`` pass through, so a client abort still cancels the wait and the provider call).  A failure with a cause is
logged here with its exception, under explain's own event texts, because a :class:`ServiceError` carries none.  The stage timings span the
whole flow (lookup, embedder load, pipeline) with HyDE paused and come back in the outcome.

The outcome is recorded once through the existing ``TelemetryEntry`` factories under the label ``explain`` (no query, no doc ids,
``collection`` empty for a fan-out): a success, a timeout and every internal failure; validation errors, ``not_found`` and
communities-not-built are not recorded, and a writer failure never breaks the response.

The service returns raw pipeline candidates plus the derived fields in an :class:`ExplainOutcome`; each adapter renders its own
wire schema from it.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

# ScoredSearchCandidate, ExcludedCollection, GraphMode and RagFusionSubQueryInfo are runtime imports on purpose: the field-parity
# collector resolves the ExplainOutcome annotations with typing.get_type_hints, which needs them in the module globals.
from archon_search._diagnostics import ScoredSearchCandidate
from archon_search._types import ExcludedCollection
from archon_search.config import resolve_active_model
from archon_search.constants import SEARCH_TIMEOUT_SECONDS as _SEARCH_TIMEOUT_SECONDS
from archon_search.constants import GraphMode
from archon_search.embedder_cache import EmbedderNotReadyError
from archon_search.observability import correlation_id as _correlation_id
from archon_search.pipeline import ExplainStageError, RagFusionSubQueryInfo
from archon_search.router import MultiCollectionRouter
from archon_search.services.explain_command import (
    ExplainCommand,
    normalize_explain_command,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.services.service_steps import (
    AclGate,
    FailureLogLine,
    FailureLogs,
    build_acl_gate,
    cause_text,
    cause_type_name,
    elapsed_ms,
    enqueue,
    lookup_collection,
    map_failures,
    refusing_quarantined,
    report_failure,
    resolve_hyde,
    run_with_stage_timings,
)
from archon_search.telemetry.entry import EndpointKind, TelemetryEntry

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from archon_search.collection_meta import CollectionMeta
    from archon_search.config import SearchConfig
    from archon_search.embedder import Embedder
    from archon_search.embedder_cache import EmbedderCache
    from archon_search.hyde import HyDEGenerator
    from archon_search.pipeline import (
        ExplainPipelineResult,
        SearchPipeline,
    )
    from archon_search.rag_fusion import RAGFusionGenerator
    from archon_search.services.authz import AuthIdentity
    from archon_search.telemetry.writer import TelemetryWriter

logger = logging.getLogger(__name__)

# The telemetry label and the stage-timings ``endpoint`` of ``explain``.
_ENDPOINT: Final = EndpointKind.explain

# The ``collection`` of a fan-out outcome and the label of its stage-timings record: the call explains no single collection.
_FANOUT_COLLECTION: Final = ""


@dataclass(frozen=True, slots=True)
class ExplainHit:
    """One ranked chunk as the pipeline scored it, plus the :class:`AclGate` the service built for it."""

    candidate: ScoredSearchCandidate
    acl_gate: AclGate


@dataclass(frozen=True, slots=True)
class RoutingCandidate:
    """One collection routing considered; ``centroid_score`` is ``None`` for a collection with no comparable centroid."""

    collection: str
    centroid_score: float | None


@dataclass(frozen=True, slots=True)
class RoutingRecord:
    """The routing decision of a call that pinned no collection (``chosen_below_threshold``: no score, or one below it)."""

    invoked: bool
    chosen_collection: str
    confidence_threshold: float
    chosen_below_threshold: bool
    candidates: tuple[RoutingCandidate, ...]


@dataclass(frozen=True, slots=True)
class ExplainOutcome:
    """What an explain leaves the adapter with: the raw scored candidates and every derived field, each computed once.

    ``collection`` is the explained collection (``""`` for a fan-out) and ``embedding_model`` the model it searched with,
    never empty.  ``routing`` is set only when no collection was pinned.  ``results`` carry their gate, ``near_misses`` are
    raw candidates (no gate).  ``stage_timings_ms`` is ``None`` unless ``[observability].stage_timings_enabled``.
    """

    rerank: bool
    routing: RoutingRecord | None
    collection: str
    acl_filtered: bool
    results: tuple[ExplainHit, ...]
    near_misses: tuple[ScoredSearchCandidate, ...]
    excluded_collections: tuple[ExcludedCollection, ...]
    embedding_model: str
    hyde_applied: bool
    stage_timings_ms: dict[str, float] | None
    rag_fusion_applied: bool
    rag_fusion_queries_used: int
    rag_fusion_attempted: bool
    rag_fusion_failure_reason: str | None
    rag_fusion_sub_queries: tuple[RagFusionSubQueryInfo, ...] | None
    graph_mode_applied: GraphMode | None
    ppr_entities_matched: int | None


class ExplainService:
    """Runs an explain for a resolved caller.  One class and one code path; each adapter builds its own instance."""

    def __init__(
        self,
        pipeline: SearchPipeline,
        config: SearchConfig,
        *,
        embedder_cache: EmbedderCache | None = None,
        hyde_generator: HyDEGenerator | None = None,
        rag_fusion_generator: RAGFusionGenerator | None = None,
        telemetry_writer: TelemetryWriter | None = None,
    ) -> None:
        self._pipeline = pipeline
        self._config = config
        self._embedder_cache = embedder_cache
        self._hyde_generator = hyde_generator
        self._rag_fusion_generator = rag_fusion_generator
        self._telemetry_writer = telemetry_writer

    async def explain(self, command: ExplainCommand, caller: AuthIdentity) -> ExplainOutcome:
        """Explain the collection *command* pins, fan out over its ``collections``, or route to one, inside *caller*'s namespace.

        Raises :class:`ServiceError` for every failure; the exception that caused it is attached as ``__cause__`` and never
        copied into the error's detail.  The kinds in :func:`_pinned_failure_logs`, ``_FANOUT_FAILURE_LOGS`` and :class:`_RoutedFailureLogs` are logged
        here with their exception (the log, unlike the wire, may carry the cause's text); ``not_found`` and the validation-class kinds are not.  An invalid
        collection name is ``not_found`` before any store call.
        """
        request_start = time.monotonic()
        normalized = normalize_explain_command(
            command,
            max_fanout=self._config.max_fanout,
            top_k_max=self._config.top_k_max,
            graph_enabled=self._config.graph.enabled,
        )
        collection = normalized.collection
        if collection is not None:
            return await self._timed(
                self._read_collection(normalized, collection, caller.namespace, routing=None, routing_vector=None),
                label=collection,
                logs=_pinned_failure_logs(collection),
                request_start=request_start,
            )
        if normalized.collections is not None:
            return await self._timed(
                self._run_fanout(normalized, normalized.collections, caller.namespace),
                label=_FANOUT_COLLECTION,
                logs=_FANOUT_FAILURE_LOGS,
                request_start=request_start,
            )
        routed_logs = _RoutedFailureLogs()
        return await self._timed(
            self._run_routed(normalized, caller.namespace, routed_logs),
            label=lambda outcome: outcome.collection,
            logs=routed_logs.lines,
            request_start=request_start,
        )

    async def _timed(
        self,
        run: Awaitable[ExplainOutcome],
        *,
        label: str | Callable[[ExplainOutcome], str],
        logs: FailureLogs,
        request_start: float,
    ) -> ExplainOutcome:
        """Run *run* under the stage timings, translating every failure to a :class:`ServiceError` logged under *logs*.

        *label* is the collection the timings record names: a name, or a callable of the outcome for a routed run.  The
        outcome is recorded once, measured from *request_start*: a success, and every failure kind that is recorded
        (``timeout`` and the internal kinds; ``not_found`` and communities-not-built are not).
        """
        try:
            timed = await run_with_stage_timings(
                logger,
                enabled=self._config.observability.stage_timings_enabled,
                endpoint=_ENDPOINT,
                collection=label,
                run=map_failures(run, fallback=ServiceErrorKind.EXPLAIN_FAILED),
                log_on_failure=False,
            )
        except ServiceError as error:
            report_failure(logger, self._telemetry_writer, _ENDPOINT, error, logs, elapsed_ms(request_start))
            raise
        outcome = replace(timed.result, stage_timings_ms=timed.stage_timings_ms)
        self._record_success(outcome, elapsed_ms(request_start))
        return outcome

    def _record_success(self, outcome: ExplainOutcome, latency_ms: float) -> None:
        """Enqueue the ``explain`` entry: the collection (empty for a fan-out) and the counts only, never the query or doc ids."""
        enqueue(
            logger,
            self._telemetry_writer,
            lambda: TelemetryEntry.from_explain_result(
                collection=outcome.collection,
                result_count=len(outcome.results),
                latency_ms=latency_ms,
                correlation_id=_correlation_id.get(),
                rag_fusion_applied=outcome.rag_fusion_applied,
                rag_fusion_queries_used=outcome.rag_fusion_queries_used,
            ),
        )

    async def _run_fanout(self, command: ExplainCommand, collections: tuple[str, ...], namespace: str) -> ExplainOutcome:
        # A fan-out never goes through the embedder cache: the pipeline embeds with its global embedder and excludes every
        # collection pinned to another model, so HyDE embeds with that embedder too (warm, as in the pinned path).
        embedder = self._pipeline.global_embedder
        hyde = await resolve_hyde(
            command.query,
            embedder,
            hyde=command.hyde,
            rag_fusion=command.rag_fusion,
            graph_mode=command.graph_mode,
            fts_only=False,
            config=self._config,
            generator=self._hyde_generator,
            timeout=_SEARCH_TIMEOUT_SECONDS,
            failure_kind=ServiceErrorKind.EXPLAIN_FAILED,
        )
        # The pipeline reads the rows itself, so the switch-free read starts there.
        guarded = await self._fanout_guarded(collections, namespace)
        async with refusing_quarantined(self._pipeline, guarded, namespace):
            result = await self._pipeline.store.model_switch.read_consistent_each(
                guarded,
                lambda: _guard_stage(
                    self._pipeline.explain(
                        command.query,
                        collections=list(collections),
                        top_k=command.top_k,
                        rerank=command.rerank,
                        namespace=namespace,
                        query_vector=hyde.vector,
                        embedder=None,
                        rag_fusion=command.rag_fusion,
                        rag_fusion_generator=self._rag_fusion_generator,
                        rag_fusion_config=self._config.rag_fusion,
                        scope_filter=command.scope_filter,
                    )
                ),
            )
        return _build_outcome(
            result,
            rerank=command.rerank,
            collection=_FANOUT_COLLECTION,
            embedding_model=self._config.embedding_model,
            hyde_applied=hyde.applied,
            routing=None,
        )

    async def _fanout_guarded(self, collections: tuple[str, ...], namespace: str) -> tuple[str, ...]:
        """The *collections* a fan-out reads under the switch guard: all but a quarantined name *namespace* does not
        see, which the pipeline excludes like any unknown one, so another namespace's quarantine changes nothing."""
        switches = self._pipeline.store.model_switch
        if not any(switches.is_quarantined(name) for name in collections):
            return collections
        try:
            visible = {meta.name for meta in await self._pipeline.get_all_collections_meta(namespace=namespace)}
        except Exception as exc:
            raise ServiceError(ServiceErrorKind.METADATA_STORE_ERROR) from exc
        return tuple(name for name in collections if name in visible or not switches.is_quarantined(name))

    async def _run_routed(
        self, command: ExplainCommand, namespace: str, failure_logs: _RoutedFailureLogs
    ) -> ExplainOutcome:
        # Taken before the rows are read: tells whether the chosen one still holds when its chunks are read.
        sequences = self._pipeline.store.model_switch.switch_sequences()
        try:
            # Already namespace-filtered, which is the collection-level ACL boundary: routing never sees another tenant's.
            all_meta = await self._pipeline.get_all_collections_meta(namespace=namespace)
        except Exception as exc:
            raise ServiceError(ServiceErrorKind.METADATA_STORE_ERROR) from exc
        switches = self._pipeline.store.model_switch
        all_meta = [meta for meta in all_meta if not switches.is_quarantined(meta.name)]
        if not all_meta:
            raise ServiceError(ServiceErrorKind.NO_COLLECTIONS_AVAILABLE)
        routing_vector, ranked = await self._rank(command.query, all_meta)
        # ``rank_with_scores`` returns every supplied collection, so ``ranked`` is not empty.
        chosen_meta, chosen_score = ranked[0]
        failure_logs.chosen = chosen_meta.name
        threshold = self._config.routing_confidence_threshold
        routing = RoutingRecord(
            invoked=True,
            chosen_collection=chosen_meta.name,
            confidence_threshold=threshold,
            chosen_below_threshold=chosen_score is None or chosen_score < threshold,
            candidates=tuple(RoutingCandidate(meta.name, score) for meta, score in ranked),
        )
        return await self._read_collection(
            command,
            chosen_meta.name,
            namespace,
            routing=routing,
            routing_vector=routing_vector,
            ranked_row=(chosen_meta, sequences),
        )

    async def _rank(
        self, query: str, collections: list[CollectionMeta]
    ) -> tuple[list[float], list[tuple[CollectionMeta, float | None]]]:
        """The query's routing vector and the collections ranked by centroid similarity; any failure is ``routing_unavailable``."""
        try:
            embedder = self._pipeline.global_embedder
            vector = await embedder.embed_one(query)
            router = MultiCollectionRouter(
                embedder=embedder,
                shortlist_size=self._config.routing_shortlist_size,
                confidence_threshold=self._config.routing_confidence_threshold,
                embedding_model=self._config.embedding_model,
            )
            return vector, router.rank_with_scores(vector, collections)
        except Exception as exc:
            raise ServiceError(ServiceErrorKind.ROUTING_UNAVAILABLE) from exc

    async def _read_collection(
        self,
        command: ExplainCommand,
        collection: str,
        namespace: str,
        *,
        routing: RoutingRecord | None,
        routing_vector: list[float] | None,
        ranked_row: tuple[CollectionMeta, dict[str, int]] | None = None,
    ) -> ExplainOutcome:
        """Look *collection* up and explain it, in one read no model switch overlaps.

        A routed call passes as *ranked_row* the row routing ranked and the switch sequences from before it was read:
        that row is used unless a switch has touched the collection since, and is looked up again otherwise.
        """
        switches = self._pipeline.store.model_switch

        async def read() -> ExplainOutcome:
            if ranked_row is not None and not switches.switched_since(collection, ranked_row[1]):
                meta = ranked_row[0]
            else:
                meta = await lookup_collection(self._pipeline, collection, namespace)
            return await self._explain_collection(
                command,
                collection,
                namespace,
                resolve_active_model(meta, self._config),
                routing=routing,
                routing_vector=routing_vector,
            )

        async with refusing_quarantined(self._pipeline, (collection,), namespace):
            return await switches.read_consistent(collection, read)

    async def _explain_collection(
        self,
        command: ExplainCommand,
        collection: str,
        namespace: str,
        active_model: str,
        *,
        routing: RoutingRecord | None,
        routing_vector: list[float] | None,
    ) -> ExplainOutcome:
        embedder = await self._select_embedder(active_model)
        # Resolved only once the collection's embedder is known, so the hypothesis lands in its vector space.
        # ``fts_only=False``: no keyword-only degrade here, HyDE embeds warm and the build is waited on once, by whichever
        # embeds first.  The cap is read from this module at call time.
        hyde = await resolve_hyde(
            command.query,
            embedder,
            hyde=command.hyde,
            rag_fusion=command.rag_fusion,
            graph_mode=command.graph_mode,
            fts_only=False,
            config=self._config,
            generator=self._hyde_generator,
            timeout=_SEARCH_TIMEOUT_SECONDS,
            failure_kind=ServiceErrorKind.EXPLAIN_FAILED,
        )
        result = await _guard_stage(
            self._pipeline.explain(
                command.query,
                collection,
                top_k=command.top_k,
                rerank=command.rerank,
                namespace=namespace,
                query_vector=self._query_vector(hyde.vector, routing_vector, command.graph_mode, active_model),
                embedder=embedder,
                rag_fusion=command.rag_fusion,
                rag_fusion_generator=self._rag_fusion_generator,
                rag_fusion_config=self._config.rag_fusion,
                graph_mode=command.graph_mode,
                scope_filter=command.scope_filter,
            )
        )
        return _build_outcome(
            result,
            rerank=command.rerank,
            collection=collection,
            embedding_model=active_model,
            hyde_applied=hyde.applied,
            routing=routing,
        )

    def _query_vector(
        self, hyde_vector: list[float] | None, routing_vector: list[float] | None, graph_mode: str | None, active_model: str
    ) -> list[float] | None:
        """The vector the pipeline searches with: HyDE's, else the routing vector when it is the same embedding.

        The routing vector comes from the configured model, so it stands in for the query embedding only when HyDE
        produced no vector, no graph mode is set and the chosen collection is on the configured model.
        """
        if hyde_vector is not None:
            return hyde_vector
        if routing_vector is not None and graph_mode is None and active_model == self._config.embedding_model:
            return routing_vector
        return None

    async def _select_embedder(self, active_model: str) -> Embedder:
        """The embedder serving *active_model*, waited for with no budget and never degraded to keyword-only.

        Through the cache only; the service never builds embedders.  Without a cache (an app built without the lifespan) the
        pipeline's global embedder serves the request.  A cache-level ``EmbedderNotReadyError`` (a call that waited the
        cache's own 120 s for another call's ``make_embedder``) propagates for ``embedder_not_ready``; any other load failure
        is ``embedder_load_failed``.
        """
        cache = self._embedder_cache
        if cache is None:
            logger.warning("explain: embedder cache absent — falling back to the global embedder")
            return self._pipeline.global_embedder
        try:
            return await cache.get_or_load(active_model)
        except EmbedderNotReadyError:
            raise
        except Exception as exc:
            raise ServiceError(ServiceErrorKind.EMBEDDER_LOAD_FAILED) from exc


async def _guard_stage(explain: Awaitable[ExplainPipelineResult]) -> ExplainPipelineResult:
    """Await a pipeline explain; a stage failure becomes ``explain_stage_failed`` with the stage and exception type only.

    The original message could echo the query (e.g. an FTS error), so it stays out of the detail; it is the cause, so the
    failure log carries its traceback.
    """
    try:
        return await explain
    except ExplainStageError as exc:
        raise ServiceError(
            ServiceErrorKind.EXPLAIN_STAGE_FAILED, f"{exc.stage} error: {type(exc.original).__name__}"
        ) from exc.original


def _stage_failure_args(error: ServiceError) -> tuple[object, ...]:
    """The stage (the detail's first word) and the original exception (the cause), for the log line only."""
    return (error.detail.split(" ", maxsplit=1)[0], error.__cause__)


def _pinned_failure_logs(collection: str) -> FailureLogs:
    """What a pinned ``explain`` logs for each failure kind: its own event texts, which the runbook quotes."""
    return {
        ServiceErrorKind.EXPLAIN_FAILED: FailureLogLine(
            logging.ERROR, "explain failed for %r", args=(collection,), with_traceback=True
        ),
        ServiceErrorKind.EXPLAIN_STAGE_FAILED: FailureLogLine(
            logging.WARNING, "explain stage %s failed: %s", args_from_error=_stage_failure_args, with_traceback=True
        ),
        ServiceErrorKind.EMBEDDER_NOT_READY: FailureLogLine(
            logging.WARNING, "explain: embedder not ready — %s", args_from_error=cause_text
        ),
        ServiceErrorKind.METADATA_STORE_ERROR: FailureLogLine(
            logging.ERROR,
            "explain: meta lookup failed for %r: %s",
            args=(collection,),
            args_from_error=cause_type_name,
            with_traceback=True,
        ),
        ServiceErrorKind.EMBEDDER_LOAD_FAILED: FailureLogLine(
            logging.ERROR,
            "explain: embedder load failed for %r: %s",
            args=(collection,),
            args_from_error=cause_type_name,
            with_traceback=True,
        ),
    }


# A fan-out logs REST's own lines, which name no collection (the names are caller input and the log never carries them).
_FANOUT_FAILURE_LOGS: Final[FailureLogs] = {
    ServiceErrorKind.EXPLAIN_FAILED: FailureLogLine(
        logging.ERROR, "multi-collection explain failed", with_traceback=True
    ),
    ServiceErrorKind.EXPLAIN_STAGE_FAILED: FailureLogLine(
        logging.WARNING, "explain stage %s failed: %s", args_from_error=_stage_failure_args, with_traceback=True
    ),
    ServiceErrorKind.METADATA_STORE_ERROR: FailureLogLine(
        logging.ERROR, "multi-collection explain: metadata lookup failed", with_traceback=True
    ),
}


@dataclass(slots=True)
class _RoutedFailureLogs:
    """The failure log lines of a routed call; ``chosen`` is set once routing picked a collection, for the lines naming it."""

    chosen: str = ""

    @property
    def lines(self) -> FailureLogs:
        return {
            **_pinned_failure_logs(""),
            ServiceErrorKind.EXPLAIN_FAILED: FailureLogLine(
                logging.ERROR, "explain failed for %r", args_from_error=self._chosen_args, with_traceback=True
            ),
            ServiceErrorKind.METADATA_STORE_ERROR: FailureLogLine(
                logging.ERROR, "explain: meta lookup failed: %s", args_from_error=cause_type_name, with_traceback=True
            ),
            ServiceErrorKind.EMBEDDER_LOAD_FAILED: FailureLogLine(
                logging.ERROR,
                "explain: embedder load failed for %r: %s",
                args_from_error=lambda error: (self.chosen, *cause_type_name(error)),
                with_traceback=True,
            ),
            ServiceErrorKind.ROUTING_UNAVAILABLE: FailureLogLine(
                logging.ERROR, "explain: routing failed: %s", args_from_error=cause_type_name, with_traceback=True
            ),
        }

    def _chosen_args(self, _error: ServiceError) -> tuple[object, ...]:
        return (self.chosen,)


def _build_outcome(
    result: ExplainPipelineResult,
    *,
    rerank: bool,
    collection: str,
    embedding_model: str,
    hyde_applied: bool,
    routing: RoutingRecord | None,
) -> ExplainOutcome:
    sub_queries = result.rag_fusion_sub_query_results
    return ExplainOutcome(
        rerank=rerank,
        routing=routing,
        collection=collection,
        acl_filtered=result.acl_filtered,
        results=tuple(ExplainHit(candidate, build_acl_gate(candidate)) for candidate in result.top_results),
        near_misses=tuple(result.near_misses),
        excluded_collections=tuple(result.excluded_collections),
        embedding_model=embedding_model,
        hyde_applied=hyde_applied,
        stage_timings_ms=None,
        rag_fusion_applied=result.rag_fusion_applied,
        rag_fusion_queries_used=result.rag_fusion_queries_used,
        rag_fusion_attempted=result.rag_fusion_attempted,
        rag_fusion_failure_reason=result.rag_fusion_failure_reason,
        rag_fusion_sub_queries=None if sub_queries is None else tuple(sub_queries),
        graph_mode_applied=result.graph_mode_applied,
        ppr_entities_matched=result.ppr_entities_matched,
    )
