"""Shared helpers for the integration tests that add and delete configured collections through the real app."""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search.progress import CollectionProgress
from archon_search.store import SearchStore
from tests.integration.conftest import search, wait_for_job_done

#: Deadline of a step that only waits for the server to get somewhere.
GATE_TIMEOUT_S = 30.0
_POLL_INTERVAL_S = 0.05
# macOS FSEvents delivers late and drops events written before its stream exists, and the watcher debounces for 5 s: a
# file is written again until it is indexed, at an interval above the debounce so that the timer is not reset forever.
INDEXED_DEADLINE_S = 60.0
_REWRITE_INTERVAL_S = 8.0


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


def until(condition: Callable[[], Any], what: str, timeout_s: float = GATE_TIMEOUT_S) -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < deadline, what
        time.sleep(_POLL_INTERVAL_S)


def watcher_status(client: TestClient) -> dict[str, Any]:
    response = client.get("/status")
    assert response.status_code == 200, response.text
    return response.json()["readiness"]["watcher"]


def watched(client: TestClient, *names: str) -> None:
    """Wait until exactly *names* are watched."""
    until(lambda: sorted(watcher_status(client)["watching"]) == sorted(names), f"{names} watched")


def recorded(client: TestClient, name: str) -> CollectionProgress | None:
    state = client.app.state.state_store.read()
    return None if state is None else state.collections.get(name)


def release_synced(client: TestClient, name: str) -> None:
    """Wait for the watcher sync that releasing an added folder starts: while it writes, a delete answers busy."""
    until(lambda: recorded(client, name), f"{name} indexing recorded")

    async def _syncs_done() -> None:
        # Runs on the server's loop after the step that recorded and released, so the sync's task exists.
        syncs = client.app.state.watcher_manager._active_syncs
        async with asyncio.timeout(GATE_TIMEOUT_S):
            while syncs:
                await asyncio.wait(syncs)

    client.portal.call(_syncs_done)


def texts(client: TestClient, name: str, key: str) -> set[str]:
    return {hit["text"].strip() for hit in search(client, name, "document text", api_key=key)}


def write_until(file: Path, text: str, done: Callable[[], Any], what: str) -> None:
    """Write *text* to *file*, again and again, until *done* answers true."""
    deadline = time.monotonic() + INDEXED_DEADLINE_S
    while time.monotonic() < deadline:
        file.write_text(f"{text}\n")
        rewrite_at = time.monotonic() + _REWRITE_INTERVAL_S
        while time.monotonic() < rewrite_at:
            if done():
                return
            time.sleep(_POLL_INTERVAL_S)
    pytest.fail(f"{what}: {file}, {INDEXED_DEADLINE_S}s")


def write_until_indexed(client: TestClient, key: str, name: str, file: Path, text: str) -> None:
    write_until(file, text, lambda: text in texts(client, name, key), "not indexed")


def indexed_at(client: TestClient, name: str) -> dict[str, str]:
    """``{source_path: indexed_at}`` of the documents of *name*."""
    response = client.get(f"/collections/{name}/documents")
    assert response.status_code == 200, response.text
    return {item["source_path"]: item["indexed_at"] for item in response.json()["items"]}


def stored_rows(client: Any, table_name: str) -> list[dict[str, Any]]:
    """Every row of the table of collection *table_name*; none when there is no such table."""
    store = client.app.state.search_store

    async def rows() -> list[dict[str, Any]]:
        if table_name not in await store.table_names():
            return []
        table = await store._require_connected().open_table(table_name)
        return await table.query().to_list()

    return client.portal.call(rows)


def write_documents_file(tmp_path: Path, documents: Sequence[dict[str, str]]) -> str:
    """The JSON file ``ingest --documents`` reads, holding *documents*."""
    path = tmp_path / "documents.json"
    path.write_text(json.dumps(documents), encoding="utf-8")
    return str(path)
