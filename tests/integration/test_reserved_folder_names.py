"""A configured folder's name is kept from other namespaces (S40): the writers that are allowed still are."""
from __future__ import annotations

import functools
import secrets
from pathlib import Path

import pytest

from archon_search.collection_meta import CollectionMeta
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
