"""``POST /collections/{name}/reindex`` over a real app: the refusals, the job it answers and what a re-read of the
folder reports (counts, missing folder, failing files, cancel)."""
from __future__ import annotations

import asyncio
import dataclasses
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search import constants as _constants
from archon_search.collection_meta import CollectionMeta
from archon_search.jobs.model import JobStatus
from archon_search.sync import path_to_collection_name
from tests._job_store_faults import failing_job_writes
from tests.integration.conftest import ingest_file_via_path, make_real_app

pytestmark = pytest.mark.integration

_TERMINAL = {"DONE", "FAILED", "CANCELLED"}
_NEVER_INDEXED = "nothing to reindex: this folder has never been indexed"
_NOTHING_TO_READ = "nothing to reindex: the collection has no source folder and no pending model change"


@dataclasses.dataclass
class _App:
    client: TestClient
    config: Any
    headers: dict[str, str]
    api_key: str
    folder: Path
    name: str

    @property
    def store(self) -> Any:
        return self.client.app.state.search_store

    @property
    def jobs(self) -> Any:
        return self.client.app.state.job_store

    def write(self, *names: str) -> list[Path]:
        paths = [self.folder / name for name in names]
        for path in paths:
            path.write_text(f"# {path.stem}\n\nText about {path.stem}.\n", encoding="utf-8")
        return paths

    def index(self, *names: str) -> None:
        for path in self.write(*names):
            ingest_file_via_path(self.client, self.name, str(path), api_key=self.api_key)

    def row(self, name: str | None = None) -> CollectionMeta:
        meta = self.client.portal.call(self.store.get_collection_meta, name or self.name, "default")
        assert meta is not None
        return meta

    def put_row(self, **changes: object) -> None:
        self.client.portal.call(self.store.update_collection_meta, dataclasses.replace(self.row(), **changes))

    def reindex(self, name: str | None = None) -> Any:
        return self.client.post(f"/collections/{name or self.name}/reindex", headers=self.headers)

    def finish(self, response: Any) -> dict[str, Any]:
        assert response.status_code == 202, response.text
        job_id = response.json()["job_id"]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            job = self.client.get(f"/jobs/{job_id}", headers=self.headers).json()
            if job["status"] in _TERMINAL:
                return job
            time.sleep(0.02)
        raise AssertionError(f"job {job_id} did not end")


@contextmanager
def _app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_App]:
    folder = tmp_path / "docs"
    folder.mkdir()
    with make_real_app(tmp_path, monkeypatch) as (client, config, api_key):
        config.collections.append(str(folder))
        yield _App(
            client, config, {"Authorization": f"Bearer {api_key}"}, api_key, folder, path_to_collection_name(str(folder))
        )


def _counts(succeeded: int, failed: int) -> dict[str, object]:
    return {"unit": "files", "succeeded": succeeded, "failed": failed}


def test_restReindex_validRequest202Unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _app(tmp_path, monkeypatch) as app:
        app.index("a.md", "b.md")

        response = app.reindex()

        assert response.status_code == 202, response.text
        body = response.json()
        assert (body["status"], body["result"], body["error"]) == ("PENDING", None, None)
        job = app.finish(response)
        assert (job["status"], job["result"], job["error"]) == ("DONE", _counts(2, 0), None)
        assert app.row().reindex_job_id is None


def test_reindex_refusalTable_orderAndTexts_nothingChanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _app(tmp_path, monkeypatch) as app:

        def refused(status: int, body: dict[str, str], name: str | None = None) -> None:
            jobs = app.jobs.list()
            rows = app.client.portal.call(app.store.get_all_collections_meta)
            response = app.reindex(name)
            assert (response.status_code, response.json()) == (status, body), response.text
            assert app.jobs.list() == jobs
            assert app.client.portal.call(app.store.get_all_collections_meta) == rows

        refused(404, {"detail": "Collection 'nowhere' not found"}, "nowhere")
        refused(422, {"detail": _NEVER_INDEXED})

        app.index("a.md")
        note = tmp_path / "note.md"
        note.write_text("# note\n\nLoose.\n", encoding="utf-8")
        ingest_file_via_path(app.client, "loose", str(note), api_key=app.api_key)
        running = app.jobs.create_reindex("loose")
        # "Nothing to read" comes before "already running": both hold here.
        app.client.portal.call(
            app.store.update_collection_meta, dataclasses.replace(app.row("loose"), reindex_job_id=running.job_id)
        )
        refused(422, {"detail": _NOTHING_TO_READ}, "loose")

        running = app.jobs.create_reindex(app.name)
        refresh = app.jobs.create_metadata_reindex(app.name)
        app.put_row(reindex_job_id=running.job_id, metadata_reindex_job_id=refresh.job_id)
        for status in (JobStatus.PENDING, JobStatus.RUNNING, JobStatus.CANCELLING):
            app.jobs.update(running.job_id, status=status)
            # "Already running" comes before the busy refresh.
            refused(409, {"detail": "reindex already in progress"})
        app.jobs.update(running.job_id, status=JobStatus.CANCELLED)

        busy = {"detail": "collection is busy with another write; retry after Retry-After seconds", "code": "store_busy"}
        refused(503, busy)

        app.jobs.update(refresh.job_id, status=JobStatus.DONE)
        monkeypatch.setattr(_constants, "INGEST_LOCK_TIMEOUT_S", 0.05)
        lock = app.store.lock_for(app.name)
        app.client.portal.call(lock.acquire)
        try:
            refused(503, busy)
        finally:
            app.client.portal.call(_release, lock)

        with failing_job_writes():
            refused(500, {"detail": "internal error"})

        assert app.finish(app.reindex())["status"] == "DONE"


async def _release(lock: asyncio.Lock) -> None:
    lock.release()


def test_reindex_besideWritingRefresh_storeBusy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The refresh holds the collection lock for its whole run: the reindex is refused without waiting for it."""
    with _app(tmp_path, monkeypatch) as app:
        app.index("a.md")
        entered, release = threading.Event(), threading.Event()
        real = app.store.reindex_metadata

        async def held(collection: str, **kwargs: Any) -> Any:
            async with app.store.lock_for(collection):
                entered.set()
                await asyncio.to_thread(release.wait, 30)
            return await real(collection, **kwargs)

        monkeypatch.setattr(app.store, "reindex_metadata", held)
        refresh = app.client.post(f"/collections/{app.name}/reindex-metadata", json={}, headers=app.headers)
        try:
            assert entered.wait(10)
            started = time.monotonic()
            response = app.reindex()
            assert (response.status_code, response.json()["code"]) == (503, "store_busy"), response.text
            assert response.headers["Retry-After"]
            assert time.monotonic() - started < _constants.INGEST_LOCK_TIMEOUT_S / 2
        finally:
            release.set()
        assert app.finish(refresh)["status"] == "DONE"
        assert app.finish(app.reindex())["status"] == "DONE"


def test_writingRefresh_duringReread_storeBusy_everyFileRead(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _app(tmp_path, monkeypatch) as app:
        app.index("a.md", "b.md", "c.md")
        pipeline = app.client.app.state.pipeline
        entered, release = threading.Event(), threading.Event()
        real_ingest = pipeline.ingest_file

        async def held_ingest(path: Path, *args: Any, **kwargs: Any) -> Any:
            if path.name == "b.md":  # a.md is read: the row was written since the job took its pointer
                entered.set()
                await asyncio.to_thread(release.wait, 30)
            return await real_ingest(path, *args, **kwargs)

        def refresh(**body: bool) -> Any:
            return app.client.post(f"/collections/{app.name}/reindex-metadata", json=body, headers=app.headers)

        monkeypatch.setattr(pipeline, "ingest_file", held_ingest)
        reindex = app.reindex()
        try:
            assert entered.wait(10)
            jobs = app.jobs.list()
            response = refresh()
            assert (response.status_code, response.json()["code"]) == (503, "store_busy"), response.text
            assert response.headers["Retry-After"]
            assert app.jobs.list() == jobs
            preview = refresh(dry_run=True)
            assert app.finish(preview)["status"] == "DONE"
        finally:
            release.set()
        job = app.finish(reindex)
        assert (job["status"], job["result"]) == ("DONE", _counts(3, 0))
        assert app.finish(refresh())["status"] == "DONE"


@pytest.mark.parametrize("failure", ["pointer", "start"])
def test_reindex_jobPointerOrStartFailure_nextAccepted(
    failure: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _app(tmp_path, monkeypatch) as app:
        app.index("a.md")

        def broken(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("broken")

        with monkeypatch.context() as patched:
            if failure == "pointer":
                real = app.store.update_collection_meta

                async def write(meta: CollectionMeta, **kwargs: Any) -> None:
                    if meta.reindex_job_id is not None:
                        broken()
                    await real(meta, **kwargs)

                patched.setattr(app.store, "update_collection_meta", write)
            else:
                patched.setattr(app.client.app.state.collection_runtime, "start_task", broken)
            response = app.reindex()

        assert (response.status_code, response.json()) == (500, {"detail": "internal error"}), response.text
        [job] = [job for job in app.jobs.list() if type(job).__name__ == "ReindexJob"]
        assert (job.status, job.error, job.result) == (
            JobStatus.FAILED, "reindex failed; see the server log for details", _counts(0, 0)
        )
        assert app.row().reindex_job_id is None
        assert app.finish(app.reindex())["status"] == "DONE"


def test_reindex_taskCancelledBeforeItRan_jobCancelled_nextAccepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _app(tmp_path, monkeypatch) as app:
        app.index("a.md")
        runtime = app.client.app.state.collection_runtime
        real = runtime.start_task

        def start_and_cancel(job_id: str, work: Any, *, on_end: Any) -> None:
            real(job_id, work, on_end=on_end)
            next(task for task in asyncio.all_tasks() if task.get_name() == f"job-{job_id}").cancel()

        with monkeypatch.context() as patched:
            patched.setattr(runtime, "start_task", start_and_cancel)
            job = app.finish(app.reindex())

        assert (job["status"], job["result"]) == ("CANCELLED", _counts(0, 0))
        assert app.finish(app.reindex())["status"] == "DONE"


def test_reread_emptyMissingTooManyAndFailingFiles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _app(tmp_path, monkeypatch) as app:
        app.index("a.md", "b.md", "c.md")
        chunks = app.client.portal.call(app.store.count_chunks, app.name, "default")
        pipeline = app.client.app.state.pipeline

        real = pipeline.ingest_file

        async def flaky(path: Path, *args: Any, **kwargs: Any) -> Any:
            if path.name == "a.md":
                raise RuntimeError("cannot embed")
            if path.name == "b.md":
                return dataclasses.replace(await real(path, *args, **kwargs), status="error", error="too large")
            return await real(path, *args, **kwargs)

        with monkeypatch.context() as patched:
            patched.setattr(pipeline, "ingest_file", flaky)
            job = app.finish(app.reindex())
        assert (job["status"], job["error"], job["result"]) == (
            "FAILED", "reindex failed for some files; see the server log for details", _counts(1, 2)
        )

        with monkeypatch.context() as patched:
            patched.setattr(pipeline, "_max_discovered_files", 2)
            job = app.finish(app.reindex())
        assert (job["status"], job["result"]) == ("FAILED", _counts(0, 0))
        assert job["error"].startswith("the directory holds more than 2 files")

        for path in app.folder.iterdir():
            path.unlink()
        job = app.finish(app.reindex())
        assert (job["status"], job["error"], job["result"]) == ("DONE", None, _counts(0, 0))

        app.folder.rmdir()
        for replacement in (None, "a file, not a folder"):
            if replacement is not None:
                app.folder.write_text(replacement, encoding="utf-8")
            job = app.finish(app.reindex())
            assert (job["status"], job["error"], job["result"]) == (
                "FAILED", "source folder not found or not readable", _counts(0, 0)
            )
        assert app.client.portal.call(app.store.count_chunks, app.name, "default") == chunks
        assert app.row().reindex_job_id is None


def test_reread_cancelBeforeStartAndMidRun(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _app(tmp_path, monkeypatch) as app:
        app.index("a.md", "b.md", "c.md")
        pipeline = app.client.app.state.pipeline
        cache = app.client.app.state.embedder_cache
        read: list[str] = []
        entered, release = threading.Event(), threading.Event()
        real_ingest, real_load = pipeline.ingest_file, cache.get_or_load

        async def gate() -> None:
            entered.set()
            await asyncio.to_thread(release.wait, 30)

        async def held_ingest(path: Path, *args: Any, **kwargs: Any) -> Any:
            read.append(path.name)
            if path.name == "b.md":
                await gate()
            return await real_ingest(path, *args, **kwargs)

        async def held_load(model: str) -> Any:
            await gate()
            return await real_load(model)

        def cancelled(response: Any) -> dict[str, Any]:
            assert entered.wait(10)
            job_id = response.json()["job_id"]
            assert app.client.delete(f"/jobs/{job_id}", headers=app.headers).status_code == 202
            release.set()
            return app.finish(response)

        monkeypatch.setattr(pipeline, "ingest_file", held_ingest)
        with monkeypatch.context() as patched:
            patched.setattr(cache, "get_or_load", held_load)
            job = cancelled(app.reindex())
        assert (job["status"], job["result"], read) == ("CANCELLED", _counts(0, 0), [])

        entered.clear()
        release.clear()
        job = cancelled(app.reindex())
        assert (job["status"], job["result"], read) == ("CANCELLED", _counts(2, 0), ["a.md", "b.md"])
        assert app.row().reindex_job_id is None
