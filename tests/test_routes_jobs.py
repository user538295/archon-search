"""Tests for POST /ingest, GET /jobs/{id}, DELETE /jobs/{id} ."""
from __future__ import annotations

import asyncio
import functools
import json
import logging
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.datastructures import State

from archon_search._path_safety import PathUnsafeError
from archon_search._types import IngestResult
from archon_search.collection_meta import CollectionMeta
from archon_search.config import MaintenanceConfig, SearchConfig
from archon_search.constants import DEFAULT_NAMESPACE
from archon_search.embedder_cache import (
    EMBEDDER_NOT_READY_DETAIL,
    EmbedderNotReadyError,
)
from archon_search.jobs.maintenance_loop import MaintenanceLoop
from archon_search.jobs.model import JobStatus, job_to_dict
from archon_search.jobs.store import (
    NOT_STARTED_BEFORE_RESTART_DETAIL,
    PROCESS_RESTART_ERROR,
    JobStore,
)
from archon_search.server._collection_runtime import ServerCollectionRuntime
from archon_search.server.app import create_app
from archon_search.server.routes_jobs import (
    IngestRequest,
    _track_background_task,
    make_retry_dispatcher,
)
from archon_search.services.ingest_command import ResolvedIngest
from archon_search.services.ingest_job import INGEST_FAILED_DETAIL
from archon_search.services.service_error import REST_INTERNAL_ERROR_DETAIL
from archon_search.types import (
    CommunityRebuildJob,
    IngestJob,
    IngestOptions,
    MetadataReindexJob,
    MigrationKind,
    SyncJob,
)
from tests._collection_access_stub import allow_collection_access_everywhere
from tests._ingest_job import run_ingest_job_of
from tests._internal_error_leak import (
    LEAK_NEEDLE,
    assert_logged_with_traceback,
    permission_error,
)
from tests._parked_lock import parked_waiters, reaping, until_parked


@pytest.fixture(autouse=True)
def _stores_grant_collection_access(monkeypatch: pytest.MonkeyPatch) -> None:
    """These apps never run their lifespan, so their store is not connected: ownership is not under test here."""
    allow_collection_access_everywhere(monkeypatch)



def _running_ingest_job(job_id: str) -> IngestJob:
    """The job a successful PENDING -> RUNNING claim returns, for ``MagicMock(spec=JobStore).transition``."""
    return IngestJob(job_id=job_id, status=JobStatus.RUNNING, created_at="", updated_at="", namespace=DEFAULT_NAMESPACE)


@pytest.fixture
def tmp_store(tmp_path: Path) -> JobStore:
    return JobStore(path=tmp_path / "jobs.json")


@pytest.fixture
def client(tmp_path: Path, tmp_store: JobStore, auth_headers: dict[str, str]) -> TestClient:
    config = SearchConfig()
    config.db_path = str(tmp_path / "search")
    app = create_app(config, tmp_store)
    return TestClient(app, headers=auth_headers)


# ---------------------------------------------------------------------------
# POST /ingest
# ---------------------------------------------------------------------------


def test_ingest_returns_202_with_job_id(client: TestClient) -> None:
    response = client.post("/ingest", json={"collection": "docs", "documents": [{"text": "x", "source_path": "/virtual/a.md"}]})
    assert response.status_code == 202
    data = response.json()
    assert "job_id" in data
    assert data["status"] == JobStatus.PENDING.value


def test_ingest_empty_collection_returns_422(client: TestClient) -> None:
    response = client.post("/ingest", json={"collection": ""})
    assert response.status_code == 422


def test_ingest_x_ingested_by_header_accepted(client: TestClient) -> None:
    """POST /ingest with X-Ingested-By header must succeed with 202."""
    response = client.post(
        "/ingest",
        json={"collection": "docs", "documents": [{"text": "x", "source_path": "/virtual/a.md"}]},
        headers={"X-Ingested-By": "external-tool"},
    )
    assert response.status_code == 202
    data = response.json()
    assert "job_id" in data
    # Verify the job was created and is retrievable
    job_id = data["job_id"]
    get_response = client.get(f"/jobs/{job_id}")
    assert get_response.status_code == 200


# ---------------------------------------------------------------------------
# GET /jobs/{job_id}
# ---------------------------------------------------------------------------


def test_get_job_returns_current_status(client: TestClient, tmp_store: JobStore) -> None:
    job = tmp_store.create()
    response = client.get(f"/jobs/{job.job_id}")
    assert response.status_code == 200
    data = response.json()
    assert data["job_id"] == job.job_id
    assert data["status"] == JobStatus.PENDING.value


def test_get_job_unknown_returns_404(client: TestClient) -> None:
    response = client.get("/jobs/nonexistent-id")
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# DELETE /jobs/{job_id}
# ---------------------------------------------------------------------------


def test_delete_job_done_returns_200(client: TestClient, tmp_store: JobStore) -> None:
    job = tmp_store.create()
    tmp_store.update(job.job_id, status=JobStatus.DONE)
    response = client.delete(f"/jobs/{job.job_id}")
    assert response.status_code == 200
    data = response.json()
    assert data["job_id"] == job.job_id
    assert data["status"] == JobStatus.DONE.value


def test_delete_job_running_returns_202(client: TestClient, tmp_store: JobStore) -> None:
    job = tmp_store.create()
    tmp_store.update(job.job_id, status=JobStatus.RUNNING)
    response = client.delete(f"/jobs/{job.job_id}")
    assert response.status_code == 202
    data = response.json()
    assert data["job_id"] == job.job_id
    assert data["status"] == JobStatus.CANCELLING.value
    # Status should be set to CANCELLING
    updated = tmp_store.get(job.job_id)
    assert updated is not None
    assert updated.status == JobStatus.CANCELLING


def test_delete_job_unknown_returns_404(client: TestClient) -> None:
    response = client.delete("/jobs/nonexistent-id")
    assert response.status_code == 404


def test_delete_job_cancelled_returns_200(client: TestClient, tmp_store: JobStore) -> None:
    job = tmp_store.create()
    tmp_store.update(job.job_id, status=JobStatus.CANCELLED)
    response = client.delete(f"/jobs/{job.job_id}")
    assert response.status_code == 200
    data = response.json()
    assert data["job_id"] == job.job_id
    assert data["status"] == JobStatus.CANCELLED.value


def test_delete_job_failed_returns_200(client: TestClient, tmp_store: JobStore) -> None:
    """FAILED is terminal — DELETE is idempotent, returns 200."""
    job = tmp_store.create()
    tmp_store.update(job.job_id, status=JobStatus.FAILED, error="oops")
    response = client.delete(f"/jobs/{job.job_id}")
    assert response.status_code == 200
    data = response.json()
    assert data["job_id"] == job.job_id
    assert data["status"] == JobStatus.FAILED.value


def test_delete_job_failed_expired_returns_200(client: TestClient, tmp_store: JobStore) -> None:
    """FAILED_EXPIRED is terminal — DELETE is idempotent, returns 200."""
    job = tmp_store.create()
    tmp_store.update(job.job_id, status=JobStatus.FAILED_EXPIRED)
    response = client.delete(f"/jobs/{job.job_id}")
    assert response.status_code == 200
    data = response.json()
    assert data["job_id"] == job.job_id
    assert data["status"] == JobStatus.FAILED_EXPIRED.value


def test_delete_job_cancelling_returns_202(client: TestClient, tmp_store: JobStore) -> None:
    """CANCELLING job — already being cancelled, returns 202."""
    job = tmp_store.create()
    tmp_store.update(job.job_id, status=JobStatus.CANCELLING)
    response = client.delete(f"/jobs/{job.job_id}")
    assert response.status_code == 202
    data = response.json()
    assert data["job_id"] == job.job_id
    assert data["status"] == JobStatus.CANCELLING.value


def test_delete_job_pending_returns_202(client: TestClient, tmp_store: JobStore) -> None:
    """PENDING job — sets CANCELLING, returns 202."""
    job = tmp_store.create()
    assert job.status == JobStatus.PENDING
    response = client.delete(f"/jobs/{job.job_id}")
    assert response.status_code == 202
    data = response.json()
    assert data["job_id"] == job.job_id
    assert data["status"] == JobStatus.CANCELLING.value
    updated = tmp_store.get(job.job_id)
    assert updated is not None
    assert updated.status == JobStatus.CANCELLING


# ---------------------------------------------------------------------------
# Background task lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_ingest_background_task_completes(tmp_path: Path) -> None:
    """the ingest task transitions PENDING → RUNNING → DONE."""
    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create()
    assert job.status == JobStatus.PENDING

    body = IngestRequest(collection="docs")
    await run_ingest_job_of(job.job_id, store, body)

    completed = store.get(job.job_id)
    assert completed is not None
    assert completed.status == JobStatus.DONE


# ---------------------------------------------------------------------------
# job_to_dict# ---------------------------------------------------------------------------


def test_job_to_dict_includes_namespace() -> None:
    """job_to_dict() output must include 'namespace' key."""
    job = IngestJob(
        job_id="test-job-1",
        status=JobStatus.PENDING,
        created_at="2026-01-01T00:00:00",
        updated_at="2026-01-01T00:00:00",
        namespace="tenantA",
    )
    result = job_to_dict(job)
    assert "namespace" in result
    assert result["namespace"] == "tenantA"


def test_job_to_dict_default_namespace() -> None:
    """IngestJob with no explicit namespace → 'namespace': 'default' in dict."""
    job = IngestJob(
        job_id="test-job-2",
        status=JobStatus.PENDING,
        created_at="2026-01-01T00:00:00",
        updated_at="2026-01-01T00:00:00",
    )
    result = job_to_dict(job)
    assert "namespace" in result
    assert result["namespace"] == DEFAULT_NAMESPACE


def test_job_to_dict_includes_job_type_ingest() -> None:
    """job_to_dict() output includes 'job_type': 'ingest' for base IngestJob."""
    job = IngestJob(
        job_id="test-job-3",
        status=JobStatus.PENDING,
        created_at="2026-01-01T00:00:00",
        updated_at="2026-01-01T00:00:00",
    )
    result = job_to_dict(job)
    assert "job_type" in result
    assert result["job_type"] == "ingest"


def test_get_job_response_includes_job_type(client: TestClient, tmp_store: JobStore) -> None:
    """GET /jobs/{id} response body includes 'job_type' field."""
    job = tmp_store.create(path="/f.txt", collection="col", namespace="default")
    resp = client.get(f"/jobs/{job.job_id}")
    assert resp.status_code == 200
    body = resp.json()
    assert "job_type" in body
    assert body["job_type"] == "ingest"


# ---------------------------------------------------------------------------
# the ingest task namespace parameter
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_ingest_task_takes_namespace_param(tmp_path: Path) -> None:
    """the ingest task accepts namespace as 4th positional param and completes."""
    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create()
    body = IngestRequest(collection="docs")

    await run_ingest_job_of(job.job_id, store, body, namespace="tenantA")

    completed = store.get(job.job_id)
    assert completed is not None
    assert completed.status == JobStatus.DONE


# ---------------------------------------------------------------------------
# namespace forwarding to the ingest_pipeline hook
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_ingest_task_forwards_namespace_to_the_hook(tmp_path: Path) -> None:
    """The ingest task passes its namespace to pipeline_fn."""
    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create()
    body = IngestRequest(collection="docs")

    received: dict = {}

    async def mock_fn(job_id: str, s: JobStore, b: IngestRequest, namespace: str = "default") -> None:
        received["namespace"] = namespace

    await run_ingest_job_of(job.job_id, store, body, namespace="tenantA", pipeline_fn=mock_fn)

    assert received["namespace"] == "tenantA"


# ---------------------------------------------------------------------------
# Namespace isolation for GET/DELETE /jobs/{job_id}
# ---------------------------------------------------------------------------


def test_get_job_cross_namespace_404(tmp_path: Path, auth_headers: dict[str, str]) -> None:
    """GET /jobs/{id} with mismatched namespace returns 404 (not 403)."""
    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create(namespace="tenantA")
    config = SearchConfig()
    config.db_path = str(tmp_path / "search")
    app = create_app(config, store)
    # auth_headers use the default API key → namespace="default", not "tenantA"
    client = TestClient(app, headers=auth_headers)

    response = client.get(f"/jobs/{job.job_id}")
    assert response.status_code == 404


def test_get_job_same_namespace_200(tmp_path: Path) -> None:
    """GET /jobs/{id} with matching namespace returns 200."""
    tenant_key = "a" * 64
    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create(namespace="tenantA")
    config = SearchConfig()
    config.db_path = str(tmp_path / "search")
    config.namespaces = {tenant_key: "tenantA"}
    app = create_app(config, store)
    client = TestClient(app, headers={"Authorization": f"Bearer {tenant_key}"})

    response = client.get(f"/jobs/{job.job_id}")
    assert response.status_code == 200
    assert response.json()["job_id"] == job.job_id


def test_delete_job_cross_namespace_404(tmp_path: Path, auth_headers: dict[str, str]) -> None:
    """DELETE /jobs/{id} with mismatched namespace returns 404 (not 403)."""
    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create(namespace="tenantA")
    config = SearchConfig()
    config.db_path = str(tmp_path / "search")
    app = create_app(config, store)
    # auth_headers use the default API key → namespace="default", not "tenantA"
    client = TestClient(app, headers=auth_headers)

    response = client.delete(f"/jobs/{job.job_id}")
    assert response.status_code == 404


def test_delete_job_same_namespace_proceeds(tmp_path: Path) -> None:
    """DELETE /jobs/{id} with matching namespace → 202 and store.transition called."""
    tenant_key = "b" * 64
    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create(namespace="tenantA")
    store.update(job.job_id, status=JobStatus.PENDING)
    config = SearchConfig()
    config.db_path = str(tmp_path / "search")
    config.namespaces = {tenant_key: "tenantA"}
    app = create_app(config, store)
    client = TestClient(app, headers={"Authorization": f"Bearer {tenant_key}"})

    response = client.delete(f"/jobs/{job.job_id}")
    assert response.status_code in (200, 202)


# ---------------------------------------------------------------------------
# POST /ingest namespace propagation
# ---------------------------------------------------------------------------


def test_ingest_passes_namespace_to_job(tmp_path: Path) -> None:
    """POST /ingest with state.namespace='tenantA' → job has 'namespace': 'tenantA'."""
    tenant_key = "c" * 64
    store = JobStore(path=tmp_path / "jobs.json")
    config = SearchConfig()
    config.db_path = str(tmp_path / "search")
    config.namespaces = {tenant_key: "tenantA"}
    app = create_app(config, store)
    client = TestClient(app, headers={"Authorization": f"Bearer {tenant_key}"})

    response = client.post("/ingest", json={"collection": "docs", "documents": [{"text": "x", "source_path": "/virtual/a.md"}]})
    assert response.status_code == 202
    data = response.json()
    assert data["namespace"] == "tenantA"


def test_ingest_persists_collection_and_path_on_job(client: TestClient, tmp_store: JobStore) -> None:
    """S97: POST /ingest must persist the target collection (and source_path) on the job record.

    Regression: store.create() was called without collection/path, so the job — and every
    downstream view (GET /jobs/{id}, `jobs show`) — reported an empty collection/source_path.
    """
    response = client.post("/ingest", json={"collection": "s097-col", "path": "/tmp/s097.txt"})
    assert response.status_code == 202
    data = response.json()
    assert data["collection"] == "s097-col"
    # source_path is resolve()d (e.g. /tmp -> /private/tmp on macOS); assert it survives, non-empty.
    assert data["source_path"].endswith("s097.txt")

    # Same values must be visible on the persisted job via GET /jobs/{id}.
    got = client.get(f"/jobs/{data['job_id']}")
    assert got.status_code == 200
    assert got.json()["collection"] == "s097-col"
    assert got.json()["source_path"].endswith("s097.txt")


def test_ingest_request_ignores_body_namespace(tmp_path: Path, auth_headers: dict[str, str]) -> None:
    """POST /ingest with unknown 'namespace' field in body: no 422, job uses request namespace."""
    store = JobStore(path=tmp_path / "jobs.json")
    config = SearchConfig()
    config.db_path = str(tmp_path / "search")
    app = create_app(config, store)
    client = TestClient(app, headers=auth_headers)

    response = client.post(
        "/ingest",
        json={"collection": "docs", "documents": [{"text": "x", "source_path": "/virtual/a.md"}], "namespace": "attacker-namespace"},
    )
    # Must not return 422 — unknown fields are silently ignored by Pydantic
    assert response.status_code == 202
    data = response.json()
    assert "job_id" in data
    # The job namespace must NOT be "attacker-namespace"; it comes from request.state.namespace
    assert data.get("namespace") != "attacker-namespace"


# ---------------------------------------------------------------------------
# POST /ingest — path safety validation (Task 1.3 / A5a)
# ---------------------------------------------------------------------------


def test_ingest_rejects_dotdot_path(client: TestClient) -> None:
    """POST /ingest with a dotdot path returns 400 with 'path is unsafe:' detail."""
    response = client.post("/ingest", json={"collection": "c", "path": "/foo/../bar"})
    assert response.status_code == 400
    assert response.json()["detail"].startswith("path is unsafe:")


def test_ingest_uses_validator_returned_path(
    tmp_path: Path, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Handler must forward the Path returned by validate_ingest_source to the ingest task."""
    store = JobStore(path=tmp_path / "jobs.json")
    config = SearchConfig()
    config.db_path = str(tmp_path / "search")
    app = create_app(config, store)
    c = TestClient(app, headers=auth_headers)

    # Patch the validator in the ingest service's namespace to return a sentinel path.
    monkeypatch.setattr(
        "archon_search.services.ingest_service.validate_ingest_source",
        lambda raw, policy, *, admin: Path("/sentinel/value"),
    )

    # Capture the ingest the task hands to the ``ingest_pipeline`` hook.
    # Must stay await-free: completes in a single event-loop step before the response
    # is returned (no await point => no race with asyncio.create_task).
    captured: list[str] = []

    async def _capturing_hook(job_id, store, ingest, **kwargs):  # type: ignore[no-untyped-def]
        captured.append(ingest.resolved_path)

    app.state.ingest_pipeline = _capturing_hook

    response = c.post("/ingest", json={"collection": "c", "path": "/some/legitimate/path"})

    assert response.status_code == 202
    assert captured == [str(Path("/sentinel/value"))]


def test_ingest_keeps_submitted_path_beside_resolved_one(
    tmp_path: Path, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """C2-I-103: the task gets the resolved ``path`` plus the caller's raw string for error text."""
    home = tmp_path / "server-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    store = JobStore(path=tmp_path / "jobs.json")
    config = SearchConfig()
    config.db_path = str(tmp_path / "search")
    app = create_app(config, store)
    c = TestClient(app, headers=auth_headers)
    # Await-free capture: it completes before the response returns (see the test above).
    captured: list[ResolvedIngest] = []

    async def _capturing_hook(job_id, store, ingest, **kwargs):  # type: ignore[no-untyped-def]
        captured.append(ingest)

    app.state.ingest_pipeline = _capturing_hook

    response = c.post("/ingest", json={"collection": "c", "path": "~/corpus"})

    assert response.status_code == 202
    [ingest] = captured
    assert ingest.resolved_path == str((home / "corpus").resolve())
    assert ingest.command.path == "~/corpus"


def test_ingest_rejects_nul_byte_path(client: TestClient) -> None:
    """POST /ingest with a NUL byte in path returns 400 with 'nul_byte' in detail."""
    response = client.post("/ingest", json={"collection": "c", "path": "/tmp/x\x00.md"})
    assert response.status_code == 400
    assert "nul_byte" in response.json()["detail"]


def test_ingest_rejects_empty_string_path(client: TestClient) -> None:
    """POST /ingest with path: "" (distinct from null) reaches the validator -> 400 'empty'."""
    response = client.post("/ingest", json={"collection": "c", "path": ""})
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail.startswith("path is unsafe:")
    assert "empty" in detail


def test_ingest_rejects_relative_path(client: TestClient) -> None:
    """POST /ingest with a non-absolute path returns 400 with 'not_absolute' in detail."""
    response = client.post("/ingest", json={"collection": "c", "path": "relative/path.md"})
    assert response.status_code == 400
    assert "not_absolute" in response.json()["detail"]


# ---------------------------------------------------------------------------
# OSError on JobStore writes → 500 envelope (Task 2.6)
# ---------------------------------------------------------------------------


def _make_client_with_store(tmp_path: Path, store: object, auth_headers: dict[str, str]) -> TestClient:
    """Build an app with a custom job_store, patching out the eager DocumentChunker
    (gpt2 tokenizer download is network-blocked in this environment)."""
    config = SearchConfig()
    config.db_path = str(tmp_path / "search")
    with mock.patch("archon_search.server.app.DocumentChunker"):
        app = create_app(config, store)  # type: ignore[arg-type]
    return TestClient(app, headers=auth_headers)


def test_job_create_oserror_returns_500_envelope(
    tmp_path: Path, auth_headers: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    """POST /ingest answers the sanitized 500 when store.create raises OSError, and logs the
    cause with its traceback."""
    store = MagicMock()
    error = permission_error("jobs.json")
    store.create.side_effect = error
    client = _make_client_with_store(tmp_path, store, auth_headers)

    with caplog.at_level(logging.ERROR, logger="archon_search.services.ingest_service"):
        response = client.post("/ingest", json={"collection": "docs", "documents": [{"text": "x", "source_path": "/virtual/a.md"}]})

    assert response.status_code == 500
    assert response.json() == {"detail": REST_INTERNAL_ERROR_DETAIL}
    assert LEAK_NEEDLE not in response.text
    assert_logged_with_traceback(caplog, str(error))


def test_delete_job_transition_oserror_returns_500_envelope(
    tmp_path: Path, auth_headers: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    """DELETE /jobs/{id} answers the sanitized 500 when store.transition raises OSError, and logs
    the cause with its traceback."""
    active_job = IngestJob(
        job_id="job-1",
        status=JobStatus.RUNNING,
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
        namespace=DEFAULT_NAMESPACE,
    )
    store = MagicMock()
    store.get.return_value = active_job
    error = permission_error("jobs.json")
    store.transition.side_effect = error
    client = _make_client_with_store(tmp_path, store, auth_headers)

    with caplog.at_level(logging.ERROR, logger="archon_search.services.jobs_service"):
        response = client.delete(f"/jobs/{active_job.job_id}")

    assert response.status_code == 500
    assert response.json() == {"detail": REST_INTERNAL_ERROR_DETAIL}
    assert LEAK_NEEDLE not in response.text
    assert_logged_with_traceback(caplog, str(error))


def test_delete_job_transition_write_failure_keeps_job_running(
    client: TestClient, tmp_store: JobStore, tmp_path: Path
) -> None:
    """A DELETE whose RUNNING->CANCELLING persist fails answers 500, so the cancel did not happen: the job must
    stay RUNNING in memory (GET agrees) and on disk — not report CANCELLING after the client was told 500."""
    from tests._job_store_faults import failing_job_writes, persisted_statuses

    job = tmp_store.create()
    tmp_store.update(job.job_id, status=JobStatus.RUNNING)

    # The failing write reaches disk (CANCELLING in the file) before raising; the corrective rewrite restores
    # RUNNING there — so the on-disk assertion below is not satisfied by an untouched file.
    with failing_job_writes(count=1, fail_after_write=1) as writes:
        response = client.delete(f"/jobs/{job.job_id}")

    assert writes.statuses_of(job.job_id) == [JobStatus.CANCELLING.value, JobStatus.RUNNING.value]
    assert response.status_code == 500
    assert response.json() == {"detail": "internal error"}
    in_memory = tmp_store.get(job.job_id)
    assert in_memory is not None
    assert in_memory.status == JobStatus.RUNNING
    assert client.get(f"/jobs/{job.job_id}").json()["status"] == JobStatus.RUNNING.value
    # Raw file, not a reloaded JobStore: loading rewrites every RUNNING job to FAILED (crash recovery).
    assert persisted_statuses(tmp_path / "jobs.json")[job.job_id] == JobStatus.RUNNING.value


def test_delete_job_transition_non_oserror_returns_sanitized_500(
    client: TestClient, tmp_store: JobStore, caplog: pytest.LogCaptureFixture
) -> None:
    """Any persist failure (not only OSError, e.g. a serialization TypeError) answers the sanitized 500 envelope
    — never an unhandled exception whose text could reach the client — logs the cause with its traceback, and
    the cancel did not happen."""
    import logging

    from tests._job_store_faults import (
        assert_error_logged_with_traceback,
        failing_job_writes,
    )

    job = tmp_store.create()
    tmp_store.update(job.job_id, status=JobStatus.RUNNING)
    jobs_service_logger = "archon_search.services.jobs_service"
    caplog.set_level(logging.ERROR, logger=jobs_service_logger)

    with failing_job_writes(exc=TypeError("simulated serialization failure /secret/path")):
        response = client.delete(f"/jobs/{job.job_id}")

    assert response.status_code == 500
    assert response.json() == {"detail": "internal error"}
    assert_error_logged_with_traceback(caplog, jobs_service_logger)
    assert tmp_store.get(job.job_id).status == JobStatus.RUNNING  # type: ignore[union-attr]


def test_delete_of_a_queued_export_import_migration_job_answers_200_cancelled(
    client: TestClient, tmp_store: JobStore, tmp_path: Path
) -> None:
    """A ``QUEUED`` export, import or migration job has no task yet: DELETE settles it to ``CANCELLED`` and answers
    ``200`` (the old ``500`` ``Unknown job status: QUEUED`` is gone)."""
    created = [
        tmp_store.create_export("col", str(tmp_path / "out.tar.gz"), str(tmp_path / "out.jsonl.tmp")),
        tmp_store.create_import("col", str(tmp_path / "in.tar.gz"), False, False, "fail"),
        tmp_store.create_migration("col", MigrationKind.REWRITE, True),
    ]

    responses = [client.delete(f"/jobs/{job.job_id}") for job in created]

    assert [response.status_code for response in responses] == [200, 200, 200]
    assert [response.json()["status"] for response in responses] == ["CANCELLED"] * 3
    assert [tmp_store.get(job.job_id).status for job in created] == [JobStatus.CANCELLED] * 3  # type: ignore[union-attr]
    assert all(tmp_store.get(job.job_id).cancel_requested for job in created)  # type: ignore[union-attr]


@pytest.mark.parametrize("job_cls", [CommunityRebuildJob, MetadataReindexJob, SyncJob], ids=lambda cls: cls.__name__)
def test_delete_job_on_legacy_queued_row_of_a_kind_nothing_schedules_is_the_idempotent_200(
    tmp_path: Path, auth_headers: dict[str, str], job_cls: type[IngestJob]
) -> None:
    """A community-rebuild, metadata-reindex or sync job an older server left ``QUEUED`` (it died before claiming it)
    can never run. The restart fails it at load, so GET /jobs lists it FAILED and DELETE /jobs/{id} answers the
    terminal row's idempotent 200 — not the ``500`` ``Unknown job status: QUEUED`` (``409`` for a sync) it answered
    while the row stayed QUEUED."""
    jobs_path = tmp_path / "jobs.json"
    now = datetime.now(UTC).isoformat()
    legacy = job_cls(job_id="legacy-queued", status=JobStatus.QUEUED, created_at=now, updated_at=now, collection="c")
    JobStore(path=jobs_path).create_job(legacy)
    config = SearchConfig()
    config.db_path = str(tmp_path / "search")
    client = TestClient(create_app(config, JobStore(path=jobs_path)), headers=auth_headers)

    listed = {job["job_id"]: job for job in client.get("/jobs").json()["items"]}
    response = client.delete(f"/jobs/{legacy.job_id}")

    assert (listed[legacy.job_id]["status"], listed[legacy.job_id]["error"]) == ("FAILED", NOT_STARTED_BEFORE_RESTART_DETAIL)
    assert response.status_code == 200
    assert (response.json()["status"], response.json()["error"]) == ("FAILED", NOT_STARTED_BEFORE_RESTART_DETAIL)


def test_ingest_accepts_legitimate_absolute_path(client: TestClient) -> None:
    """POST /ingest with a valid absolute path still returns 202 (regression guard)."""
    response = client.post("/ingest", json={"collection": "c", "path": "/tmp/legit"})
    assert response.status_code == 202
    data = response.json()
    assert "job_id" in data


def test_ingest_openapi_lists_400_response(client: TestClient) -> None:
    """GET /openapi.json must expose 400 under POST /ingest responses."""
    response = client.get("/openapi.json")
    assert response.status_code == 200
    spec = response.json()
    post_ingest = spec["paths"]["/ingest"]["post"]
    assert "400" in post_ingest["responses"]
    ref = post_ingest["responses"]["400"]["content"]["application/json"]["schema"]["$ref"]
    assert ref.endswith("ErrorDetail")


def test_ingest_openapi_lists_500_response(client: TestClient) -> None:
    """POST /ingest declares the sanitized 500 it returns when creating the job fails."""
    responses = client.get("/openapi.json").json()["paths"]["/ingest"]["post"]["responses"]
    assert responses["500"]["content"]["application/json"]["schema"]["$ref"].endswith("ErrorDetail")


def test_ingest_openapi_lists_503_response(client: TestClient) -> None:
    """POST /ingest declares its store-busy 503 with the ErrorDetail body it returns ({"detail", "code"})."""
    responses = client.get("/openapi.json").json()["paths"]["/ingest"]["post"]["responses"]
    assert responses["503"]["content"]["application/json"]["schema"]["$ref"].endswith("ErrorDetail")


@pytest.mark.anyio
async def test_background_ingest_oserror_logs_and_marks_failed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A primary OSError in the background task (persisting the RUNNING claim) is logged and the job is marked FAILED."""
    real_store = JobStore(path=tmp_path / "jobs.json")
    job = real_store.create()
    primary_error = OSError("disk full")

    store = MagicMock()
    store.update.side_effect = real_store.update
    store.get.side_effect = real_store.get
    store.transition.side_effect = primary_error

    body = IngestRequest(collection="docs")
    with caplog.at_level("ERROR"):
        await run_ingest_job_of(job.job_id, store, body, pipeline_fn=None)

    # The job ended FAILED with an error message set
    completed = real_store.get(job.job_id)
    assert completed is not None
    assert completed.status == JobStatus.FAILED
    assert completed.error == INGEST_FAILED_DETAIL
    # The primary failure was logged, with its traceback
    [record] = [r for r in caplog.records if r.getMessage() == f"Ingest task {job.job_id} failed"]
    assert record.exc_info is not None and record.exc_info[1] is primary_error


async def _run_holding_lock(job_id: str, store: Any, body: IngestRequest, **kwargs: Any) -> None:
    """The ingest task handed the held collection lock."""
    lock = asyncio.Lock()
    await lock.acquire()
    try:
        await run_ingest_job_of(job_id, store, body, held_lock=lock, **kwargs)
    finally:
        assert not lock.locked()


_INGEST_TASK_FNS = [run_ingest_job_of, _run_holding_lock]
_INGEST_TASK_IDS = ["plain", "with_lock"]


@pytest.mark.anyio
@pytest.mark.parametrize("task_fn", _INGEST_TASK_FNS, ids=_INGEST_TASK_IDS)
async def test_background_ingest_double_oserror_suppressed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, task_fn: Any
) -> None:
    """If EVERY status write (the RUNNING claim and store.update) raises OSError, no exception escapes
    the ingest task."""
    real_store = JobStore(path=tmp_path / "jobs.json")
    job = real_store.create()

    store = MagicMock()
    store.update.side_effect = OSError("disk full")
    store.get.side_effect = real_store.get
    store.transition.side_effect = OSError("disk full")

    body = IngestRequest(collection="docs")
    with caplog.at_level("ERROR"):
        # Must return normally — no OSError escapes.
        await task_fn(job.job_id, store, body, pipeline_fn=None)

    # The secondary-failure path (could not persist FAILED) is logged.
    assert any(
        "could not persist FAILED status" in r.message for r in caplog.records
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("task_fn", _INGEST_TASK_FNS, ids=_INGEST_TASK_IDS)
async def test_background_ingest_cancelled_oserror_suppressed_and_reraises_cancelled(
    caplog: pytest.LogCaptureFixture, task_fn: Any
) -> None:
    """If persisting CANCELLED status raises OSError during cancellation, the OSError
    is logged and suppressed, and CancelledError is still re-raised (not OSError)."""

    def update_side_effect(job_id: str, **kwargs: object) -> None:
        if kwargs.get("status") == JobStatus.CANCELLED:
            raise OSError("disk full")

    store = MagicMock(spec=JobStore)
    store.transition.return_value = _running_ingest_job("job-1")
    store.update.side_effect = update_side_effect
    store.get.return_value = MagicMock()

    async def pipeline_fn(*a: object, **k: object) -> None:
        await asyncio.Event().wait()  # block forever until cancelled

    body = IngestRequest(collection="docs")
    with caplog.at_level("ERROR"):
        task = asyncio.create_task(
            task_fn("job-1", store, body, pipeline_fn=pipeline_fn)
        )
        # Let the task start and reach the cancellable await point.
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        task.cancel()

        # The task surfaces CancelledError, NOT the OSError.
        with pytest.raises(asyncio.CancelledError):
            await task

    # The OSError from the CANCELLED persist was logged.
    assert any(
        "could not persist CANCELLED status" in r.message for r in caplog.records
    )


@pytest.mark.anyio
@pytest.mark.parametrize("task_fn", _INGEST_TASK_FNS, ids=_INGEST_TASK_IDS)
async def test_background_ingest_done_write_failure_never_marks_the_ingest_failed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, task_fn: Any
) -> None:
    """The ingest succeeded: a failing DONE write is logged, never turned into FAILED (C5-B-4)."""
    real_store = JobStore(path=tmp_path / "jobs.json")
    job = real_store.create()
    attempted: list[JobStatus] = []

    def update(job_id: str, **kwargs: Any) -> Any:
        attempted.append(kwargs["status"])
        if kwargs["status"] == JobStatus.DONE:
            raise OSError("disk full")
        return real_store.update(job_id, **kwargs)

    store = MagicMock()
    store.update.side_effect = update
    store.get.side_effect = real_store.get

    with caplog.at_level(logging.ERROR):
        await task_fn(job.job_id, store, IngestRequest(collection="docs"), pipeline_fn=AsyncMock())

    # The RUNNING claim goes through store.transition (a compare-and-set), not update.
    store.transition.assert_called_once_with(job.job_id, {JobStatus.PENDING}, JobStatus.RUNNING)
    assert attempted == [JobStatus.DONE]
    assert any("could not persist DONE status" in r.getMessage() for r in caplog.records)
    assert not any(r.getMessage().startswith("Ingest task") for r in caplog.records), "the ingest did not fail"


_NON_IO_STORE_ERROR = "job store backend exploded"


@pytest.mark.anyio
@pytest.mark.parametrize("task_fn", _INGEST_TASK_FNS, ids=_INGEST_TASK_IDS)
async def test_background_ingest_any_failed_write_error_is_logged_not_raised(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, task_fn: Any
) -> None:
    """A non-I/O error persisting FAILED must not escape the background task either."""
    real_store = JobStore(path=tmp_path / "jobs.json")
    job = real_store.create()
    store = MagicMock()
    store.update.side_effect = RuntimeError(_NON_IO_STORE_ERROR)
    store.get.side_effect = real_store.get

    with caplog.at_level(logging.ERROR):
        await task_fn(
            job.job_id, store, IngestRequest(collection="docs"),
            pipeline_fn=AsyncMock(side_effect=RuntimeError("ingest failed")),
        )

    assert any("could not persist FAILED status" in r.getMessage() for r in caplog.records)
    assert_logged_with_traceback(caplog, _NON_IO_STORE_ERROR)


@pytest.mark.asyncio
@pytest.mark.parametrize("task_fn", _INGEST_TASK_FNS, ids=_INGEST_TASK_IDS)
async def test_background_ingest_any_cancelled_write_error_still_reraises_cancelled(
    caplog: pytest.LogCaptureFixture, task_fn: Any
) -> None:
    """A non-I/O error persisting CANCELLED is logged; CancelledError still propagates."""

    def update_side_effect(job_id: str, **kwargs: object) -> None:
        if kwargs.get("status") == JobStatus.CANCELLED:
            raise RuntimeError(_NON_IO_STORE_ERROR)

    store = MagicMock(spec=JobStore)
    store.update.side_effect = update_side_effect

    async def pipeline_fn(*a: object, **k: object) -> None:
        await asyncio.Event().wait()

    with caplog.at_level(logging.ERROR):
        task = asyncio.create_task(task_fn("job-1", store, IngestRequest(collection="docs"), pipeline_fn=pipeline_fn))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert any("could not persist CANCELLED status" in r.getMessage() for r in caplog.records)
    assert_logged_with_traceback(caplog, _NON_IO_STORE_ERROR)


@pytest.mark.asyncio
@pytest.mark.parametrize("with_lock", [False, True], ids=["no-lock", "with-lock"])
@pytest.mark.parametrize(
    ("first_error", "expected_error"),
    [
        (OSError("disk full"), INGEST_FAILED_DETAIL),
        (EmbedderNotReadyError("model still loading"), EMBEDDER_NOT_READY_DETAIL),
    ],
    ids=["generic-failure", "embedder-not-ready"],
)
@pytest.mark.parametrize(
    "persist_error",
    [OSError("disk full"), KeyError("job-1"), TypeError("Object of type set is not JSON serializable")],
    ids=["persist-oserror", "persist-keyerror", "persist-typeerror"],
)
async def test_background_ingest_failed_status_persist_error_suppressed(
    first_error: Exception, expected_error: str, persist_error: Exception, with_lock: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """When the ingest itself fails and persisting FAILED then raises (OSError, KeyError for a job no longer in
    the store, or a non-OSError such as a JSON-serialization TypeError), both ingest tasks log the persist
    failure with its traceback and suppress it (no exception escapes); the ingest task still
    releases the held lock."""
    status_writes: list[dict[str, object]] = []

    def update_side_effect(job_id: str, **kwargs: object) -> None:
        status_writes.append(kwargs)
        raise persist_error

    store = MagicMock(spec=JobStore)
    store.transition.return_value = _running_ingest_job("job-1")
    store.update.side_effect = update_side_effect

    async def pipeline_fn(*args: object, **kwargs: object) -> None:
        raise first_error

    body = IngestRequest(collection="docs")
    with caplog.at_level("ERROR"):
        if with_lock:
            held_lock = asyncio.Lock()
            await held_lock.acquire()
            await run_ingest_job_of("job-1", store, body, pipeline_fn=pipeline_fn, held_lock=held_lock)
            assert not held_lock.locked()
        else:
            await run_ingest_job_of("job-1", store, body, pipeline_fn=pipeline_fn)

    store.transition.assert_called_once_with("job-1", {JobStatus.PENDING}, JobStatus.RUNNING)
    assert status_writes == [{"status": JobStatus.FAILED, "error": expected_error}]
    [record] = [r for r in caplog.records if "could not persist FAILED status" in r.message]
    assert record.exc_info is not None and record.exc_info[1] is persist_error


@pytest.mark.asyncio
@pytest.mark.parametrize("with_lock", [False, True], ids=["no-lock", "with-lock"])
async def test_background_ingest_job_missing_at_done_is_logged_not_raised(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, with_lock: bool
) -> None:
    """A job no longer in the JobStore when its ingest finishes makes the DONE write raise KeyError: that is
    logged with its traceback and suppressed — never an exception, never reported as an ingest failure."""
    real_store = JobStore(path=tmp_path / "jobs.json")
    job = real_store.create()

    async def pipeline_fn(*args: object, **kwargs: object) -> None:
        # Defensive case: nothing in JobStore drops a running job (_evict_old only evicts old terminal jobs).
        del real_store._jobs[job.job_id]

    body = IngestRequest(collection="docs")
    with caplog.at_level("ERROR", logger="archon_search.services.job_status"):
        if with_lock:
            held_lock = asyncio.Lock()
            await held_lock.acquire()
            await run_ingest_job_of(job.job_id, real_store, body, pipeline_fn=pipeline_fn, held_lock=held_lock)
            assert not held_lock.locked()
        else:
            await run_ingest_job_of(job.job_id, real_store, body, pipeline_fn=pipeline_fn)

    assert real_store.get(job.job_id) is None
    [record] = [r for r in caplog.records if r.getMessage() == f"background ingest: could not persist DONE status for job {job.job_id}"]
    assert record.exc_info is not None and isinstance(record.exc_info[1], KeyError)
    assert not [r for r in caplog.records if r.getMessage() == f"Ingest task {job.job_id} failed"]


@pytest.mark.asyncio
async def test_background_ingest_with_lock_cancelled_oserror_suppressed_and_reraises_cancelled(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Like the ingest task: an OSError persisting CANCELLED is logged and suppressed,
    CancelledError is still re-raised, and the held lock is released."""

    def update_side_effect(job_id: str, **kwargs: object) -> None:
        if kwargs.get("status") == JobStatus.CANCELLED:
            raise OSError("disk full")

    store = MagicMock(spec=JobStore)
    store.update.side_effect = update_side_effect
    held_lock = asyncio.Lock()
    await held_lock.acquire()

    async def pipeline_fn(*a: object, **k: object) -> None:
        await asyncio.Event().wait()  # block forever until cancelled

    body = IngestRequest(collection="docs")
    with caplog.at_level("ERROR"):
        task = asyncio.create_task(
            run_ingest_job_of("job-1", store, body, pipeline_fn=pipeline_fn, held_lock=held_lock)
        )
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

    assert any("could not persist CANCELLED status" in r.message for r in caplog.records)
    assert not held_lock.locked()


@pytest.mark.asyncio
@pytest.mark.parametrize("dispatch_fails", [False, True], ids=["dispatch-succeeds", "dispatch-fails"])
async def test_background_ingest_with_lock_never_releases_a_lock_another_holder_acquired(dispatch_fails: bool) -> None:
    """The task releases its pre-acquired lock early, before dispatch; when another holder (e.g. a DELETE)
    acquires that lock meanwhile, the task's ``finally`` must not release the other holder's acquisition."""
    store = MagicMock(spec=JobStore)
    store.transition.return_value = _running_ingest_job("job-1")
    store.get.return_value = None
    held_lock = asyncio.Lock()
    await held_lock.acquire()

    async def _dispatch_while_another_holder_acquires(*args: object, **kwargs: object) -> list:
        assert not held_lock.locked(), "the task must release its lock before dispatching"
        await held_lock.acquire()  # the other holder
        if dispatch_fails:
            raise RuntimeError("ingest failed")
        return []

    pipeline = MagicMock()
    pipeline.warmup_models = AsyncMock()
    with patch(_RUN, new=_dispatch_while_another_holder_acquires):
        await run_ingest_job_of(
            "job-1", store, IngestRequest(collection="docs", documents=[]), held_lock=held_lock,
            search_store=MagicMock(), embedder_cache=MagicMock(), pipeline=pipeline, config=MagicMock(),
        )

    assert held_lock.locked(), "the other holder's lock acquisition was released by the ingest task"


@pytest.mark.asyncio
async def test_background_ingest_with_lock_marks_job_running_before_early_release(tmp_path: Path) -> None:
    """On the early-release branch the job must be RUNNING before the pre-acquired lock is released.

    DELETE /collections/{name} waits for this lock and then refuses while a base IngestJob is RUNNING;
    releasing the lock while the job is still PENDING would let that DELETE drop the table mid-ingest.
    """
    real_store = JobStore(path=tmp_path / "jobs.json")
    job = real_store.create(collection="docs")
    statuses_at_release: list[JobStatus | None] = []

    class _StatusRecordingLock(asyncio.Lock):
        def release(self) -> None:
            # Only record here: an assert raised inside release() would be swallowed by the task's handlers.
            current = real_store.get(job.job_id)
            statuses_at_release.append(current.status if current is not None else None)
            super().release()

    held_lock = _StatusRecordingLock()
    await held_lock.acquire()
    pipeline = MagicMock()
    pipeline.warmup_models = AsyncMock()
    with patch(_RUN, new=AsyncMock(return_value=[])):
        await run_ingest_job_of(
            job.job_id, real_store, IngestRequest(collection="docs", documents=[]), held_lock=held_lock,
            search_store=MagicMock(), embedder_cache=MagicMock(), pipeline=pipeline, config=MagicMock(),
        )

    assert statuses_at_release == [JobStatus.RUNNING], f"lock released while the job was {statuses_at_release}"
    assert not held_lock.locked()


_RUN = "archon_search.services.ingest_service.IngestService.run"
_SECRET_PATH = "/very/secret/internal/path/store.lance"


@pytest.mark.asyncio
@pytest.mark.parametrize("with_lock", [False, True], ids=["no-lock", "with-lock"])
@pytest.mark.parametrize(
    "failure",
    [
        OSError(5, "Input/output error", _SECRET_PATH),
        # A deep FileNotFoundError (not archon-search's own PATH_NOT_FOUND refusal) is no user-facing refusal.
        FileNotFoundError(2, "No such file or directory", _SECRET_PATH),
    ],
    ids=["oserror", "deep-file-not-found"],
)
async def test_background_ingest_unexpected_failure_records_sanitized_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, with_lock: bool, failure: OSError
) -> None:
    """An unexpected ingest failure leaves the job FAILED with the fixed INGEST_FAILED_DETAIL (the
    exception text embeds server paths and is served by GET /jobs); the exception itself is logged."""
    real_store = JobStore(path=tmp_path / "jobs.json")
    job = real_store.create()

    async def pipeline_fn(*args: object, **kwargs: object) -> None:
        raise failure

    body = IngestRequest(collection="docs")
    with caplog.at_level("ERROR", logger="archon_search.services.ingest_job"):
        if with_lock:
            held_lock = asyncio.Lock()
            await held_lock.acquire()
            await run_ingest_job_of(job.job_id, real_store, body, pipeline_fn=pipeline_fn, held_lock=held_lock)
        else:
            await run_ingest_job_of(job.job_id, real_store, body, pipeline_fn=pipeline_fn)

    failed = real_store.get(job.job_id)
    assert failed is not None
    assert failed.status == JobStatus.FAILED
    assert failed.error == INGEST_FAILED_DETAIL
    assert _SECRET_PATH not in failed.error
    [record] = [r for r in caplog.records if r.getMessage() == f"Ingest task {job.job_id} failed"]
    assert record.exc_info is not None and record.exc_info[1] is failure


@pytest.mark.asyncio
async def test_ingest_task_missing_path_is_refused_before_a_cold_embedder(tmp_path: Path) -> None:
    """A path that does not exist is reported as such: the embedder, still loading, is not asked for."""
    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create()
    missing = tmp_path / "nope"
    search_store, embedder_cache, pipeline, config, _ = _make_ingest_mocks()
    embedder_cache.get_or_load = AsyncMock(side_effect=EmbedderNotReadyError("still loading"))

    await run_ingest_job_of(
        job.job_id, store, IngestRequest(collection="docs", path=str(missing)),
        search_store=search_store, embedder_cache=embedder_cache, pipeline=pipeline, config=config,
    )

    failed = store.get(job.job_id)
    assert failed is not None
    assert (failed.status, failed.error) == (
        JobStatus.FAILED,
        f"path does not exist or is not a file/directory: {missing}",
    )
    embedder_cache.get_or_load.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("with_lock", [False, True], ids=["no-lock", "with-lock"])
async def test_background_ingest_missing_path_keeps_its_user_facing_error(
    tmp_path: Path, with_lock: bool
) -> None:
    """A path that does not exist is the caller's own input, phrased by archon-search: the job keeps
    the documented "path does not exist or is not a file/directory" error (UserManual 50)."""
    real_store = JobStore(path=tmp_path / "jobs.json")
    job = real_store.create()
    missing = tmp_path / "nope"
    body = IngestRequest(collection="docs", path=str(missing))
    search_store = MagicMock()
    search_store.get_collection_meta = AsyncMock(return_value=CollectionMeta(name="docs"))
    embedder_cache = MagicMock()
    embedder_cache.get_or_load = AsyncMock(return_value=MagicMock())
    deps = {"search_store": search_store, "embedder_cache": embedder_cache, "pipeline": MagicMock(), "config": SearchConfig()}

    if with_lock:
        held_lock = asyncio.Lock()
        await held_lock.acquire()
        await run_ingest_job_of(job.job_id, real_store, body, held_lock=held_lock, **deps)
    else:
        await run_ingest_job_of(job.job_id, real_store, body, **deps)

    failed = real_store.get(job.job_id)
    assert failed is not None
    assert failed.status == JobStatus.FAILED
    assert failed.error == f"path does not exist or is not a file/directory: {missing}"


@pytest.mark.asyncio
@pytest.mark.parametrize("with_lock", [False, True], ids=["no-lock", "with-lock"])
@pytest.mark.parametrize("cancel_requested", [False, True], ids=["done", "cancelled-on-cancelling"])
async def test_background_ingest_final_status_persist_failure_is_not_an_ingest_failure(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, with_lock: bool, cancel_requested: bool
) -> None:
    """A successful ingest whose terminal-status write (DONE, or CANCELLED for a CANCELLING job) fails to
    persist keeps that status in memory and logs the persist failure — it is never reported FAILED with
    INGEST_FAILED_DETAIL (which MaintenanceLoop would then retry)."""
    real_store = JobStore(path=tmp_path / "jobs.json")
    job = real_store.create()
    final_status = JobStatus.CANCELLED if cancel_requested else JobStatus.DONE
    persist_error = OSError(28, "No space left on device")
    real_write = real_store._write_atomic

    def write_failing_on_final_status() -> None:
        current = real_store.get(job.job_id)
        if current is not None and current.status == final_status:
            raise persist_error
        real_write()

    async def pipeline_fn(*args: object, **kwargs: object) -> None:
        if cancel_requested:
            real_store.update(job.job_id, status=JobStatus.CANCELLING)

    body = IngestRequest(collection="docs")
    with (
        patch.object(real_store, "_write_atomic", side_effect=write_failing_on_final_status),
        caplog.at_level("ERROR", logger="archon_search.services.job_status"),
    ):
        if with_lock:
            held_lock = asyncio.Lock()
            await held_lock.acquire()
            await run_ingest_job_of(job.job_id, real_store, body, pipeline_fn=pipeline_fn, held_lock=held_lock)
            assert not held_lock.locked()
        else:
            await run_ingest_job_of(job.job_id, real_store, body, pipeline_fn=pipeline_fn)

    final = real_store.get(job.job_id)
    assert final is not None
    assert final.status == final_status
    assert final.error is None
    [record] = [r for r in caplog.records if f"could not persist {final_status.value} status" in r.getMessage()]
    assert record.exc_info is not None and record.exc_info[1] is persist_error
    assert not [r for r in caplog.records if r.getMessage() == f"Ingest task {job.job_id} failed"]


def _ingest_app_with_lock(tmp_path: Path, job_store: JobStore, auth_headers: dict[str, str]) -> tuple[TestClient, asyncio.Lock]:
    """App whose search_store hands out one real per-collection lock, for the POST /ingest lock paths."""
    config = SearchConfig()
    config.db_path = str(tmp_path / "search")
    with mock.patch("archon_search.server.app.DocumentChunker"):
        app = create_app(config, job_store)
    lock = asyncio.Lock()
    search_store = MagicMock()
    search_store.lock_for = MagicMock(return_value=lock)
    search_store.assert_collection_access = AsyncMock()
    app.state.search_store = search_store
    return TestClient(app, headers=auth_headers, raise_server_exceptions=False), lock


def test_ingest_lock_timeout_503_creates_no_job(
    tmp_path: Path, tmp_store: JobStore, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 503 lock timeout on POST /ingest returns the store-busy body with Retry-After and must not leave a
    PENDING job behind that nothing ever runs."""
    from archon_search import constants

    client, _lock = _ingest_app_with_lock(tmp_path, tmp_store, auth_headers)

    async def _never_acquired() -> bool:
        await asyncio.Event().wait()
        return True

    busy_lock = MagicMock()
    busy_lock.acquire = _never_acquired
    client.app.state.search_store.lock_for.return_value = busy_lock
    monkeypatch.setattr(constants, "INGEST_LOCK_TIMEOUT_S", 0.05)

    response = client.post("/ingest", json={"collection": "docs", "documents": [{"text": "x", "source_path": "/virtual/a.md"}]})

    assert response.status_code == 503
    assert response.json() == {"detail": "collection is busy with another write; retry after Retry-After seconds", "code": "store_busy"}
    assert response.headers["Retry-After"] == "1"
    assert tmp_store.list() == []


@pytest.mark.parametrize("create_error", [OSError("disk full"), TypeError("/very/secret/path")], ids=["oserror", "non-oserror"])
def test_ingest_job_create_failure_logs_returns_500_and_releases_lock(
    tmp_path: Path, tmp_store: JobStore, auth_headers: dict[str, str], caplog: pytest.LogCaptureFixture,
    create_error: Exception,
) -> None:
    """JobStore.create raising anything after the lock was acquired → logged, sanitized 500, lock released."""
    client, lock = _ingest_app_with_lock(tmp_path, tmp_store, auth_headers)

    with (
        patch.object(tmp_store, "create", side_effect=create_error),
        caplog.at_level("ERROR", logger="archon_search.services.ingest_service"),
    ):
        response = client.post("/ingest", json={"collection": "docs", "documents": [{"text": "x", "source_path": "/virtual/a.md"}]})

    assert response.status_code == 500
    assert response.json() == {"detail": "internal error"}
    [record] = [r for r in caplog.records if r.getMessage().startswith("Failed to create the ingest job")]
    assert record.exc_info is not None and record.exc_info[1] is create_error
    assert not lock.locked()


# ---------------------------------------------------------------------------
# the ingest task — Task 8.2: per-collection embedding model dispatch
# ---------------------------------------------------------------------------


def _make_ingest_mocks(
    active_model: str = "model-X",
    config_model: str = "global-default",
) -> tuple:
    """Return (search_store, embedder_cache, pipeline, config, fake_embedder) mocks."""
    fake_embedder = MagicMock()

    search_store = MagicMock()
    meta = CollectionMeta(
        name="col",
        active_embedding_model=active_model,
        namespace=DEFAULT_NAMESPACE,
    )
    search_store.get_collection_meta = AsyncMock(return_value=meta)

    embedder_cache = MagicMock()
    embedder_cache.get_or_load = AsyncMock(return_value=fake_embedder)

    pipeline = MagicMock()
    pipeline.ingest_file = AsyncMock(
        return_value=IngestResult(doc_id="test-doc-id", chunks_created=0, status="ok")
    )
    pipeline.ingest_directory = AsyncMock(return_value=[])
    pipeline.ingest_documents = AsyncMock(return_value=[])

    config = MagicMock()
    config.embedding_model = config_model

    return search_store, embedder_cache, pipeline, config, fake_embedder


@pytest.mark.anyio
async def test_ingest_task_reads_embedder_from_collection_meta(
    tmp_path: Path,
) -> None:
    """the ingest task resolves the embedder from active_embedding_model on CollectionMeta."""
    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create()
    body = IngestRequest(collection="col", documents=[])
    search_store, embedder_cache, pipeline, config, _ = _make_ingest_mocks(active_model="model-X")

    await run_ingest_job_of(
        job.job_id, store, body,
        search_store=search_store, embedder_cache=embedder_cache,
        pipeline=pipeline, config=config,
    )

    embedder_cache.get_or_load.assert_called_once_with("model-X")


@pytest.mark.anyio
async def test_ingest_task_does_not_use_target_embedding_model(
    tmp_path: Path,
) -> None:
    """the ingest task reads from CollectionMeta, not from any 'target_embedding_model' field."""
    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create()
    body = IngestRequest(collection="col", documents=[])
    search_store, embedder_cache, pipeline, config, _ = _make_ingest_mocks(active_model="model-X")

    await run_ingest_job_of(
        job.job_id, store, body,
        search_store=search_store, embedder_cache=embedder_cache,
        pipeline=pipeline, config=config,
    )

    # "model-Y" is a hypothetical target model — must never be used
    for call_args in embedder_cache.get_or_load.call_args_list:
        assert call_args[0][0] != "model-Y"


@pytest.mark.anyio
async def test_ingest_task_with_lock_reads_embedder_from_collection_meta(
    tmp_path: Path,
) -> None:
    """the ingest task also reads embedder from CollectionMeta.active_embedding_model."""
    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create()
    body = IngestRequest(collection="col", documents=[])
    search_store, embedder_cache, pipeline, config, _ = _make_ingest_mocks(active_model="model-X")

    await run_ingest_job_of(
        job.job_id, store, body,
        search_store=search_store, embedder_cache=embedder_cache,
        pipeline=pipeline, config=config,
    )

    embedder_cache.get_or_load.assert_called_once_with("model-X")


@pytest.mark.anyio
async def test_ingest_task_empty_active_model_uses_global_fallback(
    tmp_path: Path,
) -> None:
    """When active_embedding_model is empty, falls back to config.embedding_model."""
    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create()
    body = IngestRequest(collection="col", documents=[])
    search_store, embedder_cache, pipeline, config, _ = _make_ingest_mocks(
        active_model="", config_model="global-default"
    )

    await run_ingest_job_of(
        job.job_id, store, body,
        search_store=search_store, embedder_cache=embedder_cache,
        pipeline=pipeline, config=config,
    )

    embedder_cache.get_or_load.assert_called_once_with("global-default")


@pytest.mark.anyio
async def test_ingest_task_file_path_calls_ingest_file(
    tmp_path: Path,
) -> None:
    """When body.path points to a file, pipeline.ingest_file is called."""
    # Create a real file so is_file() returns True
    test_file = tmp_path / "doc.md"
    test_file.write_text("hello")

    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create()
    body = IngestRequest(collection="col", path=str(test_file))
    search_store, embedder_cache, pipeline, config, fake_embedder = _make_ingest_mocks(
        active_model="model-X"
    )

    await run_ingest_job_of(
        job.job_id, store, body,
        search_store=search_store, embedder_cache=embedder_cache,
        pipeline=pipeline, config=config,
    )

    pipeline.ingest_file.assert_called_once()
    call_kwargs = pipeline.ingest_file.call_args
    # First positional arg is the Path
    assert call_kwargs[0][0] == test_file
    assert call_kwargs[1]["embedder"] is fake_embedder
    pipeline.ingest_directory.assert_not_called()


@pytest.mark.anyio
async def test_ingest_task_dir_path_calls_ingest_directory(
    tmp_path: Path,
) -> None:
    """When body.path points to a directory, pipeline.ingest_directory is called."""
    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir()

    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create()
    body = IngestRequest(collection="col", path=str(corpus_dir))
    search_store, embedder_cache, pipeline, config, fake_embedder = _make_ingest_mocks(
        active_model="model-X"
    )

    await run_ingest_job_of(
        job.job_id, store, body,
        search_store=search_store, embedder_cache=embedder_cache,
        pipeline=pipeline, config=config,
    )

    pipeline.ingest_directory.assert_called_once()
    call_kwargs = pipeline.ingest_directory.call_args
    assert call_kwargs[0][0] == corpus_dir
    assert call_kwargs[1]["embedder"] is fake_embedder
    pipeline.ingest_file.assert_not_called()


# ---------------------------------------------------------------------------
# Bug 4: a cancel requested before the task marks RUNNING must not be overwritten
# ---------------------------------------------------------------------------


def _cancel_job(job_store: JobStore, job_id: str) -> None:
    """Simulate DELETE /jobs/{id} on an active job: PENDING/RUNNING -> CANCELLING."""
    cancelled = job_store.transition(job_id, {JobStatus.PENDING, JobStatus.RUNNING}, JobStatus.CANCELLING)
    assert cancelled is not None, "precondition: the simulated DELETE must move the job to CANCELLING"


async def _run_ingest_task(store: JobStore, job_id: str, pipeline_fn: AsyncMock, *, with_lock: bool) -> None:
    """Run the ingest task, with or without a pre-acquired lock it must release."""
    body = IngestRequest(collection="docs")
    if with_lock:
        held_lock = asyncio.Lock()
        await held_lock.acquire()
        await run_ingest_job_of(job_id, store, body, pipeline_fn=pipeline_fn, held_lock=held_lock)
        assert not held_lock.locked()
    else:
        await run_ingest_job_of(job_id, store, body, pipeline_fn=pipeline_fn)


def _fail_running_persist(job_store: JobStore, job_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every persist of *job_id* as RUNNING raise OSError, as a full disk would; other writes succeed."""
    real_write = job_store._write_atomic

    def _write() -> None:
        current = job_store.get(job_id)
        if current is not None and current.status == JobStatus.RUNNING:
            raise OSError("disk full")
        real_write()

    monkeypatch.setattr(job_store, "_write_atomic", _write)


@pytest.mark.anyio
@pytest.mark.parametrize("with_lock", [False, True], ids=["no-lock", "with-lock"])
async def test_ingest_task_cancel_before_task_start_ends_cancelled(tmp_path: Path, with_lock: bool) -> None:
    """A DELETE between job creation (PENDING) and the ingest task's first step moves the job to CANCELLING;
    the task must honour it (job ends CANCELLED, no ingest), not overwrite it with RUNNING and finish DONE."""
    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create(collection="docs")
    # Simulates DELETE /jobs/{id} landing after create_task() but before the task first runs.
    _cancel_job(store, job.job_id)
    pipeline_fn = AsyncMock(return_value=None)

    await _run_ingest_task(store, job.job_id, pipeline_fn, with_lock=with_lock)

    final = store.get(job.job_id)
    assert final is not None
    assert final.status == JobStatus.CANCELLED
    pipeline_fn.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("with_lock", [False, True], ids=["no-lock", "with-lock"])
async def test_ingest_task_cancel_before_task_start_cancelled_write_failure_is_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, with_lock: bool
) -> None:
    """When the CANCELLED write after a refused claim fails, the failure is logged with its traceback, never
    raised, and nothing is ingested."""
    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create(collection="docs")
    _cancel_job(store, job.job_id)
    real_write = store._write_atomic

    def _write() -> None:
        current = store.get(job.job_id)
        if current is not None and current.status == JobStatus.CANCELLED:
            raise OSError("disk full")
        real_write()

    monkeypatch.setattr(store, "_write_atomic", _write)
    pipeline_fn = AsyncMock(return_value=None)

    with caplog.at_level("ERROR", logger="archon_search.services.job_status"):
        await _run_ingest_task(store, job.job_id, pipeline_fn, with_lock=with_lock)

    pipeline_fn.assert_not_awaited()
    [record] = [r for r in caplog.records if "could not persist CANCELLED status" in r.getMessage()]
    assert record.exc_info is not None and isinstance(record.exc_info[1], OSError)


@pytest.mark.anyio
@pytest.mark.parametrize("with_lock", [False, True], ids=["no-lock", "with-lock"])
@pytest.mark.parametrize(
    ("state", "expected_level"),
    [("missing", "WARNING"), ("running", "WARNING"), ("cancelled", "DEBUG")],
)
async def test_ingest_task_refused_claim_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, with_lock: bool, state: str, expected_level: str
) -> None:
    """A RUNNING claim refused for a reason other than a requested cancel runs nothing and leaves the job alone:
    a missing or RUNNING job (e.g. a second task for the same job) is logged as a WARNING naming the job and its
    status; an already-CANCELLED job is where a cancel would leave it anyway, so it is logged at DEBUG only."""
    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create(collection="docs")
    job_id = "no-such-job" if state == "missing" else job.job_id
    if state == "running":
        store.update(job_id, status=JobStatus.RUNNING)
    elif state == "cancelled":
        _cancel_job(store, job_id)
        store.update(job_id, status=JobStatus.CANCELLED)
    status_before = None if state == "missing" else store.get(job_id).status  # type: ignore[union-attr]
    pipeline_fn = AsyncMock(return_value=None)

    with caplog.at_level("DEBUG", logger="archon_search.services.job_status"):
        await _run_ingest_task(store, job_id, pipeline_fn, with_lock=with_lock)

    pipeline_fn.assert_not_awaited()
    final = store.get(job_id)
    assert (final.status if final is not None else None) == status_before
    [record] = [r for r in caplog.records if "not claimed as RUNNING" in r.getMessage()]
    assert record.levelname == expected_level
    expected_status = "missing" if status_before is None else status_before.value
    assert job_id in record.getMessage() and f"status {expected_status}" in record.getMessage()


@pytest.mark.anyio
@pytest.mark.parametrize("with_lock", [False, True], ids=["no-lock", "with-lock"])
async def test_ingest_task_running_claim_persist_failure_marks_failed_without_ingest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_lock: bool
) -> None:
    """When persisting the PENDING -> RUNNING claim fails, the claim did not happen: the job is back to PENDING
    (never left RUNNING) when the task, having run nothing, marks it FAILED instead of leaving a PENDING job
    nothing will run."""
    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create(collection="docs")
    _fail_running_persist(store, job.job_id, monkeypatch)
    # (status before, status written) for every JobStore.update of the job — transition() writes through it too.
    status_writes: list[tuple[JobStatus, object]] = []
    real_update = store.update

    def _recording_update(job_id: str, **kwargs: object) -> object:
        status_writes.append((store.get(job_id).status, kwargs.get("status")))  # type: ignore[union-attr]
        return real_update(job_id, **kwargs)

    monkeypatch.setattr(store, "update", _recording_update)
    pipeline_fn = AsyncMock(return_value=None)

    await _run_ingest_task(store, job.job_id, pipeline_fn, with_lock=with_lock)

    final = store.get(job.job_id)
    assert final is not None
    assert final.status == JobStatus.FAILED
    assert final.error == INGEST_FAILED_DETAIL
    assert [before for before, written in status_writes if written == JobStatus.FAILED] == [JobStatus.PENDING]
    pipeline_fn.assert_not_awaited()


# ---------------------------------------------------------------------------
# make_retry_dispatcher — runs an already-created PENDING IngestJob (a MaintenanceLoop retry)
# ---------------------------------------------------------------------------

_RETRY_OPTIONS = IngestOptions(
    submitted_path="~/retry.md", ingested_by="cli", chunk_ttl_seconds=3600, chunk_scopes=("team-a",)
)
#: ``_RETRY_OPTIONS`` as the pipeline receives them.
_RETRY_PIPELINE_KWARGS: dict[str, Any] = {"ingested_by": "cli", "chunk_ttl_seconds": 3600, "chunk_scopes": ["team-a"]}


def _create_retry_job(
    store: JobStore,
    path: str = "/data/retry.md",
    *,
    namespace: str = DEFAULT_NAMESPACE,
    options: IngestOptions = _RETRY_OPTIONS,
) -> IngestJob:
    """A PENDING maintenance retry job carrying the original request's *options*."""
    return store.create(
        namespace=namespace, source="maintenance", path=path, collection="docs", ingest_options=options
    )


def _retry_app_state(store: JobStore, **attrs: Any) -> State:
    state = State({"job_store": store, "_background_tasks": set(), "ingest_path_policy": MagicMock(), **attrs})
    state.collection_runtime = ServerCollectionRuntime(state, track=functools.partial(_track_background_task, state))
    return state


async def _run_dispatched(state: State, job: IngestJob) -> None:
    make_retry_dispatcher(state)(job)
    (task,) = state._background_tasks
    await task


def test_ingest_persists_request_options_for_a_retry_off_the_wire(client: TestClient, tmp_store: JobStore) -> None:
    """POST /ingest stores the options a maintenance retry must re-apply on the job — never in its wire shape."""
    response = client.post(
        "/ingest",
        json={"collection": "docs", "path": "~/missing-retry-doc.md", "chunk_ttl_seconds": 3600, "chunk_scopes": ["team-a"]},
        headers={"X-Ingested-By": "cli"},
    )

    assert response.status_code == 202
    job_id = response.json()["job_id"]
    job = tmp_store.get(job_id)
    assert job is not None
    assert job.source_path == str(Path("~/missing-retry-doc.md").expanduser().resolve())
    assert job.ingest_options == IngestOptions(
        submitted_path="~/missing-retry-doc.md", ingested_by="cli", chunk_ttl_seconds=3600, chunk_scopes=("team-a",)
    )
    listed = [item for item in client.get("/jobs").json()["items"] if item["job_id"] == job_id]
    for wire_job in (response.json(), client.get(f"/jobs/{job_id}").json(), *listed):
        assert "source_path" in wire_job, "presence anchor: the wire job shape was read"
        assert not {"ingest_options", "submitted_path", "chunk_scopes", "chunk_ttl_seconds"} & set(wire_job)
    assert len(listed) == 1


def test_inline_ingest_stores_no_ingest_options(client: TestClient, tmp_store: JobStore) -> None:
    """An inline (``documents``) ingest has no path a retry could re-read, so it stores no options."""
    response = client.post(
        "/ingest", json={"collection": "docs", "documents": [{"text": "hi", "source_path": "/virtual/a.md"}]}
    )

    assert response.status_code == 202
    job = tmp_store.get(response.json()["job_id"])
    assert job is not None
    assert job.ingest_options is None


@pytest.mark.anyio
async def test_retry_dispatcher_runs_pending_job_with_its_request_options(tmp_path: Path) -> None:
    """The dispatched job runs through POST /ingest's ingest task — claimed RUNNING, DONE — on the request the
    original ingest made: its path as submitted and resolved, ``ingested_by``, TTL and scopes."""
    store = JobStore(path=tmp_path / "jobs.json")
    job = _create_retry_job(store, namespace="tenantA")
    seen: dict[str, Any] = {}

    async def pipeline_fn(job_id: str, s: JobStore, ingest: ResolvedIngest, **kwargs: Any) -> None:
        claimed = s.get(job_id)
        assert claimed is not None
        seen.update(status=claimed.status, ingest=ingest, namespace=kwargs["namespace"])

    state = _retry_app_state(store, ingest_pipeline=pipeline_fn)
    await _run_dispatched(state, job)

    ingest: ResolvedIngest = seen["ingest"]
    command = ingest.command
    assert (seen["status"], seen["namespace"]) == (JobStatus.RUNNING, "tenantA")
    assert (command.collection, ingest.resolved_path, command.path) == ("docs", "/data/retry.md", "~/retry.md")
    assert (command.ingested_by, command.chunk_ttl_seconds, command.chunk_scopes) == ("cli", 3600, ["team-a"])
    final = store.get(job.job_id)
    assert final is not None
    assert final.status == JobStatus.DONE
    assert state._background_tasks == set(), "the finished task must be discarded from app.state._background_tasks"


@pytest.mark.anyio
async def test_retry_dispatcher_reads_app_state_when_a_job_is_dispatched(tmp_path: Path) -> None:
    """The dispatcher is built before the lifespan fills app.state, so it must read app.state at dispatch time."""
    state = State()
    dispatch = make_retry_dispatcher(state)
    store = JobStore(path=tmp_path / "jobs.json")
    state.job_store, state._background_tasks, state.ingest_pipeline = store, set(), AsyncMock()
    state.collection_runtime = ServerCollectionRuntime(state, track=functools.partial(_track_background_task, state))
    job = _create_retry_job(store)

    dispatch(job)
    (task,) = state._background_tasks
    await task

    state.ingest_pipeline.assert_awaited_once()
    final = store.get(job.job_id)
    assert final is not None
    assert final.status == JobStatus.DONE


@pytest.mark.anyio
async def test_retry_dispatcher_production_branch_ingests_with_request_options(tmp_path: Path) -> None:
    """With the real dependencies wired (no ``ingest_pipeline`` hook), the retry ingests its file through the
    pipeline with the original request's options, under the collection lock it then releases."""
    doc = tmp_path / "retry.md"
    doc.write_text("retry me", encoding="utf-8")
    store = JobStore(path=tmp_path / "jobs.json")
    job = _create_retry_job(store, str(doc))
    search_store, embedder_cache, pipeline, config, fake_embedder = _make_ingest_mocks()
    lock = asyncio.Lock()
    search_store.lock_for = MagicMock(return_value=lock)
    state = _retry_app_state(
        store, search_store=search_store, embedder_cache=embedder_cache, pipeline=pipeline, config=config
    )

    await _run_dispatched(state, job)

    pipeline.ingest_file.assert_awaited_once_with(
        doc, "docs", embedder=fake_embedder, namespace=DEFAULT_NAMESPACE, **_RETRY_PIPELINE_KWARGS
    )
    search_store.lock_for.assert_called_once_with("docs")
    assert not lock.locked()
    final = store.get(job.job_id)
    assert final is not None
    assert final.status == JobStatus.DONE


def _parked_retry(
    store: JobStore, lock: asyncio.Lock, **attrs: Any
) -> tuple[State, IngestJob, AsyncMock]:
    """App state whose collection lock is *lock*, a PENDING retry job, and the ``ingest_pipeline`` hook it would run."""
    search_store = MagicMock()
    search_store.lock_for = MagicMock(return_value=lock)
    pipeline_fn = AsyncMock()
    state = _retry_app_state(store, search_store=search_store, ingest_pipeline=pipeline_fn, **attrs)
    return state, _create_retry_job(store), pipeline_fn


@pytest.mark.anyio
async def test_retry_dispatcher_takes_collection_lock_before_claiming(tmp_path: Path) -> None:
    """A retry waits for the collection lock while still PENDING, so a cancel landing meanwhile (CANCELLING) is
    honoured: once the lock frees, the claim is refused and the job ends CANCELLED without ingesting."""
    store = JobStore(path=tmp_path / "jobs.json")
    lock = asyncio.Lock()
    state, job, pipeline_fn = _parked_retry(store, lock)

    await lock.acquire()  # held by another writer
    async with reaping(state._background_tasks):
        make_retry_dispatcher(state)(job)
        (task,) = state._background_tasks
        await until_parked(lock)
        waiting = store.get(job.job_id)
        assert waiting is not None
        assert waiting.status == JobStatus.PENDING, "the claim must wait for the collection lock"
        store.transition(job.job_id, {JobStatus.PENDING}, JobStatus.CANCELLING)
        lock.release()
        await task

    final = store.get(job.job_id)
    assert final is not None
    assert final.status == JobStatus.CANCELLED
    pipeline_fn.assert_not_awaited()
    assert not lock.locked()


@pytest.mark.anyio
async def test_retry_dispatcher_waits_for_the_lock_without_a_timeout(tmp_path: Path) -> None:
    """A background retry is no HTTP request: it awaits the lock itself — never under ``asyncio.wait_for`` /
    ``asyncio.timeout`` — so it waits past the lock-wait bound (``INGEST_LOCK_TIMEOUT_S``) instead of failing:
    contention never burns an attempt. It runs once the lock frees."""
    store = JobStore(path=tmp_path / "jobs.json")
    lock = asyncio.Lock()
    state, job, pipeline_fn = _parked_retry(store, lock)
    timeout_used = AssertionError("the retry's lock wait must not be bounded")

    await lock.acquire()
    async with reaping(state._background_tasks):
        with (
            patch("archon_search.constants.INGEST_LOCK_TIMEOUT_S", 0.01),
            patch("asyncio.wait_for", side_effect=timeout_used),
            patch("asyncio.timeout", side_effect=timeout_used),
        ):
            make_retry_dispatcher(state)(job)
            (task,) = state._background_tasks
            await until_parked(lock)
            await asyncio.sleep(0.05)  # five lock-wait bounds
            assert not task.done()
            assert parked_waiters(lock) == 1
            waiting = store.get(job.job_id)
            assert waiting is not None
            assert waiting.status == JobStatus.PENDING
        lock.release()
        await task

    final = store.get(job.job_id)
    assert final is not None
    assert final.status == JobStatus.DONE
    pipeline_fn.assert_awaited_once()
    assert not lock.locked()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("cancel_requested", "expected"),
    [(False, JobStatus.PENDING), (True, JobStatus.CANCELLED)],
    ids=["shutdown", "shutdown-after-cancel-request"],
)
async def test_retry_dispatcher_cancelled_while_parked(
    tmp_path: Path, cancel_requested: bool, expected: JobStatus
) -> None:
    """Cancelling the task parked on the lock (lifespan shutdown) runs nothing and leaves the lock neither held nor
    waited on. A shutdown is no client's cancel, so the job stays PENDING (the restart's recovery marks it FAILED
    "never started", which stays retryable); a cancel a client already requested (CANCELLING) ends CANCELLED."""
    store = JobStore(path=tmp_path / "jobs.json")
    lock = asyncio.Lock()
    state, job, pipeline_fn = _parked_retry(store, lock)

    await lock.acquire()
    async with reaping(state._background_tasks):
        make_retry_dispatcher(state)(job)
        (task,) = state._background_tasks
        await until_parked(lock)
        if cancel_requested:
            store.transition(job.job_id, {JobStatus.PENDING}, JobStatus.CANCELLING, cancel_requested=True)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    final = store.get(job.job_id)
    assert final is not None
    assert final.status == expected
    pipeline_fn.assert_not_awaited()
    assert parked_waiters(lock) == 0
    lock.release()
    assert not lock.locked()


@pytest.mark.anyio
async def test_retry_dispatcher_shutdown_cancel_never_overwrites_a_settled_job(tmp_path: Path) -> None:
    """The cancel write is a guarded transition from CANCELLING only: a parked job some other writer already made
    terminal keeps that status."""
    store = JobStore(path=tmp_path / "jobs.json")
    lock = asyncio.Lock()
    state, job, _ = _parked_retry(store, lock)

    await lock.acquire()
    async with reaping(state._background_tasks):
        make_retry_dispatcher(state)(job)
        (task,) = state._background_tasks
        await until_parked(lock)
        store.update(job.job_id, status=JobStatus.FAILED_EXPIRED)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    final = store.get(job.job_id)
    assert final is not None
    assert final.status == JobStatus.FAILED_EXPIRED


def _failed_original(store: JobStore) -> IngestJob:
    """The client's FAILED POST /ingest job a maintenance retry descends from."""
    original = store.create(path="/data/retry.md", collection="docs", ingest_options=_RETRY_OPTIONS)
    return store.update(original.job_id, status=JobStatus.FAILED, error="ingest failed")


def _retry_loop(store: JobStore, tmp_path: Path, dispatch: MagicMock) -> MaintenanceLoop:
    return MaintenanceLoop(
        job_store=store, search_store=MagicMock(), config=MaintenanceConfig(), data_dir=tmp_path,
        dispatch_retry=dispatch,
    )


def _app_with_parked_retry(
    tmp_path: Path, store: JobStore, lock: asyncio.Lock
) -> tuple[Any, IngestJob, AsyncMock]:
    """A real app sharing *store* whose collection lock is *lock*, plus a PENDING retry job (attempt 1) and the
    ``ingest_pipeline`` hook it would run."""
    config = SearchConfig()
    config.db_path = str(tmp_path / "search")
    app = create_app(config, store)
    pipeline_fn = AsyncMock()
    app.state.search_store = MagicMock(lock_for=MagicMock(return_value=lock))
    app.state.ingest_pipeline = pipeline_fn
    app.state._background_tasks = set()
    retry = store.create(
        source="maintenance", path="/data/retry.md", collection="docs", ingest_options=_RETRY_OPTIONS, retry_count=1
    )
    return app, retry, pipeline_fn


async def _delete_job(app: Any, auth_headers: dict[str, str], job_id: str) -> httpx.Response:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=auth_headers
    ) as http:
        return await http.delete(f"/jobs/{job_id}")


@pytest.mark.anyio
async def test_delete_job_while_retry_parked_ends_the_retry_chain(
    tmp_path: Path, tmp_store: JobStore, auth_headers: dict[str, str]
) -> None:
    """DELETE /jobs/{id} on a retry parked on the collection lock answers 202 CANCELLING; once the lock frees the job
    ends CANCELLED and runs nothing. The client's cancel supersedes the FAILED original it retries, so no maintenance
    pass starts another retry — neither while the cancel settles nor after."""
    original = _failed_original(tmp_store)
    lock = asyncio.Lock()
    app, retry, pipeline_fn = _app_with_parked_retry(tmp_path, tmp_store, lock)
    dispatch = MagicMock()
    loop = _retry_loop(tmp_store, tmp_path, dispatch)

    await lock.acquire()
    async with reaping(app.state._background_tasks):
        make_retry_dispatcher(app.state)(retry)
        (task,) = app.state._background_tasks
        await until_parked(lock)
        response = await _delete_job(app, auth_headers, retry.job_id)
        assert (response.status_code, response.json()["status"]) == (202, JobStatus.CANCELLING.value)
        await loop._run_failed_ingest_retry({})  # the cancel is still settling
        lock.release()
        await task
    await loop._run_failed_ingest_retry({})

    final = tmp_store.get(retry.job_id)
    assert final is not None
    assert final.status == JobStatus.CANCELLED
    pipeline_fn.assert_not_awaited()
    dispatch.assert_not_called()
    assert sorted(j.job_id for j in tmp_store.list()) == sorted([original.job_id, retry.job_id])
    kept = tmp_store.get(original.job_id)
    assert kept is not None
    assert kept.status == JobStatus.FAILED, "superseded, not rewritten"

    # Positive control: the same CANCELLED retry without the client's cancel request (as a shutdown writes it)
    # leaves the chain open, so the pass retries — the cancel request alone stopped it above.
    tmp_store.update(retry.job_id, cancel_requested=False)
    await loop._run_failed_ingest_retry({})
    dispatch.assert_called_once()


@pytest.mark.anyio
async def test_shutdown_while_retry_parked_is_retried_after_restart_recovery(tmp_path: Path) -> None:
    """A shutdown never ends a retry chain: the parked retry stays PENDING, the restart's recovery marks it FAILED
    "never started", and the next pass retries it as the next attempt with the same options."""
    jobs_path = tmp_path / "jobs.json"
    store = JobStore(path=jobs_path)
    _failed_original(store)
    lock = asyncio.Lock()
    app, retry, _ = _app_with_parked_retry(tmp_path, store, lock)

    await lock.acquire()
    async with reaping(app.state._background_tasks):
        make_retry_dispatcher(app.state)(retry)
        (task,) = app.state._background_tasks
        await until_parked(lock)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    restarted = JobStore(path=jobs_path)
    recovered = restarted.get(retry.job_id)
    assert recovered is not None
    assert (recovered.status, recovered.error) == (JobStatus.FAILED, NOT_STARTED_BEFORE_RESTART_DETAIL)
    assert not restarted.crashed_ingest_on_load
    dispatch = MagicMock()
    await _retry_loop(restarted, tmp_path, dispatch)._run_failed_ingest_retry({})

    (next_retry,) = [c.args[0] for c in dispatch.call_args_list]
    assert (next_retry.retry_count, next_retry.ingest_options) == (2, _RETRY_OPTIONS)


@pytest.mark.anyio
@pytest.mark.parametrize(("user_cancel", "retried"), [(False, True), (True, False)], ids=["shutdown", "user-cancel"])
async def test_running_retry_cancelled_by_shutdown_stays_retryable_unlike_a_user_cancel(
    tmp_path: Path, tmp_store: JobStore, auth_headers: dict[str, str], user_cancel: bool, retried: bool
) -> None:
    """A RUNNING retry the shutdown cancels ends CANCELLED as any interrupted ingest does, but that is no client's
    cancel: the next pass retries the chain again, as the next attempt — the interrupted retry used its attempt. One a
    client cancelled (DELETE /jobs/{id}) before the shutdown ends the chain. ``cancel_requested`` tells them apart and
    never reaches the wire."""
    _failed_original(tmp_store)
    lock = asyncio.Lock()
    app, retry, pipeline_fn = _app_with_parked_retry(tmp_path, tmp_store, lock)
    started = asyncio.Event()

    async def _ingest_until_cancelled(*_: Any, **__: Any) -> None:
        started.set()
        await asyncio.Event().wait()

    pipeline_fn.side_effect = _ingest_until_cancelled
    async with reaping(app.state._background_tasks):
        make_retry_dispatcher(app.state)(retry)
        (task,) = app.state._background_tasks
        await started.wait()
        if user_cancel:
            response = await _delete_job(app, auth_headers, retry.job_id)
            assert response.status_code == 202
            assert "cancel_requested" not in response.json()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    final = tmp_store.get(retry.job_id)
    assert final is not None
    assert (final.status, final.cancel_requested) == (JobStatus.CANCELLED, user_cancel)
    dispatch = MagicMock()
    await _retry_loop(tmp_store, tmp_path, dispatch)._run_failed_ingest_retry({})
    assert [c.args[0].retry_count for c in dispatch.call_args_list] == ([2] if retried else [])


@pytest.mark.anyio
async def test_delete_job_on_parked_retry_then_crash_completes_the_cancel(
    tmp_path: Path, auth_headers: dict[str, str]
) -> None:
    """A retry a client cancelled while it was parked is still CANCELLING if the process then dies. It never ran, so
    the restart completes the cancel as its task would have — CANCELLED — and arms no crash-loop guard (the same
    parked retry the client did not cancel loads FAILED "never started" and arms none either). The client's cancel
    still ends the chain, so nothing is retried."""
    jobs_path = tmp_path / "jobs.json"
    store = JobStore(path=jobs_path)
    _failed_original(store)
    lock = asyncio.Lock()
    app, retry, _ = _app_with_parked_retry(tmp_path, store, lock)

    await lock.acquire()
    async with reaping(app.state._background_tasks):
        make_retry_dispatcher(app.state)(retry)
        await until_parked(lock)
        response = await _delete_job(app, auth_headers, retry.job_id)
        assert response.status_code == 202
        # The process dies here: the task never runs again.

        restarted = JobStore(path=jobs_path)
        recovered = restarted.get(retry.job_id)
        assert recovered is not None
        assert (recovered.status, recovered.error) == (JobStatus.CANCELLED, None)
        assert not restarted.crashed_ingest_on_load
        dispatch = MagicMock()
        await _retry_loop(restarted, tmp_path, dispatch)._run_failed_ingest_retry({})
        dispatch.assert_not_called()


def test_delete_running_ingest_then_crash_still_arms_the_crash_loop_guard(
    tmp_path: Path, client: TestClient, tmp_store: JobStore
) -> None:
    """A cancel does not stop a RUNNING ingest (its task keeps writing until it ends), so one still CANCELLING when
    the process dies was running: the restart reads it as the crash it is and arms the guard."""
    job = tmp_store.create(path="/data/file.md", collection="docs")
    tmp_store.update(job.job_id, status=JobStatus.RUNNING)

    response = client.delete(f"/jobs/{job.job_id}")

    assert response.status_code == 202
    restarted = JobStore(path=tmp_path / "jobs.json")
    recovered = restarted.get(job.job_id)
    assert recovered is not None
    assert (recovered.status, recovered.error) == (JobStatus.FAILED, PROCESS_RESTART_ERROR)
    assert restarted.crashed_ingest_on_load


@pytest.mark.parametrize(
    ("started", "before_start"), [(False, True), (True, False)], ids=["pending", "running"]
)
def test_delete_job_records_whether_the_job_had_started(
    tmp_path: Path, client: TestClient, tmp_store: JobStore, started: bool, before_start: bool
) -> None:
    """DELETE /jobs/{id} marks a job it cancels while PENDING as ``cancelled_before_start`` (kept in the jobs file
    only, off the wire): its task has not claimed it RUNNING, so a restart finding it CANCELLING knows nothing ran."""
    job = tmp_store.create(path="/data/file.md", collection="docs")
    if started:
        tmp_store.update(job.job_id, status=JobStatus.RUNNING)

    response = client.delete(f"/jobs/{job.job_id}")

    assert response.status_code == 202
    assert "cancelled_before_start" not in response.json()
    assert "cancelled_before_start" not in client.get(f"/jobs/{job.job_id}").json()
    cancelled = tmp_store.get(job.job_id)
    assert cancelled is not None
    assert cancelled.cancelled_before_start is before_start
    rows = {row["job_id"]: row for row in json.loads((tmp_path / "jobs.json").read_text())}
    assert ("cancelled_before_start" in rows[job.job_id]) is before_start


def test_delete_job_records_the_cancel_request_off_the_wire(
    tmp_path: Path, client: TestClient, tmp_store: JobStore
) -> None:
    """DELETE /jobs/{id} marks the job ``cancel_requested`` (kept in the jobs file) without adding a wire field."""
    job = tmp_store.create(path="/data/file.md", collection="docs")

    response = client.delete(f"/jobs/{job.job_id}")

    assert response.status_code == 202
    assert "cancel_requested" not in response.json()
    assert "cancel_requested" not in client.get(f"/jobs/{job.job_id}").json()
    rows = {row["job_id"]: row for row in json.loads((tmp_path / "jobs.json").read_text())}
    assert (rows[job.job_id]["status"], rows[job.job_id]["cancel_requested"]) == (JobStatus.CANCELLING.value, True)


@pytest.mark.parametrize(
    ("changes", "refusal"),
    [
        ({"chunk_ttl_seconds": 0}, ValidationError),
        ({"glob_pattern": "../*.md"}, PathUnsafeError),
        ({"glob_pattern": ""}, PathUnsafeError),
    ],
    ids=["ttl-out-of-range", "unsafe-pattern", "empty-pattern"],
)
def test_retry_dispatcher_rejects_invalid_persisted_options(
    tmp_path: Path, changes: dict[str, Any], refusal: type[Exception]
) -> None:
    """Options POST /ingest would refuse raise from the dispatcher (MaintenanceLoop then writes the job FAILED) and
    spawn no task."""
    store = JobStore(path=tmp_path / "jobs.json")
    job = _create_retry_job(store, options=replace(_RETRY_OPTIONS, **changes))
    state = _retry_app_state(store, ingest_pipeline=AsyncMock())

    with pytest.raises(refusal):
        make_retry_dispatcher(state)(job)

    assert state._background_tasks == set()


@pytest.mark.anyio
async def test_retry_dispatcher_reads_a_stored_every_file_pattern_as_none(tmp_path: Path) -> None:
    """``**/*`` is no pattern, so a retry of it never refuses a path that is not a folder."""
    store = JobStore(path=tmp_path / "jobs.json")
    job = _create_retry_job(store, options=replace(_RETRY_OPTIONS, glob_pattern="**/*"))
    state = _retry_app_state(store)
    state.collection_runtime = MagicMock(run_ingest=AsyncMock())

    await _run_dispatched(state, job)

    ((ingest, _lock), _) = state.collection_runtime.run_ingest.call_args
    assert ingest.ingest.command.glob_pattern is None


def test_retry_dispatcher_rejects_a_job_without_ingest_options(tmp_path: Path) -> None:
    """A job whose original request is unknown is never run with request defaults (no scopes would widen access):
    the dispatcher raises and spawns no task."""
    store = JobStore(path=tmp_path / "jobs.json")
    job = store.create(source="maintenance", path="/data/retry.md", collection="docs")
    state = _retry_app_state(store, ingest_pipeline=AsyncMock())

    with pytest.raises(ValueError, match="no ingest options"):
        make_retry_dispatcher(state)(job)

    assert state._background_tasks == set()


@pytest.mark.anyio
async def test_retry_dispatcher_failure_is_sanitized(tmp_path: Path) -> None:
    """A failing dispatched ingest ends FAILED with the sanitized detail, never the exception text."""
    store = JobStore(path=tmp_path / "jobs.json")
    job = _create_retry_job(store)
    state = _retry_app_state(store, ingest_pipeline=AsyncMock(side_effect=RuntimeError(LEAK_NEEDLE)))

    await _run_dispatched(state, job)

    final = store.get(job.job_id)
    assert final is not None
    assert final.status == JobStatus.FAILED
    assert final.error == INGEST_FAILED_DETAIL


def test_restRequest_booleanTtl_refused() -> None:
    with pytest.raises(ValidationError) as raised:
        IngestRequest.model_validate({"collection": "docs", "chunk_ttl_seconds": True})
    assert [e["msg"] for e in raised.value.errors()] == [
        "Value error, chunk_ttl_seconds must be an integer, not a boolean"
    ]
