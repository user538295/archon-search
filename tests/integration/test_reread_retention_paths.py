"""Folder sync and the reindex job keep a file's tags and expiry date (2026-12-31-020, Task 1.3)."""
from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from archon_search._types import normalize_iso_utc
from archon_search.config import SearchConfig
from archon_search.jobs.model import JobStatus
from archon_search.jobs.store import JobStore
from archon_search.pipeline import SearchPipeline
from archon_search.progress import (
    CollectionProgress,
    IndexingStateStore,
    IndexingStatus,
)
from archon_search.services.reindex_service import ReindexService
from archon_search.store import SearchStore, doc_id_for_source_path
from archon_search.sync import SearchCollectionSync
from tests.integration.conftest import make_real_pipeline

pytestmark = pytest.mark.integration

_COL = "docs"
_TAGS = ["user:alice"]
_HOUR = 3600


async def _tagged_folder(
    pipeline: SearchPipeline, folder: Path, *names: str
) -> dict[str, Path]:
    folder.mkdir()
    files = {name: folder / name for name in names}
    for path in files.values():
        path.write_text(f"# {path.stem}\n\nThe first text.\n", encoding="utf-8")
        result = await pipeline.ingest_file(
            path, _COL, embedder=pipeline._global_embedder, chunk_scopes=_TAGS, chunk_ttl_seconds=_HOUR
        )
        assert result.status == "ok", result.error
    return files


async def _by_file(store: SearchStore) -> dict[str, tuple[Any, ...]]:
    return {
        Path(row["source_path"]).name: (row["scopes"], row["expires_at"], row["text"])
        async for row in store.list_chunks_raw(_COL, "default")
    }


async def test_sync_afterEditAndChunkSizeChange_keepsTagsAndDate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, pipeline = await make_real_pipeline(tmp_path, monkeypatch)
    folder = tmp_path / _COL
    try:
        files = await _tagged_folder(pipeline, folder, "edited.md", "untouched.md")
        before = await _by_file(store)
        state_store = IndexingStateStore(str(tmp_path / "db"))

        def sync(chunk_size: int) -> SearchCollectionSync:
            return SearchCollectionSync(pipeline, state_store=state_store, chunk_size=chunk_size)

        # The collection exists and was never synced: every file is read again ("reindex").
        assert (await sync(128).sync([str(folder)])).errors == []
        assert await _by_file(store) == before

        edited = files["edited.md"]
        mtime = edited.stat().st_mtime + 10
        edited.write_text("# edited\n\nAnother text.\n", encoding="utf-8")
        os.utime(edited, (mtime, mtime))
        await sync(128).sync_collection(_COL, folder)
        after_edit = await _by_file(store)
        assert "Another text" in after_edit["edited.md"][2]
        assert {name: row[:2] for name, row in after_edit.items()} == {name: row[:2] for name, row in before.items()}

        added = folder / "added.md"
        added.write_text("# added\n\nNew.\n", encoding="utf-8")
        assert (await sync(256).sync([str(folder)])).errors == []
        rebuilt = await _by_file(store)
        assert rebuilt.pop("added.md")[:2] == (None, None)
        assert {name: row[:2] for name, row in rebuilt.items()} == {name: row[:2] for name, row in before.items()}
    finally:
        await store.disconnect()


async def test_sync_resumeOfAnInterruptedSync_keepsTagsAndDate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, pipeline = await make_real_pipeline(tmp_path, monkeypatch)
    folder = tmp_path / _COL
    try:
        await _tagged_folder(pipeline, folder, "read.md", "pending.md")
        before = await _by_file(store)
        state_store = IndexingStateStore(str(tmp_path / "db"))
        state_store.update_collection(
            _COL, CollectionProgress(status=IndexingStatus.IN_PROGRESS, total_files=2)
        )

        result = await SearchCollectionSync(pipeline, state_store=state_store).sync([str(folder)])

        assert (result.errors, result.added) == ([], [_COL]), "the interrupted collection is resumed"
        assert await _by_file(store) == before
    finally:
        await store.disconnect()


async def test_reindexJob_keepsTagsAndDate_removedFileStaysRemoved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, pipeline = await make_real_pipeline(tmp_path, monkeypatch)
    folder = tmp_path / _COL
    try:
        files = await _tagged_folder(pipeline, folder, "kept.md", "removed.md")
        table = await store._require_connected().open_table(_COL)
        past = normalize_iso_utc(datetime.now(UTC) - timedelta(minutes=1))
        removed_id = doc_id_for_source_path(files["removed.md"])
        await table.update(where=f"doc_id = '{removed_id}'", updates={"expires_at": past})
        assert await store.prune_expired_chunks(_COL, "default") == [removed_id]
        before = await _by_file(store)

        job_store = JobStore(path=tmp_path / "jobs.json")
        job = job_store.create_reindex(_COL)

        class _Embedders:
            async def get_or_load(self, _model: str) -> Any:
                return pipeline._global_embedder

        service = ReindexService(
            store, SearchConfig(), job_store, MagicMock(), pipeline=pipeline, embedder_cache=_Embedders(),
            state_store=None,
        )
        await service._run_reindex(job, str(folder))

        assert job_store.get(job.job_id).status == JobStatus.DONE
        assert await _by_file(store) == before
        assert list(before) == ["kept.md"]
    finally:
        await store.disconnect()
