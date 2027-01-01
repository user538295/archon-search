"""``archon-search ingest --wait`` against the real app: a partial load exits 3 (S26, S47).

``--documents`` stores what the server has no file for (S2, S44). ``--glob-pattern``, ``--ttl`` and ``--scope``
reach the records (S6, S11), and a refusal prints REST's text (S8-S10, S12, S20).
"""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from archon_search.cli.main import main
from tests._cli_testclient_bridge import cli_against_app
from tests.integration._collection_helpers import stored_rows
from tests.integration.conftest import make_real_app, search

pytestmark = pytest.mark.integration

_CLOCK_SLACK = timedelta(seconds=5)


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


def test_cliOptions_reachRecords(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "folder"
    (folder / "sub").mkdir(parents=True)
    (folder / "a.md").write_text("alpha text about otters\n")
    (folder / "sub" / "b.md").write_text("beta text about otters\n")
    (folder / "c.txt").write_text("gamma text about otters\n")
    args = [
        "ingest", "--path", str(folder), "--collection", "docs", "--wait",
        "--glob-pattern", "**/*.md", "--ttl", "3600", "--scope", "team-a", "--scope", "team-b",
    ]
    hour = timedelta(seconds=3600)

    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        monkeypatch.setattr("archon_search.cli._helpers._POLL_INTERVAL_SECONDS", 0.05)
        with cli_against_app(client, api_key, monkeypatch) as cli:
            before = datetime.now(UTC)
            result = cli.invoke(main, args)
            after = datetime.now(UTC)
        rows = stored_rows(client, "docs")

    assert result.exit_code == 0, result.output
    assert sorted(Path(row["source_path"]).name for row in rows) == ["a.md", "b.md"]
    for row in rows:
        assert row["scopes"] == ["team-a", "team-b"]
        expires = datetime.fromisoformat(row["expires_at"])
        assert before + hour - _CLOCK_SLACK <= expires <= after + hour + _CLOCK_SLACK


def test_cliRefusals_sameTextAsRest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    file = folder / "a.md"
    file.write_text("alpha text\n")
    link = tmp_path / "link.md"
    link.symlink_to(file)
    documents = tmp_path / "documents.json"
    documents.write_text(json.dumps([{"text": "x", "source_path": "/virtual/a.md"}]))
    empty = tmp_path / "empty.json"
    empty.write_text("[]")
    big = tmp_path / "big.txt"
    big.write_bytes(b"x" * (1024 * 1024 + 1))
    needs_folder = "glob_pattern applies to a directory path only"
    too_many_tags = [f"t{number}" for number in range(101)]
    cases = [
        # (CLI arguments, the REST request they stand for, status, the text both answer with)
        (["--path", str(file), "--glob-pattern", "*.md"], {"path": str(file), "glob_pattern": "*.md"}, 422, needs_folder),
        (
            ["--documents", str(documents), "--glob-pattern", "*.md"],
            {"documents": json.loads(documents.read_text()), "glob_pattern": "*.md"},
            422,
            needs_folder,
        ),
        (
            ["--path", str(folder), "--glob-pattern", "../*"],
            {"path": str(folder), "glob_pattern": "../*"},
            400,
            "glob_pattern is unsafe: contains_dotdot",
        ),
        (
            ["--path", str(folder), "--ttl", "-1"],
            {"path": str(folder), "chunk_ttl_seconds": -1},
            422,
            "chunk_ttl_seconds must be in [1, 2147483647], got -1",
        ),
        (
            ["--path", str(file), "--scope", ""],
            {"path": str(file), "chunk_scopes": [""]},
            422,
            "each scope string must be 1–255 chars; got 0",
        ),
        (
            ["--path", str(file), *[arg for tag in too_many_tags for arg in ("--scope", tag)]],
            {"path": str(file), "chunk_scopes": too_many_tags},
            422,
            "chunk_scopes must have at most 100 items, got 101",
        ),
        (["--documents", str(empty)], {"documents": []}, 422, "documents must not be empty"),
        (["--path", str(link)], {"path": str(link)}, 400, "path is unsafe: symlink_path"),
        (["--path", str(big)], {"path": str(big)}, 413, "File size 2 MB exceeds the configured limit of 1 MB"),
    ]

    with make_real_app(tmp_path, monkeypatch, toml_content="[ingest]\nmax_file_mb = 1\n") as (client, _, api_key):
        headers = {"Authorization": f"Bearer {api_key}"}
        with cli_against_app(client, api_key, monkeypatch) as cli:
            for args, body, status, text in cases:
                rest = client.post("/ingest", json={"collection": "docs", **body}, headers=headers)
                result = cli.invoke(main, ["ingest", "--collection", "docs", *args])

                assert rest.status_code == status, (args, rest.text)
                assert text in json.dumps(rest.json(), ensure_ascii=False), (args, rest.text)
                assert result.exit_code == 1, (args, result.output)
                assert text in result.stderr, (args, result.stderr)
        assert client.get("/jobs", headers=headers).json()["items"] == []
