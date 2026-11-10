"""The steps ``SearchService`` and ``ExplainService`` share (``services/service_steps.py``).

Each step takes what differs between the two services as an argument: the fallback failure kind, the kind HyDE failures
raise, the failure log texts and ``event_type``, the logger, and whether the stage timings are logged on a failure.
"""
from __future__ import annotations

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from archon_search._diagnostics import ScoredSearchCandidate, SearchScoreBreakdown
from archon_search._types import SearchResult
from archon_search.config import SearchConfig
from archon_search.embedder_cache import EmbedderNotReadyError
from archon_search.observability import StageRecorder, _stage_recorder, correlation_id
from archon_search.pipeline import (
    CollectionNotFoundError,
    FanoutTimeoutError,
    GraphCommunitiesNotBuiltError,
    MetadataLookupError,
)
from archon_search.services import service_steps
from archon_search.services.request_hyde import (
    HYDE_EXPANSION_FAILED_WARNING,
    RequestHyDE,
)
from archon_search.services.search_budget import SearchBudgetExceeded
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.services.service_steps import (
    AclGate,
    FailureLogLine,
    build_acl_gate,
    cause_text,
    cause_type_name,
    elapsed_ms,
    enqueue,
    log_failure,
    log_stage_timings,
    lookup_collection,
    map_failures,
    report_failure,
    resolve_hyde,
    run_with_stage_timings,
)
from archon_search.telemetry.entry import EndpointKind, TelemetryEntry
from tests._hyde_stubs import stub_hyde_generator

_LOGGER_NAME = "tests.services.test_service_steps"
_LOG = logging.getLogger(_LOGGER_NAME)
_COLLECTION = "docs"
_NAMESPACE = "tenant-a"
_QUERY = "the-secret-query"
_TIMEOUT_SECONDS = 7.5
_LATENCY_MS = 12.5
_EVENT_TYPE = "explain_pipeline_failure"


async def _raising[T](exc: BaseException) -> T:
    raise exc


async def _returning[T](value: T) -> T:
    return value


def _breakdown() -> SearchScoreBreakdown:
    return SearchScoreBreakdown(
        vector_rank=1,
        vector_score=0.74,
        vector_score_kind="distance",
        fts_rank=3,
        fts_score=4.2,
        fts_score_kind="bm25",
        rrf_score=0.03,
        reranker_score=None,
    )


def _hit(**overrides: object) -> SearchResult:
    fields: dict[str, object] = {
        "doc_id": "a" * 64,
        "chunk_id": "a" * 64 + "-000001",
        "text": "t",
        "score": 0.5,
        "source_path": "/doc.md",
    }
    return SearchResult(**{**fields, **overrides})


def _candidate(**overrides: object) -> ScoredSearchCandidate:
    fields: dict[str, object] = {
        "doc_id": "d",
        "chunk_id": "d-000000",
        "text": "t",
        "source_path": "/d.md",
        "score_breakdown": _breakdown(),
        "collection": _COLLECTION,
    }
    return ScoredSearchCandidate(**{**fields, **overrides})


# --- the ACL gate --------------------------------------------------------------------------------------------------


def test_acl_gate_is_built_from_a_search_hit() -> None:
    hit = _hit(acl=["alice"], acl_source="sidecar", acl_sidecar_path="a.acl", acl_warning=["w"])

    gate = build_acl_gate(hit)

    assert gate == AclGate(allowed_principals=["alice"], source="sidecar", sidecar_path="a.acl", warnings=["w"])


def test_acl_gate_is_built_from_a_scored_candidate() -> None:
    candidate = _candidate(acl=["bob"], acl_source="frontmatter", acl_sidecar_path=None, acl_warning=["unusable"])

    gate = build_acl_gate(candidate)

    assert gate == AclGate(allowed_principals=["bob"], source="frontmatter", sidecar_path=None, warnings=["unusable"])


@pytest.mark.parametrize("carrier", [_hit, _candidate], ids=["search_hit", "scored_candidate"])
def test_acl_gate_keeps_open_to_all_distinct_from_deny_all_and_drops_an_unknown_source(carrier) -> None:
    open_to_all = build_acl_gate(carrier(acl=None, acl_source="legacy_value"))
    deny_all = build_acl_gate(carrier(acl=[]))

    assert open_to_all.allowed_principals is None
    assert open_to_all.source is None
    assert deny_all.allowed_principals == []


# --- elapsed time --------------------------------------------------------------------------------------------------


def test_elapsed_ms_is_milliseconds_since_a_monotonic_start() -> None:
    with patch.object(service_steps.time, "monotonic", return_value=12.0):
        assert elapsed_ms(10.0) == pytest.approx(2000.0)


# --- collection lookup ---------------------------------------------------------------------------------------------


async def test_lookup_returns_the_meta_of_a_known_collection() -> None:
    meta = MagicMock()
    pipeline = MagicMock(get_collection_meta=AsyncMock(return_value=meta))

    assert await lookup_collection(pipeline, _COLLECTION, _NAMESPACE) is meta
    pipeline.get_collection_meta.assert_awaited_once_with(_COLLECTION, namespace=_NAMESPACE)


async def test_lookup_of_an_invalid_name_is_not_found_with_no_store_call() -> None:
    pipeline = MagicMock(get_collection_meta=AsyncMock())

    with pytest.raises(ServiceError) as raised:
        await lookup_collection(pipeline, "bad name!", _NAMESPACE)

    assert raised.value.kind is ServiceErrorKind.NOT_FOUND
    pipeline.get_collection_meta.assert_not_called()


async def test_lookup_of_an_unknown_collection_is_not_found() -> None:
    pipeline = MagicMock(get_collection_meta=AsyncMock(return_value=None))

    with pytest.raises(ServiceError) as raised:
        await lookup_collection(pipeline, _COLLECTION, _NAMESPACE)

    assert raised.value.kind is ServiceErrorKind.NOT_FOUND


async def test_lookup_store_failure_is_a_metadata_store_error_carrying_its_cause() -> None:
    boom = RuntimeError("lance down")
    pipeline = MagicMock(get_collection_meta=AsyncMock(side_effect=boom))

    with pytest.raises(ServiceError) as raised:
        await lookup_collection(pipeline, _COLLECTION, _NAMESPACE)

    assert raised.value.kind is ServiceErrorKind.METADATA_STORE_ERROR
    assert raised.value.__cause__ is boom


# --- failure mapping -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("failure", "kind"),
    [
        (EmbedderNotReadyError("loading"), ServiceErrorKind.EMBEDDER_NOT_READY),
        (SearchBudgetExceeded(), ServiceErrorKind.TIMEOUT),
        (FanoutTimeoutError("slow"), ServiceErrorKind.TIMEOUT),
        (CollectionNotFoundError(["gone"]), ServiceErrorKind.NOT_FOUND),
        (MetadataLookupError(RuntimeError("store")), ServiceErrorKind.METADATA_STORE_ERROR),
    ],
)
async def test_map_failures_maps_the_known_exceptions_whatever_the_fallback(
    failure: Exception, kind: ServiceErrorKind
) -> None:
    with pytest.raises(ServiceError) as raised:
        await map_failures(_raising(failure), fallback=ServiceErrorKind.EXPLAIN_FAILED)

    assert raised.value.kind is kind
    assert raised.value.__cause__ is failure


async def test_map_failures_renders_communities_not_built_from_the_typed_collection() -> None:
    failure = GraphCommunitiesNotBuiltError(_COLLECTION)

    with pytest.raises(ServiceError) as raised:
        await map_failures(_raising(failure), fallback=ServiceErrorKind.INTERNAL)

    assert raised.value.kind is ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT
    assert raised.value.detail == str(failure)


async def test_map_failures_uses_the_callers_fallback_kind() -> None:
    unexpected = RuntimeError("boom")

    with pytest.raises(ServiceError) as search_default:
        await map_failures(_raising(unexpected), fallback=ServiceErrorKind.INTERNAL)
    with pytest.raises(ServiceError) as explain:
        await map_failures(_raising(unexpected), fallback=ServiceErrorKind.EXPLAIN_FAILED)

    assert search_default.value.kind is ServiceErrorKind.INTERNAL
    assert explain.value.kind is ServiceErrorKind.EXPLAIN_FAILED
    assert explain.value.__cause__ is unexpected


async def test_map_failures_passes_a_service_error_through_and_returns_a_result() -> None:
    already = ServiceError(ServiceErrorKind.NOT_FOUND)

    with pytest.raises(ServiceError) as raised:
        await map_failures(_raising(already), fallback=ServiceErrorKind.EXPLAIN_FAILED)

    assert raised.value is already
    assert await map_failures(_returning("fine"), fallback=ServiceErrorKind.INTERNAL) == "fine"


# --- HyDE resolution -----------------------------------------------------------------------------------------------


def _hyde_config() -> SearchConfig:
    config = SearchConfig()
    config.hyde.enabled = True
    return config


def _embedder() -> MagicMock:
    embedder = MagicMock()
    embedder.embed_one = AsyncMock(return_value=[0.1, 0.2])
    return embedder


async def _resolve(generator: MagicMock, **overrides: object):
    arguments: dict[str, object] = {
        "hyde": True,
        "rag_fusion": False,
        "graph_mode": None,
        "fts_only": False,
        "config": _hyde_config(),
        "generator": generator,
        "timeout": _TIMEOUT_SECONDS,
        "failure_kind": ServiceErrorKind.HYDE_FAILED,
    }
    return await resolve_hyde(_QUERY, _embedder(), **{**arguments, **overrides})


async def test_resolve_hyde_returns_the_outcome_of_a_working_generator() -> None:
    outcome = await _resolve(stub_hyde_generator(return_value="hypothesis"))

    assert outcome.applied is True


async def test_resolve_hyde_raises_the_callers_failure_kind_and_reads_the_timeout_at_call_time() -> None:
    generator = stub_hyde_generator(side_effect=RuntimeError("llm down"))
    real_for_request = RequestHyDE.for_request

    with pytest.raises(ServiceError) as default_kind:
        await _resolve(generator, failure_kind=ServiceErrorKind.HYDE_FAILED)
    with (
        patch.object(RequestHyDE, "for_request", side_effect=real_for_request) as spy,
        pytest.raises(ServiceError) as explain_kind,
    ):
        await _resolve(generator, failure_kind=ServiceErrorKind.EXPLAIN_FAILED)

    assert default_kind.value.kind is ServiceErrorKind.HYDE_FAILED
    assert explain_kind.value.kind is ServiceErrorKind.EXPLAIN_FAILED
    assert isinstance(explain_kind.value.__cause__, RuntimeError)
    assert spy.call_args.kwargs["timeout"] == _TIMEOUT_SECONDS


async def test_resolve_hyde_leaves_embedder_not_ready_for_the_callers_mapping() -> None:
    generator = stub_hyde_generator(side_effect=EmbedderNotReadyError("wedged"))

    with pytest.raises(EmbedderNotReadyError):
        await _resolve(generator, failure_kind=ServiceErrorKind.EXPLAIN_FAILED)


async def test_resolve_hyde_skips_generation_for_an_fts_only_request() -> None:
    generator = stub_hyde_generator(return_value="h")

    outcome = await _resolve(generator, fts_only=True)

    generator.generate.assert_not_called()
    assert outcome.applied is False
    assert outcome.expansion_warning == HYDE_EXPANSION_FAILED_WARNING


async def test_resolve_hyde_is_a_no_op_when_the_request_did_not_ask_for_it() -> None:
    generator = stub_hyde_generator(return_value="h")

    outcome = await _resolve(generator, hyde=False)

    generator.generate.assert_not_called()
    assert (outcome.applied, outcome.expansion_warning) == (False, None)


async def test_resolve_hyde_uses_the_requests_rag_fusion_flag_and_the_configs_switch() -> None:
    config = _hyde_config()
    config.rag_fusion.enabled = True
    real_for_request = RequestHyDE.for_request

    with patch.object(RequestHyDE, "for_request", side_effect=real_for_request) as spy:
        await _resolve(stub_hyde_generator(return_value="h"), config=config, rag_fusion=True, graph_mode="local")

    kwargs = spy.call_args.kwargs
    assert kwargs["rag_fusion"] is True
    assert kwargs["rag_fusion_enabled"] is True
    assert kwargs["graph_mode"] == "local"
    assert kwargs["config"] is config.hyde


# --- failure logging -----------------------------------------------------------------------------------------------


def _stage_and_original(error: ServiceError) -> tuple[object, ...]:
    """What a caller with a typed cause supplies: the stage the detail names and the original exception's text."""
    return (error.detail.split(" ", maxsplit=1)[0], error.__cause__)


def _lines() -> dict[ServiceErrorKind, FailureLogLine]:
    return {
        ServiceErrorKind.EXPLAIN_FAILED: FailureLogLine(
            logging.ERROR,
            "explain failed for %r: %s",
            args=(_COLLECTION,),
            args_from_error=cause_type_name,
            event_type=_EVENT_TYPE,
            with_traceback=True,
        ),
        ServiceErrorKind.TIMEOUT: FailureLogLine(
            logging.ERROR,
            "multi-collection explain timed out",
            event_type="explain_timeout",
            extra={"collections": ["a", "b"]},
        ),
        ServiceErrorKind.EMBEDDER_NOT_READY: FailureLogLine(
            logging.WARNING, "explain: embedder not ready — %s", args_from_error=cause_text
        ),
        ServiceErrorKind.EXPLAIN_STAGE_FAILED: FailureLogLine(
            logging.WARNING, "explain stage %s failed: %s", args_from_error=_stage_and_original, with_traceback=True
        ),
    }


def _error(kind: ServiceErrorKind, cause: BaseException | None = None) -> ServiceError:
    error = ServiceError(kind)
    error.__cause__ = cause
    return error


def test_log_failure_uses_the_callers_event_text_and_event_type(caplog: pytest.LogCaptureFixture) -> None:
    boom = RuntimeError("secret detail")

    with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
        log_failure(_LOG, _error(ServiceErrorKind.EXPLAIN_FAILED, boom), _lines())

    (record,) = caplog.records
    assert record.name == _LOGGER_NAME
    assert record.levelno == logging.ERROR
    assert record.getMessage() == f"explain failed for {_COLLECTION!r}: RuntimeError"
    assert record.event_type == _EVENT_TYPE
    assert record.exc_info is not None
    assert record.exc_info[1] is boom
    assert "secret detail" not in record.getMessage()


def test_log_failure_adds_the_lines_extra_fields_after_the_event_type(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
        log_failure(_LOG, _error(ServiceErrorKind.TIMEOUT, SearchBudgetExceeded()), _lines())

    (record,) = caplog.records
    assert record.getMessage() == "multi-collection explain timed out"
    assert record.event_type == "explain_timeout"
    assert record.collections == ["a", "b"]
    assert record.exc_info is None


def test_log_failure_formats_the_cause_text_and_logs_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
        log_failure(_LOG, _error(ServiceErrorKind.EMBEDDER_NOT_READY, EmbedderNotReadyError("still loading")), _lines())

    (record,) = caplog.records
    assert record.levelno == logging.WARNING
    assert record.getMessage() == "explain: embedder not ready — still loading"
    assert not hasattr(record, "event_type")


def test_log_failure_logs_nothing_for_a_kind_without_a_line(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger=_LOGGER_NAME):
        log_failure(_LOG, _error(ServiceErrorKind.NOT_FOUND), _lines())

    assert caplog.records == []


def test_log_failure_lets_the_caller_supply_arguments_derived_from_a_typed_cause(
    caplog: pytest.LogCaptureFixture,
) -> None:
    original = ValueError("fts index missing")
    error = ServiceError(ServiceErrorKind.EXPLAIN_STAGE_FAILED, "fts error: ValueError")
    error.__cause__ = original

    with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
        log_failure(_LOG, error, _lines())

    (record,) = caplog.records
    assert record.getMessage() == "explain stage fts failed: fts index missing"
    assert record.exc_info is not None
    assert record.exc_info[1] is original


def test_cause_helpers_name_the_cause_type_or_hand_over_the_cause() -> None:
    error = _error(ServiceErrorKind.EXPLAIN_FAILED, KeyError("x"))

    assert cause_type_name(error) == ("KeyError",)
    assert cause_text(error) == (error.__cause__,)


# --- failure report (log + telemetry) ------------------------------------------------------------------------------


def test_report_failure_logs_and_enqueues_the_error_entry_of_a_recorded_kind(
    caplog: pytest.LogCaptureFixture,
) -> None:
    writer = MagicMock()
    error = _error(ServiceErrorKind.TIMEOUT, SearchBudgetExceeded())
    token = correlation_id.set("cid-7")

    try:
        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            report_failure(_LOG, writer, EndpointKind.explain, error, _lines(), _LATENCY_MS)
    finally:
        correlation_id.reset(token)

    (record,) = caplog.records
    assert record.getMessage() == "multi-collection explain timed out"
    ((entry,),) = (call.args for call in writer.enqueue.call_args_list)
    assert isinstance(entry, TelemetryEntry)
    assert entry.endpoint == "explain"
    assert entry.latency_ms == _LATENCY_MS
    assert entry.status == error.telemetry.status
    assert entry.error_kind == error.telemetry.error_kind
    assert entry.correlation_id == "cid-7"


def test_report_failure_enqueues_nothing_for_an_unrecorded_kind() -> None:
    writer = MagicMock()

    report_failure(_LOG, writer, EndpointKind.explain, _error(ServiceErrorKind.NOT_FOUND), _lines(), _LATENCY_MS)

    writer.enqueue.assert_not_called()


# --- telemetry enqueue ---------------------------------------------------------------------------------------------


def test_enqueue_without_a_writer_builds_nothing() -> None:
    build = MagicMock()

    enqueue(_LOG, None, build)

    build.assert_not_called()


def test_enqueue_swallows_a_writer_failure_and_logs_only_its_type(caplog: pytest.LogCaptureFixture) -> None:
    writer = MagicMock(enqueue=MagicMock(side_effect=OSError("disk path /secret")))

    with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
        enqueue(_LOG, writer, MagicMock())

    (record,) = caplog.records
    assert record.getMessage() == "telemetry enqueue failed: OSError"


# --- stage timings -------------------------------------------------------------------------------------------------


def test_stage_timing_helper_returns_the_recorded_timings(caplog: pytest.LogCaptureFixture) -> None:
    recorder = StageRecorder()
    started = 0.0

    with caplog.at_level(logging.INFO, logger=_LOGGER_NAME):
        timings = log_stage_timings(_LOG, recorder, started, EndpointKind.explain, _COLLECTION)

    assert timings is not None
    assert "total" in timings
    (record,) = caplog.records
    assert record.event_type == "stage_timings"
    assert record.endpoint == "explain"
    assert record.collection == _COLLECTION
    assert record.stage_timings_ms == timings


def test_stage_timing_helper_without_a_recorder_returns_none_and_logs_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO, logger=_LOGGER_NAME):
        assert log_stage_timings(_LOG, None, 0.0, EndpointKind.explain, _COLLECTION) is None

    assert caplog.records == []


async def test_stage_timing_wrapper_returns_the_result_with_the_recorded_timings(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO, logger=_LOGGER_NAME):
        timed = await run_with_stage_timings(
            _LOG,
            enabled=True,
            endpoint=EndpointKind.explain,
            collection=_COLLECTION,
            run=_returning("answer"),
            log_on_failure=False,
        )

    assert timed.result == "answer"
    assert timed.stage_timings_ms is not None
    assert "total" in timed.stage_timings_ms
    (record,) = caplog.records
    assert record.collection == _COLLECTION


async def test_stage_timing_wrapper_with_the_feature_off_runs_unrecorded(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger=_LOGGER_NAME):
        timed = await run_with_stage_timings(
            _LOG,
            enabled=False,
            endpoint=EndpointKind.explain,
            collection=_COLLECTION,
            run=_returning("answer"),
            log_on_failure=True,
        )

    assert timed.result == "answer"
    assert timed.stage_timings_ms is None
    assert caplog.records == []


@pytest.mark.parametrize(("log_on_failure", "expected_records"), [(True, 1), (False, 0)])
async def test_stage_timing_wrapper_logs_a_failure_only_when_asked_and_reraises(
    caplog: pytest.LogCaptureFixture, log_on_failure: bool, expected_records: int
) -> None:
    boom = RuntimeError("stage")

    with caplog.at_level(logging.INFO, logger=_LOGGER_NAME), pytest.raises(RuntimeError) as raised:
        await run_with_stage_timings(
            _LOG,
            enabled=True,
            endpoint=EndpointKind.search,
            collection=_COLLECTION,
            run=_raising(boom),
            log_on_failure=log_on_failure,
        )

    assert raised.value is boom
    assert len(caplog.records) == expected_records


@pytest.mark.parametrize("fails", [False, True], ids=["success", "failed_run"])
async def test_stage_timing_wrapper_logs_a_null_label_on_success_and_on_a_failed_run(
    caplog: pytest.LogCaptureFixture, fails: bool
) -> None:
    run = _raising(RuntimeError("stage")) if fails else _returning("answer")

    with caplog.at_level(logging.INFO, logger=_LOGGER_NAME):
        if fails:
            with pytest.raises(RuntimeError):
                await run_with_stage_timings(
                    _LOG, enabled=True, endpoint=EndpointKind.route, collection=None, run=run, log_on_failure=True
                )
        else:
            timed = await run_with_stage_timings(
                _LOG, enabled=True, endpoint=EndpointKind.route, collection=None, run=run, log_on_failure=True
            )
            assert timed.stage_timings_ms is not None

    (record,) = caplog.records
    assert record.collection is None
    assert record.endpoint == "route"
    assert "total" in record.stage_timings_ms


async def test_stage_timing_wrapper_names_the_collection_from_the_result_when_given_a_callable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO, logger=_LOGGER_NAME):
        timed = await run_with_stage_timings(
            _LOG,
            enabled=True,
            endpoint=EndpointKind.explain,
            collection=lambda chosen: chosen,
            run=_returning("routed-to"),
            log_on_failure=False,
        )

    assert timed.result == "routed-to"
    (record,) = caplog.records
    assert record.collection == "routed-to"


async def test_stage_timing_wrapper_refuses_a_result_derived_label_with_failure_logging() -> None:
    run = _returning("routed-to")

    with pytest.raises(ValueError, match="log_on_failure=False"):
        await run_with_stage_timings(
            _LOG,
            enabled=True,
            endpoint=EndpointKind.explain,
            collection=lambda chosen: chosen,
            run=run,
            log_on_failure=True,
        )

    run.close()


async def test_stage_timing_wrapper_binds_the_recorder_only_while_the_run_is_in_flight() -> None:
    seen: list[object] = []

    async def run() -> None:
        seen.append(_stage_recorder.get())

    before = _stage_recorder.get()
    await run_with_stage_timings(
        _LOG, enabled=True, endpoint=EndpointKind.explain, collection=_COLLECTION, run=run(), log_on_failure=True
    )

    assert isinstance(seen[0], StageRecorder)
    assert _stage_recorder.get() is before


async def test_stage_timing_wrapper_does_not_swallow_or_log_a_cancellation(caplog: pytest.LogCaptureFixture) -> None:
    before = _stage_recorder.get()

    with caplog.at_level(logging.INFO, logger=_LOGGER_NAME), pytest.raises(asyncio.CancelledError):
        await run_with_stage_timings(
            _LOG,
            enabled=True,
            endpoint=EndpointKind.explain,
            collection=_COLLECTION,
            run=_raising(asyncio.CancelledError()),
            log_on_failure=True,
        )

    assert caplog.records == []
    assert _stage_recorder.get() is before
