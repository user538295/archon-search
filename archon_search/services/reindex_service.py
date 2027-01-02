"""``ReindexService``: the one place of the rules of a collection's reindex and of its file-details refresh (the
metadata reindex): what is refused, how their jobs are created and recorded, and how the jobs run.

Nothing here imports a transport: a refusal is a :class:`ServiceError`, and "not visible" is a ``None`` result. A job's
task is run by the server through :meth:`CollectionRuntime.start_task`.

A reindex job reads the collection's source folder again, file by file. A job of a pending model change reads no file:
it rebuilds every vector from the saved chunk text and switches them all at once, or not at all. Such a change starts
only beside no other writer of the collection, and marks it rebuilding in the store until the job ends.
"""
from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import aclosing
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal

from archon_search._types import IngestTooManyFilesError
from archon_search.config import resolve_active_model
from archon_search.embedder_cache import (
    EMBEDDER_NOT_READY_DETAIL,
    EmbedderNotReadyError,
)
from archon_search.jobs.store import PROCESS_RESTART_ERROR, may_write_collection
from archon_search.model_switch_store import Promotion
from archon_search.services.collection_job import (
    MetaJobPointer,
    create_collection_job,
    refuse_active_job_or_fail_legacy,
    refuse_unwritable_collection,
)
from archon_search.services.collections_service import lookup_visible
from archon_search.services.job_status import (
    is_cancelling,
    log_refused_claim,
    persist_job_status,
)
from archon_search.services.service_error import (
    ServiceError,
    ServiceErrorKind,
    quarantined_error,
)
from archon_search.store import ReindexResult, StoreQuarantinedError
from archon_search.sync import configured_collection_paths
from archon_search.types import JobStatus, ReindexJob, is_base_ingest

if TYPE_CHECKING:
    import numpy as np

    from archon_search.collection_meta import CollectionMeta
    from archon_search.config import SearchConfig
    from archon_search.embedder import Embedder
    from archon_search.embedder_cache import EmbedderCache
    from archon_search.jobs.store import JobStore
    from archon_search.pipeline import SearchPipeline
    from archon_search.progress import IndexingStateStore
    from archon_search.services.authz import AuthIdentity
    from archon_search.services.collection_runtime import CollectionRuntime
    from archon_search.store import SearchStore
    from archon_search.types import IngestJob, MetadataReindexJob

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
class _Tally:
    """What a running reindex has done, and how it was told to stop.

    A re-read counts the files it is done with, fed by the folder ingest's callbacks (it returns no results when it is
    cancelled or fails). A rebuild counts documents, and only once it ended: all of them succeeded or all failed.
    """

    unit: Literal["files", "documents"]
    processed: int = 0
    succeeded: int = 0
    stopped: bool = False
    #: The task was cancelled: the server is shutting down (a job cancel shows as ``CANCELLING``).
    shutting_down: bool = False
    #: A rebuild's document count, 0 until known.
    documents: int = 0
    #: A model switch started and did not report back: only a later settle can tell what it left behind.
    switch_open: bool = False
    #: The new model is in use.
    switched: bool = False

    @classmethod
    def of(cls, job: ReindexJob) -> _Tally:
        return cls("files" if job.target_embedding_model is None else "documents")

    @property
    def failed(self) -> int:
        return self.processed - self.succeeded

    def file_ok(self, _path: Path) -> None:
        self.succeeded += 1

    def progress(self, done: int, _total: int) -> None:
        self.processed = done

    def result(self) -> dict[str, object]:
        """``job.result`` of a reindex job."""
        return {"unit": self.unit, "succeeded": self.succeeded, "failed": self.failed}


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
    them. *state_store*, the indexing state the folder sync reads, is used by a model change (``None``: nothing syncs).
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
        state_store: IndexingStateStore | None,
    ) -> None:
        self._search_store = search_store
        self._config = config
        self._job_store = job_store
        self._runtime = runtime
        self._pipeline = pipeline
        self._embedder_cache = embedder_cache
        self._state_store = state_store

    async def reindex(self, command: ReindexCommand, caller: AuthIdentity) -> ReindexJob | None:
        """Start the reindex and return its job, ``PENDING``; ``None``: *caller* does not see the collection.

        The job reads the collection's source folder again and counts the files in ``result``; with a model change
        pending it rebuilds from the saved text instead, switches all or nothing, and counts the documents.

        A model change marks the collection rebuilding before this returns, so no chunk write of it starts until the
        job ends.

        Any key may reindex the collections it sees. Raises ``ServiceError``, checked in this order: ``VALIDATION`` (a
        folder never indexed; no source folder and no pending model), ``COLLECTION_CONFLICT`` (a reindex job may still
        write), ``STORE_BUSY`` (a writing file-details refresh is running; the collection lock was not free in time;
        the collection is rebuilding or quarantined; for a model change, another writer holds it, see
        :meth:`_refuse_beside_writer`) or ``JOB_STORE_WRITE_FAILED`` (the job or its pointer could not be saved, or its
        task could not be started; no job stays running and the collection is not left marked).
        """
        name, namespace = command.collection, caller.namespace
        folder = configured_collection_paths(self._config).get(name)
        visible, meta = await lookup_visible(self._search_store, name, namespace, configured=folder is not None)
        if not visible:
            return None
        if meta is None:
            raise ServiceError(ServiceErrorKind.VALIDATION, REINDEX_NEVER_INDEXED_DETAIL)
        marked = False

        def admit(meta: CollectionMeta) -> None:
            nonlocal marked
            refuse_unwritable_collection(self._search_store, name)
            if meta.pending_embedding_model is not None:
                self._refuse_beside_writer(name, namespace)
                self._search_store.model_switch.mark_rebuilding(name)
                marked = True

        try:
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
                admit=admit,
            )
            if job is not None:
                await self._start_job(
                    job,
                    partial(self._run_reindex, job, folder),
                    log_context=_REINDEX_LOG_CONTEXT,
                    clear_pointer=partial(self._clear_pointer, job, "reindex_job_id", _REINDEX_LOG_CONTEXT),
                    fail_start=partial(self._end_unrun_reindex, job, JobStatus.FAILED, error=REINDEX_FAILED_DETAIL),
                    # A task cancelled before its first step: the server is shutting down.
                    fail_unstarted=partial(self._end_unrun_reindex, job, JobStatus.CANCELLED),
                )
        except BaseException:
            if marked:  # no task will run the rebuild that would end the mark
                self._search_store.model_switch.clear_rebuilding(name)
            raise
        return job

    def _refuse_reindex(self, folder: str | None, meta: CollectionMeta) -> None:
        """Refuse a reindex that the collection's row *meta* does not allow."""
        if folder is None and meta.pending_embedding_model is None:
            raise ServiceError(ServiceErrorKind.VALIDATION, REINDEX_NOTHING_TO_READ_DETAIL)
        if self._has_active_reindex(meta):
            raise ServiceError(ServiceErrorKind.COLLECTION_CONFLICT, REINDEX_ALREADY_RUNNING_DETAIL)
        # Checked before the lock wait too: a writing refresh holds the collection lock for its whole run.
        if meta.metadata_reindex_job_id is not None:
            job = self._job_store.get(meta.metadata_reindex_job_id)
            if job is not None and may_write_collection(job):
                raise ServiceError(ServiceErrorKind.STORE_BUSY)

    def _refuse_refresh(self, dry_run: bool, meta: CollectionMeta) -> None:
        """Refuse a file-details refresh that the collection's row *meta* does not allow."""
        refuse_active_job_or_fail_legacy(
            self._job_store,
            meta.metadata_reindex_job_id,
            active_statuses=_REFRESH_ACTIVE_STATUSES,
            conflict_detail=METADATA_REINDEX_IN_PROGRESS_DETAIL,
            log_context=_LOG_CONTEXT,
        )
        # A writing refresh holds the collection lock for its whole run, so the reindex's files would fail as busy.
        if not dry_run and self._has_active_reindex(meta):
            raise ServiceError(ServiceErrorKind.STORE_BUSY)

    def _has_active_reindex(self, meta: CollectionMeta) -> bool:
        """Whether the reindex job *meta* points at may still write."""
        if meta.reindex_job_id is None:
            return False
        job = self._job_store.get(meta.reindex_job_id)
        return job is not None and job.status in _REINDEX_ACTIVE_STATUSES

    def _refuse_quarantined(self, name: str) -> None:
        try:
            self._search_store.model_switch.refuse_quarantined(name)
        except StoreQuarantinedError as exc:
            raise quarantined_error() from exc

    def _refuse_beside_writer(self, name: str, namespace: str) -> None:
        """Refuse (``STORE_BUSY``) a model change while anything else may still write the chunks of *name*: a chunk
        written after the rebuild read the saved texts would keep, or get, the old model's vector."""
        store = self._search_store
        if (
            store.has_active_writer(name)  # a sync or an MCP ingest: no job
            or self._job_store.find_active_collection_job(name, namespace) is not None
            # A maintenance retry waiting for the collection lock, which the check above leaves out.
            or any(
                job.status is JobStatus.PENDING and job.collection == name and is_base_ingest(job)
                for job in self._job_store.list()
            )
            or store.model_switch.is_migrating_in_place()  # no job, no lock
        ):
            raise ServiceError(ServiceErrorKind.STORE_BUSY)

    def _fail_unrecorded_reindex(self, job: ReindexJob, error: Exception) -> None:
        """After the ``reindex_job_id`` write of *job* failed with *error*: log it and end the job, which never runs."""
        logger.error(
            "%s: failed to record job %s on collection %s", _REINDEX_LOG_CONTEXT, job.job_id, job.collection,
            exc_info=error,
        )
        self._end_unrun_reindex(job, JobStatus.FAILED, error=REINDEX_FAILED_DETAIL)

    def _end_rebuild(self, job: ReindexJob) -> None:
        """Let chunk writes in again, if *job* is a model change. Called before its terminal status is written, so a
        client that sees the job ended can write."""
        if job.target_embedding_model is not None:
            self._search_store.model_switch.clear_rebuilding(job.collection)

    def _end_unrun_reindex(self, job: ReindexJob, status: JobStatus, **fields: object) -> None:
        """Write the terminal *status* of a reindex job that no task runs, with zero counts (best-effort)."""
        self._end_rebuild(job)
        persist_job_status(
            self._job_store, job.job_id, status, context=_REINDEX_LOG_CONTEXT, result=_Tally.of(job).result(), **fields
        )

    async def _run_reindex(self, job: ReindexJob, folder: str | None) -> None:
        """Drive the ``PENDING`` *job* to its end over *folder* (``None``: the collection has none).

        The job is claimed ``RUNNING`` after the model is loaded, so a cancel that lands meanwhile runs nothing. The
        meta pointer is cleared (by a landed switch's own row write) BEFORE the terminal write, so a client that sees
        the terminal status can start the next reindex; it stays after a switch that did not report back, for the
        settle that needs it. A task cancel (the server is shutting down) ends the job ``CANCELLED``, unless the switch
        had started: it runs to its end and the job says how it ended. After a model change the watched folder is synced
        once, as its changes were refused while the rebuild ran; not on shutdown, and not while a switch awaits its
        settle, which would drop the synced chunks of files the indexing state then calls read.
        """
        tally = _Tally.of(job)
        claimed = False
        error: str | None = None
        try:
            current = self._job_store.get(job.job_id)
            if current is not None and current.status not in (JobStatus.CANCELLING, JobStatus.CANCELLED):
                embedder = await self._reindex_embedder(job)
                claimed = self._job_store.transition(job.job_id, {JobStatus.PENDING}, JobStatus.RUNNING) is not None
                if claimed:
                    run = self._reread if job.target_embedding_model is None else self._rebuild
                    error = await run(job, folder, embedder, tally)
        except asyncio.CancelledError:
            tally.stopped = tally.shutting_down = True
        except EmbedderNotReadyError as exc:
            logger.warning("%s: embedder not ready for job %s: %s", _REINDEX_LOG_CONTEXT, job.job_id, exc)
            error = EMBEDDER_NOT_READY_DETAIL
        except IngestTooManyFilesError as exc:
            logger.warning("%s: job %s refused: %s", _REINDEX_LOG_CONTEXT, job.job_id, exc.detail)
            error = exc.detail
        except Exception:
            logger.exception("%s: job %s failed", _REINDEX_LOG_CONTEXT, job.job_id)
            error = REINDEX_FAILED_DETAIL

        # A claim refused because the job is RUNNING: another task owns it, and its pointer names a live job.
        current = None if claimed else self._job_store.get(job.job_id)
        owned_elsewhere = current is not None and current.status == JobStatus.RUNNING
        if not (tally.switched or owned_elsewhere or tally.switch_open):
            await self._clear_pointer(job, "reindex_job_id", _REINDEX_LOG_CONTEXT)
        if not owned_elsewhere:
            self._end_rebuild(job)  # also before ``release_watch``, whose sync writes
        if tally.switched:
            self._record_switched(job, tally.documents)
        else:
            self._record_reindex_end(job.job_id, claimed, error, tally)
        if job.target_embedding_model is not None and not (owned_elsewhere or tally.shutting_down or tally.switch_open):
            self._runtime.release_watch(job.collection, sync=True)

    async def _reindex_embedder(self, job: ReindexJob) -> Embedder:
        """The embedder of *job*: the pending model's, else the collection's active one."""
        model = job.target_embedding_model
        if model is None:
            meta = await self._search_store.get_collection_meta(job.collection, job.namespace)
            model = resolve_active_model(meta, self._config)
        assert self._embedder_cache is not None  # the adapter refuses a reindex until the server is ready
        return await self._embedder_cache.get_or_load(model)

    def _stop_requested(self, job: ReindexJob, tally: _Tally) -> bool:
        """Whether *job* has to stop before its next step."""
        if is_cancelling(self._job_store, job.job_id):
            tally.stopped = True
        return tally.stopped

    async def _reread(self, job: ReindexJob, folder: str | None, embedder: Embedder, tally: _Tally) -> str | None:
        """Read every file of *folder* again, counting into *tally*; return the job ``error`` of a folder that cannot
        be read, before anything changes. A file that fails is counted and the others are still read; a requested cancel
        stops before the next file."""
        assert folder is not None  # a reindex without a pending model and without a folder is refused
        root = Path(folder)
        # The folder walk treats a missing or unlistable folder as an empty one.
        if not await asyncio.to_thread(_can_list, root):
            return SOURCE_FOLDER_UNAVAILABLE_DETAIL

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
            should_stop=partial(self._stop_requested, job, tally),
            on_file_complete=tally.file_ok,
            progress_cb=tally.progress,
        )
        return None

    async def _rebuild(self, job: ReindexJob, folder: str | None, embedder: Embedder, tally: _Tally) -> str | None:
        """Embed the saved text of every chunk with the target model and switch the collection to it; return the job
        ``error`` of a run that did not switch.

        No file is read: a configured *folder* only has to be listable, as the sync that follows needs it. Nothing
        stored changes before the switch, and a requested cancel stops before it. A started switch runs to its end,
        also when the task is cancelled meanwhile.
        """
        import numpy as np  # lazy: a re-read needs none

        if folder is not None and not await asyncio.to_thread(_can_list, Path(folder)):
            return SOURCE_FOLDER_UNAVAILABLE_DETAIL
        store = self._search_store
        tally.documents = await store.count_documents(job.collection)
        # One packed float32 row per distinct chunk id, so at most one per stored row.
        row_count = await store.count_chunks(job.collection, job.namespace)
        chunk_ids: list[str] = []
        matrix = np.empty((0, 0), np.float32)
        async with aclosing(store.model_switch.read_chunk_texts(job.collection, job.namespace)) as batches:
            async for batch in batches:
                if self._stop_requested(job, tally):
                    return None
                vectors = await embedder.embed([chunk.text for chunk in batch])
                if not chunk_ids:
                    matrix = np.empty((row_count, len(vectors[0])), np.float32)
                matrix[len(chunk_ids) : len(chunk_ids) + len(batch)] = vectors
                chunk_ids.extend(chunk.chunk_id for chunk in batch)

        matrix = matrix[: len(chunk_ids)]
        centroid = centroid_sum = None
        if chunk_ids:
            total = matrix.sum(axis=0, dtype=np.float64)
            centroid = (total / len(chunk_ids)).tolist()
            # Rows that share a chunk id share one vector: a sum over the distinct ids does not fit the collection's
            # chunk count, so it is left for the next recompute.
            if len(chunk_ids) == row_count:
                centroid_sum = total.tolist()
        # The last point a cancel is honoured.
        if self._stop_requested(job, tally):
            return None
        promotion = Promotion(job.job_id, job.target_embedding_model, centroid, centroid_sum)
        tally.switched = await self._switch(job.collection, chunk_ids, matrix, promotion, tally)
        return None if tally.switched else REINDEX_FAILED_DETAIL

    async def _switch(
        self, collection: str, chunk_ids: list[str], vectors: np.ndarray, promotion: Promotion, tally: _Tally
    ) -> bool:
        """The store's model switch, run to its end whatever happens to this task; whether the new model is in use."""
        tally.switch_open = True
        switch = asyncio.ensure_future(
            self._search_store.model_switch.switch_model(collection, chunk_ids, vectors, promotion)
        )
        while not switch.done():
            try:
                await asyncio.wait([switch])  # unlike ``await switch``, a cancel of this task leaves the switch alone
            except asyncio.CancelledError:
                tally.shutting_down = True
                asyncio.current_task().uncancel()
        landed = switch.result()
        tally.switch_open = False
        return landed

    async def reconcile_interrupted(self) -> list[str]:
        """End every model-change job that this start found interrupted: ``DONE`` when its switch had landed (its target
        model is in use and nothing is pending), else ``FAILED`` with ``process_restart``, also when the collection is
        quarantined or gone or cannot be read. Returns the collections of the landed ones: their full-text index may not
        cover the switched rows.

        Server startup only, after ``ModelSwitchStore.settle_interrupted_switches`` and before the watcher and the
        startup sync, which would read a folder again for a model the indexing state does not name.
        """
        landed: list[str] = []
        for job_id in self._job_store.interrupted_model_changes:
            job = self._job_store.get(job_id)
            assert isinstance(job, ReindexJob)
            try:
                if not self._search_store.model_switch.is_quarantined(job.collection):
                    meta = await self._search_store.get_collection_meta(job.collection, job.namespace)
                    if (
                        meta is not None
                        and meta.pending_embedding_model is None
                        and meta.active_embedding_model == job.target_embedding_model
                    ):
                        self._record_switched(job, meta.doc_count)
                        landed.append(job.collection)
                        continue
            except Exception:
                logger.exception("%s: could not reconcile job %s", _REINDEX_LOG_CONTEXT, job_id)
            persist_job_status(
                self._job_store, job_id, JobStatus.FAILED, context=_REINDEX_LOG_CONTEXT, error=PROCESS_RESTART_ERROR
            )
        return landed

    def _record_switched(self, job: ReindexJob, documents: int) -> None:
        """The end of a landed model switch, whose row write already made the new model active.

        The indexing state names the new model before the job is ``DONE``, so no sync reads the folder again for the
        change (best-effort: a failure costs one such re-read).
        """
        if self._state_store is not None:
            try:
                state = self._state_store.read()
                entry = state.collections.get(job.collection) if state else None
                if entry is not None:
                    self._state_store.update_collection(
                        job.collection, replace(entry, indexed_embedding_model=job.target_embedding_model)
                    )
            except Exception:
                logger.warning(
                    "%s: could not record the indexed model of %r", _REINDEX_LOG_CONTEXT, job.collection, exc_info=True
                )
        tally = _Tally("documents", processed=documents, succeeded=documents)
        persist_job_status(
            self._job_store, job.job_id, JobStatus.DONE, context=_REINDEX_LOG_CONTEXT, result=tally.result(), error=None
        )

    def _record_reindex_end(self, job_id: str, claimed: bool, error: str | None, tally: _Tally) -> None:
        """Write the terminal status of *job_id*, with its counts (best-effort).

        A claimed job's work wins over a pending cancel: a failure is ``FAILED``; only a run that the cancel stopped, or
        that had no failure, ends ``CANCELLED``. A job not claimed ran nothing: a pending cancel or a shutdown ends it
        ``CANCELLED``. No await happens between the cancel check and the write.
        """
        cancelling = is_cancelling(self._job_store, job_id)
        if error is not None and tally.unit == "documents":
            tally.processed = tally.documents  # all or nothing: every document failed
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
        refresh is running), ``STORE_BUSY`` (a writing refresh of a collection that a reindex job may still write or
        that is rebuilding or quarantined; the collection lock was not free in time; a preview of a quarantined one) or
        ``JOB_STORE_WRITE_FAILED`` (the job could not be saved, or its task could not be started; no job stays running).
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
            refuse_duplicate=partial(self._refuse_refresh, command.dry_run),
            create_job=lambda _meta: self._job_store.create_metadata_reindex(
                collection=name, namespace=namespace, dry_run=command.dry_run
            ),
            # A preview writes nothing, and a meta-row write is a delete-then-add a lock-free read could fall into.
            pointer_field=None if command.dry_run else "metadata_reindex_job_id",
            # A preview writes nothing, but it reads the chunks.
            admit=lambda _meta: (
                self._refuse_quarantined(name)
                if command.dry_run
                else refuse_unwritable_collection(self._search_store, name)
            ),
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
