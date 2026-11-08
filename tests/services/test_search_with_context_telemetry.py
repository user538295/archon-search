"""``SearchService.search_with_context``: telemetry entries and stage timings (S26, S27).

The entry is the one ``search`` records (same factories, same hasher, never a query or a neighbour id) under the label
``search_with_context``; the stage timings are logged under the same label, with the ``context`` stage whenever the
neighbour loop started.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from archon_search.embedder_cache import EmbedderNotReadyError
from archon_search.filters import SearchFilters
from archon_search.observability import correlation_id, record_stage
from archon_search.pipeline import SearchWithContextResult
from archon_search.services import search_service as search_service_module
from archon_search.services.search_budget import SearchBudgetExceeded
from archon_search.services.search_service import SearchService
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.telemetry.entry import TelemetryEntry
from tests._hyde_stubs import stub_hyde_generator
from tests.services.test_search_with_context_service import (
    _CALLER,
    _COLLECTION,
    _EXCEPTION_TEXT,
    _FUSION_QUERIES_USED,
    _QUERY_TEXT,
    _SERVICE_LOGGER,
    _SHORT_BUDGET_SECONDS,
    _SLOW_SEARCH_SECONDS,
    _cache,
    _command,
    _config,
    _failure,
    _hit,
    _item,
    _neighbour,
    _pipeline,
    _result,
)

_CORRELATION_ID = "corr-swc-1"
_HASH_PREFIX = "hashed-"
_LABEL = "search_with_context"


def _hasher(doc_id: str) -> str:
    return f"{_HASH_PREFIX}{doc_id}"


def _service(
    pipeline: MagicMock | None = None,
    *,
    writer: Any = None,
    hasher: Any = None,
    cache: MagicMock | None = None,
    timings: bool = False,
    hyde_generator: Any = None,
    rag_fusion: bool = False,
) -> SearchService:
    config = _config()
    config.rag_fusion.enabled = rag_fusion
    config.observability.stage_timings_enabled = timings
    config.hyde.enabled = hyde_generator is not None
    return SearchService(
        pipeline if pipeline is not None else _pipeline(),
        config,
        embedder_cache=cache,
        hyde_generator=hyde_generator,
        telemetry_writer=writer,
        doc_id_hasher=hasher,
    )


def _entries(writer: MagicMock) -> list[TelemetryEntry]:
    return [call.args[0] for call in writer.enqueue.call_args_list]


def _fail_pipeline(exc: BaseException) -> MagicMock:
    pipeline = _pipeline()
    pipeline.search_with_context = AsyncMock(side_effect=exc)
    return pipeline


def _stage_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if getattr(r, "event_type", None) == "stage_timings"]


async def test_swc_success_records_one_entry_labelled_search_with_context_with_hit_doc_ids_only() -> None:
    writer = MagicMock()
    neighbour = _neighbour(1, doc_id="neighbour-doc")
    pipeline = _pipeline(result=_result([_item(_hit(), before=[neighbour], after=[_neighbour(2, doc_id="other-doc")])]))

    await _service(pipeline, writer=writer, hasher=_hasher).search_with_context(_command(), _CALLER)

    (entry,) = _entries(writer)
    assert entry.endpoint == _LABEL
    assert entry.status == "ok"
    assert entry.collection == _COLLECTION
    assert entry.result_doc_ids == [f"{_HASH_PREFIX}{_hit().doc_id}"]
    assert entry.doc_ids_hashed is True
    assert entry.result_count == 1
    assert "neighbour-doc" not in str(entry.result_doc_ids)

    plain = MagicMock()
    await _service(pipeline, writer=plain).search_with_context(_command(), _CALLER)
    (plain_entry,) = _entries(plain)
    assert plain_entry.result_doc_ids == [_hit().doc_id]
    assert plain_entry.doc_ids_hashed is False


async def test_swc_entry_carries_filter_flags_rag_fusion_fields_and_the_correlation_id() -> None:
    writer = MagicMock()
    pipeline = _pipeline(
        result=_result(rag_fusion_applied=True, rag_fusion_queries_used=_FUSION_QUERIES_USED, rag_fusion_attempted=True)
    )
    command = _command(include_metadata=True, filters=SearchFilters(file_type="md"), rag_fusion=True)
    service = _service(pipeline, writer=writer, rag_fusion=True)
    token = correlation_id.set(_CORRELATION_ID)
    try:
        await service.search_with_context(command, _CALLER)
    finally:
        correlation_id.reset(token)

    (entry,) = _entries(writer)
    assert entry.filter_flags.file_type is True
    assert entry.filter_flags.include_metadata is True
    assert entry.rag_fusion_applied is True
    assert entry.rag_fusion_queries_used == _FUSION_QUERIES_USED
    assert entry.correlation_id == _CORRELATION_ID


def _embedder_not_ready_service(writer: MagicMock) -> SearchService:
    cache = _cache()
    cache.get_or_load = AsyncMock(side_effect=EmbedderNotReadyError("still loading"))
    return _service(writer=writer, cache=cache)


def _metadata_failure_service(writer: MagicMock) -> SearchService:
    pipeline = _pipeline()
    pipeline.get_collection_meta = AsyncMock(side_effect=RuntimeError(_EXCEPTION_TEXT))
    return _service(pipeline, writer=writer)


def _hyde_failure_service(writer: MagicMock) -> SearchService:
    generator = stub_hyde_generator(side_effect=RuntimeError(_EXCEPTION_TEXT))
    return _service(writer=writer, hyde_generator=generator)


@pytest.mark.parametrize(
    ("build", "kind", "status", "error_kind"),
    [
        (lambda w: _service(_fail_pipeline(SearchBudgetExceeded()), writer=w), ServiceErrorKind.TIMEOUT, "timeout", "timeout"),
        (lambda w: _service(_fail_pipeline(RuntimeError(_EXCEPTION_TEXT)), writer=w), ServiceErrorKind.INTERNAL, "internal_error", "other"),
        (_embedder_not_ready_service, ServiceErrorKind.EMBEDDER_NOT_READY, "internal_error", "other"),
        (_metadata_failure_service, ServiceErrorKind.METADATA_STORE_ERROR, "internal_error", "other"),
        (_hyde_failure_service, ServiceErrorKind.HYDE_FAILED, "internal_error", "other"),
    ],
    ids=["timeout", "internal", "embedder_not_ready", "metadata_store", "hyde_failed"],
)
async def test_swc_error_kinds_record_internal_error_or_error_and_validation_and_not_found_record_nothing(
    build: Any, kind: ServiceErrorKind, status: str, error_kind: str
) -> None:
    writer = MagicMock()

    error = await _failure(build(writer), _command(hyde=kind is ServiceErrorKind.HYDE_FAILED))

    assert error.kind is kind
    (entry,) = _entries(writer)
    assert entry.endpoint == _LABEL
    assert entry.status == status
    assert entry.error_kind == error_kind

    unrecorded = MagicMock()
    missing = _pipeline()
    missing.get_collection_meta = AsyncMock(return_value=None)
    assert (await _failure(_service(missing, writer=unrecorded, cache=_cache()), _command())).kind is ServiceErrorKind.NOT_FOUND
    invalid = _service(writer=unrecorded, cache=_cache())
    for oversized in (_command(top_k=10**6), _command(context_window=10**6)):
        with pytest.raises(ServiceError):
            await invalid.search_with_context(oversized, _CALLER)
    unrecorded.enqueue.assert_not_called()


def _looping_pipeline(*, fail_inside_loop: BaseException | None = None) -> MagicMock:
    """A pipeline whose neighbour loop records the ``context`` stage, as the real one does (in a ``finally``)."""
    pipeline = _pipeline()

    async def run(*_args: Any, **_kwargs: Any) -> SearchWithContextResult:
        with record_stage("context"):
            if fail_inside_loop is not None:
                raise fail_inside_loop
        return _result()

    pipeline.search_with_context = run
    return pipeline


async def test_swc_timeout_inside_the_neighbour_loop_records_a_timeout_entry_and_logs_the_context_stage(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search_service_module, "_SEARCH_TIMEOUT_SECONDS", _SHORT_BUDGET_SECONDS)
    writer = MagicMock()
    pipeline = _pipeline()

    async def slow_loop(*_args: Any, **_kwargs: Any) -> SearchWithContextResult:
        with record_stage("context"):
            await asyncio.sleep(_SLOW_SEARCH_SECONDS)
        return _result()

    pipeline.search_with_context = slow_loop

    with caplog.at_level(logging.INFO, logger=_SERVICE_LOGGER):
        error = await _failure(_service(pipeline, writer=writer, timings=True), _command())

    assert error.kind is ServiceErrorKind.TIMEOUT
    (entry,) = _entries(writer)
    assert (entry.endpoint, entry.status, entry.error_kind) == (_LABEL, "timeout", "timeout")
    (record,) = _stage_records(caplog)
    assert "context" in record.stage_timings_ms  # type: ignore[attr-defined]


async def test_swc_stage_timings_are_logged_under_the_swc_label_and_the_context_stage_appears_only_when_the_neighbour_loop_ran(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def stages(record: logging.LogRecord) -> dict[str, float]:
        assert record.endpoint == _LABEL  # type: ignore[attr-defined]
        assert record.collection == _COLLECTION  # type: ignore[attr-defined]
        return record.stage_timings_ms  # type: ignore[attr-defined,no-any-return]

    with caplog.at_level(logging.INFO, logger=_SERVICE_LOGGER):
        await _service(_looping_pipeline(), timings=True).search_with_context(_command(), _CALLER)
        (success,) = _stage_records(caplog)
        assert "context" in stages(success)
        assert "total" in stages(success)

        caplog.clear()
        failing = _looping_pipeline(fail_inside_loop=RuntimeError("store down"))
        assert (await _failure(_service(failing, timings=True), _command())).kind is ServiceErrorKind.INTERNAL
        (in_loop,) = _stage_records(caplog)
        assert "context" in stages(in_loop)

        caplog.clear()
        generator = stub_hyde_generator(side_effect=RuntimeError("boom"))
        service = _service(_looping_pipeline(), timings=True, hyde_generator=generator)
        assert (await _failure(service, _command(hyde=True))).kind is ServiceErrorKind.HYDE_FAILED
        (before_loop,) = _stage_records(caplog)
        assert "context" not in stages(before_loop)

        caplog.clear()
        missing = _pipeline()
        missing.get_collection_meta = AsyncMock(return_value=None)
        await _failure(_service(missing, timings=True), _command())
        assert _stage_records(caplog) == []

        caplog.clear()
        await _service(timings=False).search_with_context(_command(), _CALLER)
        assert _stage_records(caplog) == []

    assert _QUERY_TEXT not in caplog.text
