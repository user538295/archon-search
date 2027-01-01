"""``SearchService``: the one implementation of a search that every interface shares (single and multi collection).

A search runs the canonical flow once: normalise and validate the command, then either check the collection name and look
the collection up in the caller's namespace and select its embedder through the cache (waiting at most
:data:`_EMBEDDER_LOAD_WAIT_TIMEOUT_SECONDS`, then degrading to full-text-only) -- the single path -- or fan out over
``collections`` with the pipeline's global embedder (a model-mismatched collection is excluded with its reason, never an
error) -- the multi path.  Both then warm the models, resolve HyDE and RAG Fusion, run the pipeline under the search budget
and derive the response fields once.  Each read of chunks runs through the store's ``read_consistent``, so the query
vector and the stored vectors are of one model however a model switch falls: a run that crossed one is repeated.  Every
failure is a :class:`ServiceError`; nothing transport-specific is accepted or raised (``CancelledError`` is never
swallowed, so a client abort still cancels the search and its provider call).  Each
outcome is recorded once through the existing ``TelemetryEntry`` factories (``search`` for a single success and for every
error, ``search_multi`` for a multi success; ``search_with_context`` for its own success and errors), and each failure is
logged here with its exception, because a :class:`ServiceError` carries none.

The service returns raw pipeline hits plus the derived fields in a :class:`SearchOutcome`; each adapter renders its own
wire schema from it.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Final, Literal, NamedTuple

from archon_search._types import ChunkRecord, ExcludedCollection, SearchResult
from archon_search.config import resolve_active_model
from archon_search.constants import SEARCH_TIMEOUT_SECONDS as _SEARCH_TIMEOUT_SECONDS
from archon_search.filters import SearchFilters
from archon_search.observability import correlation_id as _correlation_id
from archon_search.services.authz import AuthIdentity
from archon_search.services.search_budget import (
    EMBEDDER_WARMUP_WAIT_SECONDS,
    run_within_budget,
    warmup_for_search,
)
from archon_search.services.search_command import (
    SearchCommand,
    SearchWithContextCommand,
    normalize_search_command,
    normalize_search_with_context_command,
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
from archon_search.telemetry.entry import EndpointKind, FilterFlags, TelemetryEntry

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping, Sequence

    from archon_search.collection_meta import CollectionMeta
    from archon_search.config import SearchConfig
    from archon_search.embedder import Embedder
    from archon_search.embedder_cache import EmbedderCache
    from archon_search.hyde import HyDEGenerator
    from archon_search.pipeline import SearchPipeline, SearchPipelineResult
    from archon_search.rag_fusion import RAGFusionGenerator
    from archon_search.services.request_hyde import HyDEOutcome
    from archon_search.telemetry.writer import TelemetryWriter

logger = logging.getLogger(__name__)

# Upper bound on how long a single search waits on ``embedder_cache.get_or_load()`` before degrading to the FTS leg alone.
#
# What can be slow here is NOT the model build: ``make_embedder()`` only constructs a lazy backend and the weights are built
# on the first ``encode()``, one stage later in ``warmup_for_search``.  This wait is the cache's *handoff*: queueing behind a
# saturated ``asyncio.to_thread`` executor, or blocking as a deduplicated waiter behind another caller's in-flight load,
# whose own bound (``_LOAD_WAIT_TIMEOUT_SECONDS`` in ``embedder_cache.py``, 120 s) is tuned for the waiter/loader handoff
# rather than one request's patience.
#
# Bound here by the same S290 ceiling the later ``warmup_for_search`` stage uses, because both answer the same question: how
# long a search may sit on an unavailable embedder before answering without a query vector (S299: waiting 30 s and then
# answering 503 is the very cold-connection parking the S290 policy exists to prevent).  The load itself is shielded, so it
# keeps running and populates the cache for later requests; this bound never cancels it or touches its registration.
_EMBEDDER_LOAD_WAIT_TIMEOUT_SECONDS = EMBEDDER_WARMUP_WAIT_SECONDS

# The telemetry label and the stage-timings ``endpoint`` of ``search`` (a multi-path success is labelled ``search_multi``).
# The steps ``search`` shares with other searches take the label as a parameter; this constant only names ``search``'s own.
_ENDPOINT: Final = EndpointKind.search
# The label of ``search_with_context``: its stage timings and its telemetry entries.
_SWC_ENDPOINT: Final = EndpointKind.search_with_context
# The labels a single-collection success may be recorded under: all ``TelemetryEntry.from_search_tool_result`` accepts.
type _SearchLabel = Literal[EndpointKind.search, EndpointKind.search_with_context]


@dataclass(frozen=True, slots=True)
class SearchHit:
    """One ranked chunk as the pipeline returned it, plus its :class:`AclGate` (``None`` unless ``acl_context``)."""

    result: SearchResult
    acl_gate: AclGate | None


@dataclass(frozen=True, slots=True)
class SearchOutcome:
    """What a search leaves the adapter with: the raw hits and every derived field, each computed once.

    ``embedding_model`` is the collection's active model on the single path (the configured model when the app has no
    embedder cache) and the configured global model on the multi path.  ``include_metadata`` is the two request flags
    ORed once: the hits carry their metadata untouched, and the adapter blanks it unless this is set.  ``applied_filters`` is
    ``None`` when no filter was given, else the filters as parsed.
    """

    results: tuple[SearchHit, ...]
    acl_filtered: bool
    excluded_collections: tuple[ExcludedCollection, ...]
    embedding_model: str
    hyde_applied: bool
    rag_fusion_applied: bool
    rag_fusion_queries_used: int
    rag_fusion_attempted: bool
    graph_expansion_applied: bool
    expansion_used: bool
    expansion_warning: str | None
    applied_filters: SearchFilters | None
    ppr_entities_matched: int | None
    include_metadata: bool


@dataclass(frozen=True, slots=True)
class SearchWithContextHit:
    """One ranked chunk, its :class:`AclGate` (hits only; ``None`` unless ``acl_context``) and its neighbours.

    ``context_before`` holds the chunks with an index below the hit's and ``context_after`` those above it, each in
    ascending index order.  Neighbours are carried raw (ACL-filtered, never the hit itself); they carry their own ``acl``
    list and no gate.
    """

    result: SearchResult
    acl_gate: AclGate | None
    context_before: tuple[ChunkRecord, ...]
    context_after: tuple[ChunkRecord, ...]


@dataclass(frozen=True, slots=True)
class SearchWithContextOutcome:
    """What a search with context leaves the adapter with: the hits with their neighbours and the derived fields.

    The fields of :class:`SearchOutcome` that one collection and no ``graph_mode`` leave constant (``excluded_collections``,
    ``graph_expansion_applied``, ``ppr_entities_matched``) are absent.  ``acl_filtered`` describes the hits only.
    """

    results: tuple[SearchWithContextHit, ...]
    acl_filtered: bool
    embedding_model: str
    hyde_applied: bool
    rag_fusion_applied: bool
    rag_fusion_queries_used: int
    rag_fusion_attempted: bool
    expansion_used: bool
    expansion_warning: str | None
    applied_filters: SearchFilters | None
    include_metadata: bool


class _SearchBudget:
    """The one search budget of a request, however often a model switch makes it repeat its read.

    It starts when the pipeline is first called: the steps before that call (lookup, warm-up, HyDE) are outside it on the
    first attempt and inside it on a repeat.  ``_SEARCH_TIMEOUT_SECONDS`` is read at call time.
    """

    __slots__ = ("_deadline",)

    def __init__(self) -> None:
        self._deadline: float | None = None

    @property
    def left(self) -> float:
        """Seconds a step may still take: all of the budget until it has started."""
        return _SEARCH_TIMEOUT_SECONDS if self._deadline is None else self._deadline - time.monotonic()

    def start(self) -> float:
        """The seconds left, for a pipeline call; the first one starts the budget."""
        left = self.left
        if self._deadline is None:
            self._deadline = time.monotonic() + left
        return left


class SearchService:
    """Runs a search for a resolved caller.  One class and one code path; each adapter builds its own instance."""

    def __init__(
        self,
        pipeline: SearchPipeline,
        config: SearchConfig,
        *,
        embedder_cache: EmbedderCache | None = None,
        hyde_generator: HyDEGenerator | None = None,
        rag_fusion_generator: RAGFusionGenerator | None = None,
        telemetry_writer: TelemetryWriter | None = None,
        doc_id_hasher: Callable[[str], str] | None = None,
    ) -> None:
        self._pipeline = pipeline
        self._config = config
        self._embedder_cache = embedder_cache
        self._hyde_generator = hyde_generator
        self._rag_fusion_generator = rag_fusion_generator
        self._telemetry_writer = telemetry_writer
        self._doc_id_hasher = doc_id_hasher

    async def search(self, command: SearchCommand, caller: AuthIdentity) -> SearchOutcome:
        """Search the collection (single path) or the ``collections`` (multi path) *command* names inside *caller*'s namespace.

        Raises :class:`ServiceError` for every failure; the exception that caused it is attached as ``__cause__`` and never
        copied into the error's detail.  The multi path runs with the pipeline's global embedder: its ``embedding_model`` is
        the configured one, and a collection pinned to another model is listed in ``excluded_collections`` (all of them
        excluded is an empty result, not an error).

        The outcome is recorded once: a success, a timeout and every internal failure become a telemetry entry (when a writer
        is wired), and each failure is logged here with its exception, never with the query.  Validation-class kinds and
        ``not_found`` are neither recorded nor logged as failures.
        """
        request_start = time.monotonic()
        normalized = normalize_search_command(
            command,
            max_fanout=self._config.max_fanout,
            top_k_max=self._config.top_k_max,
            graph_enabled=self._config.graph.enabled,
        )
        collection, collections = normalized.collection, normalized.collections
        if collection is not None:
            return await self._search_single(normalized, collection, caller.namespace, request_start)
        if collections is not None:
            return await self._search_multi(normalized, collections, caller.namespace, request_start)
        raise AssertionError("normalize_search_command guarantees one selection")

    def serving(self, collections: Sequence[str]) -> list[str]:
        """*collections* without the quarantined ones, for a caller that searches whatever it listed."""
        switches = self._pipeline.store.model_switch
        return [name for name in collections if not switches.is_quarantined(name)]

    async def search_with_context(
        self, command: SearchWithContextCommand, caller: AuthIdentity
    ) -> SearchWithContextOutcome:
        """Search the one collection *command* names inside *caller*'s namespace and fetch each hit's neighbours.

        Runs the steps ``search`` runs (collection lookup, embedder selection, warm-up, HyDE resolution, error mapping,
        stage timings) and ONE search budget around the pipeline call, which covers the search and the whole neighbour
        fetch: on a timeout nothing partial is returned.  Raises :class:`ServiceError` for every failure; each failure
        ``search`` logs is logged here too, with its exception and never with the query.  Recorded like ``search``, under
        the label ``search_with_context``: a success (hit doc ids only, never neighbour ids), a timeout and every internal
        failure (``embedder_not_ready``, ``metadata_store_error`` and ``hyde_failed`` as ``internal_error``);
        validation-class kinds and ``not_found`` are not.
        """
        request_start = time.monotonic()
        normalized = normalize_search_with_context_command(
            command,
            top_k_max=self._config.top_k_max,
            context_window_max=self._config.context_window_max,
        )
        collection, context_window = normalized.collection, normalized.context_window
        if collection is None or context_window is None:
            raise AssertionError("normalize_search_with_context_command guarantees a collection and a window")
        try:
            outcome = await self._run_on_collection(
                _SWC_ENDPOINT,
                collection,
                caller.namespace,
                partial(
                    self._search_collection_with_context,
                    normalized,
                    collection,
                    context_window,
                    caller.namespace,
                    _SearchBudget(),
                ),
            )
        except ServiceError as error:
            self._report_failure(_SWC_ENDPOINT, error, _single_failure_logs(collection), elapsed_ms(request_start))
            raise
        self._record_success(
            _SWC_ENDPOINT,
            collection,
            filters=normalized.filters,
            results=[hit.result for hit in outcome.results],
            include_metadata=outcome.include_metadata,
            rag_fusion_applied=outcome.rag_fusion_applied,
            rag_fusion_queries_used=outcome.rag_fusion_queries_used,
            latency_ms=elapsed_ms(request_start),
        )
        return outcome

    async def _search_single(
        self, command: SearchCommand, collection: str, namespace: str, request_start: float
    ) -> SearchOutcome:
        try:
            outcome = await self._run_on_collection(
                _ENDPOINT,
                collection,
                namespace,
                partial(self._search_collection, command, collection, namespace, _SearchBudget()),
            )
        except ServiceError as error:
            self._report_failure(_ENDPOINT, error, _single_failure_logs(collection), elapsed_ms(request_start))
            raise
        self._record_success(
            _ENDPOINT,
            collection,
            filters=command.filters,
            results=[hit.result for hit in outcome.results],
            include_metadata=outcome.include_metadata,
            rag_fusion_applied=outcome.rag_fusion_applied,
            rag_fusion_queries_used=outcome.rag_fusion_queries_used,
            latency_ms=elapsed_ms(request_start),
        )
        return outcome

    async def _search_multi(
        self, command: SearchCommand, collections: tuple[str, ...], namespace: str, request_start: float
    ) -> SearchOutcome:
        try:
            outcome = await map_failures(
                self._search_collections(command, collections, namespace), fallback=ServiceErrorKind.INTERNAL
            )
        except ServiceError as error:
            self._report_failure(_ENDPOINT, error, _multi_failure_logs(collections), elapsed_ms(request_start))
            raise
        self._record_multi_success(collections, outcome, elapsed_ms(request_start))
        return outcome

    async def _run_on_collection[T](
        self,
        endpoint: EndpointKind,
        collection: str,
        namespace: str,
        search: Callable[[CollectionMeta], Awaitable[T]],
    ) -> T:
        """Look *collection* up and run *search* on its row, in one read no model switch overlaps.

        The stage timings are one record for the request, repeats included.  The first lookup is outside them (an unknown
        collection logs none); the row is looked up again only if a switch has touched the collection since.
        """
        switches = self._pipeline.store.model_switch
        sequences = switches.switch_sequences()
        first_row = await lookup_collection(self._pipeline, collection, namespace)

        async def read() -> T:
            meta = first_row
            if switches.switched_since(collection, sequences):
                meta = await lookup_collection(self._pipeline, collection, namespace)
            return await map_failures(search(meta), fallback=ServiceErrorKind.INTERNAL)

        async with refusing_quarantined(self._pipeline, (collection,), namespace):
            return await self._run_with_stage_timings(
                endpoint, collection, switches.read_consistent(collection, read)
            )

    async def _run_with_stage_timings[T](self, endpoint: EndpointKind, collection: str, run: Awaitable[T]) -> T:
        """Await *run* (the search stages), logging their timings (flag permitting) on success and on every ``Exception``."""
        timed = await run_with_stage_timings(
            logger,
            enabled=self._config.observability.stage_timings_enabled,
            endpoint=endpoint,
            collection=collection,
            run=run,
            log_on_failure=True,
        )
        return timed.result

    def _report_failure(self, endpoint: EndpointKind, error: ServiceError, lines: FailureLogs, latency_ms: float) -> None:
        """Log *error* where its cause is in hand and enqueue its error entry when the kind is recorded."""
        report_failure(logger, self._telemetry_writer, endpoint, error, lines, latency_ms)

    def _record_success(
        self,
        endpoint: _SearchLabel,
        collection: str,
        *,
        filters: SearchFilters | None,
        results: Sequence[SearchResult],
        include_metadata: bool,
        rag_fusion_applied: bool,
        rag_fusion_queries_used: int,
        latency_ms: float,
    ) -> None:
        def build() -> TelemetryEntry:
            flags = FilterFlags.from_search_filters(filters) if filters is not None else FilterFlags()
            if include_metadata and not flags.include_metadata:
                flags = flags.model_copy(update={"include_metadata": True})
            return TelemetryEntry.from_search_tool_result(
                endpoint=endpoint,
                collection=collection,
                result_doc_ids=[result.doc_id for result in results],
                latency_ms=latency_ms,
                filter_flags=flags,
                correlation_id=_correlation_id.get(),
                rag_fusion_applied=rag_fusion_applied,
                rag_fusion_queries_used=rag_fusion_queries_used,
                doc_id_hasher=self._doc_id_hasher,
            )

        self._enqueue(build)

    def _record_multi_success(self, collections: tuple[str, ...], outcome: SearchOutcome, latency_ms: float) -> None:
        """Enqueue the ``search_multi`` entry: the requested names and counts only (no doc ids, no filter flags)."""
        excluded_count = len(outcome.excluded_collections)
        self._enqueue(
            lambda: TelemetryEntry.from_search_multi_result(
                collections=list(collections),
                fanout_count=len(collections) - excluded_count,
                result_count=len(outcome.results),
                latency_ms=latency_ms,
                excluded_count=excluded_count,
                correlation_id=_correlation_id.get(),
                rag_fusion_applied=outcome.rag_fusion_applied,
                rag_fusion_queries_used=outcome.rag_fusion_queries_used,
            )
        )

    def _enqueue(self, build_entry: Callable[[], TelemetryEntry]) -> None:
        """Build and enqueue one entry; telemetry never breaks a request, a failure is logged by its exception type only."""
        enqueue(logger, self._telemetry_writer, build_entry)

    async def _search_collection(
        self, command: SearchCommand, collection: str, namespace: str, budget: _SearchBudget, meta: CollectionMeta
    ) -> SearchOutcome:
        pipeline = self._pipeline
        prepared = await self._prepare_embedding(
            meta,
            command.query,
            hyde=command.hyde,
            rag_fusion=command.rag_fusion,
            graph_mode=command.graph_mode,
            budget=budget,
        )
        # ``run_within_budget``, not a bare ``asyncio.wait_for``: since 3.11 ``asyncio.TimeoutError`` is the builtin
        # ``TimeoutError`` (an ``OSError``), so a socket ETIMEDOUT raised inside the store would be mapped to a timeout.
        result = await run_within_budget(
            pipeline.search(
                command.query,
                collection,
                namespace=namespace,
                embedder=prepared.embedder,
                filters=command.filters,
                query_vector=prepared.hyde.vector,
                rag_fusion=command.rag_fusion,
                rag_fusion_generator=self._rag_fusion_generator,
                rag_fusion_config=self._config.rag_fusion,
                graph_mode=command.graph_mode,
                scope_filter=command.scope_filter,
                rerank=prepared.rerank,
                fts_only=prepared.fts_only,
                **_top_k_kwargs(command.top_k),
            ),
            timeout=budget.start(),
        )
        return _build_outcome(
            result,
            acl_context=command.acl_context,
            filters=command.filters,
            wants_metadata=command.wants_metadata,
            embedding_model=prepared.model,
            hyde_applied=prepared.hyde.applied,
            hyde_warning=prepared.hyde.expansion_warning,
        )

    async def _search_collection_with_context(
        self,
        command: SearchWithContextCommand,
        collection: str,
        context_window: int,
        namespace: str,
        budget: _SearchBudget,
        meta: CollectionMeta,
    ) -> SearchWithContextOutcome:
        pipeline = self._pipeline
        prepared = await self._prepare_embedding(
            meta, command.query, hyde=command.hyde, rag_fusion=command.rag_fusion, graph_mode=None, budget=budget
        )
        # ONE budget around the search and the neighbour fetch together (nothing partial on timeout).
        result = await run_within_budget(
            pipeline.search_with_context(
                command.query,
                collection,
                context_window,
                namespace,
                embedder=prepared.embedder,
                filters=command.filters,
                query_vector=prepared.hyde.vector,
                rag_fusion=command.rag_fusion,
                rag_fusion_generator=self._rag_fusion_generator,
                rag_fusion_config=self._config.rag_fusion,
                scope_filter=command.scope_filter,
                rerank=prepared.rerank,
                fts_only=prepared.fts_only,
                **_top_k_kwargs(command.top_k),
            ),
            timeout=budget.start(),
        )
        derived = _build_outcome(
            result.pipeline_result,
            acl_context=command.acl_context,
            filters=command.filters,
            wants_metadata=command.wants_metadata,
            embedding_model=prepared.model,
            hyde_applied=prepared.hyde.applied,
            hyde_warning=prepared.hyde.expansion_warning,
        )
        return SearchWithContextOutcome(
            results=tuple(
                SearchWithContextHit(
                    result=item["result"],
                    acl_gate=build_acl_gate(item["result"]) if command.acl_context else None,
                    context_before=tuple(item["context_before"]),
                    context_after=tuple(item["context_after"]),
                )
                for item in result.results
            ),
            acl_filtered=derived.acl_filtered,
            embedding_model=prepared.model,
            hyde_applied=derived.hyde_applied,
            rag_fusion_applied=derived.rag_fusion_applied,
            rag_fusion_queries_used=derived.rag_fusion_queries_used,
            rag_fusion_attempted=derived.rag_fusion_attempted,
            expansion_used=derived.expansion_used,
            expansion_warning=derived.expansion_warning,
            applied_filters=derived.applied_filters,
            include_metadata=derived.include_metadata,
        )

    async def _search_collections(self, command: SearchCommand, collections: tuple[str, ...], namespace: str) -> SearchOutcome:
        pipeline = self._pipeline
        # The fan-out embeds with the pipeline's global embedder and excludes every collection pinned to another model, so
        # the warm-up and HyDE use it too.  ``fts_only`` is whatever the warm-up says: the service never re-derives it.
        warmup = await warmup_for_search(pipeline)
        hyde_outcome = await self._resolve_hyde(
            command.query,
            pipeline.global_embedder,
            hyde=command.hyde,
            rag_fusion=command.rag_fusion,
            graph_mode=command.graph_mode,
            fts_only=warmup.fts_only,
            timeout=_SEARCH_TIMEOUT_SECONDS,
        )
        # ``search_many`` reads the rows itself, so the switch-free read starts there: HyDE's global-model vector does
        # not depend on them and is not asked for again on a rerun.
        budget = _SearchBudget()
        async with refusing_quarantined(pipeline, collections, namespace):
            result = await pipeline.store.model_switch.read_consistent_each(
                collections,
                # Same overall budget as the single path: ``search_many``'s own fan-out timeout bounds the per-collection
                # legs only.
                lambda: run_within_budget(
                    pipeline.search_many(
                        command.query,
                        list(collections),
                        namespace=namespace,
                        query_vector=hyde_outcome.vector,
                        rag_fusion=command.rag_fusion,
                        rag_fusion_generator=self._rag_fusion_generator,
                        rag_fusion_config=self._config.rag_fusion,
                        filters=command.filters,
                        graph_mode=command.graph_mode,
                        scope_filter=command.scope_filter,
                        rerank=warmup.rerank,
                        fts_only=warmup.fts_only,
                        **_top_k_kwargs(command.top_k),
                    ),
                    timeout=budget.start(),
                ),
            )
        return _build_outcome(
            result,
            acl_context=command.acl_context,
            filters=command.filters,
            wants_metadata=command.wants_metadata,
            embedding_model=self._config.embedding_model,
            hyde_applied=hyde_outcome.applied,
            hyde_warning=hyde_outcome.expansion_warning,
        )

    async def _prepare_embedding(
        self,
        meta: CollectionMeta,
        query: str,
        *,
        hyde: bool,
        rag_fusion: bool,
        graph_mode: str | None,
        budget: _SearchBudget,
    ) -> _PreparedEmbedding:
        """Select the collection's embedder, warm the models and resolve HyDE: all a search needs before its budget starts.

        Outside the budget by design (S184): a cold model build must not consume the search budget.  Both legs are bounded
        and degrade instead of parking the connection: the reranker to the fused ranking (S288), the embedder to the FTS
        leg alone (S290).  A failed warm-up attempt is not latched: the next call retries it (S283).
        """
        selected = await self._select_embedder(meta)
        embedder = selected.embedder
        warmup = await warmup_for_search(self._pipeline, embedder)
        fts_only = warmup.fts_only or selected.cold
        hyde_outcome = await self._resolve_hyde(
            query,
            embedder,
            hyde=hyde,
            rag_fusion=rag_fusion,
            graph_mode=graph_mode,
            fts_only=fts_only,
            timeout=budget.left,
        )
        return _PreparedEmbedding(
            embedder=embedder,
            model=selected.model,
            rerank=warmup.rerank,
            fts_only=fts_only,
            hyde=hyde_outcome,
        )

    async def _resolve_hyde(
        self,
        query: str,
        embedder: Embedder,
        *,
        hyde: bool,
        rag_fusion: bool,
        graph_mode: str | None,
        fts_only: bool,
        timeout: float,
    ) -> HyDEOutcome:
        """Resolve the request's HyDE vector with *embedder* through the shared step; a failure is ``hyde_failed``."""
        return await resolve_hyde(
            query,
            embedder,
            hyde=hyde,
            rag_fusion=rag_fusion,
            graph_mode=graph_mode,
            fts_only=fts_only,
            config=self._config,
            generator=self._hyde_generator,
            timeout=timeout,
            failure_kind=ServiceErrorKind.HYDE_FAILED,
        )

    async def _select_embedder(self, meta: CollectionMeta) -> _SelectedEmbedder:
        """The embedder serving the collection, its model name, and whether the load is still pending (cold).

        Through the cache only; the service never builds embedders.  Without a cache (an app built without the lifespan) the
        pipeline's global embedder and ``config.embedding_model`` serve the request.
        """
        pipeline = self._pipeline
        cache = self._embedder_cache
        if cache is None:
            logger.warning("search: embedder cache absent — falling back to the global embedder")
            return _SelectedEmbedder(pipeline.global_embedder, self._config.embedding_model, cold=False)
        active_model = resolve_active_model(meta, self._config)
        load = asyncio.ensure_future(cache.get_or_load(active_model))
        try:
            embedder = await asyncio.wait_for(asyncio.shield(load), timeout=_EMBEDDER_LOAD_WAIT_TIMEOUT_SECONDS)
        except TimeoutError:
            if load.done():
                # Not the bound expiring: since 3.11 ``asyncio.TimeoutError`` *is* the builtin ``TimeoutError``, so one the
                # load itself raised lands here too.  Re-raise it for its own mapping instead of reporting a failed load as a
                # merely-unavailable one.  ``shield`` has already retrieved it, so no done-callback is needed.
                raise
            # S299/S290: the collection's embedder is not available in time.  Degrade to the FTS leg exactly as
            # ``warmup_for_search`` does, instead of parking the connection: the FTS index is built at ingest, so the
            # collection is answerable without a query vector.  ``shield`` keeps the load running (cancelling it would throw
            # away work another request is already waiting on), so it still populates the cache for later requests; the
            # embedder returned is a placeholder that ``fts_only`` guarantees is never embedded with.  A cache-level
            # ``EmbedderNotReadyError`` (a load wedged past the cache's own 120 s dedup wait) still propagates.
            load.add_done_callback(_discard_abandoned_load)
            logger.warning(
                "search: embedder %r unavailable after %ss (cache load still in flight) — serving this request FTS-only "
                "while it completes",
                active_model,
                _EMBEDDER_LOAD_WAIT_TIMEOUT_SECONDS,
            )
            return _SelectedEmbedder(pipeline.global_embedder, active_model, cold=True)
        except BaseException:
            # Anything else that unwinds this await (most commonly the ``CancelledError`` of a disconnecting client) leaves
            # the shielded load running with nobody left to read its outcome, which asyncio reports as a never-retrieved task
            # exception at GC time.
            if not load.done():
                load.add_done_callback(_discard_abandoned_load)
            raise
        return _SelectedEmbedder(embedder, active_model, cold=False)


class _SelectedEmbedder(NamedTuple):
    """The embedder serving a search, the model it stands for, and whether its load is still pending (so: FTS-only)."""

    embedder: Embedder
    model: str
    cold: bool


class _PreparedEmbedding(NamedTuple):
    """What a search holds before its budget starts: the embedder and its model, the degrade flags and the HyDE outcome."""

    embedder: Embedder
    model: str
    rerank: bool
    fts_only: bool
    hyde: HyDEOutcome


def _failure_logs(*, timeout_extra: Mapping[str, object], metadata_failure: FailureLogLine) -> FailureLogs:
    """What ``search`` logs for each failure kind: its own event texts and ``event_type``s, which the runbook quotes."""
    pipeline_failure = FailureLogLine(
        logging.ERROR,
        "search pipeline failed: %s",
        args_from_error=cause_type_name,
        event_type="search_pipeline_failure",
        with_traceback=True,
    )
    return {
        ServiceErrorKind.INTERNAL: pipeline_failure,
        ServiceErrorKind.HYDE_FAILED: pipeline_failure,
        ServiceErrorKind.TIMEOUT: FailureLogLine(
            logging.ERROR, "search pipeline timed out", event_type="search_timeout", extra=timeout_extra
        ),
        ServiceErrorKind.METADATA_STORE_ERROR: metadata_failure,
        ServiceErrorKind.EMBEDDER_NOT_READY: FailureLogLine(
            logging.WARNING, "search: embedder not ready — %s", args_from_error=cause_text
        ),
    }


def _single_failure_logs(collection: str) -> FailureLogs:
    return _failure_logs(
        timeout_extra={"collection": collection},
        metadata_failure=FailureLogLine(
            logging.ERROR,
            "search: meta lookup failed for collection %r",
            args=(collection,),
            with_traceback=True,
        ),
    )


def _multi_failure_logs(collections: tuple[str, ...]) -> FailureLogs:
    return _failure_logs(
        timeout_extra={"collections": list(collections)},
        metadata_failure=FailureLogLine(
            logging.ERROR, "multi-collection search: metadata lookup failed", with_traceback=True
        ),
    )


def _top_k_kwargs(top_k: int | None) -> dict[str, int]:
    """The pipeline's ``top_k`` keyword when one was given, else nothing: the pipeline is never given ``top_k=None``."""
    return {} if top_k is None else {"top_k": top_k}


def _discard_abandoned_load(task: asyncio.Future[object]) -> None:
    """Consume the outcome of an embedder load a search stopped waiting for.

    The load is shielded so it keeps running and caches its embedder for later requests; retrieving its exception here
    consumes it and reports the failure.
    """
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning("search: abandoned embedder load failed — %s", exc)


def _build_outcome(
    result: SearchPipelineResult,
    *,
    acl_context: bool,
    filters: SearchFilters | None,
    wants_metadata: bool,
    embedding_model: str,
    hyde_applied: bool,
    hyde_warning: str | None,
) -> SearchOutcome:
    return SearchOutcome(
        results=tuple(
            SearchHit(result=hit, acl_gate=build_acl_gate(hit) if acl_context else None)
            for hit in result.results
        ),
        acl_filtered=result.acl_filtered,
        excluded_collections=tuple(result.excluded_collections),
        embedding_model=embedding_model,
        hyde_applied=hyde_applied,
        rag_fusion_applied=result.rag_fusion_applied,
        rag_fusion_queries_used=result.rag_fusion_queries_used,
        rag_fusion_attempted=result.rag_fusion_attempted,
        graph_expansion_applied=result.graph_expansion_applied,
        expansion_used=hyde_applied or result.rag_fusion_applied or result.graph_expansion_applied,
        expansion_warning=hyde_warning or result.rag_fusion_warning,
        applied_filters=filters,
        ppr_entities_matched=result.ppr_entities_matched,
        include_metadata=wants_metadata,
    )
