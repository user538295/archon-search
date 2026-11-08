"""Smoke tests: ``POST /search-with-context`` on a real server over a multi-chunk corpus (S47).

The module fixture ``swc_collection`` seeds about 120 chunks (``chunk_count > doc_count``) and is shared with the
cross-interface smoke test (T-2). Its documents hold far more chunks than twice ``context_window_max``, so a window
at the cap is actually filled. The test records the elapsed time as a ``record_property`` (``-rP`` or ``-s`` shows
the printed line).
"""

from __future__ import annotations

import random
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from archon_search.constants import SEARCH_TIMEOUT_SECONDS
from tests.smoke.conftest import SmokeServer, _seed_corpus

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
