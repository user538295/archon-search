"""FE-2 (interface-parity 02-SEARCH-WITH-CONTEXT, S35, S37, S38): the ``search-with-context`` command core.

The command is invoked directly here (not through ``main``), so the tests invoke the click command object directly with a
patched ``httpx.post`` of ``archon_search.cli.search_with_context``.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

from archon_search.cli.search_with_context import search_with_context
from archon_search.constants import (
    CLI_SEARCH_REQUEST_TIMEOUT_SECONDS,
    SEARCH_TIMEOUT_SECONDS,
)
from archon_search.embedder_cache import EMBEDDER_NOT_READY_DETAIL
from archon_search.services.service_error import RETRY_AFTER_SECONDS

_POST = "archon_search.cli.search_with_context.httpx.post"
_PROBE = "archon_search.cli._helpers.httpx.get"
_LOAD_KEY = "archon_search.cli._helpers.load_key"
_BASE_ARGS = ["q", "--collection", "docs", "--api-key", "k"]


def _answer(status: int, *, json: Any = None, text: str | None = None, headers: dict[str, str] | None = None):
    if text is not None:
        return httpx.Response(status, text=text, headers={"content-type": "text/plain", **(headers or {})})
    if json is not None:
        return httpx.Response(status, json=json, headers=headers)
    return httpx.Response(status, headers=headers)


def _run(resp: Any = None, *, args: list[str] | None = None, side_effect: Exception | None = None):
    argv = _BASE_ARGS if args is None else args
    with patch(_POST, return_value=resp, side_effect=side_effect) as post:
        result = CliRunner().invoke(search_with_context, argv)
    result.post = post  # type: ignore[attr-defined]
    return result


def _sent_body(args: list[str]) -> dict:
    result = _run(_answer(200, json={"results": []}), args=args)
    assert result.exit_code == 0, result.output
    return result.post.call_args.kwargs["json"]  # type: ignore[attr-defined]


def test_swc_body_carries_collection_query_and_only_the_options_given() -> None:
    assert _sent_body(_BASE_ARGS) == {"query": "q", "collection": "docs"}
    assert _sent_body([*_BASE_ARGS, "--context-window", "0"])["context_window"] == 0
    assert _sent_body([*_BASE_ARGS, "--context-window", "-1"])["context_window"] == -1
    full = _sent_body(
        [
            *_BASE_ARGS,
            "--context-window", "2",
            "--top-k", "7",
            "--file-type", "md",
            "--source-path-prefix", "/a",
            "--source-path-glob", "*.md",
            "--indexed-after", "2026-01-01",
            "--indexed-before", "2026-02-01",
            "--language", "en",
            "--include-metadata",
            "--hyde",
            "--rag-fusion",
            "--scope-filter", "user:a*",
            "--acl-context",
        ]
    )  # fmt: skip
    assert full == {
        "query": "q",
        "collection": "docs",
        "context_window": 2,
        "top_k": 7,
        "filters": {
            "file_type": "md",
            "source_path_prefix": "/a",
            "source_path_glob": "*.md",
            "indexed_after": "2026-01-01",
            "indexed_before": "2026-02-01",
            "language": "en",
        },
        "include_metadata": True,
        "hyde": True,
        "rag_fusion": True,
        "scope_filter": "user:a*",
        "acl_context": True,
    }
    assert "collections" not in full and "graph_mode" not in full


def test_swc_request_goes_to_search_with_context_with_the_bearer_header_and_the_search_timeout_constant() -> None:
    result = _run(_answer(200, json={"results": []}), args=[*_BASE_ARGS, "--api-url", "http://h:1/"])

    (url,), kwargs = result.post.call_args  # type: ignore[attr-defined]
    assert url == "http://h:1/search-with-context"
    assert kwargs["headers"] == {"Authorization": "Bearer k"}
    assert kwargs["timeout"] == CLI_SEARCH_REQUEST_TIMEOUT_SECONDS
    assert CLI_SEARCH_REQUEST_TIMEOUT_SECONDS > SEARCH_TIMEOUT_SECONDS


def test_swc_json_prints_the_rest_body_sorted_with_indent_2_and_nothing_on_stderr_even_with_an_expansion_warning() -> None:
    body = {"results": [{"result": {"score": 1.0}, "context_before": [], "context_after": []}], "expansion_warning": "w"}
    shown = _run(_answer(200, json=body), args=[*_BASE_ARGS, "--json"])
    wrong = {"results": "oops", "b": 1, "a": 2}
    unchanged = _run(_answer(200, json=wrong), args=[*_BASE_ARGS, "--json"])

    assert shown.exit_code == 0
    assert shown.stdout == json.dumps(body, indent=2, sort_keys=True) + "\n"
    assert shown.stderr == ""
    assert unchanged.exit_code == 0
    assert unchanged.stdout == json.dumps(wrong, indent=2, sort_keys=True) + "\n"
    assert unchanged.stderr == ""


@pytest.mark.parametrize(
    ("resp", "shown"),
    [
        pytest.param(
            _answer(400, json={"detail": {"code": "invalid_scope_filter", "message": "scope filter is not valid"}}),
            "scope filter is not valid",
            id="400-coded",
        ),
        pytest.param(_answer(404, json={"detail": "collection not found"}), "collection not found", id="404"),
        pytest.param(
            _answer(422, json={"detail": "context_window must be in [0, 5]; got 9"}),
            "context_window must be in [0, 5]; got 9",
            id="422-string",
        ),
        pytest.param(
            _answer(
                422,
                json={"detail": [{"loc": ["body", "query"], "msg": "Value error, query must not be empty", "type": "x"}]},
            ),
            "query must not be empty",
            id="422-list",
        ),
        pytest.param(
            _answer(
                503,
                json={"detail": EMBEDDER_NOT_READY_DETAIL},
                headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
            ),
            f"{EMBEDDER_NOT_READY_DETAIL} (retry after {RETRY_AFTER_SECONDS}s)",
            id="503-retry-after",
        ),
        pytest.param(_answer(504, json={"detail": "Search timed out"}), "Search timed out", id="504"),
        pytest.param(_answer(500, text="Internal Server Error"), "Internal Server Error", id="500-plain"),
        pytest.param(
            _answer(401),
            "the server rejected the API key. Check --api-key, ARCHON_SEARCH_API_KEY or the key file.",
            id="401-bare",
        ),
    ],
)
def test_swc_every_rest_error_shape_connect_failure_and_missing_key_exits_1_with_a_message(
    resp: httpx.Response, shown: str
) -> None:
    result = _run(resp)

    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    assert result.stderr == f"Error: {shown}\n"


@pytest.mark.parametrize(
    "resp",
    [
        pytest.param(_answer(200, text="not json"), id="200-not-json"),
        pytest.param(_answer(200, json=[1]), id="200-not-object"),
    ],
)
def test_swc_a_200_body_that_is_not_a_json_object_exits_1(resp: httpx.Response) -> None:
    result = _run(resp)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr.startswith("Error: server returned unexpected response: ")


def test_swc_connect_failure_and_missing_key_print_the_shared_messages_and_exit_1() -> None:
    with patch(_PROBE, side_effect=httpx.ConnectError("refused")):
        refused = _run(side_effect=httpx.ConnectError("refused"), args=[*_BASE_ARGS, "--api-url", "http://h:1"])
    with patch(_LOAD_KEY, return_value=None):
        no_key = _run(args=["q", "--collection", "d"])

    assert refused.exit_code == 1
    assert refused.stderr == "archon-search serve is not running. Start it first with: archon-search serve\n"
    assert no_key.exit_code == 1
    assert "No API key found. Pass --api-key" in no_key.stderr


def test_swc_missing_collection_is_a_usage_error_exit_2() -> None:
    result = _run(args=["q", "--api-key", "k"])

    assert result.exit_code == 2
    assert "--collection" in result.stderr
    result.post.assert_not_called()  # type: ignore[attr-defined]


def test_swc_other_transport_errors_exit_1_with_the_httpx_text() -> None:
    result = _run(side_effect=httpx.ReadTimeout("took too long"))

    assert result.exit_code == 1
    assert "Error contacting server: took too long" in result.stderr
