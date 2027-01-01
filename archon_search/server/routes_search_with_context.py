"""POST /search-with-context endpoint — an adapter over ``SearchService.search_with_context``."""
from __future__ import annotations

from itertools import chain
from typing import TYPE_CHECKING, assert_never, cast

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from archon_search.constants import DEFAULT_CONTEXT_WINDOW, TOP_K_MIN
from archon_search.filters import SearchFilters
from archon_search.server.authz import caller_identity
from archon_search.server.schemas import (
    CodedErrorDetail,
    ContextChunkSchema,
    ErrorDetail,
    SearchResultSchema,
    blank_unrequested_metadata,
    route_422_response,
)
from archon_search.services.container import build_search_service_from_state
from archon_search.services.search_command import (
    SearchWithContextCommand,
    normalize_collection,
    normalize_query,
)
from archon_search.services.search_service import SearchWithContextOutcome
from archon_search.services.service_error import (
    INVALID_SCOPE_FILTER_CODE,
    ServiceError,
    ServiceErrorKind,
)

if TYPE_CHECKING:
    from collections.abc import Callable


# REST wire text of a search that overran its budget (the 504 body), and of Starlette's plain-text 500.
_SEARCH_TIMED_OUT_DETAIL = "Search timed out"
_PLAIN_500_BODY = "Internal Server Error"

router = APIRouter()


def _call_normaliser[**P, R](rule: Callable[P, R], *args: P.args, **kwargs: P.kwargs) -> R:
    """Run one service normaliser rule as transport parsing: its ``ServiceError`` becomes the framework's 422 ``ValueError``."""
    try:
        return rule(*args, **kwargs)
    except ServiceError as error:
        raise ValueError(error.detail) from error


class SearchWithContextRequest(BaseModel):
    # Unknown top-level keys (a stale ``graph_mode`` or ``collections``) are refused with the framework's 422.
    model_config = ConfigDict(extra="forbid")

    collection: str
    query: str
    # No schema bounds: the service owns the range (the configured ``context_window_max``), a negative value included.
    context_window: int = DEFAULT_CONTEXT_WINDOW
    top_k: int | None = Field(default=None, ge=TOP_K_MIN)
    filters: SearchFilters | None = None
    hyde: bool = False
    rag_fusion: bool = False
    scope_filter: str | None = None
    acl_context: bool = False
    # Response-shaping flag; OR-ed with filters.include_metadata once, by the command.
    include_metadata: bool = False

    @field_validator("collection")
    @classmethod
    def collection_nonempty(cls, v: str) -> str:
        # ``normalize_collection`` returns None only for None, which the required ``str`` field never carries.
        return cast("str", _call_normaliser(normalize_collection, v))

    @field_validator("query")
    @classmethod
    def query_nonempty(cls, v: str) -> str:
        return _call_normaliser(normalize_query, v)


class SearchWithContextItem(BaseModel):
    result: SearchResultSchema
    context_before: list[ContextChunkSchema]
    context_after: list[ContextChunkSchema]


class SearchWithContextResponse(BaseModel):
    results: list[SearchWithContextItem]
    acl_filtered: bool
    embedding_model: str = ""
    hyde_applied: bool = False
    rag_fusion_applied: bool = False
    rag_fusion_queries_used: int = 0
    rag_fusion_attempted: bool = False
    expansion_used: bool = False
    expansion_warning: str | None = None
    applied_filters: SearchFilters | None = None


def _error_response(error: ServiceError) -> JSONResponse | PlainTextResponse:
    """The one error table of the route: a :class:`ServiceError` kind to its REST body and status.

    The service has already logged the failure with its exception and recorded its telemetry; the wire body carries only
    the error's fixed, sanitized detail.  An unexpected failure is Starlette's plain ``500`` (never exception text).
    """
    kind = error.kind
    match kind:
        case (
            ServiceErrorKind.VALIDATION
            | ServiceErrorKind.INVALID_GRAPH_MODE
            | ServiceErrorKind.GRAPH_DISABLED
            | ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE
        ):
            return JSONResponse({"detail": error.detail}, status_code=422)
        case ServiceErrorKind.INVALID_SCOPE_FILTER:
            return JSONResponse({"detail": {"code": error.code, "message": error.detail}}, status_code=400)
        case ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT:
            return JSONResponse({"detail": {"code": error.code, "message": error.detail}}, status_code=422)
        case ServiceErrorKind.NOT_FOUND:
            return JSONResponse({"detail": error.detail}, status_code=404)
        case ServiceErrorKind.METADATA_STORE_ERROR | ServiceErrorKind.EMBEDDER_NOT_READY:
            retry_after = error.retry_after_seconds
            return JSONResponse(
                {"detail": error.detail, "code": error.code},
                status_code=503,
                headers=None if retry_after is None else {"Retry-After": str(retry_after)},
            )
        case ServiceErrorKind.STORE_BUSY:
            return JSONResponse({"detail": error.detail, "code": error.code}, status_code=503)
        case ServiceErrorKind.TIMEOUT:
            return JSONResponse({"detail": _SEARCH_TIMED_OUT_DETAIL}, status_code=504)
        case ServiceErrorKind.HYDE_FAILED:
            return JSONResponse({"detail": error.detail}, status_code=500)
        case ServiceErrorKind.INTERNAL:
            return PlainTextResponse(_PLAIN_500_BODY, status_code=500)
        case (
            ServiceErrorKind.EXPLAIN_FAILED
            | ServiceErrorKind.EXPLAIN_STAGE_FAILED
            | ServiceErrorKind.EMBEDDER_LOAD_FAILED
            | ServiceErrorKind.ROUTING_UNAVAILABLE
            | ServiceErrorKind.GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED
            | ServiceErrorKind.NO_COLLECTIONS_AVAILABLE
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
            # Only ``/explain``, ``/route``, the jobs, keys, documents, collections, collection registry and ingest services raise these; the row exists so the table stays exhaustive (``assert_never``).
            return JSONResponse({"detail": error.detail}, status_code=500)
        case _:
            assert_never(kind)


def _render_outcome(outcome: SearchWithContextOutcome) -> SearchWithContextResponse:
    """Render the service outcome as the REST response; ``metadata`` is blanked on hits and neighbours unless the ORed flag is set."""
    items = [
        SearchWithContextItem(
            result=SearchResultSchema.from_hit(hit),
            context_before=[ContextChunkSchema.from_result(chunk) for chunk in hit.context_before],
            context_after=[ContextChunkSchema.from_result(chunk) for chunk in hit.context_after],
        )
        for hit in outcome.results
    ]
    blank_unrequested_metadata(
        chain.from_iterable((item.result, *item.context_before, *item.context_after) for item in items),
        outcome.include_metadata,
    )
    return SearchWithContextResponse(
        results=items,
        acl_filtered=outcome.acl_filtered,
        embedding_model=outcome.embedding_model,
        hyde_applied=outcome.hyde_applied,
        rag_fusion_applied=outcome.rag_fusion_applied,
        rag_fusion_queries_used=outcome.rag_fusion_queries_used,
        rag_fusion_attempted=outcome.rag_fusion_attempted,
        expansion_used=outcome.expansion_used,
        expansion_warning=outcome.expansion_warning,
        applied_filters=outcome.applied_filters,
    )


@router.post(
    "/search-with-context",
    response_model=SearchWithContextResponse,
    responses={
        400: {
            "model": CodedErrorDetail,
            "description": f"`scope_filter` is syntactically invalid (code `{INVALID_SCOPE_FILTER_CODE}`)",
        },
        404: {"model": ErrorDetail, "description": "Collection not found"},
        422: route_422_response(),
        500: {
            "model": ErrorDetail,
            "description": "HyDE generation failure (JSON detail); a pipeline failure is a plain-text 500",
        },
        503: {"model": ErrorDetail},
        504: {"model": ErrorDetail, "description": _SEARCH_TIMED_OUT_DETAIL},
    },
)
async def search_with_context(
    body: SearchWithContextRequest, request: Request
) -> SearchWithContextResponse | JSONResponse | PlainTextResponse:
    # A comment, not a docstring: FastAPI publishes a docstring as the operation description (OpenAPI snapshot).
    caller = caller_identity(request)
    service = build_search_service_from_state(request.app.state)
    command = SearchWithContextCommand(
        query=body.query,
        collection=body.collection,
        top_k=body.top_k,
        context_window=body.context_window,
        filters=body.filters,
        include_metadata=body.include_metadata,
        hyde=body.hyde,
        rag_fusion=body.rag_fusion,
        scope_filter=body.scope_filter,
        acl_context=body.acl_context,
    )
    try:
        outcome = await service.search_with_context(command, caller)
    except ServiceError as error:
        return _error_response(error)
    return _render_outcome(outcome)
