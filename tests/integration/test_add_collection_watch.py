"""An added folder is watched without a restart and a deleted one no longer, through the real app and watcher."""
from __future__ import annotations

import asyncio
import errno
import threading
from pathlib import Path
from typing import Any

import pytest

from archon_search.progress import IndexingStatus
from archon_search.server.app import StartupSyncResult
from archon_search.sync import collection_sync_busy_detail
from archon_search.types import JobStatus
from archon_search.watcher import CollectionWatcher, Observer
from tests.integration._collection_helpers import (
    GATE_TIMEOUT_S,
    add_collection,
    add_done,
    indexed_at,
    make_folder,
    persisting,
    recorded,
    release_synced,
    texts,
    until,
    watched,
    watcher_status,
    write_until_indexed,
)
from tests.integration.conftest import make_real_app, wait_for_job_done

pytestmark = pytest.mark.integration

_WATCH_ON = "[collections]\nwatch = true\n"


def test_addThenDeleteThenReAdd_watchesNewPathOnly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old = make_folder(tmp_path, "old/docs")
    new = make_folder(tmp_path, "new/docs")
    with make_real_app(tmp_path, monkeypatch, toml_content=_WATCH_ON) as (client, _cfg, key):
        persisting(client, tmp_path, key)
        assert watcher_status(client) == {"running": True, "watching": []}

        assert add_done(client, old) == "docs"
        watched(client, "docs")
        release_synced(client, "docs")

        deleted = client.delete("/collections/docs")
        assert deleted.status_code == 200, deleted.text
        assert watcher_status(client)["watching"] == []

        assert add_done(client, new) == "docs"
        watched(client, "docs")
        assert str(client.app.state.watcher_manager.path_of("docs")) == new

        (Path(old) / "stale.txt").write_text("old folder document text.\n")
        write_until_indexed(client, key, "docs", Path(new) / "fresh.txt", "fresh document text.")
        assert texts(client, "docs", key) == {"new/docs document text.", "fresh document text."}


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
        until(lambda: recorded(client, "docs"), "failed indexing recorded")
        assert recorded(client, "docs").status == IndexingStatus.FAILED
        watched(client, "docs")

        write_until_indexed(client, key, "docs", Path(folder) / "later.txt", "later document text.")
        # The whole folder is compared, so the file of the failed first indexing is indexed too.
        until(lambda: texts(client, "docs", key) == {"docs document text.", "later document text."}, "both files")


def test_restartAfterAdd_noReingest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = make_folder(tmp_path, "docs")
    with make_real_app(tmp_path, monkeypatch, toml_content=_WATCH_ON) as (client, _cfg, key):
        persisting(client, tmp_path, key)
        add_done(client, folder)
        until(lambda: recorded(client, "docs"), "indexing recorded")
        indexed = indexed_at(client, "docs")
        assert list(indexed) == [str(Path(folder) / "doc.txt")]

    restarted = f'{_WATCH_ON}collections = ["{folder}"]\n'
    with make_real_app(tmp_path, monkeypatch, toml_content=restarted) as (client, _cfg, key):
        client.headers["Authorization"] = f"Bearer {key}"
        until(lambda: client.app.state.sync_result == StartupSyncResult.DONE, "startup sync done")

        assert indexed_at(client, "docs") == indexed


@pytest.mark.parametrize("watch", ["off", "observer_fails"])
def test_add_watchOffOrObserverFails_succeedsUnwatched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, watch: str
) -> None:
    """With watching off, and when a slow observer then cannot start (the inotify limit), the add succeeds and nothing
    is watched or recorded."""
    folder = make_folder(tmp_path, "docs")
    gate = threading.Event()

    def _no_watches_left(*args: Any, **kwargs: Any) -> None:
        gate.wait(GATE_TIMEOUT_S)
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
            assert watcher_status(client) == {"running": True, "watching": []}
            assert client.app.state.job_store.get(job_id).status == JobStatus.PENDING
            gate.set()
        wait_for_job_done(client, job_id, what="collection add")
        assert texts(client, "docs", key) == {"docs document text."}
        assert watcher_status(client) == {"running": watch == "observer_fails", "watching": []}
        assert recorded(client, "docs") is None
        if watch == "observer_fails":
            assert client.app.state.watcher_manager.path_of("docs") is None
        assert not client.app.state.search_store.lock_for("docs").locked()

        deleted = client.delete("/collections/docs")
        assert deleted.status_code == 200, deleted.text
        assert watcher_status(client) == {"running": watch == "observer_fails", "watching": []}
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
            await asyncio.to_thread(gate.wait, GATE_TIMEOUT_S)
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
        assert ingesting.wait(GATE_TIMEOUT_S)
        # The observer started before the ingest.
        assert starts == [folder]

        assert client.post("/sync").status_code == 202
        until(lambda: results, "sync finished")
        assert (results[0].added, results[0].errors) == ([], [collection_sync_busy_detail("docs")])
        assert recorded(client, "docs") is None

        gate.set()
        wait_for_job_done(client, response.json()["job_id"], what="collection add")
        until(lambda: recorded(client, "docs"), "indexing recorded")

        entry = recorded(client, "docs")
        file = str(Path(folder) / "doc.txt")
        assert (entry.status, entry.processed_paths) == (IndexingStatus.DONE, [file])
        assert entry.file_mtimes == {file: (Path(folder) / "doc.txt").stat().st_mtime}
        assert ingests == ["ingest"]


def test_watchedFolderOfBlankFiles_changeSyncsWithoutATable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing is ever chunked, so the collection has no table for the incremental sync to refresh."""
    folder = tmp_path / "blank"
    folder.mkdir()
    (folder / "first.md").write_text("")
    with make_real_app(tmp_path, monkeypatch, toml_content=_WATCH_ON) as (client, _cfg, key):
        persisting(client, tmp_path, key)
        add_done(client, str(folder))
        watched(client, "blank")
        release_synced(client, "blank")

        second = folder / "second.md"
        second.write_text("")
        until(
            lambda: (state := recorded(client, "blank")).status == IndexingStatus.FAILED
            or (state.status == IndexingStatus.DONE and str(second) in state.file_mtimes),
            "the new blank file synced",
        )

        assert recorded(client, "blank").status == IndexingStatus.DONE
