"""Full-text index maintenance of one collection: it collides neither with itself nor with a write.

Lance commits optimistically: of two index builds or compactions of one table that overlap, one raises a retryable
commit conflict, and so does a compaction that a delete overtakes. Real LanceDB stores.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from lancedb.table import AsyncTable

from archon_search.config import MaintenanceConfig
from archon_search.constants import DEFAULT_NAMESPACE
from archon_search.jobs.maintenance_loop import MaintenanceLoop
from archon_search.jobs.store import JobStore
from archon_search.store import SearchStore, doc_id_for_source_path, refresh_fts
from tests.pipeline.conftest import make_pipeline

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_COLLECTION = "docs"
_DOCUMENTS = ("/virtual/a.md", "/virtual/b.md", "/virtual/c.md")
_WORDS = ("apple", "banana", "cherry")  # each found in one document only


@pytest.fixture
async def indexed_store(tmp_path: Path) -> AsyncIterator[SearchStore]:
    """A store with one indexed collection, each document in its own fragment (so there is something to compact)."""
    store = SearchStore(str(tmp_path / "db"))
    await store.connect()
    pipeline = make_pipeline(store)
    for source_path, word in zip(_DOCUMENTS, _WORDS):
        await pipeline.ingest_documents(
            [{"text": f"# Title\n\nA note about the {word}.", "source_path": source_path}],
            _COLLECTION,
            embedder=pipeline._global_embedder,
        )
    yield store
    await store.disconnect()


async def test_indexMaintenance_overlappingRuns_allSucceed(
    indexed_store: SearchStore, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="archon_search.store"):
        await asyncio.gather(
            indexed_store.rebuild_fts_index(_COLLECTION),
            indexed_store.optimize_fts(_COLLECTION),
            indexed_store.prune_versions(timedelta(days=1)),
            indexed_store.rebuild_fts_index(_COLLECTION),
            indexed_store.optimize_fts(_COLLECTION),
            refresh_fts(indexed_store, _COLLECTION),
        )

    # prune_versions and refresh_fts log a failed table instead of raising it.
    assert caplog.records == []


async def test_deleteDocument_compactionOvertakenByAnotherDelete_succeeds(
    indexed_store: SearchStore, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    first, second, kept = (doc_id_for_source_path(source_path) for source_path in _DOCUMENTS)
    real_optimize = AsyncTable.optimize

    async def optimize_after_another_delete(table: AsyncTable, **kwargs: Any) -> Any:
        # The handle is already open at the older version, so this commit overtakes its compaction.
        monkeypatch.setattr(AsyncTable, "optimize", real_optimize)
        await indexed_store.delete_document(
            _COLLECTION, second, namespace=DEFAULT_NAMESPACE, skip_fts_optimize=True
        )
        return await real_optimize(table, **kwargs)

    monkeypatch.setattr(AsyncTable, "optimize", optimize_after_another_delete)

    with caplog.at_level(logging.INFO, logger="archon_search.store"):
        assert await indexed_store.delete_document(_COLLECTION, first, namespace=DEFAULT_NAMESPACE) > 0

    assert "overtook the compaction" in caplog.text

    stored = {row["doc_id"] async for row in indexed_store.list_chunks_raw(_COLLECTION, DEFAULT_NAMESPACE)}
    assert stored == {kept}
    table = await indexed_store._db.open_table(_COLLECTION)
    found = {
        word: {row["doc_id"] for row in await table.query().nearest_to_text(word).limit(10).to_list()}
        for word in _WORDS
    }
    assert found == {_WORDS[0]: set(), _WORDS[1]: set(), _WORDS[2]: {kept}}


async def _optimize_pass(store: SearchStore, tmp_path: Path) -> None:
    loop = MaintenanceLoop(
        config=MaintenanceConfig(),
        dispatch_retry=lambda _job: None,
        job_store=JobStore(path=tmp_path / "jobs.json"),
        search_store=store,
        data_dir=tmp_path,
    )
    await loop._run_fts_optimize(_COLLECTION, DEFAULT_NAMESPACE)


async def _prune_pass(store: SearchStore, tmp_path: Path) -> None:
    await store.prune_versions(timedelta(days=1))


@pytest.mark.parametrize("maintenance", [_optimize_pass, _prune_pass], ids=["fts-optimize", "version-pruning"])
async def test_maintenanceBehindARefresh_doesNotBlockWriters(
    indexed_store: SearchStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    maintenance: Callable[[SearchStore, Path], Awaitable[None]],
) -> None:
    refreshing, release = asyncio.Event(), asyncio.Event()
    real_optimize = AsyncTable.optimize

    async def held_optimize(table: AsyncTable, **kwargs: Any) -> Any:
        monkeypatch.setattr(AsyncTable, "optimize", real_optimize)
        refreshing.set()
        await release.wait()
        return await real_optimize(table, **kwargs)

    monkeypatch.setattr(AsyncTable, "optimize", held_optimize)
    refresh = asyncio.create_task(refresh_fts(indexed_store, _COLLECTION))
    await refreshing.wait()
    waiting = asyncio.create_task(maintenance(indexed_store, tmp_path))
    await asyncio.sleep(0.5)  # long enough for the pass to reach the refresh it has to wait for
    assert not waiting.done()

    async with asyncio.timeout(5):
        removed = await indexed_store.delete_document(
            _COLLECTION,
            doc_id_for_source_path(_DOCUMENTS[0]),
            namespace=DEFAULT_NAMESPACE,
            skip_fts_optimize=True,
        )

    assert removed > 0
    release.set()
    await asyncio.gather(refresh, waiting)
