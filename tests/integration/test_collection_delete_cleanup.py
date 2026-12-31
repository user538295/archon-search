"""``DELETE /collections/{name}`` removes what the folder sync and the naming rule still hold about the name."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from archon_search.config import load_config
from archon_search.progress import CollectionProgress, IndexingStatus
from tests.integration._collection_helpers import (
    add_done,
    collections_toml,
    list_entries,
    make_folder,
    name_record,
    persisting,
)
from tests.integration.conftest import ingest_doc, make_real_app, wait_for_job_done

pytestmark = pytest.mark.integration


def _manifest(tmp_path: Path) -> dict[str, str]:
    return json.loads((tmp_path / "db" / "sync_manifest.json").read_text())


def _progress(client: TestClient) -> dict[str, CollectionProgress]:
    state = client.app.state.state_store.read()
    return {} if state is None else state.collections


def _record_progress(client: TestClient, name: str, status: IndexingStatus) -> None:
    client.app.state.state_store.update_collection(name, CollectionProgress(status))


def _delete(client: TestClient, name: str) -> Any:
    return client.delete(f"/collections/{name}")


def _sync(client: TestClient) -> None:
    response = client.post("/sync")
    assert response.status_code == 202, response.text
    wait_for_job_done(client, response.json()["job_id"], what="sync")


@pytest.mark.parametrize(
    ("stored", "status", "again"),
    [
        (True, IndexingStatus.FAILED, "ingest"),
        (True, IndexingStatus.DONE, "add"),
        (False, IndexingStatus.FAILED, "ingest"),
    ],
    ids=["stored-then-ingest", "stored-then-add", "config-only-then-ingest"],
)
def test_delete_thenReadd_noOldProgress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: bool, status: IndexingStatus, again: str
) -> None:
    folder = make_folder(tmp_path, "a/docs", create=stored)
    with make_real_app(tmp_path, monkeypatch, toml_content=collections_toml([folder])) as (client, _cfg, key):
        persisting(client, tmp_path, key)
        assert list_entries(client)["docs"]["searchable"] is stored
        _record_progress(client, "docs", status)

        response = _delete(client, "docs")
        assert response.status_code == 200, response.text
        assert "docs" not in _progress(client)

        if again == "add":
            make_folder(tmp_path, "a/docs")
            assert add_done(client, folder) == "docs"
        else:
            ingest_doc(client, "docs", "fresh text", str(tmp_path / "fresh.txt"), api_key=key)
        assert list_entries(client)["docs"]["status"] == "indexed"


def test_delete_thenDirectIngest_survivesSync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = make_folder(tmp_path, "a/docs")
    with make_real_app(tmp_path, monkeypatch, toml_content=collections_toml([folder])) as (client, _cfg, key):
        persisting(client, tmp_path, key)
        assert _manifest(tmp_path) == {"docs": folder}

        response = _delete(client, "docs")
        assert response.status_code == 200, response.text
        ingest_doc(client, "docs", "content added after the delete", str(tmp_path / "after.txt"), api_key=key)
        _sync(client)

        entry = list_entries(client)["docs"]
        assert (entry["searchable"], entry["doc_count"]) == (True, 1)


def test_delete_sameNamedPair_keepsOther(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = make_folder(tmp_path, "a/docs")
    second = make_folder(tmp_path, "b/docs")
    with make_real_app(tmp_path, monkeypatch, toml_content=collections_toml([first, second])) as (client, _cfg, key):
        config_path = persisting(client, tmp_path, key)
        ingest_doc(client, "b_docs", "ingested directly into b_docs", str(tmp_path / "direct.txt"), api_key=key)
        before = list_entries(client)["b_docs"]
        assert (before["path"], before["doc_count"]) == (second, 2)

        response = _delete(client, "a_docs")

        assert response.status_code == 200, response.text
        assert list_entries(client) == {"b_docs": before}
        assert _manifest(tmp_path) == {"b_docs": second}
        assert name_record(tmp_path) == {second: "b_docs"}

    with make_real_app(tmp_path, monkeypatch, toml_content=config_path.read_text()) as (client, _cfg, key):
        client.headers["Authorization"] = f"Bearer {key}"
        _sync(client)
        entries = list_entries(client)
        assert set(entries) == {"b_docs"}
        assert (entries["b_docs"]["path"], entries["b_docs"]["doc_count"]) == (second, 2)


def test_delete_metaDeleteFails_forgetsName(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = make_folder(tmp_path, "a/docs")
    with make_real_app(tmp_path, monkeypatch, toml_content=collections_toml([folder])) as (client, cfg, key):
        persisting(client, tmp_path, key)
        _record_progress(client, "docs", IndexingStatus.DONE)
        assert name_record(tmp_path) == {folder: "docs"}
        monkeypatch.setattr(
            client.app.state.search_store, "delete_collection_meta", AsyncMock(side_effect=RuntimeError("boom"))
        )

        response = _delete(client, "docs")

        assert response.status_code == 500, response.text
        assert cfg.collections == []
        assert name_record(tmp_path) == {}
        assert _manifest(tmp_path) == {}
        assert "docs" in _progress(client)  # the removal did not succeed


@pytest.mark.parametrize("failure", ["drop", "config_save"])
def test_delete_rolledBack_keepsNameAndProgress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    folder = make_folder(tmp_path, "a/docs")
    with make_real_app(tmp_path, monkeypatch, toml_content=collections_toml([folder])) as (client, cfg, key):
        persisting(client, tmp_path, key)
        _record_progress(client, "docs", IndexingStatus.DONE)
        record, manifest, progress = name_record(tmp_path), _manifest(tmp_path), _progress(client)["docs"]
        assert (record, manifest) == ({folder: "docs"}, {"docs": folder})
        if failure == "drop":
            monkeypatch.setattr(
                client.app.state.search_store, "drop_collection", AsyncMock(side_effect=RuntimeError("boom"))
            )
        else:
            client.app.state.config_path = str(tmp_path)  # a directory: the save fails

        response = _delete(client, "docs")

        assert response.status_code == 500, response.text
        assert cfg.collections == [folder]
        assert name_record(tmp_path) == record
        assert _manifest(tmp_path) == manifest
        assert _progress(client)["docs"] == progress


def test_delete_pathConfiguredAgain_keepsNameAndManifest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = make_folder(tmp_path, "a/docs")
    with make_real_app(tmp_path, monkeypatch, toml_content=collections_toml([folder])) as (client, cfg, key):
        persisting(client, tmp_path, key)
        store = client.app.state.search_store
        real_drop = store.drop_collection

        async def _drop_while_path_returns(*args: Any, **kwargs: Any) -> None:
            cfg.collections.append(folder)  # another request registers the path again while the drop awaits
            await real_drop(*args, **kwargs)

        monkeypatch.setattr(store, "drop_collection", _drop_while_path_returns)

        response = _delete(client, "docs")

        assert response.status_code == 200, response.text
        assert name_record(tmp_path) == {folder: "docs"}
        assert _manifest(tmp_path) == {"docs": folder}


def test_delete_cancelledDuringDrop_keepsFolder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = make_folder(tmp_path, "a/docs")
    with make_real_app(tmp_path, monkeypatch, toml_content=collections_toml([folder])) as (client, cfg, key):
        config_path = persisting(client, tmp_path, key)
        _record_progress(client, "docs", IndexingStatus.DONE)
        monkeypatch.setattr(
            client.app.state.search_store, "drop_collection", AsyncMock(side_effect=asyncio.CancelledError)
        )

        with pytest.raises(BaseException):  # noqa: B017 -- how the cancellation surfaces is not under test
            _delete(client, "docs")

        assert cfg.collections == [folder]  # the table is still there: the folder goes back for a repeat
        assert load_config(config_path).collections == [folder]
        assert name_record(tmp_path) == {folder: "docs"}
        assert _manifest(tmp_path) == {"docs": folder}
        assert "docs" in _progress(client)  # the removal did not succeed
        assert not client.app.state.search_store.lock_for("docs").locked()


def test_delete_cleanupError_stillSucceedsAndReleasesLock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = make_folder(tmp_path, "a/docs")
    with make_real_app(tmp_path, monkeypatch, toml_content=collections_toml([folder])) as (client, _cfg, key):
        persisting(client, tmp_path, key)
        monkeypatch.setattr(
            "archon_search.services.collection_registry_service.manifest_remove_entry", MagicMock(side_effect=RuntimeError("boom"))
        )
        lock = client.app.state.search_store.lock_for("docs")

        response = _delete(client, "docs")

        assert response.status_code == 200, response.text
        assert not lock.locked()


@pytest.mark.parametrize("content", [b"\xff\xfe{", b'["docs"]', b'"docs"'], ids=["undecodable", "array", "string"])
def test_delete_damagedManifest_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: bytes
) -> None:
    folder = make_folder(tmp_path, "a/docs")
    with make_real_app(tmp_path, monkeypatch, toml_content=collections_toml([folder])) as (client, _cfg, key):
        persisting(client, tmp_path, key)
        manifest = tmp_path / "db" / "sync_manifest.json"
        manifest.write_bytes(content)

        response = _delete(client, "docs")

        assert response.status_code == 200, response.text
        assert manifest.read_bytes() == content
        assert name_record(tmp_path) == {}
