"""15-INGEST e2e: loads through the interfaces, checked through what a user reads afterwards.

Prepared text added over MCP (S1), one folder loaded over REST, the CLI and MCP (S3), the CLI's documents file stored
as REST stores it (S2), the pattern, expiry and access tags on all three (S6, S11), and prepared text the server has no
file for (S44).
"""
from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from fastapi.testclient import TestClient

from archon_search.cli.main import main
from tests._cli_testclient_bridge import cli_against_app
from tests.integration._collection_helpers import write_documents_file
from tests.integration.conftest import (
    make_real_app,
    mcp_initialize,
    mcp_tool_call,
    search,
    wait_for_job_done,
)

pytestmark = pytest.mark.integration

_POLL_SECONDS = 0.05
_TTL_SECONDS = 3600
# The smallest window of whole hours that holds an expiry set ``_TTL_SECONDS`` ago or later.
_EXPIRING_WINDOW_HOURS = math.ceil(_TTL_SECONDS / 3600)
_SCOPES = ["team-a", "team-b"]


def _documents_of(client: TestClient, key: str, collection: str) -> list[dict[str, Any]]:
    listing = client.get(f"/collections/{collection}/documents", headers={"Authorization": f"Bearer {key}"})
    assert listing.status_code == 200, listing.text
    return listing.json()["items"]


def _earliest_expiry(client: TestClient, key: str, collection: str) -> datetime:
    expiring = client.get(
        f"/collections/{collection}/expiring?within_hours={_EXPIRING_WINDOW_HOURS}", headers={"Authorization": f"Bearer {key}"}
    )
    assert expiring.status_code == 200, expiring.text
    return min(datetime.fromisoformat(item["earliest_expires_at"]) for item in expiring.json()["items"])


class _Stored(NamedTuple):
    """What a search hit says was stored."""

    doc_id: str
    source_path: str
    text: str
    ingested_by: str


def test_e2e_mcpDocuments_storedSearchableAndSayMcp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S1: an agent adds prepared text; search finds each document and its records say ``mcp``."""
    otters = {"text": "Otters hold hands while asleep.", "source_path": str(tmp_path / "absent" / "otters.md")}
    basalt = {"text": "Basalt cools in columns.", "source_path": str(tmp_path / "absent" / "basalt.md")}
    documents = [otters, basalt]
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _, key):
        session = mcp_initialize(client, key)

        results = mcp_tool_call(
            client, key, session, "ingest_documents", {"collection": "notes", "documents": documents}
        )

        assert [(r["source_path"], r["status"]) for r in results] == [(d["source_path"], "ok") for d in documents]
        # The stub embedder returns every stored chunk, so each document's own words must rank it first: only the
        # keyword index can do that.
        for query, document in (("otters asleep", otters), ("basalt columns", basalt)):
            hits = search(client, "notes", query, api_key=key)
            assert hits[0]["source_path"] == document["source_path"]
            assert sorted((h["source_path"], h["text"], h["ingested_by"]) for h in hits) == sorted(
                (d["source_path"], d["text"], "mcp") for d in documents
            )


def test_e2e_sameFolder_sameFilesOnRestCliMcp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S3: REST, the CLI and MCP load the same files of one folder; each records which one loaded them."""
    folder = tmp_path / "folder"
    (folder / "sub" / "deeper").mkdir(parents=True)
    files = {
        "guide.md": "# Guide\n\nHow the otters sleep.\n",
        "notes.txt": "Basalt cools in columns.\n",
        "sub/code.py": "def tide() -> str:\n    return 'high'\n",
        "sub/deeper/leaf.md": "# Leaf\n\nMaple leaves turn red.\n",
    }
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    expected = sorted(str((folder / name).resolve()) for name in files)

    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _, key):
        headers = {"Authorization": f"Bearer {key}"}

        ticket = client.post("/ingest", json={"collection": "by_rest", "path": str(folder)}, headers=headers)
        assert ticket.status_code == 202, ticket.text
        wait_for_job_done(client, ticket.json()["job_id"], what="REST ingest")

        monkeypatch.setattr("archon_search.cli._helpers._POLL_INTERVAL_SECONDS", _POLL_SECONDS)
        with cli_against_app(client, key, monkeypatch) as cli:
            cli_run = cli.invoke(main, ["ingest", "--path", str(folder), "--collection", "by_cli", "--wait"])
        assert cli_run.exit_code == 0, cli_run.output
        assert "Ingest job submitted: " in cli_run.stdout

        session = mcp_initialize(client, key)
        results = mcp_tool_call(
            client, key, session, "ingest_directory", {"path": str(folder), "collection": "by_mcp"}
        )
        assert sorted((r["source_path"], r["status"]) for r in results) == [(path, "ok") for path in expected]

        for collection, ingested_by in (("by_rest", "http"), ("by_cli", "cli"), ("by_mcp", "mcp")):
            listing = client.get(f"/collections/{collection}/documents", headers=headers)
            assert listing.status_code == 200, listing.text
            assert sorted(item["source_path"] for item in listing.json()["items"]) == expected, collection
            hits = search(client, collection, "otters sleep", api_key=key)
            assert {hit["ingested_by"] for hit in hits} == {ingested_by}, collection


def test_e2e_cliDocuments_storedAsRestDocuments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S2: ``ingest --documents`` answers a ticket and stores what a REST ``documents`` request stores, as ``cli``."""
    documents = [
        {"text": "Otters hold hands while asleep.", "source_path": str(tmp_path / "absent" / "otters.md")},
        {"text": "Basalt cools in columns.", "source_path": str(tmp_path / "absent" / "basalt.md")},
    ]
    monkeypatch.setattr("archon_search.cli._helpers._POLL_INTERVAL_SECONDS", _POLL_SECONDS)
    with make_real_app(tmp_path, monkeypatch) as (client, _, key):
        headers = {"Authorization": f"Bearer {key}"}
        ticket = client.post("/ingest", json={"collection": "by_rest", "documents": documents}, headers=headers)
        assert ticket.status_code == 202, ticket.text
        wait_for_job_done(client, ticket.json()["job_id"], what="REST documents ingest")

        with cli_against_app(client, key, monkeypatch) as cli:
            run = cli.invoke(
                main,
                ["ingest", "--documents", write_documents_file(tmp_path, documents), "--collection", "by_cli", "--wait"],
            )
        assert run.exit_code == 0, run.output
        assert "Ingest job submitted: " in run.stdout

        stored = {
            collection: sorted(
                _Stored(hit["doc_id"], hit["source_path"], hit["text"], hit["ingested_by"])
                for hit in search(client, collection, "otters basalt", api_key=key)
            )
            for collection in ("by_rest", "by_cli")
        }
        assert sorted((row.source_path, row.text) for row in stored["by_cli"]) == sorted(
            (d["source_path"], d["text"]) for d in documents
        )
        assert [(row.doc_id, row.source_path, row.text) for row in stored["by_cli"]] == [
            (row.doc_id, row.source_path, row.text) for row in stored["by_rest"]
        ]
        assert {row.ingested_by for row in stored["by_rest"]} == {"http"}
        assert {row.ingested_by for row in stored["by_cli"]} == {"cli"}


def test_e2e_patternExpiryTags_onAllThree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S6, S11: a folder pattern, an expiry and access tags do the same over REST, the CLI and MCP, for files and for
    prepared text."""
    folder = tmp_path / "folder"
    (folder / "sub").mkdir(parents=True)
    for name in ("top.md", "sub/nested.md", "notes.txt", "code.py"):
        (folder / name).write_text(f"{name} holds some text.\n", encoding="utf-8")
    matched = sorted(str((folder / name).resolve()) for name in ("top.md", "sub/nested.md"))
    documents = [{"text": "Glaciers carve valleys.", "source_path": str(tmp_path / "absent" / "glacier.md")}]
    pattern = "**/*.md"
    options = {"chunk_ttl_seconds": _TTL_SECONDS, "chunk_scopes": _SCOPES}
    cli_options = ["--ttl", str(_TTL_SECONDS), "--wait"]
    for scope in _SCOPES:
        cli_options += ["--scope", scope]
    monkeypatch.setattr("archon_search.cli._helpers._POLL_INTERVAL_SECONDS", _POLL_SECONDS)

    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _, key):
        headers = {"Authorization": f"Bearer {key}"}
        session = mcp_initialize(client, key)
        before = datetime.now(UTC)

        for collection, source in (
            ("files_rest", {"path": str(folder), "glob_pattern": pattern}),
            ("text_rest", {"documents": documents}),
        ):
            ticket = client.post("/ingest", json={"collection": collection, **source, **options}, headers=headers)
            assert ticket.status_code == 202, ticket.text
            wait_for_job_done(client, ticket.json()["job_id"], what=collection)

        with cli_against_app(client, key, monkeypatch) as cli:
            for collection, source_args in (
                ("files_cli", ["--path", str(folder), "--glob-pattern", pattern]),
                ("text_cli", ["--documents", write_documents_file(tmp_path, documents)]),
            ):
                run = cli.invoke(main, ["ingest", *source_args, "--collection", collection, *cli_options])
                assert run.exit_code == 0, run.output

        for tool, collection, source in (
            ("ingest_directory", "files_mcp", {"path": str(folder), "glob_pattern": pattern}),
            ("ingest_documents", "text_mcp", {"documents": documents}),
        ):
            results = mcp_tool_call(client, key, session, tool, {"collection": collection, **source, **options})
            assert {r["status"] for r in results} == {"ok"}, results

        after = datetime.now(UTC)
        ttl = timedelta(seconds=_TTL_SECONDS)
        expected = {"files": matched, "text": [documents[0]["source_path"]]}
        for interface in ("rest", "cli", "mcp"):
            for kind, paths in expected.items():
                collection = f"{kind}_{interface}"
                items = _documents_of(client, key, collection)
                assert sorted(item["source_path"] for item in items) == paths, collection
                assert all(sorted(item["scopes"]) == _SCOPES for item in items), (collection, items)
                assert before + ttl <= _earliest_expiry(client, key, collection) <= after + ttl, collection


def test_e2e_preparedText_noFileOnServer_searchable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S44: CLI and MCP load text whose ``source_path`` names no file the server can read, and search finds it."""
    from_cli = {"text": "Otters hold hands while asleep.", "source_path": "/no/such/machine/otters.md"}
    from_mcp = {"text": "Basalt cools in columns.", "source_path": "/no/such/machine/basalt.md"}
    assert not Path("/no/such").exists()
    monkeypatch.setattr("archon_search.cli._helpers._POLL_INTERVAL_SECONDS", _POLL_SECONDS)
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _, key):
        with cli_against_app(client, key, monkeypatch) as cli:
            run = cli.invoke(
                main,
                ["ingest", "--documents", write_documents_file(tmp_path, [from_cli]), "--collection", "notes", "--wait"],
            )
        assert run.exit_code == 0, run.output
        session = mcp_initialize(client, key)
        [result] = mcp_tool_call(
            client, key, session, "ingest_documents", {"collection": "notes", "documents": [from_mcp]}
        )
        assert result["status"] == "ok", result

        for query, document, ingested_by in (("otters asleep", from_cli, "cli"), ("basalt columns", from_mcp, "mcp")):
            hit = search(client, "notes", query, api_key=key)[0]
            assert (hit["source_path"], hit["text"], hit["ingested_by"]) == (
                document["source_path"],
                document["text"],
                ingested_by,
            )
