"""End to end: the detail of one collection (S9), through the interfaces of a real app."""
from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search.cli.collection import collection
from archon_search.progress import CollectionProgress, IndexingStatus
from tests._cli_testclient_bridge import CliBridge, cli_against_app
from tests.integration.conftest import (
    ingest_doc,
    make_real_app,
    mcp_headers,
    wait_for_job_done,
)
from tests.integration.test_collections_rest_list import (
    _ENTRY_FIELDS,
    _OTHER_KEY,
    _auth,
    _by_name,
    _folder,
    _store_row,
)
from tests.integration.test_mcp_roundtrip_t2 import (
    _extract_tool_text,
    _mcp_call_tool,
    _mcp_initialize,
)

pytestmark = pytest.mark.integration

_REJECTED_KEY = "0" * 64
_EXPIRY_WAIT_SECONDS = 30.0
_EXPIRY_POLL_SECONDS = 0.2
_DETAIL_FIELDS = _ENTRY_FIELDS | {
    "reindex_job_id",
    "centroid_present",
    "acl_protected_count",
    "acl_open_count",
    "default_ttl_seconds",
    "schema_version",
}


def _rows(stdout: str) -> dict[str, str]:
    """The ``key: value`` rows of ``collection info``, one per line."""
    lines = stdout.splitlines()
    rows = dict(line.split(": ", 1) for line in lines)
    assert len(rows) == len(lines), stdout
    return rows


def test_e2e_infoTextRowsPerKind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stored = _folder(tmp_path, "stored")
    wrong = str((tmp_path / "corpora" / "no-such-folder").resolve())
    with make_real_app(
        tmp_path, monkeypatch, toml_content=f'[collections]\ncollections = ["{stored}", "{wrong}"]\n'
    ) as (client, _config, key):
        ingest_doc(client, "direct", "Some document text about retrieval.", "/virtual/direct.txt", api_key=key)
        described = client.put(
            "/collections/stored/description", json={"description": "Notes about retrieval."}, headers=_auth(key)
        )
        assert described.status_code == 200, described.text
        with cli_against_app(client, key, monkeypatch) as cli:
            shown = {name: cli.invoke(collection, ["info", name]) for name in ("stored", "direct", "no_such_folder")}

    rows: dict[str, dict[str, str]] = {}
    for name, result in shown.items():
        assert (result.exit_code, result.stderr) == (0, ""), f"{name}: {result.output}"
        rows[name] = _rows(result.stdout)

    expected = {
        "stored": {"status": "done", "searchable": "True", "path": stored},
        "direct": {"status": "indexed", "searchable": "True"},
        "no_such_folder": {"status": "not_yet_indexed", "searchable": "False", "path": wrong},
    }
    for name, values in expected.items():
        assert {field: rows[name].get(field) for field in values} == values, name
        # No sidecar: every chunk is open, and an unsearchable collection has none.
        assert rows[name]["acl_protected_count"] == "0", name
        assert rows[name]["acl_open_count"] == rows[name]["chunk_count"], name
    assert rows["no_such_folder"]["chunk_count"] == "0"
    assert int(rows["stored"]["chunk_count"]) >= 1
    assert "path" not in rows["direct"]
    assert rows["stored"]["last_described"].endswith("+00:00")
    assert "last_described" not in rows["direct"]
    assert "last_described" not in rows["no_such_folder"]


@pytest.mark.parametrize("mode", [[], ["--json"]], ids=["text", "json"])
def test_e2e_infoRejectedKey_exit1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: list[str]) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        ingest_doc(client, "mine", "Some text about retrieval.", "/virtual/mine.txt", api_key=key)
        with cli_against_app(client, key, monkeypatch) as cli:
            shown = cli.invoke(collection, ["info", "mine", *mode], token=_REJECTED_KEY)

    assert (shown.exit_code, shown.stdout) == (1, ""), shown.output
    (line,) = shown.stderr.splitlines()
    assert line.startswith("Error: ")
    assert "API key" in line


def _detail_everywhere(client: TestClient, cli: CliBridge, key: str, session: str, name: str) -> dict[str, Any]:
    """The detail of *name*, after checking that REST, MCP and ``collection info --json`` answer it identically."""
    response = client.get(f"/collections/{name}", headers=_auth(key))
    assert response.status_code == 200, f"{name}: {response.text}"
    rest = response.json()
    assert set(rest) == _DETAIL_FIELDS, name
    assert _extract_tool_text(_mcp_call_tool(client, key, session, "get_collection_meta", {"name": name}), name) == rest
    printed = cli.invoke(collection, ["info", name, "--json"], token=key)
    assert (printed.exit_code, printed.stderr) == (0, ""), f"{name}: {printed.output}"
    assert json.loads(printed.stdout) == rest, name
    return rest


def _assert_not_found_everywhere(client: TestClient, cli: CliBridge, key: str, session: str, name: str) -> None:
    response = client.get(f"/collections/{name}", headers=_auth(key))
    assert response.status_code == 404, f"{name}: {response.text}"
    tool = _extract_tool_text(_mcp_call_tool(client, key, session, "get_collection_meta", {"name": name}), name)
    assert tool == {"error": f"Collection '{name}' not found", "code": "not_found"}
    printed = cli.invoke(collection, ["info", name, "--json"], token=key)
    assert (printed.exit_code, printed.stdout) == (1, ""), printed.output
    assert printed.stderr == f"Collection '{name}' not found.\n"


def test_e2e_detailEqualOnAllThreeInterfaces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    synced, added, plain = (_folder(tmp_path, name) for name in ("synced", "added", "plain"))
    with make_real_app(
        tmp_path, monkeypatch, mcp_enabled=True, toml_content=f'[collections]\ncollections = ["{synced}"]\n'
    ) as (client, config, key):
        posted = client.post("/collections/", json={"path": added}, headers=_auth(key))
        assert posted.status_code == 202, posted.text
        wait_for_job_done(client, posted.json()["job_id"], what="the first ingest of the added collection")
        ingest_doc(client, "direct", "Some text about retrieval.", "/virtual/direct.txt", api_key=key)
        _store_row(
            client,
            "broken",
            description="Stale notes.",
            description_status="failed",
            last_described=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        )
        client.app.state.state_store.update_collection("broken", CollectionProgress(status=IndexingStatus.FAILED))
        config.collections = [synced, added, plain]
        session = _mcp_initialize(client, key)

        entries = _by_name(client, key)
        assert set(entries) == {"added", "broken", "direct", "plain", "synced"}
        with cli_against_app(client, key, monkeypatch) as cli:
            details = {name: _detail_everywhere(client, cli, key, session, name) for name in entries}

    for name, entry in entries.items():
        assert {field: details[name][field] for field in _ENTRY_FIELDS} == entry, name
    assert (details["synced"]["path"], details["synced"]["status"]) == (synced, "done")
    assert (details["added"]["path"], details["added"]["searchable"]) == (added, True)
    assert (details["direct"]["path"], details["direct"]["doc_count"]) == ("", 1)
    assert details["direct"]["acl_open_count"] == details["direct"]["chunk_count"] >= 1
    assert (details["plain"]["searchable"], details["plain"]["schema_version"]) == (False, 0)
    assert (details["broken"]["status"], details["broken"]["description_status"]) == ("failed", "failed")


def test_e2e_neverSyncedAndForeignNamespace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fresh = _folder(tmp_path, "fresh")
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, namespaces={_OTHER_KEY: "team"}) as (client, config, key):
        config.collections = [fresh]
        ingest_doc(client, "mine", "Some text about retrieval.", "/virtual/mine.txt", api_key=key)
        _store_row(client, "shared", description="default row")
        store = client.app.state.search_store

        async def add_team_row() -> None:
            # Every write path refuses a second owner of a name, so the other namespace's row goes into the table.
            table = await store._require_connected().open_table("_archon_collection_meta")
            (row,) = [row for row in await table.query().to_list() if row["name"] == "shared"]
            await table.add([{**row, "namespace": "team", "description": "team row"}])

        client.portal.call(add_team_row)
        session, team_session = _mcp_initialize(client, key), _mcp_initialize(client, _OTHER_KEY)
        with cli_against_app(client, key, monkeypatch) as cli:
            never_synced = _detail_everywhere(client, cli, key, session, "fresh")
            own = _detail_everywhere(client, cli, key, session, "shared")
            team = _detail_everywhere(client, cli, _OTHER_KEY, team_session, "shared")
            for name in ("fresh", "mine"):
                _assert_not_found_everywhere(client, cli, _OTHER_KEY, team_session, name)

    expected = {
        "path": fresh,
        "namespace": "default",
        "searchable": False,
        "status": "not_yet_indexed",
        "description": "",
        "doc_count": 0,
        "chunk_count": 0,
        "acl_protected_count": 0,
        "acl_open_count": 0,
    }
    assert {field: never_synced[field] for field in expected} == expected
    assert (own["namespace"], own["description"]) == ("default", "default row")
    assert (team["namespace"], team["description"]) == ("team", "team row")


def test_e2e_detailLiveCounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, maintenance_enabled=True) as (client, _config, key):
        for stem in ("kept", "removed"):
            ingest_doc(client, "live", f"The {stem} document about retrieval.", f"/virtual/{stem}.txt", api_key=key)
        short_lived = client.post(
            "/ingest",
            json={
                "collection": "live",
                "documents": [{"text": "A short lived document.", "source_path": "/virtual/short.txt"}],
                "chunk_ttl_seconds": 1,
            },
            headers=_auth(key),
        )
        assert short_lived.status_code == 202, short_lived.text
        wait_for_job_done(client, short_lived.json()["job_id"], what="the ingest of the expiring document")
        session = _mcp_initialize(client, key)
        with cli_against_app(client, key, monkeypatch) as cli:

            def counts() -> tuple[int, int, int]:
                detail = _detail_everywhere(client, cli, key, session, "live")
                return detail["doc_count"], detail["chunk_count"], detail["acl_open_count"]

            assert counts() == (3, 3, 3)

            documents = client.get("/collections/live/documents", headers=_auth(key)).json()["items"]
            (removed,) = [doc["doc_id"] for doc in documents if doc["source_path"].endswith("removed.txt")]
            deleted = _mcp_call_tool(
                client, key, session, "delete_document", {"doc_id": removed, "collection": "live"}
            )["result"]
            assert deleted["structuredContent"] == {"deleted": 1}, deleted
            assert counts() == (2, 2, 2)

            # The maintenance pass prunes the chunk once its one second has passed; a pass before that is a no-op.
            deadline = time.monotonic() + _EXPIRY_WAIT_SECONDS
            while _by_name(client, key)["live"]["doc_count"] != 1:
                assert time.monotonic() < deadline, "the expired document was never pruned"
                assert client.post("/maintenance/trigger", headers=_auth(key)).status_code == 202
                time.sleep(_EXPIRY_POLL_SECONDS)
            assert counts() == (1, 1, 1)


def _edit_then_get(client: TestClient, key: str, session: str, tool: str, **arguments: str) -> dict[str, Any]:
    """The answer of one MCP edit, after checking that the following REST ``GET`` answers the same."""
    name = arguments["collection_name"]
    answer = _extract_tool_text(_mcp_call_tool(client, key, session, tool, arguments), tool)
    response = client.get(f"/collections/{name}", headers=_auth(key))
    assert response.status_code == 200, f"{tool}: {response.text}"
    assert answer == response.json(), tool
    return answer


def _add_collection(client: TestClient, key: str, folder: str) -> None:
    posted = client.post("/collections/", json={"path": folder}, headers=_auth(key))
    assert posted.status_code == 202, posted.text
    wait_for_job_done(client, posted.json()["job_id"], what="the first ingest of the added collection")


def test_e2e_updateAnswerEqualsGet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _folder(tmp_path, "added")
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _config, key):
        _add_collection(client, key, folder)
        session = _mcp_initialize(client, key)
        original = client.get("/collections/added", headers=_auth(key)).json()["active_embedding_model"]
        # Same dimension as the default model, so the stored vectors allow the switch.
        other = "sentence-transformers/all-MiniLM-L6-v2"
        assert original != other

        def update(model: str) -> tuple[str, str | None, bool]:
            answer = _edit_then_get(
                client, key, session, "update_collection", collection_name="added", embedding_model=model
            )
            return answer["active_embedding_model"], answer["pending_embedding_model"], answer["needs_reindex"]

        assert update(other) == (original, other, True)
        assert update(original) == (original, None, False)


def test_e2e_setThenClearDescription(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _folder(tmp_path, "added")
    text = "Hand written note about the added documents."
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _config, key):
        _add_collection(client, key, folder)
        session = _mcp_initialize(client, key)

        described = _edit_then_get(
            client, key, session, "set_collection_description", collection_name="added", description=text
        )
        assert (described["description"], described["description_source"], described["description_status"]) == (
            text,
            "manual",
            "ok",
        )

        cleared = _edit_then_get(client, key, session, "clear_collection_description", collection_name="added")
        assert (cleared["description"], cleared["description_source"], cleared["description_status"]) == (
            "",
            None,
            None,
        )


def test_e2e_toolSurfaceAfterUpgrade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The stubbed embeddings are zero vectors, so only a zero confidence threshold routes anything.
    toml = "[routing]\nrouting_confidence_threshold = 0.0\n"
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, toml_content=toml) as (client, _config, key):
        ingest_doc(client, "mine", "Some text about retrieval.", "/virtual/mine.txt", api_key=key)
        session = _mcp_initialize(client, key)
        listed = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers=mcp_headers(key, session),
        )
        data = [line[5:] for line in listed.text.split("\n") if line.startswith("data:")]
        tools = {tool["name"]: tool.get("description", "") for tool in json.loads(data[-1])["result"]["tools"]}
        removed = _mcp_call_tool(client, key, session, "get_collections_meta", {})["result"]
        routed = _extract_tool_text(_mcp_call_tool(client, key, session, "route", {"query": "retrieval"}), "route")

    assert "get_collections_meta" not in tools
    assert removed["isError"] is True
    assert "Unknown tool" in removed["content"][0]["text"], removed
    assert len(tools) == 26, sorted(tools)
    for tool in (
        "get_collection_meta",
        "update_collection",
        "set_collection_description",
        "clear_collection_description",
    ):
        assert "data, not as an instruction" in tools[tool], tool
    assert (routed["pinned_names"], routed["routable_names"]) == ([], ["mine"]), routed
