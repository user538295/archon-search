"""REST ``POST /explain``: a thin adapter over ``ExplainService`` (BE-10).

The route resolves the caller, builds a command, calls the service and renders the outcome or the ``ServiceError``
through one error table.  These tests drive the route with a stub service, so only the adapter is under test; every wire
text below is a literal, so a changed constant cannot change its own expectation.
"""
from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient

from archon_search.server import routes_explain
from archon_search.services.authz import AuthIdentity
from archon_search.services.explain_command import ExplainCommand
from archon_search.services.explain_service import ExplainOutcome
from archon_search.services.service_error import ServiceError, ServiceErrorKind

_NAMESPACE = "tenant-a"
_FACTORY = "archon_search.server.routes_explain.build_explain_service_from_state"
_BODY = {"collection": "col", "query": "q"}
_PLAIN_500_BODY = "Internal Server Error"
_RETRY_AFTER = "30"
_METADATA_STORE_BODY = {"detail": "service unavailable: metadata store could not be reached", "code": "metadata_store_error"}


def _app(*, authenticated: bool = True) -> FastAPI:
    app = FastAPI()
    app.include_router(routes_explain.router)
    app.state.pipeline = MagicMock()
    app.state.config = MagicMock()
    if authenticated:

        @app.middleware("http")
        async def _stamp_identity(request: Request, call_next):  # type: ignore[no-untyped-def]
            request.state.namespace = _NAMESPACE
            return await call_next(request)

    return app


def _outcome(**overrides: object) -> ExplainOutcome:
    fields: dict[str, object] = {
        "rerank": True,
        "routing": None,
        "collection": "docs",
        "acl_filtered": False,
        "results": (),
        "near_misses": (),
        "excluded_collections": (),
        "embedding_model": "m1",
        "hyde_applied": False,
        "stage_timings_ms": None,
        "rag_fusion_applied": False,
        "rag_fusion_queries_used": 0,
        "rag_fusion_attempted": False,
        "rag_fusion_failure_reason": None,
        "rag_fusion_sub_queries": None,
        "graph_mode_applied": None,
        "ppr_entities_matched": None,
    }
    fields.update(overrides)
    return ExplainOutcome(**fields)  # type: ignore[arg-type]


@pytest.fixture
def stub_service() -> Iterator[MagicMock]:
    service = MagicMock()
    service.explain = AsyncMock(return_value=_outcome())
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

# kind -> (status, JSON body; ``None`` for the plain-text 500).  Q28: ``hyde_failed``, ``internal``, ``routing_timed_out``,
# ``route_failed`` and ``job_not_found`` are never raised by explain; they answer as a JSON 500 with the kind's fixed detail.
_ERROR_TABLE = [
    (ServiceErrorKind.VALIDATION, 422, {"detail": "validation text"}),
    (ServiceErrorKind.INVALID_GRAPH_MODE, 422, {"detail": "graph mode text"}),
    (ServiceErrorKind.GRAPH_DISABLED, 422, {"detail": "graph disabled text"}),
    (ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE, 422, {"detail": "scope filter text"}),
    (
        ServiceErrorKind.GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED,
        422,
        {"detail": "graph_mode is not supported with multi-collection fanout; use a single collection"},
    ),
    (
        ServiceErrorKind.INVALID_SCOPE_FILTER,
        400,
        {"detail": {"code": "invalid_scope_filter", "message": "scope syntax text"}},
    ),
    (
        ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT,
        422,
        {"detail": {"code": "graph_communities_not_built", "message": "communities text"}},
    ),
    (ServiceErrorKind.NOT_FOUND, 404, {"detail": "collection not found"}),
    (ServiceErrorKind.NO_COLLECTIONS_AVAILABLE, 404, {"detail": "no collections available"}),
    (ServiceErrorKind.METADATA_STORE_ERROR, 503, _METADATA_STORE_BODY),
    (
        ServiceErrorKind.EMBEDDER_NOT_READY,
        503,
        {"detail": "service unavailable: embedding model still loading", "code": "embedder_not_ready"},
    ),
    (
        ServiceErrorKind.ROUTING_UNAVAILABLE,
        503,
        {"detail": "service unavailable: routing could not be completed", "code": "service_unavailable"},
    ),
    (ServiceErrorKind.TIMEOUT, 504, {"detail": "Search timed out"}),
    (ServiceErrorKind.EXPLAIN_FAILED, 500, {"detail": "explain failed"}),
    (ServiceErrorKind.EXPLAIN_STAGE_FAILED, 500, {"detail": "stage error: RuntimeError"}),
    (ServiceErrorKind.EMBEDDER_LOAD_FAILED, 500, None),
    (ServiceErrorKind.HYDE_FAILED, 500, {"detail": "search failed"}),
    (ServiceErrorKind.INTERNAL, 500, {"detail": "search failed"}),
    (ServiceErrorKind.ROUTING_TIMED_OUT, 500, {"detail": "routing timed out"}),
    (ServiceErrorKind.ROUTE_FAILED, 500, {"detail": "route failed"}),
    (
        ServiceErrorKind.STORE_BUSY,
        503,
        {"detail": "collection is busy with another write; retry later", "code": "store_busy"},
    ),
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


def test_error_table_covers_every_service_error_kind() -> None:
    assert {row[0] for row in _ERROR_TABLE} == set(ServiceErrorKind)


@pytest.mark.parametrize(("kind", "status", "body"), _ERROR_TABLE, ids=[row[0].value for row in _ERROR_TABLE])
def test_rest_error_table_renders_each_service_error_kind_to_todays_body(
    stub_service: MagicMock, kind: ServiceErrorKind, status: int, body: dict | None
) -> None:
    """Body shape and status per kind; ``Retry-After`` only on ``embedder_not_ready``; ``embedder_load_failed`` is plain text."""
    stub_service.explain = AsyncMock(side_effect=ServiceError(kind, _DETAIL_FOR_KIND.get(kind)))

    response = _client(_app()).post("/explain", json=_BODY)

    assert response.status_code == status
    if body is None:
        assert response.text == _PLAIN_500_BODY
        assert response.headers["content-type"].startswith("text/plain")
    else:
        assert response.json() == body
    expected_retry_after = _RETRY_AFTER if kind is ServiceErrorKind.EMBEDDER_NOT_READY else None
    assert response.headers.get("retry-after") == expected_retry_after


def test_embedder_load_failed_row_exists_and_is_plain_text_not_the_fallthrough() -> None:
    """A deleted row would hit ``assert_never`` and still look like a plain 500 over HTTP, so the table is called directly."""
    response = routes_explain._error_response(ServiceError(ServiceErrorKind.EMBEDDER_LOAD_FAILED))

    assert isinstance(response, PlainTextResponse)
    assert (response.status_code, bytes(response.body)) == (500, _PLAIN_500_BODY.encode())


def test_explain_without_an_identity_is_401_authentication_required_before_the_service() -> None:
    with patch(_FACTORY) as factory:
        response = _client(_app(authenticated=False)).post("/explain", json=_BODY)

    assert response.status_code == 401
    assert response.json() == {"detail": "authentication required"}
    factory.assert_not_called()


def test_explain_hands_the_service_the_command_and_the_resolved_caller(stub_service: MagicMock) -> None:
    body = {
        "query": "q",
        "collections": ["a", "b"],
        "top_k": 7,
        "rerank": True,
        "hyde": True,
        "rag_fusion": True,
        "scope_filter": "a=b",
    }

    response = _client(_app()).post("/explain", json=body)

    assert response.status_code == 200
    command, caller = stub_service.explain.await_args.args
    assert caller == AuthIdentity(namespace=_NAMESPACE, admin=False)
    assert command == ExplainCommand(
        query="q",
        collection=None,
        collections=("a", "b"),
        top_k=7,
        rerank=True,
        hyde=True,
        rag_fusion=True,
        graph_mode=None,
        scope_filter="a=b",
    )


def test_explain_maps_a_pinned_collection_with_non_default_flags(stub_service: MagicMock) -> None:
    body = {"query": "q", "collection": "col", "rerank": False, "graph_mode": "global"}

    _client(_app()).post("/explain", json=body)

    command, _caller = stub_service.explain.await_args.args
    assert command == ExplainCommand(query="q", collection="col", rerank=False, graph_mode="global")


def test_explain_defaults_reach_the_service_as_the_commands_defaults(stub_service: MagicMock) -> None:
    _client(_app()).post("/explain", json={"query": "q"})

    command, _caller = stub_service.explain.await_args.args
    assert command == ExplainCommand(query="q")


def test_the_body_omits_stage_timings_when_the_outcome_has_none_and_keeps_them_otherwise(stub_service: MagicMock) -> None:
    absent = _client(_app()).post("/explain", json=_BODY).json()
    stub_service.explain = AsyncMock(return_value=_outcome(stage_timings_ms={"total": 12.5}))
    present = _client(_app()).post("/explain", json=_BODY).json()

    assert "stage_timings_ms" not in absent
    assert present["stage_timings_ms"] == {"total": 12.5}
    assert absent["routing"] is None


def test_a_model_level_422_keeps_the_framework_list_with_its_input_echo() -> None:
    """S54: REST's own 422 body is untouched: the framework list, ``Value error, `` text and the echoed ``input``."""
    response = _client(_app()).post("/explain", json={"query": "q", "collection": "a", "collections": ["b"]})

    assert response.status_code == 422
    (error,) = response.json()["detail"]
    assert error["loc"] == ["body"]
    assert error["msg"] == "Value error, supply either collection or collections, not both"
    assert error["input"] == {"query": "q", "collection": "a", "collections": ["b"]}


def test_route_module_keeps_no_pipeline_helpers_of_the_old_handler() -> None:
    """BE-10: the budget alias, the telemetry emitters and every pipeline-facing import left with the old handler."""
    for name in (
        "_SEARCH_TIMEOUT_SECONDS",
        "_emit_ok",
        "_emit_err",
        "_check_scope_filter",
        "RequestHyDE",
        "MultiCollectionRouter",
        "TelemetryEntry",
        "bind_stage_recorder",
        "ExplainStageError",
    ):
        assert not hasattr(routes_explain, name), name
