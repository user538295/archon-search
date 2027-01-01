"""Create a collection's job under the collection lock (``services/collection_job.py``)."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from archon_search import constants
from archon_search.collection_meta import CollectionMeta
from archon_search.jobs.store import JobStore
from archon_search.services.collection_job import create_collection_job
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import (
    STORE_SCHEMA_VERSION,
    CollectionLockNotHeldError,
    SearchStore,
)
from archon_search.types import JobStatus, ReindexJob

_SHORT_LOCK_TIMEOUT_S = 0.01
_STEP_TIMEOUT_S = 5


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[SearchStore]:
    store = SearchStore(str(tmp_path / "search"))
    await store.connect()
    try:
        await store.update_collection_meta(
            CollectionMeta(name="docs", namespace="owner", schema_version=STORE_SCHEMA_VERSION)
        )
        yield store
    finally:
        await store.disconnect()


def _pass(meta: CollectionMeta) -> None:
    return None


def _refuse(meta: CollectionMeta) -> None:
    raise ServiceError(ServiceErrorKind.COLLECTION_CONFLICT, "already running")


def _failing_create(meta: CollectionMeta) -> ReindexJob:
    raise OSError("disk")


async def _create(
    store: SearchStore, jobs: JobStore, namespace: str = "owner", **overrides: object
) -> ReindexJob | None:
    arguments = {
        "job_store": jobs,
        "log_context": "test",
        "refuse_duplicate": _pass,
        "create_job": lambda _meta: jobs.create_reindex("docs", namespace=namespace),
        "pointer_field": "reindex_job_id",
    } | overrides
    return await asyncio.wait_for(
        create_collection_job(store, "docs", namespace, **arguments), timeout=_STEP_TIMEOUT_S
    )


async def test_createUnderLock_refusalOrder_busyAndNotVisible(
    store: SearchStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobStore(tmp_path / "jobs.json")
    lock = store.lock_for("docs")

    await lock.acquire()  # held by another write
    try:
        # Not visible, then a duplicate: both answered before any lock wait, in that order.
        assert await _create(store, jobs, "intruder", refuse_duplicate=_refuse) is None
        with pytest.raises(ServiceError) as raised:
            await _create(store, jobs, refuse_duplicate=_refuse)
        assert (raised.value.kind, raised.value.detail) == (ServiceErrorKind.COLLECTION_CONFLICT, "already running")

        monkeypatch.setattr(constants, "INGEST_LOCK_TIMEOUT_S", _SHORT_LOCK_TIMEOUT_S)
        with pytest.raises(ServiceError) as raised:
            await _create(store, jobs)
        assert raised.value.kind is ServiceErrorKind.STORE_BUSY
    finally:
        lock.release()

    # The duplicate guard runs again under the lock.
    seen: list[bool] = []

    def refuse_second_read(meta: CollectionMeta) -> None:
        seen.append(lock.locked())
        if len(seen) == 2:
            _refuse(meta)

    with pytest.raises(ServiceError):
        await _create(store, jobs, refuse_duplicate=refuse_second_read)
    assert seen == [False, True]
    assert not lock.locked()

    with pytest.raises(ServiceError) as raised:
        await _create(store, jobs, create_job=_failing_create)
    assert (raised.value.kind, raised.value.detail) == (ServiceErrorKind.JOB_STORE_WRITE_FAILED, "internal error")
    assert not lock.locked()
    assert jobs.list() == []

    # A row dropped while the call waited on the lock: not visible, and the lock entry is discarded after the release.
    monkeypatch.setattr(constants, "INGEST_LOCK_TIMEOUT_S", _STEP_TIMEOUT_S)
    row = await store.get_collection_meta("docs", namespace="owner")
    monkeypatch.setattr(store, "get_collection_meta", AsyncMock(side_effect=[row, None]))
    assert await _create(store, jobs) is None
    assert jobs.list() == []
    assert store.lock_for("docs") is not lock


async def test_createUnderLock_pointerWriteFailure_bestEffortAndFatal(
    store: SearchStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    jobs = JobStore(tmp_path / "jobs.json")
    lock = store.lock_for("docs")
    write_error = OSError("disk")
    monkeypatch.setattr(store, "update_collection_meta", AsyncMock(side_effect=write_error))

    # Best-effort: the job is returned and the failed write is logged.
    with caplog.at_level(logging.WARNING, logger="archon_search.services.collection_job"):
        job = await _create(store, jobs)
    assert job is not None
    assert [r.exc_info[1] for r in caplog.records if r.exc_info] == [write_error]
    assert not lock.locked()

    # Fatal: the caller's hook sees the job and the failure, then the request is refused.
    unrecorded: list[tuple[str, Exception]] = []
    with pytest.raises(ServiceError) as raised:
        await _create(
            store, jobs, on_pointer_write_failure=lambda job, error: unrecorded.append((job.job_id, error))
        )
    assert (raised.value.kind, raised.value.detail) == (ServiceErrorKind.JOB_STORE_WRITE_FAILED, "internal error")
    assert [(job_id, error is write_error) for job_id, error in unrecorded] == [(jobs.list()[-1].job_id, True)]
    assert not lock.locked()

    # A lock that is not held is a bug, never a failed write: it propagates and the job, which nothing runs, ends.
    monkeypatch.setattr(store, "update_collection_meta", AsyncMock(side_effect=CollectionLockNotHeldError("docs")))
    before = {job.job_id for job in jobs.list()}
    with pytest.raises(CollectionLockNotHeldError):
        await _create(store, jobs, on_pointer_write_failure=lambda job, error: unrecorded.append((job.job_id, error)))
    [orphan] = [job for job in jobs.list() if job.job_id not in before]
    assert orphan.status is JobStatus.FAILED
    assert len(unrecorded) == 1
    assert not lock.locked()
