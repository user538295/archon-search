"""A running server removes a collection's graph tables with graph off or failed to connect (14-ADDDEL BE-7, S20)."""

from __future__ import annotations

import asyncio

import pytest

from archon_search.graph_store import GraphStore
from archon_search.jobs.maintenance_loop import MaintenanceLoop
from archon_search.lance_session import list_all_table_names
from tests.integration.conftest import install_graph_stub, make_real_app

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("graph_mode", ["off", "failed"])
def test_dropCollectionGraph_realStore_graphOffOrFailed(
    tmp_path, monkeypatch: pytest.MonkeyPatch, graph_mode: str
) -> None:
    connect = GraphStore.connect

    async def refuse_connect(self: GraphStore) -> None:
        raise OSError("graph store unavailable")

    async def run_forever(self: MaintenanceLoop, collection: str, ns: str) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(MaintenanceLoop, "_run_synonym_enrichment", run_forever)
    if graph_mode == "failed":
        install_graph_stub(monkeypatch)
        monkeypatch.setattr(GraphStore, "connect", refuse_connect)

    with make_real_app(tmp_path, monkeypatch, graph_enabled=graph_mode == "failed") as (client, cfg, _key):
        state = client.app.state
        assert state.graph_store is None

        async def scenario() -> None:
            # Tables left by an earlier run that had the graph on.
            graph = GraphStore(cfg.db_path)
            await connect(graph)
            try:
                for collection in ("docs", "docs2"):
                    await graph.ensure_graph_tables(collection, "default")
                    await graph.ensure_communities_table(collection, "default")
            finally:
                await graph.disconnect()
            db = state.search_store._db
            before = set(await list_all_table_names(db))
            state.maintenance_loop.schedule_synonym_enrichment("docs", "default")
            task = state.maintenance_loop._synonym_state[("default", "docs")].task

            async with state.search_store.locked_collection("docs"):
                removal = await state.search_store.drop_collection_graph("docs")

            gone = {f"_archon_graph_default__docs_{s}" for s in ("nodes", "edges", "communities", "mentions")}
            assert gone <= before
            assert removal.dropped == len(gone)
            assert set(await list_all_table_names(db)) == before - gone
            assert task.cancelled()

        client.portal.call(scenario)
