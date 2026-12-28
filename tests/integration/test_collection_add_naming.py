"""``POST /collections/`` names the new folder by the configured-folder rule and renames no other one."""
from __future__ import annotations

import asyncio
import functools
import json
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from archon_search.collection_meta import CollectionMeta
from archon_search.progress import CollectionProgress, IndexingStatus
from tests._parked_lock import parked_waiters
from tests.integration.conftest import make_real_app, wait_for_job_done

pytestmark = pytest.mark.integration

_NAME_TAKEN = "collection name already registered"
_NAME_INVALID = "the folder's collection name is not valid or is longer than 64 characters"


def _folder(tmp_path: Path, relative: str, *, create: bool = True) -> str:
    folder = tmp_path / "corpora" / relative
    if create:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "doc.txt").write_text(f"{relative} document text.\n")
    return str(folder.resolve())


def _toml(collections: Sequence[str] = ()) -> str:
    return f"[collections]\ncollections = {json.dumps(list(collections))}\npinned_collections = []\n"


def _persisting(client: TestClient, tmp_path: Path, key: str) -> Path:
    """Authorise *client* and have the app persist config changes, as a server with a config file does."""
    client.headers["Authorization"] = f"Bearer {key}"
    config_path = tmp_path / "archon-search.toml"
    client.app.state.config_path = str(config_path)
    return config_path


def _add(client: TestClient, path: str) -> Any:
    return client.post("/collections/", json={"path": path})


def _add_done(client: TestClient, path: str) -> str:
    """Add *path*, wait for its ingest job and return the collection name the job got."""
    response = _add(client, path)
    assert response.status_code == 202, response.text
    wait_for_job_done(client, response.json()["job_id"], what="collection add")
    return response.json()["collection"]


def _entries(client: TestClient) -> dict[str, dict[str, Any]]:
    response = client.get("/collections/")
    assert response.status_code == 200, response.text
    return {entry["name"]: entry for entry in response.json()}


def _record(tmp_path: Path) -> dict[str, str]:
    return json.loads((tmp_path / "db" / "folder_names.json").read_text())


def _meta_rows(client: TestClient) -> list[CollectionMeta]:
    return client.portal.call(client.app.state.search_store.get_all_collections_meta)


@pytest.mark.parametrize("a_docs_state", ["stored", "unstored", "record_lost_added", "record_lost_ingested"])
def test_add_sameBasename_getsLongerName(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, a_docs_state: str
) -> None:
    first = _folder(tmp_path, "a/docs", create=a_docs_state in ("stored", "record_lost_added"))
    second = _folder(tmp_path, "b/docs")
    configured = [] if a_docs_state == "record_lost_added" else [first]

    with make_real_app(tmp_path, monkeypatch, toml_content=_toml(configured)) as (client, _cfg, key):
        config_path = _persisting(client, tmp_path, key)
        if a_docs_state == "record_lost_added":
            assert _add_done(client, first) == "docs"
        if a_docs_state == "record_lost_ingested":
            _folder(tmp_path, "a/docs")  # created after the startup sync: not in the sync manifest
            response = client.post("/ingest", json={"collection": "docs", "path": first})
            assert response.status_code == 202, response.text
            wait_for_job_done(client, response.json()["job_id"], what="ingest")
        if a_docs_state.startswith("record_lost"):
            manifest = tmp_path / "db" / "sync_manifest.json"
            assert not manifest.exists() or first not in json.loads(manifest.read_text()).values()
            (tmp_path / "db" / "folder_names.json").unlink(missing_ok=True)

        assert _add_done(client, second) == "b_docs"

        sync = client.post("/sync")
        assert sync.status_code == 202, sync.text
        wait_for_job_done(client, sync.json()["job_id"], what="sync")
        entries = _entries(client)
        assert {name: entry["path"] for name, entry in entries.items()} == {"docs": first, "b_docs": second}
        assert entries["b_docs"]["searchable"] is True

    with make_real_app(tmp_path, monkeypatch, toml_content=config_path.read_text()) as (client, _cfg, key):
        client.headers["Authorization"] = f"Bearer {key}"
        entries = _entries(client)
        assert {name: entry["path"] for name, entry in entries.items()} == {"docs": first, "b_docs": second}
        assert entries["b_docs"]["searchable"] is True


@pytest.mark.parametrize(
    ("relative", "stored_name", "detail"),
    [("a/docs", "docs", _NAME_TAKEN), ("x" * 65, None, _NAME_INVALID)],
    ids=["stored-by-another-namespace", "longer-than-64"],
)
def test_add_refusals_leaveConfigAndStore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative: str, stored_name: str | None, detail: str
) -> None:
    folder = _folder(tmp_path, relative)
    with make_real_app(tmp_path, monkeypatch, toml_content=_toml()) as (client, cfg, key):
        config_path = _persisting(client, tmp_path, key)
        if stored_name is not None:
            client.portal.call(
                client.app.state.search_store.update_collection_meta,
                CollectionMeta(name=stored_name, namespace="tenant", active_embedding_model=cfg.embedding_model),
            )
            client.app.state.state_store.update_collection(stored_name, CollectionProgress(IndexingStatus.FAILED))
        rows, config_text = _meta_rows(client), config_path.read_text()

        response = _add(client, folder)

        assert (response.status_code, response.json()) == (409, {"detail": detail})
        assert cfg.collections == []
        assert config_path.read_text() == config_text
        assert _meta_rows(client) == rows
        assert client.app.state.job_store.list() == []
        record = tmp_path / "db" / "folder_names.json"
        assert not record.exists() or folder not in _record(tmp_path)
        if stored_name is not None:  # a refused add leaves the owner's progress alone
            assert stored_name in client.app.state.state_store.read().collections


def _hold_first_reads(client: TestClient, monkeypatch: pytest.MonkeyPatch, count: int) -> None:
    """Hold the first *count* metadata reads until all of them have read, so the requests overlap."""
    store = client.app.state.search_store
    real_read = store.get_all_collections_meta
    all_read = asyncio.Event()
    reads = 0

    async def _read() -> list[CollectionMeta]:
        nonlocal reads
        rows = await real_read()
        reads += 1
        if reads <= count:
            if reads == count:
                all_read.set()
            await asyncio.wait_for(all_read.wait(), timeout=10)
        return rows

    monkeypatch.setattr(store, "get_all_collections_meta", _read)


@pytest.mark.parametrize("same_path", [False, True], ids=["two-docs-folders", "same-path-twice"])
def test_add_concurrent_distinctOrRefused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, same_path: bool
) -> None:
    first = _folder(tmp_path, "a/docs")
    second = first if same_path else _folder(tmp_path, "b/docs")
    with make_real_app(tmp_path, monkeypatch) as (client, cfg, key):
        client.headers["Authorization"] = f"Bearer {key}"
        _hold_first_reads(client, monkeypatch, 2)

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda path: _add(client, path), [first, second]))

        accepted = [response.json() for response in responses if response.status_code == 202]
        for job in accepted:
            wait_for_job_done(client, job["job_id"], what="collection add")
        names = {job["collection"] for job in accepted}
        entries = _entries(client)
        assert set(entries) == names
        if same_path:
            assert sorted(response.status_code for response in responses) == [202, 409]
            refused = next(response for response in responses if response.status_code == 409)
            assert refused.json() == {"detail": "collection already registered"}
            assert cfg.collections == [first]
        else:
            assert len(accepted) == 2 and len(names) == 2 and "docs" in names
            # Each job's name stands for the folder that job was asked to add.
            for response, path in zip(responses, [first, second]):
                assert entries[response.json()["collection"]]["path"] == path


def test_add_nameIngestedMeanwhile_409(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _folder(tmp_path, "a/docs")
    with make_real_app(tmp_path, monkeypatch, toml_content=_toml()) as (client, cfg, key):
        config_path = _persisting(client, tmp_path, key)
        store = client.app.state.search_store
        # An ingest of the name holds the collection lock and stores its row while the add waits for that lock.
        ingested = CollectionMeta(name="docs", namespace="default", description="ingested", chunk_count=3)
        lock = store.lock_for("docs")
        client.portal.call(lock.acquire)

        with ThreadPoolExecutor(max_workers=1) as pool:
            adding = pool.submit(_add, client, folder)
            try:
                deadline = time.monotonic() + 10
                while not parked_waiters(lock):
                    assert not adding.done() and time.monotonic() < deadline, "the add did not wait for the lock"
                    time.sleep(0.01)
                client.portal.call(functools.partial(store.update_collection_meta, ingested, _locked_by_caller=True))
                row = client.portal.call(store.get_collection_meta, "docs")
            finally:
                client.portal.call(lock.release)
            response = adding.result(timeout=30)

        assert (response.status_code, response.json()) == (409, {"detail": _NAME_TAKEN})
        assert client.portal.call(store.get_collection_meta, "docs") == row
        assert cfg.collections == []
        assert folder not in config_path.read_text()
        assert folder not in _record(tmp_path)
        assert client.app.state.job_store.list() == []
        assert not store.lock_for("docs").locked()


def test_add_clearsStaleProgress_andRollbackForgets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = _folder(tmp_path, "a/docs")
    second = _folder(tmp_path, "b/docs")
    with make_real_app(tmp_path, monkeypatch) as (client, cfg, key):
        client.headers["Authorization"] = f"Bearer {key}"
        # Left by a folder of this name that a config edit removed before it was stored.
        client.app.state.state_store.update_collection("docs", CollectionProgress(IndexingStatus.FAILED))

        assert _add_done(client, first) == "docs"
        assert _entries(client)["docs"]["status"] == "indexed"

        store = client.app.state.search_store

        def _assert_rolled_back(response: Any, status: int) -> None:
            assert response.status_code == status, response.text
            assert cfg.collections == [first]
            assert _record(tmp_path) == {first: "docs"}
            assert [row.name for row in _meta_rows(client)] == ["docs"]

        with monkeypatch.context() as patched:
            patched.setattr("archon_search.constants.INGEST_LOCK_TIMEOUT_S", 0.1)
            lock = store.lock_for("b_docs")
            client.portal.call(lock.acquire)
            try:
                _assert_rolled_back(_add(client, second), 503)
            finally:
                client.portal.call(lock.release)

        real_write = store.update_collection_meta

        async def _write_then_fail(meta: CollectionMeta, **kwargs: Any) -> None:
            await real_write(meta, **kwargs)
            raise RuntimeError("failed after the row was written")

        with monkeypatch.context() as patched:
            patched.setattr(store, "update_collection_meta", _write_then_fail)
            _assert_rolled_back(_add(client, second), 500)
        assert not store.lock_for("b_docs").locked()

        with monkeypatch.context() as patched:
            patched.setattr(client.app.state.job_store, "create", MagicMock(side_effect=OSError("disk full")))
            _assert_rolled_back(_add(client, second), 500)

        assert _add_done(client, second) == "b_docs"  # the failed adds left the lock free and no row behind
