"""Shared helpers for the integration tests that add and delete configured collections through the real app."""
from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from archon_search.store import SearchStore
from tests.integration.conftest import wait_for_job_done


def make_folder(tmp_path: Path, relative: str, *, create: bool = True) -> str:
    folder = tmp_path / "corpora" / relative
    if create:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "doc.txt").write_text(f"{relative} document text.\n")
    return str(folder.resolve())


def collections_toml(collections: Sequence[str] = (), pinned: Sequence[str] = ()) -> str:
    return f"[collections]\ncollections = {json.dumps(list(collections))}\npinned_collections = {json.dumps(list(pinned))}\n"


def persisting(client: TestClient, tmp_path: Path, key: str) -> Path:
    """Authorise *client* and have the app persist config changes, as a server with a config file does."""
    client.headers["Authorization"] = f"Bearer {key}"
    config_path = tmp_path / "archon-search.toml"
    client.app.state.config_path = str(config_path)
    return config_path


def add_collection(client: TestClient, path: str) -> Any:
    return client.post("/collections/", json={"path": path})


def add_done(client: TestClient, path: str) -> str:
    """Add *path*, wait for its ingest job and return the collection name the job got."""
    response = add_collection(client, path)
    assert response.status_code == 202, response.text
    wait_for_job_done(client, response.json()["job_id"], what="collection add")
    return response.json()["collection"]


def list_entries(client: TestClient) -> dict[str, dict[str, Any]]:
    response = client.get("/collections/")
    assert response.status_code == 200, response.text
    return {entry["name"]: entry for entry in response.json()}


async def add_row_for_namespace(store: SearchStore, name: str, namespace: str, description: str) -> None:
    """Copy the meta row of *name* into *namespace* with its own *description*.

    Every write path refuses a second owner of a name, so this reaches into the private connection and adds the row to
    the meta table directly.
    """
    table = await store._require_connected().open_table("_archon_collection_meta")
    (row,) = [row for row in await table.query().to_list() if row["name"] == name]
    await table.add([{**row, "namespace": namespace, "description": description}])


def name_record(tmp_path: Path) -> dict[str, str]:
    return json.loads((tmp_path / "db" / "folder_names.json").read_text())
