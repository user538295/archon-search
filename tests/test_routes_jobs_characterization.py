"""Characterization of the REST ``GET /jobs`` and ``GET /jobs/{id}`` behaviour that must survive the service cutover.

Pins only what ``tests/test_jobs_list_resume.py`` and ``tests/test_routes_jobs.py`` do not: the exact 404 body, ordering
and ``total`` semantics, ``limit`` bounds, filter case-insensitivity and combination, and cursor stability.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from archon_search.config import SearchConfig
from archon_search.constants import DEFAULT_NAMESPACE
from archon_search.jobs.store import JobStore
from archon_search.server.app import create_app
from archon_search.types import JobStatus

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
def client(tmp_path: Path, tmp_store: JobStore, auth_headers: dict[str, str]) -> TestClient:
    config = SearchConfig()
    config.db_path = str(tmp_path / "search")
    config.namespaces = {DEFAULT_NAMESPACE: DEFAULT_NAMESPACE, _FOREIGN_NAMESPACE: _FOREIGN_NAMESPACE}
    app = create_app(config, tmp_store)
    app.state.search_store = _make_mock_search_store()
    return TestClient(app, headers=auth_headers)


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
