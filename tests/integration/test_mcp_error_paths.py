"""Task 3.1 — MCP search/explain validation and typed-exception mapping.

Exercises MCP tool error paths with real pipelines:
- Both collection/collections set → validation_error
- Nonexistent collection → not_found
- FanoutTimeoutError from pipeline → timeout code
- explain rerank=False + multi-collection → validation_error

Run with:
    uv run pytest tests/integration/test_mcp_error_paths.py -v
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from archon_search.config import SearchConfig
from tests._fastmcp_stub import StubFastMCP, stubbed_fastmcp

pytestmark = pytest.mark.integration




# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_mcp_app(
    pipeline: Any,
    *,
    hyde_generator: Any = None,
    rag_fusion_generator: Any = None,
    config: Any = None,
) -> StubFastMCP:
    """Create an MCP app with a real-ish pipeline, a real config (``search`` needs one) and stub FastMCP."""
    with stubbed_fastmcp():
        from archon_search.server import mcp as mcp_module

        return mcp_module.create_app(  # type: ignore[call-arg]
            pipeline,
            "default",
            writer=None,
            config=SearchConfig() if config is None else config,
            hyde_generator=hyde_generator,
            rag_fusion_generator=rag_fusion_generator,
        )


def _make_pipeline_with_search_many_raising(exc: Exception) -> MagicMock:
    """Return a mock pipeline whose search_many raises exc."""
    pipeline = MagicMock()
    pipeline.search_many = AsyncMock(side_effect=exc)
    pipeline.warmup_models = AsyncMock(return_value=True)
    # _global_embedder is accessed internally; stub it out
    embedder = MagicMock()
    embedder.embed_one = AsyncMock(return_value=[0.1, 0.2, 0.3, 0.4])
    pipeline._global_embedder = embedder
    return pipeline


# ---------------------------------------------------------------------------
# Test 1 — both collection and collections → validation_error
# ---------------------------------------------------------------------------


async def test_mcp_search_both_collection_fields_returns_validation_error() -> None:
    """MCP search with both collection= and collections= returns validation_error.

    The tool enforces mutual exclusivity — supplying both is a client error.
    """
    pipeline = MagicMock()
    app = _make_mcp_app(pipeline)

    result = await app.tools["search"](
        query="test query",
        collection="col-a",
        collections=["col-a", "col-b"],
    )

    assert isinstance(result, dict), f"expected dict, got {type(result)}"
    assert result.get("code") == "validation_error", f"expected validation_error, got: {result}"
    assert "error" in result
    # The error should mention mutual exclusivity
    error_msg = result["error"].lower()
    assert any(
        kw in error_msg for kw in ("both", "either", "not both", "supply")
    ), f"expected mutual-exclusion message, got: {result['error']!r}"


# ---------------------------------------------------------------------------
# Test 2 — nonexistent collection → not_found
# ---------------------------------------------------------------------------


async def test_mcp_search_missing_collection_returns_not_found_code() -> None:
    """MCP search with a nonexistent collection returns is_error with not_found code.

    The ``SearchService`` maps CollectionNotFoundError to code='not_found' (fixed text
    "collection not found") on both the single-collection and the fan-out path; this
    test targets the fan-out path.
    """
    from archon_search.pipeline import CollectionNotFoundError

    pipeline = _make_pipeline_with_search_many_raising(CollectionNotFoundError("ghost"))

    app = _make_mcp_app(pipeline)

    result = await app.tools["search"](
        query="test query",
        collections=["ghost-collection"],
    )

    assert isinstance(result, dict), f"expected dict, got {type(result)}"
    assert result.get("code") == "not_found", (
        f"expected not_found for nonexistent collection, got: {result}"
    )
    error_text = result.get("error", "").lower()
    assert "not found" in error_text, (
        f"expected 'not found' in error message, got: {result.get('error')!r}"
    )


# ---------------------------------------------------------------------------
# Test 3 — FanoutTimeoutError → timeout code
# ---------------------------------------------------------------------------


async def test_mcp_search_fanout_timeout_returns_timeout_code() -> None:
    """FanoutTimeoutError from pipeline.search_many is mapped to code='timeout'.

    Monkeypatches pipeline.search_many to raise FanoutTimeoutError. Calls
    MCP search with collections=[...] to trigger the multi-collection fan-out
    path. Asserts the returned dict has code='timeout'.
    """
    from archon_search.pipeline import FanoutTimeoutError

    pipeline = _make_pipeline_with_search_many_raising(FanoutTimeoutError())

    app = _make_mcp_app(pipeline)

    result = await app.tools["search"](
        query="test fanout query",
        collections=["col-a", "col-b"],
    )

    assert isinstance(result, dict), f"expected dict, got {type(result)}"
    assert result.get("code") == "timeout", f"expected timeout code, got: {result}"
    assert "error" in result
    error_text = result["error"].lower()
    assert "timeout" in error_text or "timed out" in error_text, (
        f"expected timeout in error message, got: {result['error']!r}"
    )


# ---------------------------------------------------------------------------
# Test 4 — explain rerank=False with 2 collections → validation_error
# ---------------------------------------------------------------------------


async def test_mcp_explain_rerank_false_multi_collections_returns_error() -> None:
    """MCP explain with rerank=False and two collections returns validation_error.

    The MCP explain tool explicitly blocks rerank=False on multi-collection
    queries because cross-collection score normalization requires reranking.
    """
    pipeline = MagicMock()
    embedder = MagicMock()
    embedder.embed_one = AsyncMock(return_value=[0.1, 0.2, 0.3, 0.4])
    pipeline._global_embedder = embedder
    pipeline.global_embedder = embedder

    app = _make_mcp_app(pipeline)

    result = await app.tools["explain"](
        query="test explain query",
        collections=["col-a", "col-b"],
        rerank=False,
    )

    assert isinstance(result, dict), f"expected dict, got {type(result)}"
    assert result.get("code") == "validation_error", (
        f"expected validation_error for rerank=False+multi-collection, got: {result}"
    )
    assert "error" in result
    error_msg = result["error"].lower()
    assert any(
        kw in error_msg for kw in ("rerank", "reranking", "multi-collection", "disabled")
    ), f"expected rerank/multi-collection constraint message, got: {result['error']!r}"
