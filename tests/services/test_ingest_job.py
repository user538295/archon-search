"""The ingest job task: claim, run, finish, the handed lock and the job's error text (S28, S46)."""
from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from archon_search._types import FILE_TOO_LARGE_CODE, IngestTooManyFilesError
from archon_search.embedder_cache import (
    EMBEDDER_NOT_READY_DETAIL,
    EmbedderNotReadyError,
)
from archon_search.jobs.model import JobStatus
from archon_search.jobs.store import JobStore
from archon_search.services.collection_runtime import JobIngest
from archon_search.services.ingest_command import (
    IngestCommand,
    ItemResult,
    ResolvedIngest,
)
from archon_search.services.ingest_job import (
    INGEST_FAILED_DETAIL,
    IngestExecutor,
    run_ingest_job,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import (
    COLLECTION_UNAVAILABLE_DETAIL,
    CollectionOwnershipError,
    StoreBusyError,
)

_SECRET = "/srv/secret/store.lance"


def _job(tmp_path: Path) -> tuple[JobStore, JobIngest]:
    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create(namespace="default", collection="docs")
    command = IngestCommand(collection="docs", ingested_by="http", path_kind="any", path=str(tmp_path))
    return store, JobIngest(job.job_id, "default", ResolvedIngest(command, str(tmp_path)), cancel_if_unstarted=False)


async def _held_lock() -> asyncio.Lock:
    lock = asyncio.Lock()
    await lock.acquire()
    return lock


async def _run(
    store: JobStore, ingest: JobIngest, lock: asyncio.Lock | None, execute: Any, *, locks_per_write: bool = False
) -> None:
    await run_ingest_job(ingest, lock, IngestExecutor(locks_per_write, execute), job_store=store, pipeline=None)


@pytest.mark.parametrize("locks_per_write", [True, False], ids=["run", "hook"])
@pytest.mark.parametrize(
    ("raised", "status"),
    [(None, JobStatus.DONE), (RuntimeError(), JobStatus.FAILED), (asyncio.CancelledError(), JobStatus.CANCELLED)],
    ids=["done", "failed", "cancelled"],
)
async def test_runIngestJob_claimRunFinish_releasesLock(
    tmp_path: Path, raised: BaseException | None, status: JobStatus, locks_per_write: bool
) -> None:
    store, ingest = _job(tmp_path)
    lock = await _held_lock()
    seen: list[tuple[JobStatus, bool]] = []

    async def execute(run: JobIngest) -> Sequence[ItemResult]:
        seen.append((store.get(run.job_id).status, lock.locked()))
        if raised is not None:
            raise raised
        return []

    if isinstance(raised, asyncio.CancelledError):
        with pytest.raises(asyncio.CancelledError):
            await _run(store, ingest, lock, execute, locks_per_write=locks_per_write)
    else:
        await _run(store, ingest, lock, execute, locks_per_write=locks_per_write)

    assert seen == [(JobStatus.RUNNING, not locks_per_write)]
    assert store.get(ingest.job_id).status == status
    assert not lock.locked()


async def test_runIngestJob_claimRunFinish_releasesLock_unstarted(tmp_path: Path) -> None:
    """A job cancelled before the task starts runs nothing."""
    store, ingest = _job(tmp_path)
    store.transition(ingest.job_id, {JobStatus.PENDING}, JobStatus.CANCELLING)
    lock = await _held_lock()

    async def execute(run: JobIngest) -> Sequence[ItemResult]:
        pytest.fail("nothing may run")

    await _run(store, ingest, lock, execute)

    assert store.get(ingest.job_id).status == JobStatus.CANCELLED
    assert not lock.locked()


@pytest.mark.parametrize(
    ("raised", "error"),
    [
        (ServiceError(ServiceErrorKind.VALIDATION, IngestTooManyFilesError(7).detail), IngestTooManyFilesError(7).detail),
        (ServiceError(ServiceErrorKind.PATH_NOT_FOUND, "path does not exist: ~/x"), "path does not exist: ~/x"),
        (ServiceError(ServiceErrorKind.COLLECTION_UNAVAILABLE), COLLECTION_UNAVAILABLE_DETAIL),
        (ServiceError(ServiceErrorKind.EMBEDDER_NOT_READY), EMBEDDER_NOT_READY_DETAIL),
        (ServiceError(ServiceErrorKind.STORE_BUSY), INGEST_FAILED_DETAIL),
        (EmbedderNotReadyError(_SECRET), EMBEDDER_NOT_READY_DETAIL),
        (CollectionOwnershipError("docs", "default"), COLLECTION_UNAVAILABLE_DETAIL),
        (IngestTooManyFilesError(7), IngestTooManyFilesError(7).detail),
        (StoreBusyError(timeout_s=1.0), INGEST_FAILED_DETAIL),
        (FileNotFoundError(_SECRET), INGEST_FAILED_DETAIL),
    ],
)
async def test_runIngestJob_errorTextPerRefusal(tmp_path: Path, raised: Exception, error: str) -> None:
    store, ingest = _job(tmp_path)

    async def execute(run: JobIngest) -> Sequence[ItemResult]:
        raise raised

    await _run(store, ingest, None, execute)

    job = store.get(ingest.job_id)
    assert (job.status, job.error) == (JobStatus.FAILED, error)


async def test_jobResult_listsEveryNotOkItem_absentWhenAllAdded(tmp_path: Path) -> None:
    async def result_of(items: list[ItemResult]) -> dict:
        store, ingest = _job(tmp_path)

        async def execute(run: JobIngest) -> Sequence[ItemResult]:
            return items

        await _run(store, ingest, None, execute)
        return store.get(ingest.job_id).result

    added = ItemResult("a", "/a", "ok", 1, warnings=["w"])
    not_added = [
        ItemResult(f"d{n}", f"/d{n}", "error", 0, error="no text to index") for n in range(200)
    ] + [ItemResult("", "/c", "error", 0, code=FILE_TOO_LARGE_CODE, error="too large")]

    assert await result_of([added, *not_added]) == {
        "warnings": ["w"],
        "file_results": [
            {"doc_id": i.doc_id, "source_path": i.source_path, "status": "error", "code": i.code, "error": i.error}
            for i in not_added
        ],
    }
    assert await result_of([added]) == {"warnings": ["w"]}
