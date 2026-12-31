"""REST ``GET /collections/``, the detail, ``PATCH`` and ``/description`` answer the one collection entry of the service."""
from __future__ import annotations

import asyncio
import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search.collection_meta import CollectionMeta
from archon_search.progress import CollectionProgress, IndexingState, IndexingStatus
from tests.integration.conftest import (
    _await_startup_sync,
    ingest_doc,
    make_real_app,
    wait_for_job_done,
)

pytestmark = pytest.mark.integration

_ENTRY_FIELDS = {
    "name",
    "path",
    "namespace",
    "description",
    "description_source",
    "description_status",
    "doc_count",
    "chunk_count",
    "status",
    "searchable",
    "active_embedding_model",
    "pending_embedding_model",
    "needs_reindex",
    "last_indexed",
    "last_described",
}
_OTHER_KEY = "f" * 64


def _auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _folder(tmp_path: Path, name: str) -> str:
    folder = tmp_path / "corpora" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "doc.txt").write_text(f"{name} document text.\n")
    return str(folder.resolve())


def _store_row(client: TestClient, name: str, namespace: str = "default", **fields: Any) -> None:
    meta = CollectionMeta(name=name, namespace=namespace, **fields)
    client.portal.call(client.app.state.search_store.update_collection_meta, meta)


def _list(client: TestClient, key: str) -> list[dict[str, Any]]:
    response = client.get("/collections/", headers=_auth(key))
    assert response.status_code == 200, response.text
    return response.json()


def _by_name(client: TestClient, key: str) -> dict[str, dict[str, Any]]:
    return {entry["name"]: entry for entry in _list(client, key)}


def _record(client: TestClient, statuses: dict[str, IndexingStatus]) -> None:
    client.app.state.state_store.write(
        IndexingState(collections={name: CollectionProgress(status=status) for name, status in statuses.items()})
    )


def test_restList_returnsAllFieldsSortedByName(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    zeta = _folder(tmp_path, "zeta")
    with make_real_app(tmp_path, monkeypatch) as (client, config, key):
        _await_startup_sync(client.app)
        ingest_doc(client, "mid", "Some text about retrieval.", "/virtual/mid.txt", api_key=key)
        _store_row(client, "alpha", last_described=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC))
        config.collections = [zeta]

        entries = _list(client, key)

        assert [entry["name"] for entry in entries] == ["alpha", "mid", "zeta"]
        assert all(set(entry) == _ENTRY_FIELDS for entry in entries)
        alpha, mid, unstored = entries
        assert alpha["last_described"] == "2026-01-02T03:04:05+00:00"
        assert mid["searchable"] is True
        assert (mid["doc_count"], mid["status"]) == (1, "indexed")
        assert mid["chunk_count"] >= 1
        assert mid["last_indexed"].endswith("+00:00")
        assert unstored == {
            "name": "zeta",
            "path": zeta,
            "namespace": "default",
            "description": "",
            "description_source": None,
            "description_status": None,
            "doc_count": 0,
            "chunk_count": 0,
            "status": "not_yet_indexed",
            "searchable": False,
            "active_embedding_model": config.embedding_model,
            "pending_embedding_model": None,
            "needs_reindex": False,
            "last_indexed": None,
            "last_described": None,
        }
        for entry in entries:
            detail = client.get(f"/collections/{entry['name']}", headers=_auth(key))
            assert detail.status_code == 200, detail.text
            body = detail.json()
            assert {field: body[field] for field in _ENTRY_FIELDS} == entry
        assert client.get("/collections/zeta", headers=_auth(key)).json()["acl_open_count"] == 0


def test_restList_namespaceVisibility(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folders = [_folder(tmp_path, "shared"), _folder(tmp_path, "local")]
    with make_real_app(tmp_path, monkeypatch, namespaces={_OTHER_KEY: "team"}) as (client, config, key):
        _await_startup_sync(client.app)
        _store_row(client, "shared", namespace="team")
        config.collections = folders

        assert [entry["name"] for entry in _list(client, key)] == ["local"]
        team = _list(client, _OTHER_KEY)
        assert [(entry["name"], entry["namespace"], entry["searchable"]) for entry in team] == [("shared", "team", True)]


def test_restList_statusFromStateAndContent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    recorded = {
        "pend": IndexingStatus.PENDING,
        "running": IndexingStatus.IN_PROGRESS,
        "finished": IndexingStatus.DONE,
        "broken": IndexingStatus.FAILED,
    }
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        _await_startup_sync(client.app)
        for name in [*recorded, "empty"]:
            _store_row(client, name)
        ingest_doc(client, "full", "Some text about retrieval.", "/virtual/full.txt", api_key=key)
        _record(client, recorded)

        entries = _by_name(client, key)
        assert {name: entry["status"] for name, entry in entries.items()} == {
            **{name: status.value for name, status in recorded.items()},
            "empty": "not_yet_indexed",
            "full": "indexed",
        }
        assert entries["broken"]["searchable"] is True
        assert entries["running"]["searchable"] is True
        assert client.get("/collections/broken", headers=_auth(key)).json()["status"] == "failed"

        state_file = client.app.state.state_store._state_file
        for damage in (lambda: state_file.write_text("{not json"), state_file.unlink):
            damage()
            entries = _by_name(client, key)
            assert (entries["broken"]["status"], entries["full"]["status"]) == ("not_yet_indexed", "indexed")


def test_addedCollection_heldIngest_listedSearchable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _folder(tmp_path, "held")
    release = threading.Event()
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        _await_startup_sync(client.app)
        real_ingest = client.app.state.pipeline.ingest_directory

        async def held_ingest(*args: Any, **kwargs: Any) -> Any:
            while not release.is_set():
                await asyncio.sleep(0.01)
            return await real_ingest(*args, **kwargs)

        monkeypatch.setattr(client.app.state.pipeline, "ingest_directory", held_ingest)
        try:
            added = client.post("/collections/", json={"path": folder}, headers=_auth(key))
            assert added.status_code == 202, added.text

            entry = _by_name(client, key)["held"]
            assert (entry["searchable"], entry["chunk_count"], entry["status"]) == (True, 0, "not_yet_indexed")
            found = client.post("/search", json={"query": "document", "collection": "held"}, headers=_auth(key))
            assert found.status_code == 200, found.text
            assert found.json()["results"] == []
        finally:
            release.set()


def test_restList_afterRestart_sameOrderAndStatus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        _await_startup_sync(client.app)
        ingest_doc(client, "beta", "Some text about retrieval.", "/virtual/beta.txt", api_key=key)
        _store_row(client, "alpha")
        _record(client, {"alpha": IndexingStatus.FAILED})
        before = [(entry["name"], entry["status"]) for entry in _list(client, key)]

    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        _await_startup_sync(client.app)
        after = [(entry["name"], entry["status"]) for entry in _list(client, key)]

    assert before == [("alpha", "failed"), ("beta", "indexed")]
    assert after == before


def test_restList_metadataFailure_503(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, config, key):
        _await_startup_sync(client.app)
        config.collections = [_folder(tmp_path, "configured")]

        async def fail() -> None:
            raise OSError("/secret/store/path is unreadable")

        monkeypatch.setattr(client.app.state.search_store, "get_all_collections_meta", fail)

        response = client.get("/collections/", headers=_auth(key))

        assert response.status_code == 503, response.text
        assert response.json() == {
            "detail": "service unavailable: metadata store could not be reached",
            "code": "metadata_store_error",
        }
        spec = client.app.openapi()["paths"]["/collections/"]["get"]["responses"]
        assert "503" in spec, json.dumps(spec)


def test_patchAndDescription_returnListValues(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _folder(tmp_path, "docs")
    with make_real_app(tmp_path, monkeypatch) as (client, config, key):
        _await_startup_sync(client.app)
        ingest_doc(client, "docs", "Some text about retrieval.", "/virtual/docs.txt", api_key=key)
        config.collections = [folder]

        calls = {
            "patch": lambda: client.patch("/collections/docs", json={"default_ttl_seconds": 60}, headers=_auth(key)),
            "put": lambda: client.put(
                "/collections/docs/description", json={"description": "Manual text."}, headers=_auth(key)
            ),
            "delete": lambda: client.delete("/collections/docs/description", headers=_auth(key)),
        }
        for label, call in calls.items():
            response = call()
            assert response.status_code == 200, f"{label}: {response.text}"
            entry = _by_name(client, key)["docs"]
            body = response.json()
            assert (body["status"], body["searchable"]) == ("indexed", True), label
            assert {field: body[field] for field in _ENTRY_FIELDS} == entry, label


_OVER_LIMIT = 65  # the store caps a collection name at 64 characters
_LONG_NAME = "n" * _OVER_LIMIT
_NOT_FOUND_NAMES = ("m" * _OVER_LIMIT, "_hidden")
_STORE_METHODS_BY_NAME = (
    "get_collection_meta",
    "count_chunks",
    "count_documents",
    "get_acl_stats",
    "drop_collection",
    "delete_collection_meta",
)


def _spy_store_names(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Record ``(method, collection name)`` for every store call that takes a collection name."""
    calls: list[tuple[str, str]] = []
    store = client.app.state.search_store
    for method in _STORE_METHODS_BY_NAME:
        real = getattr(store, method)

        async def spy(name: str, *args: Any, _real: Any = real, _method: str = method, **kwargs: Any) -> Any:
            calls.append((_method, name))
            return await _real(name, *args, **kwargs)

        monkeypatch.setattr(store, method, spy)
    return calls


def test_detail_invalidName_noStoreCall(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch, namespaces={_OTHER_KEY: "team"}) as (client, config, key):
        _await_startup_sync(client.app)
        config.collections = [_folder(tmp_path, _LONG_NAME)]
        calls = _spy_store_names(client, monkeypatch)

        configured = client.get(f"/collections/{_LONG_NAME}", headers=_auth(key))
        unknown = [client.get(f"/collections/{name}", headers=_auth(key)) for name in _NOT_FOUND_NAMES]
        foreign = client.get(f"/collections/{_LONG_NAME}", headers=_auth(_OTHER_KEY))

        assert configured.status_code == 200, configured.text
        body = configured.json()
        assert (body["searchable"], body["chunk_count"], body["acl_open_count"]) == (False, 0, 0)
        assert body["path"] == config.collections[0]
        assert [response.status_code for response in unknown] == [404, 404]
        assert foreign.status_code == 404
        assert calls == []


def test_delete_invalidName_noStoreCall(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, config, key):
        _await_startup_sync(client.app)
        config.collections = [_folder(tmp_path, _LONG_NAME)]
        calls = _spy_store_names(client, monkeypatch)

        unknown = [client.delete(f"/collections/{name}", headers=_auth(key)) for name in _NOT_FOUND_NAMES]
        configured = client.delete(f"/collections/{_LONG_NAME}", headers=_auth(key))

        assert [response.status_code for response in unknown] == [404, 404]
        assert configured.status_code == 200, configured.text
        assert configured.json() == {"name": _LONG_NAME, "deleted": True}
        assert config.collections == []
        assert calls == []


def test_detail_metadataFailure_503(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch, raise_server_exceptions=False) as (client, config, key):
        _await_startup_sync(client.app)
        config.collections = [_folder(tmp_path, "configured")]
        _store_row(client, "stored")

        async def fail(*args: Any, **kwargs: Any) -> None:
            raise OSError("/secret/store/path is unreadable")

        # A stored name fails on its own row; a configured, unstored one on the read of all rows.
        for method, name in (("get_collection_meta", "stored"), ("get_all_collections_meta", "configured")):
            with monkeypatch.context() as patch:
                patch.setattr(client.app.state.search_store, method, fail)
                response = client.get(f"/collections/{name}", headers=_auth(key))
                removal = client.delete(f"/collections/{name}", headers=_auth(key))

            assert response.status_code == 503, f"{method}: {response.text}"
            assert response.json() == {
                "detail": "service unavailable: metadata store could not be reached",
                "code": "metadata_store_error",
            }
            assert (removal.status_code, removal.json()) == (503, response.json()), f"{method}: {removal.text}"
        spec = client.app.openapi()["paths"]["/collections/{name}"]
        assert "503" in spec["get"]["responses"]


def test_detailAndList_countFailure_keepIndexed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _folder(tmp_path, "added")
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        _await_startup_sync(client.app)
        added = client.post("/collections/", json={"path": folder}, headers=_auth(key))
        assert added.status_code == 202, added.text
        wait_for_job_done(client, added.json()["job_id"], what="the first ingest of the added collection")
        # Right after the first ingest the saved count can still be 0: only the ``last_indexed`` stamp says there is
        # content.
        store = client.app.state.search_store
        row = client.portal.call(store.get_collection_meta, "added")
        row.chunk_count = 0
        client.portal.call(store.update_collection_meta, row)
        row = client.portal.call(store.get_collection_meta, "added")
        assert (row.chunk_count, row.last_indexed is not None) == (0, True)

        async def fail(*args: Any, **kwargs: Any) -> int:
            raise OSError("table unreadable")

        monkeypatch.setattr(client.app.state.search_store, "count_chunks", fail)
        monkeypatch.setattr(client.app.state.search_store, "count_documents", fail)

        entry = _by_name(client, key)["added"]
        detail = client.get("/collections/added", headers=_auth(key))

        assert detail.status_code == 200, detail.text
        for values in (entry, detail.json()):
            assert (values["doc_count"], values["chunk_count"], values["status"]) == (0, 0, "indexed")


def test_detail_leftoverTable_reportsZeroCounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _folder(tmp_path, "left")
    with make_real_app(tmp_path, monkeypatch) as (client, config, key):
        _await_startup_sync(client.app)
        ingest_doc(client, "left", "Some text about retrieval.", "/virtual/left.txt", api_key=key)
        store = client.app.state.search_store
        client.portal.call(store.delete_collection_meta, "left", "default")
        assert client.portal.call(store.get_acl_stats, "left")[1] >= 1
        config.collections = [folder]

        body = client.get("/collections/left", headers=_auth(key)).json()

        assert (body["searchable"], body["doc_count"], body["chunk_count"]) == (False, 0, 0)
        assert (body["acl_protected_count"], body["acl_open_count"]) == (0, 0)
        assert body["status"] == "not_yet_indexed"
