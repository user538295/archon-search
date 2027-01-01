"""A model change cut off by a stop or a kill, seen from the next start over a real app: the switch is undone or kept,
and the job says which (S17 BE-16)."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from contextlib import aclosing, contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import numpy as np
import pytest
from fastapi.testclient import TestClient
from lancedb.table import AsyncTable

from archon_search.jobs.model import JobStatus
from archon_search.model_switch_store import SWITCH_TAG_PREFIX, Promotion
from archon_search.server import app as server_app
from archon_search.store import SearchStore
from archon_search.sync import path_to_collection_name
from tests._model_dependent_embedder import model_vector, use_model_dependent_embedder
from tests.integration.conftest import (
    _assemble_real_app,
    _await_startup_sync,
    ingest_doc,
)
from tests.integration.test_reindex_rebuild import (
    _MODEL_A,
    _MODEL_B,
    _assert_switched,
    _assert_vectors_of,
    _change_model,
    _documents,
    _Gate,
    _hold_commit,
    _hold_embedding,
    _outcome,
    _rows,
)
from tests.integration.test_reindex_rest_job import _App
from tests.integration.test_reindex_rest_job import _app as _first_start

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _vectors_tell_models_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    use_model_dependent_embedder(monkeypatch)


@pytest.fixture
def refreshed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The collections whose full-text index the server itself refreshed, once each refresh has finished."""
    names: list[str] = []
    real = server_app.refresh_fts

    async def refresh(store: Any, collection: str) -> None:
        await real(store, collection)
        names.append(collection)

    monkeypatch.setattr(server_app, "refresh_fts", refresh)
    return names


@contextmanager
def _restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_App]:
    """The app started again over the data of ``tmp_path``, its folder configured before the startup sync."""
    folder = tmp_path / "docs"
    app, config, api_key = _assemble_real_app(tmp_path, monkeypatch)
    config.collections.append(str(folder))
    with TestClient(app) as client:
        _await_startup_sync(app)
        headers = {"Authorization": f"Bearer {api_key}"}
        yield _App(client, config, headers, api_key, folder, path_to_collection_name(str(folder)))


def _seed_synced_folder(app: _App) -> None:
    """Two files, read by the folder sync under a named model: a sync that still saw it would read them again."""
    app.write("a.md", "b.md")
    app.client.portal.call(app.client.app.state.collection_sync.sync, [str(app.folder)])
    app.put_row(active_embedding_model=_MODEL_A)
    state_store = app.client.app.state.state_store
    entry = state_store.read().collections[app.name]
    entry.indexed_embedding_model = _MODEL_A
    state_store.update_collection(app.name, entry)
    _change_model(app)


class _Killed(BaseException):
    """Passes every ``except Exception``, as a kill does."""


def _leave_killed(app: _App, monkeypatch: pytest.MonkeyPatch, seam: str) -> str:
    """Leave on disk what a server killed during a model change of *app* leaves, and return the job id. *seam*:
    ``before`` the switch, after the ``vectors`` commit, or after the ``row`` write."""
    job_id = app.jobs.create_reindex(app.name, target_embedding_model=_MODEL_B).job_id
    app.jobs.update(job_id, status=JobStatus.RUNNING)
    app.put_row(reindex_job_id=job_id)
    if seam == "before":
        return job_id
    switch = app.store.model_switch
    write_row = switch._write_promoted_row

    async def die(*args: Any) -> None:
        if seam == "row":
            await write_row(*args)
        raise _Killed

    async def kill() -> None:
        async with aclosing(switch.read_chunk_texts(app.name, "default")) as batches:
            chunks = [chunk async for batch in batches for chunk in batch]
        vectors = np.asarray([model_vector(_MODEL_B, chunk.text) for chunk in chunks], dtype=np.float32)
        with monkeypatch.context() as patched:
            patched.setattr(switch, "_write_promoted_row", die)
            try:
                await switch.switch_model(
                    app.name, [chunk.chunk_id for chunk in chunks], vectors, Promotion(job_id, _MODEL_B, None, None)
                )
            except _Killed:
                return
        raise AssertionError("the switch ran to its end")

    app.client.portal.call(kill)
    return job_id


def _job(app: _App, job_id: str) -> dict[str, Any]:
    return app.client.get(f"/jobs/{job_id}", headers=app.headers).json()


def _tags(app: _App) -> list[str]:
    async def tags() -> list[str]:
        table = await app.store._require_connected().open_table(app.name)
        return [tag for tag in await table.tags.list() if tag.startswith(SWITCH_TAG_PREFIX)]

    return app.client.portal.call(tags)


def _search(app: _App, collection: str | None = None, **body: object) -> Any:
    request = {"query": "Text about a", "collection": collection or app.name, **body}
    return app.client.post("/search", json=request, headers=app.headers)


def _assert_old_model_pending(app: _App, before: list[dict[str, Any]]) -> None:
    assert _rows(app) == before
    row = app.row()
    assert (row.active_embedding_model, row.pending_embedding_model, row.needs_reindex) == (_MODEL_A, _MODEL_B, True)


def _stop_while_held(app: _App, gate: _Gate) -> str:
    response = app.reindex()
    assert response.status_code == 202, response.text
    assert gate.entered.wait(30), "the job never reached the gate"
    return response.json()["job_id"]


def test_shutdownBeforeAndDuringSwitch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as patched, _first_start(tmp_path, monkeypatch) as app:
        _seed_synced_folder(app)
        before = _rows(app)
        gate = _hold_embedding(patched)
        disconnect = app.store.disconnect

        async def let_go_then_disconnect() -> None:  # after every task was cancelled and awaited
            gate.open.set()
            await disconnect()

        patched.setattr(app.store, "disconnect", let_go_then_disconnect)
        job_id = _stop_while_held(app, gate)

    with monkeypatch.context() as patched, _restart(tmp_path, monkeypatch) as app:
        assert _outcome(_job(app, job_id)) == ("CANCELLED", _documents(0, 0), None)
        _assert_old_model_pending(app, before)

        gate = _hold_commit(app, patched)
        job_id = _stop_while_held(app, gate)
        state = app.client.app.state

        async def open_the_gate_once_cancelled() -> None:
            async def wait() -> None:
                try:
                    await asyncio.Event().wait()
                finally:  # shutdown cancels every background task before it awaits any
                    gate.open.set()

            state._background_tasks.add(asyncio.create_task(wait()))
            await asyncio.sleep(0)

        app.client.portal.call(open_the_gate_once_cancelled)

    assert state.job_store.get(job_id).status is JobStatus.DONE  # the server stopped while the switch was held
    with _restart(tmp_path, monkeypatch) as app:
        assert _outcome(_job(app, job_id)) == ("DONE", _documents(2, 0), None)
        _assert_switched(app, _MODEL_B)
        _assert_vectors_of(_MODEL_B, _rows(app))


@pytest.mark.parametrize("seam", ["before", "vectors"])
def test_startup_interruptedSwitch_oldVectorsBack_jobFailed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seam: str, refreshed: list[str]
) -> None:
    with _first_start(tmp_path, monkeypatch) as app:
        _seed_synced_folder(app)
        before = _rows(app)
        job_id = _leave_killed(app, monkeypatch, seam)
        if seam == "vectors":
            _assert_vectors_of(_MODEL_B, _rows(app))

    with _restart(tmp_path, monkeypatch) as app:
        assert _outcome(_job(app, job_id)) == ("FAILED", None, "process_restart")
        _assert_old_model_pending(app, before)
        assert _tags(app) == []
        assert _search(app).json()["results"]
        assert refreshed == []
        assert app.finish(app.reindex())["status"] == "DONE"
        _assert_switched(app, _MODEL_B)


def test_startup_landedSwitch_jobDone_noFolderReread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refreshed: list[str]
) -> None:
    with _first_start(tmp_path, monkeypatch) as app:
        _seed_synced_folder(app)
        job_id = _leave_killed(app, monkeypatch, "row")
        switched = _rows(app)

    with _restart(tmp_path, monkeypatch) as app:
        assert _outcome(_job(app, job_id)) == ("DONE", _documents(2, 0), None)
        _assert_switched(app, _MODEL_B)
        assert _rows(app) == switched
        assert app.client.app.state.state_store.read().collections[app.name].indexed_embedding_model == _MODEL_B
        deadline = time.monotonic() + 10
        while not refreshed and time.monotonic() < deadline:
            time.sleep(0.02)
        assert refreshed == [app.name]


def test_startup_diesBeforeReconciliation_nextStartStillRecordsTheLandedSwitch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _first_start(tmp_path, monkeypatch) as app:
        _seed_synced_folder(app)
        job_id = _leave_killed(app, monkeypatch, "row")

    with monkeypatch.context() as patched:
        patched.setattr(SearchStore, "_run_startup_migrations", AsyncMock(side_effect=OSError("disk full")))
        with pytest.raises(OSError, match="disk full"), _restart(tmp_path, monkeypatch):
            pytest.fail("the server started")

    with _restart(tmp_path, monkeypatch) as app:
        assert _outcome(_job(app, job_id)) == ("DONE", _documents(2, 0), None)
        assert app.client.app.state.state_store.read().collections[app.name].indexed_embedding_model == _MODEL_B


def test_startup_reconciliationErrorOfOneJob_failsItAndRecordsTheOthers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _first_start(tmp_path, monkeypatch) as app:
        _seed_synced_folder(app)
        other = replace(app, name="other")
        ingest_doc(app.client, other.name, "Other words.", "/nowhere/o.md", api_key=app.api_key)
        other.put_row(pending_embedding_model=_MODEL_B, needs_reindex=True)
        job_id = _leave_killed(app, monkeypatch, "row")
        other_job_id = _leave_killed(other, monkeypatch, "row")
        broken = app.name

    read_row = SearchStore.get_collection_meta
    failures = [OSError("unreadable")]

    async def fail_once(self: SearchStore, name: str, *args: Any) -> Any:
        if name == broken and failures:
            raise failures.pop()
        return await read_row(self, name, *args)

    with monkeypatch.context() as patched:
        patched.setattr(SearchStore, "get_collection_meta", fail_once)
        with _restart(tmp_path, monkeypatch) as app:
            assert _outcome(_job(app, job_id)) == ("FAILED", None, "process_restart")
            assert _outcome(_job(app, other_job_id)) == ("DONE", _documents(1, 0), None)


def test_startup_restoreFails_quarantined_nextStartSettlesAndLifts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _first_start(tmp_path, monkeypatch) as app:
        _seed_synced_folder(app)
        before = _rows(app)
        other = replace(app, name="other")
        ingest_doc(app.client, other.name, "Other words.", "/nowhere/o.md", api_key=app.api_key)
        before_other = _rows(other)
        # An inline collection takes no model change of its own: the row is given one directly.
        other.put_row(pending_embedding_model=_MODEL_B, needs_reindex=True)
        job_id = _leave_killed(app, monkeypatch, "vectors")
        other_job_id = _leave_killed(other, monkeypatch, "vectors")

    real_restore = AsyncTable.restore

    async def restore(self: AsyncTable, *args: Any) -> None:
        if self.name == path_to_collection_name(str(tmp_path / "docs")):
            raise OSError("disk full")
        await real_restore(self, *args)

    with monkeypatch.context() as patched:
        patched.setattr(AsyncTable, "restore", restore)
        with _restart(tmp_path, monkeypatch) as app:
            refused = _search(app)
            assert (refused.status_code, refused.json()["code"]) == (503, "store_busy"), refused.text
            assert _outcome(_job(app, job_id)) == ("FAILED", None, "process_restart")
            assert _outcome(_job(app, other_job_id)) == ("FAILED", None, "process_restart")
            assert _rows(replace(app, name="other")) == before_other

    with _restart(tmp_path, monkeypatch) as app:
        _assert_old_model_pending(app, before)
        assert _tags(app) == []
        assert _search(app).json()["results"]
