"""The one collection list, detail and settings change of every interface, and the rules their entries follow.

:class:`CollectionsService` merges the stored collections of the caller's namespace with the configured folders.  The
membership rule (:func:`is_visible`), the count and status rule (:func:`collection_counts`, :func:`collection_status`)
and the entry builder (:func:`build_collection_record`) are public. The detail is built on the list's entry builder, so
the two cannot disagree.  :meth:`CollectionsService.update` is the one place of the rules of a model or default-expiry
change.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields, replace
from enum import Enum, StrEnum, auto
from typing import TYPE_CHECKING, Any, Final

from archon_search.collection_meta import CollectionMeta, visible_description_status
from archon_search.config import resolve_active_model
from archon_search.constants import DEFAULT_NAMESPACE, TTL_SECONDS_MAX, TTL_SECONDS_MIN
from archon_search.jobs.store import may_write_collection
from archon_search.model_specs import EMBEDDER_SPECS
from archon_search.model_validation import (
    ModelValidationError,
    validate_embedding_model,
)
from archon_search.services.service_error import (
    ServiceError,
    ServiceErrorKind,
    quarantined_error,
)
from archon_search.store import (
    STORE_SCHEMA_VERSION,
    CollectionOwnershipError,
    StoreBusyError,
    StoreQuarantinedError,
    is_valid_collection_name,
)
from archon_search.sync import configured_collection_paths

if TYPE_CHECKING:
    from datetime import datetime

    from archon_search.collection_meta import (
        DescriptionSource,
        DescriptionStatus,
        DescriptionStatusOverlay,
    )
    from archon_search.config import SearchConfig
    from archon_search.jobs.store import JobStore
    from archon_search.progress import IndexingStateStore, IndexingStatus
    from archon_search.services.authz import AuthIdentity
    from archon_search.store import SearchStore

logger = logging.getLogger(__name__)

#: Collections counted at once by the list: each count opens tables and reads rows.
_COUNT_CONCURRENCY: Final = 8

_NO_SOURCE_FOLDER_DETAIL: Final = (
    "collection has no source folder, so a reindex has nothing to read; the embedding model cannot be changed"
)
#: A name a caller sent that nothing can be stored under: PATCH's refusal, and an ingest's.
UNSTORABLE_NAME_DETAIL: Final = (
    "collection name cannot be stored; it must be 1 to 64 letters, digits, '_' or '-', starting with a letter or digit; "
    "a new name has no '__' and no trailing '_'"
)


class Unchanged(Enum):
    """The "not sent" value of a command field whose ``None`` means "remove"."""

    UNCHANGED = auto()


@dataclass(frozen=True, slots=True)
class CollectionUpdateCommand:
    """A change of a collection's settings; the adapter keeps "not sent" apart from ``None``."""

    collection: str
    embedding_model: str | None = None
    """``None``: keep the model."""
    default_ttl_seconds: int | None | Unchanged = Unchanged.UNCHANGED
    """``None``: remove the default expiry."""


class CollectionStatus(StrEnum):
    """What the folder sync records, plus what the content says when it recorded nothing."""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    FAILED = "failed"
    INDEXED = "indexed"
    NOT_YET_INDEXED = "not_yet_indexed"


@dataclass(frozen=True, slots=True)
class CollectionCounts:
    """Live counts of a collection; 0 when it is not stored or the count failed."""

    doc_count: int = 0
    chunk_count: int = 0
    has_content: bool = False
    owned_elsewhere: bool = False
    """The count was refused: another namespace owns the name by now, so nothing of its table may be read."""


@dataclass(frozen=True, slots=True)
class CollectionRecord:
    """One collection entry, the same on every interface."""

    name: str
    path: str
    namespace: str
    description: str
    description_source: DescriptionSource | None
    description_status: DescriptionStatus | None
    doc_count: int
    chunk_count: int
    status: CollectionStatus
    searchable: bool
    active_embedding_model: str
    pending_embedding_model: str | None
    needs_reindex: bool
    last_indexed: str | None
    last_described: str | None


@dataclass(frozen=True, slots=True)
class CollectionDetailRecord(CollectionRecord):
    """One collection's detail: its entry and six more fields, the same on every interface."""

    reindex_job_id: str | None
    centroid_present: bool
    acl_protected_count: int
    acl_open_count: int
    default_ttl_seconds: int | None
    schema_version: int


@dataclass(frozen=True, slots=True)
class CollectionsListOutcome:
    """The collections the caller sees, sorted by name."""

    items: tuple[CollectionRecord, ...]


def is_visible(
    caller_namespace: str, *, stored_in_caller_namespace: bool, stored_in_any_namespace: bool, configured: bool
) -> bool:
    """Whether a caller sees a collection: its own stored ones, and in the default namespace the unstored folders."""
    return stored_in_caller_namespace or (
        caller_namespace == DEFAULT_NAMESPACE and configured and not stored_in_any_namespace
    )


async def lookup_visible(
    store: SearchStore, name: str, caller_namespace: str, *, configured: bool
) -> tuple[bool, CollectionMeta | None]:
    """Whether *caller_namespace* sees the one collection *name*, and its row there when it is stored there.

    A name that cannot be stored (invalid, or too long) counts as not stored, and the store is not asked about it.
    The other namespaces' rows are read only when they can hide the collection.  A store failure propagates.
    """
    storable = is_valid_collection_name(name)
    meta = await store.get_collection_meta(name, namespace=caller_namespace) if storable else None
    stored_in_caller_namespace = meta is not None
    visible = is_visible(
        caller_namespace,
        stored_in_caller_namespace=stored_in_caller_namespace,
        stored_in_any_namespace=stored_in_caller_namespace,
        configured=configured,
    )
    if visible and storable and not stored_in_caller_namespace:
        visible = is_visible(
            caller_namespace,
            stored_in_caller_namespace=False,
            stored_in_any_namespace=any(row.name == name for row in await store.get_all_collections_meta()),
            configured=configured,
        )
    return visible, meta


async def collection_counts(store: SearchStore, name: str, meta: CollectionMeta | None) -> CollectionCounts:
    """The live counts of *name*, whose row in the caller's namespace is *meta*.

    Without a row no store call is made: an orphaned table's rows are not surfaced.  The same holds for a name another
    namespace owns by now.  A failed count shows 0 and, for the chunk count, the row's saved signals decide whether there
    is content; a failure is logged once.
    """
    counts, failure = await _count(store, name, meta)
    if failure is not None:
        logger.warning("Counting collection %r failed", name, exc_info=failure)
    return counts


async def _count(store: SearchStore, name: str, meta: CollectionMeta | None) -> tuple[CollectionCounts, Exception | None]:
    """:func:`collection_counts` without the logging: the counts, and the first store failure for the caller to log."""
    if meta is None:
        return CollectionCounts(), None
    failure: Exception | None = None
    try:
        chunk_count = await store.count_chunks(name, namespace=meta.namespace)
        has_content = chunk_count > 0
    except CollectionOwnershipError:
        # Re-created by another namespace since the metadata read: counting its documents would leak them.
        return CollectionCounts(owned_elsewhere=True), None
    except Exception as exc:  # noqa: BLE001 — a count is best-effort data; any store failure shows 0
        failure = exc
        chunk_count = 0
        has_content = meta.chunk_count > 0 or meta.last_indexed is not None
    try:
        doc_count = await store.count_documents(name)
    except Exception as exc:  # noqa: BLE001 — a count is best-effort data; any store failure shows 0
        failure = failure or exc
        doc_count = 0
    return CollectionCounts(doc_count=doc_count, chunk_count=chunk_count, has_content=has_content), failure


async def recorded_statuses(state_store: IndexingStateStore | None) -> Mapping[str, IndexingStatus]:
    """The sync progress recorded per collection name; empty when there is no state or it cannot be read."""
    if state_store is None:
        return {}
    try:
        state = await asyncio.to_thread(state_store.read)
        if state is None:
            return {}
        return {name: progress.status for name, progress in state.collections.items()}
    except Exception:
        logger.warning("Reading the indexing state failed", exc_info=True)
        return {}


def collection_status(recorded: IndexingStatus | None, counts: CollectionCounts) -> CollectionStatus:
    """Recorded progress wins; otherwise the content decides."""
    if recorded is not None:
        return CollectionStatus(recorded)
    return CollectionStatus.INDEXED if counts.has_content else CollectionStatus.NOT_YET_INDEXED


def build_collection_record(
    name: str,
    *,
    path: str,
    meta: CollectionMeta | None,
    counts: CollectionCounts,
    recorded: IndexingStatus | None,
    config: SearchConfig | None,
    overlay: DescriptionStatusOverlay | None,
) -> CollectionRecord:
    """The entry of *name*; *meta* is its row in the caller's namespace, ``None`` when it is not stored there."""
    status = collection_status(recorded, counts)
    if meta is None:
        return CollectionRecord(
            name=name,
            path=path,
            namespace=DEFAULT_NAMESPACE,
            description="",
            description_source=None,
            description_status=None,
            doc_count=counts.doc_count,
            chunk_count=counts.chunk_count,
            status=status,
            searchable=False,
            active_embedding_model=resolve_active_model(None, config),
            pending_embedding_model=None,
            needs_reindex=False,
            last_indexed=None,
            last_described=None,
        )
    return CollectionRecord(
        name=name,
        path=path,
        namespace=meta.namespace,
        description=meta.description or "",
        description_source=meta.description_source,
        description_status=visible_description_status(meta, overlay),
        doc_count=counts.doc_count,
        chunk_count=counts.chunk_count,
        status=status,
        searchable=True,
        active_embedding_model=resolve_active_model(meta, config),
        pending_embedding_model=meta.pending_embedding_model,
        needs_reindex=meta.needs_reindex,
        last_indexed=_timestamp(meta.last_indexed),
        last_described=_timestamp(meta.last_described),
    )


def _timestamp(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


async def _validate_update_values(command: CollectionUpdateCommand) -> int | None:
    """Refuse an expiry out of range or an unknown model; give the model's vector size, ``None`` without a model."""
    ttl = command.default_ttl_seconds
    if isinstance(ttl, int) and not TTL_SECONDS_MIN <= ttl <= TTL_SECONDS_MAX:
        raise ServiceError(
            ServiceErrorKind.VALIDATION, f"default_ttl_seconds must be between {TTL_SECONDS_MIN} and {TTL_SECONDS_MAX}"
        )
    model = command.embedding_model
    if model is None:
        return None
    return await supported_model_dimension(model)


async def supported_model_dimension(model: str) -> int:
    """The vector size of the embedder *model*; ``ServiceError(VALIDATION)`` for a model outside the registry."""
    try:
        return await validate_embedding_model(model)
    except ModelValidationError as exc:
        # Built from the name and the registry: an exception's text never goes on the wire.
        supported = ", ".join(sorted(EMBEDDER_SPECS))
        raise ServiceError(ServiceErrorKind.VALIDATION, f"unsupported model {model!r}; supported: {supported}") from exc


class CollectionsService:
    """Lists the collections a caller sees, gives the detail of one and changes its settings."""

    def __init__(
        self,
        search_store: SearchStore,
        config: SearchConfig | None = None,
        state_store: IndexingStateStore | None = None,
        *,
        job_store: JobStore | None = None,
        description_lifecycle: DescriptionStatusOverlay | None = None,
    ) -> None:
        self._search_store = search_store
        self._config = config
        self._state_store = state_store
        self._job_store = job_store
        self._description_lifecycle = description_lifecycle

    async def list(self, caller: AuthIdentity) -> CollectionsListOutcome:
        """Every collection *caller* sees, sorted by name.

        Raises ``ServiceError(METADATA_STORE_ERROR)`` when the metadata cannot be read: never a partial list.
        """
        try:
            rows = await self._search_store.get_all_collections_meta()
        except Exception as exc:
            logger.exception("Listing collections: reading the collection metadata failed")
            raise ServiceError(ServiceErrorKind.METADATA_STORE_ERROR) from exc

        own_rows = {row.name: row for row in rows if row.namespace == caller.namespace}
        stored_names = {row.name for row in rows}
        paths = self._configured_paths()
        names = [
            name
            for name in sorted(own_rows.keys() | paths.keys())
            if is_visible(
                caller.namespace,
                stored_in_caller_namespace=name in own_rows,
                stored_in_any_namespace=name in stored_names,
                configured=name in paths,
            )
        ]

        return CollectionsListOutcome(items=await self._records(names, own_rows, paths))

    async def detail(self, caller: AuthIdentity, name: str) -> CollectionDetailRecord | None:
        """The detail of *name*, or ``None`` when *caller* does not see it; each adapter words its own "not found".

        A name that cannot be stored is not sent to the store. Raises ``ServiceError(METADATA_STORE_ERROR)`` when the
        metadata cannot be read.
        """
        paths = self._configured_paths()
        try:
            visible, meta = await lookup_visible(self._search_store, name, caller.namespace, configured=name in paths)
        except Exception as exc:
            logger.exception("Reading the metadata of collection %r failed", name)
            raise ServiceError(ServiceErrorKind.METADATA_STORE_ERROR) from exc
        if not visible:
            return None
        return await self._detail(name, paths.get(name, ""), meta, self._description_lifecycle)

    async def update(self, command: CollectionUpdateCommand, caller: AuthIdentity) -> CollectionDetailRecord | None:
        """Change the model and/or the default expiry of a collection and give its detail; ``None``: not visible.

        A refusal writes nothing; an accepted change is one row write, under the collection lock, on a row read under
        it.  A configured folder without a row gets one only for an expiry or another model; otherwise its detail is
        answered and nothing is saved.

        Raises ``ServiceError``: ``VALIDATION`` (expiry out of range, unknown model, no source folder, another vector
        size, a name that cannot be stored where a row is needed), ``REINDEX_IN_PROGRESS`` (a model change while the
        collection's reindex may still write), ``STORE_BUSY`` (the collection lock was not free in time, or a switch at
        once met a write in progress) or ``METADATA_STORE_ERROR``.  Without a job store no job is consulted.
        """
        name = command.collection
        paths = self._configured_paths()
        try:
            visible, seen = await lookup_visible(self._search_store, name, caller.namespace, configured=name in paths)
        except Exception as exc:
            logger.exception("Reading the metadata of collection %r failed", name)
            raise ServiceError(ServiceErrorKind.METADATA_STORE_ERROR) from exc
        if not visible:
            return None
        dimension = await _validate_update_values(command)
        if seen is None:
            if not self._needs_row(command):
                return await self._detail(name, paths.get(name, ""), None, self._description_lifecycle)
            # Before the lock: the store's table calls raise on such a name.
            if not is_valid_collection_name(name):
                raise ServiceError(ServiceErrorKind.VALIDATION, UNSTORABLE_NAME_DETAIL)
        folder = None if seen is not None else paths[name]
        row = await self._write_update(command, caller.namespace, dimension, folder=folder)
        if row is None:
            return None
        return await self._detail(name, self._configured_paths().get(name, ""), row, self._description_lifecycle)

    def _needs_row(self, command: CollectionUpdateCommand) -> bool:
        """Whether *command* has something to save for a collection without a row: an expiry or another model."""
        model = command.embedding_model
        return isinstance(command.default_ttl_seconds, int) or (
            model is not None and model != resolve_active_model(None, self._config)
        )

    async def _write_update(
        self, command: CollectionUpdateCommand, namespace: str, dimension: int | None, *, folder: str | None
    ) -> CollectionMeta | None:
        """Apply *command* to the row under the collection lock and give the row as it is now; ``None``: not visible.

        *dimension* is the vector size of the requested model, ``None`` without one.  *folder* is the configured folder
        of a collection that had no row: a row stored meanwhile is changed, and otherwise a new one is written.  Without
        it the collection had a row, and one that is gone now stays gone.
        """
        name = command.collection
        locked = False
        try:
            async with self._search_store.locked_collection_meta(name, namespace) as meta:
                locked = True
                if meta is None:
                    if folder is None:
                        return None
                    meta = await self._new_row(name, namespace, folder)
                    if meta is None:
                        return None
                changes: dict[str, Any] = {}
                if command.embedding_model is not None:
                    changes = await self._model_changes(meta, command.embedding_model, dimension)
                if self._check_running_work(meta, changes):
                    changes["reindex_job_id"] = None
                ttl = command.default_ttl_seconds
                if ttl is not Unchanged.UNCHANGED and ttl != meta.default_ttl_seconds:
                    changes["default_ttl_seconds"] = ttl
                if changes:
                    meta = replace(meta, **changes)
                    await self._search_store.update_collection_meta(meta, _locked_by_caller=True)
                return meta
        except StoreQuarantinedError as exc:
            logger.warning("Updating collection %r: %s", name, exc)
            raise quarantined_error() from exc
        except StoreBusyError as exc:
            logger.warning("Updating collection %r: %s", name, exc)
            raise ServiceError(ServiceErrorKind.STORE_BUSY) from exc
        except Exception as exc:
            # Only the row read on entering the lock is a metadata failure; a later one keeps its own type.
            if locked:
                raise
            logger.exception("Reading the metadata of collection %r failed", name)
            raise ServiceError(ServiceErrorKind.METADATA_STORE_ERROR) from exc

    async def _new_row(self, name: str, namespace: str, folder: str) -> CollectionMeta | None:
        """The row to write for the configured *folder* named *name*, which has none; ``None``: it is not visible any more.

        Call it under the collection lock: the folders and the rows of all namespaces are read again, so a deleted
        folder is not brought back, another folder that took its name gets no row, and a name stored by another
        namespace, or in another letter case, is not taken.
        """
        try:
            rows = await self._search_store.get_all_collections_meta()
        except Exception as exc:
            logger.exception("Reading the metadata of collection %r failed", name)
            raise ServiceError(ServiceErrorKind.METADATA_STORE_ERROR) from exc
        if not is_visible(
            namespace,
            stored_in_caller_namespace=False,
            stored_in_any_namespace=any(row.name == name for row in rows),
            configured=self._configured_paths().get(name) == folder,
        ):
            return None
        if await self._search_store.other_spelling(name) is not None:
            return None
        has_chunk_table = await self._search_store.get_stored_vector_dimension(name, namespace=namespace) is not None
        return CollectionMeta(
            name=name,
            namespace=namespace,
            active_embedding_model=resolve_active_model(None, self._config),
            # A chunk table that is already there keeps its column migrations pending.
            schema_version=0 if has_chunk_table else STORE_SCHEMA_VERSION,
        )

    async def _model_changes(self, meta: CollectionMeta, requested: str, dimension: int | None) -> dict[str, Any]:
        """The row fields that asking for model *requested* changes; empty when it changes nothing.

        The current model is the effective one and cancels a pending switch.  Any other model, the pending one
        included, needs a source folder and the stored vector size.
        """
        if requested == resolve_active_model(meta, self._config):
            if meta.pending_embedding_model is None:
                return {}
            return {"pending_embedding_model": None, "needs_reindex": False, "reindex_job_id": None}
        if meta.name not in self._configured_paths():
            raise ServiceError(ServiceErrorKind.VALIDATION, _NO_SOURCE_FOLDER_DETAIL)
        stored = await self._search_store.get_stored_vector_dimension(meta.name, namespace=meta.namespace)
        if stored is not None and stored != dimension:
            raise ServiceError(
                ServiceErrorKind.VALIDATION,
                f"dimension mismatch: stored vectors have dimension {stored}, "
                f"but model {requested!r} produces dimension {dimension}",
            )
        if requested == meta.pending_embedding_model:
            return {}
        if await self._search_store.count_chunks(meta.name, namespace=meta.namespace) > 0:
            return {"pending_embedding_model": requested, "needs_reindex": True}
        # No chunks to re-embed: switch at once. The description vector belongs to the old model.
        return {
            "active_embedding_model": requested,
            "description_embedding": None,
            "pending_embedding_model": None,
            "needs_reindex": False,
            "reindex_job_id": None,
        }

    def _check_running_work(self, meta: CollectionMeta, model_changes: Mapping[str, Any]) -> bool:
        """Refuse *model_changes* that a running reindex or write forbids; give whether the reindex pointer is stale.

        A reindex promotes its own target, so no change of the model state is accepted while its job may still write.
        A switch at once also waits for any other write, which may be embedding with the old model.  Without a job
        store the pointer is not judged and only registered writers are seen.
        """
        jobs = self._job_store
        stale = False
        if jobs is not None and meta.reindex_job_id is not None:
            job = jobs.get(meta.reindex_job_id)
            stale = job is None or not may_write_collection(job)
            if model_changes and not stale:
                raise ServiceError(ServiceErrorKind.REINDEX_IN_PROGRESS)
        if "active_embedding_model" in model_changes and (
            self._search_store.has_active_writer(meta.name)
            or (jobs is not None and jobs.find_active_collection_job(meta.name, meta.namespace) is not None)
        ):
            raise ServiceError(ServiceErrorKind.STORE_BUSY)
        return stale

    async def detail_of(self, name: str, row: CollectionMeta, *, lifecycle_overlay: bool) -> CollectionDetailRecord:
        """The detail of *name* for a caller that already authorised *row*, its row there: no visibility check.

        Without *lifecycle_overlay* ``description_status`` is the stored one. A failed count, ACL or indexing-state read
        does not fail the call.
        """
        overlay = self._description_lifecycle if lifecycle_overlay else None
        return await self._detail(name, self._configured_paths().get(name, ""), row, overlay)

    async def _detail(
        self, name: str, path: str, meta: CollectionMeta | None, overlay: DescriptionStatusOverlay | None
    ) -> CollectionDetailRecord:
        """The detail of *name*, which the caller may see; *meta* is its row in the caller's namespace, if any."""
        recorded = await recorded_statuses(self._state_store)
        counts = await collection_counts(self._search_store, name, meta)
        record = build_collection_record(
            name,
            path=path,
            meta=meta,
            counts=counts,
            recorded=recorded.get(name),
            config=self._config,
            overlay=overlay,
        )
        acl_protected, acl_open = 0, 0
        if meta is not None and not counts.owned_elsewhere:
            try:
                acl_protected, acl_open = await self._search_store.get_acl_stats(name)
            except Exception:  # a count is best-effort data; any store failure shows 0
                logger.warning("Reading the ACL counts of collection %r failed", name, exc_info=True)
        return CollectionDetailRecord(
            **{field.name: getattr(record, field.name) for field in fields(record)},
            reindex_job_id=None if meta is None else meta.reindex_job_id,
            centroid_present=meta is not None and bool(meta.centroid),
            acl_protected_count=acl_protected,
            acl_open_count=acl_open,
            default_ttl_seconds=None if meta is None else meta.default_ttl_seconds,
            schema_version=0 if meta is None else meta.schema_version,
        )

    def _configured_paths(self) -> Mapping[str, str]:
        return configured_collection_paths(self._config) if self._config is not None else {}

    async def _records(
        self, names: Sequence[str], own_rows: Mapping[str, CollectionMeta], paths: Mapping[str, str]
    ) -> tuple[CollectionRecord, ...]:
        """The entries of *names*, in order: the recorded progress is read once, then the stored ones are counted."""
        recorded = await recorded_statuses(self._state_store)
        counted = await self._count_all(names, own_rows)
        return tuple(
            build_collection_record(
                name,
                path=paths.get(name, ""),
                meta=own_rows.get(name),
                counts=counts,
                recorded=recorded.get(name),
                config=self._config,
                overlay=self._description_lifecycle,
            )
            for name, counts in zip(names, counted, strict=True)
        )

    async def _count_all(
        self, names: Sequence[str], own_rows: Mapping[str, CollectionMeta]
    ) -> Sequence[CollectionCounts]:
        """The counts of *names*, in order, a bounded number at a time; failures are logged once for the whole call."""
        limit = asyncio.Semaphore(_COUNT_CONCURRENCY)

        async def count(name: str) -> tuple[CollectionCounts, Exception | None]:
            async with limit:
                return await _count(self._search_store, name, own_rows.get(name))

        results = await asyncio.gather(*(count(name) for name in names))
        failed = [(name, failure) for name, (_, failure) in zip(names, results, strict=True) if failure is not None]
        if failed:
            logger.warning(
                "Counting failed for %d collection(s): %s",
                len(failed),
                ", ".join(repr(name) for name, _ in failed),
                exc_info=failed[0][1],
            )
        return [counts for counts, _ in results]
