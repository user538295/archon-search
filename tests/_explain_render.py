"""Test-side builders that put pipeline candidates through the one shared explain render.

REST and MCP both build the explain response with ``render_explain_outcome``; tests that need a response, a result or a
near-miss from a scored candidate go through these helpers, which assemble the outcome and call that render.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from archon_search._diagnostics import ScoredSearchCandidate
from archon_search.pipeline import ExplainPipelineResult
from archon_search.server.schemas import (
    ExplainNearMiss,
    ExplainResponse,
    ExplainResult,
    RoutingExplain,
    render_explain_outcome,
)
from archon_search.services.explain_service import (
    RoutingCandidate,
    RoutingRecord,
    _build_outcome,
)


def render_pipeline_result(
    *,
    rerank: bool,
    collection: str,
    routing: RoutingExplain | None,
    result: ExplainPipelineResult,
    embedding_model: str = "",
    hyde_applied: bool = False,
    stage_timings_ms: dict[str, float] | None = None,
    **result_fields: Any,
) -> ExplainResponse:
    """The explain response for a pipeline result, built by the service's own outcome step and the shared render.

    ``result_fields`` (``rag_fusion_*``, ``graph_mode_applied``, ``ppr_entities_matched``) override those fields of *result*,
    so a test can state them beside the call.
    """
    routing_record = (
        None
        if routing is None
        else RoutingRecord(
            invoked=routing.invoked,
            chosen_collection=routing.chosen_collection,
            confidence_threshold=routing.confidence_threshold,
            chosen_below_threshold=routing.chosen_below_threshold,
            candidates=tuple(RoutingCandidate(c.collection, c.centroid_score) for c in routing.candidates),
        )
    )
    outcome = _build_outcome(
        replace(result, **result_fields),
        rerank=rerank,
        collection=collection,
        embedding_model=embedding_model,
        hyde_applied=hyde_applied,
        routing=routing_record,
    )
    return render_explain_outcome(replace(outcome, stage_timings_ms=stage_timings_ms))


def render_result(candidate: ScoredSearchCandidate) -> ExplainResult:
    """The wire result of one scored candidate, with the gate the service would build for it."""
    response = render_pipeline_result(
        rerank=True,
        collection="",
        routing=None,
        result=ExplainPipelineResult(top_results=[candidate], near_misses=[], acl_filtered=False),
    )
    return response.results[0]


def render_near_miss(candidate: ScoredSearchCandidate) -> ExplainNearMiss:
    """The wire near-miss of one scored candidate."""
    response = render_pipeline_result(
        rerank=True,
        collection="",
        routing=None,
        result=ExplainPipelineResult(top_results=[], near_misses=[candidate], acl_filtered=False),
    )
    return response.near_misses[0]
