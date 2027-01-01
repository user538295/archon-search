"""A model change starts only without another writer of the collection, and keeps every writer off it until it ends
(S17 BE-13)."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from archon_search.jobs.maintenance_loop import MaintenanceLoop
from archon_search.jobs.model import JobStatus
from archon_search.sync import path_to_collection_name
from archon_search.types import IngestOptions, MigrationKind
from tests._job_store_faults import failing_job_writes
from tests._model_dependent_embedder import model_vector, use_model_dependent_embedder
from tests.integration.conftest import (
    ingest_file_via_path,
    make_real_app,
    mcp_initialize,
    mcp_tool_call,
    wait_for_job_done,
)
from tests.integration.test_reindex_rebuild import (
    _MODEL_B,
    _change_model,
    _Gate,
    _hold_embedding,
    _rows,
)
from tests.integration.test_reindex_rest_job import _App

pytestmark = pytest.mark.integration

_BUSY = (503, "store_busy")


@pytest.fixture(autouse=True)
def _vectors_tell_models_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    use_model_dependent_embedder(monkeypatch)


@contextmanager
def _app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_App]:
    """``test_reindex_rest_job``'s app with the MCP mount, over one indexed file and a pending model change."""
    folder = tmp_path / "docs"
    folder.mkdir()
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, config, api_key):
        config.collections.append(str(folder))
        app = _App(
            client, config, {"Authorization": f"Bearer {api_key}"}, api_key, folder, path_to_collection_name(str(folder))
        )
        app.index("a.md")
        _change_model(app)
        yield app


def _mcp(app: _App) -> Any:
    session = mcp_initialize(app.client, app.api_key)
    return lambda tool, arguments: mcp_tool_call(app.client, app.api_key, session, tool, arguments)


@contextmanager
def _rebuilding(app: _App, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """Hold a model change inside its embedding for the block; the dict gets the finished job once the block ends."""
    job: dict[str, Any] = {}
    with monkeypatch.context() as patched:
        gate = _hold_embedding(patched)
        response = app.reindex()
        assert response.status_code == 202, response.text
        try:
            assert gate.entered.wait(30), "the job never reached the gate"
            yield job
        finally:
            gate.open.set()
        job.update(app.finish(response))


def _answer(response: Any) -> tuple[int, str | None]:
    return response.status_code, response.json().get("code")


def _ingest(app: _App, path: Path) -> Any:
    return app.client.post("/ingest", json={"collection": app.name, "path": str(path)}, headers=app.headers)


def _refresh(app: _App, *, dry_run: bool = False) -> Any:
    url = f"/collections/{app.name}/reindex-metadata"
    return app.client.post(url, json={"dry_run": dry_run}, headers=app.headers)


def _assert_new_model(app: _App) -> None:
    rows = _rows(app)
    assert [row["vector"] for row in rows] == [model_vector(_MODEL_B, row["text"]) for row in rows]


def test_rebuild_ingestDeleteRefreshMigrate_storeBusyThenSucceed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _app(tmp_path, monkeypatch) as app:
        note = tmp_path / "note.md"
        note.write_text("# note\n\nLoose.\n", encoding="utf-8")
        ingest_file_via_path(app.client, "other", str(note), api_key=app.api_key)
        # Another collection with pending in-place migrations: they touch every table.
        other = app.row("other")
        other.schema_version = 0
        app.client.portal.call(app.store.update_collection_meta, other)
        [row] = _rows(app)
        delete = f"/collections/{app.name}/documents/{row['doc_id']}"

        def migrate() -> Any:
            return app.client.post("/collections/other/migrate", json={}, headers=app.headers)

        with _rebuilding(app, monkeypatch) as job:
            jobs = app.jobs.list()
            assert _answer(app.client.delete(delete, headers=app.headers)) == _BUSY
            assert _answer(_refresh(app)) == _BUSY
            assert _answer(migrate()) == _BUSY
            assert app.jobs.list() == jobs
            assert app.row("other").schema_version == 0
            assert len(_rows(app)) == 1
            # A preview writes nothing.
            preview = _refresh(app, dry_run=True)
            assert preview.status_code == 202, preview.text
        assert job["status"] == "DONE", job

        assert app.finish(_refresh(app))["status"] == "DONE"
        assert migrate().status_code == 200
        assert app.client.delete(delete, headers=app.headers).status_code == 200
        assert _rows(app) == []


def test_rebuild_restIngestAdmissionAndMcpIngest_refused_noJob(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _app(tmp_path, monkeypatch) as app:
        call = _mcp(app)
        [added] = app.write("b.md")
        mcp_calls = [
            ("ingest_file", {"collection": app.name, "path": str(added)}),
            ("ingest_directory", {"collection": app.name, "path": str(app.folder)}),
            ("ingest_documents", {"collection": app.name, "documents": [{"text": "t", "source_path": "/v/t.md"}]}),
        ]

        with _rebuilding(app, monkeypatch) as job:
            jobs, rows = app.jobs.list(), _rows(app)
            assert _answer(_ingest(app, added)) == _BUSY
            for tool, arguments in mcp_calls:
                assert call(tool, arguments)["code"] == "store_busy", tool
            assert app.jobs.list() == jobs
            assert _rows(app) == rows
        assert job["status"] == "DONE", job

        response = _ingest(app, added)
        assert response.status_code == 202, response.text
        wait_for_job_done(app.client, response.json()["job_id"], what="the ingest after the rebuild")
        assert call(*mcp_calls[0])["status"] == "ok"
        assert len(_rows(app)) == 2
        _assert_new_model(app)


def test_mcpIngest_resolvesModelOnlyAsRegisteredWriter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A model change refuses to start beside a registered writer: a model resolved before registering could write
    old-model vectors after the switch."""
    with _app(tmp_path, monkeypatch) as app:
        call = _mcp(app)
        cache = app.client.app.state.embedder_cache
        real = cache.get_or_load
        registered: list[bool] = []

        async def get_or_load(model: str) -> Any:
            registered.append(app.store.has_active_writer(app.name))
            return await real(model)

        monkeypatch.setattr(cache, "get_or_load", get_or_load)
        [added] = app.write("b.md")

        assert call("ingest_file", {"collection": app.name, "path": str(added)})["status"] == "ok"
        assert call("ingest_directory", {"collection": app.name, "path": str(app.folder)})

        assert registered == [True, True]


def _assert_reindex_refused(app: _App) -> None:
    jobs, row = app.jobs.list(), app.row()
    response = app.reindex()
    assert _answer(response) == _BUSY, response.text
    assert response.headers["Retry-After"]
    assert app.jobs.list() == jobs
    assert app.row() == row
    assert not app.store.model_switch.refuses_writes(app.name)


def test_modelChange_besideIngestSyncImportMigrationRefresh_storeBusy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _app(tmp_path, monkeypatch) as app:
        # A sync, or an MCP ingest: registered, no job.
        writer = app.client.portal.wrap_async_context_manager(app.store.collection_writer(app.name))
        with writer:
            _assert_reindex_refused(app)

        path = str(app.folder / "a.md")
        running = [
            lambda: app.jobs.create(path=path, collection=app.name),
            lambda: app.jobs.create_import(app.name, path, True, False, "abort"),
            lambda: app.jobs.create_migration(app.name, MigrationKind.REWRITE, True),
            lambda: app.jobs.create_metadata_reindex(app.name),
        ]
        for create in running:
            job = create()
            app.jobs.update(job.job_id, status=JobStatus.RUNNING)
            _assert_reindex_refused(app)
            app.jobs.update(job.job_id, status=JobStatus.DONE)

        with app.store.model_switch.in_place_migration():
            _assert_reindex_refused(app)

        assert app.finish(app.reindex())["status"] == "DONE"


def test_modelChange_pendingRetryJob_storeBusy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A retry job is PENDING while it waits for the collection lock; run after the switch it could write vectors of
    the model it resolved before it."""
    with _app(tmp_path, monkeypatch) as app:
        retry = app.jobs.create(path=str(app.folder / "a.md"), collection=app.name, source="maintenance")

        _assert_reindex_refused(app)

        app.jobs.update(retry.job_id, status=JobStatus.CANCELLED)
        assert app.finish(app.reindex())["status"] == "DONE"


def _assert_writable(app: _App) -> None:
    assert not app.store.model_switch.refuses_writes(app.name)
    response = _ingest(app, app.folder / "a.md")
    assert response.status_code == 202, response.text
    wait_for_job_done(app.client, response.json()["job_id"], what="the ingest after the unrun rebuild")


def test_rebuild_cancelledBeforeStartOrStartFails_writesNotBlocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _app(tmp_path, monkeypatch) as app:
        runtime = app.client.app.state.collection_runtime
        real_start = runtime.start_task
        real_write = app.store.update_collection_meta

        def refuse_start(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("no task")

        with monkeypatch.context() as patched:
            patched.setattr(runtime, "start_task", refuse_start)
            assert app.reindex().status_code == 500
        _assert_writable(app)

        with failing_job_writes():
            assert app.reindex().status_code == 500
        _assert_writable(app)

        async def pointer_write_fails(meta: Any, **kwargs: Any) -> None:
            if meta.reindex_job_id is not None:
                raise OSError("disk full")
            await real_write(meta, **kwargs)

        with monkeypatch.context() as patched:
            patched.setattr(app.store, "update_collection_meta", pointer_write_fails)
            assert app.reindex().status_code == 500
        _assert_writable(app)

        # The task is cancelled before its first step.
        def start_cancelled(job_id: str, work: Any, *, on_end: Any) -> None:
            real_start(job_id, work, on_end=on_end)
            next(task for task in app.client.app.state._background_tasks if task.get_coro() is work).cancel()

        with monkeypatch.context() as patched:
            patched.setattr(runtime, "start_task", start_cancelled)
            job = app.finish(app.reindex())
        assert job["status"] == "CANCELLED", job
        _assert_writable(app)

        # A job cancel before the task claims the job.
        gate = _Gate()
        cache = app.client.app.state.embedder_cache
        real_load = cache.get_or_load

        async def held_load(model: str) -> Any:
            await asyncio.to_thread(gate.wait)
            return await real_load(model)

        with monkeypatch.context() as patched:
            patched.setattr(cache, "get_or_load", held_load)
            response = app.reindex()
            assert gate.entered.wait(30)
            cancel = app.client.delete(f"/jobs/{response.json()['job_id']}", headers=app.headers)
            assert cancel.status_code == 202, cancel.text
            gate.open.set()
            job = app.finish(response)
        assert job["status"] == "CANCELLED", job
        _assert_writable(app)

        assert app.finish(app.reindex())["status"] == "DONE"


def test_rebuild_watcherAndMaintenance_syncAfterJob_retryNotUsed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with _app(tmp_path, monkeypatch) as app:
        runtime = app.client.app.state.collection_runtime
        sync = app.client.app.state.collection_sync
        real_release = runtime.release_watch
        releases: list[tuple[str, bool, bool]] = []

        def release_watch(collection: str, *, sync: bool) -> None:
            releases.append((collection, sync, app.store.model_switch.refuses_writes(collection)))
            real_release(collection, sync=sync)

        monkeypatch.setattr(runtime, "release_watch", release_watch)
        gone, expired = app.write("gone.md", "expired.md")
        for path in (gone, expired):
            ingest_file_via_path(app.client, app.name, str(path), api_key=app.api_key)
        gone.unlink()

        async def expire() -> None:
            table = await app.store._require_connected().open_table(app.name)
            await table.update(
                updates={"expires_at": "2000-01-01T00:00:00+00:00"}, where="source_path LIKE '%expired.md'"
            )

        app.client.portal.call(expire)
        failed = app.jobs.create(
            path=str(app.folder / "a.md"),
            collection=app.name,
            ingest_options=IngestOptions(submitted_path=str(app.folder / "a.md"), ingested_by="http"),
        )
        app.jobs.update(failed.job_id, status=JobStatus.FAILED, error="boom")
        dispatched: list[Any] = []
        maintenance = MaintenanceLoop(
            app.jobs, app.store, app.config.maintenance, tmp_path, dispatch_retry=dispatched.append
        )

        with _rebuilding(app, monkeypatch) as job:
            jobs, rows = app.jobs.list(), _rows(app)
            [added] = app.write("added.md")
            caplog.clear()
            with caplog.at_level(logging.WARNING, logger="archon_search.jobs.maintenance_loop"):
                app.client.portal.call(maintenance._run_one_pass)
            assert [r.getMessage() for r in caplog.records if r.name.endswith("maintenance_loop")] == []
            assert app.jobs.list() == jobs
            assert dispatched == []
            assert _rows(app) == rows
        assert job["status"] == "DONE", job

        assert releases == [(app.name, True, False)]
        app.client.portal.call(sync.sync, [str(app.folder)])
        assert any(row["source_path"] == str(added) for row in _rows(app))
        app.client.portal.call(maintenance._run_one_pass)
        [retry] = dispatched
        assert retry.retry_count == 1
        assert not [row for row in _rows(app) if row["source_path"].endswith("expired.md")]
