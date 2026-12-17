"""BE-12 (interface-parity 06-JOB-RESUME-CANCEL): what the service does on a real app and a real file-backed job store.

The interface tests (REST, MCP, CLI) drive ``JobsService.resume`` and ``JobsService.cancel`` on seeded jobs; these tests
prove the behaviour they cannot reach from outside: a persist failure of either exception type, a cancel racing the
scheduler's promotion, an import held mid-``ingesting``, a reloaded store, a queued backup export and the two accepted
leftovers (S52 and S53). Both ``DELETE /jobs/{id}`` / ``POST /jobs/{id}/resume`` and the MCP tools ``cancel_job`` /
``resume_job`` run over the same app, so one answer on one is the answer on the other.

A test that seeds ``QUEUED`` jobs pauses the scheduler (``JobScheduler._tick`` patched out), as
``test_migrate_crash_resume_e2e.py`` does, so nothing claims them before the call under test.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import archon_search.jobs.backup_loop as backup_loop_module
from archon_search.constants import DEFAULT_NAMESPACE
from archon_search.jobs.export_archive import exports_dir
from archon_search.jobs.model import job_to_dict
from archon_search.jobs.scheduler import JobScheduler
from archon_search.jobs.store import PROCESS_RESTART_ERROR, JobStore
from archon_search.paths import get_data_dir
from archon_search.server.routes_export import is_ingesting_cancel_leftover
from archon_search.services.service_error import (
    INTERNAL_ERROR_CODE,
    JOB_NOT_CANCELLABLE_CODE,
    JOB_NOT_FAILED_CODE,
    MIGRATION_JOB_NOT_CANCELLABLE_DETAIL,
    REST_INTERNAL_ERROR_DETAIL,
    SYNC_JOB_NOT_CANCELLABLE_DETAIL,
)
from archon_search.types import IngestJob, JobStatus, MigrationKind
from tests._job_store_faults import (
    JOB_WRITE_FAILURES,
    assert_error_logged_with_traceback,
    failing_job_writes,
    persisted_statuses,
)
from tests.integration.conftest import (
    JOBS_FILE_NAME,
    ingest_file_via_path,
    make_real_app,
    mcp_initialize,
    mcp_tool_call,
)
from tests.test_import_worker import _chunk, _doc_id, _make_archive

pytestmark = pytest.mark.integration

_SERVICE_LOGGER = "archon_search.services.jobs_service"
_STORE_LOGGER = "archon_search.jobs.store"
_WAIT_SECONDS = 30.0
_POLL_SECONDS = 0.02
_ARCHIVE_DOCS = 6
_CHECKPOINT_INTERVAL = 2
_COLLECTION = "be12-target"
_ALREADY_EXISTS = f"collection {_COLLECTION!r} already exists; use force_overwrite=true to overwrite"
_BATCH_FAILURE = "be12 simulated batch failure"


def _not_failed_detail(status: JobStatus) -> str:
    return f"job is {status.value}; only a FAILED job can be resumed"


@contextmanager
def _paused_scheduler() -> Iterator[None]:
    """No tick promotes a ``QUEUED`` job while the block runs."""
    with patch.object(JobScheduler, "_tick", lambda self: None):
        yield


def _wait_for(condition: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + _WAIT_SECONDS
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(_POLL_SECONDS)
    pytest.fail(f"timed out waiting for {what}")


def _now() -> str:
    return datetime.now(UTC).isoformat()


class _Api:
    """One caller of the real app on both interfaces; ``operation`` is ``"resume"`` or ``"cancel"``."""

    def __init__(self, client: TestClient, key: str, *, mcp: bool = True) -> None:
        self.client = client
        self.key = key
        self.headers = {"Authorization": f"Bearer {key}"}
        self.session = mcp_initialize(client, key) if mcp else ""

    def rest(self, operation: str, job_id: str) -> Any:
        if operation == "resume":
            return self.client.post(f"/jobs/{job_id}/resume", headers=self.headers)
        return self.client.delete(f"/jobs/{job_id}", headers=self.headers)

    def mcp(self, operation: str, job_id: str) -> dict[str, Any]:
        return mcp_tool_call(self.client, self.key, self.session, f"{operation}_job", {"job_id": job_id})

    def call(self, via: str, operation: str, job_id: str) -> tuple[int | None, dict[str, Any]]:
        """``(REST status or None for MCP, JSON body)`` of one call on interface *via*."""
        if via == "rest":
            response = self.rest(operation, job_id)
            return response.status_code, response.json()
        return None, self.mcp(operation, job_id)


def _seed_export(
    job_store: JobStore, status: JobStatus, tmp_path: Path, *, source: str = "user", **fields: object
) -> str:
    job = job_store.create_export(
        "docs", str(tmp_path / "out.tar.gz"), str(tmp_path / f"{uuid.uuid4()}.tmp"), source=source  # type: ignore[arg-type]
    )
    if status is not JobStatus.QUEUED:
        job_store.update(job.job_id, status=status, **fields)
    return job.job_id


def _seed_import(job_store: JobStore, status: JobStatus, archive: Path, **fields: object) -> str:
    job = job_store.create_import("docs", str(archive), False, False, "fail")
    if status is not JobStatus.QUEUED:
        job_store.update(job.job_id, status=status, **fields)
    return job.job_id


def _seed_migration(job_store: JobStore, status: JobStatus, **fields: object) -> str:
    job = job_store.create_migration("docs", MigrationKind.REWRITE, True, status=status)
    if fields:
        job_store.update(job.job_id, **fields)
    return job.job_id


def _seed_ingest(job_store: JobStore, status: JobStatus, **fields: object) -> str:
    return job_store.create_job(
        IngestJob(job_id=str(uuid.uuid4()), status=status, created_at=_now(), updated_at=_now(), **fields)  # type: ignore[arg-type]
    ).job_id


# --------------------------------------------------------------------------------------------------------------------
# S10, S22: a store write failure answers `internal error` on both interfaces and leaves the job as it was
# --------------------------------------------------------------------------------------------------------------------


def _seed_for_write_failure(operation: str, job_store: JobStore, tmp_path: Path) -> list[str]:
    if operation == "resume":
        archive = tmp_path / "failed.tar.gz"
        archive.write_bytes(b"archive")
        return [
            _seed_export(job_store, JobStatus.FAILED, tmp_path, error=PROCESS_RESTART_ERROR),
            _seed_import(job_store, JobStatus.FAILED, archive, error=PROCESS_RESTART_ERROR),
        ]
    return [
        _seed_ingest(job_store, JobStatus.PENDING),
        _seed_export(job_store, JobStatus.RUNNING, tmp_path),
        _seed_export(job_store, JobStatus.QUEUED, tmp_path),
    ]


@pytest.mark.parametrize("operation", ["resume", "cancel"])
@pytest.mark.parametrize("failure", JOB_WRITE_FAILURES)
def test_store_write_failure_answers_internal_error_on_rest_and_mcp_with_the_job_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: BaseException,
    operation: str,
) -> None:
    cause = str(failure)
    with _paused_scheduler(), make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, key):
        job_store = client.app.state.job_store
        api = _Api(client, key)
        ids = _seed_for_write_failure(operation, job_store, tmp_path)
        before = {job_id: job_store.get(job_id) for job_id in ids}
        disk_before = persisted_statuses(tmp_path / JOBS_FILE_NAME)
        caplog.clear()
        with caplog.at_level(logging.DEBUG), failing_job_writes(exc=failure) as writes:
            rest = [api.rest(operation, job_id) for job_id in ids]
            mcp = [api.mcp(operation, job_id) for job_id in ids]
        after = {job_id: job_store.get(job_id) for job_id in ids}
        disk_after = persisted_statuses(tmp_path / JOBS_FILE_NAME)

    assert writes.attempts >= 2 * len(ids)  # each call really tried to persist
    assert [response.status_code for response in rest] == [500] * len(ids)
    assert [response.json() for response in rest] == [{"detail": REST_INTERNAL_ERROR_DETAIL}] * len(ids)
    assert mcp == [{"error": REST_INTERNAL_ERROR_DETAIL, "code": INTERNAL_ERROR_CODE}] * len(ids)
    assert cause not in str([response.text for response in rest]) + str(mcp)
    assert after == before  # in memory: status and every other field
    assert disk_after == disk_before  # on disk
    assert_error_logged_with_traceback(caplog, _SERVICE_LOGGER)
    service_errors = [r for r in caplog.records if r.name == _SERVICE_LOGGER and r.levelno >= logging.ERROR]
    assert len(service_errors) == 2 * len(ids)  # one line per failed call
    # The cause reaches the log of the service (and of the store whose corrective rewrite fails the same way), never
    # that of an adapter: no ``archon_search.server`` logger repeats it.
    holding_the_cause = {record.name for record in caplog.records if cause in logging.Formatter().format(record)}
    assert _SERVICE_LOGGER in holding_the_cause
    assert holding_the_cause <= {_SERVICE_LOGGER, _STORE_LOGGER}


# --------------------------------------------------------------------------------------------------------------------
# S48: telemetry on, nothing enqueued
# --------------------------------------------------------------------------------------------------------------------


def test_telemetry_enabled_enqueues_nothing_for_resume_or_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with _paused_scheduler(), make_real_app(tmp_path, monkeypatch, telemetry_enabled=True, mcp_enabled=True) as (
        client,
        _cfg,
        key,
    ):
        job_store = client.app.state.job_store
        enqueued: list[Any] = []
        monkeypatch.setattr(client.app.state.telemetry_writer, "enqueue", enqueued.append)
        api = _Api(client, key)
        failed = [_seed_export(job_store, JobStatus.FAILED, tmp_path) for _ in range(2)]
        queued = [_seed_export(job_store, JobStatus.QUEUED, tmp_path) for _ in range(3)]
        sync_job = job_store.create_sync().job_id
        caplog.clear()
        with caplog.at_level(logging.DEBUG):
            resumed = [api.rest("resume", failed[0]).status_code, api.mcp("resume", failed[1])["status"]]
            refused_resume = [api.rest("resume", failed[0]).status_code, api.mcp("resume", failed[1])["code"]]
            cancelled = [api.rest("cancel", queued[0]).status_code, api.mcp("cancel", queued[1])["status"]]
            sync_refusal = api.rest("cancel", sync_job)
            refused_cancel = [sync_refusal.status_code, api.mcp("cancel", sync_job)["code"]]
            quiet_lines = [r for r in caplog.records if r.name == _SERVICE_LOGGER]
            with failing_job_writes():
                failed_write = [api.rest("cancel", queued[2]).status_code, api.mcp("cancel", queued[2])["code"]]

    assert resumed == [202, "QUEUED"]
    assert refused_resume == [409, JOB_NOT_FAILED_CODE]
    assert cancelled == [200, "CANCELLED"]
    assert refused_cancel == [409, JOB_NOT_CANCELLABLE_CODE]
    assert sync_refusal.json() == {"detail": SYNC_JOB_NOT_CANCELLABLE_DETAIL}
    assert failed_write == [500, INTERNAL_ERROR_CODE]
    assert enqueued == []
    assert quiet_lines == []  # no success and no refusal logs a line from the service
    store_failures = [r for r in caplog.records if r.name == _SERVICE_LOGGER]
    assert [r.levelno for r in store_failures] == [logging.ERROR, logging.ERROR]


# --------------------------------------------------------------------------------------------------------------------
# S20: the scheduler promotes the job between the service's read and its write
# --------------------------------------------------------------------------------------------------------------------


def _other_writers(job_store: JobStore, monkeypatch: pytest.MonkeyPatch, script: dict[str, list[JobStatus]]) -> list[str]:
    """Before each service ``transition`` of a job in *script*, another writer moves it to the next scripted status.

    Returns the log of the service's own attempts as ``"<from statuses>-><to status>"`` strings.
    """
    real_transition = job_store.transition
    attempts: list[str] = []

    def transition(job_id: str, from_statuses: set[JobStatus], to_status: JobStatus, **fields: object) -> Any:
        attempts.append("|".join(sorted(s.value for s in from_statuses)) + "->" + to_status.value)
        if script.get(job_id):
            job_store.update(job_id, status=script[job_id].pop(0))
        return real_transition(job_id, from_statuses, to_status, **fields)

    monkeypatch.setattr(job_store, "transition", transition)
    return attempts


@pytest.mark.parametrize("via", ["rest", "mcp"])
def test_cancel_after_the_job_was_promoted_between_read_and_write_is_handled_as_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, via: str
) -> None:
    with _paused_scheduler(), make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, key):
        job_store = client.app.state.job_store
        api = _Api(client, key)
        export = _seed_export(job_store, JobStatus.QUEUED, tmp_path)
        migration = _seed_migration(job_store, JobStatus.QUEUED)
        # A double miss: promoted, then finished by the task before the second write.
        racing = _seed_export(job_store, JobStatus.QUEUED, tmp_path)
        attempts = _other_writers(
            job_store,
            monkeypatch,
            {
                export: [JobStatus.RUNNING],
                migration: [JobStatus.RUNNING],
                racing: [JobStatus.RUNNING, JobStatus.DONE],
            },
        )

        export_status, export_body = api.call(via, "cancel", export)
        export_attempts = list(attempts)
        attempts.clear()
        migration_status, migration_body = api.call(via, "cancel", migration)
        attempts.clear()
        racing_status, racing_body = api.call(via, "cancel", racing)
        racing_attempts = list(attempts)

        promoted = job_store.get(export)
        refused = job_store.get(migration)

    # A promoted export is a RUNNING one: stopping, with the flag a restart reads as "the task ran".
    assert export_attempts == ["QUEUED->CANCELLED", "RUNNING->CANCELLING"]
    assert export_status in (202, None)
    assert export_body["status"] == "CANCELLING"
    assert promoted.status is JobStatus.CANCELLING
    assert promoted.cancel_requested is True
    assert promoted.cancelled_before_start is False
    # A promoted migration is RUNNING: the re-read answers the S25 conflict, and nothing is written.
    assert migration_status in (409, None)
    assert migration_body == (
        {"detail": MIGRATION_JOB_NOT_CANCELLABLE_DETAIL}
        if via == "rest"
        else {"error": MIGRATION_JOB_NOT_CANCELLABLE_DETAIL, "code": JOB_NOT_CANCELLABLE_CODE}
    )
    assert refused.status is JobStatus.RUNNING
    assert refused.cancel_requested is False
    # Two misses: the re-read job is returned as it is, the DONE the task wrote, not an error.
    assert racing_attempts == ["QUEUED->CANCELLED", "RUNNING->CANCELLING"]
    assert racing_status in (200, None)
    assert racing_body["status"] == "DONE"
    assert job_store.get(racing).status is JobStatus.DONE
    assert job_store.get(racing).cancel_requested is False


# --------------------------------------------------------------------------------------------------------------------
# Imports: a gate on the store's batch write holds or fails a real import after its first batch
# --------------------------------------------------------------------------------------------------------------------


class _ImportGate:
    """Wraps ``search_store.ingest_chunks``: the first batch is stored, then the import holds or its next batch fails."""

    def __init__(self, search_store: Any, monkeypatch: pytest.MonkeyPatch, *, mode: str) -> None:
        self.first_batch_stored = threading.Event()
        self._release = threading.Event()
        self._mode = mode
        self._calls = 0
        real_ingest = search_store.ingest_chunks

        async def ingest_chunks(*args: object, **kwargs: object) -> object:
            self._calls += 1
            if self._calls == 2 and self._mode == "fail":
                raise RuntimeError(_BATCH_FAILURE)
            result = await real_ingest(*args, **kwargs)
            if self._calls == 1:
                self.first_batch_stored.set()
                while self._mode == "hold" and not self._release.is_set():
                    await asyncio.sleep(_POLL_SECONDS)
            return result

        monkeypatch.setattr(search_store, "ingest_chunks", ingest_chunks)

    def release(self) -> None:
        self._release.set()


def _write_archive(embedding_model: str) -> Path:
    """A valid archive of ``_ARCHIVE_DOCS`` chunks in the default namespace's export directory (importable by REST)."""
    directory = exports_dir(get_data_dir(), DEFAULT_NAMESPACE)
    directory.mkdir(parents=True, exist_ok=True)
    archive = directory / f"{_COLLECTION}.tar.gz"
    doc_id = _doc_id()
    _make_archive(
        archive, _COLLECTION, [_chunk(doc_id, index) for index in range(_ARCHIVE_DOCS)], active_embedding_model=embedding_model
    )
    return archive


def _stored_chunks(client: TestClient) -> int:
    search_store = client.app.state.search_store
    return int(client.portal.call(search_store.count_chunks, _COLLECTION, DEFAULT_NAMESPACE))


@pytest.mark.parametrize("via", ["rest", "mcp"])
def test_held_import_cancelled_ends_cancelled_with_batches_kept_and_resume_names_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, via: str
) -> None:
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, cfg, key):
        cfg.jobs.checkpoint_interval = _CHECKPOINT_INTERVAL
        job_store = client.app.state.job_store
        api = _Api(client, key)
        archive = _write_archive(cfg.embedding_model)
        gate = _ImportGate(client.app.state.search_store, monkeypatch, mode="hold")

        posted = client.post(f"/collections/{_COLLECTION}/import", json={"path": str(archive)}, headers=api.headers)
        assert posted.status_code == 202, posted.text
        job_id = posted.json()["job_id"]
        assert gate.first_batch_stored.wait(_WAIT_SECONDS), "the import never stored its first batch"

        # The task is mid-ingesting: the call returns at once, the job keeps running until the task checks the flag.
        status, body = api.call(via, "cancel", job_id)
        assert status in (202, None)
        assert body["status"] == "CANCELLING"
        held = job_store.get(job_id)
        assert held.status is JobStatus.CANCELLING
        assert held.cancel_requested is True
        assert held.cancelled_before_start is False

        gate.release()
        _wait_for(lambda: job_store.get(job_id).status is JobStatus.CANCELLED, "the import to end CANCELLED")
        finished = job_store.get(job_id)
        stored = _stored_chunks(client)
        resumed_rest = api.rest("resume", job_id)
        resumed_mcp = api.mcp("resume", job_id)

    assert (finished.progress or {}).get("phase") == "ingesting"
    assert stored == _CHECKPOINT_INTERVAL  # the batch written before the flag was read stays; nothing was rolled back
    assert resumed_rest.status_code == 409
    assert resumed_rest.json() == {"detail": _not_failed_detail(JobStatus.CANCELLED)}
    assert resumed_mcp == {"error": _not_failed_detail(JobStatus.CANCELLED), "code": JOB_NOT_FAILED_CODE}


# --------------------------------------------------------------------------------------------------------------------
# S52: a resumed then cancelled `ingesting` import lets a same-name import through to `already exists`
# --------------------------------------------------------------------------------------------------------------------


def test_resumed_then_cancelled_ingesting_import_lets_a_same_name_import_through_to_already_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, cfg, key):
        cfg.jobs.checkpoint_interval = _CHECKPOINT_INTERVAL
        job_store = client.app.state.job_store
        api = _Api(client, key)
        archive = _write_archive(cfg.embedding_model)
        _ImportGate(client.app.state.search_store, monkeypatch, mode="fail")
        import_url = f"/collections/{_COLLECTION}/import"

        posted = client.post(import_url, json={"path": str(archive)}, headers=api.headers)
        assert posted.status_code == 202, posted.text
        job_id = posted.json()["job_id"]
        _wait_for(lambda: job_store.get(job_id).status is JobStatus.FAILED, "the import to fail after its first batch")
        failed = job_store.get(job_id)
        assert (failed.progress or {}).get("phase") == "ingesting"
        assert failed.collection_claimed is True
        partial = _stored_chunks(client)
        assert partial == _CHECKPOINT_INTERVAL

        # The contrast: a FAILED import is no cancel leftover, so its partial collection answers 409 on both.
        assert is_ingesting_cancel_leftover(job_store, _COLLECTION, DEFAULT_NAMESPACE) is False
        before_rest = client.post(import_url, json={"path": str(archive)}, headers=api.headers)
        before_mcp = mcp_tool_call(
            client, key, api.session, "import_collection", {"collection": _COLLECTION, "path": str(archive)}
        )
        assert before_rest.status_code == 409
        assert before_rest.json()["error"] == "collection_exists"
        assert before_mcp["code"] == "collection_exists"

        with _paused_scheduler():
            resumed = api.rest("resume", job_id)
            cancelled = api.mcp("cancel", job_id)
            assert resumed.status_code == 202
            assert resumed.json()["status"] == "QUEUED"
            assert cancelled["status"] == "CANCELLED"
            leftover = job_store.get(job_id)
            assert leftover.collection_claimed is True
            assert leftover.collection_claim_revoked is False
            assert (leftover.progress or {}).get("phase") == "ingesting"
            assert is_ingesting_cancel_leftover(job_store, _COLLECTION, DEFAULT_NAMESPACE) is True

            # Both interfaces now let the same-name import through (the old 409 is gone) ...
            rest_import = client.post(import_url, json={"path": str(archive)}, headers=api.headers)
            mcp_import = mcp_tool_call(
                client, key, api.session, "import_collection", {"collection": _COLLECTION, "path": str(archive)}
            )
            assert rest_import.status_code == 202, rest_import.text
            assert mcp_import["status"] == "QUEUED"
            new_jobs = [rest_import.json()["job_id"], mcp_import["job_id"]]

        # ... and both jobs end FAILED with the documented error, the partial collection untouched.
        _wait_for(lambda: all(job_store.get(i).status is JobStatus.FAILED for i in new_jobs), "the new imports to fail")
        errors = [job_store.get(i).error for i in new_jobs]
        after = _stored_chunks(client)

    assert errors == [_ALREADY_EXISTS, _ALREADY_EXISTS]
    assert after == partial


# --------------------------------------------------------------------------------------------------------------------
# S26: a reloaded store
# --------------------------------------------------------------------------------------------------------------------


def _seed_restart_set(job_store: JobStore, tmp_path: Path, archive: Path) -> dict[str, str]:
    """Bulk jobs stopped while ``CANCELLING``, ``QUEUED`` bulk jobs, and an ingest cancelled while ``PENDING``."""
    return {
        "export_cancelling": _seed_export(job_store, JobStatus.CANCELLING, tmp_path, cancel_requested=True),
        "import_cancelling": _seed_import(job_store, JobStatus.CANCELLING, archive, cancel_requested=True),
        "migration_cancelling": _seed_migration(job_store, JobStatus.CANCELLING, cancel_requested=True),
        "export_queued": _seed_export(job_store, JobStatus.QUEUED, tmp_path),
        "import_queued": _seed_import(job_store, JobStatus.QUEUED, archive),
        "migration_queued": _seed_migration(job_store, JobStatus.QUEUED),
        "ingest_pending_cancelled": _seed_ingest(
            job_store, JobStatus.CANCELLING, cancel_requested=True, cancelled_before_start=True
        ),
    }


def test_store_reload_turns_cancelling_bulk_jobs_failed_and_keeps_queued_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = tmp_path / "restore.tar.gz"
    archive.write_bytes(b"archive")
    with _paused_scheduler():
        with make_real_app(tmp_path, monkeypatch) as (client, _cfg, _key):
            job_store = client.app.state.job_store
            by_rest = _seed_restart_set(job_store, tmp_path, archive)
            by_mcp = _seed_restart_set(job_store, tmp_path, archive)

        # The same data directory again: the store loads the file the first process left behind.
        with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, key):
            job_store = client.app.state.job_store
            api = _Api(client, key)
            reloaded = {name: (job_store.get(job_id).status, job_store.get(job_id).error) for name, job_id in by_rest.items()}
            for name in ("export", "import", "migration"):
                assert job_store.get(by_rest[f"{name}_cancelling"]).cancel_requested is True  # the flag survives the reload

            # A process_restart job resumes and a QUEUED job cancels, on both interfaces.
            resumed = {
                "rest": [api.rest("resume", by_rest[f"{name}_cancelling"]) for name in ("export", "import", "migration")],
                "mcp": [api.mcp("resume", by_mcp[f"{name}_cancelling"]) for name in ("export", "import", "migration")],
            }
            cancelled = {
                "rest": [api.rest("cancel", by_rest[f"{name}_queued"]) for name in ("export", "import", "migration")],
                "mcp": [api.mcp("cancel", by_mcp[f"{name}_queued"]) for name in ("export", "import", "migration")],
            }
            ingest_again = api.rest("cancel", by_rest["ingest_pending_cancelled"])
            final = {
                interface: {name: job_store.get(job_id).status for name, job_id in ids.items()}
                for interface, ids in (("rest", by_rest), ("mcp", by_mcp))
            }

    assert reloaded == {
        "export_cancelling": (JobStatus.FAILED, PROCESS_RESTART_ERROR),
        "import_cancelling": (JobStatus.FAILED, PROCESS_RESTART_ERROR),
        "migration_cancelling": (JobStatus.FAILED, PROCESS_RESTART_ERROR),
        "export_queued": (JobStatus.QUEUED, None),
        "import_queued": (JobStatus.QUEUED, None),
        "migration_queued": (JobStatus.QUEUED, None),
        "ingest_pending_cancelled": (JobStatus.CANCELLED, None),
    }
    assert [response.status_code for response in resumed["rest"]] == [202, 202, 202]
    assert [response.json()["status"] for response in resumed["rest"]] == ["QUEUED"] * 3
    assert [body["status"] for body in resumed["mcp"]] == ["QUEUED"] * 3
    assert [response.status_code for response in cancelled["rest"]] == [200, 200, 200]
    assert [response.json()["status"] for response in cancelled["rest"]] == ["CANCELLED"] * 3
    assert [body["status"] for body in cancelled["mcp"]] == ["CANCELLED"] * 3
    assert (ingest_again.status_code, ingest_again.json()["status"]) == (200, "CANCELLED")  # already over: unchanged
    for statuses in final.values():
        assert {name: status for name, status in statuses.items() if name.endswith("_cancelling")} == {
            "export_cancelling": JobStatus.QUEUED,
            "import_cancelling": JobStatus.QUEUED,
            "migration_cancelling": JobStatus.QUEUED,
        }
        assert {name: status for name, status in statuses.items() if name.endswith("_queued")} == {
            "export_queued": JobStatus.CANCELLED,
            "import_queued": JobStatus.CANCELLED,
            "migration_queued": JobStatus.CANCELLED,
        }


# --------------------------------------------------------------------------------------------------------------------
# S50: a queued backup export
# --------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("via", ["rest", "mcp"])
def test_queued_backup_sourced_export_cancelled_is_dropped_by_the_backup_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, via: str
) -> None:
    # Before make_real_app, as test_backup_dispatch_e2e.py: the completion loop starts with the short poll.
    monkeypatch.setattr(backup_loop_module, "_BACKUP_COMPLETION_POLL_SECONDS", 0.05)
    collection = "be12-backup"
    document = tmp_path / "backup.md"
    document.write_text("# Backup\n\nA document the backup trigger finds a collection for.\n" * 4)

    with make_real_app(tmp_path, monkeypatch, backup_enabled=True, mcp_enabled=True) as (client, cfg, key):
        job_store = client.app.state.job_store
        loop = client.app.state.backup_loop
        api = _Api(client, key)
        ingest_file_via_path(client, collection, str(document), api_key=key)
        with _paused_scheduler(), caplog.at_level(logging.INFO, logger=backup_loop_module.__name__):
            trigger = client.post("/backup/trigger", headers=api.headers)
            assert trigger.status_code == 202, trigger.text
            job_id = next(item["job_id"] for item in trigger.json()["queued"] if item["collection"] == collection)
            queued = job_store.get(job_id)
            assert queued.status is JobStatus.QUEUED
            assert queued.source == "backup"
            assert loop.is_collection_in_flight(DEFAULT_NAMESPACE, collection) is True

            status, body = api.call(via, "cancel", job_id)
            _wait_for(
                lambda: not loop.is_collection_in_flight(DEFAULT_NAMESPACE, collection), "the backup loop to drop the job"
            )
        final = job_store.get(job_id)
        state = loop._load_state()
        archives = list(Path(cfg.backup.output_dir).rglob("*.tar.gz"))

    assert status in (200, None)
    assert body["status"] == "CANCELLED"
    assert final.status is JobStatus.CANCELLED
    assert state == {}  # a cancelled backup records no last_backup_at
    assert archives == []
    backup_lines = [r for r in caplog.records if r.name == backup_loop_module.__name__]
    assert any(r.getMessage() == f"Backup cancelled for {DEFAULT_NAMESPACE}/{collection}" for r in backup_lines)
    assert [r for r in backup_lines if r.levelno >= logging.WARNING] == []


# --------------------------------------------------------------------------------------------------------------------
# S53: the accepted leak of a queued export's temp file
# --------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("via", ["rest", "mcp"])
def test_queued_export_with_a_stale_tmp_file_cancelled_leaves_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, via: str
) -> None:
    stale = tmp_path / ".export-stale.jsonl.tmp"
    stale_bytes = b'{"doc_id": "partial", "text": "left by the process that died"}\n'
    with _paused_scheduler(), make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, key):
        job_store = client.app.state.job_store
        api = _Api(client, key)
        job_id = job_store.create_export("docs", str(tmp_path / "out.tar.gz"), str(stale)).job_id
        job_store.update(job_id, status=JobStatus.FAILED, error=PROCESS_RESTART_ERROR)
        stale.write_bytes(stale_bytes)

        # The leftover is what a restart leaves; resume re-queues the job without touching the file ...
        resumed_status, resumed = api.call(via, "resume", job_id)
        assert resumed["status"] == "QUEUED"
        assert stale.read_bytes() == stale_bytes
        # ... and a cancel of the QUEUED job runs no task, so no cleanup either.
        status, body = api.call(via, "cancel", job_id)
        final = job_store.get(job_id)

    assert resumed_status in (202, None)
    assert status in (200, None)
    assert body["status"] == "CANCELLED"
    assert final.status is JobStatus.CANCELLED
    assert job_to_dict(final)["status"] == "CANCELLED"
    assert stale.read_bytes() == stale_bytes  # the accepted leak (S53)
