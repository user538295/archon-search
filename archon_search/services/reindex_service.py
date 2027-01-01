"""``ReindexService``: the one place of the rules of a collection's file-details refresh (the metadata reindex): what is
refused, how its job is created and recorded, and how the job runs.

Nothing here imports a transport: a refusal is a :class:`ServiceError`, and "not visible" is a ``None`` result. The job's
task is run by the server through :meth:`CollectionRuntime.start_task`.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from archon_search.services.collection_job import (
    create_collection_job,
    refuse_active_job_or_fail_legacy,
)
from archon_search.services.collections_service import lookup_visible
from archon_search.services.job_status import persist_job_status
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import ReindexResult
from archon_search.sync import configured_collection_paths
from archon_search.types import JobStatus

if TYPE_CHECKING:
    from archon_search.config import SearchConfig
    from archon_search.jobs.store import JobStore
    from archon_search.services.authz import AuthIdentity
    from archon_search.services.collection_runtime import CollectionRuntime
    from archon_search.store import SearchStore
    from archon_search.types import MetadataReindexJob

logger = logging.getLogger(__name__)

#: Job ``error`` of a refresh that failed: the caught exception's message may embed internals (LanceDB paths), so it
#: goes to the server log only.
METADATA_REINDEX_FAILED_DETAIL: Final[str] = "metadata reindex failed; see the server log for details"
METADATA_REINDEX_IN_PROGRESS_DETAIL: Final[str] = "metadata reindex already in progress for this collection"
#: The job is created RUNNING and run by its own task; ``DELETE /jobs/{id}`` refuses it, and a CANCELLING row would not
#: stop that task, so it still counts. QUEUED/PENDING are absent: nothing schedules a ``MetadataReindexJob``, so such a
#: row (written by an older server) never runs; it is failed as superseded.
_ACTIVE_STATUSES: Final = frozenset({JobStatus.RUNNING, JobStatus.CANCELLING})
_LOG_CONTEXT: Final[str] = "reindex_metadata"


@dataclass(frozen=True, slots=True)
class MetadataReindexCommand:
    """One request to refresh a collection's file details; *dry_run* is a preview that writes nothing."""

    collection: str
    dry_run: bool
    normalize_timestamps: bool


class ReindexService:
    """The file-details refresh of a collection, shared by every interface."""

    def __init__(
        self, search_store: SearchStore, config: SearchConfig, job_store: JobStore, runtime: CollectionRuntime
    ) -> None:
        self._search_store = search_store
        self._config = config
        self._job_store = job_store
        self._runtime = runtime

    async def reindex_metadata(
        self, command: MetadataReindexCommand, caller: AuthIdentity
    ) -> MetadataReindexJob | None:
        """Start the refresh and return its job, ``RUNNING``; ``None``: *caller* does not see the collection.

        A visible collection without a meta row has nothing to refresh: its job is returned already ``DONE`` with zero
        counts. A preview records no job on the meta row, so it never makes another request answer "already in
        progress"; it is still refused while a writing refresh runs.

        Any key may refresh the collections it sees. Raises ``ServiceError``: ``COLLECTION_CONFLICT`` (a writing
        refresh is running), ``STORE_BUSY`` (the collection lock was not free in time) or ``JOB_STORE_WRITE_FAILED``
        (the job could not be saved, or its task could not be started; no job stays running).
        """
        name, namespace = command.collection, caller.namespace
        configured = name in configured_collection_paths(self._config)
        visible, meta = await lookup_visible(self._search_store, name, namespace, configured=configured)
        if not visible:
            return None
        if meta is None:
            return self._finished_empty_refresh(name, namespace, command.dry_run)
        job = await create_collection_job(
            self._search_store,
            name,
            namespace,
            job_store=self._job_store,
            log_context=_LOG_CONTEXT,
            refuse_duplicate=lambda meta: refuse_active_job_or_fail_legacy(
                self._job_store,
                meta.metadata_reindex_job_id,
                active_statuses=_ACTIVE_STATUSES,
                conflict_detail=METADATA_REINDEX_IN_PROGRESS_DETAIL,
                log_context=_LOG_CONTEXT,
            ),
            create_job=lambda _meta: self._job_store.create_metadata_reindex(
                collection=name, namespace=namespace, dry_run=command.dry_run
            ),
            # A preview writes nothing, and a meta-row write is a delete-then-add a lock-free read could fall into.
            pointer_field=None if command.dry_run else "metadata_reindex_job_id",
        )
        if job is not None:
            await self._start_refresh(job, command.normalize_timestamps)
        return job

    async def _start_refresh(self, job: MetadataReindexJob, normalize_timestamps: bool) -> None:
        """Run *job* as a tracked task. Nothing here awaits when the task starts, so the caller still sees ``RUNNING``."""
        started = False

        async def run() -> None:
            nonlocal started
            started = True
            await self._run_metadata_reindex(job, normalize_timestamps)

        def on_end() -> None:
            # A task cancelled before its first step ran nothing: leave no running job. Its meta pointer is then stale
            # and is overwritten by the next request. A cancelled run instead stays RUNNING for the next start to fail.
            if not started:
                logger.warning("%s: the task of job %s ended before it ran", _LOG_CONTEXT, job.job_id)
                self._fail(job.job_id)

        work = run()
        try:
            self._runtime.start_task(job.job_id, work, on_end=on_end)
        except Exception as exc:
            work.close()
            logger.exception("%s: could not start the task of job %s", _LOG_CONTEXT, job.job_id)
            await self._clear_pointer(job)
            self._fail(job.job_id)
            raise ServiceError(ServiceErrorKind.JOB_STORE_WRITE_FAILED) from exc

    async def _run_metadata_reindex(self, job: MetadataReindexJob, normalize_timestamps: bool) -> None:
        """Drive the ``RUNNING`` *job* to ``DONE`` with the store's counts, or ``FAILED``.

        The meta pointer is cleared (also on cancellation) BEFORE the terminal write: ``DELETE /collections/{name}``
        refuses only while the job is RUNNING/CANCELLING, so a client that sees the terminal status must also see the
        pointer cleared. The collection lock is not taken here: ``SearchStore.reindex_metadata`` takes it itself, and it
        is not reentrant.
        """
        result: ReindexResult | None = None  # set only when the refresh succeeded
        try:
            result = await self._search_store.reindex_metadata(
                job.collection, dry_run=job.dry_run, normalize_timestamps=normalize_timestamps
            )
        except Exception:
            logger.exception("%s: job %s failed", _LOG_CONTEXT, job.job_id)
        finally:
            await self._clear_pointer(job)

        if result is None or not self._record_done(job.job_id, result):
            self._fail(job.job_id)

    async def _clear_pointer(self, job: MetadataReindexJob) -> None:
        """Best-effort: clear the meta pointer if it still names *job*.

        The row is read under the collection lock and written back as read, so a description write that landed
        meanwhile is carried and a collection dropped meanwhile is not re-created.
        """
        try:
            async with self._search_store.locked_collection_meta(job.collection, job.namespace) as meta:
                if meta is not None and meta.metadata_reindex_job_id == job.job_id:
                    meta.metadata_reindex_job_id = None
                    await self._search_store.update_collection_meta(meta, _locked_by_caller=True)
        except Exception:  # best-effort pointer cleanup: a stale pointer refuses nothing
            logger.warning(
                "%s: failed to clear metadata_reindex_job_id for job %s", _LOG_CONTEXT, job.job_id, exc_info=True
            )

    def _record_done(self, job_id: str, result: ReindexResult) -> bool:
        """Mark *job_id* ``DONE`` with all five *result* fields; ``False`` (logged) when that write fails."""
        try:
            self._job_store.update(
                job_id,
                status=JobStatus.DONE,
                result={
                    "processed": result.processed,
                    "updated": result.updated,
                    "skipped": result.skipped,
                    "ts_normalized": result.ts_normalized,
                    "warnings": result.warnings,
                },
            )
        except Exception:
            logger.exception("%s: could not record DONE for job %s", _LOG_CONTEXT, job_id)
            return False
        return True

    def _fail(self, job_id: str) -> None:
        persist_job_status(
            self._job_store, job_id, JobStatus.FAILED, context=_LOG_CONTEXT, error=METADATA_REINDEX_FAILED_DETAIL
        )

    def _finished_empty_refresh(self, name: str, namespace: str, dry_run: bool) -> MetadataReindexJob:
        """The job of a visible collection without a meta row, already ``DONE`` with zero counts.

        No meta pointer, duplicate guard or store call: there is nothing to refresh. The job is created RUNNING, so when
        the DONE write fails it is marked FAILED — left RUNNING it would block DELETE until a restart.
        """
        try:
            job = self._job_store.create_metadata_reindex(collection=name, namespace=namespace, dry_run=dry_run)
        except Exception as exc:
            logger.exception("%s: failed to create the job for collection %r", _LOG_CONTEXT, name)
            raise ServiceError(ServiceErrorKind.JOB_STORE_WRITE_FAILED) from exc
        if not self._record_done(job.job_id, ReindexResult()):
            self._fail(job.job_id)
        return self._job_store.get(job.job_id)
