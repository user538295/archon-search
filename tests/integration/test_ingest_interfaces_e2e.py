"""15-INGEST e2e: loads through the interfaces, checked through what a user reads afterwards.

Prepared text added over MCP (S1), and one folder loaded over REST, the CLI and MCP (S3).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from archon_search.cli.main import main
from tests._cli_testclient_bridge import cli_against_app
from tests.integration.conftest import (
    make_real_app,
    mcp_initialize,
    mcp_tool_call,
    search,
    wait_for_job_done,
)

pytestmark = pytest.mark.integration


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

        monkeypatch.setattr("archon_search.cli._helpers._POLL_INTERVAL_SECONDS", 0.05)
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
