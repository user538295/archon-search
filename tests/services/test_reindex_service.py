"""``ReindexService.reindex_metadata``: visibility, refusals and what happens when the job's task does not run."""
from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncIterator, Callable, Coroutine
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from archon_search import constants as _constants
from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.jobs.store import JobStore
from archon_search.services.authz import AuthIdentity
from archon_search.services.reindex_service import (
    METADATA_REINDEX_FAILED_DETAIL,
    MetadataReindexCommand,
    ReindexService,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import SearchStore
from archon_search.types import JobStatus
from tests._job_store_faults import failing_job_writes

_NAME = "docs"
_CALLER = AuthIdentity(namespace="default", admin=False)
_COMMAND = MetadataReindexCommand(_NAME, dry_run=False, normalize_timestamps=True)


class _Runtime:
    """The one ``CollectionRuntime`` method the refresh uses: records the work, which a test runs or drops."""

    def __init__(self) -> None:
        self.started: list[tuple[str, Coroutine[Any, Any, object], Callable[[], None]]] = []
        self.refused: list[Coroutine[Any, Any, object]] = []
        self.error: Exception | None = None

    def start_task(self, job_id: str, work: Coroutine[Any, Any, object], *, on_end: Callable[[], None]) -> None:
        if self.error is not None:
            self.refused.append(work)
            raise self.error
        self.started.append((job_id, work, on_end))


class _Env:
    def __init__(self, store: SearchStore, tmp_path: Path) -> None:
        self.store = store
        self.job_store = JobStore(tmp_path / "jobs.json")
        self.runtime = _Runtime()
        self.service = ReindexService(
            store, SearchConfig(), self.job_store, self.runtime, pipeline=None, embedder_cache=None, state_store=None
        )

    async def row(self) -> CollectionMeta:
        meta = await self.store.get_collection_meta(_NAME, namespace="default")
        assert meta is not None
        return meta

    async def refused(self) -> ServiceError:
        """Refresh, expecting a refusal that leaves the jobs and the row as they were and starts nothing."""
        jobs, row = self.job_store.list(), await self.row()
        with pytest.raises(ServiceError) as excinfo:
            await self.service.reindex_metadata(_COMMAND, _CALLER)
        assert self.job_store.list() == jobs
        assert await self.row() == row
        assert self.runtime.started == []
        return excinfo.value


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[_Env]:
    store = SearchStore(tmp_path / "db")
    await store.connect()
    try:
        await store.update_collection_meta(CollectionMeta(name=_NAME, namespace="default"))
        yield _Env(store, tmp_path)
    finally:
        await store.disconnect()


async def test_refresh_refusals_alreadyRunningBusyNotRecorded_nothingChanged(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = AuthIdentity(namespace="tenant", admin=True)
    assert await env.service.reindex_metadata(_COMMAND, other) is None
    assert await env.service.reindex_metadata(MetadataReindexCommand("nowhere", False, True), _CALLER) is None
    assert env.job_store.list() == []

    with failing_job_writes():
        error = await env.refused()
    assert (error.kind, error.detail) == (ServiceErrorKind.JOB_STORE_WRITE_FAILED, "internal error")

    monkeypatch.setattr(_constants, "INGEST_LOCK_TIMEOUT_S", 0.01)
    async with env.store.lock_for(_NAME):
        error = await env.refused()
    assert error.kind is ServiceErrorKind.STORE_BUSY

    running = env.job_store.create_metadata_reindex(_NAME, "default")
    row = await env.row()
    row.metadata_reindex_job_id = running.job_id
    await env.store.update_collection_meta(row)
    error = await env.refused()
    assert (error.kind, error.detail) == (
        ServiceErrorKind.COLLECTION_CONFLICT,
        "metadata reindex already in progress for this collection",
    )


@pytest.mark.parametrize("status", [JobStatus.PENDING, JobStatus.RUNNING, JobStatus.CANCELLING])
async def test_writingRefresh_besideActiveReindex_storeBusy_previewAccepted(env: _Env, status: JobStatus) -> None:
    reindex = env.job_store.create_reindex(_NAME, namespace="default")
    env.job_store.update(reindex.job_id, status=status)
    row = await env.row()
    row.reindex_job_id = reindex.job_id
    await env.store.update_collection_meta(row)

    assert (await env.refused()).kind is ServiceErrorKind.STORE_BUSY

    preview = await env.service.reindex_metadata(MetadataReindexCommand(_NAME, True, True), _CALLER)
    assert preview is not None and preview.status is JobStatus.RUNNING

    env.job_store.update(reindex.job_id, status=JobStatus.DONE)
    job = await env.service.reindex_metadata(_COMMAND, _CALLER)
    assert job is not None and job.status is JobStatus.RUNNING
    for _job_id, work, _on_end in env.runtime.started:
        work.close()


async def test_refresh_taskNotStarted_workClosed_jobFailed_pointerCleared(env: _Env) -> None:
    env.runtime.error = RuntimeError("no loop")

    with pytest.raises(ServiceError) as excinfo:
        await env.service.reindex_metadata(_COMMAND, _CALLER)

    assert excinfo.value.kind is ServiceErrorKind.JOB_STORE_WRITE_FAILED
    [work] = env.runtime.refused
    assert inspect.getcoroutinestate(work) == inspect.CORO_CLOSED
    [job] = env.job_store.list()
    assert (job.status, job.error) == (JobStatus.FAILED, METADATA_REINDEX_FAILED_DETAIL)
    assert (await env.row()).metadata_reindex_job_id is None


@pytest.mark.parametrize("ran", [False, True], ids=["before_first_step", "mid_run"])
async def test_refresh_taskCancelled_failsTheJobOnlyWhenItNeverRan(env: _Env, ran: bool) -> None:
    job = await env.service.reindex_metadata(_COMMAND, _CALLER)
    assert job.status is JobStatus.RUNNING
    [(job_id, work, on_end)] = env.runtime.started
    assert job_id == job.job_id

    entered = asyncio.Event()

    async def hang(*_args: object, **_kwargs: object) -> None:
        entered.set()
        await asyncio.Event().wait()

    with patch.object(env.store, "reindex_metadata", hang):
        task = asyncio.create_task(work)
        if ran:
            await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    on_end()

    # A run cut off by a shutdown stays RUNNING for the next start to fail as ``process_restart``.
    assert env.job_store.get(job_id).status is (JobStatus.RUNNING if ran else JobStatus.FAILED)
