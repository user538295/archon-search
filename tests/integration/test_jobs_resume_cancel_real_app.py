"""Resume and cancel of a job on a real app and store, over REST and MCP (06-JOBCTL, BE-11).

One ``make_real_app`` with MCP mounted, a real file-backed ``JobStore`` and the real scheduler.  Every state a test
needs is written straight into the store, and the scheduler's tick is neutered with
``patch.object(JobScheduler, "_tick", ...)`` (as ``test_migrate_crash_resume_e2e.py`` does), so a ``QUEUED`` job stays
``QUEUED`` until the test lets the scheduler tick again.  One job per interface: the same state is seeded twice, the
REST call acts on one, the MCP tool on the other, and the two bodies must be equal apart from the job id and
``updated_at``.  The CLI legs are BE-14's.

The wire texts are pinned here, not imported, so a change of the source text fails a test.

Run with:
    uv run pytest tests/integration/test_jobs_resume_cancel_real_app.py --no-cov
"""
from __future__ import annotations

import asyncio
import secrets
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from archon_search.jobs.model import job_to_dict
from archon_search.jobs.scheduler import JobScheduler
from archon_search.server import routes_graph
from archon_search.services.reindex_service import ReindexService
from archon_search.sync import path_to_collection_name
from archon_search.types import (
    ExportJob,
    ImportJob,
    IngestJob,
    JobStatus,
    MigrationJob,
    MigrationKind,
)
from tests._graph_engine_stub import install_graph_engine_stub
from tests._job_store_faults import persisted_statuses, recording_job_writes
from tests.integration.conftest import (
    JOBS_FILE_NAME,
    ingest_file_via_path,
    make_real_app,
    mcp_initialize,
    mcp_tool_call,
)

pytestmark = pytest.mark.integration

_NS_A = "resume-ns-a"
_NS_B = "resume-ns-b"
_STAMP = datetime.now(UTC).isoformat()  # recent: the store evicts old finished jobs on every write

_NOT_FOUND_REST = {"detail": "Job not found"}
_NOT_FOUND_MCP = {"error": "Job not found", "code": "not_found"}
_SOURCE_MISSING = "source archive not found; cannot resume"
_SOURCE_MISSING_CODE = "source_not_found"
_NOT_CANCELLABLE_CODE = "job_not_cancellable"
_SYNC_DETAIL = "a sync cannot be cancelled"
_DESCRIPTION_DETAIL = "a description job cannot be cancelled"
_MIGRATION_DETAIL = "a running migration cannot be cancelled; it cannot stop safely"
_REBUILD_DETAIL = "a running community rebuild cannot be cancelled; it cannot stop safely"
_REINDEX_DETAIL = "a running metadata reindex cannot be cancelled; it cannot stop safely"
_NOT_FAILED_CODE = "job_not_failed"
_ANCHOR_TIMEOUT_S = 15.0
_SHARED_ARCHIVE = "shared.tar.gz"


def _not_failed_detail(status: str) -> str:
    return f"job is {status}; only a FAILED job can be resumed"


@contextmanager
def _paused_scheduler() -> Iterator[None]:
    """Neuter the scheduler tick: no ``QUEUED`` job is promoted while the block runs (the writer that would race a test)."""
    with patch.object(JobScheduler, "_tick", lambda self: None):
        yield


class _Caller:
    """One API key against one real app: REST and MCP calls of the two write operations."""

    def __init__(self, client: TestClient, key: str) -> None:
        self.client = client
        self._headers = {"Authorization": f"Bearer {key}"}
        self._key = key
        self._session = mcp_initialize(client, key)

    def rest_resume(self, job_id: str) -> Any:
        return self.client.post(f"/jobs/{job_id}/resume", headers=self._headers)

    def rest_cancel(self, job_id: str) -> Any:
        return self.client.delete(f"/jobs/{job_id}", headers=self._headers)

    def mcp(self, tool: str, job_id: str) -> dict[str, Any]:
        return mcp_tool_call(self.client, self._key, self._session, tool, {"job_id": job_id})

    def mcp_resume(self, job_id: str) -> dict[str, Any]:
        return self.mcp("resume_job", job_id)

    def mcp_cancel(self, job_id: str) -> dict[str, Any]:
        return self.mcp("cancel_job", job_id)


def _seed(client: TestClient, job: IngestJob) -> str:
    return client.app.state.job_store.create_job(job).job_id


def _base(namespace: str, status: JobStatus) -> dict[str, Any]:
    return {
        "job_id": str(uuid.uuid4()),
        "status": status,
        "created_at": _STAMP,
        "updated_at": _STAMP,
        "namespace": namespace,
    }


def _failed_import(
    client: TestClient,
    tmp_path: Path,
    namespace: str = "default",
    *,
    archive_name: str = _SHARED_ARCHIVE,
    status: JobStatus = JobStatus.FAILED,
) -> str:
    """An import (``FAILED`` unless *status* says otherwise) over the archive file *archive_name* in *tmp_path*, which is created.

    Jobs share one archive path by default, so the bodies of two jobs in the same state differ in their id alone.
    """
    fields = _base(namespace, status)
    archive_path = tmp_path / archive_name
    archive_path.write_bytes(b"not a real archive")
    return _seed(
        client,
        ImportJob(
            **fields,
            collection="resumed-docs",
            archive_path=str(archive_path),
            error="process_restart",
            progress={"processed": 3, "total": 10, "phase": "ingesting"},
            lines_consumed=3,
        ),
    )


def _export(client: TestClient, status: JobStatus, namespace: str = "default") -> str:
    return _seed(client, ExportJob(**_base(namespace, status), collection="docs", output_path="/x/a.tar.gz", tmp_path="/x/.t"))


def _ingest(client: TestClient, status: JobStatus, namespace: str = "default") -> str:
    return _seed(client, IngestJob(**_base(namespace, status), collection="docs"))


def _migration(client: TestClient, status: JobStatus, namespace: str = "default") -> str:
    return _seed(
        client,
        MigrationJob(**_base(namespace, status), collection="docs", kind=MigrationKind.REWRITE, backup_confirmed=True),
    )


def _same(left: dict[str, Any], right: dict[str, Any]) -> None:
    """Two bodies of the same job state on two interfaces: the same keys and values apart from the id and ``updated_at``."""
    assert left.keys() == right.keys()
    volatile = {"job_id", "updated_at"}
    assert {k: v for k, v in left.items() if k not in volatile} == {k: v for k, v in right.items() if k not in volatile}


def _stored(client: TestClient, job_id: str) -> IngestJob:
    job = client.app.state.job_store.get(job_id)
    assert job is not None
    return job


def _wait_until_started(client: TestClient, job_id: str) -> None:
    """Block until the scheduler promoted *job_id* out of ``QUEUED`` (it ticks every 0.1 s on a real app)."""
    deadline = time.monotonic() + _ANCHOR_TIMEOUT_S
    while time.monotonic() < deadline:
        if _stored(client, job_id).status is not JobStatus.QUEUED:
            return
        time.sleep(0.05)
    pytest.fail(f"the scheduler never started job {job_id}")


def _assert_scheduler_skips(client: TestClient, tmp_path: Path, cancelled: list[str]) -> None:
    """With the scheduler ticking again, a fresh ``QUEUED`` import is started (the presence anchor) and the cancelled jobs stay ``CANCELLED``."""
    anchor = _failed_import(client, tmp_path, status=JobStatus.QUEUED)
    _wait_until_started(client, anchor)
    for job_id in cancelled:
        assert _stored(client, job_id).status is JobStatus.CANCELLED


def test_resume_returns_one_body_on_rest_and_mcp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S1: a ``FAILED`` import with its archive, one job per interface: ``QUEUED``, REST ``202``, the same body, then the scheduler starts it."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        caller = _Caller(client, api_key)
        with _paused_scheduler():
            via_rest = _failed_import(client, tmp_path)
            via_mcp = _failed_import(client, tmp_path)
            rest = caller.rest_resume(via_rest)
            mcp = caller.mcp_resume(via_mcp)
            stored = {job_id: _stored(client, job_id) for job_id in (via_rest, via_mcp)}
            assert persisted_statuses(tmp_path / JOBS_FILE_NAME)[via_rest] == "QUEUED"

        assert rest.status_code == 202, rest.text
        body = rest.json()
        assert body["status"] == mcp["status"] == "QUEUED"
        assert body["job_id"] == via_rest
        assert mcp["job_id"] == via_mcp
        _same(body, mcp)
        # the resume changes the status only: the failure's error, progress and the archive survive
        assert body["error"] == "process_restart"
        assert body["progress"] == {"processed": 3, "total": 10, "phase": "ingesting"}
        for job_id, wire in ((via_rest, body), (via_mcp, mcp)):
            assert wire == job_to_dict(stored[job_id])
            assert stored[job_id].status is JobStatus.QUEUED
        # the scheduler, ticking again, starts both
        _wait_until_started(client, via_rest)
        _wait_until_started(client, via_mcp)


def test_resume_with_the_archive_unlinked_answers_source_missing_on_rest_and_mcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S4: an import whose archive is gone is refused with the source-missing text on both interfaces; it stays ``FAILED``, nothing is written."""
    with _paused_scheduler(), make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        caller = _Caller(client, api_key)
        job_id = _failed_import(client, tmp_path, archive_name="gone.tar.gz")
        (tmp_path / "gone.tar.gz").unlink()
        present = _failed_import(client, tmp_path)  # presence anchor: the refusal is about the file, not the caller or the id
        before = persisted_statuses(tmp_path / JOBS_FILE_NAME)
        with recording_job_writes() as writes:
            rest = caller.rest_resume(job_id)
            mcp = caller.mcp_resume(job_id)
        after = persisted_statuses(tmp_path / JOBS_FILE_NAME)
        assert caller.rest_resume(present).status_code == 202

        assert rest.status_code == 422, rest.text
        assert rest.json() == {"detail": _SOURCE_MISSING}
        assert mcp == {"error": _SOURCE_MISSING, "code": _SOURCE_MISSING_CODE}
        assert writes.attempts == 0
        assert after == before
        assert after[job_id] == "FAILED"
        assert _stored(client, job_id).status is JobStatus.FAILED


def test_foreign_and_unknown_ids_answer_identically_for_resume_and_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S7, S19, S47: another namespace's job is "not found", exactly as an unknown id, on both interfaces and both operations; nothing is written."""
    key_a, key_b = secrets.token_hex(32), secrets.token_hex(32)
    with _paused_scheduler(), make_real_app(tmp_path, monkeypatch, mcp_enabled=True, namespaces={key_a: _NS_A, key_b: _NS_B}) as (
        client,
        _cfg,
        _default_key,
    ):
        callers = {_NS_A: _Caller(client, key_a), _NS_B: _Caller(client, key_b)}
        failed = {ns: _failed_import(client, tmp_path, ns) for ns in callers}
        running = {ns: _export(client, JobStatus.RUNNING, ns) for ns in callers}
        before = persisted_statuses(tmp_path / JOBS_FILE_NAME)
        before_jobs = {job_id: _stored(client, job_id) for job_id in (*failed.values(), *running.values())}

        with recording_job_writes() as writes:
            for actor, victim in ((_NS_A, _NS_B), (_NS_B, _NS_A)):
                caller = callers[actor]
                for operation, foreign, unknown_id in (
                    ("resume", failed[victim], "no-such-job"),
                    ("cancel", running[victim], "no-such-job"),
                ):
                    rest = getattr(caller, f"rest_{operation}")
                    mcp = getattr(caller, f"mcp_{operation}")
                    for job_id in (foreign, unknown_id):
                        response = rest(job_id)
                        assert response.status_code == 404, (actor, operation, job_id, response.text)
                        assert response.json() == _NOT_FOUND_REST
                        assert mcp(job_id) == _NOT_FOUND_MCP
        assert writes.attempts == 0
        assert persisted_statuses(tmp_path / JOBS_FILE_NAME) == before
        assert {job_id: _stored(client, job_id) for job_id in before_jobs} == before_jobs

        # presence anchor: each key does reach its own jobs, so the 404s above were the namespace rule
        for ns, caller in callers.items():
            assert caller.rest_resume(failed[ns]).status_code == 202
            cancelled = caller.rest_cancel(running[ns])
            assert cancelled.status_code == 202
            assert cancelled.json()["status"] == "CANCELLING"


def test_cancel_pending_running_and_queued_give_the_same_body_on_rest_and_mcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S14, S15: ``PENDING`` and ``RUNNING`` become ``CANCELLING`` (REST ``202``), a ``QUEUED`` export, import and migration ``CANCELLED`` (REST ``200``)."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        caller = _Caller(client, api_key)
        cases: list[tuple[str, Any, int, JobStatus, bool]] = [
            # (label, seed() -> job id, REST status, status after, cancelled_before_start)
            ("pending", lambda: _ingest(client, JobStatus.PENDING), 202, JobStatus.CANCELLING, True),
            ("running", lambda: _export(client, JobStatus.RUNNING), 202, JobStatus.CANCELLING, False),
            ("queued export", lambda: _export(client, JobStatus.QUEUED), 200, JobStatus.CANCELLED, False),
            ("queued import", lambda: _failed_import(client, tmp_path, status=JobStatus.QUEUED), 200, JobStatus.CANCELLED, False),
            ("queued migration", lambda: _migration(client, JobStatus.QUEUED), 200, JobStatus.CANCELLED, False),
        ]
        cancelled: list[str] = []
        with _paused_scheduler():
            for label, seed, rest_status, status_after, before_start in cases:
                via_rest, via_mcp = seed(), seed()
                rest = caller.rest_cancel(via_rest)
                mcp = caller.mcp_cancel(via_mcp)
                assert rest.status_code == rest_status, (label, rest.text)
                body = rest.json()
                assert body["status"] == mcp["status"] == status_after.value, label
                assert body["job_id"] == via_rest
                assert mcp["job_id"] == via_mcp
                _same(body, mcp)
                for job_id, wire in ((via_rest, body), (via_mcp, mcp)):
                    stored = _stored(client, job_id)
                    assert wire == job_to_dict(stored), label
                    assert stored.status is status_after, label
                    assert stored.cancel_requested is True, label
                    assert stored.cancelled_before_start is before_start, label
                    assert persisted_statuses(tmp_path / JOBS_FILE_NAME)[job_id] == status_after.value, label
                if status_after is JobStatus.CANCELLED:
                    cancelled += [via_rest, via_mcp]
        assert len(cancelled) == 6

        # the scheduler never starts a cancelled job
        _assert_scheduler_skips(client, tmp_path, cancelled)


def test_resume_then_cancel_with_a_paused_scheduler_ends_cancelled_and_a_later_resume_names_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S16: a job resumed and cancelled while ``QUEUED`` ends ``CANCELLED`` on each interface; a later resume names ``CANCELLED``."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        caller = _Caller(client, api_key)
        with _paused_scheduler():
            via_rest = _failed_import(client, tmp_path)
            via_mcp = _failed_import(client, tmp_path)

            assert caller.rest_resume(via_rest).json()["status"] == "QUEUED"
            assert caller.mcp_resume(via_mcp)["status"] == "QUEUED"
            rest = caller.rest_cancel(via_rest)
            mcp = caller.mcp_cancel(via_mcp)
            assert rest.status_code == 200, rest.text
            assert rest.json()["status"] == mcp["status"] == "CANCELLED"
            _same(rest.json(), mcp)
            for job_id in (via_rest, via_mcp):
                stored = _stored(client, job_id)
                assert stored.status is JobStatus.CANCELLED
                assert stored.cancel_requested is True
                assert stored.cancelled_before_start is False
                assert persisted_statuses(tmp_path / JOBS_FILE_NAME)[job_id] == "CANCELLED"

            before = persisted_statuses(tmp_path / JOBS_FILE_NAME)
            with recording_job_writes() as writes:
                again_rest = caller.rest_resume(via_rest)
                again_mcp = caller.mcp_resume(via_mcp)
            detail = _not_failed_detail("CANCELLED")
            assert again_rest.status_code == 409, again_rest.text
            assert again_rest.json() == {"detail": detail}
            assert again_mcp == {"error": detail, "code": _NOT_FAILED_CODE}
            assert writes.attempts == 0
            assert persisted_statuses(tmp_path / JOBS_FILE_NAME) == before

        _assert_scheduler_skips(client, tmp_path, [via_rest, via_mcp])


def test_unfinished_sync_and_description_jobs_answer_their_conflict_on_rest_and_mcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S18: a sync and a description job that are not finished cannot be cancelled; the job is unchanged, nothing is written."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        caller = _Caller(client, api_key)
        job_store = client.app.state.job_store
        sync_id = job_store.create_sync().job_id
        description_id = job_store.create_description("docs").job_id
        before = persisted_statuses(tmp_path / JOBS_FILE_NAME)
        before_jobs = {job_id: _stored(client, job_id) for job_id in (sync_id, description_id)}

        with recording_job_writes() as writes:
            for job_id, detail in ((sync_id, _SYNC_DETAIL), (description_id, _DESCRIPTION_DETAIL)):
                rest = caller.rest_cancel(job_id)
                assert rest.status_code == 409, rest.text
                assert rest.json() == {"detail": detail}
                assert caller.mcp_cancel(job_id) == {"error": detail, "code": _NOT_CANCELLABLE_CODE}
        assert writes.attempts == 0
        assert persisted_statuses(tmp_path / JOBS_FILE_NAME) == before
        assert {job_id: _stored(client, job_id) for job_id in before_jobs} == before_jobs
        assert before == {sync_id: "RUNNING", description_id: "RUNNING"}

        # presence anchor: once finished, the same calls answer the unchanged job instead of the conflict
        for job_id in (sync_id, description_id):
            job_store.update(job_id, status=JobStatus.DONE)
            rest = caller.rest_cancel(job_id)
            assert rest.status_code == 200
            assert rest.json()["status"] == caller.mcp_cancel(job_id)["status"] == "DONE"


def test_running_migration_and_unfinished_rebuild_and_reindex_are_refused_and_nothing_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S25, S54: a ``RUNNING`` or ``CANCELLING`` migration, community rebuild and metadata reindex are refused on REST and MCP, one text per kind.

    The rebuild and the reindex job are each created by their route (``_community_rebuild_task`` and
    ``ReindexService._run_metadata_reindex`` are held, so the job stays ``RUNNING`` and its task is never touched); a ``QUEUED``
    migration, which no task has started, still cancels.
    """
    collection_dir = tmp_path / "collection_dir"
    collection_dir.mkdir()
    (collection_dir / "sample.txt").write_text("Hello world. A test document.", encoding="utf-8")
    collection = path_to_collection_name(str(collection_dir))
    install_graph_engine_stub(monkeypatch, empty=True)

    async def _held_task(*_args: Any, **_kwargs: Any) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(routes_graph, "_community_rebuild_task", _held_task)
    monkeypatch.setattr(ReindexService, "_run_metadata_reindex", _held_task)
    toml_content = f"[collections]\ncollections=[{str(collection_dir)!r}]\n"
    with _paused_scheduler(), make_real_app(tmp_path, monkeypatch, mcp_enabled=True, graph_enabled=True, toml_content=toml_content) as (
        client,
        _cfg,
        api_key,
    ):
        caller = _Caller(client, api_key)
        headers = {"Authorization": f"Bearer {api_key}"}
        job_store = client.app.state.job_store
        ingest_file_via_path(client, collection, str(collection_dir / "sample.txt"), api_key=api_key)
        rebuild = client.post(f"/graph/{collection}/rebuild-communities", headers=headers)
        reindex = client.post(f"/collections/{collection}/reindex-metadata", json={}, headers=headers)
        assert rebuild.status_code == 202, rebuild.text
        assert reindex.status_code == 202, reindex.text
        assert rebuild.json()["status"] == reindex.json()["status"] == "RUNNING"
        # (job id, status the job is refused in, refusal text); the CANCELLING twins are written straight to the store
        refused = [
            (_migration(client, JobStatus.RUNNING), JobStatus.RUNNING, _MIGRATION_DETAIL),
            (_migration(client, JobStatus.CANCELLING), JobStatus.CANCELLING, _MIGRATION_DETAIL),
            (rebuild.json()["job_id"], JobStatus.RUNNING, _REBUILD_DETAIL),
            (job_store.create_community_rebuild(collection).job_id, JobStatus.CANCELLING, _REBUILD_DETAIL),
            (reindex.json()["job_id"], JobStatus.RUNNING, _REINDEX_DETAIL),
            (job_store.create_metadata_reindex(collection).job_id, JobStatus.CANCELLING, _REINDEX_DETAIL),
        ]
        for job_id, status, _detail in refused:
            if status is JobStatus.CANCELLING:
                job_store.update(job_id, status=status)
        before = persisted_statuses(tmp_path / JOBS_FILE_NAME)
        before_jobs = {job_id: _stored(client, job_id) for job_id, _, _ in refused}
        assert {job_id: before[job_id] for job_id, _, _ in refused} == {job_id: status.value for job_id, status, _ in refused}

        with recording_job_writes() as writes:
            for job_id, _status, detail in refused:
                rest = caller.rest_cancel(job_id)
                assert rest.status_code == 409, (job_id, rest.text)
                assert rest.json() == {"detail": detail}
                assert caller.mcp_cancel(job_id) == {"error": detail, "code": _NOT_CANCELLABLE_CODE}
        assert writes.attempts == 0
        assert persisted_statuses(tmp_path / JOBS_FILE_NAME) == before
        assert {job_id: _stored(client, job_id) for job_id in before_jobs} == before_jobs

        # a QUEUED migration (a resumed one, never started) cancels straight away, one job per interface
        queued_rest, queued_mcp = _migration(client, JobStatus.QUEUED), _migration(client, JobStatus.QUEUED)
        rest = caller.rest_cancel(queued_rest)
        mcp = caller.mcp_cancel(queued_mcp)
        assert rest.status_code == 200, rest.text
        assert rest.json()["status"] == mcp["status"] == "CANCELLED"
        _same(rest.json(), mcp)
        assert all(_stored(client, job_id).cancelled_before_start is False for job_id in (queued_rest, queued_mcp))

        # presence anchor: a finished job of each kind is returned unchanged (200), not refused
        for job_id, _status, _detail in refused[:1] + refused[2:3] + refused[4:5]:
            job_store.update(job_id, status=JobStatus.DONE)
            rest = caller.rest_cancel(job_id)
            assert rest.status_code == 200, rest.text
            assert rest.json()["status"] == caller.mcp_cancel(job_id)["status"] == "DONE"
