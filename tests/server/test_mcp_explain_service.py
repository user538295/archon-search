"""The MCP ``explain`` tool as an adapter on ``ExplainService`` (BE-12).

Each test that flips a behaviour pinned by a ``test_old_*`` test of the characterization commit 2a47db3e (S50) names it.
"""
from __future__ import annotations

import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from archon_search._diagnostics import ScoredSearchCandidate, SearchScoreBreakdown
from archon_search.collection_meta import CollectionMeta
from archon_search.config import GraphConfig, SearchConfig
from archon_search.embedder_cache import (
    EMBEDDER_NOT_READY_CODE,
    EMBEDDER_NOT_READY_DETAIL,
    EmbedderNotReadyError,
)
from archon_search.pipeline import (
    METADATA_STORE_UNAVAILABLE_CODE,
    METADATA_STORE_UNAVAILABLE_DETAIL,
    ExplainPipelineResult,
    FanoutTimeoutError,
)
from archon_search.server import mcp as mcp_module
from archon_search.server.schemas import ExplainResponse
from archon_search.services.search_command import (
    GRAPH_DISABLED_DETAIL,
    INVALID_GRAPH_MODE_DETAIL,
    SCOPE_FILTER_GRAPH_MODE_DETAIL,
)
from archon_search.services.service_error import (
    GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED_DETAIL,
    ROUTING_UNAVAILABLE_CODE,
    ROUTING_UNAVAILABLE_DETAIL,
)
from tests._fastmcp_stub import StubFastMCP, stubbed_fastmcp

_MODEL = "BAAI/bge-small-en-v1.5"
_UNIQUE_QUERY = "mcp-explain-echo-canary-5521"
_EXPLAIN_FAILED = {"error": "explain failed", "code": "internal_error"}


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
    pipeline.get_collection_meta = AsyncMock(
        return_value=CollectionMeta(name="docs", centroid=[0.1], active_embedding_model="", namespace="default")
    )
    pipeline.global_embedder.embed_one = AsyncMock(return_value=[0.1, 0.2, 0.3, 0.4])
    return pipeline


def _config(*, graph_enabled: bool = False, stage_timings: bool = False) -> SearchConfig:
    config = SearchConfig()
    config.embedding_model = _MODEL
    config.graph = GraphConfig(enabled=graph_enabled)
    config.observability.stage_timings_enabled = stage_timings
    return config


def _app(pipeline: Any, *, config: SearchConfig | None = None, **kwargs: Any) -> StubFastMCP:
    with stubbed_fastmcp():
        return mcp_module.create_app(pipeline, "configured-default", config=config, **kwargs)


# --- the behaviours the old tool had and the service now replaces (flipped S50 pins) ---------------------------


@pytest.mark.asyncio
async def test_mcp_explain_fanout_success_is_recorded_and_carries_model_and_timings() -> None:
    """Flips ``test_old_fanout_success_writes_no_telemetry_and_has_no_embedding_model_or_stage_timings``."""
    writer = MagicMock()
    app = _app(_pipeline(), config=_config(stage_timings=True), writer=writer)

    result = await app.tools["explain"](query="q", collections=["A", "B"])

    assert "error" not in result
    assert result["embedding_model"] == _MODEL
    assert set(result["stage_timings_ms"]) >= {"total"}
    writer.enqueue.assert_called_once()
    entry = writer.enqueue.call_args.args[0]
    assert (entry.endpoint, entry.collection, entry.result_count) == ("explain", "", 2)


@pytest.mark.asyncio
async def test_mcp_explain_drops_stage_timings_when_they_are_off() -> None:
    result = await _app(_pipeline(), config=_config()).tools["explain"](query="q", collections=["A", "B"])

    assert "error" not in result
    assert "stage_timings_ms" not in result


@pytest.mark.asyncio
async def test_mcp_explain_rejects_blank_query_on_fanout_with_the_rules_own_text() -> None:
    """Flips ``test_old_fanout_blank_query_is_not_checked`` (S12): the rule's own text, not the generic ``invalid explain request``."""
    pipeline = _pipeline()
    app = _app(pipeline, config=_config())

    blank = await app.tools["explain"](query="   ", collections=["A", "B"])
    padded_tab = await app.tools["explain"](query="\t\n", collections=["A", "B"])

    expected = {"error": "query must not be empty", "code": "validation_error"}
    assert blank == expected
    assert padded_tab == expected
    pipeline.explain.assert_not_called()


@pytest.mark.asyncio
async def test_mcp_explain_without_config_answers_explain_failed_and_logs(caplog: pytest.LogCaptureFixture) -> None:
    """Flips ``test_old_collectionless_call_without_config_falls_back_to_the_default_collection`` (S32)."""
    pipeline = _pipeline()
    pipeline.store.get_all_collections_meta = AsyncMock(return_value=[])
    app = _app(pipeline)

    with caplog.at_level(logging.ERROR, logger=mcp_module.logger.name):
        result = await app.tools["explain"](query="q")
        pinned = await app.tools["explain"](query="q", collection="docs")
        others = await app.tools["list_collections"]()

    assert result == _EXPLAIN_FAILED
    assert pinned == _EXPLAIN_FAILED
    assert others == []
    events = [r for r in caplog.records if getattr(r, "event_type", None) == "explain_service_unavailable"]
    assert len(events) == 2
    assert all(event.levelno == logging.ERROR for event in events)
    pipeline.explain.assert_not_called()


@pytest.mark.asyncio
async def test_mcp_explain_not_found_text_is_the_fixed_one() -> None:
    """Flips ``test_old_unknown_pinned_collection_is_echoed_in_the_not_found_text`` (S7) and covers the invalid name (S11)."""
    pipeline = _pipeline()
    pipeline.get_collection_meta = AsyncMock(return_value=None)
    app = _app(pipeline, config=_config())

    unknown = await app.tools["explain"](query="q", collection="x")
    invalid_name = "bad name!"
    invalid = await app.tools["explain"](query="q", collection=invalid_name)

    expected = {"error": "collection not found", "code": "not_found"}
    assert unknown == expected
    assert invalid == expected
    assert invalid_name not in str(invalid)
    # The invalid name is refused before any store call: one lookup, the unknown valid name's.
    pipeline.get_collection_meta.assert_awaited_once()


@pytest.mark.asyncio
async def test_mcp_explain_pinned_success_carries_the_embedding_model() -> None:
    """Flips ``test_old_pinned_collection_success_has_an_empty_embedding_model``."""
    result = await _app(_pipeline(), config=_config()).tools["explain"](query="q", collection="docs")

    assert "error" not in result
    assert result["embedding_model"] == _MODEL


# --- identity ------------------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.usefixtures("real_mcp_auth_context")
@pytest.mark.parametrize("with_config", [False, True], ids=["no_config", "with_config"])
async def test_mcp_explain_without_identity_is_refused_before_a_service_is_built(
    monkeypatch: pytest.MonkeyPatch, with_config: bool
) -> None:
    from fastmcp.exceptions import ToolError

    builder = MagicMock()
    monkeypatch.setattr(mcp_module, "build_explain_service", builder)
    pipeline = _pipeline()
    writer = MagicMock()
    app = _app(pipeline, config=_config() if with_config else None, writer=writer)

    with pytest.raises(ToolError, match=mcp_module.NO_AUTH_CONTEXT_DETAIL):
        await app.tools["explain"](query="")  # invalid on every other count: no validation ran first

    builder.assert_not_called()
    pipeline.get_collection_meta.assert_not_called()
    writer.enqueue.assert_not_called()


# --- the six codes, and the query is never echoed --------------------------------------------------------------


def _embedder_not_ready_cache() -> MagicMock:
    cache = MagicMock()
    cache.get_or_load = AsyncMock(side_effect=EmbedderNotReadyError("still loading"))
    return cache


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("arguments", "config", "expected"),
    [
        (
            {"graph_mode": "bogus"},
            _config(),
            {"error": INVALID_GRAPH_MODE_DETAIL, "code": "invalid_graph_mode"},
        ),
        (
            {"graph_mode": "naive"},
            _config(),
            {"error": GRAPH_DISABLED_DETAIL, "code": "graph_disabled"},
        ),
        (
            {"graph_mode": "naive", "scope_filter": "user:alice"},
            _config(graph_enabled=True),
            {"error": SCOPE_FILTER_GRAPH_MODE_DETAIL, "code": "scope_filter_graph_mode_incompatible"},
        ),
        (
            {"graph_mode": "naive", "collections": ["a", "b"]},
            _config(graph_enabled=True),
            {
                "error": GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED_DETAIL,
                "code": "graph_mode_multi_collection_unsupported",
            },
        ),
    ],
    ids=["invalid_graph_mode", "graph_disabled", "scope_filter_graph_mode_incompatible", "graph_mode_multi_collection"],
)
async def test_mcp_explain_keeps_its_six_codes_and_never_echoes_the_query_validation_codes(
    arguments: dict[str, Any], config: SearchConfig, expected: dict[str, str]
) -> None:
    pipeline = _pipeline()

    result = await _app(pipeline, config=config).tools["explain"](query=_UNIQUE_QUERY, **arguments)

    assert result == expected
    assert _UNIQUE_QUERY not in str(result)
    pipeline.explain.assert_not_called()


@pytest.mark.asyncio
async def test_mcp_explain_keeps_its_six_codes_and_never_echoes_the_query_timeout() -> None:
    pipeline = _pipeline()
    pipeline.explain = AsyncMock(side_effect=FanoutTimeoutError())

    result = await _app(pipeline, config=_config()).tools["explain"](query=_UNIQUE_QUERY, collections=["a", "b"])

    assert result == {"error": "search timed out", "code": "timeout"}
    assert _UNIQUE_QUERY not in str(result)


@pytest.mark.asyncio
async def test_mcp_explain_keeps_its_six_codes_and_never_echoes_the_query_embedder_not_ready() -> None:
    pipeline = _pipeline()

    result = await _app(pipeline, config=_config(), embedder_cache=_embedder_not_ready_cache()).tools["explain"](
        query=_UNIQUE_QUERY, collection="docs"
    )

    assert result == {"error": EMBEDDER_NOT_READY_DETAIL, "code": EMBEDDER_NOT_READY_CODE}
    assert _UNIQUE_QUERY not in str(result)


@pytest.mark.asyncio
async def test_mcp_explain_answers_internal_error_with_the_fixed_text_for_an_unexpected_failure() -> None:
    pipeline = _pipeline()
    pipeline.explain = AsyncMock(side_effect=RuntimeError(f"boom {_UNIQUE_QUERY}"))

    result = await _app(pipeline, config=_config()).tools["explain"](query=_UNIQUE_QUERY, collection="docs")

    assert result == _EXPLAIN_FAILED


@pytest.mark.asyncio
async def test_mcp_explain_response_that_fails_its_schema_answers_schema_validation_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _invalid(_outcome: Any) -> ExplainResponse:
        return ExplainResponse.model_validate({"results": _UNIQUE_QUERY})

    monkeypatch.setattr(mcp_module, "render_explain_outcome", _invalid)

    result = await _app(_pipeline(), config=_config()).tools["explain"](query="q", collection="docs")

    assert result == {"error": "explain response failed schema validation", "code": "schema_validation_error"}
    assert _UNIQUE_QUERY not in str(result)


# --- the failure kinds explain added: one error table, fixed texts ---------------------------------------------


@pytest.mark.asyncio
async def test_mcp_explain_collectionless_call_with_no_collections_answers_not_found_with_the_fixed_text() -> None:
    pipeline = _pipeline()
    pipeline.get_all_collections_meta = AsyncMock(return_value=[])

    result = await _app(pipeline, config=_config()).tools["explain"](query=_UNIQUE_QUERY)

    assert result == {"error": "no collections available", "code": "not_found"}


@pytest.mark.asyncio
async def test_mcp_explain_metadata_and_routing_failures_are_their_own_codes() -> None:
    """Flips the old ``internal_error`` answers (S9, S10); neither failure echoes the query."""
    pinned = _pipeline()
    pinned.get_collection_meta = AsyncMock(side_effect=RuntimeError(f"store down {_UNIQUE_QUERY}"))
    routed = _pipeline()
    routed.get_all_collections_meta = AsyncMock(
        return_value=[CollectionMeta(name="docs", centroid=[0.1], namespace="default")]
    )
    routed.global_embedder.embed_one = AsyncMock(side_effect=RuntimeError(f"embed boom {_UNIQUE_QUERY}"))

    listing = _pipeline()
    listing.get_all_collections_meta = AsyncMock(side_effect=RuntimeError(f"list down {_UNIQUE_QUERY}"))

    metadata = await _app(pinned, config=_config()).tools["explain"](query=_UNIQUE_QUERY, collection="docs")
    routing = await _app(routed, config=_config()).tools["explain"](query=_UNIQUE_QUERY)
    routed_listing = await _app(listing, config=_config()).tools["explain"](query=_UNIQUE_QUERY)

    assert metadata == {"error": METADATA_STORE_UNAVAILABLE_DETAIL, "code": METADATA_STORE_UNAVAILABLE_CODE}
    assert routing == {"error": ROUTING_UNAVAILABLE_DETAIL, "code": ROUTING_UNAVAILABLE_CODE}
    assert routed_listing == {"error": METADATA_STORE_UNAVAILABLE_DETAIL, "code": METADATA_STORE_UNAVAILABLE_CODE}
    assert _UNIQUE_QUERY not in f"{metadata}{routing}{routed_listing}"


@pytest.mark.asyncio
async def test_mcp_explain_embedder_load_failure_answers_the_fixed_explain_failed_text() -> None:
    cache = MagicMock()
    cache.get_or_load = AsyncMock(side_effect=RuntimeError(f"weights missing {_UNIQUE_QUERY}"))

    result = await _app(_pipeline(), config=_config(), embedder_cache=cache).tools["explain"](
        query=_UNIQUE_QUERY, collection="docs"
    )

    assert result == _EXPLAIN_FAILED


# --- lazy build ---------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mcp_explain_service_is_built_on_the_first_call_and_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    real_builder = mcp_module.build_explain_service
    builder = MagicMock(side_effect=real_builder)
    monkeypatch.setattr(mcp_module, "build_explain_service", builder)
    app = _app(_pipeline(), config=_config())
    builder.assert_not_called()

    await app.tools["explain"](query="q", collection="docs")
    await app.tools["explain"](query="q", collection="docs")

    builder.assert_called_once()
