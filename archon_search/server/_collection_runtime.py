"""The server's implementation of the port through which adding and deleting a collection reach this process
(:class:`~archon_search.services.collection_runtime.CollectionRuntime`).

The ingest task and the task tracking live in the jobs route module, which this module may not import: the composition
root (``app.py``) injects both.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine, Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from starlette.datastructures import State

from archon_search.server._ingest_admission import reserve_ingest_slot
from archon_search.services.collection_runtime import (
    AddedFolderIngest,
    IngestOutcome,
    IngestSlot,
    PendingIngest,
)
from archon_search.types import JobStatus

logger = logging.getLogger(__name__)


class TrackTask(Protocol):
    def __call__[T](self, work: Coroutine[Any, Any, T], *, slot: IngestSlot) -> asyncio.Task[T]:
        """Run *work* as a tracked task that owns *slot* until it ends; return the task."""


#: Builds the ingest task coroutine, which calls its argument with each file it ingested from a folder. Called when the
#: ingest is awaited, so no coroutine is left unawaited.
StartIngest = Callable[[Callable[[Path], None]], Coroutine[Any, Any, None]]


@dataclass
class _AddedIngest:
    """The held lock and the job of one add's ingest, until the ingest task takes them over. No coroutine exists
    before it is awaited, so an ingest that never runs leaves none behind."""

    job_id: str
    lock: asyncio.Lock
    start: StartIngest
    app_state: State
    started: bool = False

    def __await__(self) -> Generator[Any, Any, IngestOutcome]:
        return self._run().__await__()

    async def _run(self) -> IngestOutcome:
        self.started = True
        ingested: list[str] = []
        await self.start(lambda file: ingested.append(str(file)))
        job = self.app_state.job_store.get(self.job_id)
        return IngestOutcome(done=job is not None and job.status == JobStatus.DONE, ingested_files=ingested)

    def release_unstarted(self) -> None:
        """A task that ended before the ingest started (cancelled before its first step, or while it prepared) never
        ran the ingest task, which releases the lock and ends the job: do both here. A started ingest task has done so
        itself."""
        if self.started:
            return
        self.lock.release()
        try:
            self.app_state.job_store.transition(self.job_id, {JobStatus.PENDING}, JobStatus.CANCELLED)
        except Exception:
            logger.exception("Failed to cancel job %s, whose ingest never started", self.job_id)


class ServerCollectionRuntime:
    """Ingest slots, the ingest task of ``POST /ingest``, task tracking and the filesystem watcher, bound to one
    application state. ``watcher_manager`` is read at call time: the lifespan creates it, or none."""

    def __init__(
        self,
        app_state: State,
        *,
        prepare_ingest: Callable[[AddedFolderIngest, asyncio.Lock], StartIngest],
        track: TrackTask,
    ) -> None:
        self._app_state = app_state
        self._prepare_ingest = prepare_ingest
        self._track = track

    def reserve_ingest_slot(self) -> IngestSlot | None:
        return reserve_ingest_slot(self._app_state)

    def run_ingest(self, ingest: AddedFolderIngest, lock: asyncio.Lock) -> PendingIngest:
        """The ingest request is built here, not when the ingest first runs, so a failure to build it reaches the add."""
        return _AddedIngest(ingest.job_id, lock, self._prepare_ingest(ingest, lock), self._app_state)

    def start_tracked(
        self, slot: IngestSlot, work: Coroutine[Any, Any, object], *, ingest: PendingIngest
    ) -> None:
        task = self._track(work, slot=slot)
        task.add_done_callback(lambda _task: ingest.release_unstarted())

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
