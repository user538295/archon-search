"""``ExplainService`` telemetry (unit): one entry per outcome under the label ``explain``, the status of each failure kind,
no query anywhere, and a writer failure that never aborts the response."""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from archon_search.embedder_cache import EmbedderNotReadyError
from archon_search.observability import correlation_id
from archon_search.pipeline import (
    CollectionNotFoundError,
    ExplainStageError,
    FanoutTimeoutError,
    GraphCommunitiesNotBuiltError,
    MetadataLookupError,
)
from archon_search.services.explain_command import ExplainCommand
from archon_search.services.explain_service import ExplainService
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.telemetry.entry import TelemetryEntry
from archon_search.telemetry.writer import TelemetryWriter
from tests.services.test_explain_service import (
    _CALLER,
    _COLLECTION,
    _EXCEPTION_TEXT,
    _LOAD_ERROR,
    _PIPELINE_ERROR,
    _QUERY_TEXT,
    _STORE_ERROR,
    _WIKI,
    _cache,
    _candidate,
    _command,
    _config,
    _failure,
    _fanout_command,
    _meta,
    _pipeline,
    _result,
    _routed_command,
    _routed_config,
    _routed_pipeline,
)

_SERVICE_LOGGER = "archon_search.services.explain_service"
_LABEL = "explain"
_RAG_FUSION_QUERIES = 3
_CORRELATION_ID = "corr-1"
_DELAY_SECONDS = 0.05
_TIMER_TOLERANCE = 0.8
_MILLISECONDS_PER_SECOND = 1000.0


def _writer() -> MagicMock:
    return MagicMock()


def _service(pipeline: MagicMock | None = None, *, writer: Any, cache: MagicMock | None = None, config: Any = None) -> ExplainService:
    return ExplainService(
        pipeline if pipeline is not None else _pipeline(),
        config if config is not None else _config(),
        embedder_cache=cache if cache is not None else _cache(),
        telemetry_writer=writer,
    )


def _entries(writer: MagicMock) -> list[TelemetryEntry]:
    return [call.args[0] for call in writer.enqueue.call_args_list]


_TWO_HITS = _result(top_results=[_candidate("d1"), _candidate("d2")])


@pytest.mark.parametrize("stage_timings", [False, True])
@pytest.mark.parametrize(
    ("make", "collection"),
    [
        pytest.param(lambda: (_command(), _pipeline(result=_TWO_HITS), _config), _COLLECTION, id="single"),
        pytest.param(lambda: (_fanout_command(), _pipeline(result=_TWO_HITS), _config), "", id="fanout"),
        pytest.param(
            lambda: (_routed_command(), _routed_pipeline(_meta(_WIKI), result=_TWO_HITS), _routed_config), _WIKI, id="routed"
        ),
    ],
)
async def test_explain_service_records_one_entry_per_success_with_label_explain_and_no_query(
    make: Any, collection: str, stage_timings: bool
) -> None:
    """S28: single, routed and fan-out; ``collection`` is empty for a fan-out; the stage timings do not add an entry."""
    command, pipeline, make_config = make()
    writer = _writer()

    await _service(pipeline, writer=writer, config=make_config(stage_timings=stage_timings)).explain(command, _CALLER)

    (entry,) = _entries(writer)
    assert entry.endpoint == _LABEL
    assert entry.status == "ok"
    assert entry.collection == collection
    assert entry.result_count == len(_TWO_HITS.top_results)
    assert entry.result_doc_ids is None
    assert _QUERY_TEXT not in entry.model_dump_json()


async def test_explain_service_success_entry_carries_the_rag_fusion_outcome() -> None:
    pipeline = _pipeline(result=_result(rag_fusion_applied=True, rag_fusion_queries_used=_RAG_FUSION_QUERIES))
    writer = _writer()

    await _service(pipeline, writer=writer).explain(_command(), _CALLER)

    (entry,) = _entries(writer)
    assert entry.rag_fusion_applied is True
    assert entry.rag_fusion_queries_used == _RAG_FUSION_QUERIES


def _break_pipeline(error: Exception, *, fanout: bool = False) -> tuple[MagicMock, ExplainCommand]:
    pipeline = _pipeline()
    pipeline.explain = AsyncMock(side_effect=error)
    return pipeline, (_fanout_command() if fanout else _command())


@pytest.mark.parametrize(
    ("error", "fanout", "kind", "status", "error_kind"),
    [
        pytest.param(FanoutTimeoutError(), True, ServiceErrorKind.TIMEOUT, "timeout", "timeout", id="fanout_timeout"),
        pytest.param(
            _PIPELINE_ERROR, False, ServiceErrorKind.EXPLAIN_FAILED, "internal_error", "other", id="unexpected"
        ),
        pytest.param(
            ExplainStageError("reranker", RuntimeError(_QUERY_TEXT)),
            False,
            ServiceErrorKind.EXPLAIN_STAGE_FAILED,
            "internal_error",
            "other",
            id="stage_failure",
        ),
        pytest.param(
            MetadataLookupError(_STORE_ERROR),
            True,
            ServiceErrorKind.METADATA_STORE_ERROR,
            "internal_error",
            "other",
            id="fanout_metadata",
        ),
    ],
)
async def test_explain_service_records_the_status_of_each_failure_kind(
    error: Exception, fanout: bool, kind: ServiceErrorKind, status: str, error_kind: str
) -> None:
    """S29."""
    writer = _writer()
    pipeline, command = _break_pipeline(error, fanout=fanout)

    failure = await _failure(_service(pipeline, writer=writer), command)

    assert failure.kind is kind
    (entry,) = _entries(writer)
    assert entry.endpoint == _LABEL
    assert (entry.status, entry.error_kind) == (status, error_kind)
    assert entry.collection is None
    assert entry.result_count is None
    assert _QUERY_TEXT not in entry.model_dump_json()


def _lookup_failure() -> tuple[ExplainService, ExplainCommand, MagicMock]:
    pipeline, writer = _pipeline(), _writer()
    pipeline.get_collection_meta = AsyncMock(side_effect=_STORE_ERROR)
    return _service(pipeline, writer=writer), _command(), writer


def _routing_failure() -> tuple[ExplainService, ExplainCommand, MagicMock]:
    pipeline, writer = _routed_pipeline(_meta(_WIKI)), _writer()
    pipeline.global_embedder.embed_one = AsyncMock(side_effect=_PIPELINE_ERROR)
    return _service(pipeline, writer=writer, config=_routed_config()), _routed_command(), writer


def _cache_failure(error: Exception) -> Any:
    def make() -> tuple[ExplainService, ExplainCommand, MagicMock]:
        cache, writer = _cache(), _writer()
        cache.get_or_load = AsyncMock(side_effect=error)
        return _service(writer=writer, cache=cache), _command(), writer

    return make


@pytest.mark.parametrize(
    ("make", "kind"),
    [
        pytest.param(_lookup_failure, ServiceErrorKind.METADATA_STORE_ERROR, id="metadata_store"),
        pytest.param(_routing_failure, ServiceErrorKind.ROUTING_UNAVAILABLE, id="routing_unavailable"),
        pytest.param(
            _cache_failure(EmbedderNotReadyError("still loading")), ServiceErrorKind.EMBEDDER_NOT_READY, id="embedder_not_ready"
        ),
        pytest.param(_cache_failure(_LOAD_ERROR), ServiceErrorKind.EMBEDDER_LOAD_FAILED, id="embedder_load_failed"),
    ],
)
async def test_explain_service_records_the_other_internal_failures(make: Any, kind: ServiceErrorKind) -> None:
    """S29."""
    service, command, writer = make()

    assert (await _failure(service, command)).kind is kind

    (entry,) = _entries(writer)
    assert (entry.endpoint, entry.status, entry.error_kind) == (_LABEL, "internal_error", "other")


@pytest.mark.parametrize(
    ("pipeline_error", "kind"),
    [
        pytest.param(CollectionNotFoundError(_COLLECTION), ServiceErrorKind.NOT_FOUND, id="not_found"),
        pytest.param(
            GraphCommunitiesNotBuiltError(_COLLECTION), ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT, id="communities_not_built"
        ),
    ],
)
async def test_explain_service_does_not_record_not_found_or_communities_not_built(
    pipeline_error: Exception, kind: ServiceErrorKind
) -> None:
    """S29."""
    writer = _writer()
    pipeline, command = _break_pipeline(pipeline_error)

    assert (await _failure(_service(pipeline, writer=writer), command)).kind is kind

    writer.enqueue.assert_not_called()


async def test_explain_service_does_not_record_validation_errors_unknown_or_invalid_collections_or_an_empty_namespace() -> None:
    """S29: nothing is written for a rejected command, an unknown or invalid collection name, or a namespace with no collections."""
    unknown = _pipeline()
    unknown.get_collection_meta = AsyncMock(return_value=None)
    empty = _routed_pipeline()
    writer = _writer()

    assert (await _failure(_service(unknown, writer=writer), _command())).kind is ServiceErrorKind.NOT_FOUND
    assert (await _failure(_service(writer=writer), _command(collection="bad name!"))).kind is ServiceErrorKind.NOT_FOUND
    assert (
        await _failure(_service(empty, writer=writer, config=_routed_config()), _routed_command())
    ).kind is ServiceErrorKind.NO_COLLECTIONS_AVAILABLE
    graph_config = _config()
    graph_config.graph.enabled = True
    assert (
        await _failure(
            _service(writer=writer, config=graph_config), _command(collection=None, collections=("a", "b"), graph_mode="local")
        )
    ).kind is ServiceErrorKind.GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED
    for blank in ("   ", ""):
        with pytest.raises(ServiceError):
            await _service(writer=writer).explain(_command(query=blank), _CALLER)

    writer.enqueue.assert_not_called()


@pytest.mark.parametrize("stage", ["lookup", "embedder", "pipeline", "fanout", "routing"])
async def test_explain_service_does_not_record_a_cancelled_call(stage: str) -> None:
    """S28: a client abort is neither an outcome nor a failure; nothing is enqueued."""
    writer, cancelled = _writer(), asyncio.CancelledError()
    pipeline, cache = _routed_pipeline(_meta(_WIKI)), _cache()
    command = _command()
    if stage == "lookup":
        pipeline.get_collection_meta = AsyncMock(side_effect=cancelled)
    elif stage == "embedder":
        cache.get_or_load = AsyncMock(side_effect=cancelled)
    elif stage == "pipeline":
        pipeline.explain = AsyncMock(side_effect=cancelled)
    elif stage == "fanout":
        pipeline.explain = AsyncMock(side_effect=cancelled)
        command = _fanout_command()
    else:
        pipeline.global_embedder.embed_one = AsyncMock(side_effect=cancelled)
        command = _routed_command()

    with pytest.raises(asyncio.CancelledError):
        await _service(pipeline, writer=writer, cache=cache, config=_routed_config()).explain(command, _CALLER)

    writer.enqueue.assert_not_called()


async def test_explain_service_entries_carry_the_correlation_id_and_the_latency_since_the_request_start() -> None:
    """The entry's latency spans the call (here a slow embedder wait), on a success and on a failure."""
    cache = _cache()
    real_get = cache.get_or_load

    async def slow(model: str) -> Any:
        await asyncio.sleep(_DELAY_SECONDS)
        return await real_get(model)

    cache.get_or_load = slow
    ok_writer, error_writer = _writer(), _writer()
    broken, command = _break_pipeline(_PIPELINE_ERROR)
    token = correlation_id.set(_CORRELATION_ID)
    try:
        await _service(writer=ok_writer, cache=cache).explain(_command(), _CALLER)
        await _failure(_service(broken, writer=error_writer, cache=cache), command)
    finally:
        correlation_id.reset(token)

    for writer in (ok_writer, error_writer):
        (entry,) = _entries(writer)
        assert entry.correlation_id == _CORRELATION_ID
        assert entry.latency_ms >= _DELAY_SECONDS * _MILLISECONDS_PER_SECOND * _TIMER_TOLERANCE


async def test_explain_service_telemetry_writer_failure_never_aborts_the_response(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """S28: a success still returns its outcome and a failure still raises its own error."""
    writer = _writer()
    writer.enqueue.side_effect = RuntimeError(_EXCEPTION_TEXT)
    pipeline, command = _break_pipeline(FanoutTimeoutError(), fanout=True)

    routed = _routed_pipeline(_meta(_WIKI))
    with caplog.at_level(logging.WARNING, logger=_SERVICE_LOGGER):
        outcome = await _service(writer=writer, config=_config(stage_timings=True)).explain(_command(), _CALLER)
        routed_outcome = await _service(routed, writer=writer, config=_routed_config()).explain(_routed_command(), _CALLER)
        failure = await _failure(_service(pipeline, writer=writer), command)

    assert outcome.collection == _COLLECTION
    assert outcome.stage_timings_ms is not None
    assert routed_outcome.collection == _WIKI
    assert failure.kind is ServiceErrorKind.TIMEOUT
    assert caplog.text.count("telemetry enqueue failed: RuntimeError") == 3
    assert _EXCEPTION_TEXT not in caplog.text


async def test_explain_service_without_a_writer_records_nothing_and_still_answers() -> None:
    service = ExplainService(_pipeline(), _config(), embedder_cache=_cache())

    assert (await service.explain(_command(), _CALLER)).collection == _COLLECTION


async def test_explain_service_telemetry_jsonl_never_contains_the_query(tmp_path: Path) -> None:
    log_dir = tmp_path / "telemetry"
    writer = TelemetryWriter(log_dir)
    await writer.start()
    pipeline = _pipeline()
    pipeline.explain = AsyncMock(side_effect=[_result(), _PIPELINE_ERROR])
    service = _service(pipeline, writer=writer)

    await service.explain(_command(), _CALLER)
    await _failure(service, _command())
    await writer.drain_and_stop()

    lines = [line for path in log_dir.glob("*.jsonl") for line in path.read_text().splitlines()]
    assert len(lines) == 2
    assert all(_QUERY_TEXT not in line for line in lines)
    assert [json.loads(line)["endpoint"] for line in lines] == [_LABEL, _LABEL]
