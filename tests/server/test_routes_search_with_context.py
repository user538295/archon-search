"""REST ``POST /search-with-context`` (BE-8): a thin adapter over ``SearchService.search_with_context``.

The module's router is mounted on its own FastAPI app (the app wiring is a later task); a stub service stands in
for the use case, except where the service's own range rules are the point (a real service over a mock pipeline).
"""
from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from archon_search._types import ChunkRecord, SearchResult
from archon_search.config import SearchConfig
from archon_search.constants import DEFAULT_CONTEXT_WINDOW
from archon_search.embedder_cache import (
    EMBEDDER_NOT_READY_CODE,
    EMBEDDER_NOT_READY_DETAIL,
)
from archon_search.filters import SearchFilters
from archon_search.pipeline import (
    METADATA_STORE_UNAVAILABLE_CODE,
    METADATA_STORE_UNAVAILABLE_DETAIL,
)
from archon_search.server import routes_search_with_context
from archon_search.services.authz import AuthIdentity
from archon_search.services.search_command import SearchWithContextCommand
from archon_search.services.search_service import (
    SearchService,
    SearchWithContextHit,
    SearchWithContextOutcome,
)
from archon_search.services.service_error import (
    COLLECTION_NOT_FOUND_DETAIL,
    INVALID_SCOPE_FILTER_CODE,
    RETRY_AFTER_SECONDS,
    ROUTING_UNAVAILABLE_DETAIL,
    SEARCH_FAILED_DETAIL,
    ServiceError,
    ServiceErrorKind,
    context_window_exceeded_detail,
    top_k_exceeded_detail,
)

_NAMESPACE = "tenant-a"
_FACTORY = "archon_search.server.routes_search_with_context.build_search_service_from_state"
_PATH = "/search-with-context"
_BODY = {"collection": "col", "query": "q"}
_PLAIN_500_BODY = "Internal Server Error"
_TIMEOUT_DETAIL = "Search timed out"


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(routes_search_with_context.router)

    @app.middleware("http")
    async def _stamp_identity(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.namespace = _NAMESPACE
        return await call_next(request)

    return app


def _client() -> TestClient:
    return TestClient(_app(), raise_server_exceptions=False)


def _chunk(index: int, metadata: dict[str, str] | None = None) -> ChunkRecord:
    return ChunkRecord(
        doc_id="d" * 64,
        chunk_id=f"{'d' * 64}-{index:06d}",
        text=f"chunk {index}",
        vector=[],
        source_path="/p.md",
        indexed_at="2026-01-01T00:00:00Z",
        metadata=metadata or {"k": "v"},
    )


def _hit(before: tuple[ChunkRecord, ...] = (), after: tuple[ChunkRecord, ...] = ()) -> SearchWithContextHit:
    result = SearchResult(
        doc_id="d" * 64, chunk_id="d" * 64 + "-000005", text="hit", score=0.5, source_path="/p.md", metadata={"k": "v"}
    )
    return SearchWithContextHit(result=result, acl_gate=None, context_before=before, context_after=after)


def _outcome(*hits: SearchWithContextHit, include_metadata: bool = False, **overrides: object) -> SearchWithContextOutcome:
    fields: dict[str, object] = {
        "results": tuple(hits),
        "acl_filtered": False,
        "embedding_model": "model-x",
        "hyde_applied": False,
        "rag_fusion_applied": False,
        "rag_fusion_queries_used": 0,
        "rag_fusion_attempted": False,
        "expansion_used": False,
        "expansion_warning": None,
        "applied_filters": None,
        "include_metadata": include_metadata,
    }
    fields.update(overrides)
    return SearchWithContextOutcome(**fields)  # type: ignore[arg-type]


@pytest.fixture
def stub_service() -> Iterator[MagicMock]:
    service = MagicMock()
    service.search_with_context = AsyncMock(return_value=_outcome())
    with patch(_FACTORY, return_value=service):
        yield service


def _errors(body: dict) -> list[tuple[tuple[str | int, ...], str, str]]:
    response = _client().post(_PATH, json=body)
    assert response.status_code == 422
    return [(tuple(item["loc"]), item["msg"], item["type"]) for item in response.json()["detail"]]


def test_swc_request_model_rejects_unknown_keys_including_graph_mode_collections_and_a_nested_filters_key(
    stub_service: MagicMock,
) -> None:
    """S31: ``extra="forbid"`` at the top level (and the nested filters); a request without the stray key is accepted."""
    assert _client().post(_PATH, json=_BODY).status_code == 200

    for stray in ({"graph_mode": "naive"}, {"graph_mode": None}, {"collections": ["a"]}, {"bogus": 1}):
        assert _errors({**_BODY, **stray}) == [(("body", next(iter(stray))), "Extra inputs are not permitted", "extra_forbidden")]
    assert _errors({**_BODY, "filters": {"bogus": 1}}) == [
        (("body", "filters", "bogus"), "Extra inputs are not permitted", "extra_forbidden")
    ]


def test_swc_blank_or_missing_collection_and_blank_query_give_the_framework_422_list(stub_service: MagicMock) -> None:
    """S14: the request model's validators, as in ``POST /search``; a missing collection is ``Field required``."""
    assert _errors({"collection": " ", "query": "q"}) == [
        (("body", "collection"), "Value error, collection must not be empty", "value_error")
    ]
    assert _errors({"query": "q"}) == [(("body", "collection"), "Field required", "missing")]
    assert _errors({"collection": "col", "query": "  "}) == [
        (("body", "query"), "Value error, query must not be empty", "value_error")
    ]
    stub_service.search_with_context.assert_not_awaited()


@pytest.mark.parametrize("window", [11, -1, -100])
def test_swc_window_out_of_range_even_negative_is_422_with_the_detail_text(window: int) -> None:
    """S6: the schema has no minimum, so the real service owns the range and the route answers ``{"detail": text}``."""
    config = SearchConfig()
    service = SearchService(MagicMock(), config)

    with patch(_FACTORY, return_value=service):
        response = _client().post(_PATH, json={**_BODY, "context_window": window})

    assert response.status_code == 422
    assert response.json() == {"detail": context_window_exceeded_detail(window, config.context_window_max)}


def test_swc_top_k_below_one_is_the_framework_list_and_above_the_maximum_is_the_service_text() -> None:
    """S13: ``ge=1`` in the schema (framework list); the maximum is the operator's, so the service words it."""
    config = SearchConfig()
    assert _errors({**_BODY, "top_k": 0})[0][0] == ("body", "top_k")

    with patch(_FACTORY, return_value=SearchService(MagicMock(), config)):
        response = _client().post(_PATH, json={**_BODY, "top_k": config.top_k_max + 1})

    assert response.status_code == 422
    assert response.json() == {"detail": top_k_exceeded_detail(config.top_k_max + 1, config.top_k_max)}


_DETAIL_FOR_KIND = {
    ServiceErrorKind.VALIDATION: "validation text",
    ServiceErrorKind.INVALID_SCOPE_FILTER: "scope syntax text",
    ServiceErrorKind.EXPLAIN_STAGE_FAILED: "stage error: RuntimeError",
    ServiceErrorKind.INVALID_GRAPH_MODE: "graph mode text",
    ServiceErrorKind.GRAPH_DISABLED: "graph disabled text",
    ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE: "scope filter text",
    ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT: "communities text",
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

_ERROR_TABLE = [
    (ServiceErrorKind.VALIDATION, 422, {"detail": "validation text"}, None),
    (
        ServiceErrorKind.INVALID_SCOPE_FILTER,
        400,
        {"detail": {"code": INVALID_SCOPE_FILTER_CODE, "message": "scope syntax text"}},
        None,
    ),
    # The graph-mode kinds are never raised here (the command has no ``graph_mode``); the rows complete the every-kind check.
    (ServiceErrorKind.INVALID_GRAPH_MODE, 422, {"detail": "graph mode text"}, None),
    (ServiceErrorKind.GRAPH_DISABLED, 422, {"detail": "graph disabled text"}, None),
    (ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE, 422, {"detail": "scope filter text"}, None),
    (
        ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT,
        422,
        {"detail": {"code": "graph_communities_not_built", "message": "communities text"}},
        None,
    ),
    (ServiceErrorKind.NOT_FOUND, 404, {"detail": COLLECTION_NOT_FOUND_DETAIL}, None),
    (
        ServiceErrorKind.METADATA_STORE_ERROR,
        503,
        {"detail": METADATA_STORE_UNAVAILABLE_DETAIL, "code": METADATA_STORE_UNAVAILABLE_CODE},
        None,
    ),
    (
        ServiceErrorKind.EMBEDDER_NOT_READY,
        503,
        {"detail": EMBEDDER_NOT_READY_DETAIL, "code": EMBEDDER_NOT_READY_CODE},
        str(RETRY_AFTER_SECONDS),
    ),
    (ServiceErrorKind.TIMEOUT, 504, {"detail": _TIMEOUT_DETAIL}, None),
    (ServiceErrorKind.HYDE_FAILED, 500, {"detail": SEARCH_FAILED_DETAIL}, None),
    (ServiceErrorKind.INTERNAL, 500, "plain", None),
    # Q28: rows for ``assert_never`` only; this route cannot raise the explain-only, route-only or jobs-only kinds (JSON 500, fixed detail).
    (ServiceErrorKind.EXPLAIN_FAILED, 500, {"detail": "explain failed"}, None),
    (ServiceErrorKind.EXPLAIN_STAGE_FAILED, 500, {"detail": "stage error: RuntimeError"}, None),
    (ServiceErrorKind.EMBEDDER_LOAD_FAILED, 500, {"detail": "explain failed"}, None),
    (ServiceErrorKind.ROUTING_UNAVAILABLE, 500, {"detail": ROUTING_UNAVAILABLE_DETAIL}, None),
    (
        ServiceErrorKind.GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED,
        500,
        {"detail": "graph_mode is not supported with multi-collection fanout; use a single collection"},
        None,
    ),
    (ServiceErrorKind.NO_COLLECTIONS_AVAILABLE, 500, {"detail": "no collections available"}, None),
    (ServiceErrorKind.ROUTING_TIMED_OUT, 500, {"detail": "routing timed out"}, None),
    (ServiceErrorKind.ROUTE_FAILED, 500, {"detail": "route failed"}, None),
    (
        ServiceErrorKind.STORE_BUSY,
        503,
        {"detail": "collection is busy with another write; retry later", "code": "store_busy"},
        None,
    ),
    (
        ServiceErrorKind.REINDEX_IN_PROGRESS,
        500,
        {"detail": "reindex in progress; wait for job to complete before changing embedding model"},
        None,
    ),
    (ServiceErrorKind.JOB_NOT_FOUND, 500, {"detail": "Job not found"}, None),
    (
        ServiceErrorKind.JOB_NOT_RESUMABLE,
        500,
        {"detail": "only export, import, and migration jobs support resume"},
        None,
    ),
    (ServiceErrorKind.JOB_NOT_FAILED, 500, {"detail": "job is QUEUED; only a FAILED job can be resumed"}, None),
    (ServiceErrorKind.JOB_SOURCE_NOT_FOUND, 500, {"detail": "source archive not found; cannot resume"}, None),
    (ServiceErrorKind.JOB_NOT_CANCELLABLE, 500, {"detail": "a sync cannot be cancelled"}, None),
    (ServiceErrorKind.JOB_STORE_WRITE_FAILED, 500, {"detail": "internal error"}, None),
    (ServiceErrorKind.KEY_FORBIDDEN, 500, {"detail": "admin key required"}, None),
    (ServiceErrorKind.KEY_NOT_FOUND, 500, {"detail": "Key not found: 'abc'"}, None),
    (ServiceErrorKind.KEY_CONFLICT, 500, {"detail": "rotation conflicts with the environment key"}, None),
    (
        ServiceErrorKind.KEY_STORE_UNREADABLE,
        500,
        {"detail": "keys.json could not be read; no key changes were made; see the server log for details"},
        None,
    ),
    (ServiceErrorKind.KEY_OPERATION_FAILED, 500, {"detail": "key creation failed; see the server log for details"}, None),
    (ServiceErrorKind.ADMIN_REQUIRED, 500, {"detail": "this operation requires an admin API key"}, None),
    (ServiceErrorKind.COLLECTION_CONFLICT, 500, {"detail": "collection conflict text"}, None),
    (ServiceErrorKind.COLLECTION_IN_USE, 500, {"detail": "collection in use text"}, None),
    (
        ServiceErrorKind.CONFIG_PERSIST_FAILED,
        500,
        {"detail": "could not save the collection change to the config file; see the server log for details"},
        None,
    ),
    (
        ServiceErrorKind.COLLECTION_DROP_FAILED,
        500,
        {"detail": "could not remove the collection from the store; see the server log for details"},
        None,
    ),
    (ServiceErrorKind.INGEST_BUSY, 500, {"detail": "too many ingest jobs are running; retry later"}, None),
    (ServiceErrorKind.PATH_UNSAFE, 500, {"detail": "path is unsafe text"}, None),
    (ServiceErrorKind.ADD_FAILED, 500, {"detail": "internal error"}, None),
    (ServiceErrorKind.INVALID_PARAMETER, 500, {"detail": "invalid parameter text"}, None),
    (ServiceErrorKind.FILE_TOO_LARGE, 500, {"detail": "file too large text"}, None),
    (ServiceErrorKind.PATH_NOT_FOUND, 500, {"detail": "path not found text"}, None),
    (ServiceErrorKind.COLLECTION_UNAVAILABLE, 500, {"detail": "collection name is not available to this namespace"}, None),
]


def test_search_with_context_error_table_covers_every_service_error_kind() -> None:
    assert {row[0] for row in _ERROR_TABLE} == set(ServiceErrorKind)


@pytest.mark.parametrize(
    ("kind", "status", "body", "retry_after"), _ERROR_TABLE, ids=[row[0].value for row in _ERROR_TABLE]
)
def test_swc_each_service_error_kind_renders_its_status_and_body(
    stub_service: MagicMock, kind: ServiceErrorKind, status: int, body: object, retry_after: str | None
) -> None:
    """S29: coded 400, 404, 422, plain 500, 503 with and without ``Retry-After``, 504; no exception text on the wire."""
    stub_service.search_with_context = AsyncMock(side_effect=ServiceError(kind, _DETAIL_FOR_KIND.get(kind)))
    # no exception text may reach the wire
    stub_service.search_with_context.side_effect.__cause__ = RuntimeError("secret-text")

    response = _client().post(_PATH, json=_BODY)

    assert response.status_code == status
    if body == "plain":
        assert response.text == _PLAIN_500_BODY
        assert response.headers["content-type"].startswith("text/plain")
    else:
        assert response.json() == body
    assert "secret-text" not in response.text
    assert response.headers.get("retry-after") == retry_after


@pytest.mark.parametrize(
    ("outcome_flag", "expected"), [(False, {}), (True, {"k": "v"})], ids=["blanked", "kept"]
)
def test_swc_include_metadata_blanks_metadata_on_hits_and_on_neighbours(
    stub_service: MagicMock, outcome_flag: bool, expected: dict[str, str]
) -> None:
    """S12: the route reads the outcome's once-ORed flag, never the request flags (they differ here on purpose)."""
    hit = _hit(before=(_chunk(4),), after=(_chunk(6),))
    stub_service.search_with_context = AsyncMock(return_value=_outcome(hit, include_metadata=outcome_flag))
    flags = {"include_metadata": not outcome_flag, "filters": {"include_metadata": not outcome_flag}}

    item = _client().post(_PATH, json={**_BODY, **flags}).json()["results"][0]

    assert item["result"]["metadata"] == expected
    assert item["context_before"][0]["metadata"] == expected
    assert item["context_after"][0]["metadata"] == expected


def test_swc_hands_the_service_the_command_and_the_resolved_caller_and_renders_the_derived_fields(
    stub_service: MagicMock,
) -> None:
    filters = SearchFilters(file_type="md")
    stub_service.search_with_context = AsyncMock(
        return_value=_outcome(
            _hit(before=(_chunk(4),), after=(_chunk(6),)),
            acl_filtered=True,
            embedding_model="m-1",
            hyde_applied=True,
            rag_fusion_applied=True,
            rag_fusion_queries_used=3,
            rag_fusion_attempted=True,
            expansion_used=True,
            expansion_warning="warned",
            applied_filters=filters,
        )
    )
    body = {
        **_BODY,
        "top_k": 7,
        "context_window": 2,
        "filters": {"file_type": "md"},
        "hyde": True,
        "rag_fusion": True,
        "scope_filter": "a=b",
        "acl_context": True,
        "include_metadata": True,
    }

    data = _client().post(_PATH, json=body).json()

    command, caller = stub_service.search_with_context.await_args.args
    assert caller == AuthIdentity(namespace=_NAMESPACE, admin=False)
    assert command == SearchWithContextCommand(
        query="q",
        collection="col",
        top_k=7,
        context_window=2,
        filters=filters,
        include_metadata=True,
        hyde=True,
        rag_fusion=True,
        scope_filter="a=b",
        acl_context=True,
    )
    assert {k: v for k, v in data.items() if k != "results"} == {
        "acl_filtered": True,
        "embedding_model": "m-1",
        "hyde_applied": True,
        "rag_fusion_applied": True,
        "rag_fusion_queries_used": 3,
        "rag_fusion_attempted": True,
        "expansion_used": True,
        "expansion_warning": "warned",
        "applied_filters": filters.model_dump(mode="json"),
    }
    assert [chunk["chunk_id"] for chunk in data["results"][0]["context_before"]] == ["d" * 64 + "-000004"]
    assert [chunk["chunk_id"] for chunk in data["results"][0]["context_after"]] == ["d" * 64 + "-000006"]


def test_swc_omitted_window_reaches_the_service_as_the_default(stub_service: MagicMock) -> None:
    assert _client().post(_PATH, json=_BODY).status_code == 200

    assert stub_service.search_with_context.await_args.args[0].context_window == DEFAULT_CONTEXT_WINDOW


def test_swc_without_an_identity_is_401_before_the_service() -> None:
    app = FastAPI()
    app.include_router(routes_search_with_context.router)
    with patch(_FACTORY) as factory:
        response = TestClient(app, raise_server_exceptions=False).post(_PATH, json=_BODY)

    assert response.status_code == 401
    factory.assert_not_called()
