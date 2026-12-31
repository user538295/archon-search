"""E2e tests of adding and deleting a collection over REST, MCP and CLI (14-ADDDEL)."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search.cli.collection import collection
from archon_search.config import load_config
from archon_search.services.authz import ADMIN_REQUIRED_DETAIL
from tests._cli_testclient_bridge import cli_against_app
from tests.integration._collection_helpers import (
    collections_toml,
    list_entries,
    make_folder,
    persisting,
)
from tests.integration.conftest import (
    ingest_doc,
    make_real_app,
    mcp_initialize,
    mcp_tool_call,
    search,
)

pytestmark = pytest.mark.integration

_INTERFACES = ("rest", "mcp", "cli")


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
