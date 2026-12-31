"""``SearchStore.delete_document`` over a real store: the hidden-document refusal and its read failures (roadmap S11)."""
from __future__ import annotations

import hashlib
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from lancedb.table import AsyncTable

from archon_search._types import ChunkRecord
from archon_search.store import (
    CollectionOwnershipError,
    DocumentHidden,
    SearchStore,
    StoreReadError,
)

pytestmark = pytest.mark.integration

_DIM = 4
_COL = "col"
_NS = "team-a"


def _doc_id(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()


def _chunk(doc: str, idx: int, *, acl: list[str] | None = None) -> ChunkRecord:
    doc_id = _doc_id(doc)
    return ChunkRecord(
        doc_id=doc_id,
        chunk_id=f"{doc_id}-{idx:06d}",
        text=f"{doc} {idx}",
        vector=[0.1] * _DIM,
        source_path=f"/d/{doc}.md",
        indexed_at="2024-01-01T00:00:00+00:00",
        acl=acl,
    )


@asynccontextmanager
async def _seeded(db_path: Path, chunks: list[ChunkRecord]):
    store = SearchStore(db_path)
    await store.connect()
    try:
        await store.ensure_collection(_COL, _DIM, namespace=_NS)
        await store.ingest_chunks(_COL, chunks, embedding_model="m", namespace=_NS)
        yield store
    finally:
        await store.disconnect()


async def _counts(store: SearchStore) -> tuple[int, int, int]:
    """(stored chunks, the meta row's chunk_count, the meta row's doc_count)."""
    meta = await store.get_collection_meta(_COL, namespace=_NS)
    assert meta is not None
    return await store.count_chunks(_COL, _NS), meta.chunk_count, meta.doc_count


@pytest.mark.asyncio
async def test_storeDelete_noViewer_removesHiddenDocumentsAndSubtractsCounts(tmp_path: Path) -> None:
    """Ingest replace, sync and maintenance name no viewer: a chunk ACL never stops them."""
    chunks = [
        _chunk("by-id", 0, acl=["other"]),
        _chunk("by-id", 1, acl=[]),
        _chunk("by-path", 0, acl=["other"]),
        _chunk("kept", 0),
    ]
    async with _seeded(tmp_path / "db", chunks) as store:
        assert await _counts(store) == (4, 4, 3)

        assert await store.delete_document(_COL, _doc_id("by-id"), namespace=_NS) == 2
        assert await _counts(store) == (2, 2, 2)

        # delete_by_source_path derives the doc_id from the path, so store one under that derivation
        path = str(tmp_path / "synced.md")
        synced = _chunk("unused", 0, acl=["other"])
        synced.doc_id = hashlib.sha256(str(Path(path).resolve()).encode()).hexdigest()
        synced.chunk_id = f"{synced.doc_id}-000000"
        synced.source_path = path
        await store.ingest_chunks(_COL, [synced], embedding_model="m", namespace=_NS)

        assert await store.delete_by_source_path(_COL, path, namespace=_NS) == 1
        assert await _counts(store) == (2, 2, 2)


@pytest.mark.asyncio
async def test_storeDelete_hiddenRefused_partlyHiddenRemovedWhole(tmp_path: Path) -> None:
    chunks = [
        _chunk("hidden", 0, acl=["other"]),
        _chunk("hidden", 1, acl=[]),
        _chunk("partly", 0),
        _chunk("partly", 1, acl=["other"]),
    ]
    async with _seeded(tmp_path / "db", chunks) as store:
        # not a read error, although the refusal is decided by a read
        with pytest.raises(DocumentHidden):
            await store.delete_document(_COL, _doc_id("hidden"), namespace=_NS, visible_to=_NS)
        assert await _counts(store) == (4, 4, 2)
        assert not store.lock_for(_COL).locked()

        assert await store.delete_document(_COL, _doc_id("absent"), namespace=_NS, visible_to=_NS) == 0
        assert await store.delete_document(_COL, _doc_id("partly"), namespace=_NS, visible_to=_NS) == 2
        assert await _counts(store) == (2, 2, 1)

        # a table from before the acl column existed has no hidden chunk
        table = await store._require_connected().open_table(_COL)
        await table.drop_columns(["acl"])
        assert await store.delete_document(_COL, _doc_id("hidden"), namespace=_NS, visible_to=_NS) == 2
        assert await _counts(store) == (0, 0, 0)


@pytest.mark.asyncio
async def test_storeDelete_readFailureRaisesStoreReadError(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async with _seeded(tmp_path / "db", [_chunk("a", 0)]) as store:
        real_query = AsyncTable.query
        for failing_table in ("_archon_collection_meta", _COL):  # the ownership read, then the ACL read

            def _query(table: AsyncTable, *, fail: str = failing_table):
                if table.name == fail:
                    raise OSError("boom")
                return real_query(table)

            with monkeypatch.context() as patch:
                patch.setattr(AsyncTable, "query", _query)
                with pytest.raises(StoreReadError):
                    await store.delete_document(_COL, _doc_id("a"), namespace=_NS, visible_to=_NS)
            assert await _counts(store) == (1, 1, 1), failing_table
            assert not store.lock_for(_COL).locked()

        with pytest.raises(CollectionOwnershipError):
            await store.delete_document(_COL, _doc_id("a"), namespace="team-b", visible_to="team-b")
        assert await _counts(store) == (1, 1, 1)
        with pytest.raises(ValueError):
            await store.delete_document(_COL, _doc_id("a"), namespace="not a namespace")
        assert await store.delete_document("absent", _doc_id("a"), namespace=_NS, visible_to=_NS) == 0
