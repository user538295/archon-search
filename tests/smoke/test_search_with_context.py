"""Smoke tests: ``POST /search-with-context`` on a real server over a multi-chunk corpus (S47).

The module fixture ``swc_collection`` seeds about 120 chunks (``chunk_count > doc_count``) and is shared with the
cross-interface smoke test (T-2). Its documents hold far more chunks than twice ``context_window_max``, so a window
at the cap is actually filled. The test records the elapsed time as a ``record_property`` (``-rP`` or ``-s`` shows
the printed line).
"""

from __future__ import annotations

import gc
import json
import random
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from archon_search.cli._helpers import _excerpt
from archon_search.cli.search_with_context import _NEIGHBOUR_INDENT, _NEIGHBOUR_SIDES
from archon_search.constants import SEARCH_TIMEOUT_SECONDS
from tests.smoke.conftest import FAKE_LLM_VARIANT_COUNT, SmokeServer, _seed_corpus
from tests.smoke.test_cli_search import _RESULT_LINE

pytestmark = pytest.mark.xdist_group("smoke_e2e")

_COLLECTION = "smoke_swc"
_QUERY = "retrieval pipeline stage"
_DOC_COUNT = 3
_PARAGRAPHS_PER_DOC = 80
#: About 300 gpt2 tokens per paragraph. Measured on the real chunker: 120 such paragraphs gave 60 chunks, so
#: ``_DOC_COUNT * _PARAGRAPHS_PER_DOC`` paragraphs give about 120 chunks, about 40 per document.
_WORDS_PER_PARAGRAPH = 220
_CORPUS_SEED = 47
#: A client wait above the server's own 30 s budget, so a 504 body arrives as an answer, not a client timeout.
_HTTP_TIMEOUT_S = SEARCH_TIMEOUT_SECONDS * 2
#: Slack for a 504 to count as a real budget overrun rather than an early failure.
_BUDGET_SLACK_S = 2.0
_VOCABULARY = (  # noqa: SIM905
    "retrieval pipeline stage embedding vector index chunk document ranking reranker query latency neighbour window "
    "collection ingest store lance table fusion keyword semantic scoring cache model token budget timeout server "
    "client request response answer context hit result filter scope namespace metadata cluster graph entity relation "
    "community summary operator config deploy monitor telemetry log trace timing batch queue worker memory disk "
    "network protocol parser splitter overlap boundary sentence paragraph heading section title author"
).split()


def _headers(smoke_server: SmokeServer) -> dict[str, str]:
    return {"Authorization": f"Bearer {smoke_server.api_key}"}


def _paragraph(rng: random.Random) -> str:
    return " ".join(rng.choices(_VOCABULARY, k=_WORDS_PER_PARAGRAPH)) + "."


@pytest.fixture(scope="module")
def swc_collection(
    smoke_server: SmokeServer, tmp_path_factory: pytest.TempPathFactory
) -> dict[str, Any]:
    """Seed ``smoke_swc`` (the collection name is the directory's basename) with multi-paragraph documents.

    Returns the collection detail (``doc_count``, ``chunk_count``) as the server reports it after the ingest.
    """
    corpus_dir: Path = tmp_path_factory.mktemp(_COLLECTION, numbered=False)
    rng = random.Random(_CORPUS_SEED)
    for index in range(_DOC_COUNT):
        paragraphs = "\n\n".join(_paragraph(rng) for _ in range(_PARAGRAPHS_PER_DOC))
        (corpus_dir / f"doc{index:02d}.txt").write_text(paragraphs)
    _seed_corpus(
        smoke_server.base_url,
        smoke_server.api_key,
        corpus_dir,
        smoke_server.proc,
        collection=_COLLECTION,
    )
    response = httpx.get(
        f"{smoke_server.base_url}/collections/{_COLLECTION}",
        headers=_headers(smoke_server),
        timeout=_HTTP_TIMEOUT_S,
    )
    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail["chunk_count"] > detail["doc_count"], detail
    return detail


def test_e2e_swc_rest_at_top_k_max_and_context_window_max_returns_a_well_formed_answer(
    smoke_server, swc_collection, record_property
) -> None:
    """S47: ``top_k`` at ``top_k_max`` and ``context_window`` at ``context_window_max`` answers 200 with at most
    ``top_k_max`` hits, each with its neighbour lists, or the documented 504 body after the budget. The elapsed time
    is printed: an over-budget run is a measurement, not a failure."""
    limits = httpx.get(
        f"{smoke_server.base_url}/status",
        headers=_headers(smoke_server),
        timeout=_HTTP_TIMEOUT_S,
    ).json()["search"]
    top_k_max = limits["top_k_max"]
    context_window_max = limits["context_window_max"]
    assert swc_collection["chunk_count"] >= top_k_max, (swc_collection, limits)

    started = time.monotonic()
    response = httpx.post(
        f"{smoke_server.base_url}/search-with-context",
        json={
            "collection": _COLLECTION,
            "query": _QUERY,
            "top_k": top_k_max,
            "context_window": context_window_max,
        },
        headers=_headers(smoke_server),
        timeout=_HTTP_TIMEOUT_S,
    )
    elapsed = time.monotonic() - started
    record_property("swc_elapsed_s", round(elapsed, 3))
    print(
        f"swc at top_k={top_k_max}, context_window={context_window_max}: status {response.status_code} "
        f"in {elapsed:.2f}s over {swc_collection['chunk_count']} chunks in {swc_collection['doc_count']} documents"
    )

    if response.status_code == 504:
        assert response.json() == {"detail": "Search timed out"}
        assert elapsed >= SEARCH_TIMEOUT_SECONDS - _BUDGET_SLACK_S, (
            f"504 after only {elapsed:.2f}s"
        )
        return
    assert response.status_code == 200, response.text
    results = response.json()["results"]
    assert 0 < len(results) <= top_k_max
    for item in results:
        hit = item["result"]
        assert hit["chunk_id"]
        for side in ("context_before", "context_after"):
            neighbours = item[side]
            assert isinstance(neighbours, list)
            assert len(neighbours) <= context_window_max
            assert all(
                n["doc_id"] == hit["doc_id"] and n["chunk_id"] != hit["chunk_id"]
                for n in neighbours
            )
    # A document of about 40 chunks has a hit with a full window on both sides.
    assert any(
        len(item["context_before"]) == context_window_max
        and len(item["context_after"]) == context_window_max
        for item in results
    )


# ---------------------------------------------------------------------------
# T-2: the same query through REST, MCP and the CLI on the shared ``swc_collection``
# ---------------------------------------------------------------------------

_CLI_RUN_TIMEOUT_S = 120
_MCP_CALL_TIMEOUT_S = 60.0
_SCORE_TOLERANCE = 1e-3
_ESCAPE_CHARACTER = "\x1b"
_DEFAULT_CONTEXT_WINDOW = 1
_TOP_K_N = 8  # above the server's default of 5
_HIT_SCORE_FIELDS = ("score", "reranker_score")


def _rest_swc(smoke_server: SmokeServer, **extra: Any) -> dict[str, Any]:
    response = httpx.post(
        f"{smoke_server.base_url}/search-with-context",
        json={"collection": _COLLECTION, "query": _QUERY, **extra},
        headers=_headers(smoke_server),
        timeout=_HTTP_TIMEOUT_S,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _cli_swc(smoke_server: SmokeServer, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "uv", "run", "archon-search", "search-with-context", _QUERY, "--collection", _COLLECTION, *extra,
            "--api-url", smoke_server.base_url, "--api-key", smoke_server.api_key,
        ],
        capture_output=True,
        text=True,
        timeout=_CLI_RUN_TIMEOUT_S,
        check=False,
    )


def _cli_swc_json(smoke_server: SmokeServer, *extra: str) -> dict[str, Any]:
    completed = _cli_swc(smoke_server, "--json", *extra)
    assert completed.returncode == 0, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
    return json.loads(completed.stdout)


async def _mcp_swc(smoke_server: SmokeServer) -> dict[str, Any]:
    transport = StreamableHttpTransport(f"{smoke_server.base_url}/mcp/", headers=_headers(smoke_server))
    async with Client(transport, timeout=_MCP_CALL_TIMEOUT_S, init_timeout=_MCP_CALL_TIMEOUT_S) as mcp:
        result = await mcp.call_tool(
            "search_with_context", {"query": _QUERY, "collection": _COLLECTION, "rag_fusion": True}
        )
    gc.collect()
    payload = result.structured_content
    assert payload is not None, result
    assert "code" not in payload, payload  # a tool-level failure is a normal ``{error, code}`` dict
    return payload


def _without_scores(payload: dict[str, Any]) -> dict[str, Any]:
    """The payload with each hit's float scores removed (they sit under ``item["result"]``); neighbours stay."""
    return {
        **payload,
        "results": [
            {**item, "result": {k: v for k, v in item["result"].items() if k not in _HIT_SCORE_FIELDS}}
            for item in payload["results"]
        ],
    }


def _assert_same_answer(actual: dict[str, Any], expected: dict[str, Any]) -> None:
    assert _without_scores(actual) == _without_scores(expected)
    for field in _HIT_SCORE_FIELDS:  # ``reranker_score`` may be ``None``: pytest.approx compares None only with None
        assert [item["result"][field] for item in actual["results"]] == pytest.approx(
            [item["result"][field] for item in expected["results"]], abs=_SCORE_TOLERANCE
        )


async def test_e2e_swc_same_hits_neighbours_and_derived_fields_on_rest_mcp_and_cli_json(
    smoke_server, swc_collection
) -> None:
    """S48, S1, S51: same hits in the same order, equal neighbours, approximately equal scores on three interfaces."""
    _rest_swc(smoke_server)  # warm-up: no cold-embedder degrade may skew one interface's ranking
    # The default window (1) on every interface: no ``context_window`` argument anywhere. ``rag_fusion`` forces the
    # derived fields away from their defaults.
    rest = _rest_swc(smoke_server, rag_fusion=True)
    # REST must answer stably, or the cross-interface equality proves nothing.
    _assert_same_answer(_rest_swc(smoke_server, rag_fusion=True), rest)
    mcp = await _mcp_swc(smoke_server)
    cli = _cli_swc_json(smoke_server, "--rag-fusion")

    # Not degenerate: several hits, each with neighbours (the corpus has about 40 chunks per document).
    assert len(rest["results"]) > 1, rest
    assert rest["rag_fusion_applied"] is True
    assert rest["rag_fusion_attempted"] is True
    assert rest["rag_fusion_queries_used"] == FAKE_LLM_VARIANT_COUNT
    # About 40 chunks per document: every hit has at least one neighbour and none exceeds the default window.
    for item in rest["results"]:
        assert item["context_before"] or item["context_after"], item
        assert len(item["context_before"]) <= _DEFAULT_CONTEXT_WINDOW
        assert len(item["context_after"]) <= _DEFAULT_CONTEXT_WINDOW
    for other in (mcp, cli):
        _assert_same_answer(other, rest)


async def test_e2e_swc_top_k_n_returns_n_hits_with_neighbours_on_rest_and_cli(
    smoke_server, swc_collection
) -> None:
    """S48: ``top_k`` N above the default of 5 gives exactly N hits, each with neighbour lists, on REST and the CLI."""
    default_hits = len(_rest_swc(smoke_server)["results"])  # also the warm-up
    assert 0 < default_hits < _TOP_K_N, "N must exceed the default hit count, or the test proves nothing"
    rest = _rest_swc(smoke_server, top_k=_TOP_K_N)
    cli = _cli_swc_json(smoke_server, "--top-k", str(_TOP_K_N))

    for payload in (rest, cli):
        assert len(payload["results"]) == _TOP_K_N, payload
        for item in payload["results"]:
            assert isinstance(item["context_before"], list)
            assert isinstance(item["context_after"], list)
        assert any(item["context_before"] or item["context_after"] for item in payload["results"])


def test_e2e_swc_cli_human_mode_shows_neighbour_lines_with_exit_0_and_json_stdout_parses_with_empty_stderr_and_no_escape_codes(
    smoke_server, swc_collection
) -> None:
    """S48, S51: each hit line matches ``_RESULT_LINE`` and is followed by its neighbour lines, in the format the
    CLI prints (marker words and indent imported from ``cli.search_with_context``); ``--json`` parses; stderr is empty."""
    _rest_swc(smoke_server)  # warm-up
    human = _cli_swc(smoke_server)
    as_json = _cli_swc(smoke_server, "--json")

    assert human.returncode == 0, f"stdout={human.stdout!r} stderr={human.stderr!r}"
    assert as_json.returncode == 0, f"stdout={as_json.stdout!r} stderr={as_json.stderr!r}"
    results = json.loads(as_json.stdout)["results"]
    assert results, "the seeded corpus must answer the query"

    lines = iter(human.stdout.splitlines())
    line = next(lines, None)
    for rank, item in enumerate(results, start=1):
        match = _RESULT_LINE.match(line or "")
        assert match, f"not a ranked result line: {line!r}"
        assert int(match["rank"]) == rank
        assert match["score"] == f"{item['result']['score']:.4f}"
        assert match["collection"] == _COLLECTION
        assert match["path"] == item["result"]["source_path"]
        line = next(lines, None)
        for marker, side in _NEIGHBOUR_SIDES:
            for neighbour in item[side]:
                assert line is not None and line.startswith(f"{_NEIGHBOUR_INDENT}{marker}: "), line
                assert line == f"{_NEIGHBOUR_INDENT}{marker}: {_excerpt(neighbour['text'])}"
                line = next(lines, None)
    assert line is None, f"unexpected extra output line: {line!r}"
    assert any(item["context_before"] or item["context_after"] for item in results)

    assert human.stderr == ""
    assert as_json.stderr == ""
    assert _ESCAPE_CHARACTER not in human.stdout
    assert _ESCAPE_CHARACTER not in as_json.stdout
