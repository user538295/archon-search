"""FE-2 (interface-parity 03-EXPL, S38): the human output of ``archon-search explain``."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

from archon_search.cli.explain import explain

_POST = "archon_search.cli.explain.httpx.post"


def _breakdown(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "vector_rank": 2,
        "vector_score": 0.15,
        "vector_score_kind": "distance",
        "fts_rank": None,
        "fts_score": None,
        "fts_score_kind": None,
        "rrf_score": 0.0312,
        "reranker_score": None,
    }
    return {**base, **extra}


def _body(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "rerank": True,
        "routing": None,
        "collection": "docs",
        "acl_filtered": False,
        "results": [],
        "near_misses": [],
        "excluded_collections": [],
    }
    return {**base, **extra}


def _result(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "collection": "docs",
        "source_path": "a.md",
        "text": "alpha text",
        "score": 0.5,
        "breakdown": _breakdown(),
        "acl_gate": {"secret": "gate"},
    }
    return {**base, **extra}


def _run(payload: dict[str, Any]):
    with patch(_POST, return_value=httpx.Response(200, json=payload)):
        return CliRunner().invoke(explain, ["q", "--api-key", "k"])


def test_explain_human_prints_each_result_with_an_indented_breakdown() -> None:
    result = _run(
        _body(
            results=[_result(graph_provenance={"steps": []}, breakdown=_breakdown(fts_rank=1, fts_score=3.0, fts_score_kind="bm25"))],
            stage_timings_ms={"embed": 1.0},
            rag_fusion_sub_queries=[{"variant_index": 0, "result_count": 1, "top_doc_ids": ["d"]}],
        )
    )

    lines = result.stdout.splitlines()
    assert result.exit_code == 0
    assert lines[0] == "1.  0.5000  docs  a.md  alpha text"
    assert lines[1] == "    vector rank=2 score=0.1500 distance | fts rank=1 score=3.0000 bm25 | rrf=0.0312 | reranker=-"
    for json_only in ("gate", "steps", "embed", "top_doc_ids"):
        assert json_only not in result.stdout


def test_explain_human_prints_a_null_part_as_a_dash_and_leaves_out_a_null_kind() -> None:
    result = _run(_body(results=[_result()]))

    assert result.stdout.splitlines()[1] == (
        "    vector rank=2 score=0.1500 distance | fts rank=- score=- | rrf=0.0312 | reranker=-"
    )


def test_explain_human_renders_near_misses_without_text() -> None:
    near = {"collection": "docs", "source_path": "b.md", "score": 0.1, "breakdown": _breakdown(reranker_score=0.9)}

    result = _run(_body(results=[_result()], near_misses=[near]))

    lines = result.stdout.splitlines()
    at = lines.index("Near misses:")
    assert lines[at + 1] == "  2.  0.1000  docs  b.md"
    assert lines[at + 2].startswith("      vector rank=2")
    assert lines[at + 2].endswith("reranker=0.9000")


def test_explain_human_prints_routing_and_excluded_sections_on_stdout_only() -> None:
    routing = {
        "invoked": True,
        "chosen_collection": "docs",
        "confidence_threshold": 0.35,
        "chosen_below_threshold": True,
        "candidates": [
            {"collection": "docs", "centroid_score": 0.8},
            {"collection": "wiki", "centroid_score": None},
        ],
    }

    result = _run(_body(routing=routing, excluded_collections=[{"name": "old", "reason": "not_found"}]))

    assert result.exit_code == 0
    assert result.stderr == ""
    assert result.stdout.splitlines() == [
        "No results found.",
        "Routing: chose docs (threshold 0.3500, below threshold: yes)",
        "  docs  0.8000",
        "  wiki  -",
        "Excluded collections:",
        "  old: not_found",
    ]


def test_explain_human_prints_sections_in_a_fixed_order_with_the_failure_reason_and_flags() -> None:
    routing = {"chosen_collection": "docs", "confidence_threshold": 0.5, "candidates": []}
    near = {"collection": "docs", "source_path": "b.md", "score": 0.1}

    result = _run(
        _body(
            rerank=False,
            hyde_applied=True,
            rag_fusion_applied=True,
            graph_mode_applied="local",
            acl_filtered=True,
            results=[_result(breakdown=None)],
            routing=routing,
            near_misses=[near],
            excluded_collections=[{"name": "old", "reason": "not_found"}],
            rag_fusion_failure_reason="llm down",
        )
    )

    assert result.stdout.splitlines() == [
        "1.  0.5000  docs  a.md  alpha text",
        "Routing: chose docs (threshold 0.5000, below threshold: no)",
        "Near misses:",
        "  2.  0.1000  docs  b.md",
        "Excluded collections:",
        "  old: not_found",
        "RAG Fusion failed: llm down",
        "Applied: no rerank, hyde, rag-fusion, graph-mode=local, acl-filtered",
    ]


def test_explain_human_prints_no_results_found_and_still_prints_the_sections() -> None:
    routing = {"chosen_collection": "docs", "confidence_threshold": 0.5, "candidates": []}
    near = {"collection": "docs", "source_path": "b.md", "score": 0.1}

    result = _run(
        _body(
            routing=routing,
            near_misses=[near],
            excluded_collections=[{"name": "old", "reason": "not_found"}],
            hyde_applied=True,
        )
    )

    assert result.stdout.splitlines() == [
        "No results found.",
        "Routing: chose docs (threshold 0.5000, below threshold: no)",
        "Near misses:",
        "  1.  0.1000  docs  b.md",
        "Excluded collections:",
        "  old: not_found",
        "Applied: hyde",
    ]


def test_explain_human_prints_nothing_extra_when_nothing_applies() -> None:
    result = _run(_body(results=[_result(breakdown=None)]))

    assert result.stdout.splitlines() == ["1.  0.5000  docs  a.md  alpha text"]


def test_explain_human_cleans_control_characters_in_every_server_string() -> None:
    routing = {
        "chosen_collection": "do\x1bcs",
        "confidence_threshold": 0.35,
        "candidates": [{"collection": "wi\nki", "centroid_score": 0.1}],
    }
    near = {
        "collection": "c\x1b",
        "source_path": "p\nq",
        "score": 0.1,
        "breakdown": _breakdown(vector_score_kind="d\x1b", fts_score_kind="b\x1b"),
    }

    result = _run(
        _body(
            routing=routing,
            near_misses=[near],
            results=[_result(collection="r\x1b", source_path="s\nt", text="x\x1by", breakdown=_breakdown(vector_score_kind="k\x1b"))],
            excluded_collections=[{"name": "n\x1b", "reason": "r\nx"}],
            rag_fusion_failure_reason="f\x1b",
            graph_mode_applied="g\x1b",
        )
    )

    assert result.stdout.splitlines() == [
        "1.  0.5000  r   s t  x y",
        "    vector rank=2 score=0.1500 k | fts rank=- score=- | rrf=0.0312 | reranker=-",
        "Routing: chose do cs (threshold 0.3500, below threshold: no)",
        "  wi ki  0.1000",
        "Near misses:",
        "  2.  0.1000  c   p q",
        "      vector rank=2 score=0.1500 d | fts rank=- score=- b | rrf=0.0312 | reranker=-",
        "Excluded collections:",
        "  n: r x",
        "RAG Fusion failed: f",
        "Applied: graph-mode=g",
    ]


@pytest.mark.parametrize(
    "payload",
    [
        _body(results=[_result(breakdown="x")]),
        _body(results=[_result(breakdown=[])]),
        _body(results=[_result(breakdown=_breakdown(rrf_score="high"))]),
        _body(results=[_result(breakdown=_breakdown(rrf_score=True))]),
        _body(results=[_result(breakdown=_breakdown(vector_score=10**400))]),
        _body(results=[_result(breakdown=_breakdown(fts_score="x"))]),
        _body(results=[_result(breakdown=_breakdown(reranker_score="x"))]),
        _body(results=[_result(breakdown=_breakdown(vector_rank="first"))]),
        _body(results=[_result(breakdown=_breakdown(fts_rank=True))]),
        _body(results=[_result(breakdown=_breakdown(vector_score_kind=5))]),
        _body(results=[_result(collection=None)]),
        _body(results=[_result(source_path=["a"])]),
        _body(near_misses="x"),
        _body(near_misses=[{"score": "x"}]),
        _body(near_misses=[{"score": 0.1, "collection": {"a": 1}}]),
        _body(routing="x"),
        _body(routing={"candidates": "x"}),
        _body(routing={"candidates": [{"centroid_score": "x"}]}),
        _body(routing={"candidates": [{"collection": 5}]}),
        _body(routing={"confidence_threshold": "x"}),
        _body(routing={"chosen_collection": 5}),
        _body(routing={"chosen_below_threshold": "no"}),
        _body(excluded_collections=["x"]),
        _body(excluded_collections=[{"name": 5}]),
        _body(excluded_collections=[{"name": "a", "reason": {"x": 1}}]),
        _body(hyde_applied="false"),
        _body(acl_filtered="yes"),
        _body(rag_fusion_failure_reason=["x"]),
        _body(graph_mode_applied=5),
    ],
)
def test_explain_human_exits_one_for_an_ill_shaped_nested_body(payload: dict[str, Any]) -> None:
    result = _run(payload)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "Error: server returned unexpected response" in result.stderr


def test_explain_human_accepts_null_lists_null_breakdown_and_null_parts() -> None:
    result = _run(_body(results=[_result(breakdown=None)], near_misses=None, excluded_collections=None))

    assert result.exit_code == 0
    assert result.stdout.splitlines() == ["1.  0.5000  docs  a.md  alpha text"]
