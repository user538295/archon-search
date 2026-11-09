"""FE-1 (interface-parity 03-EXPL, S37, S39, S42, S53): the ``archon-search explain`` command core.

The unit tests patch ``httpx.post`` of ``archon_search.cli.explain`` and read the request the command builds; error
shapes are real ``httpx.Response`` objects of the shape the REST route sends.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

from archon_search.cli._helpers import _error_message
from archon_search.cli.explain import explain
from archon_search.constants import CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS

_POST = "archon_search.cli.explain.httpx.post"
_PROBE = "archon_search.cli._helpers.httpx.get"
_LOAD_KEY = "archon_search.cli._helpers.load_key"
_UNEXPECTED = "Error: server returned unexpected response"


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


def _ok(payload: Any = None) -> httpx.Response:
    return httpx.Response(200, json=_body() if payload is None else payload)


def _run(args: list[str], resp: httpx.Response | None = None):
    with patch(_POST, return_value=resp or _ok()) as post:
        result = CliRunner().invoke(explain, [*args, "--api-key", "k"])
    return result, post


def test_explain_body_collection_keys_follow_the_number_of_collection_flags() -> None:
    _, none = _run(["q"])
    _, one = _run(["q", "--collection", "docs"])
    _, several = _run(["q", "--collection", "docs", "--collection", "wiki"])

    assert none.call_args.kwargs["json"] == {"query": "q"}
    assert one.call_args.kwargs["json"] == {"query": "q", "collection": "docs"}
    assert several.call_args.kwargs["json"] == {"query": "q", "collections": ["docs", "wiki"]}
    assert none.call_args.args[0].endswith("/explain")
    assert none.call_args.kwargs["timeout"] == CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS


@pytest.mark.parametrize(
    ("args", "sent"),
    [
        (["--top-k", "0"], {"top_k": 0}),
        (["--top-k", "3"], {"top_k": 3}),
        (["--no-rerank"], {"rerank": False}),
        (["--hyde"], {"hyde": True}),
        (["--rag-fusion"], {"rag_fusion": True}),
        (["--graph-mode", "bogus"], {"graph_mode": "bogus"}),
        (["--scope-filter", "user:alice*"], {"scope_filter": "user:alice*"}),
    ],
)
def test_explain_sends_top_k_rerank_and_flags_only_when_given(args: list[str], sent: dict[str, Any]) -> None:
    _, bare = _run(["q"])
    _, given = _run(["q", *args])

    assert bare.call_args.kwargs["json"] == {"query": "q"}
    assert given.call_args.kwargs["json"] == {"query": "q", **sent}


def test_explain_no_rerank_is_a_plain_flag_and_rerank_is_not_an_option() -> None:
    (option,) = (opt for opt in explain.params if opt.name == "no_rerank")

    assert option.opts == ["--no-rerank"]
    assert option.secondary_opts == []
    assert option.is_flag
    result, post = _run(["q", "--rerank"])
    assert result.exit_code == 2
    post.assert_not_called()


def test_explain_json_prints_the_rest_body_sorted_with_clean_stderr() -> None:
    payload = _body(results="not a list", zeta=1, alpha=2)

    result, _ = _run(["q", "--json"], _ok(payload))

    assert result.exit_code == 0, result.output
    assert result.stdout == json.dumps(payload, indent=2, sort_keys=True) + "\n"
    assert result.stderr == ""


def _answer(status: int, *, json: Any = None, text: str | None = None, headers: dict[str, str] | None = None):
    if text is not None:
        return httpx.Response(status, text=text, headers={"content-type": "text/plain", **(headers or {})})
    if json is not None:
        return httpx.Response(status, json=json, headers=headers)
    return httpx.Response(status, headers=headers)


@pytest.mark.parametrize(
    ("resp", "expected"),
    [
        (
            _answer(422, json={"detail": [{"loc": ["body", "top_k"], "msg": "Input should be greater than 0"}]}),
            "Error: top_k: Input should be greater than 0\n",
        ),
        (
            _answer(422, json={"detail": {"code": "graph_communities_not_built", "message": "build them"}}),
            "Error: build them\n",
        ),
        (
            _answer(422, json={"detail": "scope_filter is not supported with graph_mode"}),
            "Error: scope_filter is not supported with graph_mode\n",
        ),
        (
            _answer(400, json={"detail": {"code": "invalid_scope_filter", "message": "bad scope"}}),
            "Error: bad scope\n",
        ),
        (_answer(404, json={"detail": "collection not found"}), "Error: collection not found\n"),
        (
            _answer(503, json={"detail": "embedder not ready"}, headers={"Retry-After": "30"}),
            "Error: embedder not ready (retry after 30s)\n",
        ),
        (_answer(504, json={"detail": "Search timed out"}), "Error: Search timed out\n"),
        (_answer(500, json={"detail": "docs error: RuntimeError"}), "Error: docs error: RuntimeError\n"),
        (_answer(500, text="Internal Server Error"), "Error: Internal Server Error\n"),
        (_answer(401), None),
    ],
)
def test_explain_prints_a_clear_error_for_every_rest_shape(resp: httpx.Response, expected: str | None) -> None:
    result, _ = _run(["q"], resp)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == (expected if expected is not None else _error_message(resp) + "\n")
    if expected is None:
        assert "API key" in result.stderr


@pytest.mark.parametrize(
    "resp",
    [
        httpx.Response(200, json=["x"]),
        httpx.Response(200, text="not json"),
        _ok(_body(results=[1])),
        _ok(_body(results=[{"score": "high"}])),
        _ok(_body(excluded_collections="nope")),
    ],
    ids=["not-an-object", "not-json", "results-not-objects", "score-not-a-number", "excluded-not-a-list"],
)
def test_explain_prints_a_clear_error_for_an_unexpected_response_shape(resp: httpx.Response) -> None:
    result, _ = _run(["q"], resp)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr.startswith(_UNEXPECTED)


def test_explain_json_is_checked_before_the_shape_problem_and_human_mode_is_not() -> None:
    payload = _body(excluded_collections="nope")

    as_json, _ = _run(["q", "--json"], _ok(payload))
    human, _ = _run(["q"], _ok(payload))

    assert as_json.exit_code == 0
    assert human.exit_code == 1
    assert "excluded_collections" in human.stderr


def test_explain_human_mode_tolerates_null_lists_and_prints_the_result_lines() -> None:
    results = [
        {"score": 0.9, "collection": "docs", "source_path": "/p/a.md", "text": "first"},
        {"score": 0.5, "collection": "wiki", "source_path": "/p/b.md", "text": "second"},
    ]

    full, _ = _run(["q"], _ok(_body(results=results)))
    empty, _ = _run(["q"], _ok(_body(results=None, excluded_collections=None)))

    assert full.exit_code == 0, full.output
    assert [line.split("  ") for line in full.stdout.splitlines()] == [
        ["1.", "0.9000", "docs", "/p/a.md", "first"],
        ["2.", "0.5000", "wiki", "/p/b.md", "second"],
    ]
    assert empty.exit_code == 0
    assert empty.stdout == "No results found.\n"


def test_explain_honours_api_url_and_api_key() -> None:
    with patch(_POST, return_value=_ok()) as post:
        result = CliRunner().invoke(explain, ["q", "--api-url", "http://example.test:9/", "--api-key", "secret"])

    assert result.exit_code == 0, result.output
    assert post.call_args.args[0] == "http://example.test:9/explain"
    assert post.call_args.kwargs["headers"] == {"Authorization": "Bearer secret"}


def test_explain_connection_refused_and_missing_key_print_the_shared_messages_and_exit_1() -> None:
    with patch(_PROBE, side_effect=httpx.ConnectError("refused")), patch(
        _POST, side_effect=httpx.ConnectError("refused")
    ):
        refused = CliRunner().invoke(explain, ["q", "--api-key", "k", "--api-url", "http://h:1"])
    with patch(_LOAD_KEY, return_value=None), patch(_POST) as post:
        no_key = CliRunner().invoke(explain, ["q"])

    assert refused.exit_code == 1
    assert refused.stderr == "archon-search serve is not running. Start it first with: archon-search serve\n"
    assert no_key.exit_code == 1
    assert "No API key found. Pass --api-key" in no_key.stderr
    post.assert_not_called()
