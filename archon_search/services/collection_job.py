"""Create a collection's job, and record it on the collection's meta row, under the collection lock.

Shared by POST /collections/{name}/reindex, POST /collections/{name}/reindex-metadata and
POST /graph/{collection}/rebuild-communities: each creates a job that writes its collection, and none holds the
collection lock for the job's whole run — a reindex or community rebuild never holds it throughout, and a metadata
reindex (``SearchStore.reindex_metadata`` holds it for its whole scan) clears its meta pointer after releasing it. So
DELETE /collections/{name} refuses while such a job is active, checking the job store under that lock
(``JobStore.find_active_collection_job``). Doing every step under the same lock means a
DELETE either drops the collection first (the caller gets ``None``, creating nothing) or sees the job and refuses; and
two concurrent requests cannot both pass the caller's duplicate-job guard, since each evaluates it on a meta row read
under the lock, after any earlier request wrote its job's pointer — except a job recording no pointer
(``pointer_field=None``: a dry-run metadata reindex), which the guard never sees, so concurrent dry runs each create
their job.
"""
from __future__ import annotations

import dataclasses
import logging
from collections.abc import Callable
from collections.abc import Set as AbstractSet
from typing import TYPE_CHECKING, Literal

from archon_search.services.collection_lock import acquire_collection_lock
from archon_search.services.job_status import JOB_SUPERSEDED_DETAIL, persist_job_status
from archon_search.services.service_error import (
    REST_INTERNAL_ERROR_DETAIL,
    ServiceError,
    ServiceErrorKind,
    quarantined_error,
)
from archon_search.store import CollectionLockNotHeldError
from archon_search.types import IngestJob, JobStatus

if TYPE_CHECKING:
    from archon_search.collection_meta import CollectionMeta
    from archon_search.jobs.store import JobStore
    from archon_search.store import SearchStore

logger = logging.getLogger(__name__)

#: The ``CollectionMeta`` field pointing at a collection's active job of one kind (the duplicate guard reads it).
MetaJobPointer = Literal["reindex_job_id", "metadata_reindex_job_id", "community_rebuild_job_id"]
#: Statuses of a legacy metadata-reindex or community-rebuild row: an older server created these jobs QUEUED first,
#: and nothing schedules either kind, so such a row never runs. ``JobStore._load`` already fails a QUEUED one at
#: startup, so QUEUED here is a defensive leftover.
_LEGACY_NEVER_RUN_STATUSES = frozenset({JobStatus.QUEUED, JobStatus.PENDING})


def refuse_active_job_or_fail_legacy(
    job_store: JobStore,
    pointed_job_id: str | None,
    *,
    active_statuses: AbstractSet[JobStatus],
    conflict_detail: str,
    log_context: str,
) -> None:
    """Refuse (``COLLECTION_CONFLICT``, *conflict_detail*) while the meta pointer *pointed_job_id* names a job in
    *active_statuses*. Side effect: a legacy QUEUED/PENDING job it names is first marked FAILED
    ``JOB_SUPERSEDED_DETAIL``.

    The duplicate guard of the metadata reindex (``ReindexService``) and of POST /graph/{collection}/rebuild-communities,
    which both create their job RUNNING and run it themselves. A pointer naming a missing or terminal job is stale:
    it passes, and the new job's id overwrites it — this lazy clear unwedges a collection whose task never cleared it
    (a crash mid-run: ``JobStore._load`` fails the job but never touches ``CollectionMeta``). A legacy QUEUED/PENDING
    row is stale too; marking it FAILED (best-effort, logged under *log_context*) keeps it from staying non-terminal,
    and so never evicted, forever.
    """
    if pointed_job_id is None:
        return
    existing_job = job_store.get(pointed_job_id)
    if existing_job is None:
        return
    if existing_job.status in active_statuses:
        raise ServiceError(ServiceErrorKind.COLLECTION_CONFLICT, conflict_detail)
    if existing_job.status in _LEGACY_NEVER_RUN_STATUSES:
        persist_job_status(job_store, existing_job.job_id, JobStatus.FAILED, context=log_context, error=JOB_SUPERSEDED_DETAIL)


def refuse_unwritable_collection(search_store: SearchStore, collection: str) -> None:
    """Refuse (``STORE_BUSY``) a collection that takes no chunk write now: it is being rebuilt for another model, or
    is quarantined (with that text).

    The admission check of every caller that creates a job before it writes. Ask it under the collection lock, with no
    ``await`` between the answer and the job.
    """
    switch = search_store.model_switch
    if switch.refuses_writes(collection):
        raise quarantined_error() if switch.is_quarantined(collection) else ServiceError(ServiceErrorKind.STORE_BUSY)


async def _guarded_meta(
    search_store: SearchStore,
    collection: str,
    namespace: str,
    refuse_duplicate: Callable[[CollectionMeta], None],
) -> CollectionMeta | None:
    """*collection*'s meta row in *namespace*, or ``None`` without one; *refuse_duplicate* may refuse the row."""
    meta = await search_store.get_collection_meta(collection, namespace=namespace)
    if meta is not None:
        refuse_duplicate(meta)
    return meta


async def create_collection_job[J: IngestJob](
    search_store: SearchStore,
    collection: str,
    namespace: str,
    *,
    job_store: JobStore,
    log_context: str,
    refuse_duplicate: Callable[[CollectionMeta], None],
    create_job: Callable[[CollectionMeta], J],
    pointer_field: MetaJobPointer | None,
    on_pointer_write_failure: Callable[[J, Exception], None] | None = None,
    admit: Callable[[CollectionMeta], None] | None = None,
) -> J | None:
    """Create *collection*'s job under ``lock_for(collection)`` and return it, or ``None`` when *namespace* has no
    meta row of that name.

    1. Without the lock, the meta row in *namespace* is read: ``None`` without one, and *refuse_duplicate* raises when
       it refuses that row — at once, even while another write holds the lock (a metadata reindex holds it for its
       whole run).
    2. Under the lock, the row is read and checked again: a DELETE may have dropped the collection meanwhile
       (``None``; the lock entry is then discarded after the release, as DELETE's own discard kept it while this call
       waited on it), or a concurrent request may have recorded its job. *admit* is then called once with that row and
       may refuse it (:class:`ServiceError`): the checks that only hold under the lock. Nothing awaits between it and
       *create_job*, so what it checked still holds when the job exists.
    3. *create_job*: any failure is logged and refused as ``JOB_STORE_WRITE_FAILED`` — no job exists.
    4. Unless *pointer_field* is ``None``, the new job's id is written into that meta field
       (``update_collection_meta(..., _locked_by_caller=True)``: the held lock is not reentrant). With
       *on_pointer_write_failure*, a failed write calls it with the job and the exception, to end the job, and is then
       refused as ``JOB_STORE_WRITE_FAILED``; without it the failure is logged at WARNING with its traceback and the
       job is returned (best-effort pointer). A ``CollectionLockNotHeldError`` is a programming error, not a failed
       write: the job, which no task will run, is marked FAILED ``REST_INTERNAL_ERROR_DETAIL`` in *job_store*
       (best-effort) — else it would block DELETE until a restart — and the error propagates.

    Every refusal is a :class:`ServiceError`; a lock-wait timeout is ``STORE_BUSY``. The lock is always released.
    """
    if await _guarded_meta(search_store, collection, namespace, refuse_duplicate) is None:
        return None
    lock = await acquire_collection_lock(search_store, collection)
    collection_gone = False
    try:
        meta = await _guarded_meta(search_store, collection, namespace, refuse_duplicate)
        if meta is None:
            collection_gone = True
            return None
        if admit is not None:
            admit(meta)
        try:
            job = create_job(meta)
        except Exception as exc:
            logger.exception("%s: failed to create the job for collection %r", log_context, collection)
            raise ServiceError(ServiceErrorKind.JOB_STORE_WRITE_FAILED) from exc
        if pointer_field is not None:
            # Built outside the try below: a bad field name is a bug that must surface, not a failed write.
            recorded = dataclasses.replace(meta, **{pointer_field: job.job_id})
            try:
                await search_store.update_collection_meta(recorded, _locked_by_caller=True)
            except CollectionLockNotHeldError:
                # A bug (the lock above is held), never a failed write to answer or log away; no task runs the job.
                persist_job_status(job_store, job.job_id, JobStatus.FAILED, context=log_context, error=REST_INTERNAL_ERROR_DETAIL)
                raise
            except Exception as exc:
                if on_pointer_write_failure is not None:
                    on_pointer_write_failure(job, exc)
                    raise ServiceError(ServiceErrorKind.JOB_STORE_WRITE_FAILED) from exc
                logger.warning(
                    "%s: failed to persist %s for job %s", log_context, pointer_field, job.job_id, exc_info=True
                )
        return job
    finally:
        lock.release()
        if collection_gone:
            # Only after the release (discard_lock keeps an entry still held or waited on).
            search_store.discard_lock(collection)
