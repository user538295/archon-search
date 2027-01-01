"""``ServiceError``: the closed kind set, fixed sanitized details, telemetry mapping and the shared wire constants."""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from archon_search.embedder_cache import (
    EMBEDDER_NOT_READY_CODE,
    EMBEDDER_NOT_READY_DETAIL,
)
from archon_search.key_manager import KEY_STORE_UNREADABLE_DETAIL
from archon_search.pipeline import (
    METADATA_STORE_UNAVAILABLE_CODE,
    METADATA_STORE_UNAVAILABLE_DETAIL,
)
from archon_search.services.service_error import (
    COLLECTION_NOT_FOUND_DETAIL,
    DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL,
    DOCUMENT_NOT_FOUND_DETAIL,
    EXPLAIN_FAILED_DETAIL,
    GRAPH_COMMUNITIES_NOT_BUILT_CODE,
    INTERNAL_ERROR_CODE,
    INVALID_SCOPE_FILTER_CODE,
    JOB_NOT_CANCELLABLE_CODE,
    JOB_NOT_FAILED_CODE,
    JOB_NOT_FOUND_DETAIL,
    JOB_NOT_RESUMABLE_CODE,
    JOB_NOT_RESUMABLE_DETAIL,
    JOB_SOURCE_NOT_FOUND_DETAIL,
    NOT_FOUND_CODE,
    REST_INTERNAL_ERROR_DETAIL,
    RETRY_AFTER_SECONDS,
    ROUTE_FAILED_DETAIL,
    ROUTING_TIMED_OUT_DETAIL,
    ROUTING_UNAVAILABLE_CODE,
    ROUTING_UNAVAILABLE_DETAIL,
    SEARCH_FAILED_DETAIL,
    SOURCE_NOT_FOUND_CODE,
    SYNC_JOB_NOT_CANCELLABLE_DETAIL,
    ServiceError,
    ServiceErrorKind,
    TelemetryOutcome,
    fanout_exceeded_detail,
    top_k_exceeded_detail,
)

_SUPPLIED_DETAIL_KINDS = frozenset(
    {
        ServiceErrorKind.VALIDATION,
        ServiceErrorKind.INVALID_GRAPH_MODE,
        ServiceErrorKind.GRAPH_DISABLED,
        ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE,
        ServiceErrorKind.INVALID_SCOPE_FILTER,
        ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT,
        ServiceErrorKind.EXPLAIN_STAGE_FAILED,
        ServiceErrorKind.JOB_NOT_FAILED,
        ServiceErrorKind.JOB_NOT_CANCELLABLE,
        ServiceErrorKind.KEY_FORBIDDEN,
        ServiceErrorKind.KEY_NOT_FOUND,
        ServiceErrorKind.KEY_CONFLICT,
        ServiceErrorKind.KEY_OPERATION_FAILED,
        ServiceErrorKind.COLLECTION_CONFLICT,
        ServiceErrorKind.COLLECTION_IN_USE,
        ServiceErrorKind.PATH_UNSAFE,
        ServiceErrorKind.INVALID_PARAMETER,
        ServiceErrorKind.FILE_TOO_LARGE,
        ServiceErrorKind.PATH_NOT_FOUND,
    }
)
_FIXED_DETAIL_KINDS = frozenset(ServiceErrorKind) - _SUPPLIED_DETAIL_KINDS
_EXCEPTION_TEXT = "lance error: vector dimension 384 != 768 at /var/data/store"


def test_serviceErrorKinds_reindexInProgress() -> None:
    assert {kind.value for kind in ServiceErrorKind} == {
        "validation",
        "invalid_graph_mode",
        "graph_disabled",
        "scope_filter_graph_mode_incompatible",
        "invalid_scope_filter",
        "graph_communities_not_built",
        "not_found",
        "metadata_store_error",
        "embedder_not_ready",
        "timeout",
        "hyde_failed",
        "internal",
        "explain_failed",
        "explain_stage_failed",
        "embedder_load_failed",
        "routing_unavailable",
        "graph_mode_multi_collection_unsupported",
        "no_collections_available",
        "routing_timed_out",
        "route_failed",
        "job_not_found",
        "job_not_resumable",
        "job_not_failed",
        "job_source_not_found",
        "job_not_cancellable",
        "job_store_write_failed",
        "key_forbidden",
        "key_not_found",
        "key_conflict",
        "key_store_unreadable",
        "key_operation_failed",
        "store_busy",
        "reindex_in_progress",
        "admin_required",
        "collection_conflict",
        "collection_in_use",
        "config_persist_failed",
        "collection_drop_failed",
        "ingest_busy",
        "path_unsafe",
        "add_failed",
        "invalid_parameter",
        "file_too_large",
        "path_not_found",
        "collection_unavailable",
    }
    assert len(ServiceErrorKind) == 45


@pytest.mark.parametrize("kind", sorted(_FIXED_DETAIL_KINDS))
def test_service_error_kinds_carry_fixed_sanitized_details(kind: ServiceErrorKind) -> None:
    first, second = ServiceError(kind), ServiceError(kind)
    assert (first.code, first.detail) == (second.code, second.detail)
    assert first.code
    assert first.detail
    assert _EXCEPTION_TEXT not in first.detail


@pytest.mark.parametrize("kind", sorted(_FIXED_DETAIL_KINDS))
def test_fixed_detail_kinds_refuse_a_caller_supplied_detail(kind: ServiceErrorKind) -> None:
    with pytest.raises(ValueError, match="fixed detail"):
        ServiceError(kind, _EXCEPTION_TEXT)


@pytest.mark.parametrize("kind", sorted(_SUPPLIED_DETAIL_KINDS))
def test_supplied_detail_kinds_carry_the_callers_built_text_and_need_one(kind: ServiceErrorKind) -> None:
    error = ServiceError(kind, "built from typed data")
    assert error.detail == "built from typed data"
    assert error.kind is kind
    with pytest.raises(ValueError, match="requires a detail"):
        ServiceError(kind)


def test_the_explain_wire_constants_have_their_published_values() -> None:
    assert EXPLAIN_FAILED_DETAIL == "explain failed"
    assert ROUTING_UNAVAILABLE_DETAIL == "service unavailable: routing could not be completed"
    assert ROUTING_UNAVAILABLE_CODE == "service_unavailable"


def test_the_jobs_wire_constants_have_their_published_values() -> None:
    assert JOB_NOT_FOUND_DETAIL == "Job not found"
    assert NOT_FOUND_CODE == "not_found"
    # The three texts that moved here from ``server/routes_jobs.py`` keep their published values.
    assert SYNC_JOB_NOT_CANCELLABLE_DETAIL == "a sync cannot be cancelled"
    assert DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL == "a description job cannot be cancelled"
    assert REST_INTERNAL_ERROR_DETAIL == "internal error"
    assert JOB_NOT_RESUMABLE_DETAIL == "only export, import, and migration jobs support resume"
    assert JOB_SOURCE_NOT_FOUND_DETAIL == "source archive not found; cannot resume"
    assert (JOB_NOT_RESUMABLE_CODE, JOB_NOT_FAILED_CODE, SOURCE_NOT_FOUND_CODE, JOB_NOT_CANCELLABLE_CODE) == (
        "job_not_resumable",
        "job_not_failed",
        "source_not_found",
        "job_not_cancellable",
    )


def test_the_route_wire_constants_have_their_published_values() -> None:
    assert ROUTING_TIMED_OUT_DETAIL == "routing timed out"
    assert ROUTE_FAILED_DETAIL == "route failed"


def test_every_kind_has_a_code_and_a_telemetry_decision() -> None:
    recorded = {kind for kind in ServiceErrorKind if _build(kind).telemetry is not None}
    assert recorded == {
        ServiceErrorKind.TIMEOUT,
        ServiceErrorKind.INTERNAL,
        ServiceErrorKind.HYDE_FAILED,
        ServiceErrorKind.EMBEDDER_NOT_READY,
        ServiceErrorKind.METADATA_STORE_ERROR,
        ServiceErrorKind.EXPLAIN_FAILED,
        ServiceErrorKind.EXPLAIN_STAGE_FAILED,
        ServiceErrorKind.EMBEDDER_LOAD_FAILED,
        ServiceErrorKind.ROUTING_UNAVAILABLE,
        ServiceErrorKind.ROUTING_TIMED_OUT,
        ServiceErrorKind.ROUTE_FAILED,
    }
    assert all(_build(kind).code for kind in ServiceErrorKind)
    # None of the five jobs kinds records telemetry (jobs record none).
    assert not recorded & {
        ServiceErrorKind.JOB_NOT_RESUMABLE,
        ServiceErrorKind.JOB_NOT_FAILED,
        ServiceErrorKind.JOB_SOURCE_NOT_FOUND,
        ServiceErrorKind.JOB_NOT_CANCELLABLE,
        ServiceErrorKind.JOB_STORE_WRITE_FAILED,
    }
    # Nor does any of the five keys kinds (keys record none).
    assert not recorded & {
        ServiceErrorKind.KEY_FORBIDDEN,
        ServiceErrorKind.KEY_NOT_FOUND,
        ServiceErrorKind.KEY_CONFLICT,
        ServiceErrorKind.KEY_STORE_UNREADABLE,
        ServiceErrorKind.KEY_OPERATION_FAILED,
    }


def _build(kind: ServiceErrorKind) -> ServiceError:
    return ServiceError(kind) if kind in _FIXED_DETAIL_KINDS else ServiceError(kind, "x")


def test_str_of_the_error_is_its_fixed_detail() -> None:
    assert str(ServiceError(ServiceErrorKind.INTERNAL)) == SEARCH_FAILED_DETAIL


@pytest.mark.parametrize(
    ("kind", "code", "detail"),
    [
        (ServiceErrorKind.NOT_FOUND, "not_found", COLLECTION_NOT_FOUND_DETAIL),
        (ServiceErrorKind.METADATA_STORE_ERROR, METADATA_STORE_UNAVAILABLE_CODE, METADATA_STORE_UNAVAILABLE_DETAIL),
        (ServiceErrorKind.EMBEDDER_NOT_READY, EMBEDDER_NOT_READY_CODE, EMBEDDER_NOT_READY_DETAIL),
        (ServiceErrorKind.TIMEOUT, "timeout", "search timed out"),
        (ServiceErrorKind.HYDE_FAILED, INTERNAL_ERROR_CODE, SEARCH_FAILED_DETAIL),
        (ServiceErrorKind.INTERNAL, INTERNAL_ERROR_CODE, SEARCH_FAILED_DETAIL),
        (ServiceErrorKind.EXPLAIN_FAILED, INTERNAL_ERROR_CODE, "explain failed"),
        (ServiceErrorKind.EMBEDDER_LOAD_FAILED, INTERNAL_ERROR_CODE, "explain failed"),
        (ServiceErrorKind.ROUTING_UNAVAILABLE, "service_unavailable", ROUTING_UNAVAILABLE_DETAIL),
        (
            ServiceErrorKind.GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED,
            "graph_mode_multi_collection_unsupported",
            "graph_mode is not supported with multi-collection fanout; use a single collection",
        ),
        (ServiceErrorKind.NO_COLLECTIONS_AVAILABLE, "not_found", "no collections available"),
        (ServiceErrorKind.ROUTING_TIMED_OUT, "timeout", "routing timed out"),
        (ServiceErrorKind.ROUTE_FAILED, INTERNAL_ERROR_CODE, "route failed"),
        (ServiceErrorKind.JOB_NOT_FOUND, "not_found", "Job not found"),
        (
            ServiceErrorKind.JOB_NOT_RESUMABLE,
            "job_not_resumable",
            "only export, import, and migration jobs support resume",
        ),
        (ServiceErrorKind.JOB_SOURCE_NOT_FOUND, "source_not_found", "source archive not found; cannot resume"),
        (ServiceErrorKind.JOB_STORE_WRITE_FAILED, INTERNAL_ERROR_CODE, "internal error"),
        (ServiceErrorKind.KEY_STORE_UNREADABLE, INTERNAL_ERROR_CODE, KEY_STORE_UNREADABLE_DETAIL),
        (ServiceErrorKind.STORE_BUSY, "store_busy", "collection is busy with another write; retry later"),
        (
            ServiceErrorKind.REINDEX_IN_PROGRESS,
            "conflict",
            "reindex in progress; wait for job to complete before changing embedding model",
        ),
        (ServiceErrorKind.ADMIN_REQUIRED, "forbidden", "this operation requires an admin API key"),
        (
            ServiceErrorKind.CONFIG_PERSIST_FAILED,
            "config_persist_failed",
            "could not save the collection change to the config file; see the server log for details",
        ),
        (
            ServiceErrorKind.COLLECTION_DROP_FAILED,
            "collection_drop_failed",
            "could not remove the collection from the store; see the server log for details",
        ),
        (ServiceErrorKind.INGEST_BUSY, "ingest_busy", "too many ingest jobs are running; retry later"),
        (ServiceErrorKind.ADD_FAILED, INTERNAL_ERROR_CODE, "internal error"),
        (
            ServiceErrorKind.COLLECTION_UNAVAILABLE,
            "collection_unavailable",
            "collection name is not available to this namespace",
        ),
    ],
)
def test_fixed_kinds_keep_the_wire_code_and_text_the_interfaces_use_today(
    kind: ServiceErrorKind, code: str, detail: str
) -> None:
    error = ServiceError(kind)
    assert (error.code, error.detail) == (code, detail)


@pytest.mark.parametrize(
    ("kind", "code"),
    [
        (ServiceErrorKind.VALIDATION, "validation_error"),
        (ServiceErrorKind.INVALID_GRAPH_MODE, "invalid_graph_mode"),
        (ServiceErrorKind.GRAPH_DISABLED, "graph_disabled"),
        (ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE, "scope_filter_graph_mode_incompatible"),
        (ServiceErrorKind.INVALID_SCOPE_FILTER, INVALID_SCOPE_FILTER_CODE),
        (ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT, GRAPH_COMMUNITIES_NOT_BUILT_CODE),
        (ServiceErrorKind.EXPLAIN_STAGE_FAILED, INTERNAL_ERROR_CODE),
        (ServiceErrorKind.JOB_NOT_FAILED, "job_not_failed"),
        (ServiceErrorKind.JOB_NOT_CANCELLABLE, "job_not_cancellable"),
        (ServiceErrorKind.KEY_FORBIDDEN, "forbidden"),
        (ServiceErrorKind.KEY_NOT_FOUND, "not_found"),
        (ServiceErrorKind.KEY_CONFLICT, "conflict"),
        (ServiceErrorKind.KEY_OPERATION_FAILED, INTERNAL_ERROR_CODE),
        (ServiceErrorKind.COLLECTION_CONFLICT, "conflict"),
        (ServiceErrorKind.COLLECTION_IN_USE, "store_busy"),
        (ServiceErrorKind.PATH_UNSAFE, "path_unsafe"),
        (ServiceErrorKind.INVALID_PARAMETER, "invalid_parameter"),
        (ServiceErrorKind.FILE_TOO_LARGE, "file_too_large"),
        (ServiceErrorKind.PATH_NOT_FOUND, "path_not_found"),
    ],
)
def test_supplied_detail_kinds_keep_the_wire_code_the_interfaces_use_today(
    kind: ServiceErrorKind, code: str
) -> None:
    assert ServiceError(kind, "x").code == code


def test_only_embedder_not_ready_carries_the_retry_after_seconds() -> None:
    for kind in ServiceErrorKind:
        error = ServiceError(kind) if kind in _FIXED_DETAIL_KINDS else ServiceError(kind, "x")
        expected = RETRY_AFTER_SECONDS if kind is ServiceErrorKind.EMBEDDER_NOT_READY else None
        assert error.retry_after_seconds == expected


def test_job_not_found_is_fixed_detail_code_not_found_and_records_no_telemetry() -> None:
    error = ServiceError(ServiceErrorKind.JOB_NOT_FOUND)
    assert (error.code, error.detail) == (NOT_FOUND_CODE, JOB_NOT_FOUND_DETAIL)
    assert error.telemetry is None
    assert str(error) == JOB_NOT_FOUND_DETAIL
    with pytest.raises(ValueError, match="fixed detail"):
        ServiceError(ServiceErrorKind.JOB_NOT_FOUND, "Job abc not found")


def test_the_wire_constant_values_are_unchanged() -> None:
    assert RETRY_AFTER_SECONDS == 30
    assert SEARCH_FAILED_DETAIL == "search failed"
    assert INTERNAL_ERROR_CODE == "internal_error"
    assert COLLECTION_NOT_FOUND_DETAIL == "collection not found"
    assert DOCUMENT_NOT_FOUND_DETAIL == "Document not found"
    assert INVALID_SCOPE_FILTER_CODE == "invalid_scope_filter"
    assert GRAPH_COMMUNITIES_NOT_BUILT_CODE == "graph_communities_not_built"


def test_fanout_and_top_k_messages_are_byte_identical_to_the_adapters_today() -> None:
    assert fanout_exceeded_detail(5) == "collections length exceeds maximum of 5"
    assert top_k_exceeded_detail(60, 50) == "top_k 60 exceeds operator-configured maximum of 50"


@pytest.mark.parametrize(
    ("kind", "outcome"),
    [
        (ServiceErrorKind.TIMEOUT, TelemetryOutcome(status="timeout", error_kind="timeout")),
        (ServiceErrorKind.INTERNAL, TelemetryOutcome(status="internal_error", error_kind="other")),
        (ServiceErrorKind.HYDE_FAILED, TelemetryOutcome(status="internal_error", error_kind="other")),
        (ServiceErrorKind.EMBEDDER_NOT_READY, TelemetryOutcome(status="internal_error", error_kind="other")),
        (ServiceErrorKind.METADATA_STORE_ERROR, TelemetryOutcome(status="internal_error", error_kind="other")),
        (ServiceErrorKind.EXPLAIN_FAILED, TelemetryOutcome(status="internal_error", error_kind="other")),
        (ServiceErrorKind.EXPLAIN_STAGE_FAILED, TelemetryOutcome(status="internal_error", error_kind="other")),
        (ServiceErrorKind.EMBEDDER_LOAD_FAILED, TelemetryOutcome(status="internal_error", error_kind="other")),
        (ServiceErrorKind.ROUTING_UNAVAILABLE, TelemetryOutcome(status="internal_error", error_kind="other")),
        (ServiceErrorKind.ROUTING_TIMED_OUT, TelemetryOutcome(status="timeout", error_kind="timeout")),
        (ServiceErrorKind.ROUTE_FAILED, TelemetryOutcome(status="internal_error", error_kind="other")),
    ],
)
def test_service_error_telemetry_mapping_matches_the_plan_table(kind: ServiceErrorKind, outcome: TelemetryOutcome) -> None:
    error = ServiceError(kind) if kind in _FIXED_DETAIL_KINDS else ServiceError(kind, "x")
    assert error.telemetry == outcome


@pytest.mark.parametrize(
    "kind",
    [
        ServiceErrorKind.VALIDATION,
        ServiceErrorKind.INVALID_GRAPH_MODE,
        ServiceErrorKind.GRAPH_DISABLED,
        ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE,
        ServiceErrorKind.INVALID_SCOPE_FILTER,
        ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT,
        ServiceErrorKind.NOT_FOUND,
        ServiceErrorKind.GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED,
        ServiceErrorKind.NO_COLLECTIONS_AVAILABLE,
        ServiceErrorKind.JOB_NOT_FOUND,
        ServiceErrorKind.JOB_NOT_RESUMABLE,
        ServiceErrorKind.JOB_NOT_FAILED,
        ServiceErrorKind.JOB_SOURCE_NOT_FOUND,
        ServiceErrorKind.JOB_NOT_CANCELLABLE,
        ServiceErrorKind.JOB_STORE_WRITE_FAILED,
        ServiceErrorKind.STORE_BUSY,
        ServiceErrorKind.ADMIN_REQUIRED,
        ServiceErrorKind.COLLECTION_CONFLICT,
        ServiceErrorKind.COLLECTION_IN_USE,
        ServiceErrorKind.CONFIG_PERSIST_FAILED,
        ServiceErrorKind.COLLECTION_DROP_FAILED,
        ServiceErrorKind.INGEST_BUSY,
        ServiceErrorKind.PATH_UNSAFE,
        ServiceErrorKind.ADD_FAILED,
        ServiceErrorKind.INVALID_PARAMETER,
        ServiceErrorKind.FILE_TOO_LARGE,
        ServiceErrorKind.PATH_NOT_FOUND,
        ServiceErrorKind.COLLECTION_UNAVAILABLE,
    ],
)
def test_validation_class_kinds_and_not_found_record_nothing(kind: ServiceErrorKind) -> None:
    error = ServiceError(kind) if kind in _FIXED_DETAIL_KINDS else ServiceError(kind, "x")
    assert error.telemetry is None


def test_telemetry_outcomes_are_accepted_by_the_telemetry_entry_factory() -> None:
    from archon_search.telemetry.entry import TelemetryEntry

    for kind in ServiceErrorKind:
        error = ServiceError(kind) if kind in _FIXED_DETAIL_KINDS else ServiceError(kind, "x")
        if error.telemetry is None:
            continue
        entry = TelemetryEntry.from_error(
            endpoint="search", status=error.telemetry.status, error_kind=error.telemetry.error_kind, latency_ms=1.0
        )
        assert entry.status == error.telemetry.status


_ADAPTER_SOURCES = ("mcp.py", "routes_search.py", "routes_explain.py", "routes_route.py", "app.py", "schemas.py")
_DUPLICATED_STRING_CONSTANTS = frozenset(
    {
        "collection not found",
        ROUTING_UNAVAILABLE_DETAIL,
        "invalid_scope_filter",
        "graph_communities_not_built",
        "routing timed out",
        "route failed",
        JOB_NOT_FOUND_DETAIL,
        SYNC_JOB_NOT_CANCELLABLE_DETAIL,
        DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL,
        JOB_NOT_RESUMABLE_DETAIL,
        JOB_SOURCE_NOT_FOUND_DETAIL,
        "query must not be empty",
        "slots must be >= 1",
    }
)
# ``internal_error`` is also a telemetry status, so only its use as a wire ``code=`` counts.
_DUPLICATED_CODE_VALUES = frozenset({"internal_error"})
# A bare "search failed" is also a log message (``logger.exception("search failed")``); every other use is wire text.
_SEARCH_FAILED_WIRE_USE = re.compile(r'(?<!exception\()"search failed"')
# Likewise a bare "explain failed" is also a log message (``logger.exception("explain failed")``).
_EXPLAIN_FAILED_WIRE_USE = re.compile(r'(?<!exception\()"explain failed"')
# Likewise a bare "route failed" is also a log message (``logger.exception("route failed")``).
_ROUTE_FAILED_WIRE_USE = re.compile(r'(?<!exception\()"route failed"')
_DUPLICATED_FRAGMENTS = (
    '"Retry-After": "30"',
    '"Retry-After"] = "30"',
    "collections length exceeds maximum of",
    "exceeds operator-configured maximum of",
)


@pytest.mark.parametrize("name", _ADAPTER_SOURCES)
def test_adapters_keep_no_copy_of_the_wire_text_the_service_owns(name: str) -> None:
    import archon_search.server as server_pkg

    source = (Path(server_pkg.__file__).parent / name).read_text(encoding="utf-8")
    constants = {
        node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    code_values = {
        node.value.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.keyword)
        and node.arg == "code"
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    }
    assert sorted(constants & _DUPLICATED_STRING_CONSTANTS) == []
    assert sorted(code_values & _DUPLICATED_CODE_VALUES) == []
    assert _SEARCH_FAILED_WIRE_USE.findall(source) == []
    assert _EXPLAIN_FAILED_WIRE_USE.findall(source) == []
    assert _ROUTE_FAILED_WIRE_USE.findall(source) == []
    assert [fragment for fragment in _DUPLICATED_FRAGMENTS if fragment in source] == []
