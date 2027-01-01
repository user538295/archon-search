"""SearchStore — LanceDB-backed vector + FTS store."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import time
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Iterable,
    Iterator,
)
from contextlib import (
    AbstractAsyncContextManager,
    asynccontextmanager,
    contextmanager,
    nullcontext,
)
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict, cast

from archon_search._diagnostics import ScoredSearchCandidate, SearchScoreBreakdown
from archon_search._durable_io import ensure_private_dir
from archon_search._types import (
    ChunkRecord,
    CollectionInfo,
    DocumentInfo,
    ExpiringDocumentInfo,
    IngestedBy,
    normalize_iso_utc,
)
from archon_search.acl import ChunkVisibility, is_acl_allowed
from archon_search.collection_meta import (
    DESCRIPTION_SOURCE_GENERATED,
    DESCRIPTION_SOURCES,
    DESCRIPTION_STATUS_OK,
    DESCRIPTION_STORED_STATUSES,
    check_stored_description_value,
)
from archon_search.constants import (
    DEFAULT_NAMESPACE,
    INGEST_LOCK_TIMEOUT_S,
    PING_TIMEOUT_SECONDS,
    PING_TTL_SECONDS,
    _validate_namespace,
)
from archon_search.description_sample import StoreReadError
from archon_search.description_write import (
    UNCONDITIONAL,
    DescriptionFields,
    DescriptionWriteOutcome,
    ExpectedState,
    FieldChange,
    FieldOp,
    WriteGuard,
)
from archon_search.file_memory_store import (
    FILE_MEMORY_TABLE,
    FileMemory,
    FileMemoryTable,
    memories_of_rows,
)
from archon_search.graph_store import graph_tables_of_collection
from archon_search.keyed_locks import KeyedLocks
from archon_search.lance_session import list_all_table_names, new_lance_session
from archon_search.model_switch_store import ModelSwitchStore
from archon_search.observability import _stage_recorder, record_stage
from archon_search.store_filters import (
    _sql_quote_str,
    _where_eq,
    _where_in,
    build_where,
)
from archon_search.types import MigrationKind, MigrationSpec

# Fixed-width UTC timestamp regex: YYYY-MM-DDTHH:MM:SS.ffffffZ
_FIXED_WIDTH_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$")

# What the message of Lance's lost optimistic-commit race says (``RuntimeError``; LanceDB has no type for it).
_LANCE_COMMIT_CONFLICT = "Retryable commit conflict"


@dataclass
class ReindexResult:
    """Outcome of ``SearchStore.reindex_metadata``."""

    processed: int = 0
    updated: int = 0
    skipped: int = 0
    warnings: list[str] = field(default_factory=list)
    ts_normalized: int = 0


@dataclass
class ChunkIngestResult:
    """Outcome of ``SearchStore.ingest_chunks``."""

    chunks_ingested: int
    needs_recompute: bool


@dataclass
class GraphRemoval:
    """Outcome of ``SearchStore.drop_collection_graph``."""

    collection: str
    dropped: int  # graph tables dropped; 0 is a normal answer


class StoreBusyError(Exception):
    """Raised when ``update_collection_meta``, ``locked_collection_meta``, ``locked_collection``,
    ``collection_writer``, ``ingest_chunks`` or ``delete_document`` cannot acquire the per-collection lock within
    ``INGEST_LOCK_TIMEOUT_S`` seconds (any other write may hold it: an ingest, a delete, a metadata reindex, ...).
    Its subclass :class:`StoreRebuildingError` is a chunk write refused during a model rebuild.

    REST callers translate this into HTTP 503 + ``Retry-After``; the MCP tools into ``code="store_busy"``.
    """

    def __init__(self, timeout_s: float, message: str | None = None) -> None:
        super().__init__(message or f"store busy: lock acquisition exceeded {timeout_s}s")
        self.timeout_s = timeout_s


#: Wire-facing text of every request refused because a collection is quarantined (``ModelSwitchStore.is_quarantined``).
QUARANTINED_DETAIL = (
    "store busy: a collection is unavailable because its embedding model change could not be undone; "
    "restart the server, or delete the collection and add it again"
)


class StoreRebuildingError(StoreBusyError):
    """A chunk write refused at once, without waiting for the lock: ``ModelSwitchStore.refuses_writes`` said so.

    A :class:`StoreBusyError` so every caller answers it as ``store_busy``; ``timeout_s`` is 0, nothing was waited for.
    Its subclass :class:`StoreQuarantinedError` is a refusal that no reindex ends.
    """

    def __init__(
        self,
        message: str = "store busy: a collection is being rebuilt for another embedding model; retry when its reindex ends",
    ) -> None:
        super().__init__(timeout_s=0.0, message=message)


class StoreQuarantinedError(StoreRebuildingError):
    """A read or write refused at once because a collection is quarantined: its model switch could not be undone.

    A :class:`StoreRebuildingError`, so whatever passes a rebuilding collection by passes this one by too.
    """

    def __init__(self) -> None:
        super().__init__(QUARANTINED_DETAIL)


#: Wire-facing text of every refused cross-namespace access (REST job error, MCP ``error``): fixed, so it names no
#: owner and reads the same whether the collection belongs to another namespace or is an orphan this one may not touch.
COLLECTION_UNAVAILABLE_DETAIL = "collection name is not available to this namespace"


class CollectionOwnershipError(Exception):
    """The caller's namespace may not write, drop or count *collection*: another namespace owns it.

    Ownership is the namespace of the collection's meta row. A collection with no meta row but a non-empty table (an
    orphan, e.g. what a crashed DELETE leaves) is ``default``-namespace data — the namespace ``list_collections``
    reports it under — so any other namespace is refused. An empty or absent table belongs to nobody: creating it
    is how ownership starts. ``str(exc)`` is :data:`COLLECTION_UNAVAILABLE_DETAIL`, never the owner; ``collection``
    and ``namespace`` (the caller's) are for the server log only.
    """

    def __init__(self, collection: str, namespace: str) -> None:
        super().__init__(COLLECTION_UNAVAILABLE_DETAIL)
        self.collection = collection
        self.namespace = namespace


class DocumentHidden(Exception):
    """``delete_document`` was given a ``visible_to`` namespace that may see none of the document's chunks.

    Nothing was removed. Raised rather than returning 0, so the caller runs no follow-up for a document it must not
    touch.
    """


@contextmanager
def _translate_read_errors(collection: str) -> Iterator[None]:
    """Turn any failure of a read into :class:`StoreReadError` (cause chained); an ownership refusal passes through."""
    try:
        yield
    except (CollectionOwnershipError, StoreQuarantinedError):
        raise
    except Exception as exc:
        raise StoreReadError(collection) from exc


def _sorted_chunk_ids(rows: pa.Table, *, open_only: bool) -> list[str]:
    """The ``chunk_id`` column of *rows* in ascending order; with *open_only*, only the rows whose ``acl`` is null."""
    import pyarrow.compute as pc

    chunk_ids = rows.column("chunk_id")
    if open_only:
        chunk_ids = chunk_ids.filter(pc.is_null(rows.column("acl")))
    return chunk_ids.take(pc.sort_indices(chunk_ids)).to_pylist()


def _visible_documents(rows: pa.Table, namespace: str) -> list[DocumentInfo]:
    """Group the chunk *rows* visible to *namespace* into one :class:`DocumentInfo` per ``doc_id``, in no order.

    A null ``indexed_at`` counts as ``""``, as ``decode_row_common_fields`` reads it. A table without the ``scopes`` or
    ``acl`` column has no tags and no hidden chunk.
    """
    names = rows.column_names
    absent: list[None] = [None] * rows.num_rows
    docs: dict[str, DocumentInfo] = {}
    scopes: dict[str, set[str]] = {}
    for doc_id, source_path, indexed_at, chunk_scopes, acl in zip(
        rows.column("doc_id").to_pylist(),
        rows.column("source_path").to_pylist(),
        rows.column("indexed_at").to_pylist(),
        rows.column("scopes").to_pylist() if "scopes" in names else absent,
        rows.column("acl").to_pylist() if "acl" in names else absent,
        strict=True,
    ):
        if not is_acl_allowed(acl, namespace):
            continue
        indexed_at = indexed_at or ""
        doc = docs.get(doc_id)
        if doc is None:
            doc = docs[doc_id] = DocumentInfo(
                doc_id=doc_id, source_path=source_path, chunk_count=0, indexed_at=indexed_at
            )
        else:
            doc.source_path = min(doc.source_path, source_path)
            doc.indexed_at = max(doc.indexed_at, indexed_at)
        doc.chunk_count += 1
        if chunk_scopes:
            scopes.setdefault(doc_id, set()).update(chunk_scopes)
    for doc_id, tags in scopes.items():
        docs[doc_id].scopes = sorted(tags)
    return list(docs.values())


def _expiring_documents(rows: pa.Table, namespace: str, now: str, cutoff: str) -> list[ExpiringDocumentInfo]:
    """Group the chunk *rows* visible to *namespace* by ``doc_id`` and keep the files dated at or before *cutoff*.

    Visibility and the smallest-path rule are those of :func:`_visible_documents`. The timestamps are fixed-width UTC,
    so string order is time order. A table without the ``acl`` column has no hidden chunk.
    """
    absent: list[None] = [None] * rows.num_rows
    docs: dict[str, ExpiringDocumentInfo] = {}
    for doc_id, source_path, expires_at, acl in zip(
        rows.column("doc_id").to_pylist(),
        rows.column("source_path").to_pylist(),
        rows.column("expires_at").to_pylist(),
        rows.column("acl").to_pylist() if "acl" in rows.column_names else absent,
        strict=True,
    ):
        if not is_acl_allowed(acl, namespace):
            continue
        doc = docs.get(doc_id)
        if doc is None:
            doc = docs[doc_id] = ExpiringDocumentInfo(
                doc_id=doc_id,
                source_path=source_path,
                earliest_expires_at="",
                expiring_chunk_count=0,
                chunk_count=0,
                overdue=False,
            )
        else:
            doc.source_path = min(doc.source_path, source_path)
        doc.chunk_count += 1
        if expires_at is not None and expires_at <= cutoff:
            if not doc.expiring_chunk_count or expires_at < doc.earliest_expires_at:
                doc.earliest_expires_at = expires_at
            doc.expiring_chunk_count += 1
    expiring = [doc for doc in docs.values() if doc.expiring_chunk_count]
    for doc in expiring:
        doc.overdue = doc.earliest_expires_at < now
    return expiring


class FTSIndexNotFoundError(RuntimeError):
    """Raised by ``optimize_fts`` when the collection has no FTS index.

    This signals that ``rebuild_fts_index()`` must be called first to create
    the initial index before incremental optimize operations can be used.
    """


class CollectionLockNotHeldError(RuntimeError):
    """Raised by ``update_collection_meta(meta, _locked_by_caller=True)`` and ``drop_collection_graph`` while the
    collection's ``lock_for`` lock is not held.

    A programming error, not a store failure: callers that map store failures to a response let it propagate.
    """


if TYPE_CHECKING:
    import lancedb
    import pyarrow as pa

    from archon_search.collection_meta import (
        CollectionMeta,
        DescriptionSource,
        DescriptionStoredStatus,
    )
    from archon_search.config import SearchConfig
    from archon_search.filters import SearchFilters

logger = logging.getLogger(__name__)

_CHUNK_ID_RE = re.compile(r"[a-f0-9]{64}-[0-9]{6}")  # matched with fullmatch: no trailing "\n"
_DOC_ID_RE = re.compile(r"[a-f0-9]{64}")  # matched with fullmatch: no trailing "\n"
_COLLECTION_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
_ARCHON_PREFIX = "_archon_"
_META_TABLE = "_archon_collection_meta"
# The most table names one startup "no meta row" warning lists; the count is always exact.
_ORPHAN_LOG_NAME_LIMIT = 20


def is_valid_collection_name(name: str) -> bool:
    """Whether *name* can be the name of a collection: what every store method validates before it touches a table."""
    return _COLLECTION_RE.fullmatch(name) is not None


def other_spelling_in(name: str, row_names: Collection[str], table_names: Collection[str]) -> str | None:
    """The spelling of *name* among the stored names when they hold it only in another letter case, else None."""
    if name in row_names or name in table_names:
        return None
    folded = name.casefold()
    return next((held for held in chain(row_names, table_names) if held.casefold() == folded), None)


_RRF_K = 60

_REINDEX_PROGRESS_INTERVAL = 200

# Mapping from ISO 639-1 codes (as produced by fasttext / stored in the language column)
# to the capitalized full English names accepted by LanceDB's FTS(language=...) parameter.
# LanceDB uses non-standard internal keys for a few languages (e.g. "du" for Dutch instead
# of ISO "nl", "gr" for Greek instead of ISO "el"). This map bridges those mismatches so
# that archon-search's stored ISO codes translate to valid LanceDB tokenizer names.
# Languages not present in this map fall back to the LanceDB default ("English" stemming).
_LANCEDB_TOKENIZER_MAP: dict[str, str] = {
    "ar": "Arabic",
    "da": "Danish",
    "nl": "Dutch",       # ISO 639-1; LanceDB internal key is "du"
    "en": "English",
    "fi": "Finnish",
    "fr": "French",
    "de": "German",
    "el": "Greek",       # ISO 639-1; LanceDB internal key is "gr"
    "hu": "Hungarian",
    "it": "Italian",
    "no": "Norwegian",
    "nb": "Norwegian",   # fasttext Bokmål → same LanceDB tokenizer
    "nn": "Norwegian",   # fasttext Nynorsk → same LanceDB tokenizer
    "pt": "Portuguese",
    "ro": "Romanian",
    "ru": "Russian",
    "es": "Spanish",
    "sv": "Swedish",
    "ta": "Tamil",
    "tr": "Turkish",
}

META_MAX_FIELDS = 50
_META_MAX_KEY_LEN = 256
_META_MAX_VAL_LEN = 4096

# Set to False if spike gate (c) failed (optimize() does not remove deleted rows from FTS).
# This constant is set manually after the spike (Task 1.1) and committed as part of C6.
FTS_OPTIMIZE_REMOVES_DELETED: bool = True  # Plan A; change to False if Plan B applies

# Schema version for _archon_collection_meta. Starts at 0 for D3 (infrastructure-only
# release; no new data migrations ship). Increment by 1 whenever a structural change is
# made to _meta_schema() or _schema() that must be applied per collection by an operator, and
# add a corresponding MigrationSpec entry to SearchStore._all_migrations().
# NOTE: this is not the rule the code has followed since E2a. Two kinds of change do NOT bump it:
#   - chunk-table-only structural changes (e.g. migrate_acl, which adds an acl column to
#     per-collection chunk tables);
#   - nullable columns added to _archon_collection_meta by a startup migration, which
#     _run_startup_migrations() applies at every server start (community_rebuild_job_id,
#     metadata_reindex_job_id, and description_source/description_status). The version-1
#     MigrationSpec entries (including migrate_default_ttl_seconds) stay valid for
#     POST /collections/{name}/migrate; migrate_default_ttl_seconds is now also a startup
#     migration, so for that spec the POST is a no-op.
STORE_SCHEMA_VERSION: int = 1

# Number of chunks processed between progress_cb calls in apply_rewrite_migration.
_MIGRATION_PROGRESS_INTERVAL: int = 100

# Batch size of prune_expired_chunks: the expired rows one pass reads, to avoid runaway scans on large collections.
_EXPIRING_SCAN_CEILING: int = 10_000

# ---------------------------------------------------------------------------
# SQL fragment helpers — defense-in-depth behind upstream identifier regexes.
# LanceDB 0.30.2 async delete()/count_rows() accept only str (no bind params),
# so we build safe fragments via _sql_quote_str from store_filters.
# ---------------------------------------------------------------------------


def _rrf_score(rank: int) -> float:
    return 1.0 / (_RRF_K + rank + 1)


def _centroid_sum_valid(
    centroid_sum: list[float] | None,
    embedding_dim: int,
    stored_model: str,
    writer_model: str,
) -> bool:
    """Return True iff centroid_sum is safe to use for incremental updates.

    All of the following must hold:
    - centroid_sum is not None
    - embedding_dim > 0
    - len(centroid_sum) == embedding_dim
    - stored_model == writer_model
    - every element is finite (no NaN, no inf)
    """
    if centroid_sum is None:
        return False
    if embedding_dim <= 0:
        return False
    if len(centroid_sum) != embedding_dim:
        return False
    if stored_model != writer_model:
        return False
    return all(math.isfinite(v) for v in centroid_sum)


def _stored_description_value(row: dict[str, Any], column: str, allowed: tuple[str, ...]) -> str | None:
    """The stored value of *column*, or None when it is NULL, empty, or outside the contract (logged)."""
    value = row.get(column) or None
    if value is not None and value not in allowed:
        logger.warning(
            "Unknown %s %r for collection %r — read as if unset", column, value, row.get("name")
        )
        return None
    return value


def _description_state(row: dict[str, Any]) -> tuple[DescriptionSource | None, DescriptionStoredStatus | None]:
    """Read ``description_source`` / ``description_status`` from a metadata row, with the legacy defaults (C3).

    A row that holds a description but carries no stored source or status (a legacy row, or a NULL from the
    startup migration) reads ``generated`` / ``ok``; a row without a description reads empty, except that a
    stored ``failed`` status is kept (a failed attempt on a collection with no description). A stored value
    outside the contract (a newer build after a rollback) reads as unset, so a writer never meets it.
    """
    has_description = bool(row["description"])
    source = _stored_description_value(row, "description_source", DESCRIPTION_SOURCES)
    status = _stored_description_value(row, "description_status", DESCRIPTION_STORED_STATUSES)
    return (
        source or (DESCRIPTION_SOURCE_GENERATED if has_description else None),
        status or (DESCRIPTION_STATUS_OK if has_description else None),
    )


def _description_state_columns(meta: CollectionMeta) -> dict[str, str]:
    """The two description-state keys of a metadata writer dict (empty string = none).

    ``pending`` is memory only and never stored; any value outside the contract is refused rather than written.
    """
    for column, value, allowed in (
        ("description_source", meta.description_source, DESCRIPTION_SOURCES),
        ("description_status", meta.description_status, DESCRIPTION_STORED_STATUSES),
    ):
        check_stored_description_value(column, value, allowed)
    return {
        "description_source": meta.description_source or "",
        "description_status": meta.description_status or "",
    }


def _log_stale_centroid(collection: str, meta: CollectionMeta) -> None:
    """Log that *meta*'s centroid cannot be maintained incrementally and a recompute is queued.

    A collection with no chunks and no centroid sum is the empty stub ``POST /collections`` writes
    (or one just emptied): it has no centroid yet by design, and each batch of its first ingest
    queues the same recompute, so that case logs at DEBUG. A collection that holds chunks but lost
    its centroid sum is a real anomaly: WARNING.
    """
    if meta.chunk_count == 0 and meta.centroid_sum is None:
        logger.debug("Collection %r has no centroid yet, recompute queued", collection)
    else:
        logger.warning("Collection %r centroid stale, recompute queued", collection)


async def _delete_legacy_null_namespace_meta(table: lancedb.table.AsyncTable, name: str) -> None:
    """Delete the pre-namespace meta row of collection *name* (``namespace IS NULL``), if one exists.

    Counted first because ``delete`` commits a table version even when its predicate matches
    nothing, and the meta table takes one write per ingested document: the no-op delete doubled
    its version, manifest and transaction files with nothing to reclaim them.
    """
    orphan_filter = _where_eq("name", name) + " AND namespace IS NULL"
    if await table.count_rows(orphan_filter):
        await table.delete(orphan_filter)


def _batch_vectors_valid(vectors: list[list[float]]) -> bool:
    """Return True iff every element in every vector is finite (no NaN, no inf).

    Empty vectors list returns True (vacuously all-finite).
    """
    return all(math.isfinite(v) for vec in vectors for v in vec)


def _has_missing_acl_provenance(chunks: list[ChunkRecord], has_acl_provenance_cols: bool) -> bool:
    """True if *chunks* carry ACL provenance data the schema has no column for.

    All-or-nothing: the schema is expected to have all 3 provenance columns or
    none — a partial-migration state that would silently drop data.
    """
    return not has_acl_provenance_cols and any(
        c.acl_source is not None or c.acl_sidecar_path is not None or c.acl_warning
        for c in chunks
    )


def elementwise_sum(vectors: list[list[float]]) -> list[float]:
    """Return element-wise sum of *vectors*.

    Returns [] for an empty list.  Raises ValueError if vectors have mixed
    dimensions.
    """
    if not vectors:
        return []
    dim = len(vectors[0])
    if any(len(v) != dim for v in vectors):
        raise ValueError("mixed-dimension vectors")
    return [sum(v[i] for v in vectors) for i in range(dim)]


def is_valid_chunk_id(chunk_id: object) -> bool:
    """Return whether *chunk_id* is a ``str`` of the ``<64 hex doc_id>-<6-digit index>`` form ``ingest_chunks`` accepts."""
    return isinstance(chunk_id, str) and _CHUNK_ID_RE.fullmatch(chunk_id) is not None


def is_valid_doc_id(doc_id: str) -> bool:
    """Whether *doc_id* is 64 lowercase hex characters: what every store method validates before it reads by it."""
    return _DOC_ID_RE.fullmatch(doc_id) is not None


def doc_id_for_source_path(source_path: Path | str) -> str:
    """Derive a document's ``doc_id`` from its source path.

    Contract: every code path that writes or deletes chunks by source path must derive the
    doc_id here, never on its own. The path is resolved first, non-strictly: a path that does
    not exist normalizes fine, and two spellings of the same document must not produce two
    doc_ids, or the chunks one writes become chunks the other can never delete. Resolution
    follows this host's symlinks, so the same string can map to different doc_ids on two hosts.
    ``resolve()`` makes blocking readlink/stat syscalls: async callers should offload this call
    (e.g. ``asyncio.to_thread``).
    """
    return hashlib.sha256(str(Path(source_path).resolve()).encode()).hexdigest()


def validate_metadata(metadata: dict[str, str]) -> None:
    """Validate metadata dict against size constraints.

    Raises ValueError if any constraint is violated.
    """
    if len(metadata) > META_MAX_FIELDS:
        raise ValueError(f"metadata exceeds max {META_MAX_FIELDS} fields (got {len(metadata)})")
    for key, value in metadata.items():
        if not isinstance(key, str):
            raise ValueError(f"metadata key must be a string (got {type(key).__name__})")  # noqa: TRY004 — documented contract: ValueError for any invalid metadata
        if not isinstance(value, str):
            raise ValueError(f"metadata value must be a string (got {type(value).__name__})")  # noqa: TRY004 — documented contract: ValueError for any invalid metadata
        if len(key) > _META_MAX_KEY_LEN:
            raise ValueError(f"metadata key too long: max {_META_MAX_KEY_LEN} chars (got {len(key)})")
        if len(value) > _META_MAX_VAL_LEN:
            raise ValueError(f"metadata value too long: max {_META_MAX_VAL_LEN} chars (got {len(value)})")


def validate_chunk_record(chunk: ChunkRecord) -> None:
    """Raise if ``ingest_chunks`` would fail its batch on *chunk*, whatever else the batch holds.

    Covers the ``chunk_id`` form, the metadata limits, the ``custom_score`` float conversion and the ``expires_at``
    ISO-8601 normalization. It checks by running ``_do_ingest``'s conversions and discarding their results, so the two
    must stay in step. Column types are not covered: pyarrow's handling of a non-str value in a string column depends
    on the rest of the batch, so callers passing untyped records check those themselves. Neither is the vector, whose
    length the table fixes.

    Raises:
        ValueError: a malformed ``chunk_id``, metadata over its limits or with a non-str key or value, or a
            ``custom_score`` / ``expires_at`` string that does not convert.
        TypeError: a non-dict metadata, or a ``custom_score`` / ``expires_at`` of a type that does not convert.
        OverflowError: an int ``custom_score`` too large for a float, or an ``expires_at`` that falls before year 1
            once converted to UTC (e.g. ``0001-01-01T00:00:00+05:00``).
    """
    if not is_valid_chunk_id(chunk.chunk_id):
        raise ValueError(f"malformed chunk_id: {chunk.chunk_id!r}")
    if not isinstance(chunk.metadata, dict):
        raise TypeError(f"metadata must be a dict (got {type(chunk.metadata).__name__})")
    validate_metadata(chunk.metadata)
    if chunk.custom_score is not None:
        float(chunk.custom_score)
    if chunk.expires_at is not None:
        if not isinstance(chunk.expires_at, (str, datetime)):
            raise TypeError(f"expires_at must be an ISO-8601 string (got {type(chunk.expires_at).__name__})")
        normalize_iso_utc(chunk.expires_at)


def parse_metadata(raw: str) -> dict[str, str]:
    """Parse a JSON string into a metadata dict. Returns empty dict on error.

    Coerces non-string values to strings and skips non-string keys to guard
    against corrupted stored data.
    """
    if not raw:
        return {}
    try:
        result = json.loads(raw)
        if not isinstance(result, dict):
            return {}
        return {str(k): str(v) for k, v in result.items() if isinstance(k, str)}
    except json.JSONDecodeError:
        return {}


def normalize_ingested_by(value: str | None) -> IngestedBy:
    """Normalize a stored ``ingested_by`` value at the read boundary.

    None / empty / legacy ``"archon-search-cli"`` → ``"cli"``.
    Canonical members pass through. Unknown values DEBUG-logged and coerced
    to ``"cli"`` defensively.
    """
    from archon_search.constants import INGESTED_BY_VALUES, LEGACY_INGESTED_BY

    if not value or value == LEGACY_INGESTED_BY:
        return "cli"
    if value in INGESTED_BY_VALUES:
        return cast(IngestedBy, value)
    logger.debug("unexpected stored ingested_by %r; coerced to 'cli'", value)
    return "cli"


class RowCommonFields(TypedDict):
    """Non-ACL fields decoded from a raw chunk row, ready to ``**``-splat into ``ScoredSearchCandidate``
    or ``ChunkRecord``."""

    file_type: str
    language: str
    indexed_at: str
    updated_at: str
    ingested_by: IngestedBy
    metadata: dict[str, str]


def decode_row_common_fields(row: dict[str, Any]) -> RowCommonFields:
    """Decode a raw chunk row's descriptive columns at the read boundary.

    Missing or null ``file_type`` / ``language`` / ``indexed_at`` decode to ``""``,
    ``metadata`` to ``{}`` (via ``parse_metadata``), ``ingested_by`` through
    ``normalize_ingested_by``, and ``updated_at`` falls back to ``indexed_at``.
    """
    indexed_at = row.get("indexed_at") or ""
    return RowCommonFields(
        file_type=row.get("file_type") or "",
        language=row.get("language") or "",
        indexed_at=indexed_at,
        updated_at=row.get("updated_at") or indexed_at,
        ingested_by=normalize_ingested_by(row.get("ingested_by")),
        metadata=parse_metadata(row.get("metadata") or "{}"),
    )


class RowAclFields(TypedDict):
    """ACL fields decoded from a raw chunk row, ready to ``**``-splat into ``ScoredSearchCandidate`` or ``ChunkRecord``."""

    acl: list[str] | None
    scopes: list[str] | None
    acl_source: str | None
    acl_sidecar_path: str | None
    acl_warning: list[str]


def decode_row_acl_fields(row: dict[str, Any]) -> RowAclFields:
    """Decode a raw chunk row's ACL, scope tags and ACL provenance at the read boundary.

    The read paths that build ``ScoredSearchCandidate`` / ``ChunkRecord``
    or export rows decode them here, so one stored row reads the same on each of them
    (aggregations such as ``list_documents`` read the raw columns). Missing or null columns (tables predating the ACL /
    TTL / G15 provenance migrations) decode to ``None``, except ``acl_warning``,
    which is always a list (storage collapses ``[]`` to null). Non-list ``acl`` /
    ``scopes`` / ``acl_warning`` values are treated as absent: LanceDB ``to_list``
    yields Python lists for list columns. The returned lists are copies of the row's.
    """
    raw_acl = row.get("acl")
    raw_scopes = row.get("scopes")
    # ACL provenance — added by G15 migrate_acl_provenance; null for pre-G15 rows
    raw_acl_warning = row.get("acl_warning")
    return RowAclFields(
        acl=list(raw_acl) if isinstance(raw_acl, list) else None,
        scopes=list(raw_scopes) if isinstance(raw_scopes, list) else None,
        acl_source=row.get("acl_source"),
        acl_sidecar_path=row.get("acl_sidecar_path"),
        acl_warning=list(raw_acl_warning) if isinstance(raw_acl_warning, list) else [],
    )


def row_to_scored_candidate(
    row: dict[str, Any], collection: str, breakdown: SearchScoreBreakdown,
) -> ScoredSearchCandidate:
    """Build a ``ScoredSearchCandidate`` from a raw LanceDB chunk row.

    The single row → candidate builder shared by the hybrid fuse step and every
    graph path, so the same stored row yields the same candidate everywhere except
    for *breakdown*. ``doc_id`` / ``chunk_id`` / ``text`` / ``source_path`` are
    required (``KeyError`` otherwise); every other field comes from
    ``decode_row_common_fields`` and ``decode_row_acl_fields``.
    """
    return ScoredSearchCandidate(
        doc_id=row["doc_id"],
        chunk_id=row["chunk_id"],
        text=row["text"],
        source_path=row["source_path"],
        score_breakdown=breakdown,
        collection=collection,
        **decode_row_common_fields(row),
        **decode_row_acl_fields(row),
    )


class SearchStore:
    """Async LanceDB store for chunked document embeddings."""

    def __init__(self, db_path: str | Path, config: SearchConfig | None = None) -> None:
        self._db_path = Path(db_path).expanduser()
        self._db: lancedb.db.AsyncConnection | None = None
        # Tags and expiry dates of files that have no chunks (``remember_file``).
        self._file_memory = FileMemoryTable(self._require_connected)
        # Switches a collection's vectors to another embedding model, all or nothing.
        self.model_switch = ModelSwitchStore(self)
        # Per-collection ingest/reindex lock map. Reads do not acquire any
        # lock — LanceDB handles read concurrency. Independent from
        # ``SearchCollectionSync._collection_locks``, which is keyed by the exact name.
        self._collection_locks: dict[str, asyncio.Lock] = {}
        # One full-text index maintenance of a collection at a time: see ``index_maintenance``.
        self._index_locks: KeyedLocks[str] = KeyedLocks()
        # Held while the shared metadata table is created: the per-collection locks do not cover it.
        self._meta_create_lock = asyncio.Lock()
        # Collections an MCP ingest or a sync (startup, POST /sync, watcher) is writing, with the number of writers each
        # (``collection_writer``).
        self._active_writers: dict[str, int] = {}
        # How often the description state of a collection changed in this process (``description_version``): bumped by
        # every guarded description write once its merge landed and by the delete of a meta row, never reset, so a memory
        # taken at one version cannot match again later. A name enters the map the first time a landed write or a row
        # delete touches it (one that finds no row adds nothing): one entry of about 150 bytes (a 64-character name, its
        # integer and the slot) per distinct collection name that ever had such a write or delete in this process, never
        # pruned (a dropped entry would restart at zero and a version remembered earlier could match again). Collection
        # churn under ever-new names grows it without bound, slowly; requests for names without a row do not.
        self._description_versions: dict[str, int] = {}
        # Stops a collection's background graph work (``MaintenanceLoop.stop_graph_work``, set by the server) before
        # ``drop_collection_graph`` removes its tables. None: there is nothing to stop.
        self.stop_graph_work: Callable[[str], Awaitable[None]] | None = None
        # The names of the configured folders (``set_reserved_collection_names``), exact and case-folded: empty in CLI
        # and eval.
        self._reserved_names: frozenset[str] = frozenset()
        self._reserved_folded: frozenset[str] = frozenset()
        self._ping_cache: tuple[float, bool] | None = None
        from archon_search.config import SearchConfig as _SearchConfig
        self._config: _SearchConfig = config if config is not None else _SearchConfig()

    def lock_for(self, collection: str) -> asyncio.Lock:
        """Lazily create and return the lock for *collection*, one for every letter case of the name."""
        key = collection.casefold()
        lock = self._collection_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._collection_locks[key] = lock
        return lock

    def description_version(self, collection: str) -> int:
        """How many times the description state of *collection* (its text, source and status: what a reader of the
        collection's ``description_status`` sees) changed in this process: a guarded description write landed (set, clear,
        import, generated text or recorded failure), or the collection's meta row was deleted. A vector-only change
        (reindex promotion, recompute repair) does not count; a table drop alone does not either, because the meta row,
        and with it the description state, survives it.

        Zero until the first change; it only grows, so a reader that remembered a version knows the row moved on when the
        number differs. In memory only (a restart starts from zero, as does everything that remembers a version).
        """
        return self._description_versions.get(collection, 0)

    def _bump_description_version(self, collection: str) -> None:
        self._description_versions[collection] = self.description_version(collection) + 1

    def discard_lock(self, collection: str) -> None:
        """Forget *collection*'s lock entry (no leak for a dropped collection); never one still in use.

        A lock is in use while held OR while a task waits on it: right after ``release()`` a woken
        waiter has not re-acquired yet (``locked()`` is False), so dropping the entry then would hand a
        later ``lock_for`` a second lock — two concurrent holders. ``asyncio.Lock`` exposes no public
        waiter count; ``_waiters`` (None or a deque that keeps each waiter's future until that waiter
        resumes) is the stdlib's own bookkeeping — private, verified on the supported CPython versions
        (3.13 in CI, 3.14, 3.15) and guarded by
        ``test_discard_lock_keeps_a_lock_a_woken_waiter_has_not_yet_acquired`` in ``tests/test_store_lock.py``.
        """
        key = collection.casefold()
        lock = self._collection_locks.get(key)
        if lock is not None and not lock.locked() and not lock._waiters:
            del self._collection_locks[key]

    def has_active_writer(self, collection: str) -> bool:
        """Whether a :meth:`collection_writer` block for *collection* is running (a plain read, any namespace)."""
        return collection in self._active_writers

    def _refuse_writes(self, collection: str) -> None:
        """Raise :class:`StoreRebuildingError` if *collection* takes no chunk write now, and its subclass
        :class:`StoreQuarantinedError` if it is quarantined."""
        self.model_switch.refuse_quarantined(collection)
        if self.model_switch.refuses_writes(collection):
            raise StoreRebuildingError

    @asynccontextmanager
    async def _chunk_write_lock(
        self,
        collection: str,
        *,
        wait_forever: bool = False,
        locked_by_caller: bool = False,
        writes: bool = True,
    ) -> AsyncIterator[None]:
        """Hold ``lock_for(collection)`` for a chunk write; every chunk writer takes the lock through this.

        It asks :meth:`_refuse_writes` before it waits, so the write fails at once, and again once it holds the
        lock: the mark is set under the lock, so a writer already queued for it would otherwise write after the mark.

        *wait_forever* waits without ``INGEST_LOCK_TIMEOUT_S`` (a long job is itself the holder others wait for),
        *locked_by_caller* takes no lock, and ``writes=False`` (a preview) is never refused.
        """
        if writes:
            self._refuse_writes(collection)
        if locked_by_caller:
            guard: AbstractAsyncContextManager[Any] = nullcontext()
        elif wait_forever:
            guard = self.lock_for(collection)
        else:
            guard = self.locked_collection(collection)
        async with guard:
            if writes:
                self._refuse_writes(collection)
            yield

    @asynccontextmanager
    async def locked_collection(self, collection: str) -> AsyncIterator[None]:
        """Hold ``lock_for(collection)`` for the block, so no other write of the collection interleaves.

        For a check-then-act on the collection (the sync's drop of a collection gone from the config, as
        ``DELETE /collections/{name}`` makes its own): a store call made inside the block must be told the lock is held
        (``_locked_by_caller=True``) — the lock is not reentrant. The lock is released however the block ends; a caller
        that dropped the collection then calls ``discard_lock`` (it keeps a lock a queued waiter still needs).

        Raises:
            ValueError: if *collection* is not a valid collection name (no lock entry is created).
            StoreBusyError: if the lock cannot be acquired within ``INGEST_LOCK_TIMEOUT_S``.
        """
        self._validate_collection(collection)
        lock = self.lock_for(collection)
        try:
            await asyncio.wait_for(lock.acquire(), timeout=INGEST_LOCK_TIMEOUT_S)
        except TimeoutError as e:
            raise StoreBusyError(timeout_s=INGEST_LOCK_TIMEOUT_S) from e
        try:
            yield
        finally:
            lock.release()

    @asynccontextmanager
    async def collection_writer(self, collection: str, namespace: str | None = None) -> AsyncIterator[None]:
        """Register the caller as a writer of *collection* for the whole block, so ``has_active_writer`` reports it.

        For a write that creates no job — an MCP ``ingest_file`` / ``ingest_directory``, a sync's write of the
        collection (startup, ``POST /sync``, filesystem watcher) — and so is invisible to
        ``JobStore.find_active_collection_job``. Such a write takes ``lock_for(collection)``
        only per store call, and ``DELETE /collections/{name}`` consults ``has_active_writer`` under that lock to
        refuse while one runs: it would otherwise drop the table and meta row, and the writer's next
        ``ensure_collection`` or meta upsert would re-create them.

        The registration is made under ``lock_for(collection)`` and the lock is released before the block runs (the
        pipeline locks per write and the lock is not reentrant), so a DELETE holding the lock either finished before
        the registration — the writer then creates its collection anew, as a first ingest does — or sees it. The
        registration is released however the block ends, a cancellation included. Writers of one collection are
        counted, not merged.

        *namespace* is the namespace the writer acts for: the collection must be accessible to it
        (:meth:`assert_collection_access`), checked under the lock before anything is registered. ``None`` skips the
        check, for the system writers (the startup sync, ``POST /sync`` and the filesystem watcher) that write each
        collection on behalf of its recorded owner; the store calls they make still check ownership with that
        owner's namespace.

        Raises:
            CollectionOwnershipError: if *namespace* may not write *collection* (another namespace owns it).
            ValueError: if *collection* is not a valid collection name (no lock entry is created).
            StoreBusyError: if the lock cannot be acquired within ``INGEST_LOCK_TIMEOUT_S``.
            StoreRebuildingError: at once, while *collection* refuses writes.
        """
        async with self._chunk_write_lock(collection):
            if namespace is not None:
                await self.assert_collection_access(collection, namespace)
            self._active_writers[collection] = self._active_writers.get(collection, 0) + 1
        try:
            yield
        finally:
            remaining = self._active_writers[collection] - 1
            if remaining:
                self._active_writers[collection] = remaining
            else:
                del self._active_writers[collection]

    @property
    def supports_incremental_fts_delete(self) -> bool:
        """True when ``table.optimize()`` removes deleted rows from FTS (Plan A).

        Returns ``False`` when the spike found that deleted rows remain in the FTS
        index after optimize (Plan B), meaning ``rebuild_fts_index`` must be used
        on the delete path to avoid phantom hits.

        Controlled by the module-level ``FTS_OPTIMIZE_REMOVES_DELETED`` constant.
        """
        return FTS_OPTIMIZE_REMOVES_DELETED

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------

    async def connect(self) -> None:
        """Open the LanceDB connection, creating the data directory if missing.

        Safe to call multiple times; each call replaces ``self._db`` and clears
        the ping cache. Not thread- or task-safe against concurrent calls.
        """

        def _import_lancedb_and_mkdir() -> Any:
            import lancedb

            ensure_private_dir(self._db_path)
            return lancedb

        self._ping_cache = None
        # Offloaded: the first `import lancedb` drags in pyarrow + a Rust extension
        # (100s of ms) and mkdir is a blocking syscall — neither may run on the loop.
        lancedb = await asyncio.to_thread(_import_lancedb_and_mkdir)
        self._db = await lancedb.connect_async(str(self._db_path), session=new_lance_session())

    async def disconnect(self) -> None:
        """Close the LanceDB connection and clear the ping cache.

        Safe to call when already disconnected — it is then a no-op.
        """
        self._ping_cache = None
        db = self._db
        self._db = None
        if db is not None:
            db.close()

    async def ping(self) -> bool:
        """Return True if the store is reachable, False otherwise.

        Uses an instance-level TTL cache (PING_TTL_SECONDS) to avoid hammering
        the storage backend. CancelledError propagates unchanged — cancellation
        does not write a stale False into the cache.
        """
        if self._db is None:
            return False
        now = time.monotonic()
        if self._ping_cache is not None and now - self._ping_cache[0] < PING_TTL_SECONDS:
            return self._ping_cache[1]
        try:
            result = await asyncio.wait_for(self._db.list_tables(), timeout=PING_TIMEOUT_SECONDS)
            _ = result.tables
            self._ping_cache = (time.monotonic(), True)
            return True
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — ping contract: any backend failure means "unreachable" (False)
            self._ping_cache = (time.monotonic(), False)
            return False

    # ------------------------------------------------------------------
    # Guard
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_collection(collection: str) -> None:
        if not is_valid_collection_name(collection):
            raise ValueError(
                f"Invalid collection name: {collection!r} — "
                "must start with alphanumeric, contain only [a-zA-Z0-9_-], max 64 chars"
            )

    def _require_connected(self) -> lancedb.db.AsyncConnection:
        if self._db is None:
            raise RuntimeError("SearchStore not connected")
        return self._db

    # ------------------------------------------------------------------
    # Schema helper
    # ------------------------------------------------------------------

    @staticmethod
    def _schema(embedding_dim: int) -> pa.Schema:
        import pyarrow as pa

        return pa.schema(
            [
                pa.field("doc_id", pa.utf8()),
                pa.field("chunk_id", pa.utf8()),
                pa.field("text", pa.utf8()),
                pa.field("vector", pa.list_(pa.float32(), embedding_dim)),
                pa.field("source_path", pa.utf8()),
                pa.field("indexed_at", pa.utf8()),
                # Extended metadata fields
                pa.field("file_type", pa.utf8()),
                pa.field("language", pa.utf8()),  # nullable via None → ""
                pa.field("metadata", pa.utf8()),   # JSON string
                pa.field("custom_score", pa.float32(), nullable=True),
                pa.field("ingested_by", pa.utf8()),
                pa.field("updated_at", pa.utf8()),
                pa.field("acl", pa.list_(pa.utf8()), nullable=True),
                pa.field("expires_at", pa.utf8(), nullable=True),
                pa.field("scopes", pa.list_(pa.utf8()), nullable=True),
                pa.field("acl_source", pa.utf8(), nullable=True),
                pa.field("acl_sidecar_path", pa.utf8(), nullable=True),
                pa.field("acl_warning", pa.list_(pa.utf8()), nullable=True),
            ]
        )

    @staticmethod
    def _meta_schema() -> pa.Schema:
        import pyarrow as pa

        return pa.schema(
            [
                pa.field("name", pa.utf8()),
                pa.field("description", pa.utf8()),
                pa.field("centroid_json", pa.utf8()),
                pa.field("description_embedding_json", pa.utf8()),
                pa.field("doc_count", pa.int64()),
                pa.field("chunk_count", pa.int64()),
                pa.field("active_embedding_model", pa.utf8()),
                pa.field("pending_embedding_model", pa.utf8(), nullable=True),
                pa.field("needs_reindex", pa.bool_(), nullable=True),
                pa.field("reindex_job_id", pa.utf8(), nullable=True),
                pa.field("community_rebuild_job_id", pa.utf8(), nullable=True),
                pa.field("metadata_reindex_job_id", pa.utf8(), nullable=True),
                pa.field("last_indexed", pa.utf8()),
                pa.field("last_described", pa.utf8()),
                pa.field("described_at_doc_count", pa.int64()),
                pa.field("namespace", pa.utf8()),
                pa.field("centroid_sum_json", pa.utf8(), nullable=True),
                pa.field("mutations_since_recompute", pa.int64(), nullable=True),
                pa.field("needs_recompute", pa.bool_(), nullable=True),
                pa.field("schema_version", pa.int64(), nullable=True),
                pa.field("default_ttl_seconds", pa.int64(), nullable=True),
                pa.field("description_source", pa.utf8(), nullable=True),
                pa.field("description_status", pa.utf8(), nullable=True),
            ]
        )

    # ------------------------------------------------------------------
    # Collection management
    # ------------------------------------------------------------------

    async def _owner_namespaces(self, db: lancedb.db.AsyncConnection, collection: str) -> set[str]:
        """The namespaces holding a meta row for *collection*: empty for a collection with none (new, or an orphan).

        Reads only the ``name`` and ``namespace`` columns of the rows named *collection*: this runs on every ownership
        check, and the other columns (centroid, centroid sum, description embedding) are large JSON strings.
        """
        table = await self._open_meta_table(db)
        if table is None:
            return set()
        schema_names = (await table.schema()).names
        # A meta table from before the namespace column existed has none: every row of it is ``default``'s.
        columns = [column for column in ("name", "namespace") if column in schema_names]
        rows = await table.query().select(columns).where(_where_eq("name", collection)).to_list()
        return {row.get("namespace") or DEFAULT_NAMESPACE for row in rows}

    async def collection_owners(self, name: str) -> set[str]:
        """Every namespace holding a meta row for *name*; empty for none.

        Raises:
            RuntimeError: if the store is not connected.
            ValueError: if *name* is invalid.
        """
        self._validate_collection(name)
        return await self._owner_namespaces(self._require_connected(), name)

    async def _require_collection_access(
        self, db: lancedb.db.AsyncConnection, collection: str, namespace: str
    ) -> set[str]:
        """Raise :class:`CollectionOwnershipError` unless *namespace* may write or drop *collection*.

        The one ownership rule every shared write path goes through (see :class:`CollectionOwnershipError`): a
        meta row names the owner; without one, a non-empty table is ``default``-namespace data and an empty or
        absent one is free to claim. A name taken in another letter case (:meth:`other_spelling`) is nobody's.

        Returns the namespaces holding a meta row for *collection*; empty means nobody owns it yet (a writer that
        goes on to write rows must record its claim first, see :meth:`ingest_chunks`).
        """
        _validate_namespace(namespace)
        owners = await self._owner_namespaces(db, collection)
        if owners:
            if namespace not in owners:
                logger.warning(
                    "namespace %r refused access to collection %r owned by another namespace", namespace, collection
                )
                raise CollectionOwnershipError(collection, namespace)
            return owners
        spelling = await self.other_spelling(collection)
        if spelling is not None:
            logger.warning(
                "namespace %r refused access to collection %r: the name is taken as %r", namespace, collection, spelling
            )
            raise CollectionOwnershipError(collection, namespace)
        if namespace == DEFAULT_NAMESPACE:
            return owners
        try:
            table = await db.open_table(collection)
        except ValueError:
            return owners  # no table yet: this namespace is creating the collection
        if await table.count_rows() > 0:
            logger.warning(
                "namespace %r refused access to collection %r: it has rows but no meta row (orphan)",
                namespace, collection,
            )
            raise CollectionOwnershipError(collection, namespace)
        return owners

    async def other_spelling(self, collection: str) -> str | None:
        """The name *collection* is already taken by in another letter case, or None.

        None when *collection* itself has a meta row or a table: a case-sensitive filesystem may hold both. Otherwise a
        second spelling is refused: on a case-insensitive one (macOS) the two share one LanceDB table.

        Raises:
            RuntimeError: if the store is not connected.
        """
        db = self._require_connected()
        return other_spelling_in(collection, await self._meta_names(db), await list_all_table_names(db))

    async def _meta_names(self, db: lancedb.db.AsyncConnection) -> set[str]:
        """The names holding a meta row in any namespace."""
        table = await self._open_meta_table(db)
        rows = [] if table is None else await table.query().select(["name"]).to_list()
        return {row["name"] for row in rows}

    async def table_names(self) -> list[str]:
        """Every table name, the internal ones included.

        Raises:
            RuntimeError: if the store is not connected.
        """
        return await list_all_table_names(self._require_connected())

    async def assert_collection_access(self, collection: str, namespace: str) -> None:
        """Raise :class:`CollectionOwnershipError` unless *namespace* may write *collection* (a lock-free, early check).

        For an edge (an ingest job, an MCP tool, an import) that wants to refuse before it parses, embeds or
        reads anything. It does not replace the checks ``ingest_chunks``, ``delete_document`` and
        ``drop_collection`` make under the collection lock: those are what keep a concurrent claim from slipping in.

        Raises:
            CollectionOwnershipError: if another namespace owns *collection*.
            RuntimeError: if the store is not connected.
            ValueError: if *collection* or *namespace* is invalid.
        """
        self._validate_collection(collection)
        await self._require_collection_access(self._require_connected(), collection, namespace)

    def set_reserved_collection_names(self, names: Iterable[str]) -> None:
        """Replace the names only ``default`` may create a collection under: those of the configured folders.

        Set by the server at startup and with every change of its config lists.
        """
        self._reserved_names = frozenset(names)
        self._reserved_folded = frozenset(name.casefold() for name in self._reserved_names)

    def is_reserved_from(self, collection: str, namespace: str) -> bool:
        """Whether *collection* is a configured folder's name that *namespace* may not create.

        Names are compared case-folded: on a case-insensitive filesystem (macOS) ``DOCS`` and ``docs`` are one chunk
        table. ``default`` may create only the exact name of a folder, any other namespace no spelling of it.
        """
        if collection.casefold() not in self._reserved_folded:
            return False
        return namespace != DEFAULT_NAMESPACE or collection not in self._reserved_names

    async def _require_collection_creation(
        self, db: lancedb.db.AsyncConnection, collection: str, namespace: str
    ) -> set[str]:
        """:meth:`_require_collection_access`, for a path that can create a collection.

        It also refuses a name reserved from *namespace* (:meth:`is_reserved_from`) that no namespace has stored (no
        meta row): that name belongs to the configured folder's future collection. ``default`` may still write a table
        it already holds under another spelling. Reads, drops and graph removal do not use it.
        """
        owners = await self._require_collection_access(db, collection, namespace)
        if (
            not owners
            and self.is_reserved_from(collection, namespace)
            and not (namespace == DEFAULT_NAMESPACE and collection in await list_all_table_names(db))
        ):
            logger.warning(
                "namespace %r refused a new collection %r: the name is a configured folder's", namespace, collection
            )
            raise CollectionOwnershipError(collection, namespace)
        return owners

    async def assert_collection_creatable(self, collection: str, namespace: str) -> None:
        """:meth:`assert_collection_access` for an edge that may create *collection* (a lock-free, early check).

        Raises:
            CollectionOwnershipError: if another namespace owns *collection*, or it is a configured folder's name with
                nothing stored that is reserved from *namespace* (:meth:`is_reserved_from`).
            RuntimeError: if the store is not connected.
            ValueError: if *collection* or *namespace* is invalid.
        """
        self._validate_collection(collection)
        await self._require_collection_creation(self._require_connected(), collection, namespace)

    async def ensure_collection(
        self, collection: str, embedding_dim: int, namespace: str = DEFAULT_NAMESPACE
    ) -> None:
        """Create the LanceDB table for *collection* if it does not already exist.

        Idempotent: a pre-existing table with the same name is left untouched, even if its embedding dimension
        differs, and no lock is taken. Another namespace's collection and a reserved name are refused
        (:meth:`assert_collection_creatable`) — before anything is created, so a refusal changes nothing. The check is
        lock-free: this call writes no row, and the writers that do re-check under the lock.

        A missing table is created under ``lock_for(collection)``, after :meth:`drop_orphan_graph`: whatever graph
        tables the name holds then belong to an earlier collection. A failed removal is logged and the table is
        created anyway. The caller holds no lock of the collection (it is not reentrant).

        Raises:
            CollectionOwnershipError: if *namespace* may not create or write *collection*.
            RuntimeError: if the store is not connected.
            StoreBusyError: if the table is missing and the lock cannot be acquired within ``INGEST_LOCK_TIMEOUT_S``.
            ValueError: if *collection* is not a valid collection name.
        """
        self._validate_collection(collection)
        db = self._require_connected()
        await self._require_collection_creation(db, collection, namespace)
        if collection in await list_all_table_names(db):
            return
        async with self.locked_collection(collection):
            # Again under the lock: another spelling of the name may have been created while waiting for it.
            await self._require_collection_creation(db, collection, namespace)
            try:
                await self.drop_orphan_graph(collection)
            except Exception:
                logger.warning(
                    "Failed to remove old graph data of collection %r; creating it anyway", collection, exc_info=True
                )
            await db.create_table(
                collection,
                schema=self._schema(embedding_dim),
                exist_ok=True,
            )

    async def drop_collection(self, name: str, *, namespace: str, _locked_by_caller: bool = False) -> None:
        """Drop a LanceDB table by name; only the namespace that owns it may.

        Parameters
        ----------
        namespace:
            The caller's namespace. An orphan table (rows, no meta row) is dropped only by ``default``.
        _locked_by_caller:
            When True, assumes ``lock_for(name)`` is already held by the caller
            and skips acquiring it internally (the lock is not reentrant). The
            lock entry is then kept: the caller calls ``discard_lock(name)``
            after releasing it.

        Raises:
            CollectionOwnershipError: if another namespace owns *name*; nothing is dropped.
            RuntimeError: if the store is not connected.
            KeyError: if *name* does not exist in LanceDB.
        """
        db = self._require_connected()
        # The existence check and the drop must be atomic: without the lock a
        # concurrent drop/rename/ingest can interleave at the awaits.
        lock = None if _locked_by_caller else self.lock_for(name)
        if lock is not None:
            await lock.acquire()
        try:
            await self._require_collection_access(db, name, namespace)
            names: list[str] = await list_all_table_names(db)
            if name not in names:
                self.model_switch.lift_quarantine(name)
                raise KeyError(name)
            await db.drop_table(name)
            self.model_switch.lift_quarantine(name)
            await self._file_memory.forget_collection(name)
        finally:
            if lock is not None:
                lock.release()
                # Avoid leaking lock entries for dropped (or missing) collections. Only
                # after the release, and discard_lock keeps a lock a waiter still queues
                # on; a caller holding the lock discards the entry itself once it releases.
                self.discard_lock(name)

    async def drop_collection_graph(self, collection: str) -> GraphRemoval:
        """Drop every graph table of *collection*: all namespaces and the tables of releases without namespaces.

        The caller holds ``lock_for(collection)``. The collection's background graph work is stopped first
        (:attr:`stop_graph_work`), as it would re-create the tables. It goes through this store's own connection, so it
        works with the graph off or the ``GraphStore`` not connected. Only exact names match
        (``graph_tables_of_collection``); a name that cannot have graph tables drops none.

        A drop that fails leaves the graph work stopped: its pending runs are lost until the next trigger (an ingest or
        a maintenance pass) schedules them again. Accepted.

        Raises:
            CollectionLockNotHeldError: if ``lock_for(collection)`` is not held; nothing is stopped or dropped.
            RuntimeError: if the store is not connected.
            ValueError: if *collection* is not a valid collection name.
        """
        self._validate_collection(collection)
        db = self._require_connected()
        if not self.lock_for(collection).locked():
            raise CollectionLockNotHeldError(f"drop_collection_graph({collection!r}) needs lock_for({collection!r})")
        if self.stop_graph_work is not None:
            await self.stop_graph_work(collection)
        tables = graph_tables_of_collection(await list_all_table_names(db), collection)
        for table in tables:
            await db.drop_table(table)
        return GraphRemoval(collection, len(tables))

    async def drop_orphan_graph(self, collection: str) -> GraphRemoval:
        """:meth:`drop_collection_graph` when *collection* has no chunk table, else nothing is dropped.

        The caller holds ``lock_for(collection)``, so no writer creates the table meanwhile; graph data is written only
        after the chunk table exists, so nothing a current writer wrote can go.

        Raises:
            CollectionLockNotHeldError: if the table is missing and ``lock_for(collection)`` is not held.
            RuntimeError: if the store is not connected.
            ValueError: if *collection* is not a valid collection name.
        """
        self._validate_collection(collection)
        if collection in await list_all_table_names(self._require_connected()):
            return GraphRemoval(collection, 0)
        return await self.drop_collection_graph(collection)

    async def rename_collection(self, old: str, new: str) -> None:
        """Rename a LanceDB table from *old* to *new*.

        The caller is responsible for ensuring *new* does not conflict with an
        existing collection before calling this method.

        Raises:
            RuntimeError: if the store is not connected.
            KeyError: if *old* does not exist in LanceDB.
            ValueError: if *new* already exists in LanceDB, if a collection other
                than *old* holds it in another letter case, or if *new* is not a
                valid collection name.
            NotImplementedError: if the installed LanceDB version lacks ``rename_table``.
        """
        self._validate_collection(new)
        db = self._require_connected()
        # The existence/conflict check and the rename must be atomic: without the
        # lock a concurrent drop/rename/ingest can interleave at the awaits.
        async with self.lock_for(old):
            names: list[str] = await list_all_table_names(db)
            if old not in names:
                raise KeyError(old)
            folded = new.casefold()
            held = chain(await self._meta_names(db), names)
            if new in names or any(name != old and name.casefold() == folded for name in held):
                raise ValueError(f"Target collection already exists: {new!r}")
            try:
                await db.rename_table(old, new)
            except (AttributeError, NotImplementedError) as exc:
                raise NotImplementedError(
                    "rename_table not available; use copy-ingest + drop"
                ) from exc

    async def list_collections(self) -> list[CollectionInfo]:
        """Return summary info for every user-facing collection.

        Skips internal (``_ARCHON_PREFIX``-prefixed) tables. A collection that
        raises while being inspected is logged and omitted from the result
        rather than failing the whole call.

        Raises:
            RuntimeError: if the store is not connected.
        """
        db = self._require_connected()
        all_names: list[str] = await list_all_table_names(db)
        names = [n for n in all_names if not n.startswith(_ARCHON_PREFIX)]
        all_meta = await self.get_all_collections_meta()
        meta_by_name = {m.name: m for m in all_meta}
        result: list[CollectionInfo] = []
        for name in names:
            try:
                table = await db.open_table(name)
                chunk_count = await table.count_rows()
                # count distinct doc_ids via Arrow column (avoids materializing dicts)
                arrow_table = await table.query().select(["doc_id"]).to_arrow()
                doc_count = len(arrow_table.column("doc_id").unique())
                meta = meta_by_name.get(name)
                namespace = meta.namespace if meta else DEFAULT_NAMESPACE
                result.append(CollectionInfo(name=name, doc_count=doc_count, chunk_count=chunk_count, namespace=namespace))
            except (RuntimeError, ValueError, OSError) as exc:
                logger.warning("Could not inspect collection %s: %s", name, exc)
        return result

    # ------------------------------------------------------------------
    # Collection metadata
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_meta(row: dict[str, Any]) -> CollectionMeta:
        from archon_search.collection_meta import CollectionMeta

        try:
            centroid = json.loads(row["centroid_json"]) if row["centroid_json"] else None
        except json.JSONDecodeError:
            logger.warning("Malformed centroid_json for collection %r — centroid set to None", row.get("name"))
            centroid = None
        raw_emb = row.get("description_embedding_json", "")
        description_embedding: list[float] | None = None
        if raw_emb:
            try:
                parsed = json.loads(raw_emb)
                if not isinstance(parsed, list) or any(
                    type(x) not in (int, float) or not math.isfinite(x) for x in parsed
                ):
                    logger.warning(
                        "Malformed description_embedding_json for collection %r — description_embedding set to None",
                        row.get("name"),
                    )
                else:
                    description_embedding = [float(x) for x in parsed]
            except json.JSONDecodeError:
                logger.warning(
                    "Malformed description_embedding_json for collection %r — description_embedding set to None",
                    row.get("name"),
                )
        last_indexed = datetime.fromisoformat(row["last_indexed"]) if row["last_indexed"] else None
        last_described = datetime.fromisoformat(row["last_described"]) if row["last_described"] else None
        raw_described_at: int = row["described_at_doc_count"]
        described_at = None if raw_described_at < 0 else raw_described_at
        raw_cs = row.get("centroid_sum_json", "")
        centroid_sum: list[float] | None = None
        if raw_cs:
            try:
                parsed = json.loads(raw_cs)
                if not isinstance(parsed, list) or any(
                    type(x) not in (int, float) or not math.isfinite(x) for x in parsed
                ):
                    logger.warning(
                        "Malformed centroid_sum_json for collection %r — centroid_sum set to None",
                        row.get("name"),
                    )
                else:
                    centroid_sum = [float(x) for x in parsed]
            except json.JSONDecodeError:
                logger.warning(
                    "Malformed centroid_sum_json for collection %r — centroid_sum set to None",
                    row.get("name"),
                )
                centroid_sum = None
        mutations_since_recompute = int(row.get("mutations_since_recompute") or 0)
        needs_recompute = bool(row.get("needs_recompute") or False)
        schema_version = int(row.get("schema_version") or 0)
        raw_default_ttl = row.get("default_ttl_seconds")
        default_ttl_seconds = int(raw_default_ttl) if raw_default_ttl is not None else None
        description_source, description_status = _description_state(row)
        return CollectionMeta(
            name=row["name"],
            description=row["description"] if row["description"] else None,
            centroid=centroid,
            centroid_sum=centroid_sum,
            mutations_since_recompute=mutations_since_recompute,
            needs_recompute=needs_recompute,
            doc_count=row["doc_count"],
            chunk_count=row["chunk_count"],
            active_embedding_model=row["active_embedding_model"] if row.get("active_embedding_model") is not None else row.get("embedding_model", ""),
            pending_embedding_model=row.get("pending_embedding_model") or None,
            needs_reindex=bool(row.get("needs_reindex") or False),
            reindex_job_id=row.get("reindex_job_id") or None,
            community_rebuild_job_id=row.get("community_rebuild_job_id") or None,
            metadata_reindex_job_id=row.get("metadata_reindex_job_id") or None,
            last_indexed=last_indexed,
            last_described=last_described,
            described_at_doc_count=described_at,
            namespace=row.get("namespace") or DEFAULT_NAMESPACE,
            description_embedding=description_embedding,
            schema_version=schema_version,
            default_ttl_seconds=default_ttl_seconds,
            description_source=description_source,
            description_status=description_status,
        )

    async def get_collection_meta(self, name: str, namespace: str = DEFAULT_NAMESPACE) -> CollectionMeta | None:
        """Return the metadata row for (*name*, *namespace*), or None if absent.

        Also returns None if the shared metadata table has never been created
        (e.g. a fresh store with no collections yet).

        Raises:
            RuntimeError: if the store is not connected.
            ValueError: if *name* or *namespace* is invalid.
        """
        self._validate_collection(name)
        _validate_namespace(namespace)
        table = await self._open_meta_table(self._require_connected())
        if table is None:
            return None
        # Fetch all rows and filter in Python to avoid SQL injection concerns
        rows = await table.query().to_list()
        matching = [
            r for r in rows
            if r["name"] == name and (r.get("namespace") or DEFAULT_NAMESPACE) == namespace
        ]
        if not matching:
            return None
        return self._row_to_meta(matching[0])

    async def delete_collection_meta(self, name: str, namespace: str) -> None:
        """Delete the metadata row for (*name*, *namespace*), if any.

        A no-op if the shared metadata table does not exist yet, or if no row
        matches — this method never raises for "nothing to delete". Only a delete that removed a row moves the
        collection's ``description_version`` (a no-op leaves the description state as it was).

        Raises:
            RuntimeError: if the store is not connected.
            ValueError: if *name* or *namespace* is invalid.
        """
        self._validate_collection(name)
        _validate_namespace(namespace)
        table = await self._open_meta_table(self._require_connected())
        if table is None:
            return
        # name validated by _COLLECTION_RE, namespace by _validate_namespace; _where_eq is defense-in-depth
        row_filter = _where_eq("name", name) + " AND " + _where_eq("namespace", namespace)
        if not await table.count_rows(row_filter):
            return  # nothing to delete: the description state did not change (and a delete would commit a table version)
        await table.delete(row_filter)
        self._bump_description_version(name)

    async def get_all_collections_meta(self) -> list[CollectionMeta]:
        """Return every collection's metadata row across all namespaces.

        Returns an empty list if the shared metadata table has never been
        created (e.g. a fresh store with no collections yet).

        Raises:
            RuntimeError: if the store is not connected.
        """
        table = await self._open_meta_table(self._require_connected())
        if table is None:
            return []
        rows = await table.query().to_list()
        return [self._row_to_meta(row) for row in rows]

    async def migrate_namespace(self) -> None:
        """Idempotent: adds namespace column to _archon_collection_meta if absent."""
        db = self._require_connected()
        all_names: list[str] = await list_all_table_names(db)
        if _META_TABLE not in all_names:
            return
        table = await db.open_table(_META_TABLE)
        schema_names = (await table.schema()).names
        if "namespace" in schema_names:
            return
        try:
            await table.add_columns({"namespace": _sql_quote_str(DEFAULT_NAMESPACE)})
            logger.info("namespace migration: added namespace column to %s", _META_TABLE)
        except Exception as exc:
            if "already exists" in str(exc).lower():
                logger.warning("Concurrent migration: namespace column already added — %s", exc)
                return
            raise

    async def migrate_description_embedding(self) -> None:
        """Idempotent: adds description_embedding_json column to _archon_collection_meta if absent."""
        db = self._require_connected()
        all_names: list[str] = await list_all_table_names(db)
        if _META_TABLE not in all_names:
            return
        table = await db.open_table(_META_TABLE)
        schema_names = (await table.schema()).names
        if "description_embedding_json" in schema_names:
            return
        try:
            await table.add_columns({"description_embedding_json": "''"})
            logger.info(
                "description_embedding migration: added description_embedding_json column to %s", _META_TABLE
            )
        except Exception as exc:
            if "already exists" in str(exc).lower():
                logger.warning(
                    "Concurrent migration: description_embedding_json column already added — %s", exc
                )
                return
            raise

    async def migrate_centroid_sum(self) -> None:
        """Idempotent: adds centroid_sum_json, mutations_since_recompute, needs_recompute columns to _archon_collection_meta if absent."""
        db = self._require_connected()
        all_names: list[str] = await list_all_table_names(db)
        if _META_TABLE not in all_names:
            return
        table = await db.open_table(_META_TABLE)
        schema_names = (await table.schema()).names
        _B5_COLUMNS = [
            ("centroid_sum_json", "cast('' as string)"),
            ("mutations_since_recompute", "cast(0 as bigint)"),
            ("needs_recompute", "cast(false as boolean)"),
        ]
        if all(col in schema_names for col, _ in _B5_COLUMNS):
            return
        added = []
        for col, default in _B5_COLUMNS:
            if col in schema_names:
                continue
            try:
                await table.add_columns({col: default})
                added.append(col)
            except RuntimeError as exc:
                if "already exists" in str(exc).lower():
                    logger.warning("Concurrent migration: %s already added — %s", col, exc)
                else:
                    raise
        if added:
            logger.info("centroid_sum migration: added %s to %s", added, _META_TABLE)

    async def migrate_per_collection_model(self) -> None:
        """Idempotent 3-state crash-recovery migration for per-collection embedding model columns.

        State (a): embedding_model present, active_embedding_model absent
            → copy embedding_model values into active_embedding_model, add C1 extra columns.
        State (b): active_embedding_model present, but one or more C1 extra columns absent
            → add only the missing C1 extra columns (no rename).
        State (c): all four columns present → no-op.
        """
        _C1_EXTRA_COLUMNS = [
            ("pending_embedding_model", "cast('' as string)"),
            ("needs_reindex", "cast(false as boolean)"),
            ("reindex_job_id", "cast('' as string)"),
        ]
        db = self._require_connected()
        all_names: list[str] = await list_all_table_names(db)
        if _META_TABLE not in all_names:
            return
        table = await db.open_table(_META_TABLE)
        schema_names = (await table.schema()).names

        has_active = "active_embedding_model" in schema_names
        has_old = "embedding_model" in schema_names
        c1_extra_present = all(col in schema_names for col, _ in _C1_EXTRA_COLUMNS)

        if has_active and c1_extra_present:
            # State (c): fully migrated
            return

        if not has_active:
            # State (a): copy embedding_model values into active_embedding_model
            try:
                await table.add_columns({"active_embedding_model": "''"})
            except RuntimeError as exc:
                if "already exists" in str(exc).lower():
                    logger.warning("Concurrent migration: active_embedding_model already added — %s", exc)
                else:
                    raise

            rows = await table.query().to_list()
            for row in rows:
                original_model = row.get("embedding_model", "")
                name = row["name"]
                namespace_val = row.get("namespace") or DEFAULT_NAMESPACE  # a pre-namespace row's NULL is ``default``
                # Delete the row (use same delete pattern as _do_write_meta_unlocked)
                ns_predicate = _where_eq("namespace", namespace_val)
                if namespace_val == DEFAULT_NAMESPACE:
                    ns_predicate = f"({ns_predicate} OR namespace IS NULL)"
                await table.delete(_where_eq("name", name) + " AND " + ns_predicate)
                # Re-insert with active_embedding_model set to original value
                new_row = dict(row)
                new_row["active_embedding_model"] = original_model
                await table.add([new_row])

            if has_old:
                try:
                    await table.drop_columns(["embedding_model"])
                except Exception as exc:  # noqa: BLE001 — column drop is best-effort cleanup; any lancedb failure is logged
                    logger.warning("migrate_per_collection_model: could not drop embedding_model column — %s", exc)

            logger.info("per_collection_model migration (state a): renamed embedding_model → active_embedding_model in %s", _META_TABLE)

        # States (a) and (b): add missing C1 extra columns
        # Refresh schema after potential state-a changes
        table = await db.open_table(_META_TABLE)
        schema_names = (await table.schema()).names
        added = []
        for col, default in _C1_EXTRA_COLUMNS:
            if col in schema_names:
                continue
            try:
                await table.add_columns({col: default})
                added.append(col)
            except RuntimeError as exc:
                if "already exists" in str(exc).lower():
                    logger.warning("Concurrent migration: %s already added — %s", col, exc)
                else:
                    raise
        if added:
            logger.info("per_collection_model migration: added %s to %s", added, _META_TABLE)

    async def migrate_acl(self) -> None:
        """Idempotent: adds acl column (list<utf8>, nullable) to each chunk table that lacks it.

        Scans _archon_collection_meta to enumerate all known collections, then
        for each one opens the chunk table and adds the acl column if absent.
        Safe to call multiple times (concurrent-startup RuntimeError is caught and logged).
        """
        db = self._require_connected()
        all_names: list[str] = await list_all_table_names(db)
        if _META_TABLE not in all_names:
            return
        meta_table = await db.open_table(_META_TABLE)
        rows = await meta_table.query().to_list()
        import pyarrow as pa

        collection_names = [r["name"] for r in rows]
        acl_field = pa.field("acl", pa.list_(pa.utf8()), nullable=True)
        for name in collection_names:
            if name not in all_names:
                continue
            try:
                table = await db.open_table(name)
                schema_names = (await table.schema()).names
                if "acl" in schema_names:
                    continue
                await table.add_columns(acl_field)
                logger.info("acl migration: added acl column to chunk table %r", name)
            except RuntimeError as exc:
                if "already exists" in str(exc).lower():
                    logger.warning("Concurrent acl migration for %r: column already added — %s", name, exc)
                else:
                    logger.warning("acl migration: skipping %r due to RuntimeError — %s", name, exc)

    async def migrate_expires_at_and_scopes(self) -> None:
        """Idempotent: adds expires_at (utf8|null) and scopes (list<utf8>|null) to each chunk table."""
        import pyarrow as pa

        db = self._require_connected()
        all_names: list[str] = await list_all_table_names(db)
        if _META_TABLE not in all_names:
            return
        meta_table = await db.open_table(_META_TABLE)
        rows = await meta_table.query().to_list()
        collection_names = [r["name"] for r in rows]
        expires_at_field = pa.field("expires_at", pa.utf8(), nullable=True)
        scopes_field = pa.field("scopes", pa.list_(pa.utf8()), nullable=True)
        for name in collection_names:
            if name not in all_names:
                continue
            table = await db.open_table(name)
            schema = await table.schema()
            schema_names = schema.names
            if "expires_at" not in schema_names:
                try:
                    await table.add_columns(expires_at_field)
                    logger.info("E2a migration: added expires_at column to chunk table %r", name)
                except RuntimeError as exc:
                    if "already exists" in str(exc).lower():
                        logger.warning("Concurrent E2a migration for %r: expires_at already added — %s", name, exc)
                    else:
                        logger.warning("E2a migration: skipping expires_at for %r due to RuntimeError — %s", name, exc)
            if "scopes" not in schema_names:
                try:
                    await table.add_columns(scopes_field)
                    logger.info("E2a migration: added scopes column to chunk table %r", name)
                except RuntimeError as exc:
                    if "already exists" in str(exc).lower():
                        logger.warning("Concurrent E2a migration for %r: scopes already added — %s", name, exc)
                    else:
                        logger.warning("E2a migration: skipping scopes for %r due to RuntimeError — %s", name, exc)

    async def migrate_default_ttl_seconds(self) -> None:
        """Idempotent: adds default_ttl_seconds (int64|null) to _archon_collection_meta."""
        import pyarrow as pa

        db = self._require_connected()
        all_names: list[str] = await list_all_table_names(db)
        if _META_TABLE not in all_names:
            return
        table = await db.open_table(_META_TABLE)
        schema = await table.schema()
        if "default_ttl_seconds" in schema.names:
            return
        try:
            await table.add_columns(pa.field("default_ttl_seconds", pa.int64(), nullable=True))
            logger.info("E2a migration: added default_ttl_seconds column to %s", _META_TABLE)
        except RuntimeError as exc:
            if "already exists" in str(exc).lower():
                logger.warning("Concurrent E2a migration: default_ttl_seconds already added — %s", exc)
            else:
                raise

    async def _migrate_community_rebuild_job_id(self) -> None:
        """Idempotent: adds community_rebuild_job_id (utf8|null) to _archon_collection_meta."""
        import pyarrow as pa

        db = self._require_connected()
        all_names: list[str] = await list_all_table_names(db)
        if _META_TABLE not in all_names:
            return
        table = await db.open_table(_META_TABLE)
        schema = await table.schema()
        if "community_rebuild_job_id" in schema.names:
            return
        try:
            await table.add_columns(pa.field("community_rebuild_job_id", pa.utf8(), nullable=True))
            logger.info("GBC110 migration: added community_rebuild_job_id column to %s", _META_TABLE)
        except RuntimeError as exc:
            if "already exists" in str(exc).lower():
                logger.warning("Concurrent GBC110 migration: community_rebuild_job_id already added — %s", exc)
            else:
                raise

    async def _migrate_metadata_reindex_job_id(self) -> None:
        """Idempotent: adds metadata_reindex_job_id (utf8|null) to _archon_collection_meta."""
        import pyarrow as pa

        db = self._require_connected()
        all_names: list[str] = await list_all_table_names(db)
        if _META_TABLE not in all_names:
            return
        table = await db.open_table(_META_TABLE)
        schema = await table.schema()
        if "metadata_reindex_job_id" in schema.names:
            return
        try:
            await table.add_columns(pa.field("metadata_reindex_job_id", pa.utf8(), nullable=True))
            logger.info("CSP120 migration: added metadata_reindex_job_id column to %s", _META_TABLE)
        except RuntimeError as exc:
            if "already exists" in str(exc).lower():
                logger.warning("Concurrent CSP120 migration: metadata_reindex_job_id already added — %s", exc)
            else:
                raise

    async def _migrate_description_columns(self) -> None:
        """Idempotent: adds description_source (utf8|null) and description_status (utf8|null) to _archon_collection_meta.

        Existing rows get NULL: the row reader maps a NULL source and status on a row with a description to
        ``generated`` / ``ok`` and leaves a row without a description empty.
        """
        import pyarrow as pa

        db = self._require_connected()
        all_names: list[str] = await list_all_table_names(db)
        if _META_TABLE not in all_names:
            return
        table = await db.open_table(_META_TABLE)
        schema = await table.schema()
        missing = [
            pa.field(name, pa.utf8(), nullable=True)
            for name in ("description_source", "description_status")
            if name not in schema.names
        ]
        if not missing:
            return
        try:
            await table.add_columns(missing)
            logger.info("description migration: added %s to %s", [f.name for f in missing], _META_TABLE)
        except RuntimeError as exc:
            if "already exists" in str(exc).lower():
                logger.warning("Concurrent description migration: columns already added — %s", exc)
            else:
                raise

    async def migrate_acl_provenance(self) -> None:
        """Idempotent: adds acl_source (utf8|null), acl_sidecar_path (utf8|null), and
        acl_warning (list<utf8>|null) to each per-collection chunk table (G15 migration).

        Mirrors migrate_acl: scans _archon_collection_meta, adds missing columns per
        collection.  Safe to call multiple times (concurrent-startup RuntimeError is caught
        and logged).
        """
        import pyarrow as pa

        db = self._require_connected()
        all_names: list[str] = await list_all_table_names(db)
        if _META_TABLE not in all_names:
            return
        meta_table = await db.open_table(_META_TABLE)
        rows = await meta_table.query().to_list()
        collection_names = [r["name"] for r in rows]

        acl_source_field = pa.field("acl_source", pa.utf8(), nullable=True)
        acl_sidecar_path_field = pa.field("acl_sidecar_path", pa.utf8(), nullable=True)
        acl_warning_field = pa.field("acl_warning", pa.list_(pa.utf8()), nullable=True)

        for name in collection_names:
            if name not in all_names:
                continue
            try:
                table = await db.open_table(name)
                schema_names = (await table.schema()).names
                for field in (acl_source_field, acl_sidecar_path_field, acl_warning_field):
                    if field.name in schema_names:
                        continue
                    try:
                        await table.add_columns(field)
                        logger.info(
                            "G15 migration: added %s column to chunk table %r", field.name, name
                        )
                    except RuntimeError as exc:
                        if "already exists" in str(exc).lower():
                            logger.warning(
                                "Concurrent G15 migration for %r: %s already added — %s",
                                name,
                                field.name,
                                exc,
                            )
                        else:
                            logger.warning(
                                "G15 migration: skipping %s for %r due to RuntimeError — %s",
                                field.name,
                                name,
                                exc,
                            )
            except RuntimeError as exc:
                logger.warning(
                    "G15 migration: skipping %r due to RuntimeError — %s", name, exc
                )

    async def _migrate_schema_version(self) -> None:
        """Idempotent: adds schema_version column to _archon_collection_meta if absent."""
        db = self._require_connected()
        all_names: list[str] = await list_all_table_names(db)
        if _META_TABLE not in all_names:
            return
        table = await db.open_table(_META_TABLE)
        schema_names = (await table.schema()).names
        if "schema_version" in schema_names:
            return
        try:
            # Use 0 as the default for pre-existing rows: pre-D3 collections are at
            # schema version 0 by definition. This is correct — all five legacy
            # migrations have introduced_at=0, so a collection at schema_version=0
            # is considered fully migrated (0 > 0 is False → no pending migrations).
            await table.add_columns({"schema_version": "cast(0 as bigint)"})
            logger.info("schema_version migration: added schema_version column to %s", _META_TABLE)
        except RuntimeError as exc:
            if "already exists" in str(exc).lower():
                logger.warning("Concurrent migration: schema_version column already added — %s", exc)
            else:
                # Re-raise unexpected RuntimeError: a failure here means the meta table
                # itself is corrupt or in an unrecoverable state.  Unlike migrate_acl
                # (which swallows per-collection errors so one bad collection does not
                # block others), a broken _archon_collection_meta is a hard failure that
                # should prevent startup rather than silently continue with missing data.
                raise

    async def apply_in_place_migrations(
        self, collection: str, namespace: str, specs: list[MigrationSpec]
    ) -> bool:
        """Apply a list of in-place migration specs to *collection* and update its schema_version.

        Each spec's ``name`` must correspond to a callable async method on ``SearchStore``.
        The methods are called in order; each is idempotent so double-application is safe.
        After all specs are applied, ``schema_version`` in ``_archon_collection_meta`` is
        set to ``STORE_SCHEMA_VERSION`` via ``update_collection_meta``, on the row read again
        under ``lock_for(collection)`` (:meth:`locked_collection_meta`): a concurrent drop of the
        collection meanwhile leaves no row to re-insert.

        If ``specs`` is empty, returns ``True`` immediately without touching the store.

        Returns:
            ``False`` when *collection* has no meta row in *namespace* once the specs ran
            (it was dropped meanwhile; no ``schema_version`` is written), else ``True``.

        Raises:
            StoreBusyError: if the per-collection lock cannot be acquired within
                ``INGEST_LOCK_TIMEOUT_S``; the specs have then been applied.
            StoreRebuildingError: while any collection refuses writes (the specs touch every table); none is applied.
                :class:`StoreQuarantinedError` when one of them is quarantined.
        """
        if not specs:
            return True
        if self.model_switch.has_quarantined():
            raise StoreQuarantinedError
        if self.model_switch.refuses_any_writes():
            raise StoreRebuildingError

        with self.model_switch.in_place_migration():
            for spec in specs:
                method = getattr(self, spec.name)
                await method()

            # Update schema_version to reflect all applied migrations.
            async with self.locked_collection_meta(collection, namespace) as meta:
                if meta is None:
                    return False
                await self.update_collection_meta(
                    replace(meta, schema_version=STORE_SCHEMA_VERSION), _locked_by_caller=True
                )
        return True

    async def _run_startup_migrations(self) -> None:
        """Run all idempotent startup migrations in order.

        Replaces the five direct ``migrate_*()`` calls previously in ``app.py`` lifespan:
        - ``migrate_namespace`` (BE-2: adds namespace column)
        - ``migrate_description_embedding`` (adds description_embedding_json column)
        - ``migrate_acl`` (adds acl column to chunk tables)
        - ``migrate_centroid_sum`` (adds centroid_sum_json and related columns)
        - ``migrate_per_collection_model`` (renames embedding_model → active_embedding_model)

        Also adds the ``schema_version`` column to ``_archon_collection_meta`` (BE-2), and the nullable metadata columns
        every metadata writer carries: ``migrate_default_ttl_seconds`` and ``_migrate_description_columns``. A metadata
        write on a table lacking a column the writer names fails, so every opener of the store that writes metadata
        calls this right after ``connect()``: the server lifespan, the installer's collection bootstrap and the eval
        runner. All operations are idempotent; calling this method multiple times is safe.
        """
        await self.migrate_namespace()
        await self.migrate_description_embedding()
        await self.migrate_acl()
        await self.migrate_centroid_sum()
        await self.migrate_per_collection_model()
        await self._migrate_schema_version()
        await self._migrate_community_rebuild_job_id()
        await self._migrate_metadata_reindex_job_id()
        await self.migrate_default_ttl_seconds()
        await self._migrate_description_columns()
        await self.migrate_acl_provenance()
        await self._log_tables_without_meta()

    async def _log_tables_without_meta(self) -> None:
        """Log one WARNING naming the collection tables that hold rows but have no meta row.

        The meta row is the only record of a collection's owner, so such a table has none on record: it is treated as
        ``default``-namespace data and every other namespace is refused (``_require_collection_access``). It arises
        from a write that died before it recorded its claim, or from data an older build wrote without a meta row.
        Empty tables are not reported: they hold nothing and any namespace may claim them. Read-only.
        """
        db = self._require_connected()
        tables = await list_all_table_names(db)
        owned: set[str] = set()
        if _META_TABLE in tables:
            owned = {
                row["name"] for row in await (await db.open_table(_META_TABLE)).query().select(["name"]).to_list()
            }
        orphans = []
        for name in sorted(tables):
            if (
                name != _META_TABLE
                and _COLLECTION_RE.fullmatch(name)
                and name not in owned
                and await (await db.open_table(name)).count_rows() > 0
            ):
                orphans.append(name)
        if orphans:
            listed = ", ".join(orphans[:_ORPHAN_LOG_NAME_LIMIT])
            more = f" (and {len(orphans) - _ORPHAN_LOG_NAME_LIMIT} more)" if len(orphans) > _ORPHAN_LOG_NAME_LIMIT else ""
            logger.warning(
                "%d collection table(s) hold rows but have no meta row, so no owner is on record: they are treated "
                "as %r-namespace data and refused to every other namespace: %s%s",
                len(orphans), DEFAULT_NAMESPACE, listed, more,
            )

    # Catalog of all known migrations.  Each entry is a MigrationSpec that describes
    # one idempotent structural change.  The five existing migrate_*() methods are
    # formalised here with introduced_at=0 (already applied on all pre-D3 stores).
    # Future migrations that must be applied per collection by an operator increment STORE_SCHEMA_VERSION and add a
    # new entry here; nullable meta columns added by a startup migration do not (see STORE_SCHEMA_VERSION).
    @staticmethod
    def _all_migrations() -> list[MigrationSpec]:
        """Return the full ordered catalog of MigrationSpec objects."""
        # NOTE: The five pre-D3 migration methods catalogued here have global signatures:
        # migrate_*(self) → None — they operate on ALL collections at once.
        # BE-6 (apply_in_place_migrations) must reconcile this with its per-collection
        # call pattern. These methods are idempotent, so calling them multiple times is safe.
        return [
            MigrationSpec(
                name="migrate_namespace",
                kind=MigrationKind.IN_PLACE,
                description="Add namespace column to _archon_collection_meta (pre-D3 structural migration).",
                introduced_at=0,
            ),
            MigrationSpec(
                name="migrate_description_embedding",
                kind=MigrationKind.IN_PLACE,
                description="Add description_embedding_json column to _archon_collection_meta (pre-D3 structural migration).",
                introduced_at=0,
            ),
            MigrationSpec(
                name="migrate_acl",
                kind=MigrationKind.IN_PLACE,
                description="Add acl column to per-collection chunk tables (pre-D3 structural migration).",
                introduced_at=0,
            ),
            MigrationSpec(
                name="migrate_centroid_sum",
                kind=MigrationKind.IN_PLACE,
                description="Add centroid_sum_json, mutations_since_recompute, needs_recompute columns to _archon_collection_meta (pre-D3 structural migration).",
                introduced_at=0,
            ),
            MigrationSpec(
                name="migrate_per_collection_model",
                kind=MigrationKind.IN_PLACE,
                description="Add active_embedding_model, pending_embedding_model, needs_reindex, reindex_job_id columns to _archon_collection_meta; backfill from legacy embedding_model column and drop it (C1 structural migration).",
                introduced_at=0,
            ),
            MigrationSpec(
                name="migrate_acl_provenance",
                kind=MigrationKind.IN_PLACE,
                description="Add acl_source (utf8|null), acl_sidecar_path (utf8|null), acl_warning (list<utf8>|null) columns to per-collection chunk tables (G15 ACL provenance migration).",
                introduced_at=0,
            ),
            MigrationSpec(
                name="migrate_expires_at_and_scopes",
                kind=MigrationKind.IN_PLACE,
                description="Add expires_at (utf8|null) and scopes (list<utf8>|null) columns to per-collection chunk tables (E2a TTL and Scoping migration).",
                introduced_at=1,
            ),
            MigrationSpec(
                name="migrate_default_ttl_seconds",
                kind=MigrationKind.IN_PLACE,
                description="Add default_ttl_seconds (int64|null) column to _archon_collection_meta (E2a TTL and Scoping migration).",
                introduced_at=1,
            ),
        ]

    async def pending_migrations(self, collection: str, namespace: str = DEFAULT_NAMESPACE) -> list[MigrationSpec]:
        """Return the list of MigrationSpec entries not yet applied to *collection*.

        A migration is pending when its ``introduced_at`` version is strictly
        greater than the collection's current ``schema_version``.

        Returns an empty list when the collection is fully up-to-date
        (``schema_version == STORE_SCHEMA_VERSION``).

        ``get_collection_meta`` already defaults ``schema_version`` to ``0``
        for pre-D3 rows that lack the column, so no special-casing is needed here.
        """
        meta = await self.get_collection_meta(collection, namespace)
        if meta is None:
            return []
        current_version: int = meta.schema_version
        return [
            spec
            for spec in self._all_migrations()
            if spec.introduced_at > current_version
        ]

    async def apply_rewrite_migration(
        self,
        collection: str,
        namespace: str,
        spec: MigrationSpec,
        progress_cb: Callable[[int, int, str], None] | None = None,
    ) -> int:
        """Apply a single rewrite migration to *collection* by reading, transforming, and writing back all chunks.

        Acquires the per-collection lock for the full duration of the rewrite (like
        ``reindex_metadata``, no timeout — the rewrite IS the holder).

        The transform is performed by calling ``getattr(self, spec.name)(collection, batch)``
        for each batch of ``_MIGRATION_PROGRESS_INTERVAL`` rows, where *batch* is a
        ``list[dict]`` of raw row data and the return value is the transformed ``list[dict]``.
        Each batch is written back by deleting the original rows and re-adding the
        transformed rows.

        ``progress_cb(processed, total, phase)`` is called after processing every
        ``_MIGRATION_PROGRESS_INTERVAL`` chunks.  For the final batch (which may be
        smaller), it is called once at the end if any chunks were processed.

        ``schema_version`` in ``_archon_collection_meta`` is updated to
        ``STORE_SCHEMA_VERSION`` **only** on successful completion.  If an exception is
        raised (including ``asyncio.CancelledError``), ``schema_version`` is NOT updated.

        .. warning::
            Each batch is written using delete-then-add, which is not atomic.
            If the process crashes or an exception occurs between ``table.delete()``
            and ``table.add()``, the affected rows are lost.  The ``backup_confirmed``
            flag at the route layer is the intended mitigation — operators must confirm
            they have a backup before any rewrite migration runs.

        .. note::
            ``schema_version`` is stamped after the per-collection lock is released, on the row read again under the
            lock (:meth:`locked_collection_meta`), so a description or any other metadata change that landed in
            between is carried, and a collection dropped meanwhile is not re-inserted.

        Returns:
            The total number of chunks processed (``migrated_chunks``).

        Raises:
            StoreBusyError: if the per-collection lock cannot be acquired for the ``schema_version`` stamp within
                ``INGEST_LOCK_TIMEOUT_S``; the rewrite itself has then been applied.
            StoreRebuildingError: while *collection* refuses writes; nothing is rewritten.
        """
        if spec.kind != MigrationKind.REWRITE:
            raise ValueError(
                f"apply_rewrite_migration requires a REWRITE spec; got kind={spec.kind!r}"
            )
        self._validate_collection(collection)
        db = self._require_connected()

        success = False
        processed = 0
        async with self._chunk_write_lock(collection, wait_forever=True):
            table = await db.open_table(collection)
            rows: list[dict] = await table.query().to_list()
            total = len(rows)

            transform = getattr(self, spec.name)

            batch_start = 0
            while batch_start < total:
                batch = rows[batch_start : batch_start + _MIGRATION_PROGRESS_INTERVAL]
                batch_start += _MIGRATION_PROGRESS_INTERVAL

                transformed: list[dict] = await transform(collection, batch)
                # Delete originals and re-add transformed rows.
                chunk_ids = [r["chunk_id"] for r in batch]
                await table.delete(_where_in("chunk_id", chunk_ids))
                if transformed:
                    await table.add(transformed)
                processed += len(batch)

                if progress_cb is not None and (
                    processed % _MIGRATION_PROGRESS_INTERVAL == 0 or batch_start >= total
                ):
                    progress_cb(processed, total, "rewrite")

            success = True

        if success:
            async with self.locked_collection_meta(collection, namespace) as meta:
                if meta is not None:
                    await self.update_collection_meta(
                        replace(meta, schema_version=STORE_SCHEMA_VERSION), _locked_by_caller=True
                    )

        return processed

    @asynccontextmanager
    async def locked_collection_meta(
        self, collection: str, namespace: str = DEFAULT_NAMESPACE
    ) -> AsyncIterator[CollectionMeta | None]:
        """Hold ``lock_for(collection)`` and yield the meta row of (*collection*, *namespace*) read under it.

        For a read-modify-write of the row: it is read after the lock is acquired, so a ``DELETE`` that dropped the
        collection meanwhile yields ``None`` instead of a stale row to write back (``update_collection_meta``
        upserts, so a write from a stale row re-inserts the dropped collection's row). Write the changed row with
        ``update_collection_meta(meta, _locked_by_caller=True)`` — the lock is not reentrant.

        The lock is released on exit, however the block ends. When the row is gone the lock entry is then discarded
        (``discard_lock`` keeps one a queued waiter still needs), as the dropping DELETE kept it while this call
        waited on it.

        Raises:
            RuntimeError: if the store is not connected.
            ValueError: if *collection* or *namespace* is invalid.
            StoreBusyError: if the lock cannot be acquired within ``INGEST_LOCK_TIMEOUT_S``.
        """
        lock = self.lock_for(collection)
        try:
            await asyncio.wait_for(lock.acquire(), timeout=INGEST_LOCK_TIMEOUT_S)
        except TimeoutError as e:
            raise StoreBusyError(timeout_s=INGEST_LOCK_TIMEOUT_S) from e
        meta: CollectionMeta | None = None
        try:
            meta = await self.get_collection_meta(collection, namespace)
            yield meta
        finally:
            lock.release()
            if meta is None:
                self.discard_lock(collection)

    async def _open_meta_table(self, db: lancedb.db.AsyncConnection) -> lancedb.table.AsyncTable | None:
        """Open the shared metadata table; ``None`` if it has never been created.

        LanceDB lists a table from the moment its directory exists, before the first version is committed and the
        table can be opened: an open that fails waits for an in-flight creation and tries once more. A table that
        still cannot be opened raises, never reads as absent (that would drop every ownership row).
        """
        if _META_TABLE not in await list_all_table_names(db):
            return None
        try:
            return await db.open_table(_META_TABLE)
        except ValueError:
            async with self._meta_create_lock:
                return await db.open_table(_META_TABLE)

    async def _open_or_create_meta_table(self, db: lancedb.db.AsyncConnection) -> lancedb.table.AsyncTable:
        """Open the shared metadata table, creating it on first use."""
        table = await self._open_meta_table(db)
        if table is not None:
            return table
        async with self._meta_create_lock:
            # exist_ok: another collection's first write may have created it while this one waited for the lock.
            return await db.create_table(_META_TABLE, schema=self._meta_schema(), exist_ok=True)

    async def update_collection_meta(self, meta: CollectionMeta, *, _locked_by_caller: bool = False) -> None:
        """Upsert *meta* into the shared metadata table, by ``meta.name``.

        Creates the metadata table on first use. A collection name already
        registered under a different namespace is refused rather than
        silently reassigned.

        Parameters
        ----------
        _locked_by_caller:
            When True, assumes ``lock_for(meta.name)`` is already held by the
            caller and neither acquires nor releases it (the lock is not
            reentrant).

        Raises:
            CollectionLockNotHeldError: if ``_locked_by_caller`` is True while
                ``lock_for(meta.name)`` is not held.
            RuntimeError: if the store is not connected.
            ValueError: if *meta.name*/``namespace`` is invalid, or *meta.name*
                is already registered under a different namespace.
            StoreBusyError: if the per-collection lock cannot be acquired
                within ``INGEST_LOCK_TIMEOUT_S``.
        """
        _validate_namespace(meta.namespace)
        self._validate_collection(meta.name)
        # An edit would clear the job pointer the restore needs. Asked before the wait and again under the lock.
        self.model_switch.refuse_quarantined(meta.name)
        if _locked_by_caller and not self.lock_for(meta.name).locked():
            raise CollectionLockNotHeldError(
                f"update_collection_meta(_locked_by_caller=True): lock_for({meta.name!r}) is not held"
            )
        lock = None if _locked_by_caller else self.lock_for(meta.name)
        if lock is not None:
            try:
                await asyncio.wait_for(lock.acquire(), timeout=INGEST_LOCK_TIMEOUT_S)
            except TimeoutError as e:
                raise StoreBusyError(timeout_s=INGEST_LOCK_TIMEOUT_S) from e
        try:
            self.model_switch.refuse_quarantined(meta.name)
            db = self._require_connected()
            table = await self._open_or_create_meta_table(db)
            # Upsert = delete existing row by name, then insert.
            # name is validated against _COLLECTION_RE (alphanumeric + underscore/dash),
            # so it is safe to use directly in the SQL filter expression.
            rows = await table.query().to_list()
            existing = next((r for r in rows if r["name"] == meta.name), None)
            if existing is not None:
                existing_ns = existing.get("namespace") or DEFAULT_NAMESPACE
                if existing_ns != meta.namespace:
                    logger.error(
                        "update_collection_meta: name %r is registered under namespace %r, "
                        "refusing to overwrite with namespace %r",
                        meta.name, existing_ns, meta.namespace,
                    )
                    raise ValueError(
                        f"Collection {meta.name!r} belongs to namespace {existing_ns!r}; "
                        f"cannot reassign to {meta.namespace!r}"
                    )

            description_embedding_json = (
                json.dumps(meta.description_embedding) if meta.description_embedding is not None else ""
            )
            last_indexed_str = meta.last_indexed.isoformat() if meta.last_indexed else ""
            last_described_str = meta.last_described.isoformat() if meta.last_described else ""
            described_at = meta.described_at_doc_count if meta.described_at_doc_count is not None else -1

            await (
                table.merge_insert(["name", "namespace"])
                .when_matched_update_all()
                .when_not_matched_insert_all()
                .execute(
                    [
                        {
                            "name": meta.name,
                            "description": meta.description or "",
                            "centroid_json": json.dumps(meta.centroid) if meta.centroid is not None else "",
                            "description_embedding_json": description_embedding_json,
                            "doc_count": meta.doc_count,
                            "chunk_count": meta.chunk_count,
                            "active_embedding_model": meta.active_embedding_model,
                            "pending_embedding_model": meta.pending_embedding_model or "",
                            "needs_reindex": meta.needs_reindex,
                            "reindex_job_id": meta.reindex_job_id or "",
                            "community_rebuild_job_id": meta.community_rebuild_job_id or "",
                            "metadata_reindex_job_id": meta.metadata_reindex_job_id or "",
                            "last_indexed": last_indexed_str,
                            "last_described": last_described_str,
                            "described_at_doc_count": described_at,
                            "namespace": meta.namespace,
                            "centroid_sum_json": json.dumps(meta.centroid_sum) if meta.centroid_sum is not None else "",
                            "mutations_since_recompute": meta.mutations_since_recompute,
                            "needs_recompute": meta.needs_recompute,
                            "schema_version": meta.schema_version,
                            "default_ttl_seconds": meta.default_ttl_seconds,
                            **_description_state_columns(meta),
                        }
                    ]
                )
            )
            # Remove any legacy NULL-namespace orphan for the same collection name. The canonical
            # row was already written above, so get_collection_meta sees no gap.
            if meta.namespace == DEFAULT_NAMESPACE:
                await _delete_legacy_null_namespace_meta(table, meta.name)
        finally:
            if lock is not None:
                lock.release()

    async def touch_last_indexed(
        self,
        collection: str,
        last_indexed: datetime,
        namespace: str = DEFAULT_NAMESPACE,
    ) -> None:
        """Stamp *last_indexed* on the row of (*collection*, *namespace*) and change nothing else.

        Takes the collection lock, re-reads the row inside it and writes it back with only ``last_indexed`` replaced,
        so the stamp cannot overwrite a description (text, source, status, vector, baseline) or a centroid write that
        landed since the caller last read the row. A missing row is left missing: an ingest never creates one here.

        On lock timeout, logs a warning and returns silently (no StoreBusyError): the stamp is cosmetic, and stalling
        behind reindex_metadata is worse than skipping one.

        Raises:
            StoreQuarantinedError: while *collection* is quarantined.
        """
        self._validate_collection(collection)
        _validate_namespace(namespace)
        self.model_switch.refuse_quarantined(collection)
        db = self._require_connected()
        lock = self.lock_for(collection)
        try:
            await asyncio.wait_for(lock.acquire(), timeout=INGEST_LOCK_TIMEOUT_S)
        except TimeoutError:
            logger.warning("Collection %r lock timeout in touch_last_indexed, skipping", collection)
            return
        existing: CollectionMeta | None = None
        try:
            self.model_switch.refuse_quarantined(collection)
            existing = await self._do_read_meta_unlocked(db, collection, namespace=namespace)
            if existing is None:
                return
            await self._do_write_meta_unlocked(db, collection, replace(existing, last_indexed=last_indexed))
        finally:
            lock.release()
            if existing is None:
                # No row: drop a lock entry nobody waits on, as ``write_description`` does.
                self.discard_lock(collection)

    async def write_description(
        self,
        collection: str,
        namespace: str,
        fields: DescriptionFields,
        guard: WriteGuard,
        *,
        vector_model: str | None = None,
        on_vector_dropped: Callable[[], None] | None = None,
    ) -> DescriptionWriteOutcome:
        """Change the description fields of (*collection*, *namespace*) in one atomic step under the collection lock (C3).

        Re-reads the row inside the lock, applies *guard*, changes only the fields *fields* states (each kept, set
        or cleared; every other field stays as just read, centroid fields and last-indexed included) and writes the
        row once. A generated write and a recorded failure carry ``ExpectedState`` and are refused when the row's
        source is ``manual`` (``refusedManual``) or its description, source, last-described or stored status differ
        (``refusedStale``); set, clear and import pass ``UNCONDITIONAL``. The text and the routing vector change
        together, because *fields* carries both.

        *vector_model* names the model the vector in *fields* was computed with, and is required with one. When the row
        has since moved to another model (a model switch), the vector is cleared instead of set, with one WARNING: the
        other fields are written, the row is marked ``needs_recompute`` as a promotion marks it (the next recompute
        makes the vector when its embedder has the row's model) and *on_vector_dropped* is called.

        Takes the collection lock itself and the lock is not reentrant: the caller must NOT hold it (a caller that
        does, as PATCH and DELETE do, waits out ``INGEST_LOCK_TIMEOUT_S`` and gets ``lockTimeout``). A lock timeout is
        reported as an outcome, never swallowed and never raised, so the caller can record a failed description.

        Raises:
            RuntimeError: if the store is not connected.
            ValueError: if *collection* or *namespace* is invalid, or *fields* sets a vector without *vector_model*.
            StoreQuarantinedError: while *collection* is quarantined; nothing is written.
            TypeError: if *guard* is neither ``UNCONDITIONAL`` nor an ``ExpectedState`` (a bad guard must not fail open).
            Exception: a LanceDB or I/O error from the read or the write propagates (the lock is released); the
                caller records it as a failed description.
        """
        self._validate_collection(collection)
        _validate_namespace(namespace)
        if guard != UNCONDITIONAL and not isinstance(guard, ExpectedState):
            raise TypeError(f"write_description guard must be UNCONDITIONAL or an ExpectedState, got {guard!r}")
        sets_vector = fields.description_embedding.action is FieldOp.SET
        if sets_vector and vector_model is None:
            raise ValueError("write_description: a description vector needs the model it was computed with")
        self.model_switch.refuse_quarantined(collection)
        db = self._require_connected()
        lock = self.lock_for(collection)
        try:
            await asyncio.wait_for(lock.acquire(), timeout=INGEST_LOCK_TIMEOUT_S)
        except TimeoutError:
            logger.warning("Collection %r lock timeout in write_description", collection)
            return DescriptionWriteOutcome.LOCK_TIMEOUT
        row: CollectionMeta | None = None
        try:
            self.model_switch.refuse_quarantined(collection)
            row = await self._do_read_meta_unlocked(db, collection, namespace=namespace)
            if row is None:
                return DescriptionWriteOutcome.COLLECTION_MISSING
            if isinstance(guard, ExpectedState):
                refusal = guard.refusal(row)
                if refusal is not None:
                    return refusal
            # A switch always pins its target on the row, so an unpinned row never moved to another model.
            dropped = bool(sets_vector and row.active_embedding_model and row.active_embedding_model != vector_model)
            if dropped:
                logger.warning(
                    "Description of collection %r written without a routing vector: computed with model %r, "
                    "the collection now uses %r",
                    collection, vector_model, row.active_embedding_model,
                )
                fields = replace(fields, description_embedding=FieldChange.clear())
            written = fields.apply_to(row)
            if dropped:
                written = replace(written, needs_recompute=True)
                if on_vector_dropped is not None:
                    on_vector_dropped()
            await self._do_write_meta_unlocked(
                db, collection, written, on_merged=lambda: self._bump_description_version(collection)
            )
            return DescriptionWriteOutcome.WRITTEN
        finally:
            lock.release()
            if row is None:
                # No row (the collection is missing, or the read failed): drop a lock entry nobody waits on, as
                # ``locked_collection_meta`` does, so a write to an unknown name does not grow the lock map.
                self.discard_lock(collection)

    # ------------------------------------------------------------------
    # Private unlocked helpers (caller must hold lock_for(collection))
    # ------------------------------------------------------------------

    async def _do_read_meta_unlocked(
        self, db: lancedb.db.AsyncConnection, collection: str, namespace: str = DEFAULT_NAMESPACE
    ) -> CollectionMeta | None:
        # Caller must hold lock_for(collection)
        table = await self._open_meta_table(db)
        if table is None:
            return None
        rows = await table.query().to_list()
        row = next(
            (
                r for r in rows
                if r["name"] == collection and (r.get("namespace") or DEFAULT_NAMESPACE) == namespace
            ),
            None,
        )
        return self._row_to_meta(row) if row is not None else None

    async def _check_namespace_ownership(
        self, db: lancedb.db.AsyncConnection, collection: str, namespace: str
    ) -> None:
        # Caller must hold lock_for(collection).
        meta_tbl = await self._open_meta_table(db)
        if meta_tbl is None:
            return
        all_meta_rows = await meta_tbl.query().to_list()
        conflict_row = next(
            (
                r for r in all_meta_rows
                if r["name"] == collection
                and (r.get("namespace") or DEFAULT_NAMESPACE) != namespace
            ),
            None,
        )
        if conflict_row is not None:
            conflict_ns = conflict_row.get("namespace") or DEFAULT_NAMESPACE
            logger.error(
                "_check_namespace_ownership: collection %r is owned by namespace %r; "
                "refusing to create a second ownership record under %r",
                collection, conflict_ns, namespace,
            )
            raise ValueError(
                f"Collection {collection!r} is owned by namespace {conflict_ns!r}; "
                f"refusing to create a second ownership record under {namespace!r}"
            )

    async def _do_write_meta_unlocked(
        self,
        db: lancedb.db.AsyncConnection,
        collection: str,
        meta: CollectionMeta,
        *,
        on_merged: Callable[[], None] | None = None,
    ) -> None:
        """Write *meta* (one merge_insert, then the removal of a legacy NULL-namespace twin). *on_merged* runs right after
        the merge, so a caller counts the write even when the cleanup after it raises."""
        # Caller must hold lock_for(collection)
        if collection != meta.name:
            raise ValueError(f"collection {collection!r} != meta.name {meta.name!r}")
        _validate_namespace(meta.namespace)
        self._validate_collection(meta.name)
        table = await self._open_or_create_meta_table(db)

        description_embedding_json = (
            json.dumps(meta.description_embedding) if meta.description_embedding is not None else ""
        )
        last_indexed_str = meta.last_indexed.isoformat() if meta.last_indexed else ""
        last_described_str = meta.last_described.isoformat() if meta.last_described else ""
        described_at = meta.described_at_doc_count if meta.described_at_doc_count is not None else -1

        await (
            table.merge_insert(["name", "namespace"])
            .when_matched_update_all()
            .when_not_matched_insert_all()
            .execute(
                [
                    {
                        "name": meta.name,
                        "description": meta.description or "",
                        "centroid_json": json.dumps(meta.centroid) if meta.centroid is not None else "",
                        "description_embedding_json": description_embedding_json,
                        "doc_count": meta.doc_count,
                        "chunk_count": meta.chunk_count,
                        "active_embedding_model": meta.active_embedding_model,
                        "pending_embedding_model": meta.pending_embedding_model or "",
                        "needs_reindex": meta.needs_reindex,
                        "reindex_job_id": meta.reindex_job_id or "",
                        "community_rebuild_job_id": meta.community_rebuild_job_id or "",
                        "metadata_reindex_job_id": meta.metadata_reindex_job_id or "",
                        "last_indexed": last_indexed_str,
                        "last_described": last_described_str,
                        "described_at_doc_count": described_at,
                        "namespace": meta.namespace,
                        "centroid_sum_json": json.dumps(meta.centroid_sum) if meta.centroid_sum is not None else "",
                        "mutations_since_recompute": meta.mutations_since_recompute,
                        "needs_recompute": meta.needs_recompute,
                        "schema_version": meta.schema_version,
                        "default_ttl_seconds": meta.default_ttl_seconds,
                        **_description_state_columns(meta),
                    }
                ]
            )
        )
        if on_merged is not None:
            on_merged()
        # Remove any legacy NULL-namespace orphan for the same collection name. The canonical
        # row was already written above, so get_collection_meta sees no gap.
        if meta.namespace == DEFAULT_NAMESPACE:
            await _delete_legacy_null_namespace_meta(table, meta.name)

    async def _do_fetch_doc_vectors_unlocked(
        self, db: lancedb.db.AsyncConnection, collection: str, doc_id: str
    ) -> list[list[float]]:
        # Caller must hold lock_for(collection)
        if not is_valid_doc_id(doc_id):
            raise ValueError(f"Invalid doc_id: {doc_id!r} — must be 64 hex chars")
        self._validate_collection(collection)
        try:
            table = await db.open_table(collection)
        except ValueError:
            return []
        # doc_id validated above by is_valid_doc_id; _where_eq is defense-in-depth
        rows = await table.query().where(_where_eq("doc_id", doc_id)).select(["vector", "doc_id"]).to_list()
        # Guard against rows where the vector column is unexpectedly absent/null
        # (LanceDB schema enforces non-null, but defensive filter prevents bad list(None) calls)
        return [list(r["vector"]) for r in rows if r.get("vector") is not None]

    async def _do_update_meta_on_add(
        self,
        db: lancedb.db.AsyncConnection,
        collection: str,
        batch_vectors: list[list[float]],
        distinct_doc_count: int,
        embedding_model: str | None,
        embedding_dim: int,
        namespace: str = DEFAULT_NAMESPACE,
        *,
        claimed: bool = False,
    ) -> bool:
        # Caller must hold lock_for(collection).
        # Returns True when the caller should invoke recompute_collection_meta.
        # ``claimed``: the caller wrote a bare claim row (``_do_claim_collection``) just before these rows landed, so the
        # collection was brand new and this batch IS the whole collection (the claim row is overwritten below).
        from archon_search.collection_meta import CollectionMeta
        if embedding_model is None:
            return False

        existing = None if claimed else await self._do_read_meta_unlocked(db, collection, namespace=namespace)
        # A bare claim row an earlier call left (``write_claim_row``) whose table holds only this batch: the batch is the
        # whole collection, so it is counted as a new claim's is, keeping the row's other fields.
        if (
            existing is not None
            and existing.needs_recompute
            and existing.chunk_count == 0
            and existing.centroid_sum is None
            and existing.active_embedding_model == embedding_model
            and _batch_vectors_valid(batch_vectors)
            and await (await db.open_table(collection)).count_rows() == len(batch_vectors)
        ):
            batch_sum = elementwise_sum(batch_vectors)
            n = len(batch_vectors)
            await self._do_write_meta_unlocked(db, collection, replace(
                existing,
                centroid=[v / n for v in batch_sum],
                centroid_sum=batch_sum,
                doc_count=distinct_doc_count,
                chunk_count=n,
                mutations_since_recompute=n,
                needs_recompute=False,
            ))
            return False
        if existing is not None:
            if not _batch_vectors_valid(batch_vectors):
                logger.warning("Collection %r batch vectors contain NaN/inf; skipping centroid maintenance", collection)
                patched = replace(existing, needs_recompute=True)
                await self._do_write_meta_unlocked(db, collection, patched)
                return True

            if not _centroid_sum_valid(
                existing.centroid_sum, embedding_dim,
                stored_model=existing.active_embedding_model,
                writer_model=embedding_model,
            ):
                _log_stale_centroid(collection, existing)
                patched = replace(existing, centroid=None, centroid_sum=None, needs_recompute=True)
                await self._do_write_meta_unlocked(db, collection, patched)
                return True

            new_sum = [a + b for a, b in zip(existing.centroid_sum, elementwise_sum(batch_vectors))]
            new_chunk_count = existing.chunk_count + len(batch_vectors)
            new_doc_count = existing.doc_count + distinct_doc_count
            new_mutations = existing.mutations_since_recompute + len(batch_vectors)
            new_centroid = [v / new_chunk_count for v in new_sum]
            new_meta = replace(
                existing,
                centroid=new_centroid,
                centroid_sum=new_sum,
                doc_count=new_doc_count,
                chunk_count=new_chunk_count,
                mutations_since_recompute=new_mutations,
            )
            await self._do_write_meta_unlocked(db, collection, new_meta)
            return new_meta.mutations_since_recompute >= self._config.centroid_recompute_threshold or new_meta.needs_recompute
        else:
            # Truly brand-new collection (no owner at all): batch IS the full collection.
            if not _batch_vectors_valid(batch_vectors):
                logger.warning("Collection %r batch vectors contain NaN/inf; skipping centroid maintenance", collection)
                new_meta = CollectionMeta(
                    name=collection, active_embedding_model=embedding_model,
                    namespace=namespace, needs_recompute=True,
                    schema_version=STORE_SCHEMA_VERSION,
                )
                await self._do_write_meta_unlocked(db, collection, new_meta)
                return True
            batch_sum = elementwise_sum(batch_vectors)
            n = len(batch_vectors)
            new_meta = CollectionMeta(
                name=collection,
                centroid=[v / n for v in batch_sum],
                centroid_sum=batch_sum,
                doc_count=distinct_doc_count,
                chunk_count=n,
                active_embedding_model=embedding_model,
                namespace=namespace,
                mutations_since_recompute=n,
                schema_version=STORE_SCHEMA_VERSION,
            )
            await self._do_write_meta_unlocked(db, collection, new_meta)
            return False

    async def _do_subtract_meta_on_delete(
        self,
        db: lancedb.db.AsyncConnection,
        collection: str,
        del_vectors: list[list[float]],
        namespace: str = DEFAULT_NAMESPACE,
    ) -> None:
        # Caller must hold lock_for(collection).

        if not del_vectors:
            return

        existing = await self._do_read_meta_unlocked(db, collection, namespace=namespace)
        if existing is None:
            logger.warning("Collection %r has no meta row; delete cannot update centroid", collection)
            return

        now = datetime.now(UTC)
        new_mutations = existing.mutations_since_recompute + len(del_vectors)

        embedding_dim = len(existing.centroid_sum) if existing.centroid_sum is not None else 0
        if not _centroid_sum_valid(
            existing.centroid_sum, embedding_dim,
            stored_model=existing.active_embedding_model or "",
            writer_model=existing.active_embedding_model or "",
        ):
            _log_stale_centroid(collection, existing)
            patched = replace(
                existing,
                centroid=None,
                centroid_sum=None,
                last_indexed=now,
                mutations_since_recompute=new_mutations,
                needs_recompute=True,
            )
            await self._do_write_meta_unlocked(db, collection, patched)
            return

        del_sum = elementwise_sum(del_vectors)
        new_sum = [a - b for a, b in zip(existing.centroid_sum, del_sum)]
        new_chunk_count = max(0, existing.chunk_count - len(del_vectors))
        new_doc_count = max(0, existing.doc_count - 1)

        if new_chunk_count == 0:
            new_centroid = None
            new_sum = None
            new_doc_count = 0
        else:
            new_centroid = [v / new_chunk_count for v in new_sum]

        new_meta = replace(
            existing,
            centroid=new_centroid,
            centroid_sum=new_sum,
            doc_count=new_doc_count,
            chunk_count=new_chunk_count,
            last_indexed=now,
            mutations_since_recompute=new_mutations,
        )
        await self._do_write_meta_unlocked(db, collection, new_meta)

    # ------------------------------------------------------------------
    # Ingest
    # ------------------------------------------------------------------

    async def ingest_chunks(
        self,
        collection: str,
        chunks: list[ChunkRecord],
        *,
        _locked_by_caller: bool = False,
        _is_continuation: bool = False,
        embedding_model: str | None = None,
        namespace: str = DEFAULT_NAMESPACE,
    ) -> ChunkIngestResult:
        """Ingest a batch of chunks into the named collection.

        Parameters
        ----------
        collection:
            Target collection name.
        chunks:
            Chunk records to ingest.
        _locked_by_caller:
            When True, assumes the collection lock is already held by the caller
            and skips acquiring it internally.
        _is_continuation:
            When True, signals that this batch is a continuation of a multi-batch
            ingest for the same doc_id. The doc_count increment in
            _do_update_meta_on_add is suppressed (distinct_doc_count=0) so that
            ingesting a file in N batches increments doc_count by 1, not N. Must
            be True for all batches after the first when ingesting the same doc_id
            in a sequence.
        embedding_model:
            Name of the embedding model used to produce the vectors; stored in
            collection metadata when centroid incremental updates are enabled.
        namespace:
            The caller's namespace (default ``DEFAULT_NAMESPACE``). It must own *collection* — or *collection* has no
            meta row yet and is empty (a new collection: this write claims it; a reserved name only ``default`` may
            claim) — else :class:`CollectionOwnershipError` is raised under the lock, before any row or meta is written.

        Raises :class:`StoreRebuildingError` at once while *collection* refuses writes.
        """
        self._validate_collection(collection)
        db = self._require_connected()
        for chunk in chunks:
            validate_chunk_record(chunk)

        if not chunks:
            return ChunkIngestResult(chunks_ingested=0, needs_recompute=False)

        async with self._chunk_write_lock(collection, locked_by_caller=_locked_by_caller):
            owners = await self._require_collection_creation(db, collection, namespace)
            # No owner on record yet: this write claims the collection, and the claim is recorded BEFORE the rows
            # land. The meta row is the only record of the owner, so a crash or a failed meta write after the rows
            # would leave a table every non-default namespace — its creator included — is refused.
            # A caller that names no embedding model (no production caller) keeps the old behaviour: no meta row is
            # written for it, because a claim row would pin the collection to an unset model.
            claimed = not owners and embedding_model is not None
            if claimed:
                await self._do_claim_collection(db, collection, namespace, embedding_model)
            try:
                chunks_ingested = await self._do_ingest(db, collection, chunks)
            except BaseException:
                if claimed:
                    await self._release_claim(collection, namespace)
                raise
            needs_recompute = False

            batch_vectors = [list(c.vector) for c in chunks]
            if batch_vectors:
                distinct_doc_count = 0 if _is_continuation else len({c.doc_id for c in chunks})
                needs_recompute = await self._do_update_meta_on_add(
                    db, collection, batch_vectors, distinct_doc_count,
                    embedding_model=embedding_model,
                    embedding_dim=len(batch_vectors[0]),
                    namespace=namespace,
                    claimed=claimed,
                )

            return ChunkIngestResult(chunks_ingested=chunks_ingested, needs_recompute=needs_recompute)

    async def write_claim_row(self, collection: str, namespace: str, embedding_model: str) -> None:
        """Replace *collection*'s meta row in *namespace* with a bare claim row (:meth:`_do_claim_collection`).

        The caller holds ``lock_for(collection)`` and has checked that *namespace* owns the collection.

        Raises:
            CollectionLockNotHeldError: if ``lock_for(collection)`` is not held.
        """
        if not self.lock_for(collection).locked():
            raise CollectionLockNotHeldError(f"write_claim_row: lock_for({collection!r}) is not held")
        await self._do_claim_collection(self._require_connected(), collection, namespace, embedding_model)

    async def _do_claim_collection(
        self, db: lancedb.db.AsyncConnection, collection: str, namespace: str, embedding_model: str | None
    ) -> None:
        """Record *namespace* as the owner of *collection* with a bare meta row (counts and centroid unknown).

        Caller must hold ``lock_for(collection)``. The row says ``needs_recompute`` until the write that follows
        replaces it with real counts and centroid (or, for a caller that names no embedding model, until a
        recompute does).
        """
        from archon_search.collection_meta import CollectionMeta

        await self._do_write_meta_unlocked(
            db,
            collection,
            CollectionMeta(
                name=collection,
                namespace=namespace,
                active_embedding_model=embedding_model or "",
                needs_recompute=True,
                schema_version=STORE_SCHEMA_VERSION,
            ),
        )

    async def _release_claim(self, collection: str, namespace: str) -> None:
        """Undo :meth:`_do_claim_collection` after the rows it preceded failed to land; best effort, never raises.

        A claim that cannot be undone stays: an owner on record is the safe state.
        """
        try:
            await self.delete_collection_meta(collection, namespace)
        except Exception:
            logger.warning("could not release the ownership claim on collection %r", collection, exc_info=True)

    async def _do_ingest(self, db, collection: str, chunks: list[ChunkRecord]) -> int:
        table = await db.open_table(collection)
        _schema_names = (await table.schema()).names
        has_ttl_cols = "expires_at" in _schema_names and "scopes" in _schema_names
        if not has_ttl_cols and any(c.expires_at is not None or c.scopes is not None for c in chunks):
            logger.warning(
                "_do_ingest: collection %r has not been migrated to E2a schema (missing expires_at/scopes columns); "
                "TTL and scope data will be silently dropped. Run POST /collections/%s/migrate to apply E2a migrations.",
                collection,
                collection,
            )
        # All-or-nothing: require all 3 columns to be present. If only 1-2 exist (partial migration
        # failure), drop all provenance rather than write to a mismatched schema. Startup re-run
        # of migrate_acl_provenance() heals partial-column state idempotently.
        has_acl_provenance_cols = (
            "acl_source" in _schema_names
            and "acl_sidecar_path" in _schema_names
            and "acl_warning" in _schema_names
        )
        if _has_missing_acl_provenance(chunks, has_acl_provenance_cols):
            logger.warning(
                "_do_ingest: collection %r has not been migrated to G15 schema (missing acl_source/acl_sidecar_path/acl_warning columns); "
                "ACL provenance data will be silently dropped.",
                collection,
            )
        rows = [
            {
                "doc_id": c.doc_id,
                "chunk_id": c.chunk_id,
                "text": c.text,
                "vector": [float(v) for v in c.vector],
                "source_path": c.source_path,
                "indexed_at": c.indexed_at,
                "file_type": c.file_type or "",
                "language": c.language or "",
                "metadata": json.dumps(c.metadata) if c.metadata else "{}",
                "custom_score": float(c.custom_score) if c.custom_score is not None else None,
                "ingested_by": c.ingested_by,
                "updated_at": c.updated_at or c.indexed_at,
                "acl": c.acl,
                **({"expires_at": normalize_iso_utc(c.expires_at) if c.expires_at is not None else None, "scopes": c.scopes} if has_ttl_cols else {}),
                # acl_warning or None: collapse [] to null on storage; reader re-widens null→[] (see decode_row_acl_fields).
                **({"acl_source": c.acl_source, "acl_sidecar_path": c.acl_sidecar_path, "acl_warning": c.acl_warning or None} if has_acl_provenance_cols else {}),
            }
            for c in chunks
        ]
        await table.add(rows)
        return len(chunks)

    # ------------------------------------------------------------------
    # FTS index
    # ------------------------------------------------------------------

    def index_maintenance(self, collection: str) -> AbstractAsyncContextManager[None]:
        """Hold *collection*'s index lock: one index build, compaction or version pruning of its table at a time.

        Lance commits optimistically, so of two that overlap one raises a retryable commit conflict. Chunk writes are
        not held back: they retry on their own, an index build never loses to them, and a compaction that does is
        answered in ``optimize_fts``. A caller that also holds ``lock_for(collection)`` takes this one first: taken the
        other way round, writers would wait on whatever maintenance is in front of it.
        """
        return self._index_locks.hold(collection.casefold())

    async def rebuild_fts_index(self, collection: str, *, language: str = "") -> None:
        """Rebuild the FTS index for *collection*.

        Parameters
        ----------
        collection:
            Name of the collection to rebuild the index for.
        language:
            ISO 639-1 code (e.g. ``"fr"``, ``"de"``) of the dominant language in the
            collection.  When a matching entry is found in ``_LANCEDB_TOKENIZER_MAP``,
            the corresponding LanceDB tokenizer name is passed to ``FTS(language=...)``,
            enabling language-appropriate stemming and stop-word removal.  Unknown or
            empty codes fall back to the LanceDB default (``"English"``).
        """
        self._validate_collection(collection)
        async with self.index_maintenance(collection):
            await self._build_fts_index(collection, language)

    async def _build_fts_index(self, collection: str, language: str) -> None:
        """The body of ``rebuild_fts_index``; the caller holds the collection's index lock."""
        db = self._require_connected()
        from lancedb.index import FTS

        tokenizer_name = _LANCEDB_TOKENIZER_MAP.get(language, "English")
        if language and language not in _LANCEDB_TOKENIZER_MAP:
            logger.warning(
                "rebuild_fts_index: unrecognized language code %r; falling back to English tokenizer",
                language,
            )
        table = await db.open_table(collection)
        await table.create_index("text", config=FTS(language=tokenizer_name), replace=True)

    async def optimize_fts(self, collection: str, *, _index_locked: bool = False) -> None:
        """Incrementally update the FTS index for *collection* via ``table.optimize()``.

        Incorporates rows added or deleted since the last index creation or
        optimize call without rebuilding the full index.  The tokenizer language
        is embedded in the index at creation time and is not reconfigured here.

        A chunk write that commits while the table is being compacted makes Lance
        refuse the compaction; the index is then built anew, which no write can refuse.

        **Lock scope**: this method does NOT acquire the per-collection lock, only
        the index lock (``index_maintenance``), unless *_index_locked* says the
        caller holds it.  In ``delete_document`` the
        call is placed AFTER ``lock.release()`` to avoid holding the lock during
        a potentially long optimize operation (matching the existing
        ``rebuild_fts_index`` convention).
        """
        self._validate_collection(collection)
        db = self._require_connected()
        logger.debug("optimize_fts: collection=%s", collection)
        async with nullcontext() if _index_locked else self.index_maintenance(collection):
            table = await db.open_table(collection)
            indices = await table.list_indices()
            fts_indices = [idx for idx in indices if getattr(idx, "index_type", "") == "FTS"]
            if not fts_indices:
                raise FTSIndexNotFoundError(
                    f"optimize_fts: collection {collection!r} has no FTS index; "
                    "call rebuild_fts_index() first to create the initial index"
                )
            try:
                await table.optimize(
                    cleanup_older_than=timedelta(hours=self._config.maintenance.version_retention_hours)
                )
            except RuntimeError as exc:
                if _LANCE_COMMIT_CONFLICT not in str(exc):
                    raise
                logger.info("A write overtook the compaction of collection %r; rebuilding its FTS index", collection)
                await self._build_fts_index(collection, await self.get_dominant_language(collection))

    async def prune_versions(self, retention: timedelta) -> None:
        """Compact and delete the table versions older than *retention* — the internal tables and every collection.

        ``table.optimize(cleanup_older_than=retention)`` merges small fragments and deletes the manifest,
        transaction and data files of every version older than the window; the newest version is never
        removed, so a reader on it is unaffected. Each collection table is optimized under its index lock and then
        its collection lock, like ``optimize_fts`` in a maintenance pass: the wait for a running index maintenance
        holds no writer back, and a collection whose lock is then not free within ``INGEST_LOCK_TIMEOUT_S`` is
        skipped until the next pass. A table that fails is logged and the others still run.

        Raises:
            RuntimeError: if the store is not connected.
        """
        db = self._require_connected()
        for name in await list_all_table_names(db):
            if name in (_META_TABLE, FILE_MEMORY_TABLE):
                await self._prune_table_logged(name, retention)
            elif _COLLECTION_RE.fullmatch(name):
                async with self.index_maintenance(name):
                    lock = self.lock_for(name)
                    try:
                        await asyncio.wait_for(lock.acquire(), timeout=INGEST_LOCK_TIMEOUT_S)
                    except TimeoutError:
                        logger.debug("prune_versions: %s skipped — collection locked", name)
                        continue
                    try:
                        await self._prune_table_logged(name, retention)
                    finally:
                        lock.release()

    async def _prune_table_logged(self, name: str, retention: timedelta) -> None:
        try:
            await self._prune_table(name, retention)
        except Exception:  # one table's failure must not stop the others
            logger.warning("prune_versions failed for table %s; it is retried next pass", name, exc_info=True)

    async def _prune_table(self, name: str, retention: timedelta) -> None:
        table = await self._require_connected().open_table(name)
        # A restore point of a collection that is neither rebuilding nor quarantined is a leftover that only pins files.
        if not self.model_switch.refuses_writes(name):
            await self.model_switch.drop_leftover_tags(table)
        await table.optimize(cleanup_older_than=retention)

    # ------------------------------------------------------------------
    # Description sample: the port reads behind the open-chunk draw (C2, C3 ``DescriptionStore``)
    # ------------------------------------------------------------------

    async def _open_chunk_table_for_read(
        self, db: lancedb.db.AsyncConnection, collection: str, namespace: str, include_restricted: bool
    ) -> tuple[lancedb.AsyncTable, bool] | None:
        """Return *collection*'s chunk table and whether the read keeps only open rows, or ``None`` without a table.

        Existence is read from the table list, not inferred from an ``open_table`` error: a table that is there but
        cannot be opened is a read failure (:func:`_translate_read_errors` wraps it), never an absent table. The cost is
        one table-list call per read. The read keeps only open rows (``acl`` null) unless *include_restricted*; a table
        from before the ``acl`` column existed has only open rows, so there is nothing to keep apart.
        """
        await self._require_collection_access(db, collection, namespace)
        self.model_switch.refuse_quarantined(collection)
        if collection not in await list_all_table_names(db):
            return None
        table = await db.open_table(collection)
        return table, not include_restricted and "acl" in (await table.schema()).names

    async def list_chunk_ids(
        self, collection: str, namespace: str, include_restricted: bool = False
    ) -> list[str]:
        """List the chunk ids of *collection* sorted by ``chunk_id`` ascending: the pool of the description sample (C2).

        The order is the id order, never the stored row order (which shifts with compaction and re-ingest), so the
        same rows always give the same list. A chunk is *open* when its ``acl`` is null, exactly: a chunk with any ACL,
        deny-all ``[]`` included, is listed only when *include_restricted* is true (the operator's switch for a local
        provider). A table from before the ``acl`` column existed has only open rows.

        Memory is one id per listed chunk, plus its ``acl`` list while the open rows are picked out (the draw needs
        every open id to space its picks over all of them); the filter and the sort run off the event loop.

        *namespace* is the collection's namespace and follows the ownership rule of the other store calls.

        Returns:
            The ids, or ``[]`` when the read worked and found none, or the collection has no table.

        Raises:
            StoreReadError: LanceDB or the disk failed while reading; never an empty result.
            CollectionOwnershipError: another namespace owns *collection*.
            RuntimeError: if the store is not connected.
            ValueError: if *collection* or *namespace* is invalid.
        """
        self._validate_collection(collection)
        _validate_namespace(namespace)
        db = self._require_connected()
        with _translate_read_errors(collection):
            opened = await self._open_chunk_table_for_read(db, collection, namespace, include_restricted)
            if opened is None:
                return []
            table, open_only = opened
            rows = await table.query().select(["chunk_id", "acl"] if open_only else ["chunk_id"]).to_arrow()
            return await asyncio.to_thread(_sorted_chunk_ids, rows, open_only=open_only)

    async def read_excerpts(
        self, collection: str, namespace: str, chunk_ids: list[str], include_restricted: bool = False
    ) -> list[str]:
        """Read the text of each chunk in *chunk_ids* from *collection*, in the order the ids are given (C2).

        An id with no stored chunk (deleted since it was listed) is left out, and so is a chunk that carries an ACL
        now unless *include_restricted* is true: a re-ingest keeps the chunk ids, so a chunk listed as open can turn
        restricted before it is read, and its text must not reach the model. The others keep their order.

        An empty *chunk_ids* returns ``[]`` before the ownership check and any read; *namespace* otherwise follows the
        ownership rule of the other store calls. The ids go into one ``IN`` clause, so a caller passes the few it
        needs (at most ``max_sample_chunks``), not a whole collection.

        Returns:
            The texts, or ``[]`` for no ids or a collection with no table.

        Raises:
            StoreReadError: LanceDB or the disk failed while reading; never an empty result.
            CollectionOwnershipError: another namespace owns *collection*.
            RuntimeError: if the store is not connected.
            ValueError: if *collection* or *namespace* is invalid.
        """
        self._validate_collection(collection)
        _validate_namespace(namespace)
        db = self._require_connected()
        if not chunk_ids:
            return []
        with _translate_read_errors(collection):
            opened = await self._open_chunk_table_for_read(db, collection, namespace, include_restricted)
            if opened is None:
                return []
            table, open_only = opened
            columns = ["chunk_id", "text", "acl"] if open_only else ["chunk_id", "text"]
            # chunk_ids come from the caller; _where_in quotes each one (defense in depth)
            rows = await table.query().where(_where_in("chunk_id", chunk_ids)).select(columns).to_list()
        text_by_id = {row["chunk_id"]: row["text"] for row in rows if not open_only or row.get("acl") is None}
        return [text_by_id[chunk_id] for chunk_id in chunk_ids if chunk_id in text_by_id]

    # ------------------------------------------------------------------
    # Reindex (metadata backfill for pre-A1 collections)
    # ------------------------------------------------------------------

    async def reindex_metadata(
        self,
        collection: str,
        *,
        dry_run: bool = False,
        normalize_timestamps: bool = True,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> ReindexResult:
        """Refresh metadata fields on every row in *collection*.

        - ``file_type`` re-derived from ``Path(source_path).suffix.lower().lstrip('.')``.
        - ``updated_at`` set to the source file's mtime in UTC ISO 8601 if the
          file still exists; otherwise preserved (with a warning).
        - Legacy ``ingested_by == "archon-search-cli"`` is rewritten to
          ``"reindex"``. Canonical members are preserved.

        Reads RAW LanceDB rows — does NOT route through ``normalize_ingested_by``
        (Task 6.2 requirement), so legacy values are visible and rewriteable.

        Holds the per-collection lock for the full duration (no timeout — the
        reindex is the holder). The row loop awaits once per unique
        ``source_path`` (the offloaded ``stat``), so a ``CancelledError`` there
        discards the accumulated ``updates`` batch.

        A collection without a chunk table has no row to refresh: all counts are zero.

        Raises :class:`StoreRebuildingError` at once, unless *dry_run*, while *collection* refuses writes.
        """
        from archon_search.constants import LEGACY_INGESTED_BY

        self._validate_collection(collection)
        db = self._require_connected()
        result = ReindexResult()
        self.model_switch.refuse_quarantined(collection)  # a preview reads the chunks too

        async with self._chunk_write_lock(collection, wait_forever=True, writes=not dry_run):
            if collection not in await list_all_table_names(db):
                return result
            table = await db.open_table(collection)
            rows = await table.query().to_list()
            updates: list[tuple[str, dict[str, str]]] = []
            # source_path -> os.stat_result or the OSError it raised. Every chunk of
            # a document repeats the same path, so this collapses N rows to one stat.
            stat_cache: dict[str, Any] = {}

            for row in rows:
                result.processed += 1
                source_path = row.get("source_path") or ""
                stored_file_type = row.get("file_type") or ""
                stored_updated_at = row.get("updated_at") or ""
                stored_ingested_by = row.get("ingested_by") or ""

                new_file_type = (
                    Path(source_path).suffix.lower().lstrip(".") if source_path else ""
                )

                new_updated_at = stored_updated_at
                if source_path:
                    if source_path not in stat_cache:
                        try:
                            # Offloaded: stat is a blocking syscall; one hop per file.
                            stat_cache[source_path] = await asyncio.to_thread(
                                Path(source_path).stat
                            )
                        except OSError as exc:
                            stat_cache[source_path] = exc
                    cached = stat_cache[source_path]
                    if isinstance(cached, OSError):
                        result.warnings.append(f"missing-source: {source_path}")
                    else:
                        mtime_dt = datetime.fromtimestamp(cached.st_mtime, tz=UTC)
                        new_updated_at = (
                            normalize_iso_utc(mtime_dt)
                            if normalize_timestamps
                            else mtime_dt.isoformat()
                        )

                if stored_ingested_by == LEGACY_INGESTED_BY:
                    new_ingested_by = "reindex"
                else:
                    new_ingested_by = stored_ingested_by

                # Timestamp normalization pass
                stored_indexed_at = row.get("indexed_at") or ""
                new_indexed_at = stored_indexed_at
                ts_row_changed = False
                if normalize_timestamps:
                    if stored_indexed_at and not _FIXED_WIDTH_TS_RE.match(stored_indexed_at):
                        try:
                            new_indexed_at = normalize_iso_utc(stored_indexed_at)
                            ts_row_changed = True
                        except (ValueError, OverflowError):
                            result.warnings.append(f"bad-indexed_at: {stored_indexed_at}")
                    if new_updated_at and not _FIXED_WIDTH_TS_RE.match(new_updated_at):
                        try:
                            new_updated_at = normalize_iso_utc(new_updated_at)
                            ts_row_changed = True
                        except (ValueError, OverflowError):
                            result.warnings.append(f"bad-updated_at: {new_updated_at}")
                if ts_row_changed:
                    result.ts_normalized += 1

                differs = (
                    new_file_type != stored_file_type
                    or new_updated_at != stored_updated_at
                    or new_ingested_by != stored_ingested_by
                    or new_indexed_at != stored_indexed_at
                )
                if not differs:
                    continue

                updates.append((
                    row["chunk_id"],
                    {
                        "file_type": new_file_type,
                        "updated_at": new_updated_at,
                        "ingested_by": new_ingested_by,
                        "indexed_at": new_indexed_at,
                    },
                ))

                if progress_cb is not None and result.processed % _REINDEX_PROGRESS_INTERVAL == 0:
                    progress_cb(result.processed, len(rows))

            if not dry_run:
                for chunk_id, vals in updates:
                    await table.update(
                        where=_where_eq("chunk_id", chunk_id),
                        updates=vals,
                    )
                    result.updated += 1
            # No FTS maintenance here: only file_type, updated_at, ingested_by, and
            # indexed_at are written — the text column (the sole FTS-indexed column)
            # is never modified by reindex_metadata, so the FTS index is unaffected.
            if progress_cb is not None:
                progress_cb(result.processed, len(rows))
        return result

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    async def hybrid_search_with_trace(
        self,
        collection: str,
        query_vector: list[float] | None,
        query_text: str,
        candidate_depth: int,
        filters: SearchFilters | None = None,
        scope_filter: str | None = None,
    ) -> list[ScoredSearchCandidate]:
        """Thin instance-method delegate to module-level _hybrid_search_with_trace.

        Used both for eval/debug observability and as the production search backend
        for the RAG Fusion path (Task 2.2, C5).  The *filters* parameter is compiled
        by ``build_where`` into a predicate applied to both search legs.  A ``None``
        *query_vector* skips the vector leg and fuses the FTS leg alone (S290).
        The optional *scope_filter* restricts results to chunks whose ``scopes`` list contains
        the given value (exact match); unscoped chunks (``scopes IS NULL``) always
        pass through as shared/global.  Wildcard suffixes (``"user:*"``) are not
        applied at the SQL level — the caller must post-filter.
        """
        return await _hybrid_search_with_trace(
            self, collection, query_vector, query_text, candidate_depth,
            filters=filters, scope_filter=scope_filter,
        )

    async def has_vector_index(self, collection: str) -> bool:
        """Return True if *collection* has a vector column in its LanceDB schema.

        Forward-compatibility guard: all current collections always have a vector
        column (created via ``ensure_collection``), but FTS-only collections
        created in future may not.  Returns False when the collection does not
        exist.  O(1) — reads Arrow schema metadata only.
        """
        self._validate_collection(collection)
        db = self._require_connected()
        try:
            table = await db.open_table(collection)
        except ValueError:
            return False
        schema = await table.schema()
        try:
            schema.field("vector")
            return True
        except KeyError:
            return False

    # ------------------------------------------------------------------
    # Delete
    # ------------------------------------------------------------------


    async def delete_document(
        self,
        collection: str,
        doc_id: str,
        namespace: str = DEFAULT_NAMESPACE,
        *,
        visible_to: str | None = None,
        skip_fts_optimize: bool = False,
    ) -> int:
        """Delete all chunks for *doc_id* from *collection*, hidden ones included.

        Parameters
        ----------
        collection:
            Name of the collection to delete from.
        doc_id:
            64-hex-char document identifier.
        namespace:
            The owner namespace: it must own *collection* (:class:`CollectionOwnershipError` otherwise, before any row
            is touched), and it keys the centroid bookkeeping. Not the caller's when an admin deletes.
        visible_to:
            When given, a document that has chunks, none of which passes ``is_acl_allowed`` for this namespace, is
            refused (:class:`DocumentHidden`). Checked under the collection lock; a table without an ``acl`` column
            hides nothing. ``None`` (ingest replace, sync, maintenance) deletes whatever the chunk ACLs say.
        skip_fts_optimize:
            When ``True``, suppress the post-delete FTS maintenance call.
            Pass ``True`` from ingest paths that will call ``optimize_fts``
            (or ``rebuild_fts_index`` under Plan B) separately at batch end,
            to avoid redundant per-file FTS operations.  Default ``False``
            maintains FTS coherence on standalone deletes.

        Returns:
            The number of chunks removed: 0 for no table or no such document.

        Raises:
            DocumentHidden: *visible_to* may see none of the document's chunks; nothing is removed.
            StoreReadError: the ownership or ACL read failed; nothing is removed.
            CollectionOwnershipError: another namespace owns *collection*.
            StoreBusyError: the collection lock was not acquired in time.
            StoreRebuildingError: at once, while *collection* refuses writes.
            RuntimeError: if the store is not connected.
            ValueError: if *collection*, *doc_id* or *namespace* is invalid.
        """
        self._validate_collection(collection)
        db = self._require_connected()
        if not is_valid_doc_id(doc_id):
            raise ValueError(f"Invalid doc_id: {doc_id!r} — must be 64 hex chars")
        _validate_namespace(namespace)
        count: int = 0
        async with self._chunk_write_lock(collection):
            with _translate_read_errors(collection):
                await self._require_collection_access(db, collection, namespace)
            try:
                table = await db.open_table(collection)
            except ValueError:
                return 0
            if visible_to is not None:
                with _translate_read_errors(collection):
                    hidden = await self._is_document_hidden(table, doc_id, visible_to)
                if hidden:
                    raise DocumentHidden
            del_vectors = await self._do_fetch_doc_vectors_unlocked(db, collection, doc_id)
            # doc_id validated above by is_valid_doc_id; _where_eq is defense-in-depth
            count = await table.count_rows(_where_eq("doc_id", doc_id))
            # Also without chunks: a file that cleanup removed has only its remembered row.
            await self._file_memory.forget(collection, doc_id)
            if count == 0:
                return 0
            # doc_id validated above by is_valid_doc_id; _where_eq is defense-in-depth
            await table.delete(_where_eq("doc_id", doc_id))
            await self._do_subtract_meta_on_delete(db, collection, del_vectors, namespace=namespace)
        # FTS maintenance is performed AFTER lock release to avoid holding the lock
        # during a potentially long optimize/rebuild operation.
        if count > 0 and not skip_fts_optimize:
            if self.supports_incremental_fts_delete:
                try:
                    await self.optimize_fts(collection)
                except FTSIndexNotFoundError:
                    # No FTS index exists yet — no phantom hits are possible.
                    logger.debug(
                        "optimize_fts skipped for collection %r: no FTS index present",
                        collection,
                    )
            else:
                dominant_lang = await self.get_dominant_language(collection)
                await self.rebuild_fts_index(collection, language=dominant_lang)
        return count

    async def _is_document_hidden(self, table: lancedb.AsyncTable, doc_id: str, namespace: str) -> bool:
        """Whether *doc_id* has chunks and none of them passes the chunk ACL for *namespace* (``list_documents``' rule)."""
        if "acl" not in (await table.schema()).names:
            return False
        rows = await table.query().where(_where_eq("doc_id", doc_id)).select(["acl"]).to_arrow()
        acls = rows.column("acl").to_pylist()
        return bool(acls) and not any(is_acl_allowed(acl, namespace) for acl in acls)

    async def delete_by_source_path(
        self,
        collection: str,
        source_path: str,
        namespace: str = DEFAULT_NAMESPACE,
        *,
        skip_fts_optimize: bool = False,
    ) -> int:
        """Delete all chunks for a source file by computing its doc_id.

        ``source_path`` is resolved by ``doc_id_for_source_path``, the same
        derivation ingest uses; a relative path resolves against the current
        working directory at call time.

        ``skip_fts_optimize`` is forwarded to ``delete_document``; pass
        ``True`` from batch callers (e.g. sync.py delete loop) to suppress
        per-file FTS maintenance in favour of a single batch-end call.
        """
        # Offloaded: resolve() walks the path with blocking readlink/stat syscalls.
        doc_id = await asyncio.to_thread(doc_id_for_source_path, source_path)
        return await self.delete_document(
            collection, doc_id, namespace=namespace, skip_fts_optimize=skip_fts_optimize
        )

    # ------------------------------------------------------------------
    # List documents
    # ------------------------------------------------------------------

    async def list_documents(self, collection: str, namespace: str) -> list[DocumentInfo]:
        """Every document of *collection* visible to *namespace*, in no particular order, from one uncapped scan.

        A document is visible when at least one of its chunks passes the chunk ACL for *namespace*
        (the rule search applies: ``is_acl_allowed``). A document all of whose chunks are hidden is
        absent — its id and source path are never disclosed. ``chunk_count``, ``scopes``, ``source_path`` (the
        smallest) and ``indexed_at`` (the latest) are taken over the visible chunks only. Ordering and paging
        belong to ``DocumentsService``.

        Returns:
            The documents, or ``[]`` when the read worked and found none, or the collection has no table.

        Raises:
            StoreReadError: the table is there but cannot be opened, described or read; never an empty result.
            CollectionOwnershipError: another namespace owns *collection*.
            RuntimeError: if the store is not connected.
            ValueError: if *collection* or *namespace* is invalid.
        """
        self._validate_collection(collection)
        _validate_namespace(namespace)
        db = self._require_connected()
        with _translate_read_errors(collection):
            # include_restricted: the chunk ACL is applied here, per namespace.
            opened = await self._open_chunk_table_for_read(db, collection, namespace, include_restricted=True)
            if opened is None:
                return []
            table, _ = opened
            names = (await table.schema()).names
            columns = ["doc_id", "source_path", "indexed_at"]
            columns += [optional for optional in ("scopes", "acl") if optional in names]
            rows = await table.query().select(columns).to_arrow()
            return await asyncio.to_thread(_visible_documents, rows, namespace)

    # ------------------------------------------------------------------
    # TTL expiry query
    # ------------------------------------------------------------------

    async def list_expiring_documents(
        self, collection: str, namespace: str, now: str, cutoff: str
    ) -> list[ExpiringDocumentInfo]:
        """Every file of *collection* with a visible chunk dated at or before *cutoff*, in no particular order.

        Overdue files are included; ``overdue`` is ``expires_at < now``. Visibility is that of :meth:`list_documents`,
        and every value is taken over the visible chunks only. One filtered row count decides whether to read at all;
        the read is uncapped and takes every chunk, because a file's chunk count includes undated and later-dated ones.
        *now* and *cutoff* are ``normalize_iso_utc`` strings. Ordering and paging belong to ``DocumentsService``.

        Returns:
            The files, or ``[]`` when the read worked and found none, the collection has no table, or the table has no
            ``expires_at`` column (never migrated).

        Raises:
            StoreReadError: the table is there but cannot be opened, described or read; never an empty result.
            CollectionOwnershipError: another namespace owns *collection*.
            RuntimeError: if the store is not connected.
            ValueError: if *collection* or *namespace* is invalid.
        """
        self._validate_collection(collection)
        _validate_namespace(namespace)
        db = self._require_connected()
        with _translate_read_errors(collection):
            # include_restricted: the chunk ACL is applied here, per namespace.
            opened = await self._open_chunk_table_for_read(db, collection, namespace, include_restricted=True)
            if opened is None:
                return []
            table, _ = opened
            names = (await table.schema()).names
            if "expires_at" not in names:
                return []
            if not await table.count_rows("expires_at <= " + _sql_quote_str(cutoff)):
                return []
            columns = ["doc_id", "source_path", "expires_at"]
            if "acl" in names:
                columns.append("acl")
            rows = await table.query().select(columns).to_arrow()
            return await asyncio.to_thread(_expiring_documents, rows, namespace, now, cutoff)

    async def prune_expired_chunks(self, collection: str, namespace: str) -> list[str]:
        """Delete expired chunks and return doc_ids whose chunks are all gone.

        Implementation:
        1. SELECT bounded snapshots of expired rows and collect deduplicated ``doc_ids``.
        2. Remember each document's tags, expiry date and file time (:meth:`remember_file`), so that a later
           re-read does not add a removed file back.
        3. DELETE expired rows for each selected doc-id batch.
        4. Return only doc IDs with no remaining chunks after that delete.
        5. Repeat until no expired rows remain.

        Each batch runs under ``lock_for(collection)`` (:meth:`locked_collection`), so no write of the collection
        lands between what is remembered and what is deleted; the caller holds no lock of the collection.

        Maintenance uses the returned IDs for best-effort doc-scoped graph cleanup, so
        this method returns the complete set of fully-pruned doc IDs. The scan is
        intentionally bounded per iteration to avoid materializing a large TTL backlog
        at once.

        Returned doc_ids are deduplicated (one entry per document, not per chunk).

        Pre-migration guard: if the ``expires_at`` column is absent, returns ``[]``
        immediately without touching the table.

        Raises:
            StoreBusyError: if the collection lock was not acquired in time; earlier batches stay pruned.
            StoreRebuildingError: while *collection* refuses writes and nothing is pruned yet. A refusal after a pruned
                batch ends the run instead and returns what those batches removed, so their follow-up still runs.

        The ``namespace`` parameter is accepted for API symmetry only.  The delete
        operates on the entire collection table — it is NOT scoped to a single
        namespace.  All namespaces sharing the collection lose their expired chunks.
        Public collection metadata prevents a collection name from being registered
        under multiple namespaces, so normal maintenance has one graph namespace per
        physical chunk table.
        """
        self._validate_collection(collection)
        db = self._require_connected()
        try:
            table = await db.open_table(collection)
        except ValueError:
            return []

        schema = await table.schema()
        if "expires_at" not in schema.names:
            return []

        now_utc_iso = normalize_iso_utc(datetime.now(UTC))
        expired_pred = "expires_at IS NOT NULL AND expires_at < " + _sql_quote_str(now_utc_iso)
        fully_pruned_doc_ids: dict[str, None] = {}

        # The expired rows alone give what is remembered: they hold a document's earliest date.
        columns = ["doc_id", *(c for c in ("expires_at", "scopes", "updated_at") if c in schema.names)]

        pruned_a_batch = False
        while True:
            try:
                async with self._chunk_write_lock(collection):
                    raw_rows = (
                        await table.query()
                        .where(expired_pred)
                        .select(columns)
                        .limit(_EXPIRING_SCAN_CEILING)
                        .to_list()
                    )
                    memories = memories_of_rows(raw_rows)
                    if not memories:
                        break

                    await self._file_memory.remember(collection, memories)
                    await table.delete("(" + expired_pred + ") AND " + _where_in("doc_id", list(memories)))
                    for doc_id in memories:
                        remaining_rows = (
                            await table.query()
                            .where(_where_eq("doc_id", doc_id))
                            .select(["doc_id"])
                            .limit(1)
                            .to_list()
                        )
                        if not remaining_rows:
                            fully_pruned_doc_ids[doc_id] = None
                    pruned_a_batch = True
            except StoreRebuildingError:
                # Between batches the lock is free, so a rebuild may be marked there.
                if not pruned_a_batch:
                    raise
                break

        return list(fully_pruned_doc_ids)

    # ------------------------------------------------------------------
    # Tags and expiry date of a file
    # ------------------------------------------------------------------

    def _validate_document(self, collection: str, doc_id: str) -> None:
        self._validate_collection(collection)
        if not is_valid_doc_id(doc_id):
            raise ValueError(f"Invalid doc_id: {doc_id!r} — must be 64 hex chars")

    async def document_retention(self, collection: str, doc_id: str) -> FileMemory | None:
        """The tags, expiry date and file time the stored chunks of *doc_id* carry; None without chunks.

        A table without the tag and expiry columns answers None for both. The caller has checked the collection's
        ownership.
        """
        self._validate_document(collection, doc_id)
        try:
            table = await self._require_connected().open_table(collection)
        except ValueError:
            return None
        names = (await table.schema()).names
        columns = ["doc_id", *(c for c in ("expires_at", "scopes", "updated_at") if c in names)]
        rows = await table.query().where(_where_eq("doc_id", doc_id)).select(columns).to_list()
        return memories_of_rows(rows).get(doc_id)

    async def remember_file(self, collection: str, doc_id: str, memory: FileMemory) -> None:
        """Keep *memory* for a document, replacing what was kept."""
        self._validate_document(collection, doc_id)
        await self._file_memory.remember(collection, {doc_id: memory})

    async def recall_file(self, collection: str, doc_id: str) -> FileMemory | None:
        """What is kept for a document, or None."""
        self._validate_document(collection, doc_id)
        return await self._file_memory.recall(collection, doc_id)

    async def forget_file(self, collection: str, doc_id: str) -> None:
        """Drop what is kept for a document, if anything."""
        self._validate_document(collection, doc_id)
        await self._file_memory.forget(collection, doc_id)

    async def count_expired_chunks(self, collection: str, namespace: str) -> int:
        """Return the live count of chunks where ``expires_at IS NOT NULL AND expires_at < now``.

        Used by ``GET /status`` maintenance sub-object to report ``expired_chunk_count``
        as a point-in-time snapshot (not a pruning-run artifact).

        Pre-migration guard: if the ``expires_at`` column is absent, returns ``0``
        immediately without raising.

        The ``namespace`` parameter is accepted for API symmetry only.  The count
        spans the entire collection table — it is NOT scoped to a single namespace.
        All namespaces sharing the collection contribute to the count.
        """
        self._validate_collection(collection)
        db = self._require_connected()
        try:
            table = await db.open_table(collection)
        except ValueError:
            return 0

        schema = await table.schema()
        if "expires_at" not in schema.names:
            return 0

        now_utc_iso = normalize_iso_utc(datetime.now(UTC))
        pred = "expires_at IS NOT NULL AND expires_at < " + _sql_quote_str(now_utc_iso)
        return await table.count_rows(pred)

    # ------------------------------------------------------------------
    # Fetch adjacent chunks
    # ------------------------------------------------------------------

    async def fetch_adjacent_chunks(
        self,
        collection: str,
        doc_id: str,
        center_idx: int,
        window: int,
    ) -> list[ChunkRecord]:
        """Return the chunks within *window* of ``center_idx`` for *doc_id*, excluding it.

        Chunk indices are addressed by the ``{doc_id}-{i:06d}`` naming scheme
        set at ingest time. Returns an empty list if *collection* does not
        exist, or if the window (after clamping the lower bound to 0) is empty.
        Callers must bound *window*: it builds up to ``2 * window`` chunk ids and an
        ``IN`` predicate of that size.

        Each record carries the stored ``acl``, ``scopes`` and ACL provenance
        (``decode_row_acl_fields``) for internal consumers; the neighbour wire schema
        ``ContextChunkSchema`` (``server/schemas.py``) exposes only ``acl``.

        Raises:
            RuntimeError: if the store is not connected.
            ValueError: if *collection* or *doc_id* is invalid.
        """
        self._validate_collection(collection)
        db = self._require_connected()
        if not is_valid_doc_id(doc_id):
            raise ValueError(f"Invalid doc_id: {doc_id!r}")
        target_ids = [
            f"{doc_id}-{i:06d}"
            for i in range(max(0, center_idx - window), center_idx + window + 1)
            if i != center_idx
        ]

        if not target_ids:
            return []

        try:
            table = await db.open_table(collection)
        except ValueError:
            return []

        # chunk_ids are constructed from doc_id (validated by is_valid_doc_id); _where_in is defense-in-depth
        rows = (
            await table.query()
            .where(_where_in("chunk_id", target_ids))
            .to_list()
        )

        result = [
            ChunkRecord(
                doc_id=r["doc_id"],
                chunk_id=r["chunk_id"],
                text=r["text"],
                vector=list(r["vector"]),
                source_path=r["source_path"],
                custom_score=r.get("custom_score"),
                **decode_row_common_fields(r),
                **decode_row_acl_fields(r),
            )
            for r in rows
        ]
        result.sort(key=lambda c: c.chunk_id)
        return result

    async def get_chunks_by_ids(
        self,
        collection: str,
        chunk_ids: list[str],
    ) -> list[dict]:
        """Batch-fetch chunk rows by *chunk_ids*; silently skip missing IDs.

        Returns a list of raw row dicts for all *chunk_ids* that exist in
        *collection*.  IDs that have been deleted or were never inserted are
        omitted without error.  Returns ``[]`` for an empty *chunk_ids* list
        without making any DB call.

        Used by ``CommunityBuilder`` and ``SearchPipeline._search_graph_mode()``
        to materialise representative chunks from stored community data, and
        by the import worker's resume ownership check, which compares a stored
        row's ``indexed_at`` with the archived one. Callers must treat the
        result as unordered — LanceDB does not guarantee insertion-order recall.

        SQL predicates use ``_where_in`` from ``store_filters`` — never f-strings.
        """
        return await self._query_rows_by_chunk_ids(collection, chunk_ids)

    async def stored_chunk_ids(self, collection: str, chunk_ids: list[str]) -> set[str]:
        """Return the subset of *chunk_ids* stored in *collection*, reading only the ``chunk_id`` column.

        Returns an empty set for an empty *chunk_ids* list (without a DB call) or a missing collection.
        Used by the import worker to skip chunks a failed run already stored.
        """
        rows = await self._query_rows_by_chunk_ids(collection, chunk_ids, columns=["chunk_id"])
        return {row["chunk_id"] for row in rows}

    async def _query_rows_by_chunk_ids(
        self, collection: str, chunk_ids: list[str], columns: list[str] | None = None,
    ) -> list[dict]:
        """Return the rows of *collection* whose ``chunk_id`` is in *chunk_ids*, only *columns* when given.

        Returns ``[]`` for an empty *chunk_ids* list (without a DB call) or a missing collection.
        """
        if not chunk_ids:
            return []
        self._validate_collection(collection)
        db = self._require_connected()
        try:
            table = await db.open_table(collection)
        except (ValueError, FileNotFoundError):
            return []
        # chunk_ids are supplied by the caller; _where_in is defense-in-depth
        query = table.query().where(_where_in("chunk_id", chunk_ids))
        if columns is not None:
            query = query.select(columns)
        return list(await query.to_list())

    async def get_chunks_for_doc(
        self,
        collection: str,
        doc_id: str,
    ) -> list[dict]:
        """Return all chunk rows for *doc_id* in *collection*.

        Used by ``CommunityBuilder`` to build the MMR candidate pool for a
        community — ``GraphNode.source_doc_id`` is the only doc reference stored
        on a node, so fetching all chunks for that document is the only way to
        discover candidate chunks when no direct chunk_id mapping exists.

        Returns ``[]`` if the collection does not exist or has no chunks for
        *doc_id*.  Never raises for a missing collection.

        SQL predicate uses ``_where_eq`` from ``store_filters`` — never f-strings.
        """
        self._validate_collection(collection)
        db = self._require_connected()
        try:
            table = await db.open_table(collection)
        except (ValueError, FileNotFoundError):
            return []
        # doc_id is a caller-supplied value; _where_eq is defense-in-depth
        rows = await table.query().where(_where_eq("doc_id", doc_id)).to_list()
        return list(rows)

    async def get_all_vectors(self, collection: str) -> list[list[float]]:
        """Return all embedding vectors stored in the collection.

        Returns an empty list if the collection does not exist.
        Used by :meth:`SearchPipeline.recompute_collection_meta`.
        """
        self._validate_collection(collection)
        db = self._require_connected()
        try:
            table = await db.open_table(collection)
        except ValueError:
            return []
        rows = await table.query().select(["vector"]).to_list()
        return [list(r["vector"]) for r in rows if r.get("vector") is not None]

    async def count_documents(self, collection: str) -> int:
        """Return the number of distinct documents (by doc_id) in a collection.

        Counts every document, whatever the chunk ACL says.  Returns 0 if the collection does
        not exist.
        """
        self._validate_collection(collection)
        db = self._require_connected()
        try:
            table = await db.open_table(collection)
        except ValueError:
            return 0
        rows = await table.query().select(["doc_id"]).to_list()
        return len({r["doc_id"] for r in rows})

    async def _chunk_acl_rows(self, collection: str) -> list[tuple[str, str, list[str] | None]]:
        """Return ``(doc_id, chunk_id, acl)`` for every chunk, reading only those three columns.

        ``acl`` is ``None`` (open) for every chunk of a table that predates the ``acl`` column.
        Returns ``[]`` for a missing collection.
        """
        self._validate_collection(collection)
        db = self._require_connected()
        try:
            table = await db.open_table(collection)
        except (ValueError, FileNotFoundError):
            return []
        columns = ["doc_id", "chunk_id"]
        if "acl" in (await table.schema()).names:
            columns.append("acl")
        rows = await table.query().select(columns).to_list()
        return [(r["doc_id"], r["chunk_id"], decode_row_acl_fields(r)["acl"]) for r in rows]

    async def get_chunk_visibility(self, collection: str, namespace: str) -> ChunkVisibility:
        """Return which chunks/documents of *collection* the chunk ACL hides from *namespace*.

        The input of the graph surfaces, which must show *namespace*
        no more than search would. Reads only ``doc_id``, ``chunk_id`` and ``acl``.
        """
        return ChunkVisibility.from_chunk_acls(await self._chunk_acl_rows(collection), namespace)

    async def get_stored_vector_dimension(
        self, collection: str, namespace: str = DEFAULT_NAMESPACE
    ) -> int | None:
        """Return the fixed-size list dimension of the ``vector`` column in *collection*.

        Returns ``None`` if the table does not exist.  This is O(1) — reads Arrow
        schema metadata only, no row scan.

        The *namespace* parameter is accepted for API symmetry but does not affect
        table-name resolution (the collection name is the table name).
        """
        self._validate_collection(collection)
        db = self._require_connected()
        try:
            table = await db.open_table(collection)
        except ValueError:
            return None
        schema = await table.schema()
        try:
            vector_field = schema.field("vector")
        except KeyError:
            return None
        return vector_field.type.list_size

    async def count_chunks(self, collection: str, namespace: str) -> int:
        """Return the total number of chunks (rows) in *collection*.

        Returns ``0`` if the collection does not exist.  This is O(1) —
        uses ``table.count_rows()`` which reads metadata only.

        *namespace* must own *collection*: another namespace's raises :class:`CollectionOwnershipError` (the count
        would otherwise confirm the collection exists). An orphan table is counted only for ``default``.
        """
        self._validate_collection(collection)
        db = self._require_connected()
        await self._require_collection_access(db, collection, namespace)
        try:
            table = await db.open_table(collection)
        except ValueError:
            return 0
        return await table.count_rows()

    async def list_chunks_raw(self, collection: str, namespace: str) -> AsyncIterator[dict]:
        """Yield every chunk row in *collection* as a raw dict.

        Includes all persisted fields: ``doc_id``, ``chunk_id``, ``text``,
        ``vector`` (as a list of floats), ``source_path``, ``indexed_at``,
        ``file_type``, ``language``, ``metadata``, ``custom_score``,
        ``ingested_by``, ``updated_at``, ``expires_at``, and the
        ``decode_row_acl_fields`` set: ``acl``, ``scopes``, ``acl_source``,
        ``acl_sidecar_path`` and ``acl_warning``.

        ``expires_at``, ``scopes`` and the ACL provenance fields are ``None``
        (``acl_warning``: ``[]``) on pre-migration collections that do not yet
        have those columns.

        Unlike ``metadata``, which is passed through as the raw stored JSON
        string, the other descriptive columns go through ``decode_row_common_fields``
        (null strings to ``""``, ``ingested_by`` normalized, ``updated_at`` falling
        back to ``indexed_at``) and the ACL fields through ``decode_row_acl_fields``
        (lists copied, a stored null ``acl_warning`` widened to ``[]``).

        *namespace* must own *collection* (:class:`CollectionOwnershipError` otherwise), so an export job cannot read
        the rows of a same-named collection another namespace created after the job's own was dropped.

        Returns an empty async iterator if the collection does not exist.
        Uses ``table.query().to_list()`` for a full bulk scan.
        """
        self._validate_collection(collection)
        db = self._require_connected()
        await self._require_collection_access(db, collection, namespace)
        self.model_switch.refuse_quarantined(collection)
        try:
            table = await db.open_table(collection)
        except ValueError:
            return
        rows = await table.query().to_list()
        for r in rows:
            yield {
                "doc_id": r["doc_id"],
                "chunk_id": r["chunk_id"],
                "text": r["text"],
                "vector": list(r["vector"]),
                "source_path": r["source_path"],
                **decode_row_common_fields(r),
                # Overrides the decoded dict: the archive carries the stored JSON string verbatim.
                "metadata": r.get("metadata") or "{}",
                "custom_score": r.get("custom_score"),
                "expires_at": r.get("expires_at"),
                **decode_row_acl_fields(r),
            }

    async def count_untagged_language_chunks(self, collection: str) -> int:
        """Return the number of chunks in *collection* where ``language = ''``.

        These are legacy chunks that were ingested before C2 (language detection)
        was active.  Returns ``0`` if the collection does not exist.

        Uses ``_sql_quote_str`` (not an f-string) for the SQL predicate — consistent
        with the CI guard in ``tests/test_no_fstring_sql.py``.
        """
        self._validate_collection(collection)
        db = self._require_connected()
        try:
            table = await db.open_table(collection)
        except ValueError:
            return 0
        predicate = "language = " + _sql_quote_str("")
        return await table.count_rows(predicate)

    async def get_dominant_language(self, collection: str) -> str:
        """Return the most common non-empty language tag across all chunks in *collection*.

        Uses a Python-side ``Counter`` over a full column scan because LanceDB 0.30.2
        does not support ``GROUP BY`` SQL.  Empty-string tags (``""``) are excluded from
        the tally — they represent untagged (legacy) chunks.

        Returns ``""`` if the collection does not exist, is empty, or all chunks have
        ``language=""``.
        """
        self._validate_collection(collection)
        db = self._require_connected()
        try:
            table = await db.open_table(collection)
        except ValueError:
            return ""
        from collections import Counter

        arrow_table = await table.query().select(["language"]).to_arrow()
        lang_col = arrow_table.column("language")
        # Filter out "" (untagged/legacy) and "unknown" (below-threshold detection) —
        # neither is a valid ISO language code for FTS tokenizer selection.
        detected = [code for code in lang_col.to_pylist() if code and code != "unknown"]
        if not detected:
            return ""
        counts: Counter[str] = Counter(detected)
        return counts.most_common(1)[0][0]

    async def get_acl_stats(self, collection: str) -> tuple[int, int]:
        """Return (acl_protected_count, acl_open_count) for all chunks in a collection.

        acl_protected_count — rows where acl IS NOT NULL.
        acl_open_count      — rows where acl IS NULL.

        Returns (0, 0) if the collection does not exist.
        No namespace filter — aggregate-only operator.
        """
        self._validate_collection(collection)
        db = self._require_connected()
        try:
            table = await db.open_table(collection)
        except ValueError:
            return (0, 0)
        import pyarrow.compute as pc

        arrow_table = await table.query().select(["acl"]).to_arrow()
        acl_col = arrow_table.column("acl")
        acl_open_count = int(pc.sum(pc.is_null(acl_col)).as_py() or 0)
        acl_protected_count = len(acl_col) - acl_open_count
        return (acl_protected_count, acl_open_count)


async def refresh_fts(store: SearchStore, collection: str) -> None:
    """Bring the FTS index of *collection* up to date after a batch of writes.

    Plan B stores rebuild unconditionally. Otherwise ``optimize_fts`` is O(delta); it raises
    ``FTSIndexNotFoundError`` on the first write into a collection, which is the designed
    trigger to create the index (DEBUG, no traceback). Any other optimize failure is a real
    error: WARNING with traceback, then the same rebuild as a safety net.

    A collection whose table was never created (no chunk written yet) has nothing to index, so this is a no-op for
    it. The tables are listed only after a failure, never on the normal path.

    Shared by the ingest pipeline and the collection sync so both treat the same failure the same way.
    """
    if store.supports_incremental_fts_delete:
        try:
            await store.optimize_fts(collection)
            return
        except FTSIndexNotFoundError:
            logger.debug("No FTS index for collection %r yet; building it", collection)
        except Exception as exc:
            # LanceDB refuses to open a missing table with a ``ValueError``; no other failure needs the listing.
            if isinstance(exc, ValueError) and await _has_no_table(store, collection):
                return
            logger.warning(
                "optimize_fts failed for collection %r; falling back to rebuild_fts_index",
                collection,
                exc_info=True,
            )
    dominant_lang = await store.get_dominant_language(collection)
    try:
        await store.rebuild_fts_index(collection, language=dominant_lang)
    except ValueError:
        if not await _has_no_table(store, collection):
            raise


async def _has_no_table(store: SearchStore, collection: str) -> bool:
    """Whether *collection* has no table, so there is nothing to index; logged at DEBUG when so."""
    if collection in await store.table_names():
        return False
    logger.debug("Collection %r has no table yet; no FTS index to refresh", collection)
    return True


# ---------------------------------------------------------------------------
# Private eval / diagnostic trace helper
#
# Raw-score semantics (LanceDB backend):
#   - Vector search rows expose ``_distance`` (lower is better; kind="distance").
#   - FTS rows expose ``_score`` (higher is better; BM25; kind="bm25").
#   - RRF score is a separate fused rank score (higher is better).
#
# When a backend result row omits the expected raw-score field, the
# corresponding score and score_kind are set to ``None`` — never fabricated.
# When no FTS index exists the fts_* fields are all ``None``.
# ---------------------------------------------------------------------------


async def _hybrid_search_with_trace(
    store: SearchStore,
    collection: str,
    query_vector: list[float] | None,
    query_text: str,
    candidate_depth: int,
    filters: SearchFilters | None = None,
    scope_filter: str | None = None,
) -> list[ScoredSearchCandidate]:
    """Internal trace helper — returns full score provenance per candidate.

    Used both for eval/debug observability and as the production search backend
    for the RAG Fusion path (Task 2.2, C5).  The optional *filters* parameter
    applies the same field-predicate logic as ``build_where``.
    The optional *scope_filter* restricts results to chunks whose ``scopes`` list
    contains the given value (exact match); unscoped chunks (``scopes IS NULL``)
    always pass through as shared/global.  Wildcard suffixes are not applied at
    the SQL level — callers must post-filter.

    Args:
        store: A connected :class:`SearchStore` instance.
        collection: Collection name (validated by the store).
        query_vector: Embedding vector for vector search, or ``None`` to skip the
            vector leg entirely and fuse the FTS leg alone (the degraded ranking a
            caller falls back to when no query vector can be produced in time — S290).
        query_text: Text query for FTS search.
        candidate_depth: Maximum number of raw candidates to fetch from each
            search leg.
        filters: Optional field filters applied to both the vector and FTS legs.
        scope_filter: Optional scope tag for exact-match pre-retrieval filtering.
            Unscoped chunks (``scopes IS NULL``) always pass through.

    Returns:
        List of :class:`ScoredSearchCandidate` ordered by descending RRF score.
        Ties are broken by ``chunk_id`` (ascending) for deterministic ordering.
    """
    store._validate_collection(collection)
    db = store._require_connected()
    try:
        table = await db.open_table(collection)
    except ValueError:
        return []

    pred = build_where(filters, scope_filter)

    # --- Vector search (skipped entirely when the caller has no query vector) ---
    vec_rows: list[dict[str, Any]] = []
    # Map chunk_id → (rank, raw_distance | None)
    vec_rank: dict[str, int] = {}
    vec_raw: dict[str, float | None] = {}
    if query_vector is not None:
        with record_stage("vector"):
            vec_q = table.vector_search(query_vector)
            if pred:
                vec_q = vec_q.where(pred)
            vec_rows = await vec_q.limit(candidate_depth).to_list()
            for i, row in enumerate(vec_rows):
                cid = row["chunk_id"]
                vec_rank[cid] = i
                raw = row.get("_distance")
                vec_raw[cid] = float(raw) if raw is not None else None

    # --- FTS search (degrades gracefully when no index); record only on success ---
    fts_rows: list[dict[str, Any]] = []
    fts_rank: dict[str, int] = {}
    fts_raw: dict[str, float | None] = {}
    _fts_t0 = time.perf_counter()
    try:
        fts_q = await table.search(query_text, query_type="fts")
        if pred:
            fts_q = fts_q.where(pred)
        fts_rows = await fts_q.limit(candidate_depth).to_list()
        for i, row in enumerate(fts_rows):
            cid = row["chunk_id"]
            fts_rank[cid] = i
            raw = row.get("_score")
            fts_raw[cid] = float(raw) if raw is not None else None
        _fts_recorder = _stage_recorder.get()
        if _fts_recorder is not None:
            _fts_recorder.record("fts", (time.perf_counter() - _fts_t0) * 1000.0)
    except Exception as exc:
        exc_str = str(exc).lower()
        if "index" in exc_str or "fts" in exc_str:
            logger.warning(
                "FTS index not available for collection %r, trace will have fts_score=None",
                collection,
            )
        else:
            raise

    with record_stage("fuse"):
        all_rows: dict[str, dict[str, Any]] = {r["chunk_id"]: r for r in vec_rows}
        for r in fts_rows:
            all_rows.setdefault(r["chunk_id"], r)

        candidates: list[ScoredSearchCandidate] = []
        for chunk_id, row in all_rows.items():
            in_vec = chunk_id in vec_rank
            in_fts = chunk_id in fts_rank

            v_rank = vec_rank[chunk_id] if in_vec else None
            v_score = vec_raw[chunk_id] if in_vec else None
            # score_kind follows score: if raw score field was absent, kind is also None
            v_kind: str | None = "distance" if (in_vec and v_score is not None) else None

            f_rank = fts_rank[chunk_id] if in_fts else None
            f_score = fts_raw[chunk_id] if in_fts else None
            f_kind: str | None = "bm25" if (in_fts and f_score is not None) else None

            rrf = 0.0
            if in_vec:
                rrf += _rrf_score(vec_rank[chunk_id])
            if in_fts:
                rrf += _rrf_score(fts_rank[chunk_id])

            candidates.append(
                row_to_scored_candidate(
                    row,
                    collection,
                    SearchScoreBreakdown(
                        vector_rank=v_rank,
                        vector_score=v_score,
                        vector_score_kind=v_kind,
                        fts_rank=f_rank,
                        fts_score=f_score,
                        fts_score_kind=f_kind,
                        rrf_score=rrf,
                        reranker_score=None,
                    ),
                )
            )

        # Stable sort: descending RRF, then ascending chunk_id for ties
        candidates.sort(key=lambda c: (-c.score_breakdown.rrf_score, c.chunk_id))
    return candidates
