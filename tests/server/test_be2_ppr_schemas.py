"""BE-2 — TDD tests for 'ppr' graph_mode and ppr_entities_matched field.

Verifies:
- SearchRequest accepts graph_mode="ppr"
- ExplainRequest accepts graph_mode="ppr"
- SearchResponse has ppr_entities_matched: int | None field
- ExplainResponse has ppr_entities_matched: int | None field
- VALID_GRAPH_MODES in constants.py includes "ppr"
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from archon_search.server.routes_search import SearchRequest, SearchResponse
from archon_search.server.schemas import ExplainRequest, ExplainResponse
from tests._explain_render import render_pipeline_result

# ---------------------------------------------------------------------------
# SearchRequest
# ---------------------------------------------------------------------------


def test_searchRequest_pprMode_acceptedByPydantic() -> None:
    """SearchRequest(query='q', collection='c', graph_mode='ppr') validates without error."""
    req = SearchRequest(query="q", collection="col", graph_mode="ppr")
    assert req.graph_mode == "ppr"


def test_searchRequest_invalidMode_rejected() -> None:
    """SearchRequest rejects an unknown graph_mode value."""
    with pytest.raises(ValidationError):
        SearchRequest(query="q", collection="col", graph_mode="invalid_mode")


# ---------------------------------------------------------------------------
# ExplainRequest
# ---------------------------------------------------------------------------


def test_explainRequest_pprMode_acceptedByPydantic() -> None:
    """ExplainRequest(query='q', graph_mode='ppr') validates without error."""
    req = ExplainRequest(query="q", collection="col", graph_mode="ppr")
    assert req.graph_mode == "ppr"


# ---------------------------------------------------------------------------
# SearchResponse
# ---------------------------------------------------------------------------


def test_searchResponse_pprEntitiesMatched_field_isOptionalInt() -> None:
    """SearchResponse.model_fields includes ppr_entities_matched as optional int."""
    assert "ppr_entities_matched" in SearchResponse.model_fields
    # Default must be None
    instance = SearchResponse(results=[], acl_filtered=False)
    assert instance.ppr_entities_matched is None


def test_searchResponse_pprEntitiesMatched_acceptsInt() -> None:
    """SearchResponse accepts ppr_entities_matched as an integer."""
    instance = SearchResponse(results=[], acl_filtered=False, ppr_entities_matched=5)
    assert instance.ppr_entities_matched == 5


# ---------------------------------------------------------------------------
# ExplainResponse
# ---------------------------------------------------------------------------


def test_explainResponse_pprEntitiesMatched_field_isOptionalInt() -> None:
    """ExplainResponse.model_fields includes ppr_entities_matched as optional int."""
    assert "ppr_entities_matched" in ExplainResponse.model_fields
    instance = render_pipeline_result(
        rerank=False,
        collection="col",
        routing=None,
        result=_make_explain_result(),
    )
    assert instance.ppr_entities_matched is None


def test_explainResponse_pprEntitiesMatched_acceptsInt() -> None:
    """ExplainResponse accepts ppr_entities_matched as an integer."""
    instance = ExplainResponse(
        rerank=False,
        routing=None,
        acl_filtered=False,
        results=[],
        near_misses=[],
    )
    instance2 = instance.model_copy(update={"ppr_entities_matched": 3})
    assert instance2.ppr_entities_matched == 3


# ---------------------------------------------------------------------------
# MCP graph-mode validation set
# ---------------------------------------------------------------------------


def test_mcpValidModes_includesPpr() -> None:
    """The shared valid graph-mode set the MCP tools validate against includes 'ppr'."""
    from archon_search.constants import VALID_GRAPH_MODES
    assert "ppr" in VALID_GRAPH_MODES


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_explain_result():
    """Return a minimal ExplainPipelineResult-like object for render_pipeline_result."""
    from archon_search.pipeline import ExplainPipelineResult
    return ExplainPipelineResult(
        top_results=[],
        near_misses=[],
        acl_filtered=False,
    )
