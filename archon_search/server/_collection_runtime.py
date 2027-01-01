"""The server's implementation of the port through which ingests, collection deletes and job tasks reach this process
(:class:`~archon_search.services.collection_runtime.CollectionRuntime`).

The task tracking lives in the jobs route module, which this module may not import: the composition root (``app.py``)
injects it.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine, Generator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from starlette.datastructures import State

from archon_search.server._ingest_admission import reserve_ingest_slot
from archon_search.services.collection_runtime import (
    IngestOutcome,
    IngestSlot,
    JobIngest,
    PendingIngest,
)
from archon_search.services.container import build_ingest_service_from_state
from archon_search.services.ingest_command import FileCallback, ItemResult
from archon_search.services.ingest_job import IngestExecutor, run_ingest_job
from archon_search.types import JobStatus

logger = logging.getLogger(__name__)

#: Everything ``build_ingest_service_from_state`` reads.
_INGEST_SERVICE_STATE = (
    "search_store",
    "config",
    "pipeline",
    "embedder_cache",
    "collection_runtime",
    "ingest_path_policy",
)


class TrackTask(Protocol):
    def __call__[T](self, work: Coroutine[Any, Any, T], *, slot: IngestSlot | None = None) -> asyncio.Task[T]:
        """Run *work* as a tracked task that owns *slot*, if given, until it ends; return the task."""


@dataclass
class _JobRun:
    """The held lock and the job of one ingest, until the ingest task takes them over. No coroutine exists before it
    is awaited, so an ingest that never runs leaves none behind."""

    ingest: JobIngest
    lock: asyncio.Lock | None
    executor: IngestExecutor
    app_state: State
    ingested: list[str]
    started: bool = False

    def __await__(self) -> Generator[Any, Any, IngestOutcome]:
        return self._run().__await__()

    async def _run(self) -> IngestOutcome:
        self.started = True
        job_store = self.app_state.job_store
        await run_ingest_job(
            self.ingest,
            self.lock,
            self.executor,
            job_store=job_store,
            pipeline=getattr(self.app_state, "pipeline", None),
        )
        job = job_store.get(self.ingest.job_id)
        return IngestOutcome(done=job is not None and job.status == JobStatus.DONE, ingested_files=self.ingested)

    def release_unstarted(self) -> None:
        """A task that ended before the ingest started (cancelled before its first step, or while it prepared) never
        ran the ingest task, which releases the lock and ends the job: do that here. A started ingest task has done so
        itself."""
        if self.started:
            return
        if self.lock is not None:
            self.lock.release()
        if not self.ingest.cancel_if_unstarted:
            return
        job_id = self.ingest.job_id
        try:
            self.app_state.job_store.transition(job_id, {JobStatus.PENDING}, JobStatus.CANCELLED)
        except Exception:
            logger.exception("Failed to cancel job %s, whose ingest never started", job_id)


class ServerCollectionRuntime:
    """Ingest slots, the ingest job task, task tracking and the filesystem watcher, bound to one application state.
    ``watcher_manager`` is read at call time: the lifespan creates it, or none."""

    def __init__(self, app_state: State, *, track: TrackTask) -> None:
        self._app_state = app_state
        self._track = track

    def reserve_ingest_slot(self) -> IngestSlot | None:
        return reserve_ingest_slot(self._app_state)

    def run_ingest(
        self, ingest: JobIngest, lock: asyncio.Lock | None, *, collect_files: bool = False
    ) -> PendingIngest:
        """The executor is built here, not when the ingest first runs, so a failure to build it reaches the caller."""
        ingested: list[str] = []
        on_file_complete = (lambda file: ingested.append(str(file))) if collect_files else None
        executor = self._executor(lock, on_file_complete)
        return _JobRun(ingest, lock, executor, self._app_state, ingested)

    def _executor(self, lock: asyncio.Lock | None, on_file_complete: FileCallback | None) -> IngestExecutor:
        """``IngestService.run`` when the real dependencies are all wired and no ``ingest_pipeline`` test hook is set;
        else the hook, or a stub that succeeds at once. An absent attribute of the state is ``None``."""
        state = self._app_state
        hook = getattr(state, "ingest_pipeline", None)
        wired = all(getattr(state, name, None) is not None for name in _INGEST_SERVICE_STATE)
        if hook is None and wired:
            service = build_ingest_service_from_state(state)

            async def run(ingest: JobIngest) -> Sequence[ItemResult]:
                return await service.run(ingest.ingest, ingest.namespace, on_file_complete=on_file_complete)

            return IngestExecutor(locks_per_write=True, execute=run)

        async def run_hook(ingest: JobIngest) -> Sequence[ItemResult]:
            if hook is None:
                await asyncio.sleep(0)
            else:
                kwargs: dict[str, Any] = {"namespace": ingest.namespace}
                if lock is not None:
                    kwargs["locked_by_caller"] = True
                await hook(ingest.job_id, state.job_store, ingest.ingest, **kwargs)
            return []

        return IngestExecutor(locks_per_write=False, execute=run_hook)

    def start_tracked(
        self, slot: IngestSlot, work: Coroutine[Any, Any, object], *, ingest: PendingIngest
    ) -> None:
        task = self._track(work, slot=slot)
        task.add_done_callback(lambda _task: ingest.release_unstarted())

    def start_task(self, job_id: str, work: Coroutine[Any, Any, object], *, on_end: Callable[[], None]) -> None:
        task = self._track(work)
        task.set_name(f"job-{job_id}")  # what asyncio's own error logs show
        task.add_done_callback(lambda _task: on_end())

    def watch(self, collection: str, resolved_path: str) -> bool:
        manager = self._app_state.watcher_manager
        return manager is not None and manager.record(collection, Path(resolved_path))

    async def start_watch(self, collection: str) -> bool:
        manager = self._app_state.watcher_manager
        return manager is not None and await manager.start(collection)

    def release_watch(self, collection: str, *, sync: bool) -> None:
        manager = self._app_state.watcher_manager
        if manager is not None:
            manager.release(collection, sync=sync)

    def unwatch(self, collection: str) -> None:
        manager = self._app_state.watcher_manager
        if manager is not None:
            manager.remove(collection)
