"""POST /route endpoint — collection routing pre-context for decomposer (Task 5.5).

A thin adapter over ``RouteService``: it resolves the caller, builds a command, calls the service and renders the outcome
or the ``ServiceError`` through one error table.
"""
from __future__ import annotations

from typing import Any, assert_never

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from archon_search.server.authz import caller_identity
from archon_search.server.schemas import (
    RouteRequest,
    RouteResponse,
    render_route_outcome,
)
from archon_search.services.container import build_route_service_from_state
from archon_search.services.route_command import RouteCommand
from archon_search.services.service_error import ServiceError, ServiceErrorKind

# Starlette's plain-text 500 body (never exception text).
_PLAIN_500_BODY = "Internal Server Error"

router = APIRouter()


def _error_response(error: ServiceError) -> JSONResponse | PlainTextResponse:
    """The one error table of the route: a :class:`ServiceError` kind to its REST body and status.

    The service has already logged the failure with its exception and recorded its telemetry; the wire body carries only
    the error's fixed, sanitized detail.  An unexpected failure is Starlette's plain ``500``.
    """
    kind = error.kind
    match kind:
        case ServiceErrorKind.VALIDATION:
            return JSONResponse({"detail": error.detail}, status_code=400)
        case ServiceErrorKind.ROUTING_TIMED_OUT:
            return JSONResponse({"detail": error.detail}, status_code=504)
        case ServiceErrorKind.ROUTE_FAILED:
            return PlainTextResponse(_PLAIN_500_BODY, status_code=500)
        case (
            ServiceErrorKind.INVALID_GRAPH_MODE
            | ServiceErrorKind.GRAPH_DISABLED
            | ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE
            | ServiceErrorKind.INVALID_SCOPE_FILTER
            | ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT
            | ServiceErrorKind.NOT_FOUND
            | ServiceErrorKind.METADATA_STORE_ERROR
            | ServiceErrorKind.EMBEDDER_NOT_READY
            | ServiceErrorKind.TIMEOUT
            | ServiceErrorKind.HYDE_FAILED
            | ServiceErrorKind.INTERNAL
            | ServiceErrorKind.EXPLAIN_FAILED
            | ServiceErrorKind.EXPLAIN_STAGE_FAILED
            | ServiceErrorKind.EMBEDDER_LOAD_FAILED
            | ServiceErrorKind.ROUTING_UNAVAILABLE
            | ServiceErrorKind.GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED
            | ServiceErrorKind.NO_COLLECTIONS_AVAILABLE
            | ServiceErrorKind.JOB_NOT_FOUND
            | ServiceErrorKind.JOB_NOT_RESUMABLE
            | ServiceErrorKind.JOB_NOT_FAILED
            | ServiceErrorKind.JOB_SOURCE_NOT_FOUND
            | ServiceErrorKind.JOB_NOT_CANCELLABLE
            | ServiceErrorKind.JOB_STORE_WRITE_FAILED
            | ServiceErrorKind.KEY_FORBIDDEN
            | ServiceErrorKind.KEY_NOT_FOUND
            | ServiceErrorKind.KEY_CONFLICT
            | ServiceErrorKind.KEY_STORE_UNREADABLE
            | ServiceErrorKind.KEY_OPERATION_FAILED
            | ServiceErrorKind.STORE_BUSY
            | ServiceErrorKind.REINDEX_IN_PROGRESS
            | ServiceErrorKind.ADMIN_REQUIRED
            | ServiceErrorKind.COLLECTION_CONFLICT
            | ServiceErrorKind.COLLECTION_IN_USE
            | ServiceErrorKind.CONFIG_PERSIST_FAILED
            | ServiceErrorKind.COLLECTION_DROP_FAILED
            | ServiceErrorKind.INGEST_BUSY
            | ServiceErrorKind.PATH_UNSAFE
            | ServiceErrorKind.ADD_FAILED
            | ServiceErrorKind.INVALID_PARAMETER
            | ServiceErrorKind.FILE_TOO_LARGE
            | ServiceErrorKind.COLLECTION_UNAVAILABLE
            | ServiceErrorKind.PATH_NOT_FOUND
        ):
            # Route never raises these (only another endpoint does); the row keeps the table exhaustive.
            return JSONResponse({"detail": error.detail}, status_code=500)
        case _:
            assert_never(kind)


@router.post("/route", response_model=RouteResponse)
async def route(body: RouteRequest, request: Request) -> Any:
    """Route a query to the appropriate search collections.

    Returns the pre_context block to inject before route_task(), along with
    the resolved pinned and routable collection names and a flag indicating
    whether the decomposer will be invoked.
    """
    caller = caller_identity(request)
    service = build_route_service_from_state(request.app.state)
    try:
        outcome = await service.route(RouteCommand(query=body.query, slots=body.slots), caller)
    except ServiceError as error:
        return _error_response(error)
    return render_route_outcome(outcome)
