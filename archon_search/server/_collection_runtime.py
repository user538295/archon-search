"""The server's implementation of the port through which adding a collection reaches this process
(:class:`~archon_search.services.collection_runtime.CollectionRuntime`).

The ingest task and the task tracking live in the jobs route module, which this module may not import: the composition
root (``app.py``) injects both.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from starlette.datastructures import State

from archon_search.server._ingest_admission import reserve_ingest_slot
from archon_search.services.collection_runtime import (
    AddedFolderIngest,
    IngestOutcome,
    IngestSlot,
)
from archon_search.types import JobStatus

logger = logging.getLogger(__name__)


class TrackTask(Protocol):
    def __call__[T](self, work: Coroutine[Any, Any, T], *, slot: IngestSlot) -> asyncio.Task[T]:
        """Run *work* as a tracked task that owns *slot* until it ends; return the task."""


#: Builds the ingest task coroutine, which calls its argument with each file it ingested from a folder. Called when the
#: tracked work first runs, so no coroutine is left unawaited.
StartIngest = Callable[[Callable[[Path], None]], Coroutine[Any, Any, None]]


@dataclass
class _HeldIngest:
    """The held lock and the job of one add's ingest, until the ingest task takes them over."""

    job_id: str
    lock: asyncio.Lock
    started: bool = False


async def _run(held: _HeldIngest, start: StartIngest, app_state: State) -> IngestOutcome:
    held.started = True
    ingested: list[str] = []
    await start(lambda file: ingested.append(str(file)))
    job = app_state.job_store.get(held.job_id)
    return IngestOutcome(done=job is not None and job.status == JobStatus.DONE, ingested_files=ingested)


class ServerCollectionRuntime:
    """Ingest slots, the ingest task of ``POST /ingest`` and task tracking, bound to one application state."""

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
        # Work returned by run_ingest and not tracked yet.
        self._untracked: dict[Coroutine[Any, Any, object], _HeldIngest] = {}

    def reserve_ingest_slot(self) -> IngestSlot | None:
        return reserve_ingest_slot(self._app_state)

    def run_ingest(self, ingest: AddedFolderIngest, lock: asyncio.Lock) -> Coroutine[Any, Any, IngestOutcome]:
        """The ingest request is built here, not when the work first runs, so a failure to build it reaches the add."""
        start = self._prepare_ingest(ingest, lock)
        held = _HeldIngest(ingest.job_id, lock)
        work = _run(held, start, self._app_state)
        self._untracked[work] = held
        return work

    def start_tracked(self, slot: IngestSlot, work: Coroutine[Any, Any, object]) -> None:
        held = self._untracked.pop(work, None)
        task = self._track(work, slot=slot)
        if held is not None:
            task.add_done_callback(lambda _task: self._release_unstarted(held))

    def _release_unstarted(self, held: _HeldIngest) -> None:
        """A task cancelled before its first step never ran the ingest task, which releases the lock and ends the job:
        do both here. A started ingest task has done so itself."""
        if held.started:
            return
        held.lock.release()
        try:
            self._app_state.job_store.transition(held.job_id, {JobStatus.PENDING}, JobStatus.CANCELLED)
        except Exception:
            logger.exception("Failed to cancel job %s, whose ingest never started", held.job_id)
