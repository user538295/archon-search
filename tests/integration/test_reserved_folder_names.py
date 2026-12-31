"""A configured folder's name is kept from other namespaces (S40): the writers that are allowed still are, and an owner's
``force_overwrite`` import keeps it (S41)."""
from __future__ import annotations

import contextlib
import dataclasses
import functools
import io
import json
import secrets
import tarfile
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from archon_search.collection_meta import CollectionMeta
from archon_search.description_writer import DescriptionWriter
from archon_search.server.app import _sync_watched_collection
from archon_search.store import CollectionOwnershipError
from tests.integration._collection_helpers import (
    add_done,
    collections_toml,
    make_folder,
    persisting,
)
from tests.integration.conftest import ingest_doc, make_real_app, wait_for_job_done

pytestmark = pytest.mark.integration

_TENANT = "tenant"


def test_allowedWritersUnchanged_exportStays404(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Configured but not there yet, so the startup sync stores nothing under these names.
    names = ("docs", "shelf", "kept", "notes")
    docs, shelf, kept, notes = (make_folder(tmp_path, name, create=False) for name in names)
    added = make_folder(tmp_path, "added")
    tenant_key = secrets.token_hex(32)
    with make_real_app(
        tmp_path,
        monkeypatch,
        namespaces={tenant_key: _TENANT},
        toml_content=collections_toml([docs, shelf, kept, notes]),
    ) as (client, _, key):
        persisting(client, tmp_path, key)
        store = client.app.state.search_store
        for name in names:
            with pytest.raises(CollectionOwnershipError):
                client.portal.call(store.assert_collection_creatable, name, _TENANT)

        ingest_doc(client, "docs", "default text", "/notes/default.md", api_key=key)
        user = client.portal.call(client.app.state.key_store.create, "default", None, None).token
        ingest_doc(client, "notes", "user text", "/notes/user.md", api_key=user)

        # The tenant's own stored collection of a configured name, and a new unconfigured name.
        row = CollectionMeta(name="kept", namespace=_TENANT, active_embedding_model=client.app.state.config.embedding_model)
        client.portal.call(store.update_collection_meta, row)
        ingest_doc(client, "kept", "tenant text", "/notes/kept.md", api_key=tenant_key)
        ingest_doc(client, "fresh", "tenant text", "/notes/fresh.md", api_key=tenant_key)

        create_key = functools.partial(client.app.state.key_store.create, _TENANT, None, None, admin=True)
        client.headers["Authorization"] = f"Bearer {client.portal.call(create_key).token}"
        assert add_done(client, added) == "added"

        export = client.post(
            "/collections/shelf/export", json={}, headers={"Authorization": f"Bearer {tenant_key}"}
        )
        assert export.status_code == 404, export.text
        assert client.portal.call(store.collection_owners, "shelf") == set()

        make_folder(tmp_path, "shelf")
        client.headers["Authorization"] = f"Bearer {key}"
        sync = client.post("/sync")
        assert sync.status_code == 202, sync.text
        wait_for_job_done(client, sync.json()["job_id"], what="sync")
        assert client.portal.call(store.collection_owners, "shelf") == {"default"}

        # The watcher's write, into a configured name with nothing stored.
        client.portal.call(functools.partial(store.drop_collection, "shelf", namespace="default"))
        client.portal.call(store.delete_collection_meta, "shelf", "default")
        (Path(shelf) / "new.txt").write_text("changed while watched\n")
        client.portal.call(_sync_watched_collection, client.app, "shelf", shelf)
        assert client.portal.call(store.collection_owners, "shelf") == {"default"}


def test_badConfiguredPath_otherNamesStayReserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    good = make_folder(tmp_path, "docs", create=False)
    tenant_key = secrets.token_hex(32)
    with make_real_app(
        tmp_path,
        monkeypatch,
        namespaces={tenant_key: _TENANT},
        toml_content=collections_toml(["~no_such_user_archon/x", good]),
    ) as (client, _, _key):
        store = client.app.state.search_store
        with pytest.raises(CollectionOwnershipError):
            client.portal.call(store.assert_collection_creatable, "docs", _TENANT)

    assert "no_such_user_archon" in caplog.text


@contextlib.contextmanager
def _tenant_collection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, str, CollectionMeta]]:
    """The tenant's stored collection of a configured name, exported: the app, the archive and the row before import."""
    docs = make_folder(tmp_path, "docs", create=False)
    tenant_key = secrets.token_hex(32)
    with make_real_app(
        tmp_path, monkeypatch, namespaces={tenant_key: _TENANT}, toml_content=collections_toml([docs])
    ) as (client, _, _key):
        store = client.app.state.search_store
        row = CollectionMeta(
            name="docs", namespace=_TENANT, active_embedding_model=client.app.state.config.embedding_model
        )
        client.portal.call(store.update_collection_meta, row)
        ingest_doc(client, "docs", "tenant text", "/notes/kept.md", api_key=tenant_key)
        client.headers["Authorization"] = f"Bearer {tenant_key}"
        export = client.post("/collections/docs/export", json={})
        assert export.status_code == 202, export.text
        archive = wait_for_job_done(client, export.json()["job_id"], what="export").output_path

        stored = client.portal.call(store.get_collection_meta, "docs", _TENANT)
        other_model = dataclasses.replace(stored, active_embedding_model="BAAI/bge-base-en-v1.5")
        client.portal.call(store.update_collection_meta, other_model)
        yield client, archive, stored


def _force_import(client: TestClient, archive: str) -> str:
    imported = client.post("/collections/docs/import", json={"path": archive, "force_overwrite": True})
    assert imported.status_code == 202, imported.text
    return imported.json()["job_id"]


def _assert_tenant_keeps(client: TestClient, chunk_count: int) -> CollectionMeta:
    store = client.app.state.search_store
    assert client.portal.call(store.collection_owners, "docs") == {_TENANT}
    row = client.portal.call(store.get_collection_meta, "docs", _TENANT)
    assert (row.active_embedding_model, row.chunk_count) == (client.app.state.config.embedding_model, chunk_count)
    return row


def _emptied(archive: str, description: str) -> None:
    """Rewrite *archive* as one with no documents."""
    with tarfile.open(archive, "r:gz") as tf:
        manifest = json.loads(tf.extractfile("manifest.json").read())
    manifest.update(doc_count=0, description=description)
    with tarfile.open(archive, "w:gz") as tf:
        for name, payload in (("manifest.json", json.dumps(manifest).encode()), ("documents.jsonl", b"")):
            info = tarfile.TarInfo(name=name)
            info.size = len(payload)
            tf.addfile(info, io.BytesIO(payload))


def test_forceOverwrite_reservedName_keepsOwnerAndArchiveModel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S41: the owner of a stored configured name imports over it and stays its owner, with the archive's model."""
    with _tenant_collection(tmp_path, monkeypatch) as (client, archive, stored):
        wait_for_job_done(client, _force_import(client, archive), what="import")
        _assert_tenant_keeps(client, stored.chunk_count)


@pytest.mark.parametrize("description", ["", "The tenant's quarterly reports."])
def test_forceOverwrite_reservedName_emptyArchive_keepsOwner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, description: str
) -> None:
    with _tenant_collection(tmp_path, monkeypatch) as (client, archive, _):
        _emptied(archive, description)
        wait_for_job_done(client, _force_import(client, archive), what="import")
        assert (_assert_tenant_keeps(client, 0).description or "") == description


@pytest.mark.parametrize("empty", [False, True])
def test_forceOverwrite_reservedName_failedBeforeFirstChunk_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, empty: bool
) -> None:
    """The ownership row a failed run left is not "a collection this import did not write"."""
    with _tenant_collection(tmp_path, monkeypatch) as (client, archive, stored):
        if empty:
            _emptied(archive, "The tenant's quarterly reports.")
        store = client.app.state.search_store
        # The first write of either import: an empty one writes its description only.
        target, failing = (DescriptionWriter, "apply") if empty else (store, "ensure_collection")
        with monkeypatch.context() as patch:
            patch.setattr(target, failing, AsyncMock(side_effect=RuntimeError("boom")))
            job_id = _force_import(client, archive)
            with pytest.raises(pytest.fail.Exception):
                wait_for_job_done(client, job_id, what="import")
        _assert_tenant_keeps(client, 0)

        resumed = client.post(f"/jobs/{job_id}/resume")
        assert resumed.status_code == 202, resumed.text
        wait_for_job_done(client, job_id, what="resumed import")
        _assert_tenant_keeps(client, 0 if empty else stored.chunk_count)
