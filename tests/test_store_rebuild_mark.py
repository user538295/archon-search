"""The store's rebuild mark refuses every chunk write at once (S17 BE-12, contract C3), on a real LanceDB."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator, Awaitable
from pathlib import Path
from types import SimpleNamespace

import pytest

from archon_search._types import ChunkRecord
from archon_search.store import (
    CollectionLockNotHeldError,
    SearchStore,
    StoreBusyError,
    StoreRebuildingError,
)
from archon_search.sync import SearchCollectionSync
from archon_search.types import MigrationKind, MigrationSpec

pytestmark = pytest.mark.integration

_COL = "col"
_OTHER = "other"
_MODEL = "model-a"
_PAST = "2020-01-01T00:00:00.000000Z"
_IN_PLACE = MigrationSpec("migrate_namespace", MigrationKind.IN_PLACE, "", 1)
_REWRITE = MigrationSpec("never_reached", MigrationKind.REWRITE, "", 1)


def _chunk(seed: str, **extra: object) -> ChunkRecord:
    doc_id = hashlib.sha256(seed.encode()).hexdigest()
    return ChunkRecord(
        doc_id=doc_id,
        chunk_id=f"{doc_id}-000000",
        text=seed,
        vector=[1.0, 0.0, 0.0, 0.0],
        source_path=f"/tmp/{seed}.md",
        indexed_at=_PAST,
        ingested_by="cli",
        file_type="stale",
        **extra,
    )


_KEPT = _chunk("kept")
_EXPIRED = _chunk("expired", expires_at=_PAST)


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[SearchStore]:
    search_store = SearchStore(tmp_path / "db")
    await search_store.connect()
    await search_store.ensure_collection(_COL, embedding_dim=4)
    await search_store.ingest_chunks(_COL, [_KEPT, _EXPIRED], embedding_model=_MODEL)
    yield search_store
    await search_store.disconnect()


async def _mark(store: SearchStore, collection: str = _COL) -> None:
    async with store.lock_for(collection):
        store.model_switch.mark_rebuilding(collection)


async def _enter_writer(store: SearchStore) -> None:
    async with store.collection_writer(_COL):
        pytest.fail("a writer of a marked collection was registered")


def _chunk_writes(store: SearchStore) -> dict[str, Awaitable[object]]:
    return {
        "collection_writer": _enter_writer(store),
        "ingest_chunks": store.ingest_chunks(_COL, [_chunk("new")], embedding_model=_MODEL),
        "delete_document": store.delete_document(_COL, _KEPT.doc_id),
        "prune_expired_chunks": store.prune_expired_chunks(_COL, "default"),
        "reindex_metadata": store.reindex_metadata(_COL),
        "apply_rewrite_migration": store.apply_rewrite_migration(_COL, "default", _REWRITE),
    }


async def _rows(store: SearchStore) -> list[tuple[str, str]]:
    table = await store._require_connected().open_table(_COL)
    return sorted((r["text"], r["file_type"]) for r in await table.query().to_list())


_SEEDED = [("expired", "stale"), ("kept", "stale")]


async def test_markedCollection_everyChunkWriterRefused_metadataPreviewAndReadsWork(store: SearchStore) -> None:
    await _mark(store, _COL.upper())  # keyed as ``lock_for``
    assert store.model_switch.refuses_writes(_COL)
    assert not store.model_switch.refuses_writes(_OTHER)

    # The lock is held, so a writer that waited for it instead of refusing at once would time out here.
    async with store.lock_for(_COL):
        writes = _chunk_writes(store)
        # Any marked collection refuses an in-place migration: it touches every table.
        writes["apply_in_place_migrations"] = store.apply_in_place_migrations(_OTHER, "default", [_IN_PLACE])
        for name, write in writes.items():
            with pytest.raises(StoreBusyError) as refused:
                await asyncio.wait_for(write, timeout=5)
            assert isinstance(refused.value, StoreRebuildingError), name
            assert "lock acquisition" not in str(refused.value), name

    assert not store.has_active_writer(_COL)
    assert await _rows(store) == _SEEDED

    assert (await store.reindex_metadata(_COL, dry_run=True)).processed == 2
    assert await store.count_chunks(_COL, "default") == 2
    async with store.locked_collection_meta(_COL) as meta:
        assert meta is not None
        meta.description = "edited during the rebuild"
        await store.update_collection_meta(meta, _locked_by_caller=True)

    store.model_switch.clear_rebuilding(_COL)
    assert not store.model_switch.refuses_writes(_COL)
    async with store.collection_writer(_COL):
        assert store.has_active_writer(_COL)
    assert await store.delete_document(_COL, _KEPT.doc_id) == 1
    assert await store.apply_in_place_migrations(_COL, "default", [_IN_PLACE])


async def test_markSetWhileWritersQueueForTheLock_refusedOnceTheyGetIt(store: SearchStore) -> None:
    lock = store.lock_for(_COL)
    async with lock:
        tasks = {name: asyncio.create_task(write) for name, write in _chunk_writes(store).items()}
        async with asyncio.timeout(5):
            while len(lock._waiters or ()) < len(tasks):
                await asyncio.sleep(0.01)
        store.model_switch.mark_rebuilding(_COL)

    results = await asyncio.wait_for(asyncio.gather(*tasks.values(), return_exceptions=True), timeout=5)

    assert {name: type(result) for name, result in zip(tasks, results)} == dict.fromkeys(tasks, StoreRebuildingError)
    assert not store.has_active_writer(_COL)
    assert await _rows(store) == _SEEDED


async def test_markRebuilding_withoutTheCollectionLock_raises(store: SearchStore) -> None:
    with pytest.raises(CollectionLockNotHeldError):
        store.model_switch.mark_rebuilding(_COL)

    assert not store.model_switch.refuses_writes(_COL)


async def test_markBetweenPruneBatches_prunedDocumentsStillReturned(
    store: SearchStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    second = _chunk("expired too", expires_at=_PAST)
    await store.ingest_chunks(_COL, [second], embedding_model=_MODEL)
    monkeypatch.setattr("archon_search.store._EXPIRING_SCAN_CEILING", 1)
    remember = store._file_memory.remember

    async def mark_then_remember(*args: object) -> None:
        store.model_switch.mark_rebuilding(_COL)  # the first batch holds the lock
        await remember(*args)

    monkeypatch.setattr(store._file_memory, "remember", mark_then_remember)

    pruned = await store.prune_expired_chunks(_COL, "default")

    assert len(pruned) == 1
    assert pruned[0] in {_EXPIRED.doc_id, second.doc_id}
    assert await store.count_chunks(_COL, "default") == 2  # the other expired one waits for a later pass


async def test_inPlaceMigration_reportedWhileItRuns_alsoWhenItFails(
    store: SearchStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool] = []

    async def failing_migration() -> None:
        seen.append(store.model_switch.is_migrating_in_place())
        raise RuntimeError("boom")

    monkeypatch.setattr(store, _IN_PLACE.name, failing_migration)
    assert not store.model_switch.is_migrating_in_place()

    with pytest.raises(RuntimeError, match="boom"):
        await store.apply_in_place_migrations(_COL, "default", [_IN_PLACE])

    assert seen == [True]
    assert not store.model_switch.is_migrating_in_place()


async def test_syncOfRebuildingCollection_logsTheRebuild_notALockTimeout(
    store: SearchStore, caplog: pytest.LogCaptureFixture
) -> None:
    await _mark(store)
    sync = SearchCollectionSync.__new__(SearchCollectionSync)
    sync._pipeline = SimpleNamespace(store=store)

    async def write() -> None:
        pytest.fail("a rebuilding collection was written")

    with caplog.at_level(logging.WARNING, logger="archon_search.sync"):
        still_configured, error = await sync._write_collection(_COL, "/tmp/col", write)

    assert still_configured
    assert error
    assert "rebuilt" in caplog.text
    assert "lock was not acquired" not in caplog.text
