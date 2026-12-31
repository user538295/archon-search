"""A delete, a sync drop and a ``force_overwrite`` import remove a collection's graph data (14-ADDDEL BE-8).

Real app with the graph on, so the ``GraphStore`` writes through its own Lance session while the drop goes through the
``SearchStore``'s. Only the prose extraction engine is stubbed.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search.graph_store import graph_tables_of_collection
from archon_search.graph_types import Community
from archon_search.jobs.maintenance_loop import MaintenanceLoop
from archon_search.lance_session import list_all_table_names
from archon_search.store import SearchStore
from tests.integration._collection_helpers import (
    add_done,
    collections_toml,
    list_entries,
    make_folder,
    name_record,
    persisting,
)
from tests.integration.conftest import (
    install_graph_stub,
    make_real_app,
    wait_for_job_done,
)

pytestmark = pytest.mark.integration

_NS = "default"
_STEP_TIMEOUT_S = 10.0


@pytest.fixture(autouse=True)
def _graph_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    install_graph_stub(monkeypatch)


def _folder(tmp_path: Path, relative: str, text: str) -> str:
    folder = make_folder(tmp_path, relative)
    (Path(folder) / "doc.txt").write_text(text)
    return folder


def _tables(client: TestClient) -> set[str]:
    db = client.app.state.search_store._db
    return set(client.portal.call(list_all_table_names, db))


def _graph_tables(client: TestClient, name: str) -> set[str]:
    return set(graph_tables_of_collection(_tables(client), name))


def _entities(client: TestClient, name: str) -> set[str]:
    graph = client.app.state.graph_store
    return {node.entity_name for node in client.portal.call(graph.get_all_nodes, name, _NS)}


def _row(client: TestClient, name: str) -> Any:
    store: SearchStore = client.app.state.search_store
    return client.portal.call(store.get_collection_meta, name, _NS)


def _assert_nothing_left(client: TestClient, tmp_path: Path, name: str) -> None:
    manifest = tmp_path / "db" / "sync_manifest.json"
    assert not manifest.exists() or name not in json.loads(manifest.read_text())
    assert name not in name_record(tmp_path).values()
    state = client.app.state.state_store.read()
    assert state is None or name not in state.collections
    assert name not in _tables(client)
    assert _graph_tables(client, name) == set()
    assert _row(client, name) is None


def _delete(client: TestClient, name: str) -> Any:
    return client.delete(f"/collections/{name}")


def _fail_second_graph_drop(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail one graph table drop, after another already went."""
    db = client.app.state.search_store._db
    real_drop = db.drop_table
    dropped: list[str] = []

    async def drop_table(table: str, *args: Any, **kwargs: Any) -> None:
        if table.startswith("_archon_graph_"):
            dropped.append(table)
            if len(dropped) == 2:
                raise OSError("disk gone")
        await real_drop(table, *args, **kwargs)

    monkeypatch.setattr(db, "drop_table", drop_table)


def test_delete_graphRemovalFails_thenRepeatFinishes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _folder(tmp_path, "a/docs", "Alice works at Google.\n")
    with make_real_app(tmp_path, monkeypatch, graph_enabled=True) as (client, cfg, key):
        persisting(client, tmp_path, key)
        assert add_done(client, folder) == "docs"
        before = _graph_tables(client, "docs")
        assert len(before) > 1
        _fail_second_graph_drop(client, monkeypatch)

        response = _delete(client, "docs")

        assert response.status_code == 500, response.text
        assert response.json()["code"] == "collection_drop_failed"
        assert cfg.collections == [folder]
        assert "docs" in _tables(client)  # the graph goes before the chunk table
        assert _row(client, "docs") is not None
        assert _graph_tables(client, "docs") < before

        response = _delete(client, "docs")

        assert response.status_code == 200, response.text
        assert cfg.collections == []
        _assert_nothing_left(client, tmp_path, "docs")


@pytest.mark.parametrize("stopped_after", ["graph", "chunk_table"])
def test_delete_repeatAfterRestartMidDelete_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stopped_after: str
) -> None:
    folder = _folder(tmp_path, "a/docs", "Alice works at Google.\n")
    with make_real_app(tmp_path, monkeypatch, graph_enabled=True) as (client, _cfg, key):
        persisting(client, tmp_path, key)
        assert add_done(client, folder) == "docs"
        store: SearchStore = client.app.state.search_store

        async def stop_mid_delete() -> None:
            async with store.locked_collection("docs"):
                await store.drop_collection_graph("docs")
                if stopped_after == "chunk_table":
                    await store.drop_collection("docs", namespace=_NS, _locked_by_caller=True)

        client.portal.call(stop_mid_delete)

    # The stopped server had already saved the config without the folder. Graph on through the TOML: graph_enabled
    # would link the model cache into tmp_path a second time.
    restarted = collections_toml() + "[graph]\nenabled = true\n"
    with make_real_app(tmp_path, monkeypatch, toml_content=restarted) as (client, _cfg, key):
        persisting(client, tmp_path, key)
        assert _row(client, "docs") is not None
        assert ("docs" in _tables(client)) is (stopped_after == "graph")

        response = _delete(client, "docs")

        assert response.status_code == 200, response.text
        _assert_nothing_left(client, tmp_path, "docs")


def test_delete_thenReAddSameServer_graphWrites(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _folder(tmp_path, "a/docs", "Alice writes the report.\n")
    with make_real_app(tmp_path, monkeypatch, graph_enabled=True) as (client, _cfg, key):
        persisting(client, tmp_path, key)
        assert add_done(client, folder) == "docs"
        assert _entities(client, "docs") == {"Alice"}  # the GraphStore's session has read the tables

        response = _delete(client, "docs")
        assert response.status_code == 200, response.text
        assert _graph_tables(client, "docs") == set()
        (Path(folder) / "doc.txt").write_text("Bob writes the report.\n")

        assert add_done(client, folder) == "docs"

        assert _entities(client, "docs") == {"Bob"}


def test_delete_withRebuildPending_removesGraphOfThatNameOnly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = ("docs", "docs2", "my_docs")
    folders = {name: _folder(tmp_path, f"a/{name}", "Alice works at Google.\n") for name in names}
    rebuilds: list[str] = []

    async def run_forever(self: MaintenanceLoop, namespace: str, collection: str) -> None:
        rebuilds.append(collection)
        await asyncio.Event().wait()

    monkeypatch.setattr(MaintenanceLoop, "_rebuild_communities_async", run_forever)
    with make_real_app(tmp_path, monkeypatch, graph_enabled=True) as (client, _cfg, key):
        persisting(client, tmp_path, key)
        for name in names:
            assert add_done(client, folders[name]) == name
        graph = client.app.state.graph_store
        loop: MaintenanceLoop = client.app.state.maintenance_loop

        async def pending_rebuild() -> asyncio.Task[None]:
            for name in names:
                community = Community(f"old-{name}", [], [], datetime.now(UTC))
                await graph.write_communities(name, [community], _NS)
            loop._spawn_rebuild_task(_NS, "docs")
            state = loop._rebuild_state[(_NS, "docs")]
            state.pending = True
            loop._communities_pending_rebuild.add((_NS, "docs"))
            await asyncio.sleep(0)  # the run starts
            return state.task

        task = client.portal.call(pending_rebuild)
        others = {name: _graph_tables(client, name) for name in names[1:]}

        response = _delete(client, "docs")

        assert response.status_code == 200, response.text
        assert task.cancelled()
        assert (_NS, "docs") not in loop._communities_pending_rebuild
        assert _graph_tables(client, "docs") == set()
        for name, tables in others.items():
            assert tables
            assert _graph_tables(client, name) == tables

        assert add_done(client, folders["docs"]) == "docs"

        assert rebuilds == ["docs"]  # no run after the stopped one
        assert client.portal.call(graph.get_community_stats, "docs", _NS)[0] == 0
        assert client.portal.call(graph.get_community_stats, "docs2", _NS)[0] == 1


def test_delete_rowlessFolder_notVisibleToOtherNamespace_keepsGraph(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Chunk rows without a meta row belong to ``default``: another namespace, admin or not, touches nothing."""
    folder = _folder(tmp_path, "a/docs", "Alice works at Google.\n")
    with make_real_app(tmp_path, monkeypatch, graph_enabled=True) as (client, cfg, key):
        persisting(client, tmp_path, key)
        assert add_done(client, folder) == "docs"
        store: SearchStore = client.app.state.search_store
        client.portal.call(store.delete_collection_meta, "docs", _NS)
        before = _graph_tables(client, "docs")
        minted = client.post("/keys", json={"namespace": "team-b", "admin": True})
        assert minted.status_code == 201, minted.text

        response = client.delete("/collections/docs", headers={"Authorization": f"Bearer {minted.json()['token']}"})

        assert response.status_code == 404, response.text
        assert before and _graph_tables(client, "docs") == before
        assert "docs" in _tables(client)
        assert cfg.collections == [folder]


def _fail_graph_removal(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail(collection: str) -> None:
        raise OSError("graph tables unavailable")

    monkeypatch.setattr(client.app.state.search_store, "drop_collection_graph", fail)


def _removal_warnings(records: Sequence[logging.LogRecord], name: str) -> list[str]:
    return [
        record.getMessage()
        for record in records
        if record.levelno == logging.WARNING and "graph data" in record.getMessage() and name in record.getMessage()
    ]


@pytest.mark.parametrize("fails", [False, True], ids=["removed", "failure_logged"])
@pytest.mark.parametrize("drop", ["sync", "overwrite"])
def test_syncDropAndOverwrite_removeGraph_failureOnlyLogged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, drop: str, fails: bool
) -> None:
    folder = _folder(tmp_path, "a/docs", "Alice works at Google.\n")
    with make_real_app(
        tmp_path, monkeypatch, graph_enabled=True, toml_content=collections_toml([folder])
    ) as (client, cfg, key):
        persisting(client, tmp_path, key)
        before = _graph_tables(client, "docs")
        assert before and list_entries(client)["docs"]["searchable"]
        if drop == "overwrite":
            export = client.post("/collections/docs/export", json={})
            assert export.status_code == 202, export.text
            archive = wait_for_job_done(client, export.json()["job_id"], what="export").result["archive_path"]
        if fails:
            _fail_graph_removal(client, monkeypatch)

        with caplog.at_level(logging.WARNING):
            if drop == "sync":
                cfg.collections = []
                accepted = client.post("/sync")
            else:
                accepted = client.post("/collections/docs/import", json={"path": archive, "force_overwrite": True})
            assert accepted.status_code == 202, accepted.text
            job = wait_for_job_done(client, accepted.json()["job_id"], what=drop)

        if drop == "sync":
            assert (job.result["removed"], job.result["errors"]) == (["docs"], [])
            assert "docs" not in _tables(client)
        else:
            assert "docs" in _tables(client)
        assert _graph_tables(client, "docs") == (before if fails else set())
        assert bool(_removal_warnings(caplog.records, "docs")) is fails
