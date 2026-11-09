"""``ExplainService.explain`` on the pinned-collection, fan-out and routed paths (unit): the outcome, the embedder wait and HyDE,
every failure kind, the log lines explain keeps from REST, the stage timings and collection routing.  Telemetry is tested with its own task."""
from __future__ import annotations

import asyncio
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from archon_search._diagnostics import (
    GraphProvenance,
    ScoredSearchCandidate,
    SearchScoreBreakdown,
    TraversalStep,
)
from archon_search._types import ExcludedCollection
from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.constants import SEARCH_TIMEOUT_SECONDS
from archon_search.embedder_cache import EmbedderNotReadyError
from archon_search.pipeline import (
    CollectionNotFoundError,
    ExplainPipelineResult,
    ExplainStageError,
    FanoutTimeoutError,
    GraphCommunitiesNotBuiltError,
    MetadataLookupError,
    RagFusionSubQueryInfo,
)
from archon_search.services import explain_service as explain_service_module
from archon_search.services.authz import AuthIdentity
from archon_search.services.explain_command import ExplainCommand
from archon_search.services.explain_service import (
    ExplainHit,
    ExplainOutcome,
    ExplainService,
    RoutingCandidate,
    RoutingRecord,
)
from archon_search.services.search_budget import EMBEDDER_WARMUP_WAIT_SECONDS
from archon_search.services.service_error import (
    COLLECTION_NOT_FOUND_DETAIL,
    EXPLAIN_FAILED_DETAIL,
    GRAPH_COMMUNITIES_NOT_BUILT_CODE,
    INTERNAL_ERROR_CODE,
    NO_COLLECTIONS_AVAILABLE_DETAIL,
    RETRY_AFTER_SECONDS,
    ROUTING_UNAVAILABLE_DETAIL,
    ServiceError,
    ServiceErrorKind,
)
from archon_search.services.service_steps import AclGate
from tests._hyde_stubs import stub_hyde_generator

_NAMESPACE = "tenant"
_CALLER = AuthIdentity(namespace=_NAMESPACE, admin=False)
_COLLECTION = "docs"
_COLLECTION_MODEL = "collection-model"
_GLOBAL_MODEL = "global-model"
_SERVICE_LOGGER = "archon_search.services.explain_service"
_QUERY_TEXT = "the-secret-query"
_EXCEPTION_TEXT = "lance error: vector dimension 384 != 768 at /var/data/store"
_HYDE_VECTOR = [0.1, 0.2]
_SLOWER_THAN_THE_SEARCH_WARMUP_BOUND_SECONDS = EMBEDDER_WARMUP_WAIT_SECONDS + 0.1
_HYDE_DELAY_SECONDS = 0.3
_FUSION_QUERIES_USED = 3
_PPR_ENTITIES = 4
_PATCHED_HYDE_CAP_SECONDS = 7.0
_STAGE_DELAY_SECONDS = 0.05
_TIMER_TOLERANCE = 0.8
_MILLISECONDS_PER_SECOND = 1000.0

_LOAD_ERROR = OSError(_EXCEPTION_TEXT)
_STORE_ERROR = RuntimeError(_EXCEPTION_TEXT)
_PIPELINE_ERROR = RuntimeError(_EXCEPTION_TEXT)
_STAGE_ORIGINAL = RuntimeError("fts index missing")


def _embedder(*, warm: bool = True) -> MagicMock:
    embedder = MagicMock()
    embedder.is_warm = warm
    return embedder


def _breakdown(**overrides: Any) -> SearchScoreBreakdown:
    fields: dict[str, Any] = {
        "vector_rank": 1,
        "vector_score": 0.7,
        "vector_score_kind": "distance",
        "fts_rank": 2,
        "fts_score": 3.0,
        "fts_score_kind": "bm25",
        "rrf_score": 0.04,
        "reranker_score": 0.9,
    }
    fields.update(overrides)
    return SearchScoreBreakdown(**fields)


def _candidate(doc_id: str = "d1", **overrides: Any) -> ScoredSearchCandidate:
    fields: dict[str, Any] = {
        "doc_id": doc_id,
        "chunk_id": f"{doc_id}-000001",
        "text": "chunk text",
        "source_path": "a.md",
        "score_breakdown": _breakdown(),
        "collection": _COLLECTION,
    }
    fields.update(overrides)
    return ScoredSearchCandidate(**fields)


def _result(**overrides: Any) -> ExplainPipelineResult:
    fields: dict[str, Any] = {"top_results": [_candidate()], "near_misses": [], "acl_filtered": False}
    fields.update(overrides)
    return ExplainPipelineResult(**fields)


def _pipeline(*, result: ExplainPipelineResult | None = None) -> MagicMock:
    pipeline = MagicMock()
    pipeline.global_embedder = _embedder()
    pipeline.get_collection_meta = AsyncMock(
        return_value=CollectionMeta(name=_COLLECTION, namespace=_NAMESPACE, active_embedding_model=_COLLECTION_MODEL)
    )
    pipeline.explain = AsyncMock(return_value=result if result is not None else _result())
    return pipeline


def _cache(embedder: MagicMock | None = None) -> MagicMock:
    cache = MagicMock()
    cache.get_or_load = AsyncMock(return_value=embedder if embedder is not None else _embedder())
    return cache


def _config(*, stage_timings: bool = False) -> SearchConfig:
    config = SearchConfig()
    config.embedding_model = _GLOBAL_MODEL
    config.observability.stage_timings_enabled = stage_timings
    return config


def _service(
    pipeline: MagicMock | None = None,
    *,
    cache: MagicMock | None = None,
    config: SearchConfig | None = None,
    **generators: Any,
) -> ExplainService:
    return ExplainService(
        pipeline if pipeline is not None else _pipeline(),
        config if config is not None else _config(),
        embedder_cache=cache,
        **generators,
    )


def _command(**overrides: Any) -> ExplainCommand:
    fields: dict[str, Any] = {"query": _QUERY_TEXT, "collection": _COLLECTION}
    fields.update(overrides)
    return ExplainCommand(**fields)


async def _failure(service: ExplainService, command: ExplainCommand) -> ServiceError:
    with pytest.raises(ServiceError) as caught:
        await service.explain(command, _CALLER)
    return caught.value


def _break_lookup(error: Exception | None) -> Any:
    """Break the collection lookup: ``None`` means an unknown collection, an exception means a store failure."""
    return lambda pipeline, _cache: setattr(
        pipeline,
        "get_collection_meta",
        AsyncMock(return_value=None) if error is None else AsyncMock(side_effect=error),
    )


def _break_pipeline(error: Exception) -> Any:
    return lambda pipeline, _cache: setattr(pipeline, "explain", AsyncMock(side_effect=error))


def _break_embedder(error: Exception) -> Any:
    return lambda _pipeline, cache: setattr(cache, "get_or_load", AsyncMock(side_effect=error))


async def test_explain_service_pinned_returns_outcome_with_filled_embedding_model_and_acl_gate_on_results_only() -> None:
    """S4, S31: the gate is built once per result (source sanitised), never for a near-miss."""
    top = _candidate("top", acl=["a", "b"], acl_source="sidecar", acl_sidecar_path="x.acl", acl_warning=["w"])
    unrecognised = _candidate("odd", acl=None, acl_source="made-up")
    near = _candidate("near", acl=["a"], acl_source="frontmatter")
    excluded = ExcludedCollection(name="other", reason="not_found")
    pipeline = _pipeline(
        result=_result(top_results=[top, unrecognised], near_misses=[near], acl_filtered=True, excluded_collections=[excluded])
    )

    outcome = await _service(pipeline, cache=_cache()).explain(_command(top_k=1), _CALLER)

    assert isinstance(outcome, ExplainOutcome)
    assert outcome.collection == _COLLECTION
    assert outcome.routing is None
    assert outcome.embedding_model == _COLLECTION_MODEL
    assert outcome.rerank is True
    assert outcome.acl_filtered is True
    assert outcome.results == (
        ExplainHit(top, AclGate(allowed_principals=["a", "b"], source="sidecar", sidecar_path="x.acl", warnings=["w"])),
        ExplainHit(unrecognised, AclGate(allowed_principals=None, source=None, sidecar_path=None, warnings=[])),
    )
    assert outcome.near_misses == (near,)
    assert not hasattr(outcome.near_misses[0], "acl_gate")
    assert outcome.excluded_collections == (excluded,)
    assert outcome.stage_timings_ms is None


async def test_explain_service_embedding_model_is_the_configured_one_when_the_collection_pins_none() -> None:
    pipeline = _pipeline()
    pipeline.get_collection_meta = AsyncMock(return_value=CollectionMeta(name=_COLLECTION, namespace=_NAMESPACE))
    cache = _cache()

    outcome = await _service(pipeline, cache=cache).explain(_command(), _CALLER)

    assert outcome.embedding_model == _GLOBAL_MODEL
    cache.get_or_load.assert_awaited_once_with(_GLOBAL_MODEL)


async def test_explain_service_passes_the_command_and_the_callers_namespace_to_lookup_and_pipeline() -> None:
    pipeline = _pipeline()
    embedder = _embedder()
    generator = MagicMock()

    await _service(pipeline, cache=_cache(embedder), rag_fusion_generator=generator).explain(
        _command(top_k=2, rerank=False, rag_fusion=True, scope_filter="user:alice"), _CALLER
    )

    pipeline.get_collection_meta.assert_awaited_once_with(_COLLECTION, namespace=_NAMESPACE)
    pipeline.explain.assert_awaited_once_with(
        _QUERY_TEXT,
        _COLLECTION,
        top_k=2,
        rerank=False,
        namespace=_NAMESPACE,
        query_vector=None,
        embedder=embedder,
        rag_fusion=True,
        rag_fusion_generator=generator,
        rag_fusion_config=_config().rag_fusion,
        graph_mode=None,
        scope_filter="user:alice",
    )


async def test_explain_service_carries_the_hyde_rag_fusion_and_graph_fields_of_the_pipeline_result() -> None:
    provenance = GraphProvenance(steps=[TraversalStep(entity="e", entity_id="1", community_id="c")])
    sub_queries = [RagFusionSubQueryInfo(variant_index=0, result_count=2, top_doc_ids=["d1", "d2"])]
    pipeline = _pipeline(
        result=_result(
            top_results=[_candidate(graph_provenance=provenance)],
            rag_fusion_applied=True,
            rag_fusion_queries_used=_FUSION_QUERIES_USED,
            rag_fusion_attempted=True,
            rag_fusion_failure_reason="partial",
            rag_fusion_sub_query_results=sub_queries,
            graph_mode_applied="local",
            ppr_entities_matched=_PPR_ENTITIES,
        )
    )
    config = _config()
    config.hyde.enabled = True
    generator = stub_hyde_generator(return_value=_HYDE_VECTOR)

    outcome = await _service(pipeline, cache=_cache(), config=config, hyde_generator=generator).explain(
        _command(hyde=True), _CALLER
    )

    assert outcome.hyde_applied is True
    assert pipeline.explain.await_args.kwargs["query_vector"] == _HYDE_VECTOR
    assert outcome.rag_fusion_applied is True
    assert outcome.rag_fusion_queries_used == _FUSION_QUERIES_USED
    assert outcome.rag_fusion_attempted is True
    assert outcome.rag_fusion_failure_reason == "partial"
    assert outcome.rag_fusion_sub_queries == tuple(sub_queries)
    assert outcome.graph_mode_applied == "local"
    assert outcome.ppr_entities_matched == _PPR_ENTITIES
    assert outcome.results[0].candidate.graph_provenance is provenance


async def test_explain_service_without_rag_fusion_sub_queries_leaves_them_none() -> None:
    outcome = await _service(cache=_cache()).explain(_command(), _CALLER)

    assert outcome.rag_fusion_sub_queries is None
    assert (outcome.hyde_applied, outcome.rag_fusion_applied, outcome.rag_fusion_attempted) == (False, False, False)
    assert outcome.graph_mode_applied is None


async def test_explain_service_waits_for_the_embedder_with_no_budget_and_runs_hyde_warm() -> None:
    """S22: a load slower than search's 0.5 s bound still answers with the full trace, not keyword-only; HyDE runs warm."""
    loaded = _embedder(warm=False)
    cache = MagicMock()

    async def slow_load(_model: str) -> MagicMock:
        await asyncio.sleep(_SLOWER_THAN_THE_SEARCH_WARMUP_BOUND_SECONDS)
        return loaded

    cache.get_or_load = slow_load
    pipeline = _pipeline()
    config = _config()
    config.hyde.enabled = True
    generator = stub_hyde_generator(return_value=_HYDE_VECTOR)

    outcome = await _service(pipeline, cache=cache, config=config, hyde_generator=generator).explain(
        _command(hyde=True), _CALLER
    )

    assert outcome.hyde_applied is True
    generator.generate.assert_awaited_once()
    kwargs = pipeline.explain.await_args.kwargs
    assert kwargs["embedder"] is loaded
    assert kwargs["query_vector"] == _HYDE_VECTOR


async def test_explain_service_resolves_hyde_warm_with_the_cap_read_at_call_time_and_the_explain_failure_kind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    embedder = _embedder(warm=False)
    monkeypatch.setattr(explain_service_module, "_SEARCH_TIMEOUT_SECONDS", _PATCHED_HYDE_CAP_SECONDS)
    with patch.object(explain_service_module, "resolve_hyde", wraps=explain_service_module.resolve_hyde) as spy:
        await _service(cache=_cache(embedder)).explain(_command(hyde=True, rag_fusion=True, graph_mode=None), _CALLER)

    (call,) = spy.await_args_list
    assert call.args == (_QUERY_TEXT, embedder)
    assert call.kwargs["fts_only"] is False
    assert call.kwargs["timeout"] == _PATCHED_HYDE_CAP_SECONDS
    assert call.kwargs["failure_kind"] is ServiceErrorKind.EXPLAIN_FAILED
    assert (call.kwargs["hyde"], call.kwargs["rag_fusion"], call.kwargs["graph_mode"]) == (True, True, None)


def test_explain_service_hyde_cap_is_the_thirty_second_search_timeout() -> None:
    assert explain_service_module._SEARCH_TIMEOUT_SECONDS == SEARCH_TIMEOUT_SECONDS


async def test_explain_service_without_an_embedder_cache_uses_the_global_embedder_and_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """S22: the model name is still the collection's; one warning, no query in it."""
    pipeline = _pipeline()

    with caplog.at_level(logging.WARNING, logger=_SERVICE_LOGGER):
        outcome = await _service(pipeline, cache=None).explain(_command(), _CALLER)

    assert pipeline.explain.await_args.kwargs["embedder"] is pipeline.global_embedder
    assert outcome.embedding_model == _COLLECTION_MODEL
    warnings = [r for r in caplog.records if r.name == _SERVICE_LOGGER and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "embedder cache absent" in warnings[0].getMessage()
    assert _QUERY_TEXT not in caplog.text


@pytest.mark.parametrize(
    ("break_it", "kind", "cause"),
    [
        pytest.param(_break_lookup(None), ServiceErrorKind.NOT_FOUND, None, id="unknown_collection"),
        pytest.param(_break_lookup(_STORE_ERROR), ServiceErrorKind.METADATA_STORE_ERROR, _STORE_ERROR, id="lookup_failure"),
        pytest.param(
            _break_pipeline(GraphCommunitiesNotBuiltError(_COLLECTION)),
            ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT,
            None,
            id="communities_not_built",
        ),
        pytest.param(
            _break_embedder(EmbedderNotReadyError("still loading")),
            ServiceErrorKind.EMBEDDER_NOT_READY,
            None,
            id="embedder_not_ready",
        ),
        pytest.param(
            _break_embedder(_LOAD_ERROR), ServiceErrorKind.EMBEDDER_LOAD_FAILED, _LOAD_ERROR, id="embedder_load_failure"
        ),
        pytest.param(
            _break_embedder(TimeoutError("load timed out")),
            ServiceErrorKind.EMBEDDER_LOAD_FAILED,
            None,
            id="embedder_load_timeout",
        ),
        pytest.param(
            _break_pipeline(ExplainStageError("reranker", RuntimeError(_QUERY_TEXT))),
            ServiceErrorKind.EXPLAIN_STAGE_FAILED,
            None,
            id="stage_failure",
        ),
        pytest.param(
            _break_pipeline(_PIPELINE_ERROR), ServiceErrorKind.EXPLAIN_FAILED, _PIPELINE_ERROR, id="unexpected_failure"
        ),
    ],
)
async def test_explain_service_maps_every_pinned_path_failure_to_its_kind(
    break_it: Any, kind: ServiceErrorKind, cause: Exception | None
) -> None:
    """S7, S9, S19, S23, S26, S27: the kind, the cause on ``__cause__``, and no exception or query text in the detail."""
    pipeline, cache = _pipeline(), _cache()
    break_it(pipeline, cache)

    failure = await _failure(_service(pipeline, cache=cache), _command())

    assert failure.kind is kind
    if cause is not None:
        assert failure.__cause__ is cause
    assert _EXCEPTION_TEXT not in failure.detail
    assert _QUERY_TEXT not in failure.detail


async def test_explain_service_invalid_collection_name_is_not_found_with_no_store_call() -> None:
    """S11."""
    pipeline = _pipeline()

    failure = await _failure(_service(pipeline, cache=_cache()), _command(collection="bad name!"))

    assert failure.kind is ServiceErrorKind.NOT_FOUND
    pipeline.get_collection_meta.assert_not_called()


async def test_explain_service_failure_details_are_rendered_from_typed_data() -> None:
    """S19, S26, S27: the communities text from the typed collection, the stage and type for a stage failure, a fixed text else."""
    details: list[tuple[str, str]] = []
    for break_it in (
        _break_pipeline(GraphCommunitiesNotBuiltError(_COLLECTION)),
        _break_pipeline(ExplainStageError("reranker", RuntimeError(_QUERY_TEXT))),
        _break_embedder(_LOAD_ERROR),
    ):
        pipeline, cache = _pipeline(), _cache()
        break_it(pipeline, cache)
        failure = await _failure(_service(pipeline, cache=cache), _command())
        details.append((failure.code, failure.detail))

    assert details == [
        (GRAPH_COMMUNITIES_NOT_BUILT_CODE, str(GraphCommunitiesNotBuiltError(_COLLECTION))),
        (INTERNAL_ERROR_CODE, "reranker error: RuntimeError"),
        (INTERNAL_ERROR_CODE, EXPLAIN_FAILED_DETAIL),
    ]


async def test_explain_service_embedder_not_ready_carries_the_retry_hint() -> None:
    """S23."""
    cache = MagicMock()
    cache.get_or_load = AsyncMock(side_effect=EmbedderNotReadyError("still loading"))

    failure = await _failure(_service(cache=cache), _command())

    assert failure.retry_after_seconds == RETRY_AFTER_SECONDS


async def test_explain_service_hyde_failure_is_explain_failed_not_search_failed() -> None:
    """S21, S27."""
    config = _config()
    config.hyde.enabled = True
    generator = stub_hyde_generator(side_effect=RuntimeError("generator down"))
    pipeline = _pipeline()

    failure = await _failure(
        _service(pipeline, cache=_cache(), config=config, hyde_generator=generator), _command(hyde=True)
    )

    assert failure.kind is ServiceErrorKind.EXPLAIN_FAILED
    assert failure.detail == EXPLAIN_FAILED_DETAIL
    pipeline.explain.assert_not_called()


async def test_explain_service_normalises_before_any_store_call() -> None:
    pipeline = _pipeline()

    failure = await _failure(_service(pipeline, cache=_cache()), _command(query="  "))

    assert failure.kind is ServiceErrorKind.VALIDATION
    pipeline.get_collection_meta.assert_not_called()


async def test_explain_service_rerank_false_echoes_false_with_null_reranker_scores() -> None:
    """S35: the pipeline's unreranked candidates pass through untouched; the service invents no score."""
    unranked = _candidate(score_breakdown=_breakdown(reranker_score=None))
    pipeline = _pipeline(result=_result(top_results=[unranked]))

    outcome = await _service(pipeline, cache=_cache()).explain(_command(rerank=False), _CALLER)

    assert outcome.rerank is False
    assert pipeline.explain.await_args.kwargs["rerank"] is False
    assert outcome.results[0].candidate is unranked
    assert outcome.results[0].candidate.score_breakdown.reranker_score is None


@pytest.mark.parametrize("stage_timings", [False, True])
@pytest.mark.parametrize("stage", ["lookup", "embedder", "pipeline"])
async def test_explain_service_does_not_swallow_cancelled_error(stage: str, stage_timings: bool) -> None:
    pipeline = _pipeline()
    cache = _cache()
    if stage == "lookup":
        pipeline.get_collection_meta = AsyncMock(side_effect=asyncio.CancelledError())
    elif stage == "embedder":
        cache.get_or_load = AsyncMock(side_effect=asyncio.CancelledError())
    else:
        pipeline.explain = AsyncMock(side_effect=asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        await _service(pipeline, cache=cache, config=_config(stage_timings=stage_timings)).explain(_command(), _CALLER)


async def test_explain_service_does_not_catch_base_exceptions() -> None:
    pipeline = _pipeline()
    pipeline.explain = AsyncMock(side_effect=KeyboardInterrupt())

    with pytest.raises(KeyboardInterrupt):
        await _service(pipeline, cache=_cache()).explain(_command(), _CALLER)


@pytest.mark.parametrize(
    ("break_it", "message"),
    [
        pytest.param(
            _break_pipeline(RuntimeError("boom")), f"explain failed for '{_COLLECTION}'", id="explain_failed"
        ),
        pytest.param(
            _break_pipeline(ExplainStageError("store", _STAGE_ORIGINAL)),
            "explain stage store failed: fts index missing",
            id="explain_stage_failed",
        ),
        pytest.param(
            _break_lookup(RuntimeError("boom")),
            f"explain: meta lookup failed for '{_COLLECTION}': RuntimeError",
            id="metadata_store_error",
        ),
        pytest.param(
            _break_embedder(OSError("boom")),
            f"explain: embedder load failed for '{_COLLECTION}': OSError",
            id="embedder_load_failed",
        ),
    ],
)
async def test_explain_service_keeps_rests_log_lines_with_the_traceback(
    break_it: Any, message: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Q7: the runbook quotes these texts; each failure with a cause is logged once with its exception."""
    pipeline, cache = _pipeline(), _cache()
    break_it(pipeline, cache)

    with caplog.at_level(logging.WARNING, logger=_SERVICE_LOGGER):
        await _failure(_service(pipeline, cache=cache), _command())

    (record,) = [r for r in caplog.records if r.name == _SERVICE_LOGGER]
    assert record.getMessage() == message
    assert record.exc_info is not None


async def test_explain_service_stage_failure_logs_the_original_exception_as_the_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    pipeline = _pipeline()
    pipeline.explain = AsyncMock(side_effect=ExplainStageError("fts", _STAGE_ORIGINAL))

    with caplog.at_level(logging.WARNING, logger=_SERVICE_LOGGER):
        failure = await _failure(_service(pipeline, cache=_cache()), _command())

    (record,) = [r for r in caplog.records if r.name == _SERVICE_LOGGER]
    assert failure.__cause__ is _STAGE_ORIGINAL
    assert record.exc_info is not None
    assert record.exc_info[1] is _STAGE_ORIGINAL


async def test_explain_service_embedder_not_ready_is_logged_as_a_warning_with_its_cause(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``ExplainService`` logs one warning naming the cause when the embedder is not ready."""
    cache = MagicMock()
    cache.get_or_load = AsyncMock(side_effect=EmbedderNotReadyError("still loading"))

    with caplog.at_level(logging.WARNING, logger=_SERVICE_LOGGER):
        await _failure(_service(cache=cache), _command())

    (record,) = [r for r in caplog.records if r.name == _SERVICE_LOGGER]
    assert record.levelno == logging.WARNING
    assert record.getMessage() == "explain: embedder not ready — still loading"


@pytest.mark.parametrize(
    "break_it",
    [
        pytest.param(_break_lookup(None), id="unknown_collection"),
        pytest.param(_break_pipeline(GraphCommunitiesNotBuiltError(_COLLECTION)), id="communities_not_built"),
    ],
)
async def test_explain_service_not_found_and_communities_not_built_are_not_logged_as_failures(
    break_it: Any, caplog: pytest.LogCaptureFixture
) -> None:
    pipeline, cache = _pipeline(), _cache()
    break_it(pipeline, cache)

    with caplog.at_level(logging.DEBUG, logger=_SERVICE_LOGGER):
        await _failure(_service(pipeline, cache=cache), _command())

    assert [r for r in caplog.records if r.name == _SERVICE_LOGGER] == []


async def test_explain_service_invalid_collection_name_is_not_logged_as_a_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """S11."""
    with caplog.at_level(logging.DEBUG, logger=_SERVICE_LOGGER):
        await _failure(_service(cache=_cache()), _command(collection="bad name!"))

    assert [r for r in caplog.records if r.name == _SERVICE_LOGGER] == []


async def test_explain_service_returns_stage_timings_spanning_the_whole_flow_when_enabled(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """S30: lookup and embedder load are inside the recorder; the timings are logged once and returned."""
    pipeline = _pipeline()

    async def slow_load(_model: str) -> MagicMock:
        await asyncio.sleep(_STAGE_DELAY_SECONDS)
        return _embedder()

    cache = MagicMock()
    cache.get_or_load = slow_load

    with caplog.at_level(logging.INFO, logger=_SERVICE_LOGGER):
        outcome = await _service(pipeline, cache=cache, config=_config(stage_timings=True)).explain(_command(), _CALLER)

    assert outcome.stage_timings_ms is not None
    assert outcome.stage_timings_ms["total"] >= _STAGE_DELAY_SECONDS * _MILLISECONDS_PER_SECOND * _TIMER_TOLERANCE
    (record,) = [r for r in caplog.records if getattr(r, "event_type", None) == "stage_timings"]
    assert record.endpoint == "explain"
    assert record.collection == _COLLECTION
    assert record.stage_timings_ms == outcome.stage_timings_ms


async def test_explain_service_failed_run_logs_no_stage_timings(caplog: pytest.LogCaptureFixture) -> None:
    """Q29: the stage-timing record is for successes only."""
    pipeline = _pipeline()
    pipeline.explain = AsyncMock(side_effect=RuntimeError("boom"))

    with caplog.at_level(logging.INFO, logger=_SERVICE_LOGGER):
        await _failure(_service(pipeline, cache=_cache(), config=_config(stage_timings=True)), _command())

    assert [r for r in caplog.records if getattr(r, "event_type", None) == "stage_timings"] == []


async def test_explain_service_failed_hyde_expansion_is_a_success_without_a_hyde_vector() -> None:
    """S21: a generator that yields nothing leaves ``hyde_applied`` false and the pipeline on the plain query vector."""
    config = _config()
    config.hyde.enabled = True
    generator = stub_hyde_generator(return_value=None)
    pipeline = _pipeline()

    outcome = await _service(pipeline, cache=_cache(), config=config, hyde_generator=generator).explain(
        _command(hyde=True), _CALLER
    )

    assert outcome.hyde_applied is False
    assert pipeline.explain.await_args.kwargs["query_vector"] is None
    generator.generate.assert_awaited_once()


async def test_explain_service_stage_timings_leave_the_hyde_generation_out_of_the_total() -> None:
    """S30: HyDE is paused inside the recorder, so a slow generator does not count towards ``total``."""
    config = _config(stage_timings=True)
    config.hyde.enabled = True

    async def slow_generate(*_args: Any, **_kwargs: Any) -> list[float]:
        await asyncio.sleep(_HYDE_DELAY_SECONDS)
        return _HYDE_VECTOR

    generator = stub_hyde_generator(side_effect=slow_generate)

    outcome = await _service(cache=_cache(), config=config, hyde_generator=generator).explain(
        _command(hyde=True), _CALLER
    )

    assert outcome.hyde_applied is True
    assert outcome.stage_timings_ms is not None
    assert outcome.stage_timings_ms["total"] < _HYDE_DELAY_SECONDS * _MILLISECONDS_PER_SECOND


_FANOUT = ("docs", "wiki")


def _fanout_command(**overrides: Any) -> ExplainCommand:
    fields: dict[str, Any] = {"query": _QUERY_TEXT, "collection": None, "collections": _FANOUT}
    fields.update(overrides)
    return ExplainCommand(**fields)


async def test_explain_service_fanout_returns_empty_collection_null_routing_and_configured_model() -> None:
    """S3: no cache call, no per-collection lookup; the pipeline gets the names, the namespace and no embedder."""
    top = _candidate("top", acl=["a"], acl_source="sidecar")
    near = _candidate("near")
    pipeline = _pipeline(result=_result(top_results=[top], near_misses=[near]))
    cache = _cache()

    outcome = await _service(pipeline, cache=cache).explain(_fanout_command(top_k=2, scope_filter="docs/"), _CALLER)

    assert outcome.collection == ""
    assert outcome.routing is None
    assert outcome.embedding_model == _GLOBAL_MODEL
    assert outcome.results == (
        ExplainHit(top, AclGate(allowed_principals=["a"], source="sidecar", sidecar_path=None, warnings=[])),
    )
    assert outcome.near_misses == (near,)
    assert outcome.rerank is True
    assert outcome.hyde_applied is False
    assert outcome.stage_timings_ms is None
    cache.get_or_load.assert_not_called()
    pipeline.get_collection_meta.assert_not_called()
    (call,) = pipeline.explain.await_args_list
    assert call.args == (_QUERY_TEXT,)
    assert call.kwargs["collections"] == list(_FANOUT)
    assert call.kwargs["embedder"] is None
    assert call.kwargs["query_vector"] is None
    assert call.kwargs["namespace"] == _NAMESPACE
    assert (call.kwargs["top_k"], call.kwargs["rerank"], call.kwargs["scope_filter"]) == (2, True, "docs/")
    assert "graph_mode" not in call.kwargs


async def test_explain_service_fanout_runs_hyde_on_the_cold_global_embedder_and_passes_its_vector() -> None:
    """S3: a fan-out never uses the embedder cache; HyDE embeds warm on ``pipeline.global_embedder`` and the pipeline gets it."""
    pipeline = _pipeline()
    pipeline.global_embedder = _embedder(warm=False)
    config = _config()
    config.hyde.enabled = True
    generator = stub_hyde_generator(return_value=_HYDE_VECTOR)
    cache = _cache()

    outcome = await _service(pipeline, cache=cache, config=config, hyde_generator=generator).explain(
        _fanout_command(hyde=True), _CALLER
    )

    assert outcome.hyde_applied is True
    generator.generate.assert_awaited_once()
    assert pipeline.explain.await_args.kwargs["query_vector"] == _HYDE_VECTOR
    cache.get_or_load.assert_not_called()


async def test_explain_service_fanout_resolves_hyde_with_the_cap_read_at_call_time_and_passes_rag_fusion_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pipeline = _pipeline()
    generator = MagicMock()
    monkeypatch.setattr(explain_service_module, "_SEARCH_TIMEOUT_SECONDS", _PATCHED_HYDE_CAP_SECONDS)
    config = _config()
    with patch.object(explain_service_module, "resolve_hyde", wraps=explain_service_module.resolve_hyde) as spy:
        await _service(pipeline, cache=_cache(), config=config, rag_fusion_generator=generator).explain(
            _fanout_command(hyde=True, rag_fusion=True), _CALLER
        )

    (call,) = spy.await_args_list
    assert call.args == (_QUERY_TEXT, pipeline.global_embedder)
    assert call.kwargs["fts_only"] is False
    assert call.kwargs["timeout"] == _PATCHED_HYDE_CAP_SECONDS
    assert call.kwargs["failure_kind"] is ServiceErrorKind.EXPLAIN_FAILED
    assert (call.kwargs["hyde"], call.kwargs["rag_fusion"], call.kwargs["graph_mode"]) == (True, True, None)
    explain_kwargs = pipeline.explain.await_args.kwargs
    assert explain_kwargs["rag_fusion"] is True
    assert explain_kwargs["rag_fusion_generator"] is generator
    assert explain_kwargs["rag_fusion_config"] is config.rag_fusion


async def test_explain_service_fanout_excludes_unusable_names_and_serves_the_rest() -> None:
    """S5: the pipeline's exclusions reach the outcome untouched."""
    excluded = (
        ExcludedCollection(name="wiki", reason="not_found"),
        ExcludedCollection(name="other", reason="embedding_model_mismatch"),
    )
    pipeline = _pipeline(result=_result(excluded_collections=list(excluded)))

    outcome = await _service(pipeline, cache=_cache()).explain(_fanout_command(), _CALLER)

    assert outcome.excluded_collections == excluded
    assert outcome.results


async def test_explain_service_fanout_with_every_name_excluded_but_one_known_is_an_empty_success() -> None:
    """S5: only the pipeline's every-name-unknown raise is ``not_found``; a model mismatch alone is an answer with no results."""
    excluded = (
        ExcludedCollection(name="docs", reason="embedding_model_mismatch"),
        ExcludedCollection(name="wiki", reason="not_found"),
    )
    pipeline = _pipeline(result=_result(top_results=[], excluded_collections=list(excluded)))

    outcome = await _service(pipeline, cache=_cache()).explain(_fanout_command(), _CALLER)

    assert outcome.results == ()
    assert outcome.excluded_collections == excluded


async def test_explain_service_fanout_all_names_unknown_is_not_found_with_nothing_echoed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """S6: the pipeline raises when every name is absent; the names stay out of the detail and the log."""
    raised = CollectionNotFoundError(list(_FANOUT))
    pipeline = _pipeline()
    pipeline.explain = AsyncMock(side_effect=raised)

    with caplog.at_level(logging.DEBUG, logger=_SERVICE_LOGGER):
        failure = await _failure(_service(pipeline, cache=_cache()), _fanout_command())

    assert failure.kind is ServiceErrorKind.NOT_FOUND
    assert failure.detail == COLLECTION_NOT_FOUND_DETAIL
    assert failure.__cause__ is raised
    assert [r for r in caplog.records if r.name == _SERVICE_LOGGER] == []


async def test_explain_service_fanout_timeout_is_the_timeout_kind() -> None:
    """S25."""
    raised = FanoutTimeoutError()
    pipeline = _pipeline()
    pipeline.explain = AsyncMock(side_effect=raised)

    failure = await _failure(_service(pipeline, cache=_cache(), config=_config(stage_timings=True)), _fanout_command())

    assert failure.kind is ServiceErrorKind.TIMEOUT
    assert failure.__cause__ is raised


@pytest.mark.parametrize(
    ("error", "kind", "message"),
    [
        pytest.param(_PIPELINE_ERROR, ServiceErrorKind.EXPLAIN_FAILED, "multi-collection explain failed", id="unexpected"),
        pytest.param(
            MetadataLookupError(_STORE_ERROR),
            ServiceErrorKind.METADATA_STORE_ERROR,
            "multi-collection explain: metadata lookup failed",
            id="metadata",
        ),
    ],
)
async def test_explain_service_fanout_failures_log_rests_lines_with_the_traceback(
    error: Exception, kind: ServiceErrorKind, message: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Q7: the fan-out lines of REST survive; the query and the collection names are never logged."""
    pipeline = _pipeline()
    pipeline.explain = AsyncMock(side_effect=error)

    with caplog.at_level(logging.DEBUG, logger=_SERVICE_LOGGER):
        failure = await _failure(_service(pipeline, cache=_cache()), _fanout_command())

    assert failure.kind is kind
    assert failure.__cause__ is error
    (record,) = [r for r in caplog.records if r.name == _SERVICE_LOGGER]
    assert record.getMessage() == message
    assert record.exc_info is not None
    assert _QUERY_TEXT not in caplog.text
    assert not any(name in caplog.text for name in _FANOUT)


async def test_explain_service_fanout_stage_failure_keeps_stage_and_type_only(caplog: pytest.LogCaptureFixture) -> None:
    pipeline = _pipeline()
    pipeline.explain = AsyncMock(side_effect=ExplainStageError("reranker", _STAGE_ORIGINAL))

    with caplog.at_level(logging.DEBUG, logger=_SERVICE_LOGGER):
        failure = await _failure(_service(pipeline, cache=_cache()), _fanout_command())

    assert failure.kind is ServiceErrorKind.EXPLAIN_STAGE_FAILED
    assert failure.detail == "reranker error: RuntimeError"
    assert failure.__cause__ is _STAGE_ORIGINAL
    (record,) = [r for r in caplog.records if r.name == _SERVICE_LOGGER]
    assert record.getMessage() == "explain stage reranker failed: fts index missing"


async def test_explain_service_fanout_hyde_failure_is_explain_failed_and_logged(caplog: pytest.LogCaptureFixture) -> None:
    """S21: a failing generator, not ``search failed``; the pipeline never runs."""
    pipeline = _pipeline()
    config = _config()
    config.hyde.enabled = True
    generator = stub_hyde_generator(side_effect=RuntimeError("provider down"))

    with caplog.at_level(logging.DEBUG, logger=_SERVICE_LOGGER):
        failure = await _failure(
            _service(pipeline, cache=_cache(), config=config, hyde_generator=generator), _fanout_command(hyde=True)
        )

    assert failure.kind is ServiceErrorKind.EXPLAIN_FAILED
    assert failure.detail == EXPLAIN_FAILED_DETAIL
    pipeline.explain.assert_not_called()
    (record,) = [r for r in caplog.records if r.name == _SERVICE_LOGGER]
    assert record.getMessage() == "multi-collection explain failed"


async def test_explain_service_fanout_without_a_cache_does_not_warn(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger=_SERVICE_LOGGER):
        await _service(cache=None).explain(_fanout_command(), _CALLER)

    assert [r for r in caplog.records if r.name == _SERVICE_LOGGER] == []


async def test_explain_service_fanout_returns_stage_timings_with_an_empty_collection_label(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """S30: present when enabled, logged once with the empty collection label."""
    with caplog.at_level(logging.INFO, logger=_SERVICE_LOGGER):
        outcome = await _service(cache=_cache(), config=_config(stage_timings=True)).explain(_fanout_command(), _CALLER)

    assert outcome.stage_timings_ms is not None
    (record,) = [r for r in caplog.records if getattr(r, "event_type", None) == "stage_timings"]
    assert record.collection == ""
    assert record.endpoint == "explain"
    assert record.stage_timings_ms == outcome.stage_timings_ms


async def test_explain_service_fanout_failed_run_logs_no_stage_timings(caplog: pytest.LogCaptureFixture) -> None:
    """Q29."""
    pipeline = _pipeline()
    pipeline.explain = AsyncMock(side_effect=_PIPELINE_ERROR)

    with caplog.at_level(logging.INFO, logger=_SERVICE_LOGGER):
        await _failure(_service(pipeline, cache=_cache(), config=_config(stage_timings=True)), _fanout_command())

    assert [r for r in caplog.records if getattr(r, "event_type", None) == "stage_timings"] == []


async def test_explain_service_fanout_does_not_swallow_cancelled_error() -> None:
    pipeline = _pipeline()
    pipeline.explain = AsyncMock(side_effect=asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        await _service(pipeline, cache=_cache()).explain(_fanout_command(), _CALLER)


_WIKI = "wiki"
_QUERY_VECTOR = [1.0, 0.0]
_ORTHOGONAL_CENTROID = [0.0, 1.0]
_ROUTING_THRESHOLD = 0.5
_NO_HYDE_VECTOR = object()  # HyDE requested, but the generator yields no vector


def _meta(name: str, *, model: str = _GLOBAL_MODEL, centroid: list[float] | None = None) -> CollectionMeta:
    return CollectionMeta(name=name, namespace=_NAMESPACE, active_embedding_model=model, centroid=centroid)


def _routed_pipeline(*metas: CollectionMeta, result: ExplainPipelineResult | None = None) -> MagicMock:
    pipeline = _pipeline(result=result)
    pipeline.global_embedder.embed_one = AsyncMock(return_value=list(_QUERY_VECTOR))
    pipeline.get_all_collections_meta = AsyncMock(return_value=list(metas))
    return pipeline


def _routed_command(**overrides: Any) -> ExplainCommand:
    fields: dict[str, Any] = {"query": _QUERY_TEXT, "collection": None, "collections": None}
    fields.update(overrides)
    return ExplainCommand(**fields)


def _routed_config(*, stage_timings: bool = False) -> SearchConfig:
    config = _config(stage_timings=stage_timings)
    config.routing_confidence_threshold = _ROUTING_THRESHOLD
    return config


async def test_explain_service_routed_returns_routing_with_chosen_threshold_and_nullable_centroids() -> None:
    """S2: the best-scored collection is explained; ``collection`` and ``embedding_model`` are the chosen collection's."""
    other_model = "other-model"
    pipeline = _routed_pipeline(
        _meta(_WIKI),
        _meta(_COLLECTION, model=_GLOBAL_MODEL, centroid=_ORTHOGONAL_CENTROID),
        _meta("best", model=other_model, centroid=list(_QUERY_VECTOR)),
    )
    chosen_embedder = _embedder()
    cache = _cache(chosen_embedder)
    config = _routed_config()
    # ``best`` is on another model, so the router leaves it unscored: only ``docs`` is scored (and below the threshold).

    outcome = await _service(pipeline, cache=cache, config=config).explain(_routed_command(), _CALLER)

    assert outcome.collection == _COLLECTION
    assert outcome.embedding_model == _GLOBAL_MODEL
    assert outcome.routing == RoutingRecord(
        invoked=True,
        chosen_collection=_COLLECTION,
        confidence_threshold=_ROUTING_THRESHOLD,
        chosen_below_threshold=True,
        candidates=(
            RoutingCandidate(_COLLECTION, 0.0),
            RoutingCandidate("best", None),
            RoutingCandidate(_WIKI, None),
        ),
    )
    cache.get_or_load.assert_awaited_once_with(_GLOBAL_MODEL)
    pipeline.get_collection_meta.assert_not_called()
    pipeline.get_all_collections_meta.assert_awaited_once_with(namespace=_NAMESPACE)
    pipeline.global_embedder.embed_one.assert_awaited_once_with(_QUERY_TEXT)
    (call,) = pipeline.explain.await_args_list
    assert call.args == (_QUERY_TEXT, _COLLECTION)
    assert call.kwargs["namespace"] == _NAMESPACE
    assert call.kwargs["embedder"] is chosen_embedder


async def test_explain_service_routed_a_collection_above_the_threshold_is_not_below_it() -> None:
    pipeline = _routed_pipeline(_meta(_COLLECTION, centroid=list(_QUERY_VECTOR)), _meta(_WIKI, centroid=_ORTHOGONAL_CENTROID))

    outcome = await _service(pipeline, cache=_cache(), config=_routed_config()).explain(_routed_command(), _CALLER)

    assert outcome.routing is not None
    assert outcome.routing.chosen_below_threshold is False
    assert [c.collection for c in outcome.routing.candidates] == [_COLLECTION, _WIKI]


async def test_explain_service_routed_an_unscored_chosen_collection_is_below_the_threshold() -> None:
    pipeline = _routed_pipeline(_meta(_COLLECTION))

    outcome = await _service(pipeline, cache=_cache(), config=_routed_config()).explain(_routed_command(), _CALLER)

    assert outcome.routing is not None
    assert outcome.routing.chosen_below_threshold is True
    assert outcome.routing.candidates == (RoutingCandidate(_COLLECTION, None),)


async def test_explain_service_routed_embedding_model_is_the_chosen_collections_not_the_configured_one() -> None:
    pipeline = _routed_pipeline(_meta(_COLLECTION, model=_COLLECTION_MODEL))
    cache = _cache()

    outcome = await _service(pipeline, cache=cache, config=_routed_config()).explain(_routed_command(), _CALLER)

    assert outcome.embedding_model == _COLLECTION_MODEL
    cache.get_or_load.assert_awaited_once_with(_COLLECTION_MODEL)


async def test_explain_service_routing_failure_and_empty_namespace_are_their_kinds() -> None:
    """S8, S10: an empty namespace is ``no_collections_available``; a routing failure is ``routing_unavailable``."""
    empty = _routed_pipeline()
    error = await _failure(_service(empty, cache=_cache(), config=_routed_config()), _routed_command())
    assert error.kind is ServiceErrorKind.NO_COLLECTIONS_AVAILABLE
    assert error.detail == NO_COLLECTIONS_AVAILABLE_DETAIL

    embed_broken = _routed_pipeline(_meta(_COLLECTION))
    embed_broken.global_embedder.embed_one = AsyncMock(side_effect=_PIPELINE_ERROR)
    error = await _failure(_service(embed_broken, cache=_cache(), config=_routed_config()), _routed_command())
    assert error.kind is ServiceErrorKind.ROUTING_UNAVAILABLE
    assert error.detail == ROUTING_UNAVAILABLE_DETAIL
    assert _EXCEPTION_TEXT not in error.detail

    rank_broken = _routed_pipeline(_meta(_COLLECTION))
    with patch.object(explain_service_module.MultiCollectionRouter, "rank_with_scores", side_effect=_PIPELINE_ERROR):
        error = await _failure(_service(rank_broken, cache=_cache(), config=_routed_config()), _routed_command())
    assert error.kind is ServiceErrorKind.ROUTING_UNAVAILABLE


async def test_explain_service_routed_namespace_listing_failure_is_the_metadata_store_error() -> None:
    pipeline = _routed_pipeline(_meta(_COLLECTION))
    pipeline.get_all_collections_meta = AsyncMock(side_effect=_STORE_ERROR)

    error = await _failure(_service(pipeline, cache=_cache(), config=_routed_config()), _routed_command())

    assert error.kind is ServiceErrorKind.METADATA_STORE_ERROR
    assert _EXCEPTION_TEXT not in error.detail


async def test_explain_service_routed_embedder_and_pipeline_failures_keep_the_pinned_kinds() -> None:
    cache = _cache()
    cache.get_or_load = AsyncMock(side_effect=_LOAD_ERROR)
    error = await _failure(
        _service(_routed_pipeline(_meta(_COLLECTION)), cache=cache, config=_routed_config()), _routed_command()
    )
    assert error.kind is ServiceErrorKind.EMBEDDER_LOAD_FAILED

    pipeline = _routed_pipeline(_meta(_COLLECTION))
    pipeline.explain = AsyncMock(side_effect=_PIPELINE_ERROR)
    error = await _failure(_service(pipeline, cache=_cache(), config=_routed_config()), _routed_command())
    assert error.kind is ServiceErrorKind.EXPLAIN_FAILED


async def test_explain_service_routed_failures_are_logged_with_rests_lines(caplog: pytest.LogCaptureFixture) -> None:
    broken = _routed_pipeline(_meta(_COLLECTION))
    broken.global_embedder.embed_one = AsyncMock(side_effect=_PIPELINE_ERROR)
    with caplog.at_level(logging.INFO, logger=_SERVICE_LOGGER):
        await _failure(_service(broken, cache=_cache(), config=_routed_config()), _routed_command())
        listing = _routed_pipeline(_meta(_COLLECTION))
        listing.get_all_collections_meta = AsyncMock(side_effect=_STORE_ERROR)
        await _failure(_service(listing, cache=_cache(), config=_routed_config()), _routed_command())
        failing = _routed_pipeline(_meta(_COLLECTION))
        failing.explain = AsyncMock(side_effect=_PIPELINE_ERROR)
        await _failure(_service(failing, cache=_cache(), config=_routed_config()), _routed_command())
        await _failure(_service(_routed_pipeline(), cache=_cache(), config=_routed_config()), _routed_command())

    messages = [(r.levelno, r.getMessage(), r.exc_info is not None) for r in caplog.records]
    assert messages == [
        (logging.ERROR, "explain: routing failed: RuntimeError", True),
        (logging.ERROR, "explain: meta lookup failed: RuntimeError", True),
        (logging.ERROR, f"explain failed for {_COLLECTION!r}", True),
    ]
    assert _QUERY_TEXT not in caplog.text


async def test_explain_service_routed_embedder_failures_log_the_chosen_collection(
    caplog: pytest.LogCaptureFixture,
) -> None:
    load_broken = _cache()
    load_broken.get_or_load = AsyncMock(side_effect=_LOAD_ERROR)
    not_ready = _cache()
    not_ready.get_or_load = AsyncMock(side_effect=EmbedderNotReadyError("still building"))
    with caplog.at_level(logging.INFO, logger=_SERVICE_LOGGER):
        for cache in (load_broken, not_ready):
            await _failure(
                _service(_routed_pipeline(_meta(_COLLECTION)), cache=cache, config=_routed_config()), _routed_command()
            )

    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (logging.ERROR, f"explain: embedder load failed for {_COLLECTION!r}: OSError"),
        (logging.WARNING, "explain: embedder not ready — still building"),
    ]


async def test_explain_service_routed_returns_stage_timings_labelled_with_the_chosen_collection(
    caplog: pytest.LogCaptureFixture,
) -> None:
    pipeline = _routed_pipeline(_meta(_COLLECTION))

    with caplog.at_level(logging.INFO, logger=_SERVICE_LOGGER):
        outcome = await _service(pipeline, cache=_cache(), config=_routed_config(stage_timings=True)).explain(
            _routed_command(), _CALLER
        )

    assert outcome.stage_timings_ms is not None
    assert "route" in outcome.stage_timings_ms  # routing runs inside the timing envelope
    (record,) = [r for r in caplog.records if getattr(r, "event_type", None) == "stage_timings"]
    assert record.collection == _COLLECTION


async def test_explain_service_routed_failed_run_logs_no_stage_timings(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger=_SERVICE_LOGGER):
        await _failure(
            _service(_routed_pipeline(), cache=_cache(), config=_routed_config(stage_timings=True)), _routed_command()
        )

    assert [r for r in caplog.records if getattr(r, "event_type", None) == "stage_timings"] == []


async def test_explain_service_routed_does_not_swallow_cancelled_error() -> None:
    pipeline = _routed_pipeline(_meta(_COLLECTION))
    pipeline.global_embedder.embed_one = AsyncMock(side_effect=asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        await _service(pipeline, cache=_cache(), config=_routed_config()).explain(_routed_command(), _CALLER)


@pytest.mark.parametrize(
    ("hyde_vector", "graph_mode", "chosen_model", "reused"),
    [
        (None, None, _GLOBAL_MODEL, True),
        (_NO_HYDE_VECTOR, None, _GLOBAL_MODEL, True),
        (_HYDE_VECTOR, None, _GLOBAL_MODEL, False),
        (None, "local", _GLOBAL_MODEL, False),
        (None, None, _COLLECTION_MODEL, False),
    ],
    ids=["all-three-hold", "hyde-requested-but-gave-none", "hyde-gave-a-vector", "graph-mode-set", "model-differs"],
)
async def test_explain_service_embeds_once_only_under_the_three_reuse_conditions(
    hyde_vector: list[float] | None | object, graph_mode: str | None, chosen_model: str, reused: bool
) -> None:
    """S52: the routing vector is the pipeline's ``query_vector`` only when HyDE gave none, no graph mode and the same model."""
    pipeline = _routed_pipeline(_meta(_COLLECTION, model=chosen_model))
    config = _routed_config()
    generators: dict[str, Any] = {}
    command = _routed_command(graph_mode=graph_mode)
    if hyde_vector is not None:
        config.hyde.enabled = True
        generated = None if hyde_vector is _NO_HYDE_VECTOR else hyde_vector
        generators["hyde_generator"] = stub_hyde_generator(return_value=generated)
        command = _routed_command(hyde=True)
    if graph_mode is not None:
        config.graph.enabled = True

    await _service(pipeline, cache=_cache(), config=config, **generators).explain(command, _CALLER)

    pipeline.global_embedder.embed_one.assert_awaited_once_with(_QUERY_TEXT)
    (call,) = pipeline.explain.await_args_list
    expected = _QUERY_VECTOR if reused else hyde_vector
    assert call.kwargs["query_vector"] == expected
