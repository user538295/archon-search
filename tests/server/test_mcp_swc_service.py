"""The MCP ``search_with_context`` tool as an adapter over ``SearchService.search_with_context`` (BE-11): the
required-collection rule, the identity gate before the service is built, the one MCP error table, the published
description and schema, and the same hits and neighbours as REST."""
from __future__ import annotations

import asyncio
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import archon_search.services.search_service as search_service_mod
from archon_search._types import ChunkRecord, SearchResult
from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.constants import DEFAULT_CONTEXT_WINDOW
from archon_search.embedder_cache import (
    EMBEDDER_NOT_READY_CODE,
    EMBEDDER_NOT_READY_DETAIL,
    EmbedderNotReadyError,
)
from archon_search.pipeline import (
    METADATA_STORE_UNAVAILABLE_CODE,
    METADATA_STORE_UNAVAILABLE_DETAIL,
    SearchPipelineResult,
    SearchWithContextResult,
)
from archon_search.server import mcp as mcp_module
from archon_search.server.routes_search_with_context import _render_outcome
from archon_search.services.authz import AuthIdentity
from archon_search.services.container import build_search_service
from archon_search.services.search_command import SearchWithContextCommand
from archon_search.services.service_error import (
    INVALID_SCOPE_FILTER_CODE,
    INVALID_SEARCH_FILTERS_DETAIL,
    top_k_exceeded_detail,
)
from tests._fastmcp_stub import StubFastMCP, stubbed_fastmcp

_COLLECTION = "col"
_CALLER = AuthIdentity(namespace="default", admin=True)
_TINY_BOUND_SECONDS = 0.05
_CALL_GUARD_SECONDS = 5
_TOP_K_BELOW_MIN_TEXT = "top_k must be at least 1"
_SEARCH_FAILED = {"error": "search failed", "code": "internal_error"}
_NOT_FOUND = {"error": "collection not found", "code": "not_found"}
_TIMED_OUT = {"error": "search timed out", "code": "timeout"}
_DOC = "d" * 64
_HIT_COUNT = 3


def _neighbour(index: int, metadata: dict[str, str] | None = None) -> ChunkRecord:
    return ChunkRecord(
        doc_id=_DOC,
        chunk_id=f"{_DOC}-{index:06d}",
        text=f"neighbour {index}",
        vector=[0.1, 0.2],
        source_path="/p.md",
        indexed_at="2026-01-01T00:00:00Z",
        metadata=metadata if metadata is not None else {"n": "v"},
        acl=["group:eng"],
    )


def _hit(index: int = 5, *, text: str = "hit") -> SearchResult:
    return SearchResult(
        doc_id=_DOC,
        chunk_id=f"{_DOC}-{index:06d}",
        text=text,
        score=0.5,
        source_path="/p.md",
        file_type="md",
        metadata={"k": "v"},
        acl=["group:eng"],
        acl_source="frontmatter",
        collection=_COLLECTION,
    )


def _item(index: int = 5, *, text: str = "hit") -> dict[str, Any]:
    return {
        "result": _hit(index, text=text),
        "context_before": [_neighbour(index - 1)],
        "context_after": [_neighbour(index + 1)],
    }


def _swc_result(*items: dict[str, Any], acl_filtered: bool = False) -> SearchWithContextResult:
    return SearchWithContextResult(
        results=list(items), pipeline_result=SearchPipelineResult(results=[], acl_filtered=acl_filtered)
    )


def _pipeline(*items: dict[str, Any]) -> Any:
    pipeline = MagicMock()
    pipeline.get_collection_meta = AsyncMock(return_value=MagicMock())
    pipeline.search_with_context = AsyncMock(return_value=_swc_result(*items))
    pipeline.search = AsyncMock(return_value=SearchPipelineResult(results=[], acl_filtered=False))
    pipeline.warmup_models = AsyncMock(return_value=True)
    return pipeline


def _app(pipeline: Any, *, config: SearchConfig | None = None, **kwargs: Any) -> StubFastMCP:
    with stubbed_fastmcp():
        return mcp_module.create_app(
            pipeline, "configured-default", config=config if config is not None else SearchConfig(), **kwargs
        )


async def _never_finishes(*_args: Any, **_kwargs: Any) -> Any:
    await asyncio.Event().wait()
    raise AssertionError("unreachable")


async def _published_tool(name: str) -> Any:
    """The real (unstubbed) app's published tool, so the listing reflects FastMCP's own schema and description."""
    app = mcp_module.create_app(_pipeline(), "default", writer=None)
    return {tool.name: tool for tool in await app.list_tools()}[name]


# --- collection is required ----------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("collection", [None, "   "], ids=["missing", "blank"])
async def test_swc_tool_without_collection_is_validation_error_with_the_plain_text_and_no_default_collection_fallback(
    collection: str | None,
) -> None:
    pipeline = _pipeline()

    result = await _app(pipeline).tools["search_with_context"](query="q", collection=collection)

    assert result == {"error": "collection must not be empty", "code": "validation_error"}
    pipeline.get_collection_meta.assert_not_called()
    pipeline.search_with_context.assert_not_called()


# --- identity and configuration -----------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.usefixtures("real_mcp_auth_context")
@pytest.mark.parametrize("with_config", [False, True], ids=["no_config", "with_config"])
async def test_swc_tool_without_a_resolvable_identity_is_refused_before_the_service_is_built(with_config: bool) -> None:
    from fastmcp.exceptions import ToolError

    pipeline = _pipeline()
    writer = MagicMock()
    config = SearchConfig() if with_config else None
    with stubbed_fastmcp():
        app = mcp_module.create_app(pipeline, "configured-default", config=config, writer=writer)

    with (
        patch.object(mcp_module, "build_search_service") as build,
        pytest.raises(ToolError, match=mcp_module.NO_AUTH_CONTEXT_DETAIL),
    ):
        await app.tools["search_with_context"](query="")  # invalid on every other count: no validation ran first

    build.assert_not_called()
    pipeline.get_collection_meta.assert_not_called()
    writer.enqueue.assert_not_called()


@pytest.mark.asyncio
async def test_swc_tool_without_config_answers_search_failed_internal_error_and_makes_no_pipeline_call(
    caplog: pytest.LogCaptureFixture,
) -> None:
    pipeline = _pipeline()
    with stubbed_fastmcp():
        app = mcp_module.create_app(pipeline, "configured-default")

    with caplog.at_level(logging.ERROR, logger=mcp_module.logger.name):
        result = await app.tools["search_with_context"](query="q", collection=_COLLECTION)

    assert result == _SEARCH_FAILED
    events = [r for r in caplog.records if getattr(r, "event_type", None) == "search_service_unavailable"]
    assert len(events) == 1
    assert events[0].levelno == logging.ERROR
    pipeline.get_collection_meta.assert_not_called()
    pipeline.search_with_context.assert_not_called()


@pytest.mark.asyncio
async def test_swc_and_search_share_one_lazily_built_service() -> None:
    pipeline = _pipeline()
    app = _app(pipeline)

    with patch.object(mcp_module, "build_search_service", wraps=mcp_module.build_search_service) as build:
        await app.tools["search"](query="q", collection=_COLLECTION)
        await app.tools["search_with_context"](query="q", collection=_COLLECTION)
        await app.tools["search_with_context"](query="q", collection=_COLLECTION)

    build.assert_called_once()


# --- the published listing ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_published_description_says_collection_is_required_and_points_to_search_for_graph_retrieval() -> None:
    description = (await _published_tool("search_with_context")).description or ""

    assert "``collection`` is required" in description
    assert "graph retrieval" in description
    assert "``search`` tool" in description
    assert "not supported" not in description


@pytest.mark.asyncio
async def test_published_schema_has_no_graph_mode_and_no_collections() -> None:
    schema = (await _published_tool("search_with_context")).to_mcp_tool().input_schema

    properties = set(schema["properties"])
    assert {"collection", "top_k", "acl_context", "context_window"} <= properties
    assert "graph_mode" not in properties
    assert "collections" not in properties
    assert "collection" not in schema.get("required", [])


# --- the one error table -------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_swc_mcp_service_error_kinds_map_through_one_table(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_service_mod, "_SEARCH_TIMEOUT_SECONDS", _TINY_BOUND_SECONDS)
    call = {"query": "q", "collection": _COLLECTION}

    missing = _pipeline()
    missing.get_collection_meta = AsyncMock(return_value=None)
    store_down = _pipeline()
    store_down.get_collection_meta = AsyncMock(side_effect=RuntimeError("lance error at /var/data/store"))
    slow = _pipeline()
    slow.search_with_context = AsyncMock(side_effect=_never_finishes)
    broken = _pipeline()
    broken.search_with_context = AsyncMock(side_effect=RuntimeError("boom at /var/data"))
    cache = MagicMock()
    cache.get_or_load = AsyncMock(side_effect=EmbedderNotReadyError("wedged"))
    cold = _pipeline()
    cold.get_collection_meta = AsyncMock(return_value=CollectionMeta(name=_COLLECTION, namespace="default"))

    answers = {
        "not_found": await _app(missing).tools["search_with_context"](**call),
        "metadata_store_error": await _app(store_down).tools["search_with_context"](**call),
        "timeout": await asyncio.wait_for(
            _app(slow).tools["search_with_context"](**call), timeout=_CALL_GUARD_SECONDS
        ),
        "embedder_not_ready": await _app(cold, embedder_cache=cache).tools["search_with_context"](**call),
        "invalid_scope_filter": await _app(_pipeline()).tools["search_with_context"](**call, scope_filter="*bad"),
        "internal_error": await _app(broken).tools["search_with_context"](**call),
    }

    assert answers["not_found"] == _NOT_FOUND
    assert answers["metadata_store_error"] == {
        "error": METADATA_STORE_UNAVAILABLE_DETAIL,
        "code": METADATA_STORE_UNAVAILABLE_CODE,
    }
    assert answers["timeout"] == _TIMED_OUT
    assert answers["embedder_not_ready"] == {"error": EMBEDDER_NOT_READY_DETAIL, "code": EMBEDDER_NOT_READY_CODE}
    assert answers["invalid_scope_filter"]["code"] == INVALID_SCOPE_FILTER_CODE
    assert answers["internal_error"] == _SEARCH_FAILED
    slow.search_with_context.assert_awaited_once()
    broken.search_with_context.assert_awaited_once()
    for answer in answers.values():
        assert set(answer) == {"error", "code"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_filters",
    [{"indexed_after": "not-a-date"}, {"indexed_after": "2025-12-31", "indexed_before": "2025-01-01"}],
    ids=["bad-date", "inverted-range"],
)
async def test_swc_mcp_invalid_filters_give_the_same_validation_error_as_rest(bad_filters: dict[str, str]) -> None:
    pipeline = _pipeline()
    app = _app(pipeline)

    swc = await app.tools["search_with_context"](query="q", collection=_COLLECTION, **bad_filters)
    plain = await app.tools["search"](query="q", collection=_COLLECTION, **bad_filters)

    expected = {"error": INVALID_SEARCH_FILTERS_DETAIL, "code": "validation_error"}
    assert swc == expected
    assert plain == expected
    pipeline.search_with_context.assert_not_called()


# --- top_k, acl_context, include_metadata, the default window ------------------------------------------


@pytest.mark.asyncio
async def test_swc_mcp_top_k_bounds_acl_context_include_metadata_and_default_window() -> None:
    items = [_item(index=10 + 10 * n) for n in range(_HIT_COUNT)]
    pipeline = _pipeline(*items)
    config = SearchConfig()
    app = _app(pipeline, config=config)
    tool = app.tools["search_with_context"]

    plain = await tool(query="q", collection=_COLLECTION, top_k=_HIT_COUNT)
    gated = await tool(query="q", collection=_COLLECTION, acl_context=True)
    with_metadata = await tool(query="q", collection=_COLLECTION, include_metadata=True)
    above = await tool(query="q", collection=_COLLECTION, top_k=config.top_k_max + 1)
    below = await tool(query="q", collection=_COLLECTION, top_k=0)

    assert len(plain["results"]) == _HIT_COUNT
    assert pipeline.search_with_context.await_args_list[0].kwargs["top_k"] == _HIT_COUNT
    assert pipeline.search_with_context.await_args_list[0].args[2] == DEFAULT_CONTEXT_WINDOW
    assert all("acl_gate" in entry["result"] for entry in plain["results"])
    assert all(entry["result"]["acl_gate"] is None for entry in plain["results"])
    assert gated["results"][0]["result"]["acl_gate"]["allowed_principals"] == ["group:eng"]
    for entry in gated["results"]:
        assert "acl_gate" not in entry["context_before"][0]
        assert "acl_gate" not in entry["context_after"][0]
    for entry in plain["results"]:
        assert entry["result"]["metadata"] == {}
        assert entry["context_before"][0]["metadata"] == {}
        assert entry["context_after"][0]["metadata"] == {}
    assert with_metadata["results"][0]["result"]["metadata"] == {"k": "v"}
    assert with_metadata["results"][0]["context_before"][0]["metadata"] == {"n": "v"}
    assert above == {
        "error": top_k_exceeded_detail(config.top_k_max + 1, config.top_k_max),
        "code": "validation_error",
    }
    assert below == {"error": _TOP_K_BELOW_MIN_TEXT, "code": "validation_error"}


# --- the same answer as REST and namespace isolation ---------------------------------------------------


@pytest.mark.asyncio
async def test_swc_mcp_returns_the_same_hits_and_neighbours_as_rest_for_the_same_query() -> None:
    pipeline = _pipeline(_item(5), _item(9, text="other"))
    config = SearchConfig()
    app = _app(pipeline, config=config)

    mcp_answer = await app.tools["search_with_context"](query="q", collection=_COLLECTION)

    service = build_search_service(pipeline, config)
    outcome = await service.search_with_context(SearchWithContextCommand(query="q", collection=_COLLECTION), _CALLER)
    rest = _render_outcome(outcome).model_dump(mode="json")

    assert len(mcp_answer["results"]) == 2
    assert set(mcp_answer) == set(rest)
    for mcp_item, rest_item in zip(mcp_answer["results"], rest["results"], strict=True):
        assert mcp_item["context_before"] == rest_item["context_before"]
        assert mcp_item["context_after"] == rest_item["context_after"]
        assert {k: v for k, v in mcp_item["result"].items() if k != "acl_gate"} == {
            k: v for k, v in rest_item["result"].items() if k != "acl_gate"
        }
    for name in ("embedding_model", "acl_filtered", "hyde_applied", "expansion_used", "applied_filters"):
        assert mcp_answer[name] == rest[name], name


@pytest.mark.asyncio
async def test_swc_mcp_callers_in_two_namespaces_see_only_their_own_data(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    async def meta_of(name: str, *, namespace: str) -> CollectionMeta | None:
        return CollectionMeta(name=name, namespace=namespace) if namespace in {"tenant-a", "tenant-b"} else None

    async def swc_of(_query: str, _collection: str, _window: int, namespace: str, **_kwargs: Any) -> SearchWithContextResult:
        seen.append(namespace)
        return _swc_result(_item(text=f"data of {namespace}"))

    pipeline = _pipeline()
    pipeline.get_collection_meta = AsyncMock(side_effect=meta_of)
    pipeline.search_with_context = AsyncMock(side_effect=swc_of)
    app = _app(pipeline)

    answers = {}
    for namespace in ("tenant-a", "tenant-b"):
        monkeypatch.setattr(mcp_module, "_get_request_identity", lambda ns=namespace: AuthIdentity(namespace=ns, admin=False))
        answers[namespace] = await app.tools["search_with_context"](query="q", collection=_COLLECTION)

    assert seen == ["tenant-a", "tenant-b"]
    assert answers["tenant-a"]["results"][0]["result"]["text"] == "data of tenant-a"
    assert answers["tenant-b"]["results"][0]["result"]["text"] == "data of tenant-b"


@pytest.mark.asyncio
async def test_swc_mcp_forwards_every_filter_hyde_rag_fusion_and_scope_filter_to_the_pipeline() -> None:
    pipeline = _pipeline(_item())
    app = _app(pipeline)

    answer = await app.tools["search_with_context"](
        query="q",
        collection=_COLLECTION,
        context_window=2,
        file_type="md",
        source_path_prefix="/docs",
        source_path_glob="*.md",
        indexed_after="2025-01-01",
        indexed_before="2025-12-31",
        language="fr",
        rag_fusion=True,
        scope_filter="user:alice*",
    )

    call = pipeline.search_with_context.await_args
    assert call.args[:3] == ("q", _COLLECTION, 2)
    filters = call.kwargs["filters"]
    assert (filters.file_type, filters.source_path_prefix, filters.source_path_glob, filters.language) == (
        "md",
        "/docs",
        "*.md",
        "fr",
    )
    assert filters.indexed_after is not None
    assert filters.indexed_before is not None
    assert call.kwargs["rag_fusion"] is True
    assert call.kwargs["scope_filter"] == "user:alice*"
    assert answer["applied_filters"]["file_type"] == "md"
    assert answer["applied_filters"]["language"] == "fr"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("arguments", "answer"),
    [
        ({"query": "   ", "collection": _COLLECTION}, {"error": "query must not be empty", "code": "validation_error"}),
        ({"query": "q", "collection": "bad name!"}, _NOT_FOUND),
    ],
    ids=["blank-query", "invalid-collection-name"],
)
async def test_swc_mcp_blank_query_and_invalid_collection_name_never_reach_the_store(
    arguments: dict[str, str], answer: dict[str, str]
) -> None:
    pipeline = _pipeline()

    result = await _app(pipeline).tools["search_with_context"](**arguments)

    assert result == answer
    pipeline.get_collection_meta.assert_not_called()
    pipeline.search_with_context.assert_not_called()
