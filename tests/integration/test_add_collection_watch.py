"""An added folder is watched without a restart and a deleted one no longer, through the real app and watcher."""
from __future__ import annotations

import asyncio
import errno
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search.progress import CollectionProgress, IndexingStatus
from archon_search.server.app import StartupSyncResult
from archon_search.sync import collection_sync_busy_detail
from archon_search.types import JobStatus
from archon_search.watcher import CollectionWatcher, Observer
from tests.integration._collection_helpers import (
    add_collection,
    add_done,
    make_folder,
    persisting,
)
from tests.integration.conftest import make_real_app, search, wait_for_job_done

pytestmark = pytest.mark.integration

_WATCH_ON = "[collections]\nwatch = true\n"
_GATE_TIMEOUT_S = 30.0
_POLL_INTERVAL_S = 0.05
# macOS FSEvents delivers late and drops events written before its stream exists, and the watcher debounces for 5 s: a
# file is written again until it is indexed, at an interval above the debounce so that the timer is not reset forever.
_INDEXED_DEADLINE_S = 60.0
_REWRITE_INTERVAL_S = 8.0


def _until(condition: Callable[[], Any], what: str, timeout_s: float = _GATE_TIMEOUT_S) -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < deadline, what
        time.sleep(_POLL_INTERVAL_S)


def _watcher_status(client: TestClient) -> dict[str, Any]:
    response = client.get("/status")
    assert response.status_code == 200, response.text
    return response.json()["readiness"]["watcher"]


def _recorded(client: TestClient, name: str) -> CollectionProgress | None:
    state = client.app.state.state_store.read()
    return None if state is None else state.collections.get(name)


def _watched(client: TestClient, name: str) -> None:
    _until(lambda: _watcher_status(client)["watching"] == [name], f"{name} watched")


def _release_synced(client: TestClient, name: str) -> None:
    """Wait for the watcher sync that releasing an added folder starts: while it writes, a delete answers busy."""
    _until(lambda: _recorded(client, name), f"{name} indexing recorded")

    async def _syncs_done() -> None:
        # Runs on the server's loop after the step that recorded and released, so the sync's task exists.
        syncs = client.app.state.watcher_manager._active_syncs
        async with asyncio.timeout(_GATE_TIMEOUT_S):
            while syncs:
                await asyncio.wait(syncs)

    client.portal.call(_syncs_done)


def _texts(client: TestClient, name: str, key: str) -> set[str]:
    return {hit["text"].strip() for hit in search(client, name, "document text", api_key=key)}


def _write_until_indexed(client: TestClient, key: str, name: str, file: Path, text: str) -> None:
    deadline = time.monotonic() + _INDEXED_DEADLINE_S
    while time.monotonic() < deadline:
        file.write_text(f"{text}\n")
        rewrite_at = time.monotonic() + _REWRITE_INTERVAL_S
        while time.monotonic() < rewrite_at:
            if text in _texts(client, name, key):
                return
            time.sleep(_POLL_INTERVAL_S)
    pytest.fail(f"{file} was not indexed in {_INDEXED_DEADLINE_S}s")


def _indexed_at(client: TestClient, name: str) -> dict[str, str]:
    response = client.get(f"/collections/{name}/documents")
    assert response.status_code == 200, response.text
    return {item["source_path"]: item["indexed_at"] for item in response.json()["items"]}


def test_addThenDeleteThenReAdd_watchesNewPathOnly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old = make_folder(tmp_path, "old/docs")
    new = make_folder(tmp_path, "new/docs")
    with make_real_app(tmp_path, monkeypatch, toml_content=_WATCH_ON) as (client, _cfg, key):
        persisting(client, tmp_path, key)
        assert _watcher_status(client) == {"running": True, "watching": []}

        assert add_done(client, old) == "docs"
        _watched(client, "docs")
        _release_synced(client, "docs")

        deleted = client.delete("/collections/docs")
        assert deleted.status_code == 200, deleted.text
        assert _watcher_status(client)["watching"] == []

        assert add_done(client, new) == "docs"
        _watched(client, "docs")
        assert str(client.app.state.watcher_manager.path_of("docs")) == new

        (Path(old) / "stale.txt").write_text("old folder document text.\n")
        _write_until_indexed(client, key, "docs", Path(new) / "fresh.txt", "fresh document text.")
        assert _texts(client, "docs", key) == {"new/docs document text.", "fresh document text."}


def test_addFailedIndexing_laterFileChangeIndexes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = make_folder(tmp_path, "docs")
    with make_real_app(tmp_path, monkeypatch, toml_content=_WATCH_ON) as (client, _cfg, key):
        persisting(client, tmp_path, key)

        async def _fail(*args: Any, **kwargs: Any) -> None:
            raise OSError("disk gone")

        with monkeypatch.context() as patched:
            patched.setattr(client.app.state.pipeline, "ingest_directory", _fail)
            response = add_collection(client, folder)
            assert response.status_code == 202, response.text
            with pytest.raises(pytest.fail.Exception, match="ingest failed; see the server log"):
                wait_for_job_done(client, response.json()["job_id"], what="collection add")
        _until(lambda: _recorded(client, "docs"), "failed indexing recorded")
        assert _recorded(client, "docs").status == IndexingStatus.FAILED
        _watched(client, "docs")

        _write_until_indexed(client, key, "docs", Path(folder) / "later.txt", "later document text.")
        # The whole folder is compared, so the file of the failed first indexing is indexed too.
        _until(lambda: _texts(client, "docs", key) == {"docs document text.", "later document text."}, "both files")


def test_restartAfterAdd_noReingest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = make_folder(tmp_path, "docs")
    with make_real_app(tmp_path, monkeypatch, toml_content=_WATCH_ON) as (client, _cfg, key):
        persisting(client, tmp_path, key)
        add_done(client, folder)
        _until(lambda: _recorded(client, "docs"), "indexing recorded")
        indexed = _indexed_at(client, "docs")
        assert list(indexed) == [str(Path(folder) / "doc.txt")]

    restarted = f'{_WATCH_ON}collections = ["{folder}"]\n'
    with make_real_app(tmp_path, monkeypatch, toml_content=restarted) as (client, _cfg, key):
        client.headers["Authorization"] = f"Bearer {key}"
        _until(lambda: client.app.state.sync_result == StartupSyncResult.DONE, "startup sync done")

        assert _indexed_at(client, "docs") == indexed


@pytest.mark.parametrize("watch", ["off", "observer_fails"])
def test_add_watchOffOrObserverFails_succeedsUnwatched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, watch: str
) -> None:
    """With watching off, and when a slow observer then cannot start (the inotify limit), the add succeeds and nothing
    is watched or recorded."""
    folder = make_folder(tmp_path, "docs")
    gate = threading.Event()

    def _no_watches_left(*args: Any, **kwargs: Any) -> None:
        gate.wait(_GATE_TIMEOUT_S)
        raise OSError(errno.ENOSPC, "inotify watch limit reached")

    toml = None
    if watch == "observer_fails":
        toml = _WATCH_ON
        monkeypatch.setattr(Observer, "schedule", _no_watches_left)
    with make_real_app(tmp_path, monkeypatch, toml_content=toml) as (client, _cfg, key):
        persisting(client, tmp_path, key)

        response = add_collection(client, folder)

        assert response.status_code == 202, response.text
        job_id = response.json()["job_id"]
        if watch == "observer_fails":
            # The answer did not wait for the observer, and the server answers while it starts.
            assert _watcher_status(client) == {"running": True, "watching": []}
            assert client.app.state.job_store.get(job_id).status == JobStatus.PENDING
            gate.set()
        wait_for_job_done(client, job_id, what="collection add")
        assert _texts(client, "docs", key) == {"docs document text."}
        assert _watcher_status(client) == {"running": watch == "observer_fails", "watching": []}
        assert _recorded(client, "docs") is None
        if watch == "observer_fails":
            assert client.app.state.watcher_manager.path_of("docs") is None
        assert not client.app.state.search_store.lock_for("docs").locked()

        deleted = client.delete("/collections/docs")
        assert deleted.status_code == 200, deleted.text
        assert _watcher_status(client) == {"running": watch == "observer_fails", "watching": []}
        assert client.app.state.config.collections == []


def test_syncDuringAdd_addIndexingRecordStands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = make_folder(tmp_path, "docs")
    starts: list[str] = []
    real_start = CollectionWatcher.start

    def _start(watcher: CollectionWatcher) -> None:
        real_start(watcher)
        starts.append(str(watcher.source_path))

    monkeypatch.setattr(CollectionWatcher, "start", _start)
    with make_real_app(tmp_path, monkeypatch, toml_content=_WATCH_ON) as (client, _cfg, key):
        persisting(client, tmp_path, key)
        state = client.app.state
        gate, ingesting = threading.Event(), threading.Event()
        ingests: list[str] = []
        real_ingest = state.pipeline.ingest_directory

        async def _gated(*args: Any, **kwargs: Any) -> Any:
            ingests.append("ingest")
            ingesting.set()
            await asyncio.to_thread(gate.wait, _GATE_TIMEOUT_S)
            return await real_ingest(*args, **kwargs)

        monkeypatch.setattr(state.pipeline, "ingest_directory", _gated)
        results: list[Any] = []
        real_sync = state.collection_sync.sync

        async def _recording_sync(*args: Any, **kwargs: Any) -> Any:
            results.append(await real_sync(*args, **kwargs))
            return results[-1]

        monkeypatch.setattr(state.collection_sync, "sync", _recording_sync)
        response = add_collection(client, folder)
        assert response.status_code == 202, response.text
        assert ingesting.wait(_GATE_TIMEOUT_S)
        # The observer started before the ingest.
        assert starts == [folder]

        assert client.post("/sync").status_code == 202
        _until(lambda: results, "sync finished")
        assert (results[0].added, results[0].errors) == ([], [collection_sync_busy_detail("docs")])
        assert _recorded(client, "docs") is None

        gate.set()
        wait_for_job_done(client, response.json()["job_id"], what="collection add")
        _until(lambda: _recorded(client, "docs"), "indexing recorded")

        entry = _recorded(client, "docs")
        file = str(Path(folder) / "doc.txt")
        assert (entry.status, entry.processed_paths) == (IndexingStatus.DONE, [file])
        assert entry.file_mtimes == {file: (Path(folder) / "doc.txt").stat().st_mtime}
        assert ingests == ["ingest"]
