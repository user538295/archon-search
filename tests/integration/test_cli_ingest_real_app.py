"""``archon-search ingest --wait`` against the real app: a partial load exits 3 (S26, S47).

``--documents`` stores what the server has no file for (S2, S44).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from archon_search.cli.main import main
from tests._cli_testclient_bridge import cli_against_app
from tests.integration.conftest import make_real_app, search

pytestmark = pytest.mark.integration


def test_cliWait_againstApp_partialExit3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "good.md").write_text("# Good\n\nSome text to index.\n")
    (folder / "empty.py").write_bytes(b"")
    args = ["ingest", "--path", str(folder), "--collection", "docs", "--wait"]

    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        monkeypatch.setattr("archon_search.cli._helpers._POLL_INTERVAL_SECONDS", 0.05)
        with cli_against_app(client, api_key, monkeypatch) as cli:
            full = cli.invoke(main, args)
            # Not blank by its bytes (no ASCII whitespace), yet no chunk comes out of it.
            textless = folder / "textless.md"
            textless.write_text("\u3000\u00a0\n", encoding="utf-8")
            partial = cli.invoke(main, args)

    assert full.exit_code == 0, full.output
    assert "Ingest complete for 'docs'." in full.stdout
    assert partial.exit_code == 3, partial.output
    assert partial.stderr.splitlines() == [
        "Not everything was added to 'docs': 1 not added.",
        f"{textless.resolve()}: no text to index",
    ]
    assert "Ingest complete" not in partial.stdout


def test_cliDocuments_againstApp_storedAsCli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source_path = str((tmp_path / "nowhere" / "note.md").resolve())
    documents = tmp_path / "documents.json"
    documents.write_text(json.dumps([{"text": "# Note\n\nPrepared text about otters.\n", "source_path": source_path}]))
    args = ["ingest", "--documents", str(documents), "--collection", "docs", "--wait"]

    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        monkeypatch.setattr("archon_search.cli._helpers._POLL_INTERVAL_SECONDS", 0.05)
        with cli_against_app(client, api_key, monkeypatch) as cli:
            result = cli.invoke(main, args)
        hits = search(client, "docs", "otters", api_key=api_key)

    assert result.exit_code == 0, result.output
    assert "Ingest complete for 'docs'." in result.stdout
    assert [(hit["source_path"], hit["ingested_by"]) for hit in hits] == [(source_path, "cli")]
