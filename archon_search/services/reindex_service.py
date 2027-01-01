"""``ReindexService``: the one place of the rules of a collection's reindex and of its file-details refresh (the
metadata reindex): what is refused, how their jobs are created and recorded, and how the jobs run.

Nothing here imports a transport: a refusal is a :class:`ServiceError`, and "not visible" is a ``None`` result. A job's
task is run by the server through :meth:`CollectionRuntime.start_task`.
"""
from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from archon_search._types import IngestTooManyFilesError
from archon_search.config import resolve_active_model
from archon_search.embedder_cache import (
    EMBEDDER_NOT_READY_DETAIL,
    EmbedderNotReadyError,
)
from archon_search.jobs.store import may_write_collection
from archon_search.services.collection_job import (
    MetaJobPointer,
    create_collection_job,
    refuse_active_job_or_fail_legacy,
)
from archon_search.services.collections_service import lookup_visible
from archon_search.services.job_status import (
    is_cancelling,
    log_refused_claim,
    persist_job_status,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import ReindexResult
from archon_search.sync import configured_collection_paths
from archon_search.types import JobStatus

if TYPE_CHECKING:
    from archon_search.collection_meta import CollectionMeta
    from archon_search.config import SearchConfig
    from archon_search.embedder import Embedder
    from archon_search.embedder_cache import EmbedderCache
    from archon_search.jobs.store import JobStore
    from archon_search.pipeline import SearchPipeline
    from archon_search.services.authz import AuthIdentity
    from archon_search.services.collection_runtime import CollectionRuntime
    from archon_search.store import SearchStore
    from archon_search.types import IngestJob, MetadataReindexJob, ReindexJob

logger = logging.getLogger(__name__)

#: Job ``error`` of a reindex or refresh that failed unexpectedly: the caught exception's message may embed internals
#: (LanceDB paths), so it goes to the server log only.
REINDEX_FAILED_DETAIL: Final[str] = "reindex failed; see the server log for details"
METADATA_REINDEX_FAILED_DETAIL: Final[str] = "metadata reindex failed; see the server log for details"
#: Job ``error`` of a reindex in which at least one file failed.
REINDEX_FILES_FAILED_DETAIL: Final[str] = "reindex failed for some files; see the server log for details"
SOURCE_FOLDER_UNAVAILABLE_DETAIL: Final[str] = "source folder not found or not readable"
REINDEX_NEVER_INDEXED_DETAIL: Final[str] = "nothing to reindex: this folder has never been indexed"
REINDEX_NOTHING_TO_READ_DETAIL: Final[str] = (
    "nothing to reindex: the collection has no source folder and no pending model change"
)
REINDEX_ALREADY_RUNNING_DETAIL: Final[str] = "reindex already in progress"
METADATA_REINDEX_IN_PROGRESS_DETAIL: Final[str] = "metadata reindex already in progress for this collection"
#: A reindex job in one of these may still write: PENDING until its task claims it, CANCELLING until the task stops.
_REINDEX_ACTIVE_STATUSES: Final = frozenset({JobStatus.PENDING, JobStatus.RUNNING, JobStatus.CANCELLING})
#: The job is created RUNNING and run by its own task; ``DELETE /jobs/{id}`` refuses it, and a CANCELLING row would not
#: stop that task, so it still counts. QUEUED/PENDING are absent: nothing schedules a ``MetadataReindexJob``, so such a
#: row (written by an older server) never runs; it is failed as superseded.
_REFRESH_ACTIVE_STATUSES: Final = frozenset({JobStatus.RUNNING, JobStatus.CANCELLING})
_REINDEX_LOG_CONTEXT: Final[str] = "reindex_collection"
_LOG_CONTEXT: Final[str] = "reindex_metadata"


@dataclass(frozen=True, slots=True)
class ReindexCommand:
    """One request to rebuild a collection's search data."""

    collection: str


@dataclass(slots=True)
class _FileTally:
    """The files a running reindex is done with, fed by the folder ingest's callbacks (it returns no results when it
    is cancelled or fails), and whether the run was told to stop."""

    processed: int = 0
    succeeded: int = 0
    stopped: bool = False

    @property
    def failed(self) -> int:
        return self.processed - self.succeeded

    def file_ok(self, _path: Path) -> None:
        self.succeeded += 1

    def progress(self, done: int, _total: int) -> None:
        self.processed = done

    def result(self) -> dict[str, object]:
        """``job.result`` of a reindex job."""
        return {"unit": "files", "succeeded": self.succeeded, "failed": self.failed}


def _can_list(folder: Path) -> bool:
    """Whether *folder* is a directory this process can list. Blocking: run it in a thread."""
    try:
        with os.scandir(folder):
            return True
    except OSError:
        logger.warning("%s: cannot list the source folder %s", _REINDEX_LOG_CONTEXT, folder, exc_info=True)
        return False


@dataclass(frozen=True, slots=True)
class MetadataReindexCommand:
    """One request to refresh a collection's file details; *dry_run* is a preview that writes nothing."""

    collection: str
    dry_run: bool
    normalize_timestamps: bool


class ReindexService:
    """The reindex and the file-details refresh of a collection, shared by every interface.

    *pipeline* and *embedder_cache* are used by :meth:`reindex` only; the adapter answers "service not ready" without
    them.
    """

    def __init__(
        self,
        search_store: SearchStore,
        config: SearchConfig,
        job_store: JobStore,
        runtime: CollectionRuntime,
        *,
        pipeline: SearchPipeline | None,
        embedder_cache: EmbedderCache | None,
    ) -> None:
        self._search_store = search_store
        self._config = config
        self._job_store = job_store
        self._runtime = runtime
        self._pipeline = pipeline
        self._embedder_cache = embedder_cache

    async def reindex(self, command: ReindexCommand, caller: AuthIdentity) -> ReindexJob | None:
        """Start the reindex and return its job, ``PENDING``; ``None``: *caller* does not see the collection.

        The job reads the collection's source folder again, in the pending model when a model change waits, and counts
        the files in ``result``.

        Any key may reindex the collections it sees. Raises ``ServiceError``, checked in this order: ``VALIDATION`` (a
        folder never indexed; no source folder and no pending model), ``COLLECTION_CONFLICT`` (a reindex job may still
        write), ``STORE_BUSY`` (a writing file-details refresh is running, or the collection lock was not free in time)
        or ``JOB_STORE_WRITE_FAILED`` (the job or its pointer could not be saved, or its task could not be started;
        no job stays running).
        """
        name, namespace = command.collection, caller.namespace
        folder = configured_collection_paths(self._config).get(name)
        visible, meta = await lookup_visible(self._search_store, name, namespace, configured=folder is not None)
        if not visible:
            return None
        if meta is None:
            raise ServiceError(ServiceErrorKind.VALIDATION, REINDEX_NEVER_INDEXED_DETAIL)
        job = await create_collection_job(
            self._search_store,
            name,
            namespace,
            job_store=self._job_store,
            log_context=_REINDEX_LOG_CONTEXT,
            refuse_duplicate=partial(self._refuse_reindex, folder),
            create_job=lambda meta: self._job_store.create_reindex(
                name, namespace=namespace, target_embedding_model=meta.pending_embedding_model
            ),
            pointer_field="reindex_job_id",
            on_pointer_write_failure=self._fail_unrecorded_reindex,
        )
        if job is not None:
            await self._start_job(
                job,
                partial(self._run_reindex, job, folder),
                log_context=_REINDEX_LOG_CONTEXT,
                clear_pointer=partial(self._clear_pointer, job, "reindex_job_id", _REINDEX_LOG_CONTEXT),
                fail_start=partial(self._end_unrun_reindex, job.job_id, JobStatus.FAILED, error=REINDEX_FAILED_DETAIL),
                # A task cancelled before its first step: the server is shutting down.
                fail_unstarted=partial(self._end_unrun_reindex, job.job_id, JobStatus.CANCELLED),
            )
        return job

    def _refuse_reindex(self, folder: str | None, meta: CollectionMeta) -> None:
        """Refuse a reindex that the collection's row *meta* does not allow."""
        if folder is None and meta.pending_embedding_model is None:
            raise ServiceError(ServiceErrorKind.VALIDATION, REINDEX_NOTHING_TO_READ_DETAIL)
        if meta.reindex_job_id is not None:
            job = self._job_store.get(meta.reindex_job_id)
            if job is not None and job.status in _REINDEX_ACTIVE_STATUSES:
                raise ServiceError(ServiceErrorKind.COLLECTION_CONFLICT, REINDEX_ALREADY_RUNNING_DETAIL)
        # Checked before the lock wait too: a writing refresh holds the collection lock for its whole run.
        if meta.metadata_reindex_job_id is not None:
            job = self._job_store.get(meta.metadata_reindex_job_id)
            if job is not None and may_write_collection(job):
                raise ServiceError(ServiceErrorKind.STORE_BUSY)

    def _fail_unrecorded_reindex(self, job: ReindexJob, error: Exception) -> None:
        """After the ``reindex_job_id`` write of *job* failed with *error*: log it and end the job, which never runs."""
        logger.error(
            "%s: failed to record job %s on collection %s", _REINDEX_LOG_CONTEXT, job.job_id, job.collection,
            exc_info=error,
        )
        self._end_unrun_reindex(job.job_id, JobStatus.FAILED, error=REINDEX_FAILED_DETAIL)

    def _end_unrun_reindex(self, job_id: str, status: JobStatus, **fields: object) -> None:
        """Write the terminal *status* of a reindex job that no task runs, with zero counts (best-effort)."""
        persist_job_status(
            self._job_store, job_id, status, context=_REINDEX_LOG_CONTEXT, result=_FileTally().result(), **fields
        )

    async def _run_reindex(self, job: ReindexJob, folder: str | None) -> None:
        """Drive the ``PENDING`` *job* to its end over *folder* (``None``: the collection has none).

        The job is claimed ``RUNNING`` after the model is loaded, so a cancel that lands meanwhile runs nothing. The
        meta pointer is cleared BEFORE the terminal write, so a client that sees the terminal status can start the next
        reindex. A task cancel (the server is shutting down) ends the job ``CANCELLED``.
        """
        tally = _FileTally()
        claimed = False
        error: str | None = None
        try:
            current = self._job_store.get(job.job_id)
            if current is not None and current.status not in (JobStatus.CANCELLING, JobStatus.CANCELLED):
                embedder = await self._reindex_embedder(job)
                claimed = self._job_store.transition(job.job_id, {JobStatus.PENDING}, JobStatus.RUNNING) is not None
                if claimed:
                    error = await self._reread(job, folder, embedder, tally)
        except asyncio.CancelledError:
            tally.stopped = True
        except EmbedderNotReadyError as exc:
            logger.warning("%s: embedder not ready for job %s: %s", _REINDEX_LOG_CONTEXT, job.job_id, exc)
            error = EMBEDDER_NOT_READY_DETAIL
        except IngestTooManyFilesError as exc:
            logger.warning("%s: job %s refused: %s", _REINDEX_LOG_CONTEXT, job.job_id, exc.detail)
            error = exc.detail
        except Exception:
            logger.exception("%s: job %s failed", _REINDEX_LOG_CONTEXT, job.job_id)
            error = REINDEX_FAILED_DETAIL

        # The model switches only when every file was read again with it.
        switches = (
            claimed
            and job.target_embedding_model is not None
            and folder is not None
            and error is None
            and not tally.stopped
            and not tally.failed
            and not is_cancelling(self._job_store, job.job_id)
        )
        if switches:
            error = await self._promote_model(job)
        # A claim refused because the job is RUNNING: another task owns it, and its pointer names a live job.
        current = None if claimed else self._job_store.get(job.job_id)
        owned_elsewhere = current is not None and current.status == JobStatus.RUNNING
        if not owned_elsewhere and (not switches or error is not None):
            await self._clear_pointer(job, "reindex_job_id", _REINDEX_LOG_CONTEXT)
        self._record_reindex_end(job.job_id, claimed, error, tally)

    async def _reindex_embedder(self, job: ReindexJob) -> Embedder:
        """The embedder of *job*: the pending model's, else the collection's active one."""
        model = job.target_embedding_model
        if model is None:
            meta = await self._search_store.get_collection_meta(job.collection, job.namespace)
            model = resolve_active_model(meta, self._config)
        assert self._embedder_cache is not None  # the adapter refuses a reindex until the server is ready
        return await self._embedder_cache.get_or_load(model)

    async def _reread(self, job: ReindexJob, folder: str | None, embedder: Embedder, tally: _FileTally) -> str | None:
        """Read every file of *folder* again, counting into *tally*; return the job ``error`` of a folder that cannot
        be read, before anything changes. A file that fails is counted and the others are still read; a requested cancel
        stops before the next file."""
        if folder is None:
            logger.info(
                "%s: collection %r has no source folder; nothing read for job %s",
                _REINDEX_LOG_CONTEXT, job.collection, job.job_id,
            )
            return None
        root = Path(folder)
        # The folder walk treats a missing or unlistable folder as an empty one.
        if not await asyncio.to_thread(_can_list, root):
            return SOURCE_FOLDER_UNAVAILABLE_DETAIL

        def should_stop() -> bool:
            if is_cancelling(self._job_store, job.job_id):
                tally.stopped = True
            return tally.stopped

        assert self._pipeline is not None  # the adapter refuses a reindex until the server is ready
        await self._pipeline.ingest_directory(
            root,
            job.collection,
            embedder=embedder,
            namespace=job.namespace,
            ingested_by="reindex",
            collection_root=root,
            reread=True,
            isolate_failures=True,
            should_stop=should_stop,
            on_file_complete=tally.file_ok,
            progress_cb=tally.progress,
        )
        return None

    async def _promote_model(self, job: ReindexJob) -> str | None:
        """Make *job*'s target the active model and clear the meta pointer, in one row write; ``None``, or the job
        ``error`` when that failed.

        The row is read under the collection lock and written back as read, so a description write or a drop that
        landed during the reindex is carried, not overwritten or re-inserted.
        """
        target = job.target_embedding_model
        try:
            async with self._search_store.locked_collection_meta(job.collection, job.namespace) as meta:
                if meta is None:
                    logger.warning("%s: no collection row at the end of job %s", _REINDEX_LOG_CONTEXT, job.job_id)
                    return None
                if meta.reindex_job_id == job.job_id:
                    meta.reindex_job_id = None
                if meta.active_embedding_model != target and meta.description_embedding is not None:
                    # A vector of the old model must not route against the new one. The shared write refreshes it with
                    # the text; the flag lets the next recompute repair it when its embedder has the new model.
                    meta.description_embedding = None
                    meta.needs_recompute = True
                meta.active_embedding_model = target
                # A different pending model set meanwhile stays pending.
                if meta.pending_embedding_model in (target, None):
                    meta.pending_embedding_model = None
                    meta.needs_reindex = False
                await self._search_store.update_collection_meta(meta, _locked_by_caller=True)
        except Exception:
            logger.exception("%s: could not switch the model for job %s", _REINDEX_LOG_CONTEXT, job.job_id)
            return REINDEX_FAILED_DETAIL
        return None

    def _record_reindex_end(self, job_id: str, claimed: bool, error: str | None, tally: _FileTally) -> None:
        """Write the terminal status of *job_id*, with its counts (best-effort).

        A claimed job's work wins over a pending cancel: a failure is ``FAILED``; only a run that the cancel stopped, or
        that had no failure, ends ``CANCELLED``. A job not claimed ran nothing: a pending cancel or a shutdown ends it
        ``CANCELLED``. No await happens between the cancel check and the write.
        """
        cancelling = is_cancelling(self._job_store, job_id)
        fields: dict[str, object] = {"result": tally.result()}
        if claimed:
            if error is None and tally.failed and not tally.stopped:
                error = REINDEX_FILES_FAILED_DETAIL
            if error is not None:
                status, fields["error"] = JobStatus.FAILED, error
            elif tally.stopped or cancelling:
                status = JobStatus.CANCELLED
            else:
                status = JobStatus.DONE
        elif cancelling or tally.stopped:
            status = JobStatus.CANCELLED
        elif error is not None:
            status, fields["error"] = JobStatus.FAILED, error
        else:
            log_refused_claim(job_id, self._job_store.get(job_id), context=_REINDEX_LOG_CONTEXT)
            return
        persist_job_status(self._job_store, job_id, status, context=_REINDEX_LOG_CONTEXT, **fields)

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
                active_statuses=_REFRESH_ACTIVE_STATUSES,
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
            # A refresh cut off by a shutdown stays RUNNING for the next start to fail; one that never ran is failed now.
            fail = partial(self._fail, job.job_id)
            await self._start_job(
                job,
                partial(self._run_metadata_reindex, job, command.normalize_timestamps),
                log_context=_LOG_CONTEXT,
                clear_pointer=partial(self._clear_pointer, job, "metadata_reindex_job_id", _LOG_CONTEXT),
                fail_start=fail,
                fail_unstarted=fail,
            )
        return job

    async def _start_job(
        self,
        job: IngestJob,
        body: Callable[[], Coroutine[Any, Any, None]],
        *,
        log_context: str,
        clear_pointer: Callable[[], Awaitable[None]],
        fail_start: Callable[[], None],
        fail_unstarted: Callable[[], None],
    ) -> None:
        """Run *body*, the work of *job*, as a tracked task. Nothing here awaits when the task starts, so the caller
        still sees the job as created.

        A task that cannot be started: *clear_pointer*, *fail_start*, ``JOB_STORE_WRITE_FAILED``. A task cancelled
        before its first step ran nothing: *fail_unstarted* leaves no active job. Its meta pointer is then stale and is
        overwritten by the next request.
        """
        started = False

        async def run() -> None:
            nonlocal started
            started = True
            await body()

        def on_end() -> None:
            if not started:
                logger.warning("%s: the task of job %s ended before it ran", log_context, job.job_id)
                fail_unstarted()

        work = run()
        try:
            self._runtime.start_task(job.job_id, work, on_end=on_end)
        except Exception as exc:
            work.close()
            logger.exception("%s: could not start the task of job %s", log_context, job.job_id)
            await clear_pointer()
            fail_start()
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
            await self._clear_pointer(job, "metadata_reindex_job_id", _LOG_CONTEXT)

        if result is None or not self._record_done(job.job_id, result):
            self._fail(job.job_id)

    async def _clear_pointer(
        self, job: ReindexJob | MetadataReindexJob, pointer: MetaJobPointer, log_context: str
    ) -> None:
        """Best-effort: clear the meta pointer *pointer* if it still names *job*.

        The row is read under the collection lock and written back as read, so a description write that landed
        meanwhile is carried and a collection dropped meanwhile is not re-created.
        """
        try:
            async with self._search_store.locked_collection_meta(job.collection, job.namespace) as meta:
                if meta is not None and getattr(meta, pointer) == job.job_id:
                    setattr(meta, pointer, None)
                    await self._search_store.update_collection_meta(meta, _locked_by_caller=True)
        except Exception:  # best-effort pointer cleanup: a stale pointer refuses nothing
            logger.warning("%s: failed to clear %s for job %s", log_context, pointer, job.job_id, exc_info=True)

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
