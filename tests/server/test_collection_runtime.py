"""The server's collection runtime port: the held lock, the job and the slot when the ingest never starts, and the end
callback of a job task."""
from __future__ import annotations

import asyncio
import functools
import inspect
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.datastructures import State

from archon_search.jobs.store import JobStore
from archon_search.server._collection_runtime import ServerCollectionRuntime
from archon_search.server.routes_jobs import _track_background_task
from archon_search.services.collection_runtime import (
    IngestOutcome,
    JobIngest,
    PendingIngest,
)
from archon_search.services.ingest_command import IngestCommand, ResolvedIngest
from archon_search.types import JobStatus


def _tracking_runtime() -> tuple[ServerCollectionRuntime, State]:
    state = State()
    state._background_tasks = set()
    return ServerCollectionRuntime(state, track=functools.partial(_track_background_task, state)), state


@pytest.mark.parametrize("ending", ["done", "raised", "cancelled", "unstarted"])
async def test_startTask_callbackOnce_doneRaisedCancelledUnstarted(ending: str) -> None:
    runtime, state = _tracking_runtime()
    waiting = asyncio.Event()
    ran: list[str] = []
    ended: list[str] = []

    async def _work() -> None:
        ran.append("ran")
        if ending == "raised":
            raise RuntimeError("boom")
        if ending == "cancelled":
            waiting.set()
            await asyncio.Event().wait()

    runtime.start_task("job-1", _work(), on_end=lambda: ended.append("ended"))
    (task,) = state._background_tasks
    if ending == "cancelled":
        await waiting.wait()
    assert ended == []
    if ending in ("cancelled", "unstarted"):
        task.cancel()
    await asyncio.wait([task])
    await asyncio.sleep(0)

    assert ran == ([] if ending == "unstarted" else ["ran"])
    assert ended == ["ended"]
    assert not state._background_tasks
    if ending == "raised":
        assert isinstance(task.exception(), RuntimeError)
    else:
        assert task.cancelled() == (ending != "done")


async def test_startTask_startRaises_workNeverRuns() -> None:
    def _track(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("no task")

    runtime = ServerCollectionRuntime(State(), track=_track)
    ran: list[str] = []
    ended: list[str] = []

    async def _work() -> None:
        ran.append("ran")

    work = _work()
    with pytest.raises(RuntimeError, match="no task"):
        runtime.start_task("job-1", work, on_end=lambda: ended.append("ended"))
    await asyncio.sleep(0)

    assert inspect.getcoroutinestate(work) == inspect.CORO_CREATED  # still the caller's to close
    work.close()
    assert ran == ended == []


async def _awaiting(pending: PendingIngest) -> IngestOutcome:
    return await pending


def _setup(
    tmp_path: Path, hook: Any, *, cancel_if_unstarted: bool = True
) -> tuple[ServerCollectionRuntime, State, JobIngest]:
    state = State()
    state._background_tasks = set()
    state.job_store = JobStore(tmp_path / "jobs.json")
    state.ingest_pipeline = hook
    job = state.job_store.create(namespace="default", collection="docs")
    runtime = ServerCollectionRuntime(state, track=functools.partial(_track_background_task, state))
    command = IngestCommand(collection="docs", ingested_by="http", path_kind="any", path="docs")
    ingest = JobIngest(job.job_id, "default", ResolvedIngest(command, str(tmp_path)), cancel_if_unstarted)
    return runtime, state, ingest


@pytest.mark.parametrize(
    ("cancel_if_unstarted", "status"), [(True, JobStatus.CANCELLED), (False, JobStatus.PENDING)]
)
async def test_cancelledBeforeFirstStep_releasesLockAndSlot(
    tmp_path: Path, cancel_if_unstarted: bool, status: JobStatus
) -> None:
    ran: list[str] = []

    async def _hook(*_args: Any, **_kwargs: Any) -> None:
        ran.append("ran")

    runtime, state, ingest = _setup(tmp_path, _hook, cancel_if_unstarted=cancel_if_unstarted)
    lock = asyncio.Lock()
    await lock.acquire()
    slot = runtime.reserve_ingest_slot()
    assert slot is not None

    pending = runtime.run_ingest(ingest, lock)
    runtime.start_tracked(slot, _awaiting(pending), ingest=pending)
    (task,) = state._background_tasks
    task.cancel()
    await asyncio.wait([task])
    await asyncio.sleep(0)

    assert ran == []
    assert not lock.locked()
    assert state.ingest_admission._active == 0
    assert state.job_store.get(ingest.job_id).status == status


async def test_startedIngest_releaseIsNotRepeatedByTheRuntime(tmp_path: Path) -> None:
    async def _hook(*_args: Any, **_kwargs: Any) -> None:
        pass

    runtime, state, ingest = _setup(tmp_path, _hook)
    lock = asyncio.Lock()
    await lock.acquire()
    slot = runtime.reserve_ingest_slot()
    assert slot is not None
    pending = runtime.run_ingest(ingest, lock)
    outcomes: list[IngestOutcome] = []

    async def _work() -> None:
        outcomes.append(await pending)
        await lock.acquire()  # another holder

    runtime.start_tracked(slot, _work(), ingest=pending)
    (task,) = state._background_tasks
    await task
    await asyncio.sleep(0)

    assert outcomes == [IngestOutcome(done=True, ingested_files=[])]
    assert lock.locked()


async def test_cancelledWhilePreparing_releasesLockSlotAndCancelsJob(tmp_path: Path) -> None:
    """The work that wraps the ingest is cancelled before it reaches the ingest (an add starting its observer)."""
    ran: list[str] = []
    preparing = asyncio.Event()

    async def _hook(*_args: Any, **_kwargs: Any) -> None:
        ran.append("ran")

    runtime, state, ingest = _setup(tmp_path, _hook)
    lock = asyncio.Lock()
    await lock.acquire()
    slot = runtime.reserve_ingest_slot()
    assert slot is not None
    pending = runtime.run_ingest(ingest, lock)

    async def _work() -> None:
        preparing.set()
        await asyncio.Event().wait()
        await pending

    runtime.start_tracked(slot, _work(), ingest=pending)
    (task,) = state._background_tasks
    await preparing.wait()
    assert lock.locked()
    task.cancel()
    await asyncio.wait([task])
    await asyncio.sleep(0)

    assert ran == []
    assert not lock.locked()
    assert state.ingest_admission._active == 0
    assert state.job_store.get(ingest.job_id).status == JobStatus.CANCELLED


async def test_partlyWiredState_endsTheJobAndReleasesTheLock(tmp_path: Path) -> None:
    """Without everything ``IngestService`` is built from, the job still ends and the handed lock is released."""
    runtime, state, ingest = _setup(tmp_path, None)
    state.search_store = state.embedder_cache = state.config = object()
    state.pipeline = MagicMock(warmup_models=AsyncMock())
    lock = asyncio.Lock()
    await lock.acquire()

    await runtime.run_ingest(ingest, lock)

    assert state.job_store.get(ingest.job_id).status == JobStatus.DONE
    assert not lock.locked()
