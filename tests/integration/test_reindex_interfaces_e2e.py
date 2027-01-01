"""Reindex interfaces end to end (reindex plan, T-1): the file-details refresh on MCP, REST and the CLI (S18, S19,
S38, S39).

The app, its store and pipeline are real; only the models are stubbed. Rows are first given stale file details, so a
refresh has something to rewrite and a preview or a refused call has something it could wrongly rewrite. They are read
back from the chunk table.
"""

from __future__ import annotations

import functools
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from click.testing import Result
from fastapi.testclient import TestClient

from archon_search.cli import _helpers
from archon_search.cli.collection import collection as collection_cli
from tests._cli_testclient_bridge import CliBridge, cli_against_app
from tests.integration._collection_helpers import (
    add_collection,
    make_folder,
    persisting,
    stored_rows,
)
from tests.integration.conftest import (
    make_real_app,
    mcp_initialize,
    mcp_tool_call,
    wait_for_job_done,
)

pytestmark = pytest.mark.integration

_SCOPES = ["user:alice", "team:docs"]
_STALE = {
    "file_type": "",
    "ingested_by": "archon-search-cli",
    "updated_at": "2020-01-02T03:04:05+00:00",
    "indexed_at": "2020-01-02T03:04:05+00:00",
}
_STALE_INDEXED_AT_NORMALIZED = "2020-01-02T03:04:05.000000Z"


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _ingest_tagged_folder(client: TestClient, tmp_path: Path, name: str) -> list[Path]:
    """Ingest a folder of two file types with tags and an expiry date; the server key's header must be set."""
    folder = Path(make_folder(tmp_path, name))
    (folder / "notes.md").write_text("# Notes\n\nSome markdown about retrieval.\n")
    response = client.post(
        "/ingest",
        json={"collection": name, "path": str(folder), "chunk_scopes": _SCOPES, "chunk_ttl_seconds": 86400},
    )
    assert response.status_code == 202, response.text
    wait_for_job_done(client, response.json()["job_id"], what="tagged ingest")
    return sorted(folder.iterdir())


def _make_stale(client: TestClient, name: str) -> dict[str, dict[str, Any]]:
    """Overwrite the refreshable file details of every row; return the rows by chunk id."""
    store = client.app.state.search_store

    async def overwrite() -> None:
        table = await store._require_connected().open_table(name)
        await table.update(updates=_STALE)

    client.portal.call(overwrite)
    return _rows(client, name)


def _rows(client: TestClient, name: str) -> dict[str, dict[str, Any]]:
    return {row["chunk_id"]: row for row in stored_rows(client, name)}


def _table_version(client: TestClient, name: str) -> int:
    store = client.app.state.search_store

    async def version() -> int:
        table = await store._require_connected().open_table(name)
        return await table.version()

    return client.portal.call(version)


def _job_ids(client: TestClient) -> set[str]:
    return {job.job_id for job in client.app.state.job_store.list()}


def _cli_refresh(cli: CliBridge, name: str, *options: str, token: str | None = None) -> Result:
    return cli.invoke(collection_cli, ["reindex-metadata", name, "--wait", "--json", *options], token=token)


def _refresh(
    interface: str,
    client: TestClient,
    cli: CliBridge,
    session: str,
    token: str,
    name: str,
    normalize: bool,
) -> dict[str, Any]:
    """Refresh *name* through *interface*, follow the job to its end there and return it."""
    if interface == "cli":
        result = _cli_refresh(
            cli, name, *([] if normalize else ["--no-normalize-timestamps"]), token=token
        )
        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)
    # The default of ``normalize_timestamps`` is left to the server, so only ``False`` is sent.
    flags = {} if normalize else {"normalize_timestamps": False}
    if interface == "mcp":
        ticket = mcp_tool_call(client, token, session, "reindex_metadata", {"collection": name, **flags})
        wait_for_job_done(client, ticket["job_id"], what="mcp refresh")
        return mcp_tool_call(client, token, session, "get_job", {"job_id": ticket["job_id"]})
    response = client.post(f"/collections/{name}/reindex-metadata", json=flags, headers=_bearer(token))
    assert response.status_code == 202, response.text
    wait_for_job_done(client, response.json()["job_id"], what="rest refresh")
    return client.get(f"/jobs/{response.json()['job_id']}", headers=_bearer(token)).json()


def test_e2e_mcpRefresh_preview_writesNothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _, key):
        persisting(client, tmp_path, key)
        _ingest_tagged_folder(client, tmp_path, "tagged")
        before = _make_stale(client, "tagged")
        version = _table_version(client, "tagged")
        session = mcp_initialize(client, key)
        assert len(before) >= 2

        for arguments in ({}, {"normalize_timestamps": False}):
            ticket = mcp_tool_call(
                client, key, session, "reindex_metadata", {"collection": "tagged", "dry_run": True, **arguments}
            )
            wait_for_job_done(client, ticket["job_id"], what="preview")
            job = mcp_tool_call(client, key, session, "get_job", {"job_id": ticket["job_id"]})

            assert job["status"] == "DONE"
            assert (job["result"]["processed"], job["result"]["updated"]) == (len(before), 0)
            assert job["result"]["ts_normalized"] == (len(before) if not arguments else 0)
            assert _rows(client, "tagged") == before
            assert _table_version(client, "tagged") == version


def test_e2e_refresh_sameFieldsOnRestMcpCli_tagsAndExpiryKept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_helpers, "_POLL_INTERVAL_SECONDS", 0.05)
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _, key):
        persisting(client, tmp_path, key)
        files = _ingest_tagged_folder(client, tmp_path, "tagged")
        session = mcp_initialize(client, key)
        rounds = [(i, n) for n in (True, False) for i in ("rest", "mcp", "cli")]

        with cli_against_app(client, key, monkeypatch) as cli:
            for number, (interface, normalize) in enumerate(rounds, start=1):
                touched = datetime(2030, 1, number, 12, 30, 45, tzinfo=UTC)
                for file in files:
                    os.utime(file, (touched.timestamp(), touched.timestamp()))
                before = _make_stale(client, "tagged")
                assert {Path(row["source_path"]).name for row in before.values()} == {"doc.txt", "notes.md"}
                assert all(row["scopes"] == _SCOPES and row["expires_at"] for row in before.values())

                job = _refresh(interface, client, cli, session, key, "tagged", normalize)

                round_name = (interface, normalize)
                assert job["status"] == "DONE", round_name
                assert job["result"] == {
                    "processed": len(before),
                    "updated": len(before),
                    "skipped": 0,
                    "ts_normalized": len(before) if normalize else 0,
                    "warnings": [],
                }, round_name
                updated_at = f"2030-01-0{number}T12:30:45" + (".000000Z" if normalize else "+00:00")
                expected = {
                    chunk_id: {
                        **row,
                        "file_type": Path(row["source_path"]).suffix[1:],
                        "ingested_by": "reindex",
                        "updated_at": updated_at,
                        "indexed_at": _STALE_INDEXED_AT_NORMALIZED if normalize else _STALE["indexed_at"],
                    }
                    for chunk_id, row in before.items()
                }
                assert _rows(client, "tagged") == expected, round_name


def test_e2e_refresh_otherNamespaceNotFound_nonAdminAccepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_helpers, "_POLL_INTERVAL_SECONDS", 0.05)
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _, key):
        persisting(client, tmp_path, key)
        _ingest_tagged_folder(client, tmp_path, "theirs")
        create = client.app.state.key_store.create
        admin = client.portal.call(functools.partial(create, "tenant", None, None, admin=True)).token
        user = client.portal.call(create, "tenant", None, None).token
        client.headers["Authorization"] = f"Bearer {admin}"
        added = add_collection(client, make_folder(tmp_path, "mine"))
        assert added.status_code == 202, added.text
        wait_for_job_done(client, added.json()["job_id"], what="tenant add")
        # The key that refreshes is not an admin key.
        refused = client.post("/collections/", json={"path": make_folder(tmp_path, "more")}, headers=_bearer(user))
        assert refused.status_code == 403, refused.text
        session = mcp_initialize(client, user)

        with cli_against_app(client, user, monkeypatch) as cli:
            theirs = _make_stale(client, "theirs")
            jobs_before = _job_ids(client)
            for name in ("theirs", "nope"):
                rest = client.post(f"/collections/{name}/reindex-metadata", json={}, headers=_bearer(user))
                mcp = mcp_tool_call(client, user, session, "reindex_metadata", {"collection": name})
                command = _cli_refresh(cli, name)

                assert rest.status_code == 404, rest.text
                detail = rest.json()["detail"]
                assert name in detail
                assert mcp == {"error": detail, "code": "not_found"}
                assert (command.exit_code, command.stdout) == (1, "")
                assert command.stderr == f"Error: {detail}\n"
            assert _job_ids(client) == jobs_before
            assert _rows(client, "theirs") == theirs

            for interface in ("rest", "mcp", "cli"):
                before = _make_stale(client, "mine")
                assert before

                job = _refresh(interface, client, cli, session, user, "mine", True)

                assert (job["status"], job["result"]["updated"]) == ("DONE", len(before)), interface
                assert {row["ingested_by"] for row in _rows(client, "mine").values()} == {"reindex"}, interface
