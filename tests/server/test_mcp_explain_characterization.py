"""Characterization of the MCP ``explain`` tool as it behaved before it became an adapter on ``ExplainService`` (S50).

Each test pins one thing the old tool did that the rewrite changes on purpose.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from archon_search._diagnostics import ScoredSearchCandidate, SearchScoreBreakdown
from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.pipeline import ExplainPipelineResult
from tests._fastmcp_stub import stub_mcp_tool


def _candidate(doc: str, collection: str) -> ScoredSearchCandidate:
    return ScoredSearchCandidate(
        doc_id=doc * 64,
        chunk_id=f"{doc * 64}-000000",
        text="t",
        source_path=f"/tmp/{doc}.md",
        score_breakdown=SearchScoreBreakdown(
            vector_rank=0, vector_score=0.5, vector_score_kind="distance",
            fts_rank=None, fts_score=None, fts_score_kind=None,
            rrf_score=0.5, reranker_score=0.7,
        ),
        collection=collection,
    )


def _pipeline() -> MagicMock:
    pipeline = MagicMock()
    pipeline.explain = AsyncMock(
        return_value=ExplainPipelineResult(
            top_results=[_candidate("a", "A"), _candidate("b", "B")],
            near_misses=[],
            acl_filtered=False,
        )
    )
    return pipeline


def _explain(pipeline: Any, **app_kwargs: Any) -> Any:
    return stub_mcp_tool("explain", pipeline, "default", **app_kwargs)


@pytest.mark.asyncio
async def test_old_fanout_success_writes_no_telemetry_and_has_no_embedding_model_or_stage_timings() -> None:
    writer = MagicMock()
    config = SearchConfig()
    config.observability.stage_timings_enabled = True
    explain = _explain(_pipeline(), writer=writer, config=config)

    result = await explain(query="q", collections=["A", "B"])

    assert "error" not in result
    writer.enqueue.assert_not_called()
    assert "stage_timings_ms" not in result
    assert result["embedding_model"] == ""


@pytest.mark.asyncio
async def test_old_fanout_blank_query_is_not_checked() -> None:
    pipeline = _pipeline()
    explain = _explain(pipeline, config=SearchConfig())

    result = await explain(query="   ", collections=["A", "B"])

    assert "error" not in result
    assert pipeline.explain.await_args.args[0] == "   "


@pytest.mark.asyncio
async def test_old_collectionless_call_without_config_falls_back_to_the_default_collection() -> None:
    pipeline = _pipeline()
    explain = _explain(pipeline)

    result = await explain(query="q")

    assert "error" not in result
    assert pipeline.explain.await_args.args[1] == "default"


@pytest.mark.asyncio
async def test_old_unknown_pinned_collection_is_echoed_in_the_not_found_text() -> None:
    pipeline = _pipeline()
    pipeline.get_collection_meta = AsyncMock(return_value=None)
    explain = _explain(pipeline, config=SearchConfig())

    result = await explain(query="q", collection="x")

    assert (result["code"], result["error"]) == ("not_found", "Collection 'x' not found")


@pytest.mark.asyncio
async def test_old_pinned_collection_success_has_an_empty_embedding_model() -> None:
    pipeline = _pipeline()
    pipeline.get_collection_meta = AsyncMock(
        return_value=CollectionMeta(name="docs", centroid=[0.1], active_embedding_model="", namespace="default")
    )
    explain = _explain(pipeline, config=SearchConfig())

    result = await explain(query="q", collection="docs")

    assert "error" not in result
    assert result["embedding_model"] == ""
