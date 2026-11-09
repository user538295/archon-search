"""Smoke tests: one explain query through REST, ``fastmcp.Client`` and the CLI ``--json`` against a real server (S1-S4).

``smoke_server`` (``tests/smoke/conftest.py``) runs a real ``archon-search serve`` subprocess. A module-scoped second
collection (``smoke_explain``) gives routing and fan-out something to choose between. Other smoke modules leave their own
collections in the namespace, so the routed test asserts structure, never a fixed winner.
"""

from __future__ import annotations

import gc
import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from archon_search.constants import CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS
from tests.smoke.conftest import SmokeServer, _seed_corpus
from tests.smoke.test_cli_explain import _run_cli
from tests.smoke.test_cli_search import _ESCAPE_CHARACTER, _RESULT_LINE

pytestmark = pytest.mark.xdist_group("smoke_e2e")

_PINNED_COLLECTION = "smoke"
_SECOND_COLLECTION = "smoke_explain"
_QUERY = "hybrid retrieval reranker"
_TOP_K_ONE = 1
#: Above the chunk count of ``smoke`` and ``smoke_explain`` (other smoke modules add documents to ``smoke``), within ``top_k_max``.
_FULL_RANKING_TOP_K = 50
#: Explain has no server-side bound and a cold start can take minutes, so every client wait is at least the CLI's own
#: request timeout (REST and MCP equal it; the CLI subprocess gets 60 s more, so a hung server surfaces as its stop message).
_HTTP_TIMEOUT_S = CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS
_MCP_CALL_TIMEOUT_S = CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS
_CLI_RUN_TIMEOUT_S = CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS + 60.0
_SCORE_TOLERANCE = 1e-3
_EXACT = 0.0
_NEAR_MISSES_HEADER = "Near misses:"
_SECTION_INDENT = "  "  # cli/explain.py ``_SECTION_INDENT``
_NEAR_MISS_BREAKDOWN_INDENT = "      "  # a near-miss's breakdown: the result indent plus the section indent
_BREAKDOWN_INDENT = "    "  # cli/explain.py ``_BREAKDOWN_INDENT``: a result's breakdown
_TIMINGS_KEY = "stage_timings_ms"
_SECOND_COLLECTION_DOCS = {
    "alpha.txt": "Vector indexes store dense embeddings so that nearest neighbour lookups stay fast on large corpora.",
    "beta.txt": "A reranker rescoring step reorders the retrieved passages with a cross encoder for better precision.",
}


def _headers(smoke_server: SmokeServer) -> dict[str, str]:
    return {"Authorization": f"Bearer {smoke_server.api_key}"}


@pytest.fixture(scope="module")
def second_collection(smoke_server: SmokeServer, tmp_path_factory: pytest.TempPathFactory) -> str:
    """Seed ``smoke_explain`` (the collection name is the directory's basename) beside the session's ``smoke``."""
    corpus_dir: Path = tmp_path_factory.mktemp(_SECOND_COLLECTION, numbered=False)
    for filename, text in _SECOND_COLLECTION_DOCS.items():
        (corpus_dir / filename).write_text(text)
    _seed_corpus(
        smoke_server.base_url, smoke_server.api_key, corpus_dir, smoke_server.proc, collection=_SECOND_COLLECTION
    )
    return _SECOND_COLLECTION


def _request_body(collections: list[str] | None, top_k: int | None) -> dict[str, Any]:
    body: dict[str, Any] = {"query": _QUERY}
    if collections is not None and len(collections) == 1:
        body["collection"] = collections[0]
    elif collections is not None:
        body["collections"] = collections
    if top_k is not None:
        body["top_k"] = top_k
    return body


def _rest_explain(smoke_server: SmokeServer, collections: list[str] | None, top_k: int | None = None) -> dict[str, Any]:
    response = httpx.post(
        f"{smoke_server.base_url}/explain",
        json=_request_body(collections, top_k),
        headers=_headers(smoke_server),
        timeout=_HTTP_TIMEOUT_S,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _cli_explain_run(
    smoke_server: SmokeServer, collections: list[str] | None, top_k: int | None, *extra: str
) -> subprocess.CompletedProcess[str]:
    command = ["uv", "run", "archon-search", "explain", _QUERY]
    for name in collections or []:
        command += ["--collection", name]
    if top_k is not None:
        command += ["--top-k", str(top_k)]
    command += [*extra, "--api-url", smoke_server.base_url, "--api-key", smoke_server.api_key]
    return _run_cli(command, timeout=_CLI_RUN_TIMEOUT_S)


def _cli_explain_json(smoke_server: SmokeServer, collections: list[str] | None, top_k: int | None = None) -> dict[str, Any]:
    completed = _cli_explain_run(smoke_server, collections, top_k, "--json")
    assert completed.returncode == 0, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
    return json.loads(completed.stdout)


async def _mcp_explain(smoke_server: SmokeServer, collections: list[str] | None, top_k: int | None = None) -> dict[str, Any]:
    arguments = _request_body(collections, top_k)
    transport = StreamableHttpTransport(f"{smoke_server.base_url}/mcp/", headers=_headers(smoke_server))
    async with Client(transport, timeout=_MCP_CALL_TIMEOUT_S, init_timeout=_MCP_CALL_TIMEOUT_S) as mcp:
        result = await mcp.call_tool("explain", arguments)
    gc.collect()
    payload = result.structured_content
    assert payload is not None, result
    assert "code" not in payload, payload  # a tool-level failure is a normal ``{error, code}`` dict
    return payload


def _assert_same_trace(actual: Any, expected: Any, tolerance: float = _SCORE_TOLERANCE, path: str = "$") -> None:
    """Equal structure and values; floats within ``tolerance``; ``stage_timings_ms`` by key shape only."""
    if isinstance(expected, dict):
        assert isinstance(actual, dict) and actual.keys() == expected.keys(), f"{path}: {actual!r} != {expected!r}"
        for key, value in expected.items():
            if key == _TIMINGS_KEY and value is not None:
                assert isinstance(actual[key], dict) and actual[key].keys() == value.keys(), f"{path}.{key}"
            else:
                _assert_same_trace(actual[key], value, tolerance, f"{path}.{key}")
    elif isinstance(expected, list):
        assert isinstance(actual, list) and len(actual) == len(expected), f"{path}: {actual!r} != {expected!r}"
        for index, (a, e) in enumerate(zip(actual, expected, strict=True)):
            _assert_same_trace(a, e, tolerance, f"{path}[{index}]")
    elif isinstance(expected, float):
        assert actual == pytest.approx(expected, rel=0, abs=tolerance), f"{path}: {actual!r} != {expected!r}"
    else:
        assert actual == expected, f"{path}: {actual!r} != {expected!r}"


async def test_e2e_explain_pinned_same_answer_on_rest_mcp_and_cli_json(smoke_server) -> None:
    """S1: results, breakdowns and derived fields agree on three interfaces; ``embedding_model`` is filled.

    The CLI body equals REST's exactly (``--json`` re-serialises it); MCP's floats are within the score tolerance. The
    corpus has fewer chunks than the default ``top_k``, so near-miss agreement is proven by the ``top_k`` 1 test (S4).
    """
    _rest_explain(smoke_server, [_PINNED_COLLECTION])  # warm-up: no cold embedder may skew one interface's ranking
    rest = _rest_explain(smoke_server, [_PINNED_COLLECTION])
    _assert_same_trace(_rest_explain(smoke_server, [_PINNED_COLLECTION]), rest, _EXACT)  # REST is stable, or equality proves nothing

    mcp = await _mcp_explain(smoke_server, [_PINNED_COLLECTION])
    cli = _cli_explain_json(smoke_server, [_PINNED_COLLECTION])

    assert rest["results"], rest
    assert rest["collection"] == _PINNED_COLLECTION
    assert rest["routing"] is None
    assert rest["embedding_model"], rest
    assert isinstance(rest[_TIMINGS_KEY], dict) and rest[_TIMINGS_KEY], rest
    assert mcp["embedding_model"] == rest["embedding_model"]
    _assert_same_trace(mcp, rest)
    _assert_same_trace(cli, rest, _EXACT)


async def test_e2e_explain_routed_returns_routing_on_every_interface(smoke_server, second_collection) -> None:
    """S2: with no collection, ``routing`` is typed and ``collection`` is the one routing chose, on every interface."""
    _rest_explain(smoke_server, [_PINNED_COLLECTION])  # warm-up
    answers = {
        "rest": _rest_explain(smoke_server, None),
        "mcp": await _mcp_explain(smoke_server, None),
        "cli": _cli_explain_json(smoke_server, None),
    }

    for interface, body in answers.items():
        routing = body["routing"]
        assert routing is not None, (interface, body)
        assert routing["invoked"] is True, (interface, routing)
        chosen = routing["chosen_collection"]
        assert chosen, (interface, routing)
        assert body["collection"] == chosen, (interface, body["collection"], routing)
        candidate_names = {candidate["collection"] for candidate in routing["candidates"]}
        assert {_PINNED_COLLECTION, second_collection} <= candidate_names, (interface, routing)
        assert chosen in candidate_names, (interface, routing)
        assert isinstance(routing["confidence_threshold"], float), (interface, routing)
        assert isinstance(routing["chosen_below_threshold"], bool), (interface, routing)
        assert all(
            candidate["centroid_score"] is None or isinstance(candidate["centroid_score"], float)
            for candidate in routing["candidates"]
        ), (interface, routing)
        assert body["embedding_model"], (interface, body)
    # Routing is deterministic on one server: every interface must pick the same collection (not a fixed winner).
    assert len({body["routing"]["chosen_collection"] for body in answers.values()}) == 1, answers
    assert len({body["embedding_model"] for body in answers.values()}) == 1, answers


async def test_e2e_explain_fanout_has_empty_collection_null_routing_and_stage_timings(
    smoke_server, second_collection
) -> None:
    """S3: several collections give an empty ``collection``, null ``routing``, a filled ``embedding_model`` and timings."""
    names = [_PINNED_COLLECTION, second_collection]
    pinned = _rest_explain(smoke_server, [_PINNED_COLLECTION])  # warm-up, and the configured model to compare with
    answers = {
        "rest": _rest_explain(smoke_server, names, _FULL_RANKING_TOP_K),
        "mcp": await _mcp_explain(smoke_server, names, _FULL_RANKING_TOP_K),
        "cli": _cli_explain_json(smoke_server, names, _FULL_RANKING_TOP_K),
    }

    for interface, body in answers.items():
        assert body["collection"] == "", (interface, body)
        assert body["routing"] is None, (interface, body)
        assert body["embedding_model"] == pinned["embedding_model"] != "", (interface, body)
        timings = body[_TIMINGS_KEY]
        assert isinstance(timings, dict) and timings, (interface, body)
        assert {result["collection"] for result in body["results"]} == set(names), (interface, body)
        assert body["excluded_collections"] == [], (interface, body)
        assert timings.keys() == answers["rest"][_TIMINGS_KEY].keys(), (interface, timings)


async def test_e2e_explain_top_k_one_returns_near_misses_without_text_or_acl_gate_on_every_interface(smoke_server) -> None:
    """S4: ``top_k`` 1 on a collection with more candidates puts the cut ones in ``near_misses``, never with text or gate."""
    full = _rest_explain(smoke_server, [_PINNED_COLLECTION], _FULL_RANKING_TOP_K)  # warm-up, and the full ranking
    ranking = [hit["chunk_id"] for hit in full["results"]]
    answers = {
        "rest": _rest_explain(smoke_server, [_PINNED_COLLECTION], _TOP_K_ONE),
        "mcp": await _mcp_explain(smoke_server, [_PINNED_COLLECTION], _TOP_K_ONE),
        "cli": _cli_explain_json(smoke_server, [_PINNED_COLLECTION], _TOP_K_ONE),
    }

    assert _TOP_K_ONE < len(ranking) < _FULL_RANKING_TOP_K, "top_k 1 must cut some chunks and top_k 50 must hold them all"
    for interface, body in answers.items():
        assert [hit["chunk_id"] for hit in body["results"]] == ranking[:_TOP_K_ONE], (interface, body)
        assert "acl_gate" in body["results"][0], (interface, body["results"][0])
        assert body["near_misses"], f"{interface}: top_k 1 must cut some of the remaining chunks"
        for miss in body["near_misses"]:
            assert "text" not in miss, (interface, miss)
            assert "acl_gate" not in miss, (interface, miss)
            assert miss["breakdown"]["rrf_score"] is not None, (interface, miss)
            assert miss["chunk_id"] in ranking[_TOP_K_ONE:], (interface, miss)  # a cut candidate, never the result
    _assert_same_trace(answers["mcp"], answers["rest"])
    _assert_same_trace(answers["cli"], answers["rest"], _EXACT)


def _assert_ranked_lines(stdout: str, hits: list[dict[str, Any]]) -> None:
    """Each unindented line is one ranked result in order, with the hit's score, collection and path."""
    ranked_lines = [line for line in stdout.splitlines() if line[:1].isdigit()]
    assert len(ranked_lines) == len(hits), stdout
    for rank, (line, hit) in enumerate(zip(ranked_lines, hits, strict=True), start=1):
        match = _RESULT_LINE.match(line)
        assert match, f"not a ranked result line: {line!r}"
        assert int(match["rank"]) == rank
        assert match["score"] == f"{hit['score']:.4f}"
        assert match["collection"] == _PINNED_COLLECTION
        assert match["path"] == hit["source_path"]


def test_e2e_explain_cli_human_mode_exits_zero_with_clean_output(smoke_server) -> None:
    """Human mode: result lines match ``_RESULT_LINE``, no escape characters, empty stderr; ``--json`` parses."""
    _rest_explain(smoke_server, [_PINNED_COLLECTION])  # warm-up
    human = _cli_explain_run(smoke_server, [_PINNED_COLLECTION], None)
    as_json = _cli_explain_run(smoke_server, [_PINNED_COLLECTION], None, "--json")
    cut = _cli_explain_run(smoke_server, [_PINNED_COLLECTION], _TOP_K_ONE)
    cut_json = _cli_explain_run(smoke_server, [_PINNED_COLLECTION], _TOP_K_ONE, "--json")

    for completed in (human, as_json, cut, cut_json):
        assert completed.returncode == 0, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
    payload = json.loads(as_json.stdout)
    assert payload["results"], "the seeded corpus must answer the query"
    _assert_ranked_lines(human.stdout, payload["results"])

    # Every result's breakdown sits right below its line at the result indent; a cut run adds the near-miss section.
    for output in (human.stdout, cut.stdout):
        lines = output.splitlines()
        for index, line in enumerate(lines):
            if line[:1].isdigit():
                assert lines[index + 1].startswith(_BREAKDOWN_INDENT), output
                assert not lines[index + 1].startswith(_BREAKDOWN_INDENT + _SECTION_INDENT), output
    near_misses = json.loads(cut_json.stdout)["near_misses"]
    assert near_misses, cut_json.stdout
    section = cut.stdout.split(_NEAR_MISSES_HEADER + "\n", 1)[1].splitlines()
    near_miss_lines = [
        (index, line)
        for index, line in enumerate(section)
        if line.startswith(_SECTION_INDENT) and line[len(_SECTION_INDENT) :][:1].isdigit()
    ]
    assert len(near_miss_lines) == len(near_misses), cut.stdout
    for (index, line), miss in zip(near_miss_lines, near_misses, strict=True):
        assert miss["source_path"] in line, (line, miss)
        assert section[index + 1].startswith(_NEAR_MISS_BREAKDOWN_INDENT), cut.stdout

    for completed in (human, as_json, cut, cut_json):
        assert completed.stderr == ""
        assert _ESCAPE_CHARACTER not in completed.stdout
