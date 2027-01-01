"""POST /explain endpoint handler (A4).

The request and response schemas live in ``server/schemas.py``; adding fields there is a public-contract
change.
They all use ``extra="forbid"``: ``/explain`` is a new endpoint with no legacy clients, so rejecting unknown
fields makes contract violations loud rather than silent — desirable for a debug endpoint.
"""
from __future__ import annotations

from typing import assert_never

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from archon_search.server.authz import caller_identity
from archon_search.server.schemas import (
    CodedErrorDetail,
    ErrorDetail,
    ExplainRequest,
    ExplainResponse,
    render_explain_outcome,
    route_422_response,
)
from archon_search.services.container import build_explain_service_from_state
from archon_search.services.explain_command import ExplainCommand
from archon_search.services.explain_service import ExplainOutcome
from archon_search.services.service_error import (
    EXPLAIN_FAILED_DETAIL,
    INVALID_SCOPE_FILTER_CODE,
    ServiceError,
    ServiceErrorKind,
)

# REST wire text of a fan-out explain that timed out (the 504 body), and of Starlette's plain-text 500.
_SEARCH_TIMED_OUT_DETAIL = "Search timed out"
_PLAIN_500_BODY = "Internal Server Error"

router = APIRouter()

_EXPLAIN_500_DESCRIPTION = (
    "JSON `detail` for a pipeline-stage failure (`<stage> error: <ExceptionType>`) or a failed "
    f"HyDE resolution or pipeline call (`{EXPLAIN_FAILED_DETAIL}`); see the server log for details. "
    "Any other failure (e.g. loading the collection's embedder failing for a reason other than "
    "the embedder not being ready yet) is a plain-text 500."
)


def _error_response(error: ServiceError) -> JSONResponse | PlainTextResponse:
    """The one error table of the route: a :class:`ServiceError` kind to its REST body and status.

    The service has already logged the failure with its exception and recorded its telemetry; the wire body carries only
    the error's fixed, sanitized detail.  An embedder that failed to load is Starlette's plain ``500`` (never exception text).
    """
    kind = error.kind
    match kind:
        case (
            ServiceErrorKind.VALIDATION
            | ServiceErrorKind.INVALID_GRAPH_MODE
            | ServiceErrorKind.GRAPH_DISABLED
            | ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE
            | ServiceErrorKind.GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED
        ):
            return JSONResponse({"detail": error.detail}, status_code=422)
        case ServiceErrorKind.INVALID_SCOPE_FILTER:
            return JSONResponse({"detail": {"code": error.code, "message": error.detail}}, status_code=400)
        case ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT:
            return JSONResponse({"detail": {"code": error.code, "message": error.detail}}, status_code=422)
        case ServiceErrorKind.NOT_FOUND | ServiceErrorKind.NO_COLLECTIONS_AVAILABLE:
            return JSONResponse({"detail": error.detail}, status_code=404)
        case (
            ServiceErrorKind.METADATA_STORE_ERROR
            | ServiceErrorKind.EMBEDDER_NOT_READY
            | ServiceErrorKind.ROUTING_UNAVAILABLE
        ):
            retry_after = error.retry_after_seconds
            return JSONResponse(
                {"detail": error.detail, "code": error.code},
                status_code=503,
                headers=None if retry_after is None else {"Retry-After": str(retry_after)},
            )
        case ServiceErrorKind.TIMEOUT:
            return JSONResponse({"detail": _SEARCH_TIMED_OUT_DETAIL}, status_code=504)
        case ServiceErrorKind.EXPLAIN_FAILED | ServiceErrorKind.EXPLAIN_STAGE_FAILED:
            return JSONResponse({"detail": error.detail}, status_code=500)
        case ServiceErrorKind.EMBEDDER_LOAD_FAILED:
            return PlainTextResponse(_PLAIN_500_BODY, status_code=500)
        case (
            ServiceErrorKind.HYDE_FAILED
            | ServiceErrorKind.INTERNAL
            | ServiceErrorKind.ROUTING_TIMED_OUT
            | ServiceErrorKind.ROUTE_FAILED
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
            # Explain never raises these (its steps fall back to ``explain_failed``; only ``/route`` raises ``ROUTING_TIMED_OUT`` and ``ROUTE_FAILED``, only the jobs service the ``JOB_*`` kinds, only the keys service the ``KEY_*`` kinds, only the documents service ``STORE_BUSY``, only the collections service ``REINDEX_IN_PROGRESS``, only the collection registry service the admin and collection delete kinds); the row keeps the table exhaustive.
            return JSONResponse({"detail": error.detail}, status_code=500)
        case _:
            assert_never(kind)


def _render_outcome(outcome: ExplainOutcome) -> JSONResponse:
    """Render the service outcome as the REST body; ``stage_timings_ms`` is left out when stage timings are off."""
    body = render_explain_outcome(outcome).model_dump(mode="json")
    if body["stage_timings_ms"] is None:
        del body["stage_timings_ms"]
    return JSONResponse(content=body, status_code=200)


@router.post(
    "/explain",
    response_model=ExplainResponse,
    responses={
        400: {
            "model": CodedErrorDetail,
            "description": f"`scope_filter` is syntactically invalid (code `{INVALID_SCOPE_FILTER_CODE}`)",
        },
        404: {"model": ErrorDetail, "description": "Collection not found, or no collection to route to"},
        422: route_422_response(),
        500: {"model": ErrorDetail, "description": _EXPLAIN_500_DESCRIPTION},
        503: {"model": ErrorDetail},
        504: {"model": ErrorDetail, "description": "Multi-collection fan-out timed out"},
    },
)
async def explain_endpoint(body: ExplainRequest, request: Request) -> ExplainResponse | JSONResponse | PlainTextResponse:
    """Return the per-stage retrieval/reranking trace for a query, plus the
    routing decision when no collection is pinned.

    503 is reserved for meta-lookup / router failures (mirrors A3's /search
    taxonomy); pipeline-stage failures (store / reranker) surface as 500 with a
    stage-specific detail. The query is never echoed in the response or telemetry.
    """
    caller = caller_identity(request)
    service = build_explain_service_from_state(request.app.state)
    command = ExplainCommand(
        query=body.query,
        collection=body.collection,
        collections=None if body.collections is None else tuple(body.collections),
        top_k=body.top_k,
        rerank=body.rerank,
        hyde=body.hyde,
        rag_fusion=body.rag_fusion,
        graph_mode=body.graph_mode,
        scope_filter=body.scope_filter,
    )
    try:
        outcome = await service.explain(command, caller)
    except ServiceError as error:
        return _error_response(error)
    return _render_outcome(outcome)
