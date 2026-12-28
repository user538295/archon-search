"""Same-named configured folders resolve under their clash-resolved names: list, detail, PATCH, DELETE, pending
migrations, ``/status``, MCP ``update_collection`` and ``POST /route``."""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.integration.conftest import (
    ingest_file_via_path,
    make_real_app,
    mcp_initialize,
    mcp_tool_call,
)

pytestmark = pytest.mark.integration


def _clash_folders(tmp_path: Path) -> tuple[str, str]:
    """``a/docs`` and ``b/docs``, one text file each, as resolved paths."""
    folders = []
    for parent in ("a", "b"):
        folder = tmp_path / parent / "docs"
        folder.mkdir(parents=True)
        (folder / f"{parent}.txt").write_text(f"{parent} document text.\n")
        folders.append(str(folder.resolve()))
    return folders[0], folders[1]


def test_perCollectionRoutes_resolveClashNames(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S14: list, detail, PATCH, delete, ``migrations/pending``, ``update_collection`` and ``/status`` know ``a_docs``, not ``docs``."""
    folder_a, folder_b = _clash_folders(tmp_path)
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, config, api_key):
        ingest_file_via_path(client, "a_docs", folder_a + "/a.txt", api_key=api_key)
        # Set after startup, so no startup sync runs over the folders.
        config.collections = [folder_a, folder_b]
        headers = {"Authorization": f"Bearer {api_key}"}

        listed = {c["name"]: c["path"] for c in client.get("/collections/", headers=headers).json()}
        assert listed == {"a_docs": folder_a, "b_docs": folder_b}

        detail = client.get("/collections/a_docs", headers=headers)
        assert detail.status_code == 200, detail.text
        assert detail.json()["path"] == folder_a
        assert client.get("/collections/docs", headers=headers).status_code == 404

        pending = client.get("/collections/a_docs/migrations/pending", headers=headers)
        assert pending.status_code == 200, pending.text
        assert client.get("/collections/docs/migrations/pending", headers=headers).status_code == 404

        patched = client.patch("/collections/a_docs", json={"default_ttl_seconds": 3600}, headers=headers)
        assert patched.status_code == 200, patched.text
        assert patched.json()["path"] == folder_a
        assert client.patch("/collections/docs", json={"default_ttl_seconds": 3600}, headers=headers).status_code == 404

        status = client.get("/status", headers=headers).json()
        assert {c["name"]: c["path"] for c in status["collections"]} == {"a_docs": folder_a}

        session = mcp_initialize(client, api_key)
        updated = mcp_tool_call(
            client, api_key, session, "update_collection",
            {"collection_name": "a_docs", "embedding_model": config.embedding_model},
        )
        assert updated["name"] == "a_docs", updated
        unknown = mcp_tool_call(
            client, api_key, session, "update_collection",
            {"collection_name": "docs", "embedding_model": config.embedding_model},
        )
        assert unknown["code"] == "not_found", unknown

        assert client.delete("/collections/docs", headers=headers).status_code == 404
        deleted = client.delete("/collections/a_docs", headers=headers)
        assert deleted.status_code == 200, deleted.text
        assert config.collections == [folder_b]


def test_route_pinsClashResolvedName(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S33: with ``a/docs`` pinned and ``b/docs`` configured, both stored, ``POST /route`` pins ``a_docs``."""
    folder_a, folder_b = _clash_folders(tmp_path)
    with make_real_app(tmp_path, monkeypatch) as (client, config, api_key):
        ingest_file_via_path(client, "a_docs", folder_a + "/a.txt", api_key=api_key)
        ingest_file_via_path(client, "b_docs", folder_b + "/b.txt", api_key=api_key)
        config.pinned_collections = [folder_a]
        config.collections = [folder_b]

        resp = client.post("/route", json={"query": "document"}, headers={"Authorization": f"Bearer {api_key}"})

        assert resp.status_code == 200, resp.text
        assert resp.json()["pinned_names"] == ["a_docs"]
