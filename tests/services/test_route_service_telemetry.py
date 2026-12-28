"""``RouteService`` telemetry, stage timings and failure log (unit): one entry per outcome under the label ``route``, the
status of each failure, a null-label stage-timings record, a writer failure that never breaks the call, and no query anywhere."""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from archon_search.config import SearchConfig
from archon_search.observability import correlation_id
from archon_search.services import route_service as route_service_module
from archon_search.services.route_command import RouteCommand
from archon_search.services.route_service import RouteService
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.sync import path_to_collection_name
from archon_search.telemetry.entry import TelemetryEntry
from archon_search.telemetry.writer import TelemetryWriter
from tests.services.test_route_service import (
    _CALLER,
    _failing_pipeline,
    _fake_router,
    _meta,
    _never,
    _patched_router,
    _pipeline,
)

_SERVICE_LOGGER = "archon_search.services.route_service"
_SENTINEL = "SENTINEL-query-7f3a-never-logged"
_EXCEPTION_TEXT = "boom-internal-detail"
_MILLISECONDS_PER_SECOND = 1000.0
_CLOCK_TOLERANCE = 0.8
_CORRELATION_ID = "corr-route-1"
_ROUTING_LIMIT_FOR_TIMEOUT = 0.05
_PINNED_PATH = "/data/pinned-docs"
_PINNED_NAME = path_to_collection_name(_PINNED_PATH)


def _config(
    *, stage_timings: bool = False, pinned: list[str] | None = None, db_path: Path | None = None
) -> SearchConfig:
    """``db_path`` is required with ``pinned``: naming the pinned folders reads the name files there."""
    config = SearchConfig()
    if pinned is not None:
        config.db_path = str(db_path)
    config.observability.stage_timings_enabled = stage_timings
    config.pinned_collections = pinned if pinned is not None else []
    return config


def _service(pipeline: MagicMock | None = None, *, writer: Any, config: SearchConfig | None = None) -> RouteService:
    return RouteService(
        pipeline if pipeline is not None else _pipeline(),
        config if config is not None else _config(),
        telemetry_writer=writer,
    )


def _meta_with_pinned() -> list[Any]:
    return _meta(_PINNED_NAME, "other")


def _entries(writer: MagicMock) -> list[TelemetryEntry]:
    return [call.args[0] for call in writer.enqueue.call_args_list]


def _stage_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if getattr(r, "event_type", None) == "stage_timings"]


async def _failure(service: RouteService, command: RouteCommand | None = None) -> ServiceError:
    with pytest.raises(ServiceError) as caught:
        await service.route(command if command is not None else RouteCommand(query=_SENTINEL), _CALLER)
    return caught.value


async def test_route_service_records_one_route_entry_per_success_with_pinned_then_routable_names_and_no_query(
    tmp_path: Path,
) -> None:
    """S19: ``collections`` is pinned then routable; ``decomposer_invoked`` follows the router; the query is not in the entry."""
    pipeline = _pipeline(_meta_with_pinned())
    writer = MagicMock()
    token = correlation_id.set(_CORRELATION_ID)
    try:
        with _patched_router(_fake_router(routable=["x", "y"], decomposer=True)):
            await _service(pipeline, writer=writer, config=_config(pinned=[_PINNED_PATH], db_path=tmp_path)).route(
                RouteCommand(query=_SENTINEL), _CALLER
            )
        with _patched_router(_fake_router(routable=[], decomposer=False)):
            await _service(pipeline, writer=writer).route(RouteCommand(query=_SENTINEL), _CALLER)
    finally:
        correlation_id.reset(token)

    first, second = _entries(writer)
    assert first.endpoint == "route"
    assert first.status == "ok"
    assert first.collections == [_PINNED_NAME, "x", "y"]
    assert first.decomposer_invoked is True
    assert first.correlation_id == _CORRELATION_ID
    assert first.latency_ms >= 0.0
    assert (second.collections, second.decomposer_invoked) == ([], False)
    assert _SENTINEL not in first.model_dump_json() + second.model_dump_json()


@pytest.mark.parametrize(
    ("command", "error_kind"),
    [
        pytest.param(RouteCommand(query="   "), "empty_query", id="blank-query"),
        pytest.param(RouteCommand(query=_SENTINEL, slots=0), "slot_out_of_range", id="slots-below-one"),
        pytest.param(RouteCommand(query="  ", slots=0), "empty_query", id="blank-query-wins-over-bad-slots"),
    ],
)
async def test_route_service_records_a_validation_error_by_the_rule_that_failed(
    command: RouteCommand, error_kind: str, caplog: pytest.LogCaptureFixture
) -> None:
    writer = MagicMock()

    with caplog.at_level(logging.DEBUG, logger=_SERVICE_LOGGER):
        failure = await _failure(_service(writer=writer, config=_config(stage_timings=True)), command)

    assert failure.kind is ServiceErrorKind.VALIDATION
    (entry,) = _entries(writer)
    assert (entry.endpoint, entry.status, entry.error_kind) == ("route", "validation_error", error_kind)
    assert _stage_records(caplog) == []


async def test_route_service_records_timeout_and_internal_error_with_their_statuses() -> None:
    """S16, S18, S20: ``timeout``/``timeout`` and ``internal_error``/``other``; the failing listing is a store error."""
    writer = MagicMock()
    with _patched_router(_fake_router()):
        timeout = await _failure(_service(_failing_pipeline(TimeoutError()), writer=writer))
        internal = await _failure(_service(_failing_pipeline(RuntimeError(_EXCEPTION_TEXT)), writer=writer))

    assert (timeout.kind, internal.kind) == (ServiceErrorKind.ROUTING_TIMED_OUT, ServiceErrorKind.ROUTE_FAILED)
    entries = _entries(writer)
    assert [(e.endpoint, e.status, e.error_kind) for e in entries] == [
        ("route", "timeout", "timeout"),
        ("route", "internal_error", "other"),
    ]
    assert all(_SENTINEL not in e.model_dump_json() for e in entries)


async def test_route_service_validation_is_recorded_by_the_service_not_by_the_error_table() -> None:
    """Q7: ``ServiceError.telemetry`` of ``VALIDATION`` stays empty, so the entry exists only because the service wrote it."""
    assert ServiceError(ServiceErrorKind.VALIDATION, "x").telemetry is None


@pytest.mark.parametrize("scenario", ["success", "timeout", "internal"])
async def test_route_service_stage_timings_cover_listing_router_build_and_wait_with_a_null_collection(
    scenario: str, caplog: pytest.LogCaptureFixture
) -> None:
    """S21: one record, endpoint ``route``, collection null, a ``total`` that covers the listing (slow in every scenario)."""
    delay = 0.05
    failures: dict[str, BaseException] = {"timeout": TimeoutError(), "internal": RuntimeError(_EXCEPTION_TEXT)}

    async def slow_listing(_namespace: str) -> list[Any]:
        await asyncio.sleep(delay)
        if scenario in failures:
            raise failures[scenario]
        return _meta_with_pinned()

    pipeline = _pipeline()
    pipeline.get_all_collections_meta = slow_listing
    service = _service(pipeline, writer=None, config=_config(stage_timings=True))

    with caplog.at_level(logging.INFO, logger=_SERVICE_LOGGER), _patched_router(_fake_router()):
        if scenario == "success":
            await service.route(RouteCommand(query=_SENTINEL), _CALLER)
        else:
            await _failure(service)

    (record,) = _stage_records(caplog)
    assert record.endpoint == "route"  # type: ignore[attr-defined]
    assert record.collection is None  # type: ignore[attr-defined]
    total = record.stage_timings_ms["total"]  # type: ignore[attr-defined]
    # The listing's own sleep is inside ``total`` in every outcome; the clock may read a little under the nominal delay.
    assert total >= delay * _MILLISECONDS_PER_SECOND * _CLOCK_TOLERANCE


async def test_route_service_stage_timings_are_off_when_the_feature_is_off(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger=_SERVICE_LOGGER), _patched_router(_fake_router()):
        await _service(writer=None).route(RouteCommand(query=_SENTINEL), _CALLER)
        await _failure(_service(_failing_pipeline(RuntimeError(_EXCEPTION_TEXT)), writer=None))
    assert _stage_records(caplog) == []


async def test_route_service_logs_the_failure_line_with_the_exception_type_and_the_traceback_for_route_failed_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The REST line ``route handler failed: %s`` keeps the type in its message; it now carries the traceback; a timeout logs none."""
    with caplog.at_level(logging.DEBUG, logger=_SERVICE_LOGGER), _patched_router(_fake_router()):
        await _failure(_service(_failing_pipeline(RuntimeError(_EXCEPTION_TEXT)), writer=None))
        await _failure(_service(_failing_pipeline(TimeoutError()), writer=None))

    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    (record,) = errors
    assert record.getMessage() == "route handler failed: RuntimeError"
    assert record.exc_info is not None
    assert record.exc_info[0] is RuntimeError


async def test_route_service_telemetry_writer_failure_never_breaks_the_call_and_none_records_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """S22: one warning with the exception type per call, no error log, the answer unchanged; no writer, nothing enqueued."""
    writer = MagicMock()
    writer.enqueue.side_effect = RuntimeError(_EXCEPTION_TEXT)

    with caplog.at_level(logging.DEBUG, logger=_SERVICE_LOGGER), _patched_router(_fake_router(routable=["a"])):
        outcome = await _service(writer=writer).route(RouteCommand(query=_SENTINEL), _CALLER)
        timeout = await _failure(_service(_failing_pipeline(TimeoutError()), writer=writer))
        validation = await _failure(_service(writer=writer), RouteCommand(query=" "))
        no_writer = await _service(writer=None).route(RouteCommand(query=_SENTINEL), _CALLER)

    assert outcome.routable_names == ["a"] == no_writer.routable_names
    assert timeout.kind is ServiceErrorKind.ROUTING_TIMED_OUT
    assert validation.kind is ServiceErrorKind.VALIDATION
    assert caplog.text.count("telemetry enqueue failed: RuntimeError") == 3
    assert _EXCEPTION_TEXT not in caplog.text
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


async def test_route_service_never_puts_a_sentinel_query_in_an_entry_or_a_log_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """S15: success, validation, timeout and failure; every entry and every log line is clean (the fixed-text failures here carry no query)."""
    writer = MagicMock()
    config = _config(stage_timings=True)
    slow = _fake_router()
    slow.get_pre_context = _never

    with caplog.at_level(logging.DEBUG, logger=_SERVICE_LOGGER):
        with _patched_router(_fake_router(routable=["a"])):
            await _service(writer=writer, config=config).route(RouteCommand(query=_SENTINEL), _CALLER)
            await _failure(_service(_failing_pipeline(RuntimeError(_EXCEPTION_TEXT)), writer=writer, config=config))
        await _failure(_service(writer=writer, config=config), RouteCommand(query=_SENTINEL, slots=0))
        with (
            _patched_router(slow),
            patch.object(route_service_module, "_ROUTING_TIMEOUT_SECONDS", _ROUTING_LIMIT_FOR_TIMEOUT),
        ):
            await _failure(_service(writer=writer, config=config))

    assert len(_entries(writer)) == 4
    assert all(_SENTINEL not in e.model_dump_json() for e in _entries(writer))
    formatted = logging.Formatter()
    assert _SENTINEL not in caplog.text
    assert all(_SENTINEL not in formatted.format(r) for r in caplog.records)


async def test_route_service_keeps_an_exception_that_embeds_the_query_out_of_entries_and_messages_not_the_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """S15 as the plan's Q25 can meet it: the query is never a log argument and never in an entry.

    The failure is logged with its traceback (Q25, S18), and a traceback prints ``str(exc)``; so an underlying library
    that puts the query into its own exception message is the one way it can reach a log, and only through ``exc_info``.
    The record's message (the exception type only) and the telemetry entry stay clean.
    """
    writer = MagicMock()
    leaking = RuntimeError(f"upstream failed for query: {_SENTINEL}")

    with caplog.at_level(logging.DEBUG, logger=_SERVICE_LOGGER), _patched_router(_fake_router()):
        await _failure(_service(_failing_pipeline(leaking), writer=writer))

    (record,) = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert record.getMessage() == "route handler failed: RuntimeError"
    assert record.args == ("RuntimeError",)
    assert all(_SENTINEL not in e.model_dump_json() for e in _entries(writer))
    assert _SENTINEL in logging.Formatter().formatException(record.exc_info)  # type: ignore[arg-type]


async def test_route_service_telemetry_jsonl_never_contains_the_query(tmp_path: Path) -> None:
    log_dir = tmp_path / "telemetry"
    writer = TelemetryWriter(log_dir)
    await writer.start()
    service = _service(writer=writer)

    with _patched_router(_fake_router(routable=["a"])):
        await service.route(RouteCommand(query=_SENTINEL), _CALLER)
    await _failure(service, RouteCommand(query=_SENTINEL, slots=0))
    await writer.drain_and_stop()

    lines = [line for path in log_dir.glob("*.jsonl") for line in path.read_text().splitlines()]
    assert len(lines) == 2
    assert all(_SENTINEL not in line for line in lines)
    assert [json.loads(line)["endpoint"] for line in lines] == ["route", "route"]


async def test_route_service_a_cancelled_run_records_nothing() -> None:
    writer = MagicMock()
    fake = _fake_router()
    fake.get_pre_context = AsyncMock(side_effect=asyncio.CancelledError())
    with _patched_router(fake), pytest.raises(asyncio.CancelledError):
        await _service(writer=writer).route(RouteCommand(query=_SENTINEL), _CALLER)
    writer.enqueue.assert_not_called()
