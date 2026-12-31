"""Pending migrations, migrate and reindex-metadata follow the list's visibility rule (roadmap S13, contract C3)."""
from __future__ import annotations

import secrets
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search.collection_meta import CollectionMeta
from archon_search.sync import path_to_collection_name
from tests.integration.conftest import (
    ingest_file_via_path,
    make_real_app,
    wait_for_job_done,
)

pytestmark = pytest.mark.integration

_ZERO_COUNTS = {"processed": 0, "updated": 0, "skipped": 0, "ts_normalized": 0, "warnings": []}
_UPKEEP = (
    ("GET", "migrations/pending", None),
    ("POST", "migrate", {}),
    ("POST", "reindex-metadata", {}),
)


def _auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _upkeep(client: TestClient, name: str, key: str, method: str, route: str, body: dict[str, Any] | None) -> Any:
    return client.request(method, f"/collections/{name}/{route}", json=body, headers=_auth(key))


def _ingest(client: TestClient, tmp_path: Path, name: str, key: str) -> None:
    """A collection from a single-file ingest: a record and chunks, no config entry."""
    doc = tmp_path / f"{name}.txt"
    doc.write_text(f"The {name} collection holds one short note.", encoding="utf-8")
    ingest_file_via_path(client, name, str(doc), api_key=key)


def _reindex_metadata_result(client: TestClient, name: str, key: str) -> dict[str, Any]:
    response = _upkeep(client, name, key, "POST", "reindex-metadata", {})
    assert response.status_code == 202, response.text
    return wait_for_job_done(client, response.json()["job_id"], what="metadata reindex").result


def test_upkeep_visibleCollections(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A configured folder with nothing indexed has nothing to do; a collection absent from the config is worked on.
    Neither gets a record written for it."""
    folder = tmp_path / "empty_folder"
    folder.mkdir()
    configured = path_to_collection_name(str(folder))

    with make_real_app(tmp_path, monkeypatch) as (client, cfg, key):
        _ingest(client, tmp_path, "loose", key)
        cfg.collections = [str(folder)]  # after boot: no sync, so no record and no chunk table
        store = client.app.state.search_store
        rows_before = client.portal.call(store.get_all_collections_meta)
        assert [row.name for row in rows_before] == ["loose"]

        for name, schema_version in ((configured, 0), ("loose", rows_before[0].schema_version)):
            pending = _upkeep(client, name, key, "GET", "migrations/pending", None)
            assert pending.status_code == 200, pending.text
            assert (pending.json()["collection"], pending.json()["schema_version"]) == (name, schema_version)
            dry_run = _upkeep(client, name, key, "POST", "migrate", {"dry_run": True})
            assert (dry_run.status_code, dry_run.json()) == (200, pending.json()), dry_run.text
        assert _upkeep(client, configured, key, "GET", "migrations/pending", None).json()["pending"] == []
        migrated = _upkeep(client, configured, key, "POST", "migrate", {})
        assert (migrated.status_code, migrated.json()) == (200, {"migrations_applied": []})
        assert _upkeep(client, "loose", key, "POST", "migrate", {}).status_code == 200

        assert _reindex_metadata_result(client, configured, key) == _ZERO_COUNTS
        assert _reindex_metadata_result(client, "loose", key)["processed"] >= 1

        assert [row.name for row in client.portal.call(store.get_all_collections_meta)] == ["loose"]


def test_upkeep_foreignOrUnknownName_404(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another namespace's collection, an unknown name and an unstorable one answer "not found", the admin key too."""
    other_key = secrets.token_hex(32)
    folder = tmp_path / "default_folder"
    folder.mkdir()

    with make_real_app(tmp_path, monkeypatch, namespaces={other_key: "ns-a"}) as (client, cfg, admin_key):
        _ingest(client, tmp_path, "mine", admin_key)
        _ingest(client, tmp_path, "theirs", other_key)
        cfg.collections = [str(folder)]
        jobs_before = {job.job_id for job in client.app.state.job_store.list()}

        hidden = [
            ("theirs", admin_key),
            ("mine", other_key),
            (path_to_collection_name(str(folder)), other_key),
            ("nosuch", admin_key),
            ("_unstorable", admin_key),
            ("n" * 65, admin_key),
        ]
        for name, key in hidden:
            for method, route, body in _UPKEEP:
                response = _upkeep(client, name, key, method, route, body)
                assert (response.status_code, response.json()) == (
                    404,
                    {"detail": f"Collection {name!r} not found"},
                ), f"{method} {route} on {name}"

        assert {job.job_id for job in client.app.state.job_store.list()} == jobs_before


def test_reindex_missingChunkTable_returnsZeroCounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A collection with a record and no chunk table: the metadata reindex job ends DONE, not FAILED."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, key):
        store = client.app.state.search_store
        client.portal.call(store.update_collection_meta, CollectionMeta(name="untabled", namespace="default"))

        assert _reindex_metadata_result(client, "untabled", key) == _ZERO_COUNTS
        assert not store.lock_for("untabled").locked()
