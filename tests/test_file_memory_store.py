"""What the store remembers of a file's tags and expiry date (2026-12-31-020, Task 1.1)."""
from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pyarrow as pa
import pytest

from archon_search._types import normalize_iso_utc
from archon_search.file_memory_store import FileMemory
from archon_search.store import SearchStore

pytestmark = pytest.mark.integration

_DOC_A = "a" * 64
_DOC_B = "b" * 64
_FILE_TIME = "2026-01-02T03:04:05.000006+00:00"


def _date(days: int) -> str:
    return normalize_iso_utc(datetime.now(UTC) + timedelta(days=days))


def _row(doc_id: str, index: int, *, expires_at: str | None, scopes: list[str] | None) -> dict:
    return {
        "doc_id": doc_id,
        "chunk_id": f"{doc_id}-{index:06d}",
        "text": "text",
        "vector": [0.1, 0.2, 0.3, 0.4],
        "source_path": f"/tmp/{doc_id[0]}.txt",
        "indexed_at": _FILE_TIME,
        "file_type": "txt",
        "language": "",
        "metadata": "{}",
        "custom_score": None,
        "ingested_by": "cli",
        "updated_at": _FILE_TIME,
        "acl": None,
        "expires_at": expires_at,
        "scopes": scopes,
    }


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[SearchStore]:
    search_store = SearchStore(tmp_path / "db")
    await search_store.connect()
    await search_store.ensure_collection("col", embedding_dim=4)
    yield search_store
    await search_store.disconnect()


async def _add(store: SearchStore, rows: list[dict]) -> None:
    await (await store._require_connected().open_table("col")).add(rows)


async def test_prune_remembersTagsDateAndFileTime_beforeDelete(
    store: SearchStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    past = _date(-1)
    await _add(store, [
        _row(_DOC_A, 0, expires_at=past, scopes=["user:alice"]),
        _row(_DOC_A, 1, expires_at=past, scopes=["user:alice"]),
        _row(_DOC_B, 0, expires_at=_date(1), scopes=None),
    ])

    async def refuse(*_args: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patched:
        patched.setattr(store._file_memory, "remember", refuse)
        with pytest.raises(OSError):
            await store.prune_expired_chunks("col", "default")
    assert await store.count_chunks("col", "default") == 3, "nothing is deleted that could not be remembered"

    assert await store.prune_expired_chunks("col", "default") == [_DOC_A]

    assert await store.recall_file("col", _DOC_A) == FileMemory(["user:alice"], past, _FILE_TIME)
    assert await store.recall_file("col", _DOC_B) is None


async def test_retention_fromChunks_earliestDate_unmigratedTable(store: SearchStore) -> None:
    earlier, later = _date(1), _date(2)
    await _add(store, [
        _row(_DOC_A, 0, expires_at=later, scopes=["team:x"]),
        _row(_DOC_A, 1, expires_at=earlier, scopes=["team:x"]),
        _row(_DOC_A, 2, expires_at=None, scopes=None),
    ])

    assert await store.document_retention("col", _DOC_A) == FileMemory(["team:x"], earlier, _FILE_TIME)
    assert await store.document_retention("col", _DOC_B) is None
    assert await store.document_retention("missing", _DOC_A) is None

    old_schema = SearchStore._schema(4)
    for name in ("expires_at", "scopes"):
        old_schema = old_schema.remove(old_schema.get_field_index(name))
    old = await store._require_connected().create_table("old", schema=old_schema)
    row = _row(_DOC_A, 0, expires_at=None, scopes=None)
    await old.add(pa.Table.from_pylist([{f.name: row.get(f.name) for f in old_schema}], schema=old_schema))

    assert await store.document_retention("old", _DOC_A) == FileMemory(None, None, _FILE_TIME)


async def test_unwritableMemory_neverFailsDeleteOrDrop(
    store: SearchStore, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    await _add(store, [_row(_DOC_A, 0, expires_at=None, scopes=None)])

    async def broken() -> None:
        raise OSError("corrupt table")

    monkeypatch.setattr(store._file_memory, "_open", broken)

    assert await store.delete_document("col", _DOC_A) == 1
    await store.drop_collection("col", namespace="default")

    assert await store.list_collections() == []
    assert [r.levelname for r in caplog.records if r.name == "archon_search.file_memory_store"] == ["WARNING"] * 2


async def test_forget_onDocumentDeleteAndCollectionDrop_caseInsensitive(store: SearchStore) -> None:
    memory = FileMemory(["user:alice"], _date(-1), _FILE_TIME)
    await store.ensure_collection("other", embedding_dim=4)
    for doc_id in (_DOC_A, _DOC_B):
        await store.remember_file("Col", doc_id, memory)
    await store.remember_file("other", _DOC_A, memory)
    await store.remember_file("col", _DOC_A, FileMemory(None, None, _FILE_TIME))
    assert await store.recall_file("COL", _DOC_A) == FileMemory(None, None, _FILE_TIME)

    # A document that cleanup removed has no chunks left: deleting it still forgets it.
    assert await store.delete_document("col", _DOC_A) == 0
    assert await store.recall_file("col", _DOC_A) is None
    assert await store.recall_file("col", _DOC_B) == memory

    await store.drop_collection("col", namespace="default")

    assert await store.recall_file("col", _DOC_B) is None
    assert await store.recall_file("other", _DOC_A) == memory
    assert [info.name for info in await store.list_collections()] == ["other"]
