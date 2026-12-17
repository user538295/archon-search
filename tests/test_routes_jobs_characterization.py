"""Characterization of the REST ``GET /jobs`` and ``GET /jobs/{id}`` behaviour that must survive the service cutover.

Pins only what ``tests/test_jobs_list_resume.py`` and ``tests/test_routes_jobs.py`` do not: the exact 404 body, ordering
and ``total`` semantics, ``limit`` bounds, filter case-insensitivity and combination, and cursor stability; for
``POST /jobs/{id}/resume`` and ``DELETE /jobs/{id}`` the behaviour that stays across the service cutover: the exact
404 body of DELETE, the unchanged job on a terminal or already-cancelling DELETE, the full 202 body of a resume, the
legacy sync and description conflicts, and ``401`` without a key.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from archon_search.config import SearchConfig
from archon_search.constants import DEFAULT_NAMESPACE
from archon_search.jobs.model import job_to_dict
from archon_search.jobs.store import JobStore
from archon_search.server.app import create_app
from archon_search.services.service_error import (
    DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL,
    SYNC_JOB_NOT_CANCELLABLE_DETAIL,
)
from archon_search.types import JobStatus, MigrationKind
from tests._job_store_faults import persisted_statuses, recording_job_writes

_FOREIGN_NAMESPACE = "other"
_LIMIT_MIN = 1
_LIMIT_MAX = 200


@pytest.fixture
def tmp_store(tmp_path: Path) -> JobStore:
    return JobStore(path=tmp_path / "jobs.json")


def _make_mock_search_store() -> MagicMock:
    mock = MagicMock()
    mock.connect = AsyncMock()
    mock.disconnect = AsyncMock()
    mock.migrate_namespace = AsyncMock()
    mock.migrate_description_embedding = AsyncMock()
    mock.migrate_acl = AsyncMock()
    mock.migrate_centroid_sum = AsyncMock()
    mock.migrate_per_collection_model = AsyncMock()
    mock.get_all_collections_meta = AsyncMock(return_value=[])
    mock.get_collection_meta = AsyncMock(return_value=None)
    return mock


@pytest.fixture
def app(tmp_path: Path, tmp_store: JobStore) -> FastAPI:
    config = SearchConfig()
    config.db_path = str(tmp_path / "search")
    config.namespaces = {DEFAULT_NAMESPACE: DEFAULT_NAMESPACE, _FOREIGN_NAMESPACE: _FOREIGN_NAMESPACE}
    app = create_app(config, tmp_store)
    app.state.search_store = _make_mock_search_store()
    return app


@pytest.fixture
def client(app: FastAPI, auth_headers: dict[str, str]) -> TestClient:
    return TestClient(app, headers=auth_headers)


@pytest.fixture
def anonymous_client(app: FastAPI) -> TestClient:
    return TestClient(app)


def _stamp(store: JobStore, job_id: str, second: int) -> None:
    """Pin ``created_at`` so ordering does not depend on the clock resolution."""
    store.update(job_id, created_at=f"2030-01-01T00:00:{second:02d}+00:00")


def _ids(response_json: dict) -> list[str]:
    return [item["job_id"] for item in response_json["items"]]


@pytest.mark.integration
def test_get_job_404_body_is_exactly_job_not_found_for_unknown_and_foreign_ids(
    client: TestClient, tmp_store: JobStore
) -> None:
    foreign = tmp_store.create(namespace=_FOREIGN_NAMESPACE)

    for job_id in ("no-such-job", foreign.job_id):
        response = client.get(f"/jobs/{job_id}")
        assert response.status_code == 404
        assert response.json() == {"detail": "Job not found"}


@pytest.mark.integration
def test_list_is_newest_first_and_total_counts_before_paging_with_filters_applied(
    client: TestClient, tmp_store: JobStore
) -> None:
    oldest = tmp_store.create()
    middle = tmp_store.create()
    newest = tmp_store.create()
    other_kind = tmp_store.create_export(
        collection="c", output_path="/tmp/o.tar.gz", tmp_path="/tmp/o.tmp", namespace=DEFAULT_NAMESPACE
    )
    foreign = tmp_store.create(namespace=_FOREIGN_NAMESPACE)
    _stamp(tmp_store, foreign.job_id, 58)  # newest of all, yet never visible to this caller
    for second, job in enumerate((oldest, middle, newest, other_kind)):
        _stamp(tmp_store, job.job_id, second)

    unfiltered = client.get("/jobs?limit=2").json()
    assert _ids(unfiltered) == [other_kind.job_id, newest.job_id]
    assert unfiltered["total"] == 4
    assert foreign.job_id not in _ids(unfiltered)

    filtered = client.get("/jobs?kind=ingest&limit=2").json()
    assert _ids(filtered) == [newest.job_id, middle.job_id]
    assert filtered["total"] == 3
    assert filtered["next_cursor"] == middle.job_id


@pytest.mark.integration
def test_list_limit_bounds_1_and_200_are_accepted_and_0_and_201_answer_the_framework_422_list(
    client: TestClient, tmp_store: JobStore
) -> None:
    tmp_store.create()
    tmp_store.create()

    assert len(client.get(f"/jobs?limit={_LIMIT_MIN}").json()["items"]) == 1
    assert client.get(f"/jobs?limit={_LIMIT_MAX}").status_code == 200

    for rejected in (_LIMIT_MIN - 1, _LIMIT_MAX + 1):
        response = client.get(f"/jobs?limit={rejected}")
        assert response.status_code == 422
        detail = response.json()["detail"]
        assert isinstance(detail, list)
        assert detail[0]["loc"] == ["query", "limit"]


@pytest.mark.integration
def test_list_filters_are_case_insensitive_or_within_one_filter_and_across_filters(
    client: TestClient, tmp_store: JobStore
) -> None:
    queued = tmp_store.create_export(
        collection="a", output_path="/tmp/a.tar.gz", tmp_path="/tmp/a.tmp", namespace=DEFAULT_NAMESPACE
    )
    cancelling = tmp_store.create(source="maintenance")
    tmp_store.update(cancelling.job_id, status=JobStatus.CANCELLING)
    done_user = tmp_store.create()
    tmp_store.update(done_user.job_id, status=JobStatus.DONE)

    assert _ids(client.get("/jobs?status=QUEUED").json()) == [queued.job_id]
    assert _ids(client.get("/jobs?status=queued").json()) == [queued.job_id]
    assert _ids(client.get("/jobs?status=CANCELLING").json()) == [cancelling.job_id]

    or_within = client.get("/jobs?status=queued&status=Cancelling").json()
    assert set(_ids(or_within)) == {queued.job_id, cancelling.job_id}

    assert _ids(client.get("/jobs?source=MAINTENANCE").json()) == [cancelling.job_id]
    assert set(_ids(client.get("/jobs?kind=EXPORT&kind=Ingest").json())) == {
        queued.job_id,
        cancelling.job_id,
        done_user.job_id,
    }

    across = client.get("/jobs?status=cancelling&source=maintenance&kind=INGEST").json()
    assert _ids(across) == [cancelling.job_id]
    assert client.get("/jobs?status=QUEUED&source=maintenance").json()["total"] == 0
    assert client.get("/jobs?kind=export&status=CANCELLING").json()["total"] == 0


@pytest.mark.integration
def test_a_job_created_between_two_pages_does_not_shift_or_repeat_the_later_pages(
    client: TestClient, tmp_store: JobStore
) -> None:
    jobs = [tmp_store.create() for _ in range(4)]
    for second, job in enumerate(jobs):
        _stamp(tmp_store, job.job_id, second)
    expected = [job.job_id for job in reversed(jobs)]

    first = client.get("/jobs?limit=2").json()
    assert _ids(first) == expected[:2]

    late = tmp_store.create()
    _stamp(tmp_store, late.job_id, 59)  # newest: it sorts before the cursor, so it is never on a later page

    second_page = client.get(f"/jobs?limit=2&cursor={first['next_cursor']}").json()
    assert _ids(second_page) == expected[2:]
    assert late.job_id not in _ids(second_page)
    assert second_page["next_cursor"] is None
    assert second_page["total"] == len(jobs) + 1  # total is counted before the cursor slice, and includes the late job


# ---------------------------------------------------------------------------
# POST /jobs/{id}/resume and DELETE /jobs/{id}: behaviour that stays across the service cutover
# ---------------------------------------------------------------------------

_JOB_KEYS = frozenset(
    {
        "job_id", "status", "created_at", "updated_at", "result", "error", "namespace", "progress", "source",
        "source_path", "collection", "retry_count", "output_path", "archive_path", "kind", "migrations_applied",
        "backup_confirmed", "job_type",
    }
)  # fmt: skip
_OLD_ERROR = "earlier failure text"
_OLD_PROGRESS = {"processed": 7, "total": 20, "phase": "ingesting"}
_OLD_RESULT = {"batches": 2}
_TERMINAL_STATUSES = (JobStatus.DONE, JobStatus.FAILED, JobStatus.FAILED_EXPIRED, JobStatus.CANCELLED)


def _create_failed_export(store: JobStore, tmp_path: Path) -> str:
    tmp_file = tmp_path / "out.jsonl.tmp"
    tmp_file.write_text("{}\n")  # a checkpointed export resumes only while its tmp file exists
    job = store.create_export(
        collection="col", output_path=str(tmp_path / "out.tar.gz"), tmp_path=str(tmp_file), namespace=DEFAULT_NAMESPACE
    )
    return job.job_id


def _create_failed_import(store: JobStore, tmp_path: Path) -> str:
    archive = tmp_path / "archive.tar.gz"
    archive.write_bytes(b"fake")
    job = store.create_import(
        collection="col",
        archive_path=str(archive),
        force_overwrite=False,
        ignore_schema_version=False,
        on_error="fail",
        namespace=DEFAULT_NAMESPACE,
    )
    return job.job_id


def _create_failed_migration(store: JobStore, tmp_path: Path) -> str:
    del tmp_path
    return store.create_migration(
        "col", MigrationKind.IN_PLACE, backup_confirmed=True, namespace=DEFAULT_NAMESPACE
    ).job_id


@pytest.mark.integration
def test_delete_unknown_and_foreign_job_answer_404_with_the_exact_body(
    client: TestClient, tmp_store: JobStore
) -> None:
    foreign = tmp_store.create(namespace=_FOREIGN_NAMESPACE)

    with recording_job_writes() as writes:
        for job_id in ("no-such-job", foreign.job_id):
            response = client.delete(f"/jobs/{job_id}")
            assert response.status_code == 404
            assert response.json() == {"detail": "Job not found"}

    assert writes.attempts == 0
    assert tmp_store.get(foreign.job_id).status == JobStatus.PENDING  # type: ignore[union-attr]


@pytest.mark.integration
@pytest.mark.parametrize("status", _TERMINAL_STATUSES, ids=lambda status: status.value)
def test_delete_terminal_job_body_equals_job_to_dict_and_writes_nothing(
    client: TestClient, tmp_store: JobStore, tmp_path: Path, status: JobStatus
) -> None:
    job_id = _create_failed_export(tmp_store, tmp_path)
    tmp_store.update(job_id, status=status, error=_OLD_ERROR, progress=_OLD_PROGRESS, result=_OLD_RESULT)
    before = job_to_dict(tmp_store.get(job_id))  # type: ignore[arg-type]

    with recording_job_writes() as writes:
        response = client.delete(f"/jobs/{job_id}")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == _JOB_KEYS
    assert body == before
    assert body["status"] == status.value
    assert job_to_dict(tmp_store.get(job_id)) == before  # type: ignore[arg-type]
    assert writes.attempts == 0


@pytest.mark.integration
def test_delete_of_a_cancelling_job_answers_202_with_the_job_unchanged_and_writes_nothing(
    client: TestClient, tmp_store: JobStore, tmp_path: Path
) -> None:
    job_id = _create_failed_export(tmp_store, tmp_path)
    tmp_store.update(job_id, status=JobStatus.CANCELLING, progress=_OLD_PROGRESS)
    before = job_to_dict(tmp_store.get(job_id))  # type: ignore[arg-type]

    with recording_job_writes() as writes:
        response = client.delete(f"/jobs/{job_id}")

    assert response.status_code == 202
    assert response.json() == before
    assert writes.attempts == 0


@pytest.mark.integration
@pytest.mark.parametrize(
    "create_failed",
    [_create_failed_export, _create_failed_import, _create_failed_migration],
    ids=["export", "import", "migration"],
)
def test_resume_202_body_keeps_the_18_job_keys_and_error_progress_result(
    client: TestClient, tmp_store: JobStore, tmp_path: Path, create_failed: Any
) -> None:
    job_id = create_failed(tmp_store, tmp_path)
    tmp_store.update(
        job_id,
        status=JobStatus.FAILED,
        error=_OLD_ERROR,
        progress=_OLD_PROGRESS,
        result=_OLD_RESULT,
        cancel_requested=True,
        cancelled_before_start=True,
    )
    before = job_to_dict(tmp_store.get(job_id))  # type: ignore[arg-type]

    response = client.post(f"/jobs/{job_id}/resume")

    assert response.status_code == 202
    body = response.json()
    assert set(body) == _JOB_KEYS
    assert body["status"] == JobStatus.QUEUED.value
    assert body["error"] == _OLD_ERROR
    assert body["progress"] == _OLD_PROGRESS
    assert body["result"] == _OLD_RESULT
    assert "cancel_requested" not in body
    assert "cancelled_before_start" not in body
    assert body == {**before, "status": JobStatus.QUEUED.value, "updated_at": body["updated_at"]}
    stored = tmp_store.get(job_id)
    assert stored is not None
    assert (stored.status, stored.error, stored.progress, stored.result) == (
        JobStatus.QUEUED,
        _OLD_ERROR,
        _OLD_PROGRESS,
        _OLD_RESULT,
    )


@pytest.mark.integration
def test_resume_and_delete_without_a_key_answer_401(
    anonymous_client: TestClient, tmp_store: JobStore, tmp_path: Path
) -> None:
    failed_id = _create_failed_import(tmp_store, tmp_path)
    tmp_store.update(failed_id, status=JobStatus.FAILED)
    running = tmp_store.create()
    tmp_store.update(running.job_id, status=JobStatus.RUNNING)

    with recording_job_writes() as writes:
        resumed = anonymous_client.post(f"/jobs/{failed_id}/resume")
        deleted = anonymous_client.delete(f"/jobs/{running.job_id}")

    assert resumed.status_code == 401
    assert deleted.status_code == 401
    assert writes.attempts == 0
    assert tmp_store.get(failed_id).status == JobStatus.FAILED  # type: ignore[union-attr]
    assert tmp_store.get(running.job_id).status == JobStatus.RUNNING  # type: ignore[union-attr]


@pytest.mark.integration
@pytest.mark.parametrize("kind", ["sync", "description"])
def test_delete_of_a_legacy_queued_sync_or_description_job_still_answers_the_conflict(
    client: TestClient, tmp_store: JobStore, tmp_path: Path, kind: str
) -> None:
    if kind == "sync":
        job = tmp_store.create_sync()
        detail = SYNC_JOB_NOT_CANCELLABLE_DETAIL
        assert detail == "a sync cannot be cancelled"
    else:
        job = tmp_store.create_description("col")
        detail = DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL
        assert detail == "a description job cannot be cancelled"
    tmp_store.update(job.job_id, status=JobStatus.QUEUED)  # an older server created these QUEUED first
    before = job_to_dict(tmp_store.get(job.job_id))  # type: ignore[arg-type]

    with recording_job_writes() as writes:
        response = client.delete(f"/jobs/{job.job_id}")

    assert response.status_code == 409
    assert response.json() == {"detail": detail}
    assert writes.attempts == 0
    assert job_to_dict(tmp_store.get(job.job_id)) == before  # type: ignore[arg-type]
    assert persisted_statuses(tmp_path / "jobs.json")[job.job_id] == JobStatus.QUEUED.value
