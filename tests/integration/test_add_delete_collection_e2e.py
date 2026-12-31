"""E2e tests of adding and deleting a collection over REST, MCP and CLI (14-ADDDEL)."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest
from fastapi.testclient import TestClient

from archon_search.cli.collection import collection
from archon_search.config import load_config
from archon_search.graph_store import graph_tables_of_collection
from archon_search.lance_session import list_all_table_names
from archon_search.server import app as app_module
from archon_search.services.authz import ADMIN_REQUIRED_DETAIL
from archon_search.watcher import _DebounceHandler
from tests._cli_testclient_bridge import cli_against_app
from tests.integration._collection_helpers import (
    GATE_TIMEOUT_S,
    INDEXED_DEADLINE_S,
    add_collection,
    add_done,
    collections_toml,
    indexed_at,
    list_entries,
    make_folder,
    name_record,
    persisting,
    release_synced,
    texts,
    until,
    watched,
    write_until,
    write_until_indexed,
)
from tests.integration.conftest import (
    ingest_doc,
    install_graph_stub,
    make_real_app,
    mcp_initialize,
    mcp_tool_call,
    search,
    wait_for_job_done,
)

pytestmark = pytest.mark.integration

_INTERFACES = ("rest", "mcp", "cli")
_WATCH_ON = "watch = true\n"
_DEBOUNCE_S = 5.0


def _auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _documents(client: TestClient, name: str, key: str) -> Any:
    return client.get(f"/collections/{name}/documents", headers=_auth(key))


def _config_folders(client: TestClient, config_path: Path) -> tuple[list[str], list[str], list[str], list[str]]:
    """The two folder lists of the running server, then the two of its config file."""
    live, saved = client.app.state.config, load_config(config_path)
    return (
        list(live.collections),
        list(live.pinned_collections),
        list(saved.collections),
        list(saved.pinned_collections),
    )


def test_e2e_delete_onAllThree_removesEveryKind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # One collection of each kind of S13 for each interface, so every delete runs against the others still there.
    listed = {i: make_folder(tmp_path, f"{i}_listed") for i in _INTERFACES}
    both = {i: make_folder(tmp_path, f"{i}_both") for i in _INTERFACES}
    empty = {i: make_folder(tmp_path, f"{i}_empty", create=False) for i in _INTERFACES}
    own = {i: tmp_path / f"{i}_own.txt" for i in _INTERFACES}
    for interface, file in own.items():
        file.write_text(f"{interface} own document text.\n")
    toml = collections_toml([*listed.values(), *both.values(), *empty.values()], list(both.values()))

    with make_real_app(tmp_path, monkeypatch, toml_content=toml, mcp_enabled=True) as (client, _, admin):
        config_path = persisting(client, tmp_path, admin)
        user = client.portal.call(client.app.state.key_store.create, "default", None, None).token
        for interface, file in own.items():
            ingest_doc(client, f"{interface}_own", file.read_text(), str(file), api_key=user)
        sessions = {key: mcp_initialize(client, key) for key in (admin, user)}
        files = [Path(folders[i], "doc.txt") for folders in (listed, both) for i in _INTERFACES] + list(own.values())
        contents = [file.read_text() for file in files]
        remaining = {f"{i}_{kind}" for i in _INTERFACES for kind in ("listed", "both", "empty", "own")}
        assert set(list_entries(client)) == remaining

        with cli_against_app(client, admin, monkeypatch) as cli:

            def over_rest(name: str, key: str) -> None:
                response = client.delete(f"/collections/{name}", headers=_auth(key))
                assert response.status_code == 200, response.text
                assert response.json() == {"name": name, "deleted": True}

            def over_mcp(name: str, key: str) -> None:
                answer = mcp_tool_call(client, key, sessions[key], "delete_collection", {"collection": name})
                assert answer == {"name": name, "deleted": True}

            def over_cli(name: str, key: str) -> None:
                result = cli.invoke(collection, ["remove", name], token=key)
                assert result.exit_code == 0, result.output
                assert f"Removed collection '{name}'." in result.stdout

            deletes: dict[str, Callable[[str, str], None]] = {"rest": over_rest, "mcp": over_mcp, "cli": over_cli}
            for interface, delete in deletes.items():
                for kind, folder, key in (
                    ("listed", listed[interface], admin),
                    ("both", both[interface], admin),
                    ("empty", empty[interface], admin),
                    ("own", None, user),
                ):
                    name = f"{interface}_{kind}"
                    indexed = kind != "empty"

                    # Present before the delete, on every surface the delete must clear.
                    assert client.get(f"/collections/{name}").status_code == 200, name
                    documents = _documents(client, name, admin)
                    assert documents.status_code == 200, documents.text
                    assert bool(documents.json()["items"]) is indexed, name
                    if indexed:
                        assert search(client, name, "document text", api_key=admin), name
                    in_lists = (folder in listed_in for listed_in in _config_folders(client, config_path))
                    expected = [kind in ("listed", "both", "empty"), kind == "both"] * 2
                    assert list(in_lists) == expected, name

                    delete(name, key)

                    remaining.remove(name)
                    assert set(list_entries(client)) == remaining, name
                    assert client.get(f"/collections/{name}").status_code == 404, name
                    assert _documents(client, name, admin).status_code == 404, name
                    found = client.post("/search", json={"collection": name, "query": "document text"})
                    assert (found.status_code, found.json()) == (404, {"detail": "collection not found"}), found.text
                    assert not any(folder in listed_in for listed_in in _config_folders(client, config_path)), name

        assert _config_folders(client, config_path) == ([], [], [], [])
        assert [file.read_text() for file in files] == contents


def test_e2e_nonAdminDeleteOfListedFolder_refusedOnAllThree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    listed = make_folder(tmp_path, "listed")
    empty = make_folder(tmp_path, "empty", create=False)
    taken = make_folder(tmp_path, "taken", create=False)
    team = "a" * 64
    namespaces = {team: "team"}
    # The other namespace's own collection exists before its name is a listed folder's.
    with make_real_app(tmp_path, monkeypatch, namespaces=namespaces) as (client, _, _admin):
        ingest_doc(client, "taken", "team document text", str(tmp_path / "team.txt"), api_key=team)

    with make_real_app(
        tmp_path,
        monkeypatch,
        toml_content=collections_toml([listed, empty, taken]),
        namespaces=namespaces,
        mcp_enabled=True,
    ) as (client, _, admin):
        config_path = persisting(client, tmp_path, admin)
        user = client.portal.call(client.app.state.key_store.create, "default", None, None).token
        sessions = {key: mcp_initialize(client, key) for key in (user, team)}
        cases = (("listed", user, 1), ("empty", user, 0), ("taken", team, 1))

        def state() -> dict[str, Any]:
            seen: dict[str, Any] = {"config": _config_folders(client, config_path), "file": config_path.read_bytes()}
            for name, key, _ in cases:
                listing = client.get("/collections/", headers=_auth(key))
                documents = _documents(client, name, key)
                assert (listing.status_code, documents.status_code) == (200, 200), (listing.text, documents.text)
                seen[name] = (
                    name in {entry["name"] for entry in listing.json()},
                    [item["doc_id"] for item in documents.json()["items"]],
                )
            return seen

        before = state()
        assert before["config"] == ([listed, empty, taken], [], [listed, empty, taken], [])
        assert [(before[name][0], len(before[name][1])) for name, _, _ in cases] == [(True, n) for _, _, n in cases]

        with cli_against_app(client, admin, monkeypatch) as cli:
            for name, key, indexed in cases:
                response = client.delete(f"/collections/{name}", headers=_auth(key))
                assert (response.status_code, response.json()) == (403, {"detail": ADMIN_REQUIRED_DETAIL}), name

                answer = mcp_tool_call(client, key, sessions[key], "delete_collection", {"collection": name})
                assert answer == {"error": ADMIN_REQUIRED_DETAIL, "code": "forbidden"}, name

                result = cli.invoke(collection, ["remove", name], token=key)
                assert (result.exit_code, result.stdout) == (1, ""), (name, result.output)
                assert result.stderr == f"Error: {ADMIN_REQUIRED_DETAIL}\n", name

                if indexed:
                    assert search(client, name, "document text", api_key=key), name

        assert state() == before
        assert Path(listed, "doc.txt").exists()


@pytest.mark.parametrize("graph_on_after_restart", [True, False], ids=["graph-on", "graph-off"])
def test_e2e_leftoverGraph_goneWhenFolderAddedAgain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, graph_on_after_restart: bool
) -> None:
    install_graph_stub(monkeypatch)
    folder = make_folder(tmp_path, "docs")
    document = Path(folder, "doc.txt")
    legacy = "_archon_graph_docs_nodes"  # a table of the releases without namespaces

    def graph_tables(client: TestClient) -> set[str]:
        db = client.app.state.search_store._db
        return set(graph_tables_of_collection(client.portal.call(list_all_table_names, db), "docs"))

    def entities(client: TestClient) -> set[str]:
        nodes = client.portal.call(client.app.state.graph_store.get_all_nodes, "docs", "default")
        return {node.entity_name for node in nodes}

    # The data directory as an earlier release's delete left it: the chunk table and the row are gone, the graph is not.
    with make_real_app(tmp_path, monkeypatch, graph_enabled=True) as (client, _, _key):
        ingest_doc(client, "docs", "Bob works at Google.", str(document), api_key=_key)
        assert entities(client) == {"Bob", "Google"}
        store = client.app.state.search_store
        client.portal.call(lambda: store._db.create_table(legacy, schema=pa.schema([pa.field("node_id", pa.string())])))
        client.portal.call(lambda: store.drop_collection("docs", namespace="default"))
        client.portal.call(store.delete_collection_meta, "docs", "default")
        leftover = graph_tables(client)
        assert legacy in leftover and len(leftover) > 1

    document.write_text("Alice works here.\n")
    with make_real_app(tmp_path, monkeypatch, graph_enabled=graph_on_after_restart) as (client, _, admin):
        persisting(client, tmp_path, admin)
        assert graph_tables(client) == leftover  # startup leaves them: there is no migration step

        assert add_done(client, folder) == "docs"

        if graph_on_after_restart:
            assert entities(client) == {"Alice"}
            assert legacy not in graph_tables(client)
        else:
            assert graph_tables(client) == set()
        assert [result["text"].strip() for result in search(client, "docs", "works", api_key=admin)] == [
            "Alice works here."
        ]


def test_e2e_add_onAllThree_withAndWithoutModel_searchable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases = [(interface, model) for interface in _INTERFACES for model in (None, "BAAI/bge-base-en-v1.5")]
    names = [f"{interface}_{'chosen' if model else 'default'}" for interface, model in cases]
    folders = [make_folder(tmp_path, name) for name in names]

    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, config, env_key):
        config_path = persisting(client, tmp_path, env_key)
        # A key outside ``default``, so that the namespace of the collection is the key's and not a fallback.
        create_key = client.app.state.key_store.create
        admin = client.portal.call(lambda: create_key("tenant", None, None, admin=True)).token
        session = mcp_initialize(client, admin)
        assert list_entries(client) == {}

        with cli_against_app(client, admin, monkeypatch) as cli:

            def over_rest(arguments: dict[str, str]) -> Any:
                response = client.post("/collections/", json=arguments, headers=_auth(admin))
                assert response.status_code == 202, response.text
                return response.json()

            def over_mcp(arguments: dict[str, str]) -> Any:
                return mcp_tool_call(client, admin, session, "add_collection", arguments)

            def over_cli(arguments: dict[str, str]) -> Any:
                model = arguments.get("embedding_model")
                options = ["--model", model] if model else []
                result = cli.invoke(collection, ["add", arguments["path"], "--json", *options])
                assert result.exit_code == 0, result.output
                return json.loads(result.stdout)

            adds = {"rest": over_rest, "mcp": over_mcp, "cli": over_cli}
            for (interface, model), name, folder in zip(cases, names, folders, strict=True):
                ticket = adds[interface]({"path": folder, **({"embedding_model": model} if model else {})})

                assert (ticket["collection"], ticket["namespace"]) == (name, "tenant"), ticket
                assert ticket["status"] in ("PENDING", "RUNNING"), ticket
                wait_for_job_done(client, ticket["job_id"], what=f"{name} add")

                listing = client.get("/collections/", headers=_auth(admin))
                assert listing.status_code == 200, listing.text
                entry = {item["name"]: item for item in listing.json()}[name]
                assert (entry["namespace"], entry["active_embedding_model"], entry["searchable"]) == (
                    "tenant",
                    model or config.embedding_model,
                    True,
                ), entry
                hits = search(client, name, "document text", api_key=admin)
                assert [hit["text"].strip() for hit in hits] == [f"{name} document text."], name

        assert _config_folders(client, config_path) == (folders, [], folders, [])


def test_e2e_nonAdminAdd_refusedOnAllThree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    present = make_folder(tmp_path, "present")
    fresh = make_folder(tmp_path, "fresh")

    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _, admin):
        config_path = persisting(client, tmp_path, admin)
        user = client.portal.call(client.app.state.key_store.create, "default", None, None).token
        session = mcp_initialize(client, user)
        # One added collection, so that every part of the state below holds something that could change.
        add_done(client, present)

        def state() -> tuple[Any, ...]:
            return (
                _config_folders(client, config_path),
                config_path.read_bytes(),
                name_record(tmp_path),
                list_entries(client).keys(),
                [job.job_id for job in client.app.state.job_store.list()],
            )

        before = state()
        assert before[0] == ([present], [], [present], [])
        assert all(before)

        with cli_against_app(client, admin, monkeypatch) as cli:
            response = client.post("/collections/", json={"path": fresh}, headers=_auth(user))
            assert (response.status_code, response.json()) == (403, {"detail": ADMIN_REQUIRED_DETAIL})
            assert state() == before

            answer = mcp_tool_call(client, user, session, "add_collection", {"path": fresh})
            assert answer == {"error": ADMIN_REQUIRED_DETAIL, "code": "forbidden"}
            assert state() == before

            result = cli.invoke(collection, ["add", fresh], token=user)
            assert (result.exit_code, result.stdout) == (1, ""), result.output
            assert result.stderr == f"Error: {ADMIN_REQUIRED_DETAIL}\n"
            assert state() == before

        # The same folder is accepted from an admin key, so only the key was refused above.
        add_done(client, fresh)
        assert set(list_entries(client)) == {"present", "fresh"}


@pytest.mark.parametrize("started_with", [("seed",), ()], ids=["with-folders", "without-folders"])
def test_e2e_addedFolder_followsAddChangeRemove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, started_with: tuple[str, ...]
) -> None:
    toml = collections_toml([make_folder(tmp_path, name) for name in started_with]) + _WATCH_ON
    folder = make_folder(tmp_path, "docs")
    untouched = str(Path(folder, "doc.txt"))
    followed = Path(folder, "followed.txt")

    with make_real_app(tmp_path, monkeypatch, toml_content=toml) as (client, _, key):
        persisting(client, tmp_path, key)
        watched(client, *started_with)

        assert add_done(client, folder) == "docs"
        watched(client, *started_with, "docs")
        # Changes are held until here: from now on only file events bring them into the index.
        release_synced(client, "docs")
        first = indexed_at(client, "docs")
        assert list(first) == [untouched]

        write_until_indexed(client, key, "docs", followed, "added document text.")
        assert texts(client, "docs", key) == {"docs document text.", "added document text."}
        added = indexed_at(client, "docs")
        assert set(added) == {untouched, str(followed)}
        assert added[untouched] == first[untouched]

        write_until_indexed(client, key, "docs", followed, "changed document text.")
        assert texts(client, "docs", key) == {"docs document text.", "changed document text."}
        changed = indexed_at(client, "docs")
        assert changed[untouched] == first[untouched]
        assert changed[str(followed)] > added[str(followed)]

        followed.unlink()
        until(lambda: indexed_at(client, "docs") == first, "removed file left the index", INDEXED_DEADLINE_S)
        assert texts(client, "docs", key) == {"docs document text."}


def test_e2e_changesDuringFirstIndexing_endUpInIndex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = make_folder(tmp_path, "docs")
    untouched, edited, removed, added = (Path(folder, f"{n}.txt") for n in ("doc", "edited", "removed", "added"))
    edited.write_text("original document text.\n")
    removed.write_text("removed document text.\n")

    syncs: list[str] = []  # watcher syncs, recorded before they wait for the collection lock
    real_sync = app_module._sync_watched_collection

    async def _recording_sync(app: Any, col_name: str, source_path: str) -> None:
        syncs.append(col_name)
        await real_sync(app, col_name, source_path)

    events: set[str] = set()  # names of the files the observer reported, held changes included
    real_on_any_event = _DebounceHandler.on_any_event

    def _recording_event(handler: _DebounceHandler, event: Any) -> None:
        real_on_any_event(handler, event)
        events.add(Path(event.src_path).name)

    monkeypatch.setattr(app_module, "_sync_watched_collection", _recording_sync)
    monkeypatch.setattr(_DebounceHandler, "on_any_event", _recording_event)

    with make_real_app(tmp_path, monkeypatch, toml_content=collections_toml() + _WATCH_ON) as (client, _, key):
        persisting(client, tmp_path, key)
        ingested, gate = threading.Event(), threading.Event()
        real_ingest = client.app.state.pipeline.ingest_directory

        async def _gated(*args: Any, **kwargs: Any) -> Any:
            results = await real_ingest(*args, **kwargs)
            # Every file has been read: what changes from here on reaches the index only through the watcher.
            ingested.set()
            await asyncio.to_thread(gate.wait, INDEXED_DEADLINE_S + GATE_TIMEOUT_S)
            return results

        monkeypatch.setattr(client.app.state.pipeline, "ingest_directory", _gated)
        try:
            response = add_collection(client, folder)
            assert response.status_code == 202, response.text
            assert ingested.wait(GATE_TIMEOUT_S)
            watched(client, "docs")
            first = indexed_at(client, "docs")
            assert set(first) == {str(untouched), str(edited), str(removed)}

            # Written again until reported, so that the changes below are made with the event stream established.
            write_until(added, "added document text.", lambda: added.name in events, "no event of the added file")
            events.clear()  # the files written before the add may have been reported too
            edited.write_text("edited document text.\n")
            removed.unlink()
            until(lambda: {edited.name, removed.name} <= events, "changes reported", INDEXED_DEADLINE_S)
            # A change that was not held would have started its sync by now.
            time.sleep(_DEBOUNCE_S + 1.0)
            assert syncs == []
        finally:
            gate.set()
        wait_for_job_done(client, response.json()["job_id"], what="collection add")

        expected = {"docs document text.", "edited document text.", "added document text."}
        until(lambda: texts(client, "docs", key) == expected, "index matches the folder")
        release_synced(client, "docs")
        assert syncs  # the recording does see a watcher sync: the release started one
        final = indexed_at(client, "docs")
        assert set(final) == {str(untouched), str(edited), str(added)}
        assert final[str(untouched)] == first[str(untouched)]
