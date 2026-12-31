"""The server's collection runtime port: the held lock, the job and the slot when the ingest never starts."""
from __future__ import annotations

import asyncio
import functools
from pathlib import Path
from typing import Any

import pytest
from starlette.datastructures import State

from archon_search.jobs.store import JobStore
from archon_search.server._collection_runtime import ServerCollectionRuntime
from archon_search.server.routes_jobs import _track_background_task
from archon_search.services.collection_runtime import (
    AddedFolderIngest,
    IngestOutcome,
    PendingIngest,
)
from archon_search.types import JobStatus


async def _awaiting(pending: PendingIngest) -> IngestOutcome:
    return await pending


def _setup(tmp_path: Path, prepare_ingest: Any) -> tuple[ServerCollectionRuntime, State, AddedFolderIngest]:
    state = State()
    state._background_tasks = set()
    state.job_store = JobStore(tmp_path / "jobs.json")
    job = state.job_store.create(namespace="default", collection="docs")
    runtime = ServerCollectionRuntime(
        state, prepare_ingest=prepare_ingest, track=functools.partial(_track_background_task, state)
    )
    ingest = AddedFolderIngest(
        job_id=job.job_id,
        collection="docs",
        submitted_path="docs",
        resolved_path=str(tmp_path),
        ingested_by="http",
        namespace="default",
    )
    return runtime, state, ingest


async def test_cancelledBeforeFirstStep_releasesLockSlotAndCancelsJob(tmp_path: Path) -> None:
    ran: list[str] = []

    async def _ingest(_on_file_complete: Any) -> None:
        ran.append("ran")

    runtime, state, ingest = _setup(tmp_path, lambda _ingest_request, _lock: _ingest)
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
    assert state.job_store.get(ingest.job_id).status == JobStatus.CANCELLED


async def test_startedIngest_keepsTheLockItDoesNotRelease(tmp_path: Path) -> None:
    async def _ingest(on_file_complete: Any) -> None:
        on_file_complete(tmp_path / "doc.md")

    runtime, state, ingest = _setup(tmp_path, lambda _ingest_request, _lock: _ingest)
    lock = asyncio.Lock()
    await lock.acquire()
    slot = runtime.reserve_ingest_slot()
    assert slot is not None

    pending = runtime.run_ingest(ingest, lock)
    runtime.start_tracked(slot, _awaiting(pending), ingest=pending)
    (task,) = state._background_tasks
    outcome = await task
    await asyncio.sleep(0)

    # The job was never claimed: not DONE, and the files reported so far are still returned.
    assert outcome == IngestOutcome(done=False, ingested_files=[str(tmp_path / "doc.md")])

    # The ingest task owns the release: the runtime must not release an acquisition someone else may hold by now.
    assert lock.locked()


async def test_cancelledWhilePreparing_releasesLockSlotAndCancelsJob(tmp_path: Path) -> None:
    """The work that wraps the ingest is cancelled before it reaches the ingest (an add starting its observer)."""
    ran: list[str] = []
    preparing = asyncio.Event()

    async def _ingest(_on_file_complete: Any) -> None:
        ran.append("ran")

    runtime, state, ingest = _setup(tmp_path, lambda _ingest_request, _lock: _ingest)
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


def test_buildFailure_raisesFromRunIngest(tmp_path: Path) -> None:
    def _prepare(ingest: AddedFolderIngest, lock: asyncio.Lock) -> Any:
        raise ValueError("bad request model")

    runtime, _state, ingest = _setup(tmp_path, _prepare)

    with pytest.raises(ValueError, match="bad request model"):
        runtime.run_ingest(ingest, asyncio.Lock())
