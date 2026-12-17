"""REST ``GET /jobs`` and ``GET /jobs/{job_id}``: thin adapters over ``JobsService`` (BE-12).

The routes resolve the caller, build a command, call the service and render the outcome or the ``ServiceError`` through
one error table.  The stub-service tests drive only the adapter; the real-app tests drive the whole stack over a real
job store.  Every wire text below is a literal, so a changed constant cannot change its own expectation.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

import archon_search
from archon_search.config import SearchConfig
from archon_search.constants import DEFAULT_NAMESPACE
from archon_search.jobs.model import JOB_CLASS_KINDS
from archon_search.jobs.store import JobStore
from archon_search.server import routes_jobs
from archon_search.server.app import create_app
from archon_search.services.authz import AuthIdentity
from archon_search.services.jobs_command import JobsGetCommand, JobsListCommand
from archon_search.services.jobs_service import JobsListOutcome
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.types import JobStatus

_NAMESPACE = "tenant-a"
_FACTORY = "archon_search.server.routes_jobs.build_jobs_service_from_state"
_SENTINEL = "SENTINEL-do-not-echo-7c1e"
_JOB_ID = "00000000-0000-0000-0000-000000000001"

_DETAIL_FOR_KIND = {
    ServiceErrorKind.VALIDATION: "validation text",
    ServiceErrorKind.INVALID_GRAPH_MODE: "graph mode text",
    ServiceErrorKind.GRAPH_DISABLED: "graph disabled text",
    ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE: "scope filter text",
    ServiceErrorKind.INVALID_SCOPE_FILTER: "scope syntax text",
    ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT: "communities text",
    ServiceErrorKind.EXPLAIN_STAGE_FAILED: "stage error: RuntimeError",
    ServiceErrorKind.JOB_NOT_FAILED: "job is QUEUED; only a FAILED job can be resumed",
    ServiceErrorKind.JOB_NOT_CANCELLABLE: "a sync cannot be cancelled",
}

# kind -> (status, JSON body).  ``VALIDATION``, ``JOB_NOT_FOUND`` and the five resume and cancel kinds are the rows the
# jobs routes answer; every other kind is an unreachable row (a JSON 500 with the kind's fixed detail) that keeps the
# table exhaustive.
_ERROR_TABLE = [
    (ServiceErrorKind.VALIDATION, 422, {"detail": "validation text"}),
    (ServiceErrorKind.JOB_NOT_FOUND, 404, {"detail": "Job not found"}),
    (
        ServiceErrorKind.JOB_NOT_RESUMABLE,
        409,
        {"detail": "only export, import, and migration jobs support resume"},
    ),
    (ServiceErrorKind.JOB_NOT_FAILED, 409, {"detail": "job is QUEUED; only a FAILED job can be resumed"}),
    (ServiceErrorKind.JOB_SOURCE_NOT_FOUND, 422, {"detail": "source archive not found; cannot resume"}),
    (ServiceErrorKind.JOB_NOT_CANCELLABLE, 409, {"detail": "a sync cannot be cancelled"}),
    (ServiceErrorKind.JOB_STORE_WRITE_FAILED, 500, {"detail": "internal error"}),
    (ServiceErrorKind.INVALID_GRAPH_MODE, 500, {"detail": "graph mode text"}),
    (ServiceErrorKind.GRAPH_DISABLED, 500, {"detail": "graph disabled text"}),
    (ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE, 500, {"detail": "scope filter text"}),
    (ServiceErrorKind.INVALID_SCOPE_FILTER, 500, {"detail": "scope syntax text"}),
    (ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT, 500, {"detail": "communities text"}),
    (ServiceErrorKind.NOT_FOUND, 500, {"detail": "collection not found"}),
    (ServiceErrorKind.METADATA_STORE_ERROR, 500, {"detail": "service unavailable: metadata store could not be reached"}),
    (ServiceErrorKind.EMBEDDER_NOT_READY, 500, {"detail": "service unavailable: embedding model still loading"}),
    (ServiceErrorKind.TIMEOUT, 500, {"detail": "search timed out"}),
    (ServiceErrorKind.HYDE_FAILED, 500, {"detail": "search failed"}),
    (ServiceErrorKind.INTERNAL, 500, {"detail": "search failed"}),
    (ServiceErrorKind.EXPLAIN_FAILED, 500, {"detail": "explain failed"}),
    (ServiceErrorKind.EXPLAIN_STAGE_FAILED, 500, {"detail": "stage error: RuntimeError"}),
    (ServiceErrorKind.EMBEDDER_LOAD_FAILED, 500, {"detail": "explain failed"}),
    (ServiceErrorKind.ROUTING_TIMED_OUT, 500, {"detail": "routing timed out"}),
    (ServiceErrorKind.ROUTE_FAILED, 500, {"detail": "route failed"}),
    (ServiceErrorKind.ROUTING_UNAVAILABLE, 500, {"detail": "service unavailable: routing could not be completed"}),
    (
        ServiceErrorKind.GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED,
        500,
        {"detail": "graph_mode is not supported with multi-collection fanout; use a single collection"},
    ),
    (ServiceErrorKind.NO_COLLECTIONS_AVAILABLE, 500, {"detail": "no collections available"}),
]


def _app(*, authenticated: bool = True) -> FastAPI:
    app = FastAPI()
    app.include_router(routes_jobs.router)
    app.state.job_store = MagicMock()
    if authenticated:

        @app.middleware("http")
        async def _stamp_identity(request: Request, call_next):  # type: ignore[no-untyped-def]
            request.state.namespace = _NAMESPACE
            return await call_next(request)

    return app


@pytest.fixture
def stub_service() -> Iterator[MagicMock]:
    service = MagicMock()
    service.list = MagicMock(return_value=JobsListOutcome(items=[], next_cursor=None, total=0))
    service.get = MagicMock(side_effect=ServiceError(ServiceErrorKind.JOB_NOT_FOUND))
    with patch(_FACTORY, return_value=service):
        yield service


def _client(app: FastAPI) -> TestClient:
    return TestClient(app, raise_server_exceptions=False)


def test_jobs_rest_error_table_covers_every_kind() -> None:
    assert {row[0] for row in _ERROR_TABLE} == set(ServiceErrorKind)


@pytest.mark.parametrize(("kind", "status", "body"), _ERROR_TABLE, ids=[row[0].value for row in _ERROR_TABLE])
def test_jobs_rest_error_table_statuses_and_bodies(
    stub_service: MagicMock, kind: ServiceErrorKind, status: int, body: dict
) -> None:
    """Both routes answer one table: ``422`` and ``404`` are the live rows; the rest answer a JSON 500 with the fixed detail."""
    error = ServiceError(kind, _DETAIL_FOR_KIND.get(kind))
    stub_service.list = MagicMock(side_effect=error)
    stub_service.get = MagicMock(side_effect=error)

    for path in ("/jobs", f"/jobs/{_JOB_ID}"):
        response = _client(_app()).get(path)

        assert response.status_code == status, path
        assert response.json() == body, path


def test_jobs_unreachable_row_is_called_directly_and_is_a_json_500() -> None:
    """An unreachable row is a JSON 500 with the kind's fixed detail; the table is also called directly, without HTTP in between."""
    response = routes_jobs._error_response(ServiceError(ServiceErrorKind.ROUTE_FAILED))

    assert response.status_code == 500
    assert bytes(response.body) == b'{"detail":"route failed"}'


def test_jobs_without_an_identity_is_401_authentication_required_before_the_service() -> None:
    with patch(_FACTORY) as factory:
        responses = [_client(_app(authenticated=False)).get(path) for path in ("/jobs", f"/jobs/{_JOB_ID}")]

    assert [response.status_code for response in responses] == [401, 401]
    assert [response.json() for response in responses] == [{"detail": "authentication required"}] * 2
    factory.assert_not_called()


def test_list_hands_the_service_the_command_and_the_resolved_caller(stub_service: MagicMock) -> None:
    response = _client(_app()).get(
        "/jobs", params=[("status", "done"), ("status", "failed"), ("kind", "Sync"), ("source", "backup"), ("limit", "7"), ("cursor", "c1")]
    )

    assert response.status_code == 200
    command, caller = stub_service.list.call_args.args
    assert command == JobsListCommand(
        status=("done", "failed"), kind=("Sync",), source=("backup",), limit=7, cursor="c1"
    )
    assert caller == AuthIdentity(namespace=_NAMESPACE, admin=False)


def test_list_without_query_reaches_the_service_with_the_defaults(stub_service: MagicMock) -> None:
    _client(_app()).get("/jobs")

    command, _caller = stub_service.list.call_args.args
    assert command == JobsListCommand()


def test_get_hands_the_service_the_job_id_and_the_resolved_caller(stub_service: MagicMock) -> None:
    response = _client(_app()).get(f"/jobs/{_JOB_ID}")

    assert response.status_code == 404
    assert response.json() == {"detail": "Job not found"}
    command, caller = stub_service.get.call_args.args
    assert command == JobsGetCommand(job_id=_JOB_ID)
    assert caller == AuthIdentity(namespace=_NAMESPACE, admin=False)


def test_the_kind_to_type_table_and_the_delete_import_left_the_module() -> None:
    assert not hasattr(routes_jobs, "_KIND_TYPE_MAP")
    assert not hasattr(routes_jobs, "DeleteJob")


def test_every_server_module_closed_with_assert_never_is_one_of_five() -> None:
    """S22: a sixth exhaustive table must be added on purpose, so the set of modules that close with ``assert_never`` is pinned."""
    server_dir = Path(archon_search.__file__).parent / "server"
    closed = {path.stem for path in server_dir.glob("*.py") if re.search(r"\bassert_never\(", path.read_text())}

    assert closed == {"routes_search", "routes_search_with_context", "routes_explain", "routes_route", "routes_jobs"}


# --- real app, real store -------------------------------------------------------------------------------------------


def _real_app(tmp_path: Path, auth_headers: dict[str, str]) -> tuple[TestClient, JobStore, MagicMock]:
    store = JobStore(path=tmp_path / "jobs.json")
    config = SearchConfig()
    config.db_path = str(tmp_path / "search")
    config.namespaces = {DEFAULT_NAMESPACE: DEFAULT_NAMESPACE}
    app = create_app(config, store)
    search_store = MagicMock()
    search_store.connect = AsyncMock()
    search_store.disconnect = AsyncMock()
    app.state.search_store = search_store
    writer = MagicMock()
    app.state.telemetry_writer = writer
    return TestClient(app, headers=auth_headers), store, writer


def _create_one_of_each_kind(store: JobStore) -> dict[str, str]:
    ids: dict[str, str] = {}
    for index, (cls, kind) in enumerate(JOB_CLASS_KINDS):
        job_id = f"{index:08d}-0000-0000-0000-000000000000"
        stamp = f"2030-01-01T00:00:{index:02d}+00:00"
        store.create_job(cls(job_id=job_id, status=JobStatus.DONE, created_at=stamp, updated_at=stamp))
        ids[kind] = job_id
    return ids


@pytest.mark.integration
def test_rest_filters_all_ten_kinds_and_rejects_bad_values_and_cursors(
    tmp_path: Path, auth_headers: dict[str, str]
) -> None:
    client, store, _writer = _real_app(tmp_path, auth_headers)
    ids = _create_one_of_each_kind(store)
    assert len(ids) == 10
    assert {"community_rebuild", "metadata_reindex"} <= ids.keys()

    for kind, job_id in ids.items():
        response = client.get("/jobs", params={"kind": kind})
        assert response.status_code == 200, kind
        assert [item["job_id"] for item in response.json()["items"]] == [job_id], kind

    status_text = client.get("/jobs", params={"status": "nope"})
    assert status_text.status_code == 422
    assert status_text.json() == {
        "detail": "status must be one of: PENDING, QUEUED, RUNNING, DONE, FAILED, FAILED_EXPIRED, CANCELLED, CANCELLING"
    }
    kind_text = (
        "kind must be one of: ingest, reindex, delete, export, import, migration, community_rebuild, sync, "
        "metadata_reindex, description"
    )
    source_text = "source must be one of: user, backup, maintenance"
    status_text_detail = status_text.json()["detail"]
    for name, value, detail in (
        ("kind", "nope", kind_text),
        ("source", "nope", source_text),
        ("status", "", status_text_detail),
        ("kind", "", kind_text),
        ("source", "", source_text),
    ):
        response = client.get("/jobs", params={name: value})
        assert response.status_code == 422, (name, value)
        assert response.json() == {"detail": detail}, (name, value)

    stale = client.get("/jobs", params={"cursor": "no-such-job"})
    blank = client.get("/jobs", params={"cursor": ""})
    for response in (stale, blank):
        assert response.status_code == 422
        assert response.json() == {
            "detail": "cursor does not match a job in this listing; restart the listing without a cursor"
        }

    for params, prefix in (
        ({"status": "nope", "kind": "nope", "source": "nope", "cursor": "no-such-job"}, "status must be one of: "),
        ({"kind": "nope", "source": "nope", "cursor": "no-such-job"}, "kind must be one of: "),
        ({"source": "nope", "cursor": "no-such-job"}, "source must be one of: "),
    ):
        assert client.get("/jobs", params=params).json()["detail"].startswith(prefix), params
    framework_first = client.get("/jobs", params={"limit": 0, "status": "nope"})
    assert framework_first.status_code == 422
    assert isinstance(framework_first.json()["detail"], list)

    for limit in (0, 201):
        response = client.get("/jobs", params={"limit": limit})
        assert response.status_code == 422
        assert isinstance(response.json()["detail"], list)


@pytest.mark.integration
def test_rest_rejection_never_echoes_a_sentinel_in_the_body_or_the_apps_logs(
    tmp_path: Path, auth_headers: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    client, store, writer = _real_app(tmp_path, auth_headers)
    store.create(namespace=DEFAULT_NAMESPACE)

    with caplog.at_level(logging.DEBUG):
        responses = [
            client.get("/jobs", params={name: _SENTINEL}) for name in ("status", "kind", "source", "cursor")
        ]

    assert [response.status_code for response in responses] == [422] * 4
    # The service upper-cases ``status`` and lower-cases ``kind``/``source``, so compare case-folded.
    assert all(_SENTINEL.casefold() not in response.text.casefold() for response in responses)
    # The test client's own request log (``httpx``) echoes the URL it was given; only the app's records count.
    app_records = [record.getMessage() for record in caplog.records if not record.name.startswith("httpx")]
    assert not [message for message in app_records if _SENTINEL.casefold() in message.casefold()]
    assert client.get("/jobs").status_code == 200
    assert client.get("/jobs/no-such-job").status_code == 404
    writer.enqueue.assert_not_called()


@pytest.mark.integration
def test_openapi_declares_the_string_detail_422_only_on_the_list_route(tmp_path: Path, auth_headers: dict[str, str]) -> None:
    client, _store, _writer = _real_app(tmp_path, auth_headers)

    paths = client.app.openapi()["paths"]  # type: ignore[attr-defined]

    list_422 = paths["/jobs"]["get"]["responses"]["422"]["content"]["application/json"]["schema"]["anyOf"]
    assert list_422 == [
        {"$ref": "#/components/schemas/HTTPValidationError"},
        {"$ref": "#/components/schemas/ErrorDetail"},
    ]
    assert paths["/jobs/{job_id}"]["get"]["responses"]["422"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/HTTPValidationError"
    }
    assert paths["/jobs"]["get"]["operationId"] == "list_jobs_jobs_get"
    assert paths["/jobs/{job_id}"]["get"]["operationId"] == "get_job_jobs__job_id__get"
