"""A re-read keeps a file's tags and expiry date, and a removed file stays removed (2026-12-31-020, Task 1.2)."""
from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from archon_search._types import IngestResult, normalize_iso_utc
from archon_search.pipeline import SearchPipeline
from archon_search.store import SearchStore, doc_id_for_source_path
from tests.integration.conftest import make_real_pipeline

pytestmark = pytest.mark.integration

_COL = "col"
_TAGS = ["user:alice"]
_HOUR = 3600
_WEEK = 7 * 24 * 3600


@pytest.fixture
async def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[SearchStore, SearchPipeline]]:
    store, pipeline = await make_real_pipeline(tmp_path, monkeypatch)
    yield store, pipeline
    await store.disconnect()


@pytest.fixture
def doc(tmp_path: Path) -> Path:
    path = tmp_path / "doc.md"
    path.write_text("# Title\n\nThe first text.\n", encoding="utf-8")
    return path


def _edit(path: Path) -> None:
    mtime = path.stat().st_mtime + 10
    path.write_text("# Title\n\nAnother text.\n", encoding="utf-8")
    os.utime(path, (mtime, mtime))


async def _ingest(pipeline: SearchPipeline, path: Path, **kwargs: Any) -> IngestResult:
    result = await pipeline.ingest_file(path, _COL, embedder=pipeline._global_embedder, **kwargs)
    assert result.status == "ok", result.error
    return result


async def _rows(store: SearchStore) -> list[dict[str, Any]]:
    return [row async for row in store.list_chunks_raw(_COL, "default")]


async def _kept(store: SearchStore) -> tuple[list[str] | None, str | None]:
    rows = await _rows(store)
    assert rows
    assert len({(tuple(r["scopes"] or ()), r["expires_at"]) for r in rows}) == 1
    return rows[0]["scopes"], rows[0]["expires_at"]


async def _set_default_ttl(store: SearchStore, seconds: int) -> None:
    async with store.locked_collection_meta(_COL, "default") as meta:
        assert meta is not None
        meta.default_ttl_seconds = seconds
        await store.update_collection_meta(meta, _locked_by_caller=True)


async def _remove_by_cleanup(store: SearchStore, doc: Path) -> str:
    """Date the file's chunks in the past, then run cleanup; return that date."""
    past = normalize_iso_utc(datetime.now(UTC) - timedelta(minutes=1))
    table = await store._require_connected().open_table(_COL)
    await table.update(where="true", updates={"expires_at": past})
    assert await store.prune_expired_chunks(_COL, "default") == [doc_id_for_source_path(doc)]
    return past


async def test_reread_keepsTagsAndDate_alsoEdited_noDateStaysNone(
    world: tuple[SearchStore, SearchPipeline], doc: Path, tmp_path: Path
) -> None:
    store, pipeline = world
    await _ingest(pipeline, doc, chunk_scopes=_TAGS, chunk_ttl_seconds=_HOUR)
    kept = await _kept(store)
    await _set_default_ttl(store, _WEEK)

    await _ingest(pipeline, doc, reread=True)
    assert await _kept(store) == kept

    _edit(doc)
    results = await pipeline.ingest_directory(tmp_path, _COL, "*.md", embedder=pipeline._global_embedder, reread=True)
    assert [r.status for r in results] == ["ok"]
    assert await _kept(store) == kept
    assert "Another text" in (await _rows(store))[0]["text"]

    table = await store._require_connected().open_table(_COL)
    await table.update(where="true", updates={"expires_at": None})
    await _ingest(pipeline, doc, reread=True)
    assert await _kept(store) == (_TAGS, None), "the collection's default must not be applied"


async def test_reread_removedFile_skippedUntilEdited_thenOldTagsNewDate(
    world: tuple[SearchStore, SearchPipeline], doc: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, pipeline = world
    await _ingest(pipeline, doc, chunk_scopes=_TAGS, chunk_ttl_seconds=_HOUR)
    await _set_default_ttl(store, _WEEK)
    await _remove_by_cleanup(store, doc)
    doc_id = doc_id_for_source_path(doc)
    # The metadata refresh rewrites the format of a stored file time: the same instant is not an edit.
    memory = await store.recall_file(_COL, doc_id)
    assert memory is not None
    await store.remember_file(_COL, doc_id, replace(memory, updated_at=normalize_iso_utc(memory.updated_at)))

    async def refuse(_path: Path) -> str:
        raise AssertionError("a removed file is not parsed")

    with monkeypatch.context() as patched:
        patched.setattr(pipeline._parser, "parse", refuse)
        result = await _ingest(pipeline, doc, reread=True)
    assert result.chunks_created == 0
    assert await _rows(store) == []

    _edit(doc)
    before = normalize_iso_utc(datetime.now(UTC) + timedelta(seconds=_WEEK))
    await _ingest(pipeline, doc, reread=True)
    after = normalize_iso_utc(datetime.now(UTC) + timedelta(seconds=_WEEK))

    scopes, expires_at = await _kept(store)
    assert scopes == _TAGS
    assert expires_at is not None and before <= expires_at <= after
    assert await store.recall_file(_COL, doc_id) is None


async def test_reread_unreadableRememberedFileTime_countsAsEdited(
    world: tuple[SearchStore, SearchPipeline], doc: Path
) -> None:
    store, pipeline = world
    await _ingest(pipeline, doc, chunk_scopes=_TAGS, chunk_ttl_seconds=_HOUR)
    await _remove_by_cleanup(store, doc)
    doc_id = doc_id_for_source_path(doc)
    memory = await store.recall_file(_COL, doc_id)
    assert memory is not None
    # An imported archive's ``updated_at`` is stored as it came.
    await store.remember_file(_COL, doc_id, replace(memory, updated_at="last tuesday"))

    assert (await _ingest(pipeline, doc, reread=True)).chunks_created > 0
    assert (await _kept(store))[0] == _TAGS


async def test_userIngest_failedWrite_nextReadUsesTheRequestsTagsAndDate(
    world: tuple[SearchStore, SearchPipeline], doc: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, pipeline = world
    await _ingest(pipeline, doc, chunk_scopes=["user:old"])
    await _set_default_ttl(store, _WEEK)

    async def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    before = normalize_iso_utc(datetime.now(UTC) + timedelta(seconds=_HOUR))
    with monkeypatch.context() as patched:
        patched.setattr(store, "ingest_chunks", fail)
        with pytest.raises(OSError):
            await _ingest(pipeline, doc, chunk_scopes=_TAGS, chunk_ttl_seconds=_HOUR)
    after = normalize_iso_utc(datetime.now(UTC) + timedelta(seconds=_HOUR))
    assert await _rows(store) == []

    await _ingest(pipeline, doc, reread=True)

    scopes, expires_at = await _kept(store)
    assert scopes == _TAGS
    assert expires_at is not None and before <= expires_at <= after


async def test_reread_duringCleanup_keepsTheTags(
    world: tuple[SearchStore, SearchPipeline], doc: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, pipeline = world
    await _ingest(pipeline, doc, chunk_scopes=_TAGS, chunk_ttl_seconds=_HOUR)
    past = normalize_iso_utc(datetime.now(UTC) - timedelta(minutes=1))
    table = await store._require_connected().open_table(_COL)
    await table.update(where="true", updates={"expires_at": past})
    remember = store._file_memory.remember
    rereads: list[asyncio.Task[IngestResult]] = []

    async def remember_then_reread(*args: Any) -> None:
        await remember(*args)
        rereads.append(asyncio.create_task(_ingest(pipeline, doc, reread=True)))
        # Between cleanup's two steps: the re-read either finishes here or is held back until cleanup is done.
        await asyncio.wait(rereads, timeout=0.5)

    with monkeypatch.context() as patched:
        patched.setattr(store._file_memory, "remember", remember_then_reread)
        await store.prune_expired_chunks(_COL, "default")
    await rereads[0]

    held = await store.document_retention(_COL, doc_id_for_source_path(doc)) or await store.recall_file(
        _COL, doc_id_for_source_path(doc)
    )
    assert held is not None and (held.scopes, held.expires_at) == (_TAGS, past)


async def test_userIngest_replacesTagsAndDate_andForgets(
    world: tuple[SearchStore, SearchPipeline], doc: Path
) -> None:
    store, pipeline = world
    await _ingest(pipeline, doc, chunk_scopes=_TAGS, chunk_ttl_seconds=_HOUR)
    await _remove_by_cleanup(store, doc)
    doc_id = doc_id_for_source_path(doc)

    await _ingest(pipeline, doc)

    assert await _kept(store) == (None, None)
    assert await store.recall_file(_COL, doc_id) is None

    # A user's ingest of a file that now holds no text writes nothing, and still forgets.
    await _remove_by_cleanup(store, doc)
    assert await store.recall_file(_COL, doc_id) is not None
    doc.write_text("", encoding="utf-8")
    assert (await _ingest(pipeline, doc)).chunks_created == 0
    assert await store.recall_file(_COL, doc_id) is None


@pytest.mark.parametrize("removed_by_cleanup", [False, True])
async def test_reread_failedWrite_keepsTagsForNextRead(
    world: tuple[SearchStore, SearchPipeline],
    doc: Path,
    monkeypatch: pytest.MonkeyPatch,
    removed_by_cleanup: bool,
) -> None:
    store, pipeline = world
    await _ingest(pipeline, doc, chunk_scopes=_TAGS, chunk_ttl_seconds=_HOUR)
    kept = await _kept(store)
    await _set_default_ttl(store, _WEEK)
    if removed_by_cleanup:
        await _remove_by_cleanup(store, doc)
        _edit(doc)

    async def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patched:
        patched.setattr(store, "ingest_chunks", fail)
        with pytest.raises(OSError):
            await _ingest(pipeline, doc, reread=True)
    assert await _rows(store) == []

    await _ingest(pipeline, doc, reread=True)

    scopes, expires_at = await _kept(store)
    assert scopes == _TAGS
    if removed_by_cleanup:
        assert expires_at is not None and expires_at > kept[1]
    else:
        assert expires_at == kept[1]
    assert await store.recall_file(_COL, doc_id_for_source_path(doc)) is None
