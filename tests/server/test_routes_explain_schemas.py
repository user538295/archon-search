"""Unit tests for the public /explain schemas (A4 Task 1.2)."""
from __future__ import annotations

from dataclasses import replace

import pytest
from pydantic import ValidationError

from archon_search._diagnostics import (
    GraphProvenance,
    ScoredSearchCandidate,
    SearchScoreBreakdown,
    TraversalStep,
)
from archon_search._types import ExcludedCollection
from archon_search.pipeline import ExplainPipelineResult, RagFusionSubQueryInfo
from archon_search.server.schemas import (
    AclGateSchema,
    ExplainNearMiss,
    ExplainRequest,
    ExplainResponse,
    ExplainResult,
    RoutingCandidate,
    RoutingExplain,
    render_explain_outcome,
)
from archon_search.services.explain_service import (
    ExplainHit,
    ExplainOutcome,
    RoutingRecord,
)
from archon_search.services.explain_service import (
    RoutingCandidate as RoutingCandidateRecord,
)
from archon_search.services.service_steps import AclGate


def _breakdown(*, rrf: float = 0.03, reranker: float | None = None) -> SearchScoreBreakdown:
    return SearchScoreBreakdown(
        vector_rank=1,
        vector_score=0.74,
        vector_score_kind="distance",
        fts_rank=3,
        fts_score=4.2,
        fts_score_kind="bm25",
        rrf_score=rrf,
        reranker_score=reranker,
    )


def _candidate(
    doc_id: str = "d1",
    chunk_id: str = "d1-000000",
    *,
    rrf: float = 0.03,
    reranker: float | None = None,
    text: str = "body",
    acl: list[str] | None = None,
    language: str = "",
) -> ScoredSearchCandidate:
    return ScoredSearchCandidate(
        doc_id=doc_id,
        chunk_id=chunk_id,
        text=text,
        source_path="/tmp/x.md",
        score_breakdown=_breakdown(rrf=rrf, reranker=reranker),
        collection="docs",
        acl=acl,
        language=language,
    )


def test_explain_request_accepts_minimal_payload() -> None:
    req = ExplainRequest(query="foo")
    assert req.collection is None
    assert req.top_k == 5
    assert req.rerank is True


@pytest.mark.parametrize("bad", ["", "   ", "\t\n"])
def test_explain_request_rejects_empty_query(bad: str) -> None:
    with pytest.raises(ValidationError):
        ExplainRequest(query=bad)


@pytest.mark.parametrize("bad", [0, -1])
def test_explain_request_rejects_top_k_out_of_range(bad: int) -> None:
    with pytest.raises(ValidationError):
        ExplainRequest(query="foo", top_k=bad)


def test_explain_request_forbids_extra_fields() -> None:
    with pytest.raises(ValidationError):
        ExplainRequest(query="foo", unexpected="x")


def test_explain_request_blank_collection_rejected() -> None:
    with pytest.raises(ValidationError):
        ExplainRequest(query="foo", collection="   ")


def test_explain_near_miss_has_no_text_field() -> None:
    assert "text" not in ExplainNearMiss.model_fields


def test_explain_near_miss_rejects_text_in_payload() -> None:
    with pytest.raises(ValidationError):
        ExplainNearMiss(
            doc_id="d1",
            chunk_id="d1-000000",
            source_path="/tmp/x.md",
            score=0.4,
            breakdown=ExplainResult.from_candidate(_candidate()).breakdown,
            text="leak",
        )


def test_explain_response_serializes_routing_null_when_pinned() -> None:
    resp = ExplainResponse(
        rerank=True,
        routing=None,
        collection="docs",
        acl_filtered=False,
        results=[],
        near_misses=[],
    )
    dumped = resp.model_dump(mode="json", exclude_none=False)
    assert dumped["routing"] is None


def test_explain_response_does_not_include_query_field() -> None:
    assert "query" not in ExplainResponse.model_fields


def test_from_candidate_uses_reranker_score_when_present() -> None:
    result = ExplainResult.from_candidate(_candidate(rrf=0.03, reranker=0.91))
    assert result.score == 0.91


def test_from_candidate_uses_rrf_score_when_reranker_none() -> None:
    result = ExplainResult.from_candidate(_candidate(rrf=0.03, reranker=None))
    assert result.score == 0.03


def test_from_candidate_near_miss_strips_text() -> None:
    nm = ExplainNearMiss.from_candidate(_candidate(text="leak"))
    assert "text" not in nm.model_dump(mode="json")


def test_from_candidate_populates_acl_and_language_on_both_models() -> None:
    cand = _candidate(acl=["ns1", "ns2"], language="en")
    result = ExplainResult.from_candidate(cand)
    near_miss = ExplainNearMiss.from_candidate(cand)
    assert result.acl == ["ns1", "ns2"]
    assert result.language == "en"
    assert near_miss.acl == ["ns1", "ns2"]
    assert near_miss.language == "en"


def test_explain_result_and_near_miss_expose_search_parity_fields() -> None:
    # Superset parity: /explain carries every /search SearchResultSchema metadata
    # field (incl. acl) plus language for future filter-debugging.
    search_parity = {"file_type", "indexed_at", "updated_at", "ingested_by", "metadata", "acl"}
    for model in (ExplainResult, ExplainNearMiss):
        missing = search_parity - set(model.model_fields)
        assert not missing, f"{model.__name__} missing parity fields: {missing}"
        assert "language" in model.model_fields


def test_from_pipeline_result_preserves_order() -> None:
    top = [_candidate("a", "a-000000"), _candidate("b", "b-000000")]
    near = [_candidate("c", "c-000000"), _candidate("d", "d-000000")]
    result = ExplainPipelineResult(top_results=top, near_misses=near, acl_filtered=False)
    resp = ExplainResponse.from_pipeline_result(
        rerank=True, collection="docs", routing=None, result=result
    )
    assert [(r.doc_id, r.chunk_id) for r in resp.results] == [("a", "a-000000"), ("b", "b-000000")]
    assert [(n.doc_id, n.chunk_id) for n in resp.near_misses] == [("c", "c-000000"), ("d", "d-000000")]


def test_from_pipeline_result_routing_passthrough() -> None:
    routing = RoutingExplain(
        invoked=True,
        chosen_collection="docs",
        confidence_threshold=0.3,
        chosen_below_threshold=False,
        candidates=[RoutingCandidate(collection="docs", centroid_score=0.83)],
    )
    result = ExplainPipelineResult(top_results=[], near_misses=[], acl_filtered=False)
    resp = ExplainResponse.from_pipeline_result(
        rerank=True, collection="docs", routing=routing, result=result
    )
    assert resp.routing is routing

    resp_none = ExplainResponse.from_pipeline_result(
        rerank=True, collection="docs", routing=None, result=result
    )
    assert resp_none.routing is None


def test_from_pipeline_result_acl_filtered_flag_passthrough() -> None:
    result = ExplainPipelineResult(top_results=[], near_misses=[], acl_filtered=True)
    resp = ExplainResponse.from_pipeline_result(
        rerank=True, collection="docs", routing=None, result=result
    )
    assert resp.acl_filtered is True


def test_from_pipeline_result_empty_results_and_near_misses() -> None:
    result = ExplainPipelineResult(top_results=[], near_misses=[], acl_filtered=False)
    resp = ExplainResponse.from_pipeline_result(
        rerank=False, collection="docs", routing=None, result=result
    )
    assert resp.results == []
    assert resp.near_misses == []


def test_explain_response_round_trips_brief_example() -> None:
    breakdown = {
        "vector_rank": 1,
        "vector_score": 0.74,
        "vector_score_kind": "distance",
        "fts_rank": 3,
        "fts_score": 4.2,
        "fts_score_kind": "bm25",
        "rrf_score": 0.032,
        "reranker_score": 0.91,
    }
    payload = {
        "rerank": True,
        "routing": {
            "invoked": True,
            "chosen_collection": "docs",
            "confidence_threshold": 0.30,
            "chosen_below_threshold": False,
            "candidates": [
                {"collection": "docs", "centroid_score": 0.83},
                {"collection": "code", "centroid_score": 0.61},
            ],
        },
        "collection": "docs",
        "acl_filtered": False,
        "results": [
            {
                "doc_id": "a",
                "chunk_id": "a-000000",
                "source_path": "/tmp/a.md",
                "text": "body",
                "score": 0.91,
                "breakdown": breakdown,
                "acl_gate": {
                    "allowed_principals": None,
                    "source": None,
                    "sidecar_path": None,
                    "warnings": [],
                },
            }
        ],
        "near_misses": [
            {
                "doc_id": "b",
                "chunk_id": "b-000000",
                "source_path": "/tmp/b.md",
                "score": 0.42,
                "breakdown": {**breakdown, "reranker_score": 0.42},
            }
        ],
        "excluded_collections": [],
        "embedding_model": "",
        "hyde_applied": False,
        "stage_timings_ms": None,
        "rag_fusion_applied": False,
        "rag_fusion_queries_used": 0,
        "rag_fusion_attempted": False,
        "rag_fusion_failure_reason": None,
        "rag_fusion_sub_queries": None,
        "graph_mode_applied": None,
        "ppr_entities_matched": None,
    }
    resp = ExplainResponse.model_validate(payload)
    dumped = resp.model_dump(mode="json", exclude_none=False)
    assert set(dumped.keys()) == set(payload.keys())
    assert set(dumped["results"][0].keys()) >= set(payload["results"][0].keys())
    assert "text" not in dumped["near_misses"][0]


# ---------------------------------------------------------------------------
# BE-7 — acl_gate on ExplainResult; absent from ExplainNearMiss (C2, S6)
# ---------------------------------------------------------------------------


def test_explain_result_has_acl_gate() -> None:
    """ExplainResult carries acl_gate (non-nullable); ExplainNearMiss does not."""
    assert "acl_gate" in ExplainResult.model_fields
    field_info = ExplainResult.model_fields["acl_gate"]
    # Non-nullable: field must be required (no default) and annotation must be exactly AclGateSchema
    assert field_info.is_required(), "acl_gate must be a required field on ExplainResult"
    assert field_info.annotation is AclGateSchema, (
        "acl_gate annotation must be AclGateSchema, not a Union that could include None"
    )

    assert "acl_gate" not in ExplainNearMiss.model_fields


def test_explain_near_miss_rejects_acl_gate_field() -> None:
    """ExplainNearMiss with extra='forbid' must reject an acl_gate key."""
    with pytest.raises(ValidationError):
        ExplainNearMiss(
            doc_id="d1",
            chunk_id="d1-000000",
            source_path="/tmp/x.md",
            score=0.4,
            breakdown=ExplainResult.from_candidate(_candidate()).breakdown,
            acl_gate={"allowed_principals": None, "source": None, "sidecar_path": None, "warnings": []},
        )


def test_explain_result_from_candidate_builds_gate() -> None:
    """ExplainResult.from_candidate() populates all AclGateSchema fields from provenance."""
    candidate = ScoredSearchCandidate(
        doc_id="doc1",
        chunk_id="doc1-000000",
        text="some text",
        source_path="/tmp/doc1.md",
        score_breakdown=_breakdown(rrf=0.05),
        collection="docs",
        acl=["ns1"],
        acl_source="sidecar",
        acl_sidecar_path="docs/doc1.md.acl",
        acl_warning=["truncated to filename"],
    )
    result = ExplainResult.from_candidate(candidate)

    assert isinstance(result.acl_gate, AclGateSchema)
    assert result.acl_gate.allowed_principals == ["ns1"]
    assert result.acl_gate.source == "sidecar"
    assert result.acl_gate.sidecar_path == "docs/doc1.md.acl"
    assert result.acl_gate.warnings == ["truncated to filename"]


def test_explain_result_from_candidate_builds_gate_null_acl() -> None:
    """acl_gate built even when acl is None (collection_default case)."""
    candidate = ScoredSearchCandidate(
        doc_id="doc2",
        chunk_id="doc2-000000",
        text="open doc",
        source_path="/tmp/doc2.md",
        score_breakdown=_breakdown(),
        collection="docs",
        acl=None,
        acl_source="collection_default",
        acl_sidecar_path=None,
        acl_warning=[],
    )
    result = ExplainResult.from_candidate(candidate)

    assert isinstance(result.acl_gate, AclGateSchema)
    assert result.acl_gate.allowed_principals is None
    assert result.acl_gate.source == "collection_default"
    assert result.acl_gate.sidecar_path is None
    assert result.acl_gate.warnings == []


def test_explain_result_from_candidate_builds_gate_pre_g15() -> None:
    """Pre-G15 candidate (all provenance None/[]) builds acl_gate with null source."""
    candidate = ScoredSearchCandidate(
        doc_id="doc3",
        chunk_id="doc3-000000",
        text="old chunk",
        source_path="/tmp/doc3.md",
        score_breakdown=_breakdown(),
        collection="docs",
        acl=None,
        acl_source=None,
        acl_sidecar_path=None,
        acl_warning=[],
    )
    result = ExplainResult.from_candidate(candidate)

    assert isinstance(result.acl_gate, AclGateSchema)
    assert result.acl_gate.source is None
    assert result.acl_gate.warnings == []


def test_explain_result_from_candidate_coerces_unknown_acl_source() -> None:
    """Unknown acl_source strings are coerced to None, not raised as ValidationError."""
    candidate = ScoredSearchCandidate(
        doc_id="doc4",
        chunk_id="doc4-000000",
        text="chunk",
        source_path="/tmp/doc4.md",
        score_breakdown=_breakdown(),
        collection="docs",
        acl=None,
        acl_source="bogus-unknown-value",
        acl_sidecar_path=None,
        acl_warning=[],
    )
    result = ExplainResult.from_candidate(candidate)
    # Unknown source must be coerced to None, not raise ValidationError
    assert result.acl_gate.source is None


# --- BE-9: the one render from ExplainOutcome, and the request validators on the service normaliser rules ----------


def _gate(
    *,
    principals: list[str] | None = None,
    source: str | None = None,
    sidecar_path: str | None = None,
    warnings: list[str] | None = None,
) -> AclGate:
    return AclGate(allowed_principals=principals, source=source, sidecar_path=sidecar_path, warnings=warnings or [])


def _full_candidate(doc_id: str, *, reranker: float | None) -> ScoredSearchCandidate:
    """A candidate whose every wire field differs from the response default, so a dropped or swapped field fails a test."""
    return replace(
        _candidate(doc_id, f"{doc_id}-000007", rrf=0.02, reranker=reranker, text=f"text of {doc_id}", acl=["ns"], language="de"),
        source_path=f"/srv/{doc_id}.md",
        collection="docs",
        file_type="md",
        indexed_at="2026-01-02T03:04:05Z",
        updated_at="2026-02-03T04:05:06Z",
        ingested_by="http",
        metadata={"k": "v"},
    )


def _outcome(**overrides: object) -> ExplainOutcome:
    fields: dict[str, object] = {
        "rerank": True,
        "routing": None,
        "collection": "docs",
        "acl_filtered": False,
        "results": (),
        "near_misses": (),
        "excluded_collections": (),
        "embedding_model": "m1",
        "hyde_applied": False,
        "stage_timings_ms": None,
        "rag_fusion_applied": False,
        "rag_fusion_queries_used": 0,
        "rag_fusion_attempted": False,
        "rag_fusion_failure_reason": None,
        "rag_fusion_sub_queries": None,
        "graph_mode_applied": None,
        "ppr_entities_matched": None,
    }
    fields.update(overrides)
    return ExplainOutcome(**fields)  # type: ignore[arg-type]


def test_render_maps_every_outcome_field_to_the_response() -> None:
    top = _full_candidate("a", reranker=0.91)
    near = _full_candidate("c", reranker=None)
    outcome = _outcome(
        rerank=False,
        routing=RoutingRecord(
            invoked=True,
            chosen_collection="docs",
            confidence_threshold=0.3,
            chosen_below_threshold=False,
            candidates=(RoutingCandidateRecord("docs", 0.83), RoutingCandidateRecord("other", None)),
        ),
        acl_filtered=True,
        results=(ExplainHit(top, _gate(principals=["gate-ns"], source="sidecar", sidecar_path="a.acl", warnings=["w"])),),
        near_misses=(near,),
        excluded_collections=(ExcludedCollection(name="x", reason="model mismatch"),),
        hyde_applied=True,
        stage_timings_ms={"total": 12.5},
        rag_fusion_applied=True,
        rag_fusion_queries_used=2,
        rag_fusion_attempted=True,
        rag_fusion_failure_reason="boom",
        rag_fusion_sub_queries=(RagFusionSubQueryInfo(variant_index=0, result_count=2, top_doc_ids=["a", "c"]),),
        graph_mode_applied="ppr",
        ppr_entities_matched=4,
    )

    dumped = render_explain_outcome(outcome).model_dump(mode="json")

    assert dumped["rerank"] is False
    assert dumped["collection"] == "docs"
    assert dumped["acl_filtered"] is True
    assert dumped["embedding_model"] == "m1"
    assert dumped["hyde_applied"] is True
    assert dumped["stage_timings_ms"] == {"total": 12.5}
    assert dumped["rag_fusion_applied"] is True
    assert dumped["rag_fusion_queries_used"] == 2
    assert dumped["rag_fusion_attempted"] is True
    assert dumped["rag_fusion_failure_reason"] == "boom"
    assert dumped["rag_fusion_sub_queries"] == [{"variant_index": 0, "result_count": 2, "top_doc_ids": ["a", "c"]}]
    assert dumped["graph_mode_applied"] == "ppr"
    assert dumped["ppr_entities_matched"] == 4
    assert dumped["excluded_collections"] == [{"name": "x", "reason": "model mismatch"}]
    assert dumped["routing"] == {
        "invoked": True,
        "chosen_collection": "docs",
        "confidence_threshold": 0.3,
        "chosen_below_threshold": False,
        "candidates": [
            {"collection": "docs", "centroid_score": 0.83},
            {"collection": "other", "centroid_score": None},
        ],
    }
    (result,) = dumped["results"]
    identity = {
        "chunk_id": "a-000007",
        "source_path": "/srv/a.md",
        "collection": "docs",
        "file_type": "md",
        "indexed_at": "2026-01-02T03:04:05Z",
        "updated_at": "2026-02-03T04:05:06Z",
        "ingested_by": "http",
        "metadata": {"k": "v"},
        "acl": ["ns"],
        "language": "de",
    }
    assert result == {
        **identity,
        "doc_id": "a",
        "text": "text of a",
        "score": 0.91,
        "breakdown": {
            "vector_rank": 1,
            "vector_score": 0.74,
            "vector_score_kind": "distance",
            "fts_rank": 3,
            "fts_score": 4.2,
            "fts_score_kind": "bm25",
            "rrf_score": 0.02,
            "reranker_score": 0.91,
        },
        "graph_provenance": None,
        "acl_gate": {"allowed_principals": ["gate-ns"], "source": "sidecar", "sidecar_path": "a.acl", "warnings": ["w"]},
    }
    (near_miss,) = dumped["near_misses"]
    assert near_miss == {
        **identity,
        "chunk_id": "c-000007",
        "source_path": "/srv/c.md",
        "doc_id": "c",
        "score": 0.02,
        "breakdown": {
            "vector_rank": 1,
            "vector_score": 0.74,
            "vector_score_kind": "distance",
            "fts_rank": 3,
            "fts_score": 4.2,
            "fts_score_kind": "bm25",
            "rrf_score": 0.02,
            "reranker_score": None,
        },
    }


@pytest.mark.parametrize(
    "flag", ["rerank", "acl_filtered", "hyde_applied", "rag_fusion_applied", "rag_fusion_attempted"]
)
def test_render_maps_each_boolean_flag_to_its_own_response_field(flag: str) -> None:
    flags = ["rerank", "acl_filtered", "hyde_applied", "rag_fusion_applied", "rag_fusion_attempted"]
    outcome = _outcome(**{f: f == flag for f in flags})

    dumped = render_explain_outcome(outcome).model_dump(mode="json")

    assert {f: dumped[f] for f in flags} == {f: f == flag for f in flags}


def test_render_keeps_empty_collections_and_the_order_of_several_items() -> None:
    tops = tuple(ExplainHit(_full_candidate(d, reranker=0.5), _gate()) for d in ("b", "a", "c"))
    nears = tuple(_full_candidate(d, reranker=None) for d in ("z", "y"))
    excluded = (ExcludedCollection(name="q", reason="r1"), ExcludedCollection(name="p", reason="r2"))
    routing = RoutingRecord(
        invoked=True,
        chosen_collection="docs",
        confidence_threshold=0.3,
        chosen_below_threshold=False,
        candidates=(RoutingCandidateRecord("y", 0.1), RoutingCandidateRecord("x", 0.9)),
    )

    dumped = render_explain_outcome(
        _outcome(results=tops, near_misses=nears, excluded_collections=excluded, routing=routing, rag_fusion_sub_queries=())
    ).model_dump(mode="json")

    assert [r["doc_id"] for r in dumped["results"]] == ["b", "a", "c"]
    assert [n["doc_id"] for n in dumped["near_misses"]] == ["z", "y"]
    assert [e["name"] for e in dumped["excluded_collections"]] == ["q", "p"]
    assert [c["collection"] for c in dumped["routing"]["candidates"]] == ["y", "x"]
    assert dumped["rag_fusion_sub_queries"] == []
    empty = render_explain_outcome(_outcome()).model_dump(mode="json")
    assert (empty["results"], empty["near_misses"], empty["excluded_collections"]) == ([], [], [])


def test_render_keeps_nulls_and_leaves_stage_timings_none_when_off() -> None:
    top = _candidate("a", "a-000000")
    outcome = _outcome(results=(ExplainHit(top, _gate()),))

    response = render_explain_outcome(outcome)
    dumped = response.model_dump(mode="json")

    assert response.stage_timings_ms is None
    assert dumped["stage_timings_ms"] is None
    assert dumped["routing"] is None
    assert dumped["rag_fusion_sub_queries"] is None
    assert dumped["graph_mode_applied"] is None
    assert dumped["ppr_entities_matched"] is None
    assert dumped["results"][0]["breakdown"]["reranker_score"] is None
    assert dumped["results"][0]["acl_gate"]["allowed_principals"] is None


def test_render_keeps_a_graph_provenance_on_the_result() -> None:
    prov = GraphProvenance(steps=[TraversalStep(entity="e", entity_id="e1", relationship="rel")])
    top = replace(_candidate("a", "a-000000"), graph_provenance=prov)

    dumped = render_explain_outcome(_outcome(results=(ExplainHit(top, _gate()),))).model_dump(mode="json")

    assert dumped["results"][0]["graph_provenance"] == {
        "steps": [{"entity": "e", "entity_id": "e1", "relationship": "rel", "community_id": None, "chunk_id": None}]
    }


def _errors(**payload: object) -> list[dict[str, object]]:
    with pytest.raises(ValidationError) as excinfo:
        ExplainRequest(**payload)  # type: ignore[arg-type]
    return [{k: e[k] for k in ("type", "loc", "msg", "input")} for e in excinfo.value.errors()]


def test_request_validators_use_the_normaliser_texts_and_keep_the_framework_422_list() -> None:
    both = {"query": "q", "collection": "a", "collections": ["b"]}
    assert _errors(**both) == [
        {"type": "value_error", "loc": (), "msg": "Value error, supply either collection or collections, not both", "input": both}
    ]
    no_rerank = {"query": "q", "collections": ["a", "b"], "rerank": False}
    assert _errors(**no_rerank) == [
        {"type": "value_error", "loc": (), "msg": "Value error, reranking cannot be disabled for multi-collection search in v1", "input": no_rerank}
    ]
    assert _errors(query="  ") == [
        {"type": "value_error", "loc": ("query",), "msg": "Value error, query must not be empty", "input": "  "}
    ]
    assert _errors(query="q", collection=" ") == [
        {"type": "value_error", "loc": ("collection",), "msg": "Value error, collection must not be empty", "input": " "}
    ]
    assert _errors(query="q", collections=[]) == [
        {"type": "value_error", "loc": ("collections",), "msg": "Value error, collections must not be empty", "input": []}
    ]
    assert _errors(query="q", collections=["a", " "]) == [
        {
            "type": "value_error",
            "loc": ("collections",),
            "msg": "Value error, collection names must not be empty or whitespace",
            "input": ["a", " "],
        }
    ]
    # A field fault suppresses the model rule: only the query error is listed, as the framework always did.
    mixed = _errors(query=" ", collection="a", collections=["b"])
    assert [e["loc"] for e in mixed] == [("query",)]
    # Framework rules the model keeps itself: no normaliser text, and both field errors are listed before the model rule.
    assert [e["loc"] for e in _errors(query="q", top_k=0, graph_mode="bogus")] == [("top_k",), ("graph_mode",)]


def test_request_validators_strip_and_dedupe_like_the_normaliser() -> None:
    request = ExplainRequest(query="  q  ", collections=[" a", "b", "a "])
    assert request.query == "q"
    assert request.collections == ["a", "b"]
    assert request.collection is None
    assert ExplainRequest(query="q", collection=" a ").collection == "a"
    assert ExplainRequest(query="q").collections is None
