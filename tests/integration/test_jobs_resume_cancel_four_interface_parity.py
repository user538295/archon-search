"""Resume and cancel of a job over REST, MCP and the CLI bridge on one real app (06-JOBCTL, BE-14).

The pattern of ``test_be22_four_interface_parity.py``: one ``make_real_app`` with MCP mounted and a real file-backed
``JobStore``, the same job state seeded once per interface (one job per interface), and the three answers compared.
REST is ``POST /jobs/{id}/resume`` and ``DELETE /jobs/{id}``, MCP is ``resume_job`` and ``cancel_job`` over JSON-RPC,
and the CLI is ``archon-search jobs resume|cancel --json`` through the in-process bridge, which proxies the same two
routes.  A job body must be equal on the three apart from its id and ``updated_at`` (and ``created_at`` where the jobs
were created by the store itself); a refusal must carry one text.  The REST-and-MCP-only proofs are in
``test_jobs_resume_cancel_real_app.py`` (BE-11) and the service behaviour in
``test_jobs_resume_cancel_service_real_app.py`` (BE-12); the scheduler's tick is paused with
``patch.object(JobScheduler, "_tick", ...)`` as they do, so a ``QUEUED`` job stays ``QUEUED``.

The wire texts are pinned here, not imported, so a change of the source text fails a test.

Run with:
    uv run pytest tests/integration/test_jobs_resume_cancel_four_interface_parity.py --no-cov
"""
from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from archon_search.cli.main import main
from archon_search.jobs.model import job_to_dict
from archon_search.jobs.scheduler import JobScheduler
from archon_search.types import (
    ExportJob,
    ImportJob,
    IngestJob,
    JobStatus,
    MigrationJob,
    MigrationKind,
)
from tests._cli_testclient_bridge import CliBridge, cli_against_app
from tests._job_store_faults import persisted_statuses, recording_job_writes
from tests.integration.conftest import (
    JOBS_FILE_NAME,
    make_real_app,
    mcp_initialize,
    mcp_tool_call,
)

pytestmark = pytest.mark.integration

_INTERFACES = ("rest", "mcp", "cli")
_STAMP = datetime.now(UTC).isoformat()  # recent: the store evicts old finished jobs on every write
_SHARED_ARCHIVE = "shared.tar.gz"
_PROCESS_RESTART = "process_restart"

_NOT_CANCELLABLE_CODE = "job_not_cancellable"
_NOT_FAILED_CODE = "job_not_failed"
_SYNC_DETAIL = "a sync cannot be cancelled"
_DESCRIPTION_DETAIL = "a description job cannot be cancelled"
_MIGRATION_DETAIL = "a running migration cannot be cancelled; it cannot stop safely"
_REBUILD_DETAIL = "a running community rebuild cannot be cancelled; it cannot stop safely"
_REINDEX_DETAIL = "a running metadata reindex cannot be cancelled; it cannot stop safely"


def _not_failed_detail(status: str) -> str:
    return f"job is {status}; only a FAILED job can be resumed"


@contextmanager
def _paused_scheduler() -> Iterator[None]:
    """No tick promotes a ``QUEUED`` job while the block runs (the writer that would race a test)."""
    with patch.object(JobScheduler, "_tick", lambda self: None):
        yield


@dataclass(frozen=True)
class _Answer:
    """One interface's answer to one call, reduced to what the three share."""

    http_status: int | None  # REST only
    body: dict[str, Any] | None  # the job body of a success
    error: str | None  # the refusal text of a failure
    code: str | None  # MCP only

    @property
    def ok(self) -> bool:
        return self.body is not None


class _Interfaces:
    """One caller of one real app on all three interfaces; ``operation`` is ``"resume"`` or ``"cancel"``."""

    def __init__(self, client: TestClient, key: str, cli: CliBridge) -> None:
        self._client = client
        self._key = key
        self._cli = cli
        self._headers = {"Authorization": f"Bearer {key}"}
        self._session = mcp_initialize(client, key)

    def call(self, via: str, operation: str, job_id: str) -> _Answer:
        if via == "rest":
            if operation == "resume":
                response = self._client.post(f"/jobs/{job_id}/resume", headers=self._headers)
            else:
                response = self._client.delete(f"/jobs/{job_id}", headers=self._headers)
            payload = response.json()
            if response.is_success:
                return _Answer(response.status_code, payload, None, None)
            return _Answer(response.status_code, None, payload["detail"], None)
        if via == "mcp":
            payload = mcp_tool_call(self._client, self._key, self._session, f"{operation}_job", {"job_id": job_id})
            if "job_id" not in payload:  # a refusal is {"error", "code"}; a job body has its own (nullable) error field
                return _Answer(None, None, payload["error"], payload["code"])
            return _Answer(None, payload, None, None)
        run = self._cli.invoke(main, ["jobs", operation, job_id, "--json"])
        if run.exit_code == 0:
            assert run.stderr == "", run.stderr
            body = json.loads(run.stdout)
            assert run.stdout == json.dumps(body, indent=2, sort_keys=True) + "\n"
            return _Answer(None, body, None, None)
        assert run.exit_code == 1, run.output
        assert run.stdout == ""
        assert run.stderr.startswith("Error: ") and run.stderr.endswith("\n"), run.stderr
        return _Answer(None, None, run.stderr.removeprefix("Error: ").removesuffix("\n"), None)

    def all(self, operation: str, job_ids: dict[str, str]) -> dict[str, _Answer]:
        return {via: self.call(via, operation, job_ids[via]) for via in _INTERFACES}


def _same(bodies: dict[str, dict[str, Any]], *, volatile: frozenset[str] = frozenset({"job_id", "updated_at"})) -> None:
    """The job bodies of one job state on the interfaces: the same keys and values apart from *volatile* fields."""
    keys = {frozenset(body) for body in bodies.values()}
    assert len(keys) == 1, {via: sorted(body) for via, body in bodies.items()}
    comparable = {via: {k: v for k, v in body.items() if k not in volatile} for via, body in bodies.items()}
    first = next(iter(comparable.values()))
    assert all(body == first for body in comparable.values()), comparable


# ---------------------------------------------------------------------------------------------------------------------
# Seeding: one job per interface, the same state, fixed stamps so two jobs of a state differ in their id alone
# ---------------------------------------------------------------------------------------------------------------------


def _base(status: JobStatus, **fields: Any) -> dict[str, Any]:
    return {
        "job_id": str(uuid.uuid4()),
        "status": status,
        "created_at": _STAMP,
        "updated_at": _STAMP,
        "namespace": "default",
        **fields,
    }


def _create(client: TestClient, job: IngestJob) -> str:
    return client.app.state.job_store.create_job(job).job_id


def _import(client: TestClient, tmp_path: Path, status: JobStatus, **fields: Any) -> str:
    archive = tmp_path / _SHARED_ARCHIVE
    archive.write_bytes(b"not a real archive")
    return _create(
        client,
        ImportJob(
            **_base(status, **fields),
            collection="resumed-docs",
            archive_path=str(archive),
            progress={"processed": 3, "total": 10, "phase": "ingesting"},
            lines_consumed=3,
        ),
    )


def _export(client: TestClient, status: JobStatus, **fields: Any) -> str:
    return _create(
        client, ExportJob(**_base(status, **fields), collection="docs", output_path="/x/a.tar.gz", tmp_path="/x/.t")
    )


def _ingest(client: TestClient, status: JobStatus, **fields: Any) -> str:
    return _create(client, IngestJob(**_base(status, **fields), collection="docs"))


def _migration(client: TestClient, status: JobStatus, **fields: Any) -> str:
    return _create(
        client,
        MigrationJob(**_base(status, **fields), collection="docs", kind=MigrationKind.REWRITE, backup_confirmed=True),
    )


def _per_interface(seed: Callable[[], str]) -> dict[str, str]:
    return {via: seed() for via in _INTERFACES}


def _stored(client: TestClient, job_id: str) -> IngestJob:
    job = client.app.state.job_store.get(job_id)
    assert job is not None
    return job


def _bodies(answers: dict[str, _Answer]) -> dict[str, dict[str, Any]]:
    assert all(answer.ok for answer in answers.values()), answers
    return {via: answer.body for via, answer in answers.items() if answer.body is not None}


# ---------------------------------------------------------------------------------------------------------------------
# S1
# ---------------------------------------------------------------------------------------------------------------------


def test_resume_returns_one_body_on_rest_mcp_and_cli_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S1: a ``FAILED`` import with its archive, one job per interface: ``QUEUED`` and the same body; a second resume names ``QUEUED``."""
    with (
        _paused_scheduler(),
        make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key),
        cli_against_app(client, api_key, monkeypatch) as cli,
    ):
        api = _Interfaces(client, api_key, cli)
        ids = _per_interface(lambda: _import(client, tmp_path, JobStatus.FAILED, error="boom"))
        answers = api.all("resume", ids)
        stored = {via: _stored(client, job_id) for via, job_id in ids.items()}
        on_disk = persisted_statuses(tmp_path / JOBS_FILE_NAME)
        with recording_job_writes() as writes:
            again = api.all("resume", ids)
        after = persisted_statuses(tmp_path / JOBS_FILE_NAME)

    bodies = _bodies(answers)
    assert answers["rest"].http_status == 202
    for via, body in bodies.items():
        assert body["status"] == "QUEUED", via
        assert body["job_id"] == ids[via]
        assert body == job_to_dict(stored[via]), via
        assert stored[via].status is JobStatus.QUEUED
        assert on_disk[ids[via]] == "QUEUED"
        # the resume changes the status only: the failure's error, the progress and the archive survive
        assert body["error"] == "boom"
        assert body["progress"] == {"processed": 3, "total": 10, "phase": "ingesting"}
    _same(bodies)

    # one id never gets the same resume body twice: the second call is the not-FAILED conflict, the same text everywhere
    detail = _not_failed_detail("QUEUED")
    assert [answer.ok for answer in again.values()] == [False] * 3
    assert {answer.error for answer in again.values()} == {detail}
    assert again["rest"].http_status == 409
    assert again["mcp"].code == _NOT_FAILED_CODE
    assert writes.attempts == 0
    assert after == on_disk


# ---------------------------------------------------------------------------------------------------------------------
# S14, S15
# ---------------------------------------------------------------------------------------------------------------------


def test_cancel_returns_one_body_on_rest_mcp_and_cli_json_for_pending_running_and_queued(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S14, S15: ``PENDING`` and ``RUNNING`` become ``CANCELLING`` (REST ``202``); a ``QUEUED`` export, import and migration ``CANCELLED`` (``200``)."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        cases: list[tuple[str, Callable[[], str], int, JobStatus, bool]] = [
            # (label, seed() -> job id, REST status, status after, cancelled_before_start)
            ("pending", lambda: _ingest(client, JobStatus.PENDING), 202, JobStatus.CANCELLING, True),
            ("running", lambda: _export(client, JobStatus.RUNNING), 202, JobStatus.CANCELLING, False),
            ("queued export", lambda: _export(client, JobStatus.QUEUED), 200, JobStatus.CANCELLED, False),
            ("queued import", lambda: _import(client, tmp_path, JobStatus.QUEUED), 200, JobStatus.CANCELLED, False),
            ("queued migration", lambda: _migration(client, JobStatus.QUEUED), 200, JobStatus.CANCELLED, False),
        ]
        with _paused_scheduler(), cli_against_app(client, api_key, monkeypatch) as cli:
            api = _Interfaces(client, api_key, cli)
            for label, seed, rest_status, status_after, before_start in cases:
                ids = _per_interface(seed)
                answers = api.all("cancel", ids)
                bodies = _bodies(answers)
                assert answers["rest"].http_status == rest_status, label
                _same(bodies)
                for via, body in bodies.items():
                    stored = _stored(client, ids[via])
                    assert body["status"] == status_after.value, (label, via)
                    assert body["job_id"] == ids[via]
                    assert body == job_to_dict(stored), (label, via)
                    assert stored.status is status_after, (label, via)
                    assert stored.cancel_requested is True, (label, via)
                    assert stored.cancelled_before_start is before_start, (label, via)
                    assert persisted_statuses(tmp_path / JOBS_FILE_NAME)[ids[via]] == status_after.value, (label, via)

            # a cancel of an unchanged job is a no-op everywhere, so the bodies above were the first cancel's
            running = _per_interface(lambda: _export(client, JobStatus.RUNNING))
            first = _bodies(api.all("cancel", running))
            second = _bodies(api.all("cancel", running))
            assert {via: body["status"] for via, body in second.items()} == {via: "CANCELLING" for via in _INTERFACES}
            assert {via: body["updated_at"] for via, body in second.items()} == {
                via: body["updated_at"] for via, body in first.items()
            }


# ---------------------------------------------------------------------------------------------------------------------
# S18, S25, S54
# ---------------------------------------------------------------------------------------------------------------------


def test_unfinished_sync_description_migration_rebuild_reindex_cancel_answers_one_conflict_text_on_all_three(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S18, S25, S54: an unfinished sync, description, migration, community-rebuild and metadata-reindex job is refused with one text on the three; nothing is written."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        job_store = client.app.state.job_store

        def unfinished(create: Callable[[], Any], status: JobStatus) -> Callable[[], str]:
            def seed() -> str:
                job_id = create().job_id
                if status is not JobStatus.RUNNING:
                    job_store.update(job_id, status=status)
                return job_id

            return seed

        # (label, seed per interface, status, refusal text); a created sync, description, rebuild and reindex job is RUNNING
        cases: list[tuple[str, Callable[[], str], JobStatus, str]] = [
            ("sync", unfinished(job_store.create_sync, JobStatus.RUNNING), JobStatus.RUNNING, _SYNC_DETAIL),
            (
                "description",
                unfinished(lambda: job_store.create_description("docs"), JobStatus.RUNNING),
                JobStatus.RUNNING,
                _DESCRIPTION_DETAIL,
            ),
            ("running migration", lambda: _migration(client, JobStatus.RUNNING), JobStatus.RUNNING, _MIGRATION_DETAIL),
            ("cancelling migration", lambda: _migration(client, JobStatus.CANCELLING), JobStatus.CANCELLING, _MIGRATION_DETAIL),
            (
                "running rebuild",
                unfinished(lambda: job_store.create_community_rebuild("docs"), JobStatus.RUNNING),
                JobStatus.RUNNING,
                _REBUILD_DETAIL,
            ),
            (
                "cancelling rebuild",
                unfinished(lambda: job_store.create_community_rebuild("docs"), JobStatus.CANCELLING),
                JobStatus.CANCELLING,
                _REBUILD_DETAIL,
            ),
            (
                "running reindex",
                unfinished(lambda: job_store.create_metadata_reindex("docs"), JobStatus.RUNNING),
                JobStatus.RUNNING,
                _REINDEX_DETAIL,
            ),
            (
                "cancelling reindex",
                unfinished(lambda: job_store.create_metadata_reindex("docs"), JobStatus.CANCELLING),
                JobStatus.CANCELLING,
                _REINDEX_DETAIL,
            ),
        ]
        with _paused_scheduler(), cli_against_app(client, api_key, monkeypatch) as cli:
            api = _Interfaces(client, api_key, cli)
            seeded = [(label, _per_interface(seed), status, detail) for label, seed, status, detail in cases]
            all_ids = [job_id for _label, ids, _status, _detail in seeded for job_id in ids.values()]
            before = persisted_statuses(tmp_path / JOBS_FILE_NAME)
            before_jobs = {job_id: job_to_dict(_stored(client, job_id)) for job_id in all_ids}
            # presence anchor: the jobs really are unfinished, so the refusals below are about the kind
            assert {before[job_id] for job_id in all_ids} == {"RUNNING", "CANCELLING"}

            with recording_job_writes() as writes:
                answers = [(label, detail, api.all("cancel", ids)) for label, ids, _status, detail in seeded]
            assert writes.attempts == 0
            assert persisted_statuses(tmp_path / JOBS_FILE_NAME) == before
            assert {job_id: job_to_dict(_stored(client, job_id)) for job_id in all_ids} == before_jobs

            for label, detail, per_interface in answers:
                assert [answer.ok for answer in per_interface.values()] == [False] * 3, label
                assert {answer.error for answer in per_interface.values()} == {detail}, label
                assert per_interface["rest"].http_status == 409, label
                assert per_interface["mcp"].code == _NOT_CANCELLABLE_CODE, label

            # a QUEUED migration (a resumed one nothing started) still cancels, one job per interface
            queued = _per_interface(lambda: _migration(client, JobStatus.QUEUED))
            queued_answers = api.all("cancel", queued)
            assert queued_answers["rest"].http_status == 200
            queued_bodies = _bodies(queued_answers)
            _same(queued_bodies)
            assert {body["status"] for body in queued_bodies.values()} == {"CANCELLED"}

            # presence anchor: once finished, the same kinds are returned unchanged instead of refused
            for _label, ids, _status, _detail in seeded:
                for job_id in ids.values():
                    job_store.update(job_id, status=JobStatus.DONE)
                finished = api.all("cancel", ids)
                assert finished["rest"].http_status == 200
                finished_bodies = _bodies(finished)
                _same(finished_bodies, volatile=frozenset({"job_id", "updated_at", "created_at"}))
                assert {body["status"] for body in finished_bodies.values()} == {"DONE"}


# ---------------------------------------------------------------------------------------------------------------------
# S26
# ---------------------------------------------------------------------------------------------------------------------


def _seed_restart_set(client: TestClient, tmp_path: Path) -> dict[str, str]:
    """Bulk jobs stopped while ``CANCELLING``, ``QUEUED`` bulk jobs, and an ingest cancelled while ``PENDING``."""
    cancelling = {"cancel_requested": True}
    return {
        "export_cancelling": _export(client, JobStatus.CANCELLING, **cancelling),
        "import_cancelling": _import(client, tmp_path, JobStatus.CANCELLING, **cancelling),
        "migration_cancelling": _migration(client, JobStatus.CANCELLING, **cancelling),
        "export_queued": _export(client, JobStatus.QUEUED),
        "import_queued": _import(client, tmp_path, JobStatus.QUEUED),
        "migration_queued": _migration(client, JobStatus.QUEUED),
        "ingest_pending_cancelled": _ingest(
            client, JobStatus.CANCELLING, cancel_requested=True, cancelled_before_start=True
        ),
    }


def test_after_a_store_reload_the_process_restart_job_resumes_on_all_three_and_queued_jobs_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S26: a bulk job stopped ``CANCELLING`` is ``FAILED`` with ``process_restart`` and resumes; a ``QUEUED`` one survives and cancels; same body on the three."""
    volatile = frozenset({"job_id", "updated_at"})
    with _paused_scheduler():
        with make_real_app(tmp_path, monkeypatch) as (client, _cfg, _key):
            sets = {via: _seed_restart_set(client, tmp_path) for via in _INTERFACES}

        # The same data directory again: the store loads the file the first process left behind.
        with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
            job_store = client.app.state.job_store
            reloaded = {
                via: {name: (job_store.get(job_id).status, job_store.get(job_id).error) for name, job_id in ids.items()}
                for via, ids in sets.items()
            }
            with cli_against_app(client, api_key, monkeypatch) as cli:
                api = _Interfaces(client, api_key, cli)
                resumed = {
                    name: api.all("resume", {via: sets[via][name] for via in _INTERFACES})
                    for name in ("export_cancelling", "import_cancelling", "migration_cancelling")
                }
                cancelled = {
                    name: api.all("cancel", {via: sets[via][name] for via in _INTERFACES})
                    for name in ("export_queued", "import_queued", "migration_queued")
                }
                over = api.all("cancel", {via: sets[via]["ingest_pending_cancelled"] for via in _INTERFACES})
            final = {via: {name: job_store.get(job_id).status for name, job_id in ids.items()} for via, ids in sets.items()}
            flags = {via: {name: job_store.get(job_id).cancel_requested for name, job_id in ids.items()} for via, ids in sets.items()}

    expected_reload = {
        "export_cancelling": (JobStatus.FAILED, _PROCESS_RESTART),
        "import_cancelling": (JobStatus.FAILED, _PROCESS_RESTART),
        "migration_cancelling": (JobStatus.FAILED, _PROCESS_RESTART),
        "export_queued": (JobStatus.QUEUED, None),
        "import_queued": (JobStatus.QUEUED, None),
        "migration_queued": (JobStatus.QUEUED, None),
        "ingest_pending_cancelled": (JobStatus.CANCELLED, None),
    }
    assert reloaded == {via: expected_reload for via in _INTERFACES}
    for name, answers in resumed.items():
        assert answers["rest"].http_status == 202, name
        bodies = _bodies(answers)
        _same(bodies, volatile=volatile)
        assert {body["status"] for body in bodies.values()} == {"QUEUED"}, name
        assert {body["error"] for body in bodies.values()} == {_PROCESS_RESTART}, name
    for name, answers in cancelled.items():
        assert answers["rest"].http_status == 200, name
        bodies = _bodies(answers)
        _same(bodies, volatile=volatile)
        assert {body["status"] for body in bodies.values()} == {"CANCELLED"}, name
        assert [flags[via][name] for via in _INTERFACES] == [True] * 3, name  # off the wire, so read from the store
    # an ingest cancelled before it started is over: returned unchanged (200), the same on the three
    assert over["rest"].http_status == 200
    over_bodies = _bodies(over)
    _same(over_bodies, volatile=volatile)
    assert {body["status"] for body in over_bodies.values()} == {"CANCELLED"}
    for via in _INTERFACES:
        assert {name: status for name, status in final[via].items() if name.endswith("_cancelling")} == {
            "export_cancelling": JobStatus.QUEUED,
            "import_cancelling": JobStatus.QUEUED,
            "migration_cancelling": JobStatus.QUEUED,
        }
        assert {name: status for name, status in final[via].items() if name.endswith("_queued")} == {
            "export_queued": JobStatus.CANCELLED,
            "import_queued": JobStatus.CANCELLED,
            "migration_queued": JobStatus.CANCELLED,
        }
