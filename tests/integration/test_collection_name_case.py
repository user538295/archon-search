"""A collection name is taken in every letter case: on a case-insensitive filesystem (macOS) ``docs`` and ``DOCS`` are
one LanceDB table, so a second spelling would read, write and drop the first one's chunks."""
from __future__ import annotations

import secrets
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from archon_search.lance_session import list_all_table_names
from archon_search.store import COLLECTION_UNAVAILABLE_DETAIL
from archon_search.sync import reserve_configured_names
from archon_search.types import JobStatus
from tests.integration._collection_helpers import (
    add_collection,
    add_done,
    collections_toml,
    make_folder,
    persisting,
)
from tests.integration.conftest import (
    ingest_doc,
    make_real_app,
    mcp_initialize,
    mcp_tool_call,
    search,
    wait_for_job_done,
)

pytestmark = pytest.mark.integration

_TENANT = "tenant"


def _auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _name_record_text(tmp_path: Path) -> str | None:
    path = tmp_path / "db" / "folder_names.json"
    return path.read_text() if path.exists() else None


def _list_folder(client: TestClient, folder: str) -> None:
    """Put *folder* on the running server's list, as if it had been configured after the data was stored."""
    state = client.app.state
    state.config.collections.append(folder)
    reserve_configured_names(state.search_store, state.config)


def _tables(client: TestClient) -> list[str]:
    store = client.app.state.search_store

    async def _list() -> list[str]:
        return await list_all_table_names(store._require_connected())

    return client.portal.call(_list)


def _store_docs(client: TestClient, key: str, stored: str) -> None:
    """Store ``Docs``: with its row, or as an orphaned table."""
    ingest_doc(client, "Docs", "kept text", "/notes/kept.md", api_key=key)
    if stored == "table":
        client.portal.call(client.app.state.search_store.delete_collection_meta, "Docs", "default")


@pytest.mark.parametrize("stored", ["row", "table"])
def test_patchFolderNamedLikeAnotherSpelling_notFound_noRow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: str
) -> None:
    folder = make_folder(tmp_path, "docs", create=False)
    with make_real_app(tmp_path, monkeypatch) as (client, _, key):
        persisting(client, tmp_path, key)
        _store_docs(client, key, stored)
        _list_folder(client, folder)

        response = client.patch("/collections/docs", json={"default_ttl_seconds": 60})

        assert response.status_code == 404, response.text
        assert client.portal.call(client.app.state.search_store.collection_owners, "docs") == set()


@pytest.mark.parametrize("stored", ["row", "table"])
def test_deleteFolderNamedLikeAnotherSpelling_delistsAndKeepsTheOtherCollection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: str
) -> None:
    folder = make_folder(tmp_path, "docs", create=False)
    graph_table = "_archon_graph_default__Docs_nodes"
    with make_real_app(tmp_path, monkeypatch) as (client, config, key):
        persisting(client, tmp_path, key)
        _store_docs(client, key, stored)
        store = client.app.state.search_store

        async def _graph() -> None:
            await store._require_connected().create_table(graph_table, data=[{"id": "node"}])

        client.portal.call(_graph)
        _list_folder(client, folder)

        response = client.delete("/collections/docs")

        assert response.status_code == 200, response.text
        assert config.collections == []
        assert client.portal.call(store.count_chunks, "Docs", "default") == 1
        assert graph_table in _tables(client)


def test_defaultKey_otherSpellingOfAFolderName_refusedWhileNothingStored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = make_folder(tmp_path, "docs", create=False)
    with make_real_app(tmp_path, monkeypatch, toml_content=collections_toml([folder])) as (client, _, key):
        client.headers["Authorization"] = f"Bearer {key}"

        refused = client.post(
            "/ingest", json={"collection": "DOCS", "documents": [{"text": "x", "source_path": "/notes/x.md"}]}
        )
        assert refused.status_code == 202, refused.text
        with pytest.raises(pytest.fail.Exception, match=COLLECTION_UNAVAILABLE_DETAIL):
            wait_for_job_done(client, refused.json()["job_id"], what="ingest")
        assert "DOCS" not in _tables(client)
        ingest_doc(client, "docs", "exact name text", "/notes/exact.md", api_key=key)


def test_forceOverwrite_storedOtherSpellingOfAFolderName_recreatesIt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = make_folder(tmp_path, "docs", create=False)
    with make_real_app(tmp_path, monkeypatch) as (client, _, key):
        client.headers["Authorization"] = f"Bearer {key}"
        ingest_doc(client, "DOCS", "kept text", "/notes/kept.md", api_key=key)
        export = client.post("/collections/DOCS/export", json={})
        assert export.status_code == 202, export.text
        archive = wait_for_job_done(client, export.json()["job_id"], what="export").output_path
        _list_folder(client, folder)

        imported = client.post("/collections/DOCS/import", json={"path": archive, "force_overwrite": True})

        assert imported.status_code == 202, imported.text
        wait_for_job_done(client, imported.json()["job_id"], what="import")
        assert client.portal.call(client.app.state.search_store.count_chunks, "DOCS", "default") == 1


def test_add_folderWithItsOwnOrphanedTable_allowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = make_folder(tmp_path, "notes")
    with make_real_app(tmp_path, monkeypatch) as (client, _, key):
        persisting(client, tmp_path, key)
        ingest_doc(client, "notes", "stored text", "/notes/stored.md", api_key=key)
        client.portal.call(client.app.state.search_store.delete_collection_meta, "notes", "default")

        add_done(client, folder)


def test_otherSpellingOfStoredName_cannotBeClaimedReadOrWritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_key = secrets.token_hex(32)
    with make_real_app(tmp_path, monkeypatch, namespaces={tenant_key: _TENANT}) as (client, _, key):
        ingest_doc(client, "docs", "tenant secret text", "/notes/tenant.md", api_key=tenant_key)

        refused = client.post(
            "/ingest",
            json={"collection": "DOCS", "documents": [{"text": "intruder", "source_path": "/notes/other.md"}]},
            headers=_auth(key),
        )
        assert refused.status_code == 202, refused.text
        with pytest.raises(pytest.fail.Exception, match=COLLECTION_UNAVAILABLE_DETAIL):
            wait_for_job_done(client, refused.json()["job_id"], what="ingest")
        assert client.app.state.job_store.get(refused.json()["job_id"]).status == JobStatus.FAILED

        second = client.get("/collections/DOCS", headers=_auth(key))
        assert second.status_code == 404, second.text
        kept = search(client, "docs", "secret", api_key=tenant_key)
        assert [hit["text"] for hit in kept] == ["tenant secret text"]


@pytest.mark.parametrize("stored", ["row", "table"])
def test_add_folderNamedLikeAnotherSpelling_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: str
) -> None:
    folder = make_folder(tmp_path, "notes")
    with make_real_app(tmp_path, monkeypatch) as (client, config, key):
        persisting(client, tmp_path, key)
        ingest_doc(client, "Notes", "stored text", "/notes/stored.md", api_key=key)
        if stored == "table":
            client.portal.call(client.app.state.search_store.delete_collection_meta, "Notes", "default")
        record = _name_record_text(tmp_path)

        response = add_collection(client, folder)

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "collection name already registered"
        assert config.collections == []
        assert not (tmp_path / "archon-search.toml").exists()
        assert _name_record_text(tmp_path) == record


def test_mcpIngestWithoutCollection_writesTheFirstListedFoldersCollection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = make_folder(tmp_path, "first")
    second = make_folder(tmp_path, "second")
    source = Path(make_folder(tmp_path, "source"))
    with make_real_app(
        tmp_path, monkeypatch, mcp_enabled=True, toml_content=collections_toml([first, second])
    ) as (client, _, key):
        session = mcp_initialize(client, key)

        answer = mcp_tool_call(client, key, session, "ingest_file", {"path": str(source / "doc.txt")})

        assert answer["status"] == "ok", answer
        hits = search(client, "first", "source document text", api_key=key)
        assert str(source / "doc.txt") in [hit["source_path"] for hit in hits]
