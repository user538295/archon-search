"""Removal of a collection's graph tables, and stopping of its background graph work (14-ADDDEL BE-7, C3)."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from unittest.mock import MagicMock

import pyarrow as pa
import pytest

from archon_search import community_builder
from archon_search.config import MaintenanceConfig
from archon_search.graph_store import GraphStore, graph_tables_of_collection
from archon_search.jobs.maintenance_loop import MaintenanceLoop
from archon_search.lance_session import list_all_table_names
from archon_search.store import CollectionLockNotHeldError, SearchStore, StoreBusyError

_NAMESPACES = ("default", "tenant-a")
# Names that share text with "docs" but are other collections.
_SIMILAR = ("docs2", "docs-x", "my-docs", "docs_a", "docs_nodes")
_SUFFIXES = ("nodes", "edges", "communities", "mentions")
_EMBEDDING_DIM = 4


async def test_dropCollectionGraph_exactNameOnly(tmp_path: Path) -> None:
    store = SearchStore(tmp_path)
    graph = GraphStore(tmp_path)
    await store.connect()
    await graph.connect()
    try:
        await store.ensure_collection("docs", _EMBEDDING_DIM)
        for namespace in _NAMESPACES:
            for collection in ("docs", *_SIMILAR):
                await graph.ensure_graph_tables(collection, namespace)
                await graph.ensure_communities_table(collection, namespace)
        # A namespace that is called like the collection.
        await graph.ensure_graph_tables("other", "docs")
        # Tables of releases without namespaces.
        schema = pa.schema([("id", pa.string())])
        for collection in ("docs", *_SIMILAR):
            for suffix in _SUFFIXES:
                await store._db.create_table(f"_archon_graph_{collection}_{suffix}", schema=schema)

        before = set(await list_all_table_names(store._db))
        dropped_names = {
            f"_archon_graph_{prefix}docs_{suffix}"
            for prefix in ("", *(f"{namespace}__" for namespace in _NAMESPACES))
            for suffix in _SUFFIXES
        }
        assert dropped_names <= before

        # A name that cannot have graph tables drops nothing: "tenant-a__docs" would read as tenant-a's "docs".
        for impossible in ("tenant-a__docs", "docs_"):
            async with store.locked_collection(impossible):
                assert (await store.drop_collection_graph(impossible)).dropped == 0
        assert set(await list_all_table_names(store._db)) == before

        tables_at_stop: list[set[str]] = []

        async def stop_graph_work(collection: str) -> None:
            tables_at_stop.append(set(await list_all_table_names(store._db)))

        store.stop_graph_work = stop_graph_work
        # Without the collection's lock nothing is stopped or dropped.
        with pytest.raises(CollectionLockNotHeldError):
            await store.drop_collection_graph("docs")
        assert tables_at_stop == []
        assert set(await list_all_table_names(store._db)) == before

        async with store.locked_collection("docs"):
            removal = await store.drop_collection_graph("docs")

        assert removal.collection == "docs"
        assert removal.dropped == len(dropped_names)
        assert set(await list_all_table_names(store._db)) == before - dropped_names
        # Background work is stopped while its tables are still there.
        assert tables_at_stop == [before]
        async with store.locked_collection("docs"):
            assert (await store.drop_collection_graph("docs")).dropped == 0
    finally:
        await graph.disconnect()
        await store.disconnect()


@pytest.mark.parametrize(
    ("runner", "schedule", "states"),
    [
        ("_rebuild_communities_async", "rebuild", "_rebuild_state"),
        ("_run_synonym_enrichment", "schedule_synonym_enrichment", "_synonym_state"),
        ("_run_pagerank_recompute", "schedule_pagerank_recompute", "_pagerank_state"),
    ],
)
async def test_stopGraphWork_pendingRunDoesNotStart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: str, schedule: str, states: str
) -> None:
    started: list[tuple[str, ...]] = []

    async def run_forever(self: MaintenanceLoop, *key: str) -> None:
        started.append(key)
        await asyncio.Event().wait()

    monkeypatch.setattr(MaintenanceLoop, runner, run_forever)
    loop = MaintenanceLoop(
        job_store=MagicMock(),
        search_store=MagicMock(),
        config=MaintenanceConfig(),
        data_dir=tmp_path,
        dispatch_retry=MagicMock(),
    )

    def start(namespace: str, collection: str) -> None:
        if schedule == "rebuild":
            loop._spawn_rebuild_task(namespace, collection)
        else:
            getattr(loop, schedule)(collection, namespace)

    stopped_keys = [(namespace, "docs") for namespace in _NAMESPACES]
    for namespace, collection in [*stopped_keys, ("default", "docs2")]:
        start(namespace, collection)
    state = getattr(loop, states)
    # A further run is pending for each, as after a second request while the task runs.
    for entry in state.values():
        entry.pending = True
    tasks = {key: entry.task for key, entry in state.items()}
    loop._communities_pending_rebuild.update({*stopped_keys, ("default", "docs2")})
    await asyncio.sleep(0)
    assert len(started) == len(tasks)

    await loop.stop_graph_work("docs")
    # Let done-callbacks and anything they might have spawned run.
    for _ in range(3):
        await asyncio.sleep(0)

    assert all(tasks[key].cancelled() for key in stopped_keys)
    assert len(started) == len(tasks)
    assert list(state) == [("default", "docs2")]
    assert not tasks[("default", "docs2")].done()
    assert loop._communities_pending_rebuild == {("default", "docs2")}

    await loop.stop_graph_work("docs2")
    assert tasks[("default", "docs2")].cancelled()


async def test_stopGraphWork_dropsIdleRebuildLocksOfThatName(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("archon_search.community_builder._rebuild_locks", {})
    loop = MaintenanceLoop(
        job_store=MagicMock(),
        search_store=MagicMock(),
        config=MaintenanceConfig(),
        data_dir=tmp_path,
        dispatch_retry=MagicMock(),
    )
    community_builder._get_rebuild_lock("default", "docs")
    held = community_builder._get_rebuild_lock("tenant-a", "docs")
    other = community_builder._get_rebuild_lock("default", "docs2")
    await held.acquire()

    await loop.stop_graph_work("docs")

    # A held lock stays: forgetting it would let a second rebuild run beside its holder.
    assert community_builder._get_rebuild_lock("tenant-a", "docs") is held
    assert community_builder._get_rebuild_lock("default", "docs2") is other
    assert ("default", "docs") not in community_builder._rebuild_locks


async def test_ensureCollection_dropsOldGraphOnlyWhenTableMissing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("archon_search.store.INGEST_LOCK_TIMEOUT_S", 0.05)
    store = SearchStore(tmp_path)
    graph = GraphStore(tmp_path)
    await store.connect()
    await graph.connect()

    async def graph_tables(collection: str) -> list[str]:
        return graph_tables_of_collection(await list_all_table_names(store._db), collection)

    try:
        for collection in ("docs", "docs2", "other"):
            await graph.ensure_graph_tables(collection, "default")

        await store.ensure_collection("docs", _EMBEDDING_DIM)

        assert await graph_tables("docs") == []
        assert await graph_tables("docs2")

        # With the chunk table there, its graph data is its own: nothing is dropped and no lock is taken.
        await graph.ensure_graph_tables("docs", "default")
        written = await graph_tables("docs")
        async with store.locked_collection("docs"):
            await store.ensure_collection("docs", _EMBEDDING_DIM)
            assert (await store.drop_orphan_graph("docs")).dropped == 0
        assert await graph_tables("docs") == written

        async with store.locked_collection("docs2"):
            with pytest.raises(StoreBusyError):
                await store.ensure_collection("docs2", _EMBEDDING_DIM)
        assert "docs2" not in await list_all_table_names(store._db)
        assert await graph_tables("docs2")

        # A removal that fails is logged; the collection is created anyway.
        async def fail(collection: str) -> None:
            raise OSError("graph work unstoppable")

        store.stop_graph_work = fail
        with caplog.at_level(logging.WARNING):
            await store.ensure_collection("other", _EMBEDDING_DIM)
        assert "other" in await list_all_table_names(store._db)
        assert any("old graph data" in r.getMessage() for r in caplog.records)
    finally:
        await graph.disconnect()
        await store.disconnect()
