"""Roadmap S17 BE-6 (C2, S14, S29) — the folder ingest can isolate a failing file and stop between files.

Opt-in (``isolate_failures``, ``should_stop``); without it a raising file still aborts the run.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from archon_search.pipeline import FILE_INGEST_FAILED_DETAIL, SearchPipeline
from archon_search.store import doc_id_for_source_path

from .conftest import make_pipeline


def _write_docs(directory: Path, body: str = "first") -> list[Path]:
    files = [directory / f"doc{index}.md" for index in range(3)]
    for file in files:
        file.write_text(f"# {file.stem}\n\n{body} content of {file.stem}.\n")
    return files


def _fail_writes_of(store: Any, monkeypatch: pytest.MonkeyPatch, file: Path, error: BaseException) -> None:
    """Make the chunk write of *file* raise *error*: its old chunks are already deleted by then."""
    original = store.ingest_chunks
    doc_id = doc_id_for_source_path(file)

    async def failing(collection: str, chunks: list[Any], **kwargs: Any) -> Any:
        if chunks[0].doc_id == doc_id:
            raise error
        return await original(collection, chunks, **kwargs)

    monkeypatch.setattr(store, "ingest_chunks", failing)


async def _indexed_folder(store: Any, collection: str, tmp_path: Path) -> tuple[SearchPipeline, list[Path]]:
    """A folder of three files, ingested once and then edited."""
    pipeline = make_pipeline(store)
    files = _write_docs(tmp_path)
    await pipeline.ingest_directory(tmp_path, collection, embedder=pipeline._global_embedder)
    _write_docs(tmp_path, body="second")
    return pipeline, files


async def _texts(store: Any, collection: str, file: Path) -> str:
    chunks = await store.get_chunks_by_ids(collection, [f"{doc_id_for_source_path(file)}-000000"])
    return " ".join(chunk["text"] for chunk in chunks)


def _record_finalizes(store: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The collections a batch finalization stamped (only the finalization calls ``touch_last_indexed``)."""
    original = store.touch_last_indexed
    stamped: list[str] = []

    async def recording(collection: str, *args: Any, **kwargs: Any) -> None:
        stamped.append(collection)
        await original(collection, *args, **kwargs)

    monkeypatch.setattr(store, "touch_last_indexed", recording)
    return stamped


async def _assert_recomputed(store: Any, collection: str) -> None:
    """The row counts what is stored now."""
    meta = await store.get_collection_meta(collection)
    assert meta.needs_recompute is False
    assert meta.mutations_since_recompute == 0
    assert meta.doc_count == await store.count_documents(collection)


@pytest.mark.asyncio
async def test_isolatedFolderIngest_oneRaisingFile_othersDone_allCounted(
    connected_store, col_name, tmp_path, monkeypatch
):
    pipeline, files = await _indexed_folder(connected_store, col_name, tmp_path)
    _fail_writes_of(connected_store, monkeypatch, files[1], OSError("disk full"))
    completed: list[Path] = []
    progress: list[tuple[int, int]] = []

    results = await pipeline.ingest_directory(
        tmp_path, col_name, embedder=pipeline._global_embedder, isolate_failures=True,
        on_file_complete=completed.append, progress_cb=lambda done, total: progress.append((done, total)),
    )

    assert [(r.status, r.error) for r in results] == [
        ("ok", None), ("error", FILE_INGEST_FAILED_DETAIL), ("ok", None),
    ]
    assert results[1].source_path == str(files[1])
    assert completed == [files[0], files[2]]
    assert progress == [(1, 3), (2, 3), (3, 3)]
    assert "second" in await _texts(connected_store, col_name, files[2])


@pytest.mark.asyncio
async def test_isolatedFolderIngest_stopsBeforeNextFile_finalizesRewritten(
    connected_store, col_name, tmp_path, monkeypatch
):
    """The one file processed lost its old chunks and got no new ones: no ``ok`` result, yet the row is settled."""
    pipeline, files = await _indexed_folder(connected_store, col_name, tmp_path)
    stamped = _record_finalizes(connected_store, monkeypatch)
    _fail_writes_of(connected_store, monkeypatch, files[0], OSError("disk full"))
    stop_answers = iter([False, True])

    results = await pipeline.ingest_directory(
        tmp_path, col_name, embedder=pipeline._global_embedder,
        isolate_failures=True, should_stop=lambda: next(stop_answers),
    )

    assert [r.status for r in results] == ["error"]
    assert "first" in await _texts(connected_store, col_name, files[1])
    assert stamped == [col_name]
    await _assert_recomputed(connected_store, col_name)


@pytest.mark.asyncio
async def test_isolatedFolderIngest_cancelledMidRun_finalizesRewritten(
    connected_store, col_name, tmp_path, monkeypatch
):
    pipeline, files = await _indexed_folder(connected_store, col_name, tmp_path)
    stamped = _record_finalizes(connected_store, monkeypatch)
    _fail_writes_of(connected_store, monkeypatch, files[0], asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        await pipeline.ingest_directory(
            tmp_path, col_name, embedder=pipeline._global_embedder, isolate_failures=True
        )

    assert stamped == [col_name]
    await _assert_recomputed(connected_store, col_name)


@pytest.mark.asyncio
async def test_folderIngest_withoutOptIn_unchanged(connected_store, col_name, tmp_path, monkeypatch):
    pipeline, files = await _indexed_folder(connected_store, col_name, tmp_path)
    stamped = _record_finalizes(connected_store, monkeypatch)
    _fail_writes_of(connected_store, monkeypatch, files[1], OSError("disk full"))

    with pytest.raises(OSError, match="disk full"):
        await pipeline.ingest_directory(tmp_path, col_name, embedder=pipeline._global_embedder)

    assert "first" in await _texts(connected_store, col_name, files[2])
    assert stamped == []
