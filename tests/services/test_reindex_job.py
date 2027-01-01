"""The job of ``ReindexService.reindex`` over mocked collaborators: what it does on every way a run can end — the
model switch, the terminal status and counts, the meta pointer, and cancels that land at each step."""
from __future__ import annotations

import asyncio
import itertools
import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from archon_search._types import IngestResult
from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.constants import DEFAULT_NAMESPACE
from archon_search.embedder_cache import (
    EMBEDDER_NOT_READY_DETAIL,
    EmbedderNotReadyError,
)
from archon_search.jobs.store import JobStore
from archon_search.server.app import create_app
from archon_search.services.reindex_service import (
    REINDEX_FAILED_DETAIL,
    ReindexService,
)
from archon_search.types import IngestJob, JobStatus, ReindexJob
from tests._collection_lock_stub import with_locked_collection_meta
from tests._internal_error_leak import assert_logged_with_traceback

#: The counts of a run whose mocked folder ingest reports no file.
_NO_FILES = {"unit": "files", "succeeded": 0, "failed": 0}
_SECRET_PATH = "/very/secret/internal/path/store.lance"


async def _run_job(
    job: ReindexJob,
    job_store: Any,
    search_store: Any,
    embedder_cache: Any,
    pipeline: Any,
    folder: Path | None,
    config: SearchConfig | None = None,
) -> None:
    """Run the body of *job*, a reindex of *folder*."""
    service = ReindexService(
        search_store,
        config if config is not None else SearchConfig(),
        job_store,
        MagicMock(),
        pipeline=pipeline,
        embedder_cache=embedder_cache,
    )
    await service._run_reindex(job, None if folder is None else str(folder))


def _cancel_job(job_store: JobStore, job_id: str) -> None:
    """Simulate DELETE /jobs/{id} on an active job: PENDING/RUNNING -> CANCELLING."""
    cancelled = job_store.transition(job_id, {JobStatus.PENDING, JobStatus.RUNNING}, JobStatus.CANCELLING)
    assert cancelled is not None, "precondition: the simulated DELETE must move the job to CANCELLING"


def _fail_running_persist(job_store: JobStore, job_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every persist of *job_id* as RUNNING raise OSError, as a full disk would; other writes succeed."""
    real_write = job_store._write_atomic

    def _write() -> None:
        current = job_store.get(job_id)
        if current is not None and current.status == JobStatus.RUNNING:
            raise OSError("disk full")
        real_write()

    monkeypatch.setattr(job_store, "_write_atomic", _write)


# ---------------------------------------------------------------------------
# promotion of a pending model
# ---------------------------------------------------------------------------


def _make_reindex_job(
    job_id: str = "job-reindex-1",
    target_embedding_model: str | None = "model-B",
    status: JobStatus = JobStatus.PENDING,
    namespace: str = DEFAULT_NAMESPACE,
) -> ReindexJob:
    return ReindexJob(
        job_id=job_id,
        status=status,
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
        target_embedding_model=target_embedding_model,
        namespace=namespace,
        collection="col",
    )


def _make_collection_meta(
    name: str = "col",
    active_embedding_model: str = "model-A",
    pending_embedding_model: str | None = None,
    needs_reindex: bool = False,
    reindex_job_id: str | None = "job-reindex-1",
    namespace: str = DEFAULT_NAMESPACE,
) -> CollectionMeta:
    return CollectionMeta(
        name=name,
        active_embedding_model=active_embedding_model,
        pending_embedding_model=pending_embedding_model,
        needs_reindex=needs_reindex,
        reindex_job_id=reindex_job_id,
        namespace=namespace,
    )


def _make_mocks(
    job: ReindexJob,
    meta: CollectionMeta,
    ingest_raises: Exception | None = None,
    embedder_raises: Exception | None = None,
) -> tuple:
    """Return (job_store, search_store, embedder_cache, pipeline) mocks."""
    job_store = MagicMock(spec=JobStore)
    job_store.get.return_value = job
    job_store.transition.return_value = replace(job, status=JobStatus.RUNNING)
    job_store.update.return_value = None

    search_store = MagicMock()
    search_store.get_collection_meta = AsyncMock(return_value=meta)
    with_locked_collection_meta(search_store)
    search_store.update_collection_meta = AsyncMock(return_value=None)

    fake_embedder = MagicMock()
    embedder_cache = MagicMock()
    if embedder_raises:
        embedder_cache.get_or_load = AsyncMock(side_effect=embedder_raises)
    else:
        embedder_cache.get_or_load = AsyncMock(return_value=fake_embedder)

    pipeline = MagicMock()
    if ingest_raises:
        pipeline.ingest_directory = AsyncMock(side_effect=ingest_raises)
    else:
        pipeline.ingest_directory = AsyncMock(return_value=[])

    return job_store, search_store, embedder_cache, pipeline


@pytest.mark.anyio
async def test_reindex_job_promotes_active_on_success(tmp_path: Path) -> None:
    """After successful reindex: active=target_model, pending=None, needs_reindex=False."""

    job = _make_reindex_job(target_embedding_model="model-B")
    meta = _make_collection_meta(
        active_embedding_model="model-A",
        pending_embedding_model="model-B",
        needs_reindex=True,
    )
    job_store, search_store, embedder_cache, pipeline = _make_mocks(job, meta)

    await _run_job(job, job_store, search_store, embedder_cache, pipeline, tmp_path)

    # update_collection_meta was called; inspect the meta that was written
    assert search_store.update_collection_meta.called
    written_meta: CollectionMeta = search_store.update_collection_meta.call_args[0][0]
    assert written_meta.active_embedding_model == "model-B"
    assert written_meta.pending_embedding_model is None
    assert written_meta.needs_reindex is False
    assert written_meta.reindex_job_id is None

    # job was marked DONE
    job_store.update.assert_called_with(job.job_id, status=JobStatus.DONE, result=_NO_FILES)


@pytest.mark.anyio
async def test_reindex_job_no_source_dir_skips_scan_and_completes() -> None:
    """S22: a meta-only collection (collection_path=None) must NOT scan the CWD.

    The reindex is a data-only no-op: ``ingest_directory`` is never called (which
    with the old empty-path would have walked the entire server CWD), and even when
    a target model is set the active model is NOT promoted over un-re-embedded
    vectors. The job still reaches DONE so ``reindex --wait`` exits 0.
    """

    job = _make_reindex_job(target_embedding_model="model-B")
    meta = _make_collection_meta(
        active_embedding_model="model-A",
        pending_embedding_model="model-B",
        needs_reindex=True,
    )
    job_store, search_store, embedder_cache, pipeline = _make_mocks(job, meta)

    await _run_job(job, job_store, search_store, embedder_cache, pipeline, None)

    # The directory scan was skipped entirely — the core of the S22 fix.
    pipeline.ingest_directory.assert_not_called()

    # Model NOT promoted (vectors were never re-embedded); only reindex_job_id cleared.
    written_meta: CollectionMeta = search_store.update_collection_meta.call_args[0][0]
    assert written_meta.active_embedding_model == "model-A"
    assert written_meta.pending_embedding_model == "model-B"
    assert written_meta.needs_reindex is True
    assert written_meta.reindex_job_id is None

    # Job completes DONE so the CLI --wait exits 0 with a completion message.
    job_store.update.assert_called_with(job.job_id, status=JobStatus.DONE, result=_NO_FILES)


@pytest.mark.anyio
async def test_reindex_job_preserves_active_on_failure(tmp_path: Path) -> None:
    """When ingest_directory raises, active_embedding_model is left unchanged."""

    job = _make_reindex_job(target_embedding_model="model-B")
    meta = _make_collection_meta(active_embedding_model="model-A")
    job_store, search_store, embedder_cache, pipeline = _make_mocks(
        job, meta, ingest_raises=RuntimeError("ingest boom")
    )
    # Return the same meta on success-path fetch
    search_store.get_collection_meta = AsyncMock(return_value=meta)
    with_locked_collection_meta(search_store)

    await _run_job(job, job_store, search_store, embedder_cache, pipeline, tmp_path)

    written_meta: CollectionMeta = search_store.update_collection_meta.call_args[0][0]
    assert written_meta.active_embedding_model == "model-A"
    assert written_meta.reindex_job_id is None

    # job was marked FAILED
    update_calls = [str(c) for c in job_store.update.call_args_list]
    assert any("FAILED" in c for c in update_calls)


@pytest.mark.anyio
async def test_reindex_job_writes_collection_meta_before_job_done(tmp_path: Path) -> None:
    """CollectionMeta write must precede the DONE job_store.update."""

    call_order: list[str] = []

    job = _make_reindex_job(target_embedding_model="model-B")
    meta = _make_collection_meta(active_embedding_model="model-A")
    job_store, search_store, embedder_cache, pipeline = _make_mocks(job, meta)

    async def track_meta_write(m: CollectionMeta, **_kwargs: object) -> None:
        call_order.append("meta_write")

    def track_job_update(job_id: str, **kwargs: object) -> None:
        call_order.append(f"job_update:{kwargs.get('status')}")

    search_store.update_collection_meta = AsyncMock(side_effect=track_meta_write)
    job_store.update.side_effect = track_job_update

    await _run_job(job, job_store, search_store, embedder_cache, pipeline, tmp_path)

    meta_idx = call_order.index("meta_write")
    done_idx = call_order.index(f"job_update:{JobStatus.DONE}")
    assert meta_idx < done_idx, f"Expected meta write before DONE, got order: {call_order}"


@pytest.mark.anyio
async def test_reindex_job_uses_target_model_from_job(tmp_path: Path) -> None:
    """embedder_cache is called with target_embedding_model from the job."""

    job = _make_reindex_job(target_embedding_model="model-X")
    meta = _make_collection_meta(active_embedding_model="model-A")
    job_store, search_store, embedder_cache, pipeline = _make_mocks(job, meta)

    await _run_job(job, job_store, search_store, embedder_cache, pipeline, tmp_path)

    embedder_cache.get_or_load.assert_called_once_with("model-X")


@pytest.mark.anyio
async def test_reindex_job_concurrent_patch_preserves_new_pending(tmp_path: Path) -> None:
    """Simulate concurrent PATCH that changes pending to model-C while reindex runs.

    After reindex of model-B: active=B, pending=C, needs_reindex=True (unchanged from PATCH).
    """

    job = _make_reindex_job(target_embedding_model="model-B")
    # Initial meta at job start
    initial_meta = _make_collection_meta(
        active_embedding_model="model-A",
        pending_embedding_model="model-B",
        needs_reindex=True,
    )
    # Meta as it appears when read on success-path (concurrent PATCH happened)
    concurrent_meta = _make_collection_meta(
        active_embedding_model="model-A",
        pending_embedding_model="model-C",
        needs_reindex=True,
    )
    job_store, search_store, embedder_cache, pipeline = _make_mocks(job, initial_meta)
    # First call returns initial_meta (for embedder resolution in data-only path, not needed here)
    # success-path read returns concurrent_meta
    search_store.get_collection_meta = AsyncMock(return_value=concurrent_meta)
    with_locked_collection_meta(search_store)

    await _run_job(job, job_store, search_store, embedder_cache, pipeline, tmp_path)

    written_meta: CollectionMeta = search_store.update_collection_meta.call_args[0][0]
    # active promoted to B (we completed the reindex for B)
    assert written_meta.active_embedding_model == "model-B"
    # pending=C and needs_reindex=True are preserved (concurrent PATCH set them)
    assert written_meta.pending_embedding_model == "model-C"
    assert written_meta.needs_reindex is True


@pytest.mark.anyio
async def test_reindex_job_after_patch_revert_promotes_active_clears_needs_reindex(
    tmp_path: Path,
) -> None:
    """Simulate revert (pending=None, needs_reindex=False) — after reindex: active=B, pending=None, needs_reindex=False."""

    job = _make_reindex_job(target_embedding_model="model-B")
    # Success-path meta: pending reverted to None
    reverted_meta = _make_collection_meta(
        active_embedding_model="model-A",
        pending_embedding_model=None,
        needs_reindex=False,
    )
    job_store, search_store, embedder_cache, pipeline = _make_mocks(job, reverted_meta)
    search_store.get_collection_meta = AsyncMock(return_value=reverted_meta)
    with_locked_collection_meta(search_store)

    await _run_job(job, job_store, search_store, embedder_cache, pipeline, tmp_path)

    written_meta: CollectionMeta = search_store.update_collection_meta.call_args[0][0]
    assert written_meta.active_embedding_model == "model-B"
    assert written_meta.pending_embedding_model is None
    assert written_meta.needs_reindex is False


@pytest.mark.anyio
async def test_reindex_job_data_only_resolves_default_model_for_unpinned_collection(
    tmp_path: Path,
) -> None:
    """A collection pinning no model re-embeds with config.embedding_model, not "".

    ``active_embedding_model`` defaults to "" meaning "use the global default"
    (``resolve_active_model``). Passing "" straight to the cache would build an
    embedder for an empty model name instead of the model the collection searches with.
    """

    job = _make_reindex_job(target_embedding_model=None)
    meta = _make_collection_meta(active_embedding_model="")
    job_store, search_store, embedder_cache, pipeline = _make_mocks(job, meta)
    config = SearchConfig()

    await _run_job(job, job_store, search_store, embedder_cache, pipeline, tmp_path, config)

    embedder_cache.get_or_load.assert_awaited_once_with(config.embedding_model)


@pytest.mark.anyio
async def test_reindex_job_data_only_preserves_active_model(tmp_path: Path) -> None:
    """data-only reindex (target_embedding_model=None): active and pending unchanged after success."""

    job = _make_reindex_job(target_embedding_model=None)
    meta = _make_collection_meta(
        active_embedding_model="model-A",
        pending_embedding_model="model-B",
        needs_reindex=True,
    )
    job_store, search_store, embedder_cache, pipeline = _make_mocks(job, meta)
    search_store.get_collection_meta = AsyncMock(return_value=meta)
    with_locked_collection_meta(search_store)

    await _run_job(job, job_store, search_store, embedder_cache, pipeline, tmp_path)

    written_meta: CollectionMeta = search_store.update_collection_meta.call_args[0][0]
    # active and pending untouched
    assert written_meta.active_embedding_model == "model-A"
    assert written_meta.pending_embedding_model == "model-B"
    assert written_meta.needs_reindex is True
    assert written_meta.reindex_job_id is None

    job_store.update.assert_called_with(job.job_id, status=JobStatus.DONE, result=_NO_FILES)


@pytest.mark.anyio
async def test_reindex_job_data_only_failure_clears_job_id_only(tmp_path: Path) -> None:
    """data-only, ingest_directory raises: active/pending unchanged, reindex_job_id=None, status=FAILED."""

    job = _make_reindex_job(target_embedding_model=None)
    meta = _make_collection_meta(
        active_embedding_model="model-A",
        pending_embedding_model="model-B",
        needs_reindex=True,
    )
    job_store, search_store, embedder_cache, pipeline = _make_mocks(
        job, meta, ingest_raises=ValueError("data-only boom")
    )
    search_store.get_collection_meta = AsyncMock(return_value=meta)
    with_locked_collection_meta(search_store)

    await _run_job(job, job_store, search_store, embedder_cache, pipeline, tmp_path)

    written_meta: CollectionMeta = search_store.update_collection_meta.call_args[0][0]
    assert written_meta.active_embedding_model == "model-A"
    assert written_meta.pending_embedding_model == "model-B"
    assert written_meta.reindex_job_id is None

    update_calls = [str(c) for c in job_store.update.call_args_list]
    assert any("FAILED" in c for c in update_calls)


@pytest.mark.anyio
async def test_reindex_job_embedder_cache_failure_marks_job_failed(tmp_path: Path) -> None:
    """If embedder_cache.get_or_load raises, job is marked FAILED and reindex_job_id cleared."""

    job = _make_reindex_job(target_embedding_model="model-B")
    meta = _make_collection_meta(active_embedding_model="model-A")
    job_store, search_store, embedder_cache, pipeline = _make_mocks(
        job, meta, embedder_raises=RuntimeError("model load failed")
    )
    search_store.get_collection_meta = AsyncMock(return_value=meta)
    with_locked_collection_meta(search_store)

    await _run_job(job, job_store, search_store, embedder_cache, pipeline, tmp_path)

    # reindex_job_id must be cleared
    written_meta: CollectionMeta = search_store.update_collection_meta.call_args[0][0]
    assert written_meta.reindex_job_id is None

    # status must be FAILED
    update_calls = [str(c) for c in job_store.update.call_args_list]
    assert any("FAILED" in c for c in update_calls)


@pytest.mark.anyio
@pytest.mark.parametrize("scenario", ["embedder-failure", "ingest-failure"])
async def test_reindex_job_unexpected_failure_records_sanitized_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, scenario: str
) -> None:
    """An unexpected embedder-resolution or ingest failure leaves the reindex job FAILED with the fixed
    REINDEX_FAILED_DETAIL, never the exception text; the exception is logged."""
    job = _make_reindex_job(target_embedding_model="model-B")
    meta = _make_collection_meta(active_embedding_model="model-A")
    failure = OSError(5, "Input/output error", _SECRET_PATH)
    job_store, search_store, embedder_cache, pipeline = _make_mocks(
        job,
        meta,
        embedder_raises=failure if scenario == "embedder-failure" else None,
        ingest_raises=failure if scenario == "ingest-failure" else None,
    )

    with caplog.at_level("WARNING", logger="archon_search.services.reindex_service"):
        await _run_job(job, job_store, search_store, embedder_cache, pipeline, tmp_path)

    job_store.update.assert_called_with(
        job.job_id, status=JobStatus.FAILED, result=_NO_FILES, error=REINDEX_FAILED_DETAIL
    )
    assert any(r.exc_info is not None and r.exc_info[1] is failure for r in caplog.records)


def _reindex_scenario(scenario: str) -> tuple:
    """(job_store, search_store, embedder_cache, pipeline) mocks steering the reindex job into one branch."""
    job = _make_reindex_job(target_embedding_model="model-B")
    meta = _make_collection_meta(active_embedding_model="model-A", pending_embedding_model="model-B")
    embedder_raises = {
        "embedder-not-ready": EmbedderNotReadyError("model still loading"),
        "embedder-failure": RuntimeError("model load failed"),
    }.get(scenario)
    ingest_raises = {
        "ingest-failure": RuntimeError("ingest failed"),
        "ingest-cancelled": asyncio.CancelledError(),
    }.get(scenario)
    job_store, search_store, embedder_cache, pipeline = _make_mocks(
        job, meta, ingest_raises=ingest_raises, embedder_raises=embedder_raises
    )
    if scenario == "already-cancelling":
        job_store.get.return_value = _make_reindex_job(target_embedding_model="model-B", status=JobStatus.CANCELLING)
    elif scenario == "cancelling-after-ingest":
        cancelling = _make_reindex_job(target_embedding_model="model-B", status=JobStatus.CANCELLING)
        job_store.get.side_effect = itertools.chain([job], itertools.repeat(cancelling))
    return job_store, search_store, embedder_cache, pipeline


# scenario -> the terminal status the reindex job writes last on that path
_REINDEX_FINAL_STATUS = {
    "already-cancelling": JobStatus.CANCELLED,
    "embedder-not-ready": JobStatus.FAILED,
    "embedder-failure": JobStatus.FAILED,
    "ingest-failure": JobStatus.FAILED,
    "ingest-cancelled": JobStatus.CANCELLED,
    "cancelling-after-ingest": JobStatus.CANCELLED,
    "success": JobStatus.DONE,
}
_REINDEX_SCENARIOS = list(_REINDEX_FINAL_STATUS)
# scenarios that get past embedder resolution and run the ingest
_REINDEX_INGEST_SCENARIOS = {"ingest-failure", "ingest-cancelled", "cancelling-after-ingest", "success"}


@pytest.mark.anyio
@pytest.mark.parametrize("scenario", _REINDEX_SCENARIOS)
@pytest.mark.parametrize(
    "persist_error",
    [OSError("disk full"), KeyError("job-reindex-1"), TypeError("Object of type set is not JSON serializable")],
    ids=["oserror", "keyerror", "typeerror"],
)
async def test_reindex_job_never_raises_when_job_update_fails(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, scenario: str, persist_error: Exception
) -> None:
    """A job_store.update failure on any status write of the reindex job (OSError persist failure, KeyError for
    a job no longer in the store, or a non-OSError such as a JSON-serialization TypeError) is logged with its
    traceback, never propagated."""

    job_store, search_store, embedder_cache, pipeline = _reindex_scenario(scenario)
    job_store.update.side_effect = persist_error

    with caplog.at_level("ERROR", logger="archon_search.services.job_status"):
        await _run_job(_make_reindex_job(), job_store, search_store, embedder_cache, pipeline, tmp_path)

    assert job_store.update.call_args.kwargs["status"] == _REINDEX_FINAL_STATUS[scenario]
    if scenario in _REINDEX_INGEST_SCENARIOS:
        pipeline.ingest_directory.assert_awaited_once()
    else:
        pipeline.ingest_directory.assert_not_awaited()
    written_meta: CollectionMeta = search_store.update_collection_meta.call_args[0][0]
    assert written_meta.reindex_job_id is None
    # Only a completed reindex promotes the target model.
    assert written_meta.active_embedding_model == ("model-B" if scenario == "success" else "model-A")
    assert any(r.exc_info is not None and r.exc_info[1] is persist_error for r in caplog.records)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "scenario",
    [
        "already-cancelled",
        "already-cancelling",
        "embedder-not-ready",
        "embedder-failure",
        "ingest-failure",
        "ingest-cancelled",
        "cancelling-after-ingest",
    ],
)
async def test_reindex_job_never_raises_when_clearing_reindex_job_id_fails(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, scenario: str
) -> None:
    """A failing meta write while clearing reindex_job_id on an early-exit, ingest-failure or cancel path is
    logged, never raised, and the job still gets the terminal status that path writes."""

    job_store, search_store, embedder_cache, pipeline = _reindex_scenario(scenario)
    if scenario == "already-cancelled":
        job_store.get.return_value = _make_reindex_job(status=JobStatus.CANCELLED)
    meta_error = RuntimeError("meta write failed")
    search_store.update_collection_meta.side_effect = meta_error

    with caplog.at_level("WARNING", logger="archon_search.services.reindex_service"):
        await _run_job(_make_reindex_job(), job_store, search_store, embedder_cache, pipeline, tmp_path)

    search_store.update_collection_meta.assert_awaited_once()
    assert search_store.update_collection_meta.call_args[0][0].active_embedding_model == "model-A"
    assert any(r.exc_info is not None and r.exc_info[1] is meta_error for r in caplog.records)
    if scenario in _REINDEX_FINAL_STATUS:
        assert job_store.update.call_args.kwargs["status"] == _REINDEX_FINAL_STATUS[scenario]
    else:  # already-cancelled: nothing runs and no status is written
        job_store.update.assert_not_called()


# ---------------------------------------------------------------------------
# the reindex job: job-store write failures never escape the task (C2-I-3)
# ---------------------------------------------------------------------------

_JOB_STORE_WRITE_ERROR = "job store write failed"


def _failing_writes_job_store(
    tmp_path: Path, fail_on: JobStatus, *, error: Exception | None = None, times: int | None = None
) -> tuple[JobStore, ReindexJob, list[JobStatus]]:
    """A real JobStore whose ``update`` to ``fail_on`` raises (``times`` times, or always)."""
    job_store = JobStore(path=tmp_path / "jobs.json")
    job = job_store.create_reindex("col", namespace=DEFAULT_NAMESPACE, target_embedding_model="model-B")
    real_update = job_store.update
    attempted: list[JobStatus] = []
    remaining = [times]

    def _update(job_id: str, **kwargs: object) -> IngestJob:
        status = kwargs.get("status")
        if isinstance(status, JobStatus):
            attempted.append(status)
        if status == fail_on and remaining[0] != 0:
            if remaining[0] is not None:
                remaining[0] -= 1
            raise error if error is not None else OSError(_JOB_STORE_WRITE_ERROR)
        return real_update(job_id, **kwargs)

    job_store.update = _update  # type: ignore[method-assign]
    return job_store, job, attempted


async def _run_reindex_on_failing_writes(
    job_store: JobStore, job_id: str, tmp_path: Path, embedder_cache: Any, pipeline: Any
) -> Any:
    search_store = MagicMock()
    search_store.get_collection_meta = AsyncMock(return_value=_make_collection_meta(reindex_job_id=job_id))
    with_locked_collection_meta(search_store)
    search_store.update_collection_meta = AsyncMock(return_value=None)
    job = job_store.get(job_id)
    await _run_job(job, job_store, search_store, embedder_cache, pipeline, tmp_path)
    return search_store


def _embedder_cache(error: Exception | None = None) -> MagicMock:
    cache = MagicMock()
    cache.get_or_load = AsyncMock(side_effect=error) if error is not None else AsyncMock(return_value=MagicMock())
    return cache


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("embedder_error", "store_error"),
    [
        (EmbedderNotReadyError("still loading"), OSError(_JOB_STORE_WRITE_ERROR)),
        (RuntimeError("model load failed"), KeyError(_JOB_STORE_WRITE_ERROR)),
    ],
    ids=["not_ready-oserror", "load_failure-keyerror"],
)
async def test_reindex_job_failed_write_after_embedder_failure_is_logged_not_raised(
    tmp_path: Path, embedder_error: Exception, store_error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    job_store, job, attempted = _failing_writes_job_store(tmp_path, JobStatus.FAILED, error=store_error)

    with caplog.at_level(logging.ERROR):
        search_store = await _run_reindex_on_failing_writes(job_store, job.job_id, tmp_path, _embedder_cache(embedder_error), MagicMock())

    assert attempted == [JobStatus.FAILED]
    assert search_store.update_collection_meta.call_args[0][0].reindex_job_id is None
    assert_logged_with_traceback(caplog, _JOB_STORE_WRITE_ERROR)


@pytest.mark.anyio
async def test_reindex_job_running_write_failure_marks_job_failed_without_ingesting(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A transient RUNNING write failure must not leave the job PENDING or ingest untracked."""
    job_store, job, attempted = _failing_writes_job_store(tmp_path, JobStatus.RUNNING, times=1)
    pipeline = MagicMock()
    pipeline.ingest_directory = AsyncMock(return_value=[])

    with caplog.at_level(logging.ERROR):
        search_store = await _run_reindex_on_failing_writes(job_store, job.job_id, tmp_path, _embedder_cache(), pipeline)

    assert attempted == [JobStatus.RUNNING, JobStatus.FAILED]
    final = job_store.get(job.job_id)
    assert final is not None and final.status == JobStatus.FAILED and final.error == REINDEX_FAILED_DETAIL
    pipeline.ingest_directory.assert_not_awaited()
    assert search_store.update_collection_meta.call_args[0][0].reindex_job_id is None
    assert_logged_with_traceback(caplog, _JOB_STORE_WRITE_ERROR)


@pytest.mark.anyio
async def test_reindex_job_cancelled_write_failure_after_ingest_is_logged_not_raised(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    job_store, job, attempted = _failing_writes_job_store(tmp_path, JobStatus.CANCELLED)

    async def _cancel_mid_ingest(*args: object, **kwargs: object) -> list[IngestResult]:
        job_store.update(job.job_id, status=JobStatus.CANCELLING)
        return []

    pipeline = MagicMock()
    pipeline.ingest_directory = AsyncMock(side_effect=_cancel_mid_ingest)

    with caplog.at_level(logging.ERROR):
        search_store = await _run_reindex_on_failing_writes(job_store, job.job_id, tmp_path, _embedder_cache(), pipeline)

    assert attempted == [JobStatus.RUNNING, JobStatus.CANCELLING, JobStatus.CANCELLED]
    assert search_store.update_collection_meta.call_args[0][0].reindex_job_id is None
    assert_logged_with_traceback(caplog, _JOB_STORE_WRITE_ERROR)


def _cancel_during_embedder_load(
    job_store: JobStore, job_id: str, then: Callable[[], None] | None = None
) -> MagicMock:
    """An ``embedder_cache`` whose ``get_or_load`` simulates a DELETE /jobs/{id} landing mid-load, then runs *then*."""

    async def _load(_model: str) -> MagicMock:
        _cancel_job(job_store, job_id)
        if then is not None:
            then()
        return MagicMock()

    embedder_cache = MagicMock()
    embedder_cache.get_or_load = AsyncMock(side_effect=_load)
    return embedder_cache


def _reindex_cancel_fixture(tmp_path: Path, target_model: str | None) -> tuple:
    """A real JobStore holding a PENDING ReindexJob plus a stateful collection meta pointing at it."""
    job_store = JobStore(path=tmp_path / "jobs.json")
    job = job_store.create_reindex("col", target_embedding_model=target_model)
    meta = _make_collection_meta(
        active_embedding_model="model-A",
        pending_embedding_model=target_model,
        needs_reindex=target_model is not None,
        reindex_job_id=job.job_id,
    )
    search_store = MagicMock()
    search_store.get_collection_meta = AsyncMock(return_value=meta)
    with_locked_collection_meta(search_store)
    search_store.update_collection_meta = AsyncMock(return_value=None)
    pipeline = MagicMock()
    pipeline.ingest_directory = AsyncMock(return_value=[])
    return job_store, job, meta, search_store, pipeline


async def _run_reindex(
    job_store: JobStore,
    job_id: str,
    search_store: MagicMock,
    embedder_cache: MagicMock,
    pipeline: MagicMock,
    collection_path: Path,
    config: SearchConfig | None = None,
) -> None:
    """Run the job *job_id* of ``job_store`` on collection "col"."""
    job = job_store.get(job_id)
    assert isinstance(job, ReindexJob)
    await _run_job(job, job_store, search_store, embedder_cache, pipeline, collection_path, config)


@pytest.mark.anyio
@pytest.mark.parametrize("target_model", ["model-B", None], ids=["model-change", "data-only"])
async def test_reindex_job_cancel_during_embedder_load_skips_ingest_and_promotion(
    tmp_path: Path, target_model: str | None
) -> None:
    """A cancel requested during the embedder load must be honoured before any work: the job ends CANCELLED (not
    overwritten to RUNNING and completed DONE), with no directory re-ingest, no promotion of the target model, and
    the collection's reindex_job_id cleared."""
    job_store, job, meta, search_store, pipeline = _reindex_cancel_fixture(tmp_path, target_model)
    embedder_cache = _cancel_during_embedder_load(job_store, job.job_id)

    await _run_reindex(job_store, job.job_id, search_store, embedder_cache, pipeline, tmp_path)

    embedder_cache.get_or_load.assert_awaited_once()
    pipeline.ingest_directory.assert_not_awaited()
    assert meta.active_embedding_model == "model-A"
    assert meta.pending_embedding_model == target_model
    assert meta.needs_reindex is (target_model is not None)
    assert meta.reindex_job_id is None
    search_store.update_collection_meta.assert_awaited()
    final = job_store.get(job.job_id)
    assert final is not None
    assert final.status == JobStatus.CANCELLED


@dataclass
class _ReindexExit:
    """A reindex job run on a real JobStore, steered into one terminal path by a ``_REINDEX_EXITS`` setup."""

    job_store: JobStore
    job_id: str
    meta: CollectionMeta
    search_store: MagicMock
    embedder_cache: MagicMock
    pipeline: MagicMock
    monkeypatch: pytest.MonkeyPatch
    # When set, a newer reindex points the collection's reindex_job_id at this id as the path is triggered.
    newer_reindex_job_id: str | None = None

    def trigger(self) -> None:
        """Called by each setup at the moment its exit path is triggered."""
        if self.newer_reindex_job_id is not None:
            self.meta.reindex_job_id = self.newer_reindex_job_id


def _exit_at_task_start(run: _ReindexExit) -> None:
    """A DELETE lands before the task starts."""
    _cancel_job(run.job_store, run.job_id)
    run.trigger()


def _exit_at_embedder_load(run: _ReindexExit) -> None:
    """A DELETE lands during the embedder load, which then succeeds."""
    run.embedder_cache = _cancel_during_embedder_load(run.job_store, run.job_id, then=run.trigger)


def _exit_at_claim_persist_failure(run: _ReindexExit) -> None:
    """Persisting the PENDING -> RUNNING claim fails."""
    _fail_running_persist(run.job_store, run.job_id, run.monkeypatch)
    run.trigger()


def _exit_on_embedder_error(error: type[Exception], *, cancel_first: bool) -> Callable[[_ReindexExit], None]:
    """The embedder load raises *error* — after a DELETE lands during it when *cancel_first*."""

    def _setup(run: _ReindexExit) -> None:
        async def _load(_model: str) -> MagicMock:
            if cancel_first:
                _cancel_job(run.job_store, run.job_id)
            run.trigger()
            raise error("model load failed")

        run.embedder_cache.get_or_load = AsyncMock(side_effect=_load)

    return _setup


def _exit_during_ingest(
    *, cancel: bool = False, error: type[BaseException] | None = None
) -> Callable[[_ReindexExit], None]:
    """The directory re-ingest returns, or raises *error* — after a DELETE lands during it when *cancel*."""

    def _setup(run: _ReindexExit) -> None:
        async def _ingest(*_args: object, **_kwargs: object) -> list:
            if cancel:
                _cancel_job(run.job_store, run.job_id)
            run.trigger()
            if error is not None:
                raise error("ingest stopped")
            return []

        run.pipeline.ingest_directory = AsyncMock(side_effect=_ingest)

    return _setup


# terminal path -> (its setup, the job's final status, the job's final error)
_REINDEX_EXITS: dict[str, tuple[Callable[[_ReindexExit], None], JobStatus, str | None]] = {
    "task-start": (_exit_at_task_start, JobStatus.CANCELLED, None),
    "embedder-load": (_exit_at_embedder_load, JobStatus.CANCELLED, None),
    "claim-persist-failure": (_exit_at_claim_persist_failure, JobStatus.FAILED, REINDEX_FAILED_DETAIL),
    "embedder-not-ready": (
        _exit_on_embedder_error(EmbedderNotReadyError, cancel_first=False), JobStatus.FAILED, EMBEDDER_NOT_READY_DETAIL
    ),
    "embedder-failure": (_exit_on_embedder_error(RuntimeError, cancel_first=False), JobStatus.FAILED, REINDEX_FAILED_DETAIL),
    "embedder-not-ready-after-cancel": (
        _exit_on_embedder_error(EmbedderNotReadyError, cancel_first=True), JobStatus.CANCELLED, None
    ),
    "embedder-failure-after-cancel": (_exit_on_embedder_error(RuntimeError, cancel_first=True), JobStatus.CANCELLED, None),
    "after-ingest": (_exit_during_ingest(cancel=True), JobStatus.CANCELLED, None),
    "ingest-failure": (_exit_during_ingest(error=RuntimeError), JobStatus.FAILED, REINDEX_FAILED_DETAIL),
    "ingest-failure-after-cancel": (
        _exit_during_ingest(cancel=True, error=RuntimeError), JobStatus.FAILED, REINDEX_FAILED_DETAIL
    ),
    "ingest-cancelled": (_exit_during_ingest(error=asyncio.CancelledError), JobStatus.CANCELLED, None),
}
# terminal paths reached after the directory re-ingest ran
_EXITS_AFTER_INGEST = {"after-ingest", "ingest-failure", "ingest-failure-after-cancel", "ingest-cancelled"}


def _reindex_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exit_at: str, newer_reindex_job_id: str | None = None
) -> _ReindexExit:
    """A ``_reindex_cancel_fixture`` run (target model-B) set up to end through the terminal path *exit_at*."""
    job_store, job, meta, search_store, pipeline = _reindex_cancel_fixture(tmp_path, "model-B")
    embedder_cache = MagicMock()
    embedder_cache.get_or_load = AsyncMock(return_value=MagicMock())
    run = _ReindexExit(
        job_store, job.job_id, meta, search_store, embedder_cache, pipeline, monkeypatch, newer_reindex_job_id
    )
    setup, _, _ = _REINDEX_EXITS[exit_at]
    setup(run)
    return run


async def _run_reindex_exit(run: _ReindexExit, tmp_path: Path) -> None:
    await _run_reindex(run.job_store, run.job_id, run.search_store, run.embedder_cache, run.pipeline, tmp_path)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "exit_at",
    [
        "task-start",
        "embedder-load",
        "claim-persist-failure",
        "embedder-failure",
        "after-ingest",
        "ingest-failure",
        "ingest-cancelled",
    ],
)
async def test_reindex_job_exit_keeps_a_newer_reindex_pointer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exit_at: str
) -> None:
    """Once reindex A is CANCELLING (or, after a failed claim persist, about to end FAILED), the reindex route's 409
    guard may no longer block a new reindex, so reindex B may start and point the collection's reindex_job_id at
    itself. Whatever path A ends through, its exit must not clear (or rewrite) B's pointer; A still ends terminal."""
    run = _reindex_exit(tmp_path, monkeypatch, exit_at, newer_reindex_job_id="job-newer")

    await _run_reindex_exit(run, tmp_path)

    _, expected_status, _ = _REINDEX_EXITS[exit_at]
    assert run.meta.reindex_job_id == "job-newer"
    run.search_store.update_collection_meta.assert_not_awaited()
    assert run.meta.active_embedding_model == "model-A"
    final = run.job_store.get(run.job_id)
    assert final is not None and final.status == expected_status
    assert run.pipeline.ingest_directory.await_count == (1 if exit_at in _EXITS_AFTER_INGEST else 0)


@pytest.mark.anyio
@pytest.mark.parametrize("exit_at", list(_REINDEX_EXITS))
async def test_reindex_job_clears_pointer_before_terminal_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exit_at: str
) -> None:
    """On every non-success exit the collection's reindex_job_id is cleared BEFORE the terminal status is written:
    the clear rewrites the whole meta row, so a client that waits for the terminal status and then starts a new
    reindex (or PATCHes the collection) must not have its row clobbered by this task's stale write. A DELETE that
    lands before a failing exit (embedder load) ends the job CANCELLED, not FAILED; a failed
    ingest ends FAILED even after a DELETE."""
    run = _reindex_exit(tmp_path, monkeypatch, exit_at)
    status_at_clear: list[JobStatus] = []

    async def _record_clear(_meta: CollectionMeta, **_kwargs: object) -> None:
        status_at_clear.append(run.job_store.get(run.job_id).status)  # type: ignore[union-attr]

    run.search_store.update_collection_meta = AsyncMock(side_effect=_record_clear)

    await _run_reindex_exit(run, tmp_path)

    _, expected_status, expected_error = _REINDEX_EXITS[exit_at]
    final = run.job_store.get(run.job_id)
    assert final is not None
    assert (final.status, final.error) == (expected_status, expected_error)
    assert len(status_at_clear) == 1
    assert status_at_clear[0] not in (JobStatus.CANCELLED, JobStatus.FAILED)
    assert run.meta.reindex_job_id is None
    assert run.meta.active_embedding_model == "model-A"


@pytest.mark.anyio
async def test_reindex_job_success_writes_the_meta_row_before_done(tmp_path: Path) -> None:
    """On success the promotion's meta write (which also clears reindex_job_id) runs while the job is still RUNNING,
    and DONE is written after it: DELETE /collections/{name} refuses only while the job is PENDING/RUNNING/CANCELLING,
    so a meta write after DONE could land after the collection was dropped, which the job no longer guards."""
    job_store, job, meta, search_store, pipeline = _reindex_cancel_fixture(tmp_path, "model-B")
    embedder_cache = MagicMock()
    embedder_cache.get_or_load = AsyncMock(return_value=MagicMock())
    status_at_write: list[JobStatus] = []

    async def _record_write(_meta: CollectionMeta, **_kwargs: object) -> None:
        status_at_write.append(job_store.get(job.job_id).status)  # type: ignore[union-attr]

    search_store.update_collection_meta = AsyncMock(side_effect=_record_write)

    await _run_reindex(job_store, job.job_id, search_store, embedder_cache, pipeline, tmp_path)

    assert status_at_write == [JobStatus.RUNNING]
    final = job_store.get(job.job_id)
    assert final is not None and final.status == JobStatus.DONE
    assert (meta.reindex_job_id, meta.active_embedding_model) == (None, "model-B")


@pytest.mark.anyio
async def test_reindex_job_cancel_via_delete_route_during_embedder_load_ends_cancelled(
    tmp_path: Path, auth_headers: dict[str, str]
) -> None:
    """HTTP-level: a real DELETE /jobs/{id} issued while the reindex job awaits the embedder load answers 202
    CANCELLING, and the job must then end CANCELLED (GET /jobs/{id} agrees), not DONE."""
    job_store, job, _, search_store, pipeline = _reindex_cancel_fixture(tmp_path, "model-B")
    config = SearchConfig()
    config.db_path = str(tmp_path / "search")
    app = create_app(config, job_store)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=auth_headers
    ) as client:
        delete_responses: list[httpx.Response] = []

        async def _load(_model: str) -> MagicMock:
            delete_responses.append(await client.delete(f"/jobs/{job.job_id}"))
            return MagicMock()

        embedder_cache = MagicMock()
        embedder_cache.get_or_load = AsyncMock(side_effect=_load)

        await _run_reindex(job_store, job.job_id, search_store, embedder_cache, pipeline, tmp_path, config)

        assert [r.status_code for r in delete_responses] == [202]
        assert delete_responses[0].json()["status"] == JobStatus.CANCELLING.value
        got = await client.get(f"/jobs/{job.job_id}")

    assert got.status_code == 200
    assert got.json()["status"] == JobStatus.CANCELLED.value
    pipeline.ingest_directory.assert_not_awaited()


@pytest.mark.anyio
async def test_reindex_job_running_claim_persist_failure_marks_failed_without_ingest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When persisting the reindex job's PENDING -> RUNNING claim fails, nothing is re-ingested or promoted, the
    collection's reindex_job_id is cleared and the job ends FAILED — a job left PENDING would never run and
    would keep POST /collections/{name}/reindex answering 409."""
    job_store, job, meta, search_store, pipeline = _reindex_cancel_fixture(tmp_path, "model-B")
    _fail_running_persist(job_store, job.job_id, monkeypatch)
    embedder_cache = MagicMock()
    embedder_cache.get_or_load = AsyncMock(return_value=MagicMock())

    await _run_reindex(job_store, job.job_id, search_store, embedder_cache, pipeline, tmp_path)

    final = job_store.get(job.job_id)
    assert final is not None
    assert final.status == JobStatus.FAILED
    assert final.error == REINDEX_FAILED_DETAIL
    pipeline.ingest_directory.assert_not_awaited()
    assert meta.active_embedding_model == "model-A"
    assert meta.reindex_job_id is None


@pytest.mark.anyio
async def test_reindex_job_running_claim_persist_failure_honours_cancel_landing_during_clear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a failed persist of the RUNNING claim the job is PENDING again; a DELETE landing while the task clears
    reindex_job_id moves it to CANCELLING, and the task must then end it CANCELLED, not overwrite it FAILED."""
    job_store, job, meta, search_store, pipeline = _reindex_cancel_fixture(tmp_path, "model-B")
    _fail_running_persist(job_store, job.job_id, monkeypatch)
    embedder_cache = MagicMock()
    embedder_cache.get_or_load = AsyncMock(return_value=MagicMock())

    async def _clear_while_a_delete_lands(_meta: CollectionMeta, **_kwargs: object) -> None:
        _cancel_job(job_store, job.job_id)

    search_store.update_collection_meta = AsyncMock(side_effect=_clear_while_a_delete_lands)

    await _run_reindex(job_store, job.job_id, search_store, embedder_cache, pipeline, tmp_path)

    final = job_store.get(job.job_id)
    assert final is not None
    assert final.status == JobStatus.CANCELLED
    assert meta.reindex_job_id is None
    pipeline.ingest_directory.assert_not_awaited()


@pytest.mark.anyio
async def test_reindex_job_refused_claim_on_running_job_keeps_pointer_and_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A claim refused because the job is already RUNNING runs nothing, writes no status and keeps the collection's
    reindex_job_id: it names a live job, which the reindex and PATCH 409 guards must still see."""
    job_store, job, meta, search_store, pipeline = _reindex_cancel_fixture(tmp_path, "model-B")

    async def _load(_model: str) -> MagicMock:
        job_store.update(job.job_id, status=JobStatus.RUNNING)
        return MagicMock()

    embedder_cache = MagicMock()
    embedder_cache.get_or_load = AsyncMock(side_effect=_load)

    with caplog.at_level("WARNING", logger="archon_search.services.job_status"):
        await _run_reindex(job_store, job.job_id, search_store, embedder_cache, pipeline, tmp_path)

    final = job_store.get(job.job_id)
    assert final is not None and final.status == JobStatus.RUNNING
    pipeline.ingest_directory.assert_not_awaited()
    assert meta.reindex_job_id == job.job_id
    search_store.update_collection_meta.assert_not_awaited()
    [record] = [r for r in caplog.records if "not claimed as RUNNING" in r.getMessage()]
    assert record.levelname == "WARNING"


@pytest.mark.anyio
async def test_reindex_job_shutdown_before_claim_ends_cancelled(tmp_path: Path) -> None:
    """A task cancelled while the model loads ran nothing: CANCELLED with zero counts, pointer cleared."""
    job_store, job, meta, search_store, pipeline = _reindex_cancel_fixture(tmp_path, "model-B")
    embedder_cache = MagicMock()
    embedder_cache.get_or_load = AsyncMock(side_effect=asyncio.CancelledError)

    await _run_reindex(job_store, job.job_id, search_store, embedder_cache, pipeline, tmp_path)

    final = job_store.get(job.job_id)
    assert final is not None and (final.status, final.result) == (JobStatus.CANCELLED, _NO_FILES)
    assert meta.reindex_job_id is None
    pipeline.ingest_directory.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("state", ["missing", "failed"])
async def test_reindex_job_refused_claim_on_missing_or_terminal_job_clears_pointer(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, state: str
) -> None:
    """A RUNNING claim refused because the job vanished from the JobStore or went terminal during the embedder load
    runs nothing and writes no status, but clears the collection's reindex_job_id (no live job owns it any more, so
    it must not keep the reindex/PATCH 409 guards answering 409) and logs a WARNING naming the job and its status."""
    job_store, job, meta, search_store, pipeline = _reindex_cancel_fixture(tmp_path, "model-B")

    async def _load(_model: str) -> MagicMock:
        if state == "missing":
            del job_store._jobs[job.job_id]
        else:
            job_store.update(job.job_id, status=JobStatus.FAILED)
        return MagicMock()

    embedder_cache = MagicMock()
    embedder_cache.get_or_load = AsyncMock(side_effect=_load)

    with caplog.at_level("WARNING", logger="archon_search.services.job_status"):
        await _run_reindex(job_store, job.job_id, search_store, embedder_cache, pipeline, tmp_path)

    final = job_store.get(job.job_id)
    expected_status = None if state == "missing" else JobStatus.FAILED
    assert (final.status if final is not None else None) == expected_status
    pipeline.ingest_directory.assert_not_awaited()
    assert meta.active_embedding_model == "model-A"
    assert meta.reindex_job_id is None
    search_store.update_collection_meta.assert_awaited_once()
    [record] = [r for r in caplog.records if "not claimed as RUNNING" in r.getMessage()]
    assert record.levelname == "WARNING"
    status_text = "missing" if expected_status is None else expected_status.value
    assert job.job_id in record.getMessage() and f"status {status_text}" in record.getMessage()


@pytest.mark.anyio
async def test_reindex_job_cancel_during_model_promotion_ends_cancelled_with_model_promoted(tmp_path: Path) -> None:
    """A DELETE landing while step 5 writes the promoted model (job RUNNING -> CANCELLING) must not be overwritten
    by DONE: the job ends CANCELLED. The model stays promoted — the vectors were already re-embedded with it."""
    job_store, job, meta, search_store, pipeline = _reindex_cancel_fixture(tmp_path, "model-B")
    embedder_cache = MagicMock()
    embedder_cache.get_or_load = AsyncMock(return_value=MagicMock())

    async def _promote_while_a_delete_lands(_meta: CollectionMeta, **_kwargs: object) -> None:
        _cancel_job(job_store, job.job_id)

    search_store.update_collection_meta = AsyncMock(side_effect=_promote_while_a_delete_lands)

    await _run_reindex(job_store, job.job_id, search_store, embedder_cache, pipeline, tmp_path)

    final = job_store.get(job.job_id)
    assert final is not None
    assert final.status == JobStatus.CANCELLED
    pipeline.ingest_directory.assert_awaited_once()
    search_store.update_collection_meta.assert_awaited_once()
    assert meta.active_embedding_model == "model-B"
    assert meta.reindex_job_id is None


@pytest.mark.anyio
async def test_reindex_job_success_keeps_a_newer_reindex_pointer(tmp_path: Path) -> None:
    """When the collection's reindex_job_id names another job by the time step 5 promotes the model, the success
    write must leave that pointer alone (another reindex owns it); the job still ends DONE."""
    job_store, job, meta, search_store, pipeline = _reindex_cancel_fixture(tmp_path, "model-B")
    meta.reindex_job_id = "job-newer"
    embedder_cache = MagicMock()
    embedder_cache.get_or_load = AsyncMock(return_value=MagicMock())

    await _run_reindex(job_store, job.job_id, search_store, embedder_cache, pipeline, tmp_path)

    final = job_store.get(job.job_id)
    assert final is not None and final.status == JobStatus.DONE
    search_store.update_collection_meta.assert_awaited_once()
    assert meta.reindex_job_id == "job-newer"
