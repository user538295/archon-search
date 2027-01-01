"""REST ``POST /route``: a thin adapter over ``RouteService`` (BE-9).

The route resolves the caller, builds a command, calls the service and renders the outcome or the ``ServiceError``
through one error table.  These tests drive the route with a stub service, so only the adapter is under test; every wire
text below is a literal, so a changed constant cannot change its own expectation.
"""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient

from archon_search.server import routes_route
from archon_search.services.authz import AuthIdentity
from archon_search.services.route_command import RouteCommand
from archon_search.services.route_service import RouteOutcome
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from tests.server.test_request_hardening import _client as _create_app_client

_NAMESPACE = "tenant-a"
_FACTORY = "archon_search.server.routes_route.build_route_service_from_state"
_BODY = {"query": "q"}
_PLAIN_500_BODY = "Internal Server Error"


def _app(*, authenticated: bool = True) -> FastAPI:
    app = FastAPI()
    app.include_router(routes_route.router)
    app.state.pipeline = MagicMock()
    app.state.config = MagicMock()
    if authenticated:

        @app.middleware("http")
        async def _stamp_identity(request: Request, call_next):  # type: ignore[no-untyped-def]
            request.state.namespace = _NAMESPACE
            return await call_next(request)

    return app


def _outcome() -> RouteOutcome:
    return RouteOutcome(pre_context="ctx", pinned_names=["p"], routable_names=["r1", "r2"], decomposer_invoked=True)


@pytest.fixture
def stub_service() -> Iterator[MagicMock]:
    service = MagicMock()
    service.route = AsyncMock(return_value=_outcome())
    with patch(_FACTORY, return_value=service):
        yield service


def _client(app: FastAPI) -> TestClient:
    return TestClient(app, raise_server_exceptions=False)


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
    ServiceErrorKind.KEY_FORBIDDEN: "admin key required",
    ServiceErrorKind.KEY_NOT_FOUND: "Key not found: 'abc'",
    ServiceErrorKind.KEY_CONFLICT: "rotation conflicts with the environment key",
    ServiceErrorKind.KEY_OPERATION_FAILED: "key creation failed; see the server log for details",
    ServiceErrorKind.COLLECTION_CONFLICT: "collection conflict text",
    ServiceErrorKind.COLLECTION_IN_USE: "collection in use text",
    ServiceErrorKind.PATH_UNSAFE: "path is unsafe text",
    ServiceErrorKind.INVALID_PARAMETER: "invalid parameter text",
    ServiceErrorKind.FILE_TOO_LARGE: "file too large text",
    ServiceErrorKind.PATH_NOT_FOUND: "path not found text",
}

# kind -> (status, JSON body; ``None`` for the plain-text 500).  Every kind but the three the route raises answers as a
# JSON 500 with the kind's fixed detail (an unreachable row that keeps the table exhaustive).
_ERROR_TABLE = [
    (ServiceErrorKind.VALIDATION, 400, {"detail": "validation text"}),
    (ServiceErrorKind.ROUTING_TIMED_OUT, 504, {"detail": "routing timed out"}),
    (ServiceErrorKind.ROUTE_FAILED, 500, None),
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
    (ServiceErrorKind.ROUTING_UNAVAILABLE, 500, {"detail": "service unavailable: routing could not be completed"}),
    (
        ServiceErrorKind.GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED,
        500,
        {"detail": "graph_mode is not supported with multi-collection fanout; use a single collection"},
    ),
    (ServiceErrorKind.NO_COLLECTIONS_AVAILABLE, 500, {"detail": "no collections available"}),
    (ServiceErrorKind.STORE_BUSY, 500, {"detail": "collection is busy with another write; retry later"}),
    (
        ServiceErrorKind.REINDEX_IN_PROGRESS,
        500,
        {"detail": "reindex in progress; wait for job to complete before changing embedding model"},
    ),
    (ServiceErrorKind.JOB_NOT_FOUND, 500, {"detail": "Job not found"}),
    (
        ServiceErrorKind.JOB_NOT_RESUMABLE,
        500,
        {"detail": "only export, import, and migration jobs support resume"},
    ),
    (ServiceErrorKind.JOB_NOT_FAILED, 500, {"detail": "job is QUEUED; only a FAILED job can be resumed"}),
    (ServiceErrorKind.JOB_SOURCE_NOT_FOUND, 500, {"detail": "source archive not found; cannot resume"}),
    (ServiceErrorKind.JOB_NOT_CANCELLABLE, 500, {"detail": "a sync cannot be cancelled"}),
    (ServiceErrorKind.JOB_STORE_WRITE_FAILED, 500, {"detail": "internal error"}),
    (ServiceErrorKind.KEY_FORBIDDEN, 500, {"detail": "admin key required"}),
    (ServiceErrorKind.KEY_NOT_FOUND, 500, {"detail": "Key not found: 'abc'"}),
    (ServiceErrorKind.KEY_CONFLICT, 500, {"detail": "rotation conflicts with the environment key"}),
    (
        ServiceErrorKind.KEY_STORE_UNREADABLE,
        500,
        {"detail": "keys.json could not be read; no key changes were made; see the server log for details"},
    ),
    (ServiceErrorKind.KEY_OPERATION_FAILED, 500, {"detail": "key creation failed; see the server log for details"}),
    (ServiceErrorKind.ADMIN_REQUIRED, 500, {"detail": "this operation requires an admin API key"}),
    (ServiceErrorKind.COLLECTION_CONFLICT, 500, {"detail": "collection conflict text"}),
    (ServiceErrorKind.COLLECTION_IN_USE, 500, {"detail": "collection in use text"}),
    (
        ServiceErrorKind.CONFIG_PERSIST_FAILED,
        500,
        {"detail": "could not save the collection change to the config file; see the server log for details"},
    ),
    (
        ServiceErrorKind.COLLECTION_DROP_FAILED,
        500,
        {"detail": "could not remove the collection from the store; see the server log for details"},
    ),
    (ServiceErrorKind.INGEST_BUSY, 500, {"detail": "too many ingest jobs are running; retry later"}),
    (ServiceErrorKind.PATH_UNSAFE, 500, {"detail": "path is unsafe text"}),
    (ServiceErrorKind.ADD_FAILED, 500, {"detail": "internal error"}),
    (ServiceErrorKind.INVALID_PARAMETER, 500, {"detail": "invalid parameter text"}),
    (ServiceErrorKind.FILE_TOO_LARGE, 500, {"detail": "file too large text"}),
    (ServiceErrorKind.PATH_NOT_FOUND, 500, {"detail": "path not found text"}),
    (ServiceErrorKind.COLLECTION_UNAVAILABLE, 500, {"detail": "collection name is not available to this namespace"}),
]


def test_route_rest_error_table_statuses_and_bodies_are_unchanged_set_covers_every_kind() -> None:
    assert {row[0] for row in _ERROR_TABLE} == set(ServiceErrorKind)


@pytest.mark.parametrize(("kind", "status", "body"), _ERROR_TABLE, ids=[row[0].value for row in _ERROR_TABLE])
def test_route_rest_error_table_statuses_and_bodies_are_unchanged(
    stub_service: MagicMock, kind: ServiceErrorKind, status: int, body: dict | None
) -> None:
    """400 and 504 are JSON ``{"detail": ...}``; ``route_failed`` is Starlette's plain-text 500; the rest are unreachable rows."""
    stub_service.route = AsyncMock(side_effect=ServiceError(kind, _DETAIL_FOR_KIND.get(kind)))

    response = _client(_app()).post("/route", json=_BODY)

    assert response.status_code == status
    if body is None:
        assert response.text == _PLAIN_500_BODY
        assert response.headers["content-type"].startswith("text/plain")
    else:
        assert response.json() == body
    assert "retry-after" not in response.headers


def test_route_failed_row_exists_and_is_plain_text_not_the_fallthrough() -> None:
    """A deleted row would hit ``assert_never`` and still look like a plain 500 over HTTP, so the table is called directly."""
    response = routes_route._error_response(ServiceError(ServiceErrorKind.ROUTE_FAILED))

    assert isinstance(response, PlainTextResponse)
    assert (response.status_code, bytes(response.body)) == (500, _PLAIN_500_BODY.encode())


def test_route_without_an_identity_is_401_authentication_required_before_the_service() -> None:
    with patch(_FACTORY) as factory:
        response = _client(_app(authenticated=False)).post("/route", json=_BODY)

    assert response.status_code == 401
    assert response.json() == {"detail": "authentication required"}
    factory.assert_not_called()


def test_route_hands_the_service_the_command_and_the_resolved_caller(stub_service: MagicMock) -> None:
    response = _client(_app()).post("/route", json={"query": "  q  ", "slots": 3})

    assert response.status_code == 200
    command, caller = stub_service.route.await_args.args
    assert caller == AuthIdentity(namespace=_NAMESPACE, admin=False)
    assert command == RouteCommand(query="  q  ", slots=3)


def test_route_without_slots_reaches_the_service_as_none(stub_service: MagicMock) -> None:
    _client(_app()).post("/route", json=_BODY)

    command, _caller = stub_service.route.await_args.args
    assert command == RouteCommand(query="q", slots=None)


def test_route_renders_the_outcome_as_the_four_response_fields(stub_service: MagicMock) -> None:
    response = _client(_app()).post("/route", json=_BODY)

    assert response.status_code == 200
    assert response.json() == {
        "pre_context": "ctx",
        "pinned_names": ["p"],
        "routable_names": ["r1", "r2"],
        "decomposer_invoked": True,
    }


def test_route_module_keeps_no_pipeline_helpers_of_the_old_handler() -> None:
    """BE-9: the router builder, the redaction, the telemetry emitters and every pipeline-facing import left with the old handler."""
    for name in (
        "_build_router",
        "_redact_validation",
        "MultiCollectionRouter",
        "TelemetryEntry",
        "bind_stage_recorder",
        "path_to_collection_name",
        "asyncio",
        "HTTPException",
    ):
        assert not hasattr(routes_route, name), name


def test_route_failing_stack_carries_request_id_and_cors_headers_on_the_plain_500(tmp_path: Path) -> None:
    """S18: the plain 500 is an ordinary response, so it passes the request-id and CORS middleware of the real stack."""
    origin = "https://app.example.com"
    service = MagicMock()
    service.route = AsyncMock(side_effect=ServiceError(ServiceErrorKind.ROUTE_FAILED))
    client = _create_app_client(tmp_path, cors_origins=[origin])

    with patch(_FACTORY, return_value=service):
        response = client.post(
            "/route",
            json=_BODY,
            headers={"Authorization": f"Bearer {'0' * 64}", "Origin": origin},
        )

    assert response.status_code == 500
    assert response.headers["content-type"].startswith("text/plain")
    assert response.text == _PLAIN_500_BODY
    assert response.headers["x-request-id"]
    assert response.headers["access-control-allow-origin"] == origin
