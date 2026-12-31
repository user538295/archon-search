"""SearchStore.list_expiring_documents: one row per file that is overdue or expires by a cutoff (BE-1, C2)."""
from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from lancedb.table import AsyncTable

from archon_search._types import ChunkRecord, ExpiringDocumentInfo, normalize_iso_utc
from archon_search.description_sample import StoreReadError
from archon_search.store import CollectionOwnershipError, SearchStore

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

_BASE = datetime(2030, 1, 1, tzinfo=UTC)


def _at(hours: float) -> str:
    return normalize_iso_utc(_BASE + timedelta(hours=hours))


_NOW = _at(0)
_CUTOFF = _at(24)


def _doc(n: int) -> str:
    return f"{n:064x}"


def _chunk(
    doc: int, idx: int, expires_at: str | None = None, *, acl: list[str] | None = None, path: str | None = None
) -> ChunkRecord:
    return ChunkRecord(
        doc_id=_doc(doc),
        chunk_id=f"{_doc(doc)}-{idx:06d}",
        text="t",
        vector=[0.1, 0.2, 0.3, 0.4],
        source_path=path or f"/docs/{doc}.md",
        indexed_at="2024-01-01T00:00:00+00:00",
        acl=acl,
        expires_at=expires_at,
    )


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[SearchStore]:
    search_store = SearchStore(tmp_path / "db")
    await search_store.connect()
    try:
        yield search_store
    finally:
        await search_store.disconnect()


async def _seed(store: SearchStore, name: str, chunks: list[ChunkRecord], namespace: str = "default") -> None:
    await store.ensure_collection(name, embedding_dim=4)
    await store.ingest_chunks(name, chunks, namespace=namespace, embedding_model="m")


async def _list(store: SearchStore, name: str, namespace: str = "default") -> dict[str, ExpiringDocumentInfo]:
    items = await store.list_expiring_documents(name, namespace, _NOW, _CUTOFF)
    by_doc = {item.doc_id: item for item in items}
    assert len(by_doc) == len(items), "one row per file"
    return by_doc


async def _open(store: SearchStore, name: str):
    return await store._require_connected().open_table(name)


async def test_listExpiringDocuments_rowPerFile(store: SearchStore) -> None:
    await _seed(
        store,
        "col",
        [
            _chunk(1, 0, _at(5)),
            _chunk(1, 1, _at(-2)),
            _chunk(1, 2, _CUTOFF),
            _chunk(1, 3, _at(25)),
            _chunk(1, 4),
            _chunk(2, 0, _NOW),
            _chunk(3, 0, _CUTOFF),
            _chunk(4, 0, _at(24.001)),
            _chunk(5, 0),
        ],
    )

    by_doc = await _list(store, "col")

    assert by_doc == {
        _doc(1): ExpiringDocumentInfo(_doc(1), "/docs/1.md", _at(-2), 3, 5, True),
        _doc(2): ExpiringDocumentInfo(_doc(2), "/docs/2.md", _NOW, 1, 1, False),
        _doc(3): ExpiringDocumentInfo(_doc(3), "/docs/3.md", _CUTOFF, 1, 1, False),
    }

    # the row count that gates the read includes the cutoff itself
    await _seed(store, "at-cutoff", [_chunk(1, 0, _CUTOFF)])
    assert set(await _list(store, "at-cutoff")) == {_doc(1)}


async def test_listExpiringDocuments_visibility(store: SearchStore) -> None:
    await _seed(
        store,
        "col",
        [
            # partly hidden: the hidden chunk is earlier and has the smaller path
            _chunk(1, 0, _at(-5), acl=["team-a"], path="/a/hidden.md"),
            _chunk(1, 1, _at(3), path="/c/later.md"),
            _chunk(1, 2, path="/b/smallest-visible.md"),
            # fully hidden, deny-all included
            _chunk(2, 0, _at(1), acl=["team-a"]),
            _chunk(2, 1, _at(1), acl=[]),
            # only hidden chunks dated inside the window
            _chunk(3, 0, _at(1), acl=["team-a"]),
            _chunk(3, 1, _at(99)),
            _chunk(3, 2),
            _chunk(4, 0, _at(2), acl=["default"]),
        ],
    )

    by_doc = await _list(store, "col")

    assert by_doc == {
        _doc(1): ExpiringDocumentInfo(_doc(1), "/b/smallest-visible.md", _at(3), 1, 2, False),
        _doc(4): ExpiringDocumentInfo(_doc(4), "/docs/4.md", _at(2), 1, 1, False),
    }
    listed = {d.doc_id: d for d in await store.list_documents("col", "default")}
    assert set(listed) == {_doc(1), _doc(3), _doc(4)}
    for doc_id, item in by_doc.items():
        assert (item.source_path, item.chunk_count) == (listed[doc_id].source_path, listed[doc_id].chunk_count)


async def test_listExpiringDocuments_emptyAndErrors(
    store: SearchStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert await _list(store, "no-table") == {}

    await store.ensure_collection("no-rows", embedding_dim=4)
    assert await _list(store, "no-rows") == {}

    await _seed(store, "no-column", [_chunk(1, 0, _at(1))])
    await (await _open(store, "no-column")).drop_columns(["expires_at"])
    assert await _list(store, "no-column") == {}

    await _seed(store, "no-acl", [_chunk(1, 0, _at(1), acl=["team-a"])])
    assert await _list(store, "no-acl") == {}
    await (await _open(store, "no-acl")).drop_columns(["acl"])
    assert set(await _list(store, "no-acl")) == {_doc(1)}

    await _seed(store, "owned", [_chunk(1, 0, _at(1))], namespace="team-a")
    with pytest.raises(CollectionOwnershipError):
        await _list(store, "owned", namespace="team-b")

    await _seed(store, "unreadable", [_chunk(1, 0, _at(1))])
    for data_file in (tmp_path / "db" / "unreadable.lance" / "data").iterdir():
        data_file.write_bytes(b"garbage")
    with pytest.raises(StoreReadError):
        await _list(store, "unreadable")

    await _seed(store, "unopenable", [_chunk(1, 0, _at(1))])
    for manifest in (tmp_path / "db" / "unopenable.lance" / "_versions").iterdir():
        manifest.write_bytes(b"garbage")
    with pytest.raises(StoreReadError):
        await _list(store, "unopenable")

    # the row count works and the row read fails
    await _seed(store, "unread-rows", [_chunk(1, 0, _at(1))])

    def fail_query(self: AsyncTable) -> None:
        raise OSError("boom")

    monkeypatch.setattr(AsyncTable, "query", fail_query)
    with pytest.raises(StoreReadError):
        await _list(store, "unread-rows")


class _SpyTable:
    """The real table, recording the row counts and row reads made on it."""

    def __init__(self, table, calls: list[str]) -> None:
        self._table = table
        self._calls = calls

    def __getattr__(self, name: str):
        return getattr(self._table, name)

    async def count_rows(self, *args, **kwargs):
        self._calls.append("count_rows")
        return await self._table.count_rows(*args, **kwargs)

    def query(self):
        self._calls.append("query")
        return self._table.query()


def _spy_on_reads(store: SearchStore, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    db = store._require_connected()
    real_open = db.open_table

    async def open_table(name: str):
        table = await real_open(name)
        return _SpyTable(table, calls) if name in ("big", "undated", "later") else table

    monkeypatch.setattr(db, "open_table", open_table)
    return calls


async def test_listExpiringDocuments_noCeiling(store: SearchStore, monkeypatch: pytest.MonkeyPatch) -> None:
    bulk = 10_500
    await _seed(
        store,
        "big",
        [_chunk(1, i, _at(10)) for i in range(bulk)] + [_chunk(2, 0, _at(1))],
    )
    await _seed(store, "undated", [_chunk(1, 0)])
    await _seed(store, "later", [_chunk(1, 0, _at(99))])
    calls = _spy_on_reads(store, monkeypatch)

    by_doc = await _list(store, "big")

    assert calls == ["count_rows", "query"]
    assert by_doc[_doc(1)].expiring_chunk_count == bulk
    assert by_doc[_doc(1)].chunk_count == bulk
    assert by_doc[_doc(2)].earliest_expires_at == _at(1)

    for nothing_in_range in ("undated", "later"):
        calls.clear()
        assert await _list(store, nothing_in_range) == {}
        assert calls == ["count_rows"], nothing_in_range
