"""``ExplainCommand`` and its normaliser: REST's effective check order, REST's exact strings, routing when no collection is given."""
from __future__ import annotations

from dataclasses import fields, replace
from typing import Any

import pytest

from archon_search.server.schemas import ExplainRequest
from archon_search.services.explain_command import (
    ExplainCommand,
    check_explain_selection,
    normalize_explain_command,
)
from archon_search.services.service_error import (
    ServiceError,
    ServiceErrorKind,
    fanout_exceeded_detail,
    top_k_exceeded_detail,
)

_MAX_FANOUT = 3
_TOP_K_MAX = 20
_NO_RERANK_DETAIL = "reranking cannot be disabled for multi-collection search in v1"


def _command(**overrides: Any) -> ExplainCommand:
    return replace(ExplainCommand(query="q"), **overrides)


def _normalize(command: ExplainCommand, *, graph_enabled: bool = True) -> ExplainCommand:
    return normalize_explain_command(command, max_fanout=_MAX_FANOUT, top_k_max=_TOP_K_MAX, graph_enabled=graph_enabled)


def _failure(command: ExplainCommand, *, graph_enabled: bool = True) -> ServiceError:
    with pytest.raises(ServiceError) as caught:
        _normalize(command, graph_enabled=graph_enabled)
    return caught.value


def test_explain_command_defaults_match_rest() -> None:
    command = ExplainCommand(query="q")
    assert (command.collection, command.collections, command.top_k, command.rerank) == (None, None, 5, True)
    assert (command.hyde, command.rag_fusion, command.graph_mode, command.scope_filter) == (False, False, None, None)


def test_explain_command_carries_exactly_the_rest_request_fields() -> None:
    assert {field.name for field in fields(ExplainCommand)} == set(ExplainRequest.model_fields)


def test_neither_collection_nor_collections_is_valid_and_means_routing() -> None:
    normalized = _normalize(_command())
    assert normalized.collection is None
    assert normalized.collections is None


def test_explain_normaliser_validation_order_is_rest_effective_order() -> None:
    everything_wrong = _command(
        query=" ",
        collection=" ",
        collections=(),
        top_k=0,
        graph_mode="bogus",
        rerank=False,
        scope_filter="*",
    )
    assert _failure(everything_wrong).detail == "query must not be empty"
    steps: list[tuple[dict[str, Any], ServiceErrorKind, str | None]] = [
        ({"collection": " ", "collections": (), "top_k": 0}, ServiceErrorKind.VALIDATION, "collection must not be empty"),
        ({"collections": (), "top_k": 0}, ServiceErrorKind.VALIDATION, "collections must not be empty"),
        ({"top_k": 0, "graph_mode": "bogus", "collection": "a", "collections": ("b",)}, ServiceErrorKind.VALIDATION, "top_k must be at least 1"),
        ({"graph_mode": "bogus", "collection": "a", "collections": ("b",)}, ServiceErrorKind.INVALID_GRAPH_MODE, None),
        ({"collection": "a", "collections": ("b", "c"), "rerank": False}, ServiceErrorKind.VALIDATION, "supply either collection or collections, not both"),
        ({"collections": ("a", "b"), "rerank": False, "top_k": 99, "scope_filter": "*"}, ServiceErrorKind.VALIDATION, _NO_RERANK_DETAIL),
        ({"collections": ("a", "b", "c", "d"), "rerank": False}, ServiceErrorKind.VALIDATION, _NO_RERANK_DETAIL),
        ({"collections": ("a", "b", "c", "d"), "top_k": 99}, ServiceErrorKind.VALIDATION, fanout_exceeded_detail(_MAX_FANOUT)),
        ({"top_k": 99, "scope_filter": "*"}, ServiceErrorKind.VALIDATION, top_k_exceeded_detail(99, _TOP_K_MAX)),
    ]
    for overrides, kind, detail in steps:
        error = _failure(_command(**overrides))
        assert error.kind is kind, overrides
        if detail is not None:
            assert error.detail == detail, overrides


def test_explain_normaliser_rejects_blank_query_empty_list_blank_name_and_both_collection_keys() -> None:
    assert _normalize(_command(query="  padded  ")).query == "padded"
    assert _failure(_command(query="  ")).detail == "query must not be empty"
    assert _failure(_command(collection="  ")).detail == "collection must not be empty"
    assert _failure(_command(collections=())).detail == "collections must not be empty"
    assert _failure(_command(collections=("a", " "))).detail == "collection names must not be empty or whitespace"
    error = _failure(_command(collection="a", collections=("b",)))
    assert (error.kind, error.detail) == (ServiceErrorKind.VALIDATION, "supply either collection or collections, not both")


def test_explain_normaliser_dedupes_names_and_applies_top_k_default_five_and_the_shared_limit_texts() -> None:
    normalized = _normalize(_command(collections=(" a ", "b", "a", "b ")))
    assert normalized.collections == ("a", "b")
    assert normalized.top_k == 5
    assert _normalize(_command(collection=" docs ")).collection == "docs"
    assert _failure(_command(top_k=0)).detail == "top_k must be at least 1"
    assert _failure(_command(top_k=_TOP_K_MAX + 1)).detail == top_k_exceeded_detail(_TOP_K_MAX + 1, _TOP_K_MAX)
    assert _normalize(_command(top_k=_TOP_K_MAX)).top_k == _TOP_K_MAX
    assert _failure(_command(collections=("a", "b", "c", "d"))).detail == fanout_exceeded_detail(_MAX_FANOUT)
    assert _normalize(_command(collections=("a", "b", "c", "a"))).collections == ("a", "b", "c")


def test_explain_normaliser_rejects_no_rerank_with_several_collections_and_every_graph_mode_rule() -> None:
    assert _failure(_command(collections=("a", "b"), rerank=False)).detail == _NO_RERANK_DETAIL
    assert _normalize(_command(collections=("a", "a"), rerank=False)).collections == ("a",)
    assert _normalize(_command(collection="a", rerank=False)).rerank is False

    assert _failure(_command(collection="a", scope_filter="*", graph_mode="local")).kind is ServiceErrorKind.INVALID_SCOPE_FILTER
    assert _failure(_command(collection="a", scope_filter="user:*", graph_mode="local")).kind is (
        ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE
    )
    assert _failure(_command(collection="a", graph_mode="bogus")).kind is ServiceErrorKind.INVALID_GRAPH_MODE
    assert _failure(_command(collection="a", graph_mode="local"), graph_enabled=False).kind is ServiceErrorKind.GRAPH_DISABLED
    one_name = _failure(_command(collections=("a",), graph_mode="naive"))
    assert one_name.kind is ServiceErrorKind.GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED
    assert _failure(_command(collections=("a", "b"), graph_mode="local"), graph_enabled=False).kind is ServiceErrorKind.GRAPH_DISABLED
    assert _normalize(_command(collection="a", graph_mode="ppr")).graph_mode == "ppr"
    assert _normalize(_command(graph_mode="local")).collection is None


def test_explain_normaliser_graph_rules_run_in_rest_handler_order_with_rest_texts() -> None:
    scope_and_graph = {"scope_filter": "user:*", "graph_mode": "local"}
    error = _failure(_command(collections=("a",), **scope_and_graph), graph_enabled=False)
    assert (error.kind, error.detail) == (
        ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE,
        "scope_filter is not supported with graph_mode",
    )
    error = _failure(_command(collections=("a",), graph_mode="local"), graph_enabled=False)
    assert (error.kind, error.detail) == (
        ServiceErrorKind.GRAPH_DISABLED,
        "graph_mode requires [graph] enabled=true in server config",
    )
    error = _failure(_command(graph_mode="bogus"), graph_enabled=False)
    assert error.kind is ServiceErrorKind.INVALID_GRAPH_MODE
    assert error.detail == "graph_mode must be one of ['naive', 'local', 'global', 'ppr']"
    error = _failure(_command(collections=("a",), graph_mode="naive"))
    assert error.detail == "graph_mode is not supported with multi-collection fanout; use a single collection"
    assert _normalize(_command(top_k=1)).top_k == 1


def test_check_explain_selection_runs_the_two_model_rules_in_order() -> None:
    assert check_explain_selection(None, None, rerank=True) is None
    assert check_explain_selection("a", None, rerank=False) is None
    assert check_explain_selection(None, ("a",), rerank=False) is None
    with pytest.raises(ServiceError) as both:
        check_explain_selection("a", ("b", "c"), rerank=False)
    assert both.value.detail == "supply either collection or collections, not both"
    with pytest.raises(ServiceError) as no_rerank:
        check_explain_selection(None, ("a", "b"), rerank=False)
    assert no_rerank.value.detail == _NO_RERANK_DETAIL
