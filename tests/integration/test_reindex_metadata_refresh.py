"""The file-details refresh through ``POST /collections/{name}/reindex-metadata`` on a real app (plan S21, S39-S42, S46, S48).

The ``202`` body, statuses, texts and result keys are pinned here; ``ReindexService`` owns the rules behind them.
"""
from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from archon_search.sync import path_to_collection_name
from archon_search.types import JobStatus, MetadataReindexJob
from tests._job_store_faults import failing_job_writes
from tests.integration.conftest import make_real_app, wait_for_job_done

pytestmark = pytest.mark.integration

_OTHER_KEY = "o" * 64
_JOB_KEYS = {
    "job_id", "status", "created_at", "updated_at", "result", "error", "namespace", "progress", "source",
    "source_path", "collection", "retry_count", "output_path", "archive_path", "kind", "migrations_applied",
    "backup_confirmed", "job_type",
}
_RESULT_KEYS = {"processed", "updated", "skipped", "ts_normalized", "warnings"}
_ZERO_COUNTS = {"processed": 0, "updated": 0, "skipped": 0, "ts_normalized": 0, "warnings": []}
_IN_PROGRESS = {"detail": "metadata reindex already in progress for this collection"}
_LEGACY_INDEXED_AT = "2020-01-02T03:04:05+00:00"


class _App:
    def __init__(self, client: TestClient, api_key: str, folder: Path) -> None:
        self.client = client
        self.folder = folder
        self.name = path_to_collection_name(str(folder))
        self.headers = {"Authorization": f"Bearer {api_key}"}
        self.state = client.app.state

    def refresh(self, body: dict[str, Any] | None = None, *, name: str | None = None, headers: Any = None) -> Any:
        return self.client.post(
            f"/collections/{name or self.name}/reindex-metadata", json=body or {}, headers=headers or self.headers
        )

    def ingest(self, file: str, text: str, **options: Any) -> Path:
        path = self.folder / file
        path.write_text(text, encoding="utf-8")
        body = {"collection": self.name, "path": str(path), **options}
        response = self.client.post("/ingest", json=body, headers=self.headers)
        assert response.status_code == 202, response.text
        wait_for_job_done(self.client, response.json()["job_id"], what="ingest")
        return path

    def done(self, response: Any) -> Any:
        assert response.status_code == 202, response.text
        return wait_for_job_done(self.client, response.json()["job_id"], what="refresh")

    def pointer(self) -> str | None:
        meta = self.client.portal.call(self.state.search_store.get_collection_meta, self.name, "default")
        return meta.metadata_reindex_job_id

    def refresh_jobs(self) -> list[MetadataReindexJob]:
        return [job for job in self.state.job_store.list() if isinstance(job, MetadataReindexJob)]

    def rows(self) -> list[dict[str, Any]]:
        async def read() -> list[dict[str, Any]]:
            table = await self.state.search_store._require_connected().open_table(self.name)
            rows = await table.query().to_list()
            for row in rows:
                del row["vector"]
            return sorted(rows, key=lambda row: row["chunk_id"])

        return self.client.portal.call(read)

    def set_columns(self, values: dict[str, str]) -> None:
        async def write() -> None:
            table = await self.state.search_store._require_connected().open_table(self.name)
            await table.update(updates=values)

        self.client.portal.call(write)


@contextmanager
def _app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_App]:
    folder = tmp_path / "docs"
    folder.mkdir()
    toml = f"[collections]\ncollections=[{str(folder)!r}]\n[namespaces]\n\"{_OTHER_KEY}\" = \"tenant\"\n"
    with make_real_app(tmp_path, monkeypatch, toml_content=toml) as (client, _cfg, api_key):
        yield _App(client, api_key, folder)


@contextmanager
def _held_refresh(app: _App) -> Iterator[list[bool]]:
    """Hold every ``SearchStore.reindex_metadata`` call until the block ends; yields the ``dry_run`` of each call."""
    release = threading.Event()
    calls: list[bool] = []
    real = app.state.search_store.reindex_metadata

    async def held(collection: str, *, dry_run: bool, normalize_timestamps: bool) -> Any:
        calls.append(dry_run)
        while not release.is_set():
            await asyncio.sleep(0.01)
        return await real(collection, dry_run=dry_run, normalize_timestamps=normalize_timestamps)

    with patch.object(app.state.search_store, "reindex_metadata", held):
        try:
            yield calls
        finally:
            release.set()


def test_restRefresh_validRequestUnchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S46: path, body, ``202`` job shape, result keys and refusal texts."""
    with _app(tmp_path, monkeypatch) as app:
        app.ingest("a.txt", "Hello world. A test document.")

        response = app.refresh()

        assert response.status_code == 202, response.text
        body = response.json()
        assert set(body) == _JOB_KEYS
        assert (body["status"], body["kind"], body["collection"], body["namespace"]) == (
            "RUNNING", "metadata_reindex", app.name, "default",
        )
        assert (body["result"], body["error"]) == (None, None)
        job = app.done(response)
        assert set(job.result) == _RESULT_KEYS
        assert (job.result["processed"], job.error) == (1, None)
        assert app.pointer() is None

        for name, headers in (("nowhere", None), (app.name, {"Authorization": f"Bearer {_OTHER_KEY}"})):
            refused = app.refresh(name=name, headers=headers)
            assert (refused.status_code, refused.json()) == (404, {"detail": f"Collection {name!r} not found"})
        assert app.client.post(f"/collections/{app.name}/reindex-metadata", headers=app.headers).status_code == 422

        store, app.state.search_store = app.state.search_store, None
        try:
            refused = app.refresh()
        finally:
            app.state.search_store = store
        assert (refused.status_code, refused.json()) == (503, {"detail": "service not ready"})
        assert len(app.refresh_jobs()) == 1


def test_refresh_whileOneRuns_refused_previewAsToday(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S21: a second writing refresh and a preview are refused while a writing one runs; previews record no pointer, so
    they refuse nothing."""
    with _app(tmp_path, monkeypatch) as app:
        app.ingest("a.txt", "Hello world. A test document.")

        with _held_refresh(app):
            first = app.refresh()
            for body in ({}, {"dry_run": True}):
                refused = app.refresh(body)
                assert (refused.status_code, refused.json()) == (409, _IN_PROGRESS)
            assert app.pointer() == first.json()["job_id"]
        app.done(first)

        with _held_refresh(app):
            preview = app.refresh({"dry_run": True})
            assert preview.status_code == 202, preview.text
            assert app.pointer() is None
            writing = app.refresh()
            assert writing.status_code == 202, writing.text
        app.done(preview)
        app.done(writing)


def test_refresh_previewEmptyMissingFileAndLegacyValues(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S39-S42: a preview writes nothing, a refresh changes only the file details, nothing stored answers zero counts, a
    missing file is a warning and a running refresh cannot be cancelled."""
    with _app(tmp_path, monkeypatch) as app:
        empty = app.refresh()
        assert empty.status_code == 202, empty.text
        assert (empty.json()["status"], empty.json()["result"]) == ("DONE", _ZERO_COUNTS)

        path = app.ingest("a.md", "Hello world. A test document.", chunk_ttl_seconds=3600, chunk_scopes=["user:a"])
        app.set_columns({"file_type": "old", "ingested_by": "archon-search-cli", "indexed_at": _LEGACY_INDEXED_AT})
        os.utime(path, (1_600_000_000, 1_600_000_000))
        before = app.rows()
        [row] = before
        assert row["scopes"] == ["user:a"] and row["expires_at"]

        job = app.done(app.refresh({"dry_run": True}))
        assert (job.result["processed"], job.result["updated"], job.result["ts_normalized"]) == (1, 0, 1)
        assert app.rows() == before

        job = app.done(app.refresh({"normalize_timestamps": False}))
        assert (job.result["updated"], job.result["ts_normalized"]) == (1, 0)
        assert app.rows() == [
            {**row, "file_type": "md", "ingested_by": "reindex", "updated_at": "2020-09-13T12:26:40+00:00"}
        ]

        job = app.done(app.refresh())
        assert (job.result["updated"], job.result["ts_normalized"]) == (1, 1)
        assert app.rows() == [
            {
                **row,
                "file_type": "md",
                "ingested_by": "reindex",
                "updated_at": "2020-09-13T12:26:40.000000Z",
                "indexed_at": "2020-01-02T03:04:05.000000Z",
            }
        ]

        path.unlink()
        job = app.done(app.refresh())
        assert job.result["warnings"] == [f"missing-source: {row['source_path']}"]

        with _held_refresh(app):
            running = app.refresh()
            cancel = app.client.delete(f"/jobs/{running.json()['job_id']}", headers=app.headers)
            assert cancel.status_code == 409, cancel.text
            assert cancel.json()["detail"] == "a running metadata reindex cannot be cancelled; it cannot stop safely"
        app.done(running)


def test_refresh_jobOrStartFailure_noRunningJob_nextAccepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S48: a job that cannot be written, a task that cannot be started and a task cancelled before it ran leave no
    running job, and the next refresh is accepted."""
    with _app(tmp_path, monkeypatch) as app:
        app.ingest("a.txt", "Hello world. A test document.")
        runtime = app.state.collection_runtime
        store_calls: list[str] = []
        real = app.state.search_store.reindex_metadata

        async def recording(collection: str, **flags: bool) -> Any:
            store_calls.append(collection)
            return await real(collection, **flags)

        monkeypatch.setattr(app.state.search_store, "reindex_metadata", recording)

        with failing_job_writes():
            refused = app.refresh()
        assert (refused.status_code, refused.json()) == (500, {"detail": "internal error"})
        assert app.refresh_jobs() == []
        assert app.pointer() is None

        with patch.object(runtime, "start_task", side_effect=RuntimeError("no loop")):
            refused = app.refresh()
        assert (refused.status_code, refused.json()) == (500, {"detail": "internal error"})
        [job] = app.refresh_jobs()
        assert (job.status, job.error) == (JobStatus.FAILED, "metadata reindex failed; see the server log for details")
        assert app.pointer() is None

        track = runtime._track

        def cancel_at_once(work: Any, **kwargs: Any) -> Any:
            task = track(work, **kwargs)
            task.cancel()
            return task

        with patch.object(runtime, "_track", cancel_at_once):
            cancelled = app.refresh()
        assert cancelled.status_code == 202, cancelled.text
        job_id = cancelled.json()["job_id"]
        assert app.state.job_store.get(job_id).status is JobStatus.FAILED
        assert store_calls == []

        app.done(app.refresh())
        assert store_calls == [app.name]
        assert app.pointer() is None
