"""Unit tests for BE-9: MCP search tool graph_mode parameter extension.

Tests:
- graph_mode='global' is accepted; pipeline.search called with graph_mode='global'
- graph_mode='local' is accepted; pipeline.search called with graph_mode='local'
- graph_mode='bad' returns error dict with code='invalid_graph_mode'
- GraphCommunitiesNotBuiltError from pipeline → error dict with code='graph_communities_not_built'
- search_with_context takes no graph_mode: FastMCP refuses 'local' and 'global' (S31)

Scenarios: C1, S5
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastmcp.exceptions import ValidationError as FastMcpValidationError

from archon_search.server import mcp as mcp_module
from tests._fastmcp_stub import stub_mcp_tool

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_pipeline_mock_with_result(graph_expansion_applied: bool = False):
    """Return a minimal pipeline mock that returns a SearchPipelineResult."""
    from archon_search.pipeline import SearchPipelineResult

    result_obj = SearchPipelineResult(
        results=[],
        acl_filtered=False,
        excluded_collections=[],
        graph_expansion_applied=graph_expansion_applied,
    )
    pipeline = MagicMock()
    pipeline.search = AsyncMock(return_value=result_obj)
    pipeline.search_many = AsyncMock(return_value=result_obj)
    pipeline.warmup_models = AsyncMock(return_value=True)
    pipeline.get_collection_meta = AsyncMock(return_value=MagicMock(
        namespace="default",
        name="col1",
        active_embedding_model=None,
    ))
    return pipeline


def _make_config_with_graph_enabled():
    """Return a SearchConfig with graph.enabled=True."""
    from archon_search.config import GraphConfig, SearchConfig

    config = SearchConfig()
    config.graph = GraphConfig(enabled=True)
    return config


def _get_tool_fn(tool_name: str, pipeline, config=None):
    """Build a stub-backed MCP app and return the named tool function."""
    return stub_mcp_tool(tool_name, pipeline, "col1", config=config)


# ---------------------------------------------------------------------------
# test_mcp_search_global_mode_calls_pipeline
# ---------------------------------------------------------------------------


def test_mcp_search_global_mode_calls_pipeline() -> None:
    """MCP search(graph_mode='global') is accepted and pipeline.search is called
    with graph_mode='global'.
    """
    pipeline = _make_pipeline_mock_with_result(graph_expansion_applied=True)
    config = _make_config_with_graph_enabled()
    tool_fn = _get_tool_fn("search", pipeline, config=config)

    result = asyncio.run(tool_fn(query="test query", collection="col1", graph_mode="global"))

    assert isinstance(result, dict), f"Expected dict, got: {type(result).__name__}: {result!r}"
    assert result.get("code") != "invalid_graph_mode", (
        f"graph_mode='global' must not produce invalid_graph_mode error; got: {result!r}"
    )
    # pipeline.search must have been called with graph_mode="global"
    pipeline.search.assert_called_once()
    assert pipeline.search.call_args.kwargs["graph_mode"] == "global", (
        f"pipeline.search must be called with graph_mode='global'; call args: {pipeline.search.call_args!r}"
    )


# ---------------------------------------------------------------------------
# test_mcp_search_local_mode_calls_pipeline
# ---------------------------------------------------------------------------


def test_mcp_search_local_mode_calls_pipeline() -> None:
    """MCP search(graph_mode='local') is accepted and pipeline.search is called
    with graph_mode='local'.
    """
    pipeline = _make_pipeline_mock_with_result(graph_expansion_applied=True)
    config = _make_config_with_graph_enabled()
    tool_fn = _get_tool_fn("search", pipeline, config=config)

    result = asyncio.run(tool_fn(query="test query", collection="col1", graph_mode="local"))

    assert isinstance(result, dict), f"Expected dict, got: {type(result).__name__}: {result!r}"
    assert result.get("code") != "invalid_graph_mode", (
        f"graph_mode='local' must not produce invalid_graph_mode error; got: {result!r}"
    )
    pipeline.search.assert_called_once()
    assert pipeline.search.call_args.kwargs["graph_mode"] == "local", (
        f"pipeline.search must be called with graph_mode='local'; call args: {pipeline.search.call_args!r}"
    )


# ---------------------------------------------------------------------------
# test_mcp_search_invalid_graph_mode_returns_error
# ---------------------------------------------------------------------------


def test_mcp_search_invalid_graph_mode_returns_error() -> None:
    """MCP search(graph_mode='bad') returns an error dict with code='invalid_graph_mode'."""
    pipeline = _make_pipeline_mock_with_result()
    config = _make_config_with_graph_enabled()
    tool_fn = _get_tool_fn("search", pipeline, config=config)

    result = asyncio.run(tool_fn(query="test query", collection="col1", graph_mode="bad"))

    assert isinstance(result, dict), f"Expected dict, got: {type(result).__name__}: {result!r}"
    assert "error" in result, f"Expected 'error' key in result: {result!r}"
    assert result.get("code") == "invalid_graph_mode", (
        f"Expected code='invalid_graph_mode' for invalid graph_mode; got: {result!r}"
    )


# ---------------------------------------------------------------------------
# test_mcp_search_communities_not_built_returns_error
# ---------------------------------------------------------------------------


def test_mcp_search_communities_not_built_returns_error() -> None:
    """MCP search(graph_mode='global') when pipeline raises GraphCommunitiesNotBuiltError
    returns error dict with code='graph_communities_not_built'.
    """
    from archon_search.pipeline import GraphCommunitiesNotBuiltError

    pipeline = MagicMock()
    pipeline.warmup_models = AsyncMock(return_value=True)
    pipeline.search = AsyncMock(side_effect=GraphCommunitiesNotBuiltError("col1"))
    pipeline.get_collection_meta = AsyncMock(return_value=MagicMock(
        namespace="default",
        name="col1",
        active_embedding_model=None,
    ))

    config = _make_config_with_graph_enabled()
    tool_fn = _get_tool_fn("search", pipeline, config=config)

    result = asyncio.run(tool_fn(query="test query", collection="col1", graph_mode="global"))

    assert isinstance(result, dict), f"Expected dict, got: {type(result).__name__}: {result!r}"
    assert "error" in result, f"Expected 'error' key in result: {result!r}"
    assert result.get("code") == "graph_communities_not_built", (
        f"Expected code='graph_communities_not_built'; got: {result!r}"
    )


# ---------------------------------------------------------------------------
# test_mcp_search_with_context_refuses_a_stale_graph_mode
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("graph_mode", ["local", "global"])
def test_mcp_search_with_context_refuses_a_stale_graph_mode(graph_mode: str) -> None:
    """S31: search_with_context has no graph_mode, so real FastMCP refuses it and nothing is searched."""
    pipeline = _make_pipeline_mock_with_result()
    app = mcp_module.create_app(pipeline, "col1", config=_make_config_with_graph_enabled())

    with pytest.raises(FastMcpValidationError, match="graph_mode"):
        asyncio.run(
            app.call_tool("search_with_context", {"query": "test", "collection": "col1", "graph_mode": graph_mode})
        )

    pipeline.search_with_context.assert_not_called()


# ---------------------------------------------------------------------------
# test_mcp_search_naive_mode_still_accepted
# ---------------------------------------------------------------------------


def test_mcp_search_naive_mode_still_accepted() -> None:
    """MCP search(graph_mode='naive') is still a valid mode (regression guard)."""
    pipeline = _make_pipeline_mock_with_result()
    config = _make_config_with_graph_enabled()
    tool_fn = _get_tool_fn("search", pipeline, config=config)

    result = asyncio.run(tool_fn(query="test query", collection="col1", graph_mode="naive"))

    assert isinstance(result, dict), f"Expected dict, got: {type(result).__name__}: {result!r}"
    assert result.get("code") != "invalid_graph_mode", (
        f"graph_mode='naive' must not produce invalid_graph_mode error; got: {result!r}"
    )


def test_mcp_search_global_mode_graph_disabled_returns_error() -> None:
    """MCP search(graph_mode='global') when graph.enabled=False returns code='graph_disabled'."""
    from archon_search.config import GraphConfig, SearchConfig

    pipeline = _make_pipeline_mock_with_result()
    config = SearchConfig()
    config.graph = GraphConfig(enabled=False)
    tool_fn = _get_tool_fn("search", pipeline, config=config)

    result = asyncio.run(tool_fn(query="test query", collection="col1", graph_mode="global"))

    assert isinstance(result, dict), f"Expected dict, got: {type(result).__name__}: {result!r}"
    assert result.get("code") == "graph_disabled", (
        f"Expected code='graph_disabled' when graph disabled; got: {result!r}"
    )


def test_mcp_search_local_mode_graph_disabled_returns_error() -> None:
    """MCP search(graph_mode='local') when graph.enabled=False returns code='graph_disabled'."""
    from archon_search.config import GraphConfig, SearchConfig

    pipeline = _make_pipeline_mock_with_result()
    config = SearchConfig()
    config.graph = GraphConfig(enabled=False)
    tool_fn = _get_tool_fn("search", pipeline, config=config)

    result = asyncio.run(tool_fn(query="test query", collection="col1", graph_mode="local"))

    assert isinstance(result, dict), f"Expected dict, got: {type(result).__name__}: {result!r}"
    assert result.get("code") == "graph_disabled", (
        f"Expected code='graph_disabled' when graph disabled; got: {result!r}"
    )


def test_mcp_search_many_global_mode_calls_pipeline() -> None:
    """MCP search(collections=[...], graph_mode='global') calls pipeline.search_many
    with graph_mode='global' (multi-collection path).
    """
    pipeline = _make_pipeline_mock_with_result(graph_expansion_applied=True)
    config = _make_config_with_graph_enabled()
    tool_fn = _get_tool_fn("search", pipeline, config=config)

    result = asyncio.run(tool_fn(
        query="test query",
        collections=["col1", "col2"],
        graph_mode="global",
    ))

    assert isinstance(result, dict), f"Expected dict, got: {type(result).__name__}: {result!r}"
    assert result.get("code") != "invalid_graph_mode", (
        f"graph_mode='global' must not produce invalid_graph_mode error; got: {result!r}"
    )
    pipeline.search_many.assert_called_once()
    assert pipeline.search_many.call_args.kwargs["graph_mode"] == "global", (
        f"pipeline.search_many must be called with graph_mode='global'; "
        f"call args: {pipeline.search_many.call_args!r}"
    )


def test_mcp_search_many_local_mode_calls_pipeline() -> None:
    """MCP search(collections=[...], graph_mode='local') calls pipeline.search_many
    with graph_mode='local' (multi-collection path).
    """
    pipeline = _make_pipeline_mock_with_result(graph_expansion_applied=True)
    config = _make_config_with_graph_enabled()
    tool_fn = _get_tool_fn("search", pipeline, config=config)

    result = asyncio.run(tool_fn(
        query="test query",
        collections=["col1", "col2"],
        graph_mode="local",
    ))

    assert isinstance(result, dict), f"Expected dict, got: {type(result).__name__}: {result!r}"
    assert result.get("code") != "invalid_graph_mode", (
        f"graph_mode='local' must not produce invalid_graph_mode error; got: {result!r}"
    )
    pipeline.search_many.assert_called_once()
    assert pipeline.search_many.call_args.kwargs["graph_mode"] == "local", (
        f"pipeline.search_many must be called with graph_mode='local'; "
        f"call args: {pipeline.search_many.call_args!r}"
    )


def test_mcp_search_many_communities_not_built_returns_error() -> None:
    """MCP search(collections=[...], graph_mode='global') when pipeline raises
    GraphCommunitiesNotBuiltError returns error dict with code='graph_communities_not_built'.

    Tests the multi-collection (search_many) code path in mcp.py.
    """
    from archon_search.pipeline import GraphCommunitiesNotBuiltError

    pipeline = MagicMock()
    pipeline.search_many = AsyncMock(side_effect=GraphCommunitiesNotBuiltError("col1"))
    pipeline.warmup_models = AsyncMock(return_value=True)
    pipeline.get_collection_meta = AsyncMock(return_value=MagicMock(
        namespace="default",
        name="col1",
        active_embedding_model=None,
    ))

    config = _make_config_with_graph_enabled()
    tool_fn = _get_tool_fn("search", pipeline, config=config)

    result = asyncio.run(tool_fn(
        query="test query",
        collections=["col1", "col2"],
        graph_mode="global",
    ))

    assert isinstance(result, dict), f"Expected dict, got: {type(result).__name__}: {result!r}"
    assert "error" in result, f"Expected 'error' key in result: {result!r}"
    assert result.get("code") == "graph_communities_not_built", (
        f"Expected code='graph_communities_not_built' from search_many path; got: {result!r}"
    )
