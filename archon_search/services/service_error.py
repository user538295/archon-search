"""The one error type of the application services, and the wire text that goes with it.

A :class:`ServiceError` is raised by the search, explain, route, jobs, keys, collections, documents and ingest services for every failure and carries
no exception: each kind has a stable wire code, a fixed sanitized detail (never ``str(exc)``; the full exception is
logged where it is caught) and a telemetry mapping.  REST, MCP and the OpenAI shim each render it through their own error table.

The wire text shared by several adapters (codes, the ``search failed`` detail, ``collection not found``, ``Job not
found``, ``Document not found``, the fan-out and ``top_k`` messages, the ``Retry-After`` hint) is defined here once;
limits and valid sets live in ``constants.py``.
"""
from __future__ import annotations

from enum import StrEnum
from typing import Final, Literal, NamedTuple

from archon_search._types import FILE_TOO_LARGE_CODE
from archon_search.embedder_cache import (
    EMBEDDER_NOT_READY_CODE,
    EMBEDDER_NOT_READY_DETAIL,
)
from archon_search.key_manager import KEY_STORE_UNREADABLE_DETAIL
from archon_search.pipeline import (
    METADATA_STORE_UNAVAILABLE_CODE,
    METADATA_STORE_UNAVAILABLE_DETAIL,
)
from archon_search.services.authz import ADMIN_REQUIRED_DETAIL, FORBIDDEN_CODE
from archon_search.store import COLLECTION_UNAVAILABLE_DETAIL, QUARANTINED_DETAIL

# ``CodedErrorDetail`` codes POST /search, POST /search-with-context and POST /explain (and
# their MCP tools) answer with.
INVALID_SCOPE_FILTER_CODE: Final[str] = "invalid_scope_filter"
GRAPH_COMMUNITIES_NOT_BUILT_CODE: Final[str] = "graph_communities_not_built"

# Wire-safe error pair for an unexpected search failure. Never ``str(exc)``: store and model errors embed internals
# (e.g. LanceDB's vector-dimension message); the full exception is logged server-side.
SEARCH_FAILED_DETAIL: Final[str] = "search failed"
INTERNAL_ERROR_CODE: Final[str] = "internal_error"

# Wire-safe ``500`` detail for an unexpected explain failure; MCP ``explain`` sends the same constant.
EXPLAIN_FAILED_DETAIL: Final[str] = "explain failed"
# ``503`` body for a failed collectionless explain routing call: the cause can embed store paths or model internals,
# so it is logged, never sent.
ROUTING_UNAVAILABLE_DETAIL: Final[str] = "service unavailable: routing could not be completed"
ROUTING_UNAVAILABLE_CODE: Final[str] = "service_unavailable"

# Wire-safe texts for ``POST /route`` and the MCP ``route`` tool: a routing call that exceeded its limit, and any other failure.
ROUTING_TIMED_OUT_DETAIL: Final[str] = "routing timed out"
ROUTE_FAILED_DETAIL: Final[str] = "route failed"

# ``graph_mode`` (any mode) with a ``collections`` list: explain rejects it, one name included.
GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED_CODE: Final[str] = "graph_mode_multi_collection_unsupported"
GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED_DETAIL: Final[str] = (
    "graph_mode is not supported with multi-collection fanout; use a single collection"
)
# The caller's namespace holds no collection for explain's centroid routing to choose from.
NO_COLLECTIONS_AVAILABLE_DETAIL: Final[str] = "no collections available"

NOT_FOUND_CODE: Final[str] = "not_found"
COLLECTION_NOT_FOUND_DETAIL: Final[str] = "collection not found"
def collection_not_found_detail(name: str) -> str:
    """The text naming a collection the caller does not see, shared by the REST routes and the MCP delete."""
    return f"Collection {name!r} not found"


# A document delete answers this for an unknown, already deleted, malformed or hidden document ID alike.
DOCUMENT_NOT_FOUND_DETAIL: Final[str] = "Document not found"

# A write refused because another write holds the collection lock. The REST lock-timeout 503s build their body with this
# code (``server/_ingest_lock.py``, which keeps its own detail naming ``Retry-After``), and so does the refusal of a
# collection delete while a job or another write is in progress on the collection. The detail here is the
# one of ``STORE_BUSY``, shared by interfaces that may have no such header.
STORE_BUSY_CODE: Final[str] = "store_busy"
COLLECTION_BUSY_DETAIL: Final[str] = "collection is busy with another write; retry later"
# A collection delete whose config save, or whose table drop or row delete, failed: fixed texts, because the causes
# embed filesystem and store paths.
CONFIG_PERSIST_FAILED_DETAIL: Final[str] = (
    "could not save the collection change to the config file; see the server log for details"
)
CONFIG_PERSIST_FAILED_CODE: Final[str] = "config_persist_failed"
COLLECTION_DROP_FAILED_DETAIL: Final[str] = (
    "could not remove the collection from the store; see the server log for details"
)
COLLECTION_DROP_FAILED_CODE: Final[str] = "collection_drop_failed"
# An add refused because ``[ingest].max_concurrent_tasks`` ingest jobs run. The REST routes build their ``ingest_busy``
# body with this code (``server/_ingest_admission.py``, which keeps its own detail naming ``Retry-After``); the detail
# here is the one of ``INGEST_BUSY``, for interfaces without that header.
INGEST_BUSY_CODE: Final[str] = "ingest_busy"
TOO_MANY_INGEST_JOBS_DETAIL: Final[str] = "too many ingest jobs are running; retry later"
# A write to a collection name the caller's namespace may not write (the detail is the store's
# ``COLLECTION_UNAVAILABLE_DETAIL``, which names no owner).
COLLECTION_UNAVAILABLE_CODE: Final[str] = "collection_unavailable"
# An ingest's TTL or scopes out of bounds; the detail is built by the caller from the refused value.
INVALID_PARAMETER_CODE: Final[str] = "invalid_parameter"
# A refused ingest path (``PATH_UNSAFE``; the detail is ``_path_safety.unsafe_path_detail``).
PATH_UNSAFE_CODE: Final[str] = "path_unsafe"
# An ingest path that names neither a file nor a directory (``PATH_NOT_FOUND``). The detail is
# ``f"{INGEST_PATH_NOT_FOUND_PREFIX}: {path}"``, with the path as the caller sent it: never the server's ``~``
# expansion or symlink resolution of it.
PATH_NOT_FOUND_CODE: Final[str] = "path_not_found"
INGEST_PATH_NOT_FOUND_PREFIX: Final[str] = "path does not exist or is not a file/directory"
# A change of a collection's model state while its reindex job may still write (code: ``CONFLICT_CODE``).
REINDEX_IN_PROGRESS_DETAIL: Final[str] = "reindex in progress; wait for job to complete before changing embedding model"
# ``GET /jobs/{id}`` and the MCP job lookup answer this for an unknown id and another namespace's id alike.
JOB_NOT_FOUND_DETAIL: Final[str] = "Job not found"

# Resume and cancel of a job (``POST /jobs/{id}/resume``, ``DELETE /jobs/{id}``, the MCP ``resume_job`` and ``cancel_job``).
# Only an export, an import and a migration job restart; a resume of anything else is refused with the fixed text.
JOB_NOT_RESUMABLE_CODE: Final[str] = "job_not_resumable"
JOB_NOT_RESUMABLE_DETAIL: Final[str] = "only export, import, and migration jobs support resume"
# A resume of a job that is not ``FAILED`` names the current status in a caller text; only the code is fixed.
JOB_NOT_FAILED_CODE: Final[str] = "job_not_failed"
# The archive an import resumes from is gone (an export starts over and needs no file).
SOURCE_NOT_FOUND_CODE: Final[str] = "source_not_found"
JOB_SOURCE_NOT_FOUND_DETAIL: Final[str] = "source archive not found; cannot resume"
# A cancel of a job that cannot be stopped answers a caller text, one constant per job class.
JOB_NOT_CANCELLABLE_CODE: Final[str] = "job_not_cancellable"
# A sync is non-cancellable: nothing interrupts the task that runs it, so a ``CANCELLING`` row would be ignored by the sync,
# which would run on and overwrite the status when it ends.
SYNC_JOB_NOT_CANCELLABLE_DETAIL: Final[str] = "a sync cannot be cancelled"
# A description generation is shared by every caller of its collection (single-flight) and cannot be detached from
# them, so nothing would stop if the row moved to ``CANCELLING``, a crash status a restart would read as ``process_restart``.
DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL: Final[str] = "a description job cannot be cancelled"
# ``_migration_task``, the community-rebuild task and the metadata-reindex task never read ``CANCELLING``: a cancel of a
# migration that runs, and of a community rebuild or metadata reindex that is not finished, would be accepted and ignored.
MIGRATION_JOB_NOT_CANCELLABLE_DETAIL: Final[str] = "a running migration cannot be cancelled; it cannot stop safely"
COMMUNITY_REBUILD_JOB_NOT_CANCELLABLE_DETAIL: Final[str] = (
    "a running community rebuild cannot be cancelled; it cannot stop safely"
)
METADATA_REINDEX_JOB_NOT_CANCELLABLE_DETAIL: Final[str] = (
    "a running metadata reindex cannot be cancelled; it cannot stop safely"
)

# Wire-facing body of a sanitized REST ``500`` whose cause is logged only (a job-store write failure among them): a store
# ``OSError`` names the job file path, so the cause is never sent. It is also the fixed text of ``JOB_STORE_WRITE_FAILED``,
# so the MCP ``resume_job`` and ``cancel_job`` answer it too; the other MCP tools keep their own text (``server/mcp.py``).
REST_INTERNAL_ERROR_DETAIL: Final[str] = "internal error"

# Wire code of an operation that conflicts with current state: a key operation (the env-var rotate conflict, a default-key
# revoke) or a model change during a reindex.
CONFLICT_CODE: Final[str] = "conflict"

# Wire-safe text for a rejected filter value: a Pydantic ``ValidationError`` embeds the rejected input, so it is never echoed.
INVALID_SEARCH_FILTERS_DETAIL: Final[str] = "invalid search filters"

VALIDATION_ERROR_CODE: Final[str] = "validation_error"
INVALID_GRAPH_MODE_CODE: Final[str] = "invalid_graph_mode"
GRAPH_DISABLED_CODE: Final[str] = "graph_disabled"
SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE_CODE: Final[str] = "scope_filter_graph_mode_incompatible"

TIMEOUT_CODE: Final[str] = "timeout"
SEARCH_TIMEOUT_DETAIL: Final[str] = "search timed out"

# The one hint behind every ``Retry-After`` header of a 503 for an embedder that is not ready.
RETRY_AFTER_SECONDS: Final[int] = 30


def fanout_exceeded_detail(max_fanout: int) -> str:
    """The 422 text for a ``collections`` list longer than the operator's ``max_fanout``."""
    return f"collections length exceeds maximum of {max_fanout}"


def top_k_exceeded_detail(top_k: int, top_k_max: int) -> str:
    """The 422 text for a ``top_k`` above the operator's ``top_k_max``."""
    return f"top_k {top_k} exceeds operator-configured maximum of {top_k_max}"


def context_window_exceeded_detail(context_window: int, context_window_max: int) -> str:
    """The 422 text for a ``context_window`` outside ``[0, context_window_max]``."""
    return f"context_window must be in [0, {context_window_max}]; got {context_window}"


class ServiceErrorKind(StrEnum):
    """The closed set of failures the application services report."""

    VALIDATION = "validation"
    INVALID_GRAPH_MODE = "invalid_graph_mode"
    GRAPH_DISABLED = "graph_disabled"
    SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE = "scope_filter_graph_mode_incompatible"
    INVALID_SCOPE_FILTER = "invalid_scope_filter"
    GRAPH_COMMUNITIES_NOT_BUILT = "graph_communities_not_built"
    NOT_FOUND = "not_found"
    METADATA_STORE_ERROR = "metadata_store_error"
    EMBEDDER_NOT_READY = "embedder_not_ready"
    TIMEOUT = "timeout"
    HYDE_FAILED = "hyde_failed"
    INTERNAL = "internal"
    EXPLAIN_FAILED = "explain_failed"
    EXPLAIN_STAGE_FAILED = "explain_stage_failed"
    EMBEDDER_LOAD_FAILED = "embedder_load_failed"
    ROUTING_UNAVAILABLE = "routing_unavailable"
    GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED = "graph_mode_multi_collection_unsupported"
    NO_COLLECTIONS_AVAILABLE = "no_collections_available"
    ROUTING_TIMED_OUT = "routing_timed_out"
    ROUTE_FAILED = "route_failed"
    JOB_NOT_FOUND = "job_not_found"
    JOB_NOT_RESUMABLE = "job_not_resumable"
    JOB_NOT_FAILED = "job_not_failed"
    JOB_SOURCE_NOT_FOUND = "job_source_not_found"
    JOB_NOT_CANCELLABLE = "job_not_cancellable"
    JOB_STORE_WRITE_FAILED = "job_store_write_failed"
    KEY_FORBIDDEN = "key_forbidden"
    KEY_NOT_FOUND = "key_not_found"
    KEY_CONFLICT = "key_conflict"
    KEY_STORE_UNREADABLE = "key_store_unreadable"
    KEY_OPERATION_FAILED = "key_operation_failed"
    STORE_BUSY = "store_busy"
    REINDEX_IN_PROGRESS = "reindex_in_progress"
    ADMIN_REQUIRED = "admin_required"
    COLLECTION_CONFLICT = "collection_conflict"
    COLLECTION_IN_USE = "collection_in_use"
    CONFIG_PERSIST_FAILED = "config_persist_failed"
    COLLECTION_DROP_FAILED = "collection_drop_failed"
    INGEST_BUSY = "ingest_busy"
    PATH_UNSAFE = "path_unsafe"
    ADD_FAILED = "add_failed"
    INVALID_PARAMETER = "invalid_parameter"
    FILE_TOO_LARGE = "file_too_large"
    COLLECTION_UNAVAILABLE = "collection_unavailable"
    PATH_NOT_FOUND = "path_not_found"


class TelemetryOutcome(NamedTuple):
    """The ``TelemetryEntry.from_error`` arguments a recorded kind maps to."""

    status: Literal["timeout", "internal_error"]
    error_kind: Literal["timeout", "other"]


_TIMEOUT_OUTCOME = TelemetryOutcome(status="timeout", error_kind="timeout")
_INTERNAL_OUTCOME = TelemetryOutcome(status="internal_error", error_kind="other")

# kind -> wire code
_CODES: Final[dict[ServiceErrorKind, str]] = {
    ServiceErrorKind.VALIDATION: VALIDATION_ERROR_CODE,
    ServiceErrorKind.INVALID_GRAPH_MODE: INVALID_GRAPH_MODE_CODE,
    ServiceErrorKind.GRAPH_DISABLED: GRAPH_DISABLED_CODE,
    ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE: SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE_CODE,
    ServiceErrorKind.INVALID_SCOPE_FILTER: INVALID_SCOPE_FILTER_CODE,
    ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT: GRAPH_COMMUNITIES_NOT_BUILT_CODE,
    ServiceErrorKind.NOT_FOUND: NOT_FOUND_CODE,
    ServiceErrorKind.METADATA_STORE_ERROR: METADATA_STORE_UNAVAILABLE_CODE,
    ServiceErrorKind.EMBEDDER_NOT_READY: EMBEDDER_NOT_READY_CODE,
    ServiceErrorKind.TIMEOUT: TIMEOUT_CODE,
    ServiceErrorKind.HYDE_FAILED: INTERNAL_ERROR_CODE,
    ServiceErrorKind.INTERNAL: INTERNAL_ERROR_CODE,
    ServiceErrorKind.EXPLAIN_FAILED: INTERNAL_ERROR_CODE,
    ServiceErrorKind.EXPLAIN_STAGE_FAILED: INTERNAL_ERROR_CODE,
    ServiceErrorKind.EMBEDDER_LOAD_FAILED: INTERNAL_ERROR_CODE,
    ServiceErrorKind.ROUTING_UNAVAILABLE: ROUTING_UNAVAILABLE_CODE,
    ServiceErrorKind.GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED: GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED_CODE,
    ServiceErrorKind.NO_COLLECTIONS_AVAILABLE: NOT_FOUND_CODE,
    ServiceErrorKind.ROUTING_TIMED_OUT: TIMEOUT_CODE,
    ServiceErrorKind.ROUTE_FAILED: INTERNAL_ERROR_CODE,
    ServiceErrorKind.JOB_NOT_FOUND: NOT_FOUND_CODE,
    ServiceErrorKind.JOB_NOT_RESUMABLE: JOB_NOT_RESUMABLE_CODE,
    ServiceErrorKind.JOB_NOT_FAILED: JOB_NOT_FAILED_CODE,
    ServiceErrorKind.JOB_SOURCE_NOT_FOUND: SOURCE_NOT_FOUND_CODE,
    ServiceErrorKind.JOB_NOT_CANCELLABLE: JOB_NOT_CANCELLABLE_CODE,
    ServiceErrorKind.JOB_STORE_WRITE_FAILED: INTERNAL_ERROR_CODE,
    ServiceErrorKind.KEY_FORBIDDEN: FORBIDDEN_CODE,
    ServiceErrorKind.KEY_NOT_FOUND: NOT_FOUND_CODE,
    ServiceErrorKind.KEY_CONFLICT: CONFLICT_CODE,
    ServiceErrorKind.KEY_STORE_UNREADABLE: INTERNAL_ERROR_CODE,
    ServiceErrorKind.KEY_OPERATION_FAILED: INTERNAL_ERROR_CODE,
    ServiceErrorKind.STORE_BUSY: STORE_BUSY_CODE,
    ServiceErrorKind.REINDEX_IN_PROGRESS: CONFLICT_CODE,
    ServiceErrorKind.ADMIN_REQUIRED: FORBIDDEN_CODE,
    ServiceErrorKind.COLLECTION_CONFLICT: CONFLICT_CODE,
    ServiceErrorKind.COLLECTION_IN_USE: STORE_BUSY_CODE,
    ServiceErrorKind.CONFIG_PERSIST_FAILED: CONFIG_PERSIST_FAILED_CODE,
    ServiceErrorKind.COLLECTION_DROP_FAILED: COLLECTION_DROP_FAILED_CODE,
    ServiceErrorKind.INGEST_BUSY: INGEST_BUSY_CODE,
    ServiceErrorKind.PATH_UNSAFE: PATH_UNSAFE_CODE,
    ServiceErrorKind.ADD_FAILED: INTERNAL_ERROR_CODE,
    ServiceErrorKind.INVALID_PARAMETER: INVALID_PARAMETER_CODE,
    ServiceErrorKind.FILE_TOO_LARGE: FILE_TOO_LARGE_CODE,
    ServiceErrorKind.COLLECTION_UNAVAILABLE: COLLECTION_UNAVAILABLE_CODE,
    ServiceErrorKind.PATH_NOT_FOUND: PATH_NOT_FOUND_CODE,
}

# kind -> fixed detail. A kind absent here takes its text from the caller (built from typed data, never an exception).
_FIXED_DETAILS: Final[dict[ServiceErrorKind, str]] = {
    ServiceErrorKind.NOT_FOUND: COLLECTION_NOT_FOUND_DETAIL,
    ServiceErrorKind.METADATA_STORE_ERROR: METADATA_STORE_UNAVAILABLE_DETAIL,
    ServiceErrorKind.EMBEDDER_NOT_READY: EMBEDDER_NOT_READY_DETAIL,
    ServiceErrorKind.TIMEOUT: SEARCH_TIMEOUT_DETAIL,
    ServiceErrorKind.HYDE_FAILED: SEARCH_FAILED_DETAIL,
    ServiceErrorKind.INTERNAL: SEARCH_FAILED_DETAIL,
    ServiceErrorKind.EXPLAIN_FAILED: EXPLAIN_FAILED_DETAIL,
    ServiceErrorKind.EMBEDDER_LOAD_FAILED: EXPLAIN_FAILED_DETAIL,
    ServiceErrorKind.ROUTING_UNAVAILABLE: ROUTING_UNAVAILABLE_DETAIL,
    ServiceErrorKind.GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED: GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED_DETAIL,
    ServiceErrorKind.NO_COLLECTIONS_AVAILABLE: NO_COLLECTIONS_AVAILABLE_DETAIL,
    ServiceErrorKind.ROUTING_TIMED_OUT: ROUTING_TIMED_OUT_DETAIL,
    ServiceErrorKind.ROUTE_FAILED: ROUTE_FAILED_DETAIL,
    ServiceErrorKind.JOB_NOT_FOUND: JOB_NOT_FOUND_DETAIL,
    ServiceErrorKind.JOB_NOT_RESUMABLE: JOB_NOT_RESUMABLE_DETAIL,
    ServiceErrorKind.JOB_SOURCE_NOT_FOUND: JOB_SOURCE_NOT_FOUND_DETAIL,
    ServiceErrorKind.JOB_STORE_WRITE_FAILED: REST_INTERNAL_ERROR_DETAIL,
    ServiceErrorKind.KEY_STORE_UNREADABLE: KEY_STORE_UNREADABLE_DETAIL,
    ServiceErrorKind.STORE_BUSY: COLLECTION_BUSY_DETAIL,
    ServiceErrorKind.REINDEX_IN_PROGRESS: REINDEX_IN_PROGRESS_DETAIL,
    ServiceErrorKind.ADMIN_REQUIRED: ADMIN_REQUIRED_DETAIL,
    ServiceErrorKind.CONFIG_PERSIST_FAILED: CONFIG_PERSIST_FAILED_DETAIL,
    ServiceErrorKind.COLLECTION_DROP_FAILED: COLLECTION_DROP_FAILED_DETAIL,
    ServiceErrorKind.INGEST_BUSY: TOO_MANY_INGEST_JOBS_DETAIL,
    ServiceErrorKind.ADD_FAILED: REST_INTERNAL_ERROR_DETAIL,
    ServiceErrorKind.COLLECTION_UNAVAILABLE: COLLECTION_UNAVAILABLE_DETAIL,
}

# kind -> telemetry outcome. A kind absent here is not recorded.
_TELEMETRY: Final[dict[ServiceErrorKind, TelemetryOutcome]] = {
    ServiceErrorKind.TIMEOUT: _TIMEOUT_OUTCOME,
    ServiceErrorKind.INTERNAL: _INTERNAL_OUTCOME,
    ServiceErrorKind.HYDE_FAILED: _INTERNAL_OUTCOME,
    ServiceErrorKind.EMBEDDER_NOT_READY: _INTERNAL_OUTCOME,
    ServiceErrorKind.METADATA_STORE_ERROR: _INTERNAL_OUTCOME,
    ServiceErrorKind.EXPLAIN_FAILED: _INTERNAL_OUTCOME,
    ServiceErrorKind.EXPLAIN_STAGE_FAILED: _INTERNAL_OUTCOME,
    ServiceErrorKind.EMBEDDER_LOAD_FAILED: _INTERNAL_OUTCOME,
    ServiceErrorKind.ROUTING_UNAVAILABLE: _INTERNAL_OUTCOME,
    ServiceErrorKind.ROUTING_TIMED_OUT: _TIMEOUT_OUTCOME,
    ServiceErrorKind.ROUTE_FAILED: _INTERNAL_OUTCOME,
}


class ServiceError(Exception):
    """A search, explain, route or jobs failure: ``kind``, a stable wire ``code`` and a sanitized ``detail``.

    Kinds with a fixed detail refuse a caller-supplied one; the other kinds require the caller's text, which the service
    builds from typed data and never from an exception's message.
    """

    def __init__(self, kind: ServiceErrorKind, detail: str | None = None) -> None:
        fixed = _FIXED_DETAILS.get(kind)
        if fixed is None:
            if detail is None:
                raise ValueError(f"{kind.value} requires a detail")
            resolved = detail
        else:
            if detail is not None:
                raise ValueError(f"{kind.value} has a fixed detail; none may be supplied")
            resolved = fixed
        super().__init__(resolved)
        self.kind = kind
        self.code = _CODES[kind]
        self.detail = resolved

    @property
    def retry_after_seconds(self) -> int | None:
        """The ``Retry-After`` hint; set only for an embedder that is not ready."""
        return RETRY_AFTER_SECONDS if self.kind is ServiceErrorKind.EMBEDDER_NOT_READY else None

    @property
    def telemetry(self) -> TelemetryOutcome | None:
        """The ``TelemetryEntry.from_error`` arguments for a recorded kind, ``None`` for one that is not recorded."""
        return _TELEMETRY.get(self.kind)


def quarantined_error() -> ServiceError:
    """The ``STORE_BUSY`` of a quarantined collection: same code, its own text, as no retry ends it."""
    error = ServiceError(ServiceErrorKind.STORE_BUSY)
    error.detail = QUARANTINED_DETAIL
    error.args = (QUARANTINED_DETAIL,)
    return error
