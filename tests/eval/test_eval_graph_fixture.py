"""The eval graph fixture outlives the corpus ingest (14-ADDDEL BE-9).

Creating a collection's chunk table drops the graph tables its name holds, so both eval sites create the chunk table
before they write graph tables. This guards that ordering only: unlike the real eval layout (graph tables in the root,
chunk tables in its ``lancedb`` subdirectory, where the drop never reaches the graph), graph and chunk tables share one
directory here, so that the drop would reach them.
"""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from archon_search.eval.fixtures import load_eval_corpus
from archon_search.eval.runner import _build_pipeline_with_eval_backends, _ingest_corpus
from archon_search.graph_store import GraphStore
from tests.eval.conftest import CORPUS_ROOT, _write_eval_graph

pytestmark = pytest.mark.integration

_NS = "default"


async def _graph_rows(graph_store: GraphStore, collection: str) -> tuple[set[str], set[str]]:
    nodes = await graph_store.get_all_nodes(collection, _NS)
    edges = await graph_store.get_all_edges(collection, _NS)
    return {node.id for node in nodes}, {edge.id for edge in edges}


async def test_evalGraphFixture_survivesCorpusIngest(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    graph_store = GraphStore(db_path=str(tmp_path))
    await graph_store.connect()
    try:
        written = await _write_eval_graph(graph_store, tmp_path)
        before = {name: await _graph_rows(graph_store, name) for name in written}
        pipeline = await _build_pipeline_with_eval_backends(tmp_path)
        try:
            with caplog.at_level(logging.WARNING):
                await _ingest_corpus(
                    pipeline, CORPUS_ROOT, load_eval_corpus(CORPUS_ROOT), code_lane_graph_store=graph_store
                )
        finally:
            await pipeline.store.disconnect()

        assert before
        for name, (nodes, edges) in before.items():
            assert nodes and edges, name
            nodes_after, edges_after = await _graph_rows(graph_store, name)
            assert nodes <= nodes_after and edges <= edges_after, name
        # The code lane's extractor reads the nodes table from its first file on.
        assert [r.getMessage() for r in caplog.records if "extract" in r.getMessage().lower()] == []
    finally:
        await graph_store.disconnect()
