"""A new collection's graph data is only its own, over graph tables an earlier one left (14-ADDDEL BE-9, S21).

Real app with the graph on; only the prose extraction engine is stubbed. The leftovers are written under the name
before it has a chunk table, as a delete of an earlier release left them.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search.graph_store import graph_tables_of_collection
from archon_search.graph_types import EntityType, GraphNode
from archon_search.lance_session import list_all_table_names
from archon_search.types import JobStatus
from tests.integration._collection_helpers import (
    add_collection,
    add_done,
    make_folder,
    persisting,
)
from tests.integration.conftest import (
    ingest_file_via_path,
    install_graph_stub,
    make_real_app,
    make_real_pipeline,
    wait_for_job_done,
)

pytestmark = pytest.mark.integration

_NS = "default"
_STALE = "Stale"
# Graph data that is not the new collection's: a similar name, in another namespace.
_OTHER = ("docs2", "tenant-a")


@pytest.fixture(autouse=True)
def _graph_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    install_graph_stub(monkeypatch)


def _folder(tmp_path: Path, relative: str, text: str | None) -> str:
    folder = make_folder(tmp_path, relative)
    document = Path(folder) / "doc.txt"
    if text is None:
        document.unlink()
    else:
        document.write_text(text)
    return folder


def _graph_tables(client: TestClient, name: str) -> set[str]:
    db = client.app.state.search_store._db
    return set(graph_tables_of_collection(client.portal.call(list_all_table_names, db), name))


def _entities(client: TestClient, name: str, namespace: str = _NS) -> set[str]:
    if not _graph_tables(client, name):
        return set()
    graph = client.app.state.graph_store
    return {node.entity_name for node in client.portal.call(graph.get_all_nodes, name, namespace)}


def _leave_graph_behind(client: TestClient, *names: tuple[str, str]) -> None:
    graph = client.app.state.graph_store

    async def write() -> None:
        for collection, namespace in names:
            await graph.ensure_graph_tables(collection, namespace)
            node = GraphNode(_STALE, _STALE, EntityType.concept, "gone", collection)
            await graph.write_graph(collection, [node], [], ns=namespace)

    client.portal.call(write)


def _add_empty_folder(client: TestClient, tmp_path: Path, key: str) -> set[str]:
    assert add_done(client, _folder(tmp_path, "a/docs", None)) == "docs"
    return set()


def _add_with_failing_indexing(client: TestClient, tmp_path: Path, key: str) -> set[str]:
    async def fail(*args: Any, **kwargs: Any) -> None:
        raise OSError("indexing failed")

    client.app.state.pipeline.ingest_directory = fail
    response = add_collection(client, _folder(tmp_path, "a/docs", "Alice works here.\n"))
    assert response.status_code == 202, response.text
    job_store = client.app.state.job_store
    job_id = response.json()["job_id"]

    async def settle() -> None:
        while job_store.get(job_id).status in (JobStatus.PENDING, JobStatus.RUNNING):
            await asyncio.sleep(0.01)

    client.portal.call(asyncio.wait_for, settle(), 10.0)
    assert job_store.get(job_id).status == JobStatus.FAILED
    return set()


def _ingest(client: TestClient, tmp_path: Path, key: str) -> set[str]:
    folder = _folder(tmp_path, "a/docs", "Alice works here.\n")
    ingest_file_via_path(client, "docs", str(Path(folder) / "doc.txt"), api_key=key)
    return {"Alice"}


def _sync(client: TestClient, tmp_path: Path, key: str) -> set[str]:
    client.app.state.config.collections.append(_folder(tmp_path, "a/docs", "Alice works here.\n"))
    accepted = client.post("/sync")
    assert accepted.status_code == 202, accepted.text
    wait_for_job_done(client, accepted.json()["job_id"], what="sync")
    return {"Alice"}


def _two_first_ingests_at_once(client: TestClient, tmp_path: Path, key: str) -> set[str]:
    folder = Path(_folder(tmp_path, "a/docs", "Alice works here.\n"))
    (folder / "second.txt").write_text("Bob works here.\n")
    pipeline = client.app.state.pipeline

    async def ingest_both() -> list[Any]:
        return await asyncio.gather(
            *(
                pipeline.ingest_file(path, "docs", embedder=pipeline._global_embedder, collection_root=folder)
                for path in (folder / "doc.txt", folder / "second.txt")
            )
        )

    assert [result.status for result in client.portal.call(ingest_both)] == ["ok", "ok"]
    return {"Alice", "Bob"}


@pytest.mark.parametrize(
    "create",
    [_add_empty_folder, _add_with_failing_indexing, _ingest, _sync, _two_first_ingests_at_once],
)
def test_newCollection_graphIsOnlyItsOwn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, create: Any) -> None:
    with make_real_app(tmp_path, monkeypatch, graph_enabled=True) as (client, _cfg, key):
        persisting(client, tmp_path, key)
        _leave_graph_behind(client, ("docs", _NS), ("docs", "tenant-a"), _OTHER)

        own = create(client, tmp_path, key)

        assert _entities(client, "docs") == own
        assert _entities(client, "docs", "tenant-a") == set()
        assert _entities(client, *_OTHER) == {_STALE}


def test_newCollection_graphIsOnlyItsOwn_import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch, graph_enabled=True) as (client, _cfg, key):
        persisting(client, tmp_path, key)
        _ingest(client, tmp_path, key)
        export = client.post("/collections/docs/export", json={})
        assert export.status_code == 202, export.text
        archive = wait_for_job_done(client, export.json()["job_id"], what="export").result["archive_path"]
        deleted = client.delete("/collections/docs")
        assert deleted.status_code == 200, deleted.text
        _leave_graph_behind(client, ("docs", _NS), _OTHER)

        accepted = client.post("/collections/docs/import", json={"path": archive})
        assert accepted.status_code == 202, accepted.text
        wait_for_job_done(client, accepted.json()["job_id"], what="import")

        assert _STALE not in _entities(client, "docs")
        assert _entities(client, *_OTHER) == {_STALE}


async def test_ingest_lockBusyAtTableCreation_returnsError(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("archon_search.store.INGEST_LOCK_TIMEOUT_S", 0.05)
    document = tmp_path / "doc.txt"
    document.write_text("Some text.\n")
    store, pipeline = await make_real_pipeline(tmp_path, monkeypatch)
    try:
        async with store.locked_collection("docs"):
            result = await pipeline.ingest_file(
                document, "docs", embedder=pipeline._global_embedder, collection_root=tmp_path
            )

        assert (result.status, result.chunks_created) == ("error", 0)
    finally:
        await store.disconnect()
