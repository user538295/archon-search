"""End to end: the collection list of a real app on REST, MCP and ``collection list``, and the detail beside it."""
from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search.cli.collection import collection
from archon_search.paths import get_data_dir
from archon_search.progress import CollectionProgress, IndexingStatus
from tests._cli_testclient_bridge import CliBridge, cli_against_app
from tests.integration.conftest import ingest_doc, make_real_app, wait_for_job_done
from tests.integration.test_collections_rest_list import (
    _ENTRY_FIELDS,
    _OTHER_KEY,
    _auth,
    _by_name,
    _folder,
    _list,
    _store_row,
)
from tests.integration.test_mcp_roundtrip_t2 import (
    _mcp_call_tool,
    _mcp_headers,
    _mcp_initialize,
)

pytestmark = pytest.mark.integration

_REJECTED_KEY = "0" * 64
_EXPIRY_WAIT_SECONDS = 30.0
_EXPIRY_POLL_SECONDS = 0.2


def _mcp_list(client: TestClient, key: str, session: str) -> list[dict[str, Any]]:
    """MCP ``list_collections``, read from ``structuredContent`` (an empty list has no text content)."""
    result = _mcp_call_tool(client, key, session, "list_collections", {})["result"]
    assert not result.get("isError"), result
    return result["structuredContent"]["result"]


def _listed_everywhere(client: TestClient, cli: CliBridge, key: str, session: str) -> dict[str, dict[str, Any]]:
    """The list by name, after checking that REST, MCP and ``collection list --json`` answer it identically."""
    rest = _list(client, key)
    printed = cli.invoke(collection, ["list", "--json"], token=key)
    assert printed.exit_code == 0, printed.output
    assert _mcp_list(client, key, session) == rest
    assert json.loads(printed.stdout) == rest
    names = [entry["name"] for entry in rest]
    assert names == sorted(names)
    return {entry["name"]: entry for entry in rest}


def test_e2e_threeInterfacesListSameEntries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    synced, first_docs, second_docs = (_folder(tmp_path, name) for name in ("synced", "a/docs", "b/docs"))
    wrong = str((tmp_path / "corpora" / "no-such-folder").resolve())
    configured = ", ".join(f'"{path}"' for path in (synced, wrong, first_docs, second_docs))
    with make_real_app(
        tmp_path, monkeypatch, mcp_enabled=True, toml_content=f"[collections]\ncollections = [{configured}]\n"
    ) as (client, config, key):
        ingest_doc(client, "direct", "Some document text about retrieval.", "/virtual/direct.txt", api_key=key)
        session = _mcp_initialize(client, key)
        with cli_against_app(client, key, monkeypatch) as cli:
            listed = _listed_everywhere(client, cli, key, session)

        assert list(listed) == ["a_docs", "b_docs", "direct", "no_such_folder", "synced"]
        assert listed["no_such_folder"] == {
            "name": "no_such_folder",
            "path": wrong,
            "namespace": "default",
            "description": "",
            "description_source": None,
            "description_status": None,
            "doc_count": 0,
            "chunk_count": 0,
            "status": "not_yet_indexed",
            "searchable": False,
            "active_embedding_model": config.embedding_model,
            "pending_embedding_model": None,
            "needs_reindex": False,
            "last_indexed": None,
            "last_described": None,
        }
        for name, path in (("synced", synced), ("a_docs", first_docs), ("b_docs", second_docs)):
            entry = listed[name]
            assert (entry["path"], entry["status"], entry["searchable"], entry["doc_count"]) == (path, "done", True, 1)
            assert entry["chunk_count"] >= 1
        direct = listed["direct"]
        assert (direct["path"], direct["status"], direct["searchable"]) == ("", "indexed", True)
        assert direct["last_indexed"] is not None

        for name, entry in listed.items():
            response = client.post("/search", json={"collection": name, "query": "document text"}, headers=_auth(key))
            assert response.status_code == (200 if entry["searchable"] else 404), f"{name}: {response.text}"
            if entry["searchable"]:
                assert response.json()["results"], name


def test_e2e_liveCountsAfterDeleteAndExpiry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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

            def counts() -> tuple[int, int]:
                entry = _listed_everywhere(client, cli, key, session)["live"]
                return entry["doc_count"], entry["chunk_count"]

            assert counts() == (3, 3)

            documents = client.get("/collections/live/documents", headers=_auth(key)).json()["items"]
            (removed,) = [doc["doc_id"] for doc in documents if doc["source_path"].endswith("removed.txt")]
            deleted = _mcp_call_tool(
                client, key, session, "delete_document", {"doc_id": removed, "collection": "live"}
            )["result"]
            assert deleted["structuredContent"] == {"deleted": 1}, deleted
            assert counts() == (2, 2)

            # The maintenance pass prunes the chunk once its one second has passed; a pass before that is a no-op.
            deadline = time.monotonic() + _EXPIRY_WAIT_SECONDS
            while _by_name(client, key)["live"]["doc_count"] != 1:
                assert time.monotonic() < deadline, "the expired document was never pruned"
                assert client.post("/maintenance/trigger", headers=_auth(key)).status_code == 202
                time.sleep(_EXPIRY_POLL_SECONDS)
            assert counts() == (1, 1)


def test_e2e_namespaceSeesOnlyOwn_andBadKeyRejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A wrong path: the folder stays configured-only, the one kind of entry another namespace could be shown.
    local = str((tmp_path / "corpora" / "local").resolve())
    with make_real_app(
        tmp_path,
        monkeypatch,
        mcp_enabled=True,
        namespaces={_OTHER_KEY: "team"},
        toml_content=f'[collections]\ncollections = ["{local}"]\n',
    ) as (client, _config, key):
        ingest_doc(client, "mine", "Some text about retrieval.", "/virtual/mine.txt", api_key=key)
        ingest_doc(client, "theirs", "Some text about retrieval.", "/virtual/theirs.txt", api_key=_OTHER_KEY)
        session, team_session = _mcp_initialize(client, key), _mcp_initialize(client, _OTHER_KEY)
        with cli_against_app(client, key, monkeypatch) as cli:
            own = _listed_everywhere(client, cli, key, session)
            team = _listed_everywhere(client, cli, _OTHER_KEY, team_session)
            rejected_json = cli.invoke(collection, ["list", "--json"], token=_REJECTED_KEY)

        assert list(own) == ["local", "mine"]
        assert own["local"]["searchable"] is False
        assert [(name, entry["namespace"]) for name, entry in team.items()] == [("theirs", "team")]

        list_call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_collections"}}
        anonymous = _mcp_headers(key, session)
        del anonymous["Authorization"]
        refused = (
            client.get("/collections/", headers=_auth(_REJECTED_KEY)),
            client.get("/collections/"),
            client.post("/mcp", json=list_call, headers=_mcp_headers(_REJECTED_KEY, session)),
            client.post("/mcp", json=list_call, headers=anonymous),
        )
        for response in refused:
            assert response.status_code == 401, response.text
            assert "mine" not in response.text and "local" not in response.text
        assert (rejected_json.exit_code, rejected_json.stdout) == (1, "")
        assert "rejected the API key" in rejected_json.stderr


def test_e2e_emptyServerAndTextRows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    missing = str((tmp_path / "corpora" / "gone").resolve())
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, config, key):
        session = _mcp_initialize(client, key)
        with cli_against_app(client, key, monkeypatch) as cli:
            assert _listed_everywhere(client, cli, key, session) == {}
            empty_text = cli.invoke(collection, ["list"])
            ingest_doc(client, "mid", "Some text about retrieval.", "/virtual/mid.txt", api_key=key)
            full_text = cli.invoke(collection, ["list"])
            config.collections = [missing]
            marked_text = cli.invoke(collection, ["list"])
        log_path = get_data_dir() / "logs" / "archon-search.log"

    assert (empty_text.exit_code, empty_text.stdout) == (0, "No collections found.\n"), empty_text.output
    mid_row = "mid  docs=1  chunks=1  status=indexed\n"
    assert (full_text.exit_code, full_text.stdout) == (0, mid_row), full_text.output
    assert marked_text.exit_code == 0, marked_text.output
    assert marked_text.stdout == (
        f"gone  docs=0  chunks=0  status=not_yet_indexed  not searchable  path={missing}\n"
        f"{mid_row}"
        "\nSome collections show docs=0. Check the folder path and run 'archon-search sync'. "
        "If ingestion failed, run 'archon-search jobs list' (then 'archon-search jobs show <id>') "
        f"and check the server log at {log_path}.\n"
    )


def test_e2e_detailEqualsListEntryForEveryCollection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    synced, added, plain, left = (_folder(tmp_path, name) for name in ("synced", "added", "plain", "left"))
    with make_real_app(
        tmp_path,
        monkeypatch,
        namespaces={_OTHER_KEY: "team"},
        toml_content=f'[collections]\ncollections = ["{synced}"]\n',
    ) as (client, config, key):
        store = client.app.state.search_store
        state_store = client.app.state.state_store
        posted = client.post("/collections/", json={"path": added}, headers=_auth(key))
        assert posted.status_code == 202, posted.text
        wait_for_job_done(client, posted.json()["job_id"], what="the first ingest of the added collection")
        ingest_doc(client, "direct", "Some text about retrieval.", "/virtual/direct.txt", api_key=key)
        ingest_doc(client, "left", "Some text about retrieval.", "/virtual/left.txt", api_key=key)
        client.portal.call(store.delete_collection_meta, "left", "default")
        assert client.portal.call(store.get_acl_stats, "left")[1] >= 1
        _store_row(client, "described", last_described=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC))
        _store_row(client, "teamdocs", namespace="team")
        state_store.update_collection("described", CollectionProgress(status=IndexingStatus.FAILED))
        config.collections = [synced, added, plain, left]
        # The startup sync recorded its own completion time, which is not the row's ``last_indexed``.
        progress = state_store.read().collections["synced"]
        row = client.portal.call(store.get_collection_meta, "synced")
        assert progress.status == IndexingStatus.DONE
        assert datetime.fromisoformat(progress.completed_at) != row.last_indexed

        listed: dict[str, dict[str, Any]] = {}
        for api_key, names in (
            (key, {"added", "described", "direct", "left", "plain", "synced"}),
            (_OTHER_KEY, {"teamdocs"}),
        ):
            entries = _by_name(client, api_key)
            # The loop only proves something if every kind of entry was really listed.
            assert set(entries) == names
            for name, entry in entries.items():
                response = client.get(f"/collections/{name}", headers=_auth(api_key))
                assert response.status_code == 200, f"{name}: {response.text}"
                detail = response.json()
                assert {field: detail[field] for field in _ENTRY_FIELDS} == entry, name
                if not entry["searchable"]:
                    assert (detail["acl_protected_count"], detail["acl_open_count"]) == (0, 0), name
                listed[name] = entry

        assert (listed["synced"]["path"], listed["synced"]["status"]) == (synced, "done")
        assert listed["synced"]["last_indexed"] is not None
        assert (listed["added"]["path"], listed["added"]["searchable"]) == (added, True)
        assert listed["direct"]["last_indexed"] is not None
        assert (listed["direct"]["doc_count"], listed["direct"]["path"]) == (1, "")
        assert (listed["described"]["status"], listed["described"]["last_described"] is not None) == ("failed", True)
        assert listed["teamdocs"]["namespace"] == "team"
        for name, path in (("left", left), ("plain", plain)):
            entry = listed[name]
            assert (entry["path"], entry["searchable"], entry["doc_count"], entry["chunk_count"]) == (path, False, 0, 0)
