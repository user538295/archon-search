"""End to end (roadmap S13, T-1 to T-3): changing a collection's settings on a real app."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search.cli.collection import collection
from archon_search.store import STORE_SCHEMA_VERSION
from archon_search.sync import path_to_collection_name
from tests._cli_testclient_bridge import CliBridge, cli_against_app
from tests.integration.conftest import (
    ingest_doc,
    ingest_file_via_path,
    make_real_app,
    wait_for_job_done,
)
from tests.integration.test_collection_info_e2e import (
    _add_collection,
    _detail_everywhere,
)
from tests.integration.test_collections_rest_list import _OTHER_KEY, _auth, _folder
from tests.integration.test_mcp_roundtrip_t2 import (
    _extract_tool_text,
    _mcp_call_tool,
    _mcp_initialize,
)

pytestmark = pytest.mark.integration

_SAME_SIZE = "sentence-transformers/all-MiniLM-L6-v2"  # 384, what the stubbed encoder stores
_OTHER_SIZE = "BAAI/bge-base-en-v1.5"  # 768
_SURFACES = ("rest", "mcp", "cli")
_NO_FOLDER_DETAIL = (
    "collection has no source folder, so a reindex has nothing to read; the embedding model cannot be changed"
)


def _sync(client: TestClient, headers: dict[str, str]) -> None:
    """POST /sync and wait until it is done, without a collection error."""
    response = client.post("/sync", headers=headers)
    assert response.status_code == 202, response.text
    job = wait_for_job_done(client, response.json()["job_id"], what="sync")
    assert job.result["errors"] == []


def _record(client: TestClient, name: str) -> Any:
    return client.portal.call(client.app.state.search_store.get_collection_meta, name, "default")


def test_patch_configuredFolder_firstFilesGetExpiry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ttl = 3600
    folder = tmp_path / "docs"
    folder.mkdir()
    files = [folder / "first.md", folder / "second.md"]
    for file in files:
        file.write_text(f"# {file.stem}\n\nSome indexed content.\n" * 6)
    with make_real_app(tmp_path, monkeypatch) as (client, cfg, api_key):
        headers = {"Authorization": f"Bearer {api_key}"}
        # Configured after the boot: nothing is indexed and no record exists.
        cfg.collections = [str(folder)]
        assert _record(client, "docs") is None

        response = client.patch("/collections/docs", json={"default_ttl_seconds": ttl}, headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["default_ttl_seconds"] == ttl
        assert _record(client, "docs").default_ttl_seconds == ttl
        assert client.portal.call(client.app.state.search_store.count_chunks, "docs", "default") == 0

        before = datetime.now(UTC)
        _sync(client, headers)
        after = datetime.now(UTC)

        response = client.get("/collections/docs/expiring", headers=headers)
        assert response.status_code == 200, response.text
        items = response.json()["items"]

    assert sorted(item["source_path"] for item in items) == sorted(str(file.resolve()) for file in files)
    for item in items:
        assert item["expiring_chunk_count"] == item["chunk_count"] > 0
        assert not item["overdue"]
        expires_at = datetime.fromisoformat(item["earliest_expires_at"])
        assert before + timedelta(seconds=ttl) <= expires_at <= after + timedelta(seconds=ttl)


def _change(
    client: TestClient, cli: CliBridge, key: str, session: str, via: str, name: str, **settings: Any
) -> str | None:
    """Send *settings* (``embedding_model``, ``default_ttl_seconds``) on one interface.

    ``None`` when it was accepted (the answered detail then equals the following ``GET``), else the refusal's text:
    REST ``detail``, MCP ``error``, the CLI's one stderr line without its ``Error: `` prefix.
    """
    if via == "rest":
        response = client.patch(f"/collections/{name}", json=settings, headers=_auth(key))
        if response.status_code != 200:
            return response.json()["detail"]
        answer = response.json()
    elif via == "mcp":
        arguments = {"collection_name": name, **settings}
        answer = _extract_tool_text(_mcp_call_tool(client, key, session, "update_collection", arguments), via)
        if "error" in answer:
            return answer["error"]
    else:
        args = ["update", name, "--json"]
        if "embedding_model" in settings:
            args += ["--model", settings["embedding_model"]]
        if "default_ttl_seconds" in settings:
            ttl = settings["default_ttl_seconds"]
            args += ["--no-default-ttl"] if ttl is None else ["--default-ttl", str(ttl)]
        result = cli.invoke(collection, args, token=key)
        if result.exit_code != 0:
            assert (result.exit_code, result.stdout) == (1, ""), result.output
            (line,) = result.stderr.splitlines()
            return line.removeprefix("Error: ")
        answer = json.loads(result.stdout)
    assert answer == client.get(f"/collections/{name}", headers=_auth(key)).json(), via
    return None


def _rows_of_all(client: TestClient) -> Any:
    return client.portal.call(client.app.state.search_store.get_all_collections_meta)


def test_update_sameOutcomeOnAllThree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _folder(tmp_path, "docs")
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, key):
        _add_collection(client, key, folder)
        session = _mcp_initialize(client, key)
        with cli_against_app(client, key, monkeypatch) as cli:

            def detail() -> dict[str, Any]:
                return _detail_everywhere(client, cli, key, session, "docs")

            def change(via: str, **settings: Any) -> dict[str, Any]:
                assert _change(client, cli, key, session, via, "docs", **settings) is None
                return detail()

            original = detail()
            current = original["active_embedding_model"]
            assert original["chunk_count"] > 0
            assert (original["pending_embedding_model"], original["default_ttl_seconds"]) == (None, None)
            changed = original | {"pending_embedding_model": _SAME_SIZE, "needs_reindex": True}

            for via in _SURFACES:
                both = change(via, embedding_model=_SAME_SIZE, default_ttl_seconds=3600)
                assert both == changed | {"default_ttl_seconds": 3600}, via
                # An omitted setting keeps its value: the expiry here, the pending model next.
                assert change(via, embedding_model=_SAME_SIZE) == both, via
                assert change(via, default_ttl_seconds=7200) == changed | {"default_ttl_seconds": 7200}, via
                assert change(via, default_ttl_seconds=None) == changed, via
                assert change(via, embedding_model=current) == original, via

            shown = cli.invoke(collection, ["update", "docs", "--model", _SAME_SIZE, "--default-ttl", "3600"])

    assert shown.exit_code == 0, shown.output
    *fields, hint = shown.stdout.splitlines()
    assert hint == "Run 'archon-search collection reindex docs' to apply the new model."
    assert f"pending_embedding_model: {_SAME_SIZE}" in fields
    assert "default_ttl_seconds: 3600" in fields


@pytest.mark.parametrize("via", _SURFACES)
def test_update_switchThenReindexPromotes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, via: str) -> None:
    first_ttl, second_ttl = 3600, 7200
    folder = Path(_folder(tmp_path, "docs"))
    old = str(folder / "doc.txt")
    new, newest = folder / "new.txt", folder / "newest.txt"
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, key):
        headers = _auth(key)
        _add_collection(client, key, str(folder))
        # The add's job leaves no file times in the sync state: the first sync reads every file once more, which would
        # apply the default set below to the old file (see the reread-keeps-tags-and-expiry backlog brief).
        _sync(client, headers)
        session = _mcp_initialize(client, key)
        with cli_against_app(client, key, monkeypatch) as cli:

            def change(**settings: Any) -> None:
                assert _change(client, cli, key, session, via, "docs", **settings) is None

            def expiry_dates() -> dict[str, datetime]:
                response = client.get("/collections/docs/expiring", headers=headers)
                assert response.status_code == 200, response.text
                return {
                    item["source_path"]: datetime.fromisoformat(item["earliest_expires_at"])
                    for item in response.json()["items"]
                }

            def assert_expires_after(expires_at: datetime, ttl: int, before: datetime) -> None:
                assert before + timedelta(seconds=ttl) <= expires_at <= datetime.now(UTC) + timedelta(seconds=ttl)

            current = client.get("/collections/docs", headers=headers).json()["active_embedding_model"]
            change(default_ttl_seconds=first_ttl)
            assert expiry_dates() == {}

            before_new = datetime.now(UTC)
            new.write_text("A new document.\n")
            _sync(client, headers)
            dates = expiry_dates()
            assert list(dates) == [str(new)]
            assert_expires_after(dates[str(new)], first_ttl, before_new)

            change(embedding_model=_SAME_SIZE, default_ttl_seconds=second_ttl)
            assert expiry_dates() == dates

            before_newest = datetime.now(UTC)
            newest.write_text("The newest document.\n")
            _sync(client, headers)
            later = expiry_dates()
            assert set(later) == {str(new), str(newest)}
            assert later[str(new)] == dates[str(new)]
            assert_expires_after(later[str(newest)], second_ttl, before_newest)
            pending = client.get("/collections/docs", headers=headers).json()
            assert (pending["active_embedding_model"], pending["pending_embedding_model"]) == (current, _SAME_SIZE)

            before_reindex = datetime.now(UTC)
            reindex = client.post("/collections/docs/reindex", headers=headers)
            assert reindex.status_code == 202, reindex.text
            wait_for_job_done(client, reindex.json()["job_id"], what="reindex")
            promoted = _detail_everywhere(client, cli, key, session, "docs")
            reread = expiry_dates()

    assert (promoted["active_embedding_model"], promoted["pending_embedding_model"]) == (_SAME_SIZE, None)
    assert (promoted["needs_reindex"], promoted["default_ttl_seconds"]) == (False, second_ttl)
    assert set(reread) == {old, str(new), str(newest)}
    for expires_at in reread.values():
        assert_expires_after(expires_at, second_ttl, before_reindex)


def test_update_refusalsOnAllThree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _folder(tmp_path, "docs")
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, key):
        _add_collection(client, key, folder)
        for name in ("loose", "emptied"):
            ingest_doc(client, name, "Some text about retrieval.", f"/virtual/{name}.txt", api_key=key)
        (document,) = client.get("/collections/emptied/documents", headers=_auth(key)).json()["items"]
        deleted = client.delete(f"/collections/emptied/documents/{document['doc_id']}", headers=_auth(key))
        assert deleted.status_code == 200, deleted.text
        session = _mcp_initialize(client, key)
        assert client.get("/collections/emptied", headers=_auth(key)).json()["chunk_count"] == 0
        before = _rows_of_all(client)

        refusals = (
            ("docs", _OTHER_SIZE, "dimension mismatch: stored vectors have dimension 384"),
            ("docs", "no-such-model", "unsupported model 'no-such-model'; supported: "),
            ("loose", _SAME_SIZE, _NO_FOLDER_DETAIL),
            ("emptied", _SAME_SIZE, _NO_FOLDER_DETAIL),
        )
        with cli_against_app(client, key, monkeypatch) as cli:
            for name, model, reason in refusals:
                # With a valid expiry in the same request: nothing of it is saved.
                texts = {
                    via: _change(
                        client, cli, key, session, via, name, embedding_model=model, default_ttl_seconds=3600
                    )
                    for via in _SURFACES
                }
                assert texts["rest"] is not None and texts["rest"].startswith(reason), (name, model, texts)
                assert set(texts.values()) == {texts["rest"]}, (name, model)
                assert _rows_of_all(client) == before, (name, model)

            # Without a source folder the expiry alone is still accepted, with content and emptied.
            for name in ("loose", "emptied"):
                for via in _SURFACES:
                    for ttl in (3600, None):
                        assert _change(client, cli, key, session, via, name, default_ttl_seconds=ttl) is None
                        stored = client.get(f"/collections/{name}", headers=_auth(key)).json()
                        assert stored["default_ttl_seconds"] == ttl, (name, via)


def test_update_otherNamespaceKey_notFoundOnAllThree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _folder(tmp_path, "docs")
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, namespaces={_OTHER_KEY: "team"}) as (client, _cfg, key):
        _add_collection(client, key, folder)
        session, team_session = _mcp_initialize(client, key), _mcp_initialize(client, _OTHER_KEY)
        before = _rows_of_all(client)
        not_found = {"rest": "Collection 'docs' not found", "mcp": "Collection 'docs' not found"}
        not_found["cli"] = "Collection 'docs' not found."
        with cli_against_app(client, key, monkeypatch) as cli:
            for settings in (
                {"embedding_model": _SAME_SIZE},
                {"default_ttl_seconds": 3600},
                {"default_ttl_seconds": None},
                # A refusal that would name a property of the collection must not get that far.
                {"embedding_model": _OTHER_SIZE, "default_ttl_seconds": 3600},
            ):
                for via in _SURFACES:
                    text = _change(client, cli, _OTHER_KEY, team_session, via, "docs", **settings)
                    assert text == not_found[via], (via, settings)
            assert _rows_of_all(client) == before
            # The same request by the owner's key is accepted, so the refusals above are about the namespace.
            for via in _SURFACES:
                assert _change(client, cli, key, session, via, "docs", default_ttl_seconds=3600) is None

def _ingest_single_file(client: TestClient, tmp_path: Path, name: str, key: str) -> None:
    """A collection from a single-file ingest: a record and chunks, no config entry."""
    doc = tmp_path / f"{name}.txt"
    doc.write_text(f"The {name} collection holds one short note.", encoding="utf-8")
    ingest_file_via_path(client, name, str(doc), api_key=key)


def _seed_migrations_pending(client: TestClient, name: str, namespace: str = "default") -> None:
    """Put the record behind the store's schema, so that ``migrate`` has something to apply."""
    store = client.app.state.search_store
    record = client.portal.call(store.get_collection_meta, name, namespace)
    client.portal.call(store.update_collection_meta, replace(record, schema_version=-1))


def _job_ids(client: TestClient) -> set[str]:
    return {job.job_id for job in client.app.state.job_store.list()}


def _cli_ok(cli: CliBridge, *args: str) -> str:
    result = cli.invoke(collection, list(args))
    assert result.exit_code == 0, (args, result.output)
    return result.stdout


def _fast_job_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("archon_search.cli._helpers._POLL_INTERVAL_SECONDS", 0.05)


def test_patchAndUpkeep_unconfiguredCollection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fast_job_polling(monkeypatch)
    with make_real_app(tmp_path, monkeypatch) as (client, cfg, key):
        _ingest_single_file(client, tmp_path, "loose", key)
        assert cfg.collections == []
        with cli_against_app(client, key, monkeypatch) as cli:
            assert "default_ttl_seconds: 3600" in _cli_ok(cli, "update", "loose", "--default-ttl", "3600")
            assert _record(client, "loose").default_ttl_seconds == 3600

            _seed_migrations_pending(client, "loose")
            assert "Pending migrations for 'loose' (schema_version=-1):" in _cli_ok(cli, "migrate", "loose")
            assert "migration(s) to 'loose':" in _cli_ok(cli, "migrate", "loose", "--apply")
            assert _record(client, "loose").schema_version == STORE_SCHEMA_VERSION
            assert "no pending migrations" in _cli_ok(cli, "migrate", "loose")

            jobs_before = _job_ids(client)
            refreshed = _cli_ok(cli, "reindex-metadata", "loose", "--wait")
        (job_id,) = _job_ids(client) - jobs_before
        result = wait_for_job_done(client, job_id, what="metadata reindex").result
        chunks = client.portal.call(client.app.state.search_store.count_chunks, "loose", "default")

    assert result["processed"] == chunks > 0
    assert f"processed={chunks}," in refreshed


def test_patchAndUpkeep_invisibleNames_notFound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another namespace's name, an unknown one and an invalid one read the same on every interface, admin key too."""
    folder = tmp_path / "default_folder"
    folder.mkdir()
    configured = path_to_collection_name(str(folder))
    rest_calls: tuple[tuple[str, str, dict[str, Any] | None], ...] = (
        ("PATCH", "", {"default_ttl_seconds": 5}),
        ("GET", "/migrations/pending", None),
        ("POST", "/migrate", {"dry_run": True}),
        ("POST", "/migrate", {}),
        ("POST", "/reindex-metadata", {}),
    )
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, namespaces={_OTHER_KEY: "team"}) as app:
        client, cfg, admin_key = app
        _ingest_single_file(client, tmp_path, "mine", admin_key)
        _ingest_single_file(client, tmp_path, "theirs", _OTHER_KEY)
        cfg.collections = [str(folder)]
        # A call that reached either record would have something to write.
        _seed_migrations_pending(client, "mine")
        _seed_migrations_pending(client, "theirs", "team")
        rows_before, jobs_before = _rows_of_all(client), _job_ids(client)

        anyones = ("nosuch", "_unstorable", "n" * 65)
        hidden = {admin_key: ("theirs", *anyones), _OTHER_KEY: ("mine", configured, *anyones)}
        with cli_against_app(client, admin_key, monkeypatch) as cli:
            for key, names in hidden.items():
                session = _mcp_initialize(client, key)
                for name in names:
                    for method, route, body in rest_calls:
                        response = client.request(method, f"/collections/{name}{route}", json=body, headers=_auth(key))
                        assert (response.status_code, response.json()) == (
                            404,
                            {"detail": f"Collection {name!r} not found"},
                        ), (method, route, name)

                    arguments = {"collection_name": name, "default_ttl_seconds": 5}
                    called = _mcp_call_tool(client, key, session, "update_collection", arguments)
                    answer = _extract_tool_text(called, name)
                    assert answer == {"error": f"Collection {name!r} not found", "code": "not_found"}

                    commands = (
                        (["update", name, "--default-ttl", "5"], f"Collection '{name}' not found."),
                        (["migrate", name], f"Error: collection '{name}' not found."),
                        (["migrate", name, "--apply"], f"Error: collection '{name}' not found."),
                        (["reindex-metadata", name], f"Error: collection '{name}' not found."),
                    )
                    for args, line in commands:
                        result = cli.invoke(collection, args, token=key)
                        assert (result.exit_code, result.stdout) == (1, ""), (args, result.output)
                        assert line in result.stderr, args

        assert _rows_of_all(client) == rows_before
        assert _job_ids(client) == jobs_before


def test_upkeep_emptyConfiguredFolder_nothingToDo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fast_job_polling(monkeypatch)
    folder = tmp_path / "empty"
    folder.mkdir()
    with make_real_app(tmp_path, monkeypatch) as (client, cfg, key):
        # Configured after the boot: no sync, so no record and no chunk table.
        cfg.collections = [str(folder)]
        jobs_before = _job_ids(client)
        with cli_against_app(client, key, monkeypatch) as cli:
            assert "no pending migrations" in _cli_ok(cli, "migrate", "empty")
            assert "no migrations applied" in _cli_ok(cli, "migrate", "empty", "--apply")
            refreshed = _cli_ok(cli, "reindex-metadata", "empty", "--wait")

        (job_id,) = _job_ids(client) - jobs_before
        result = wait_for_job_done(client, job_id, what="metadata reindex").result
        assert _rows_of_all(client) == []

    assert result == {"processed": 0, "updated": 0, "skipped": 0, "ts_normalized": 0, "warnings": []}
    assert "processed=0, updated=0, skipped=0, ts_normalized=0" in refreshed
