"""``archon-search collection info`` against a real app, through ``cli_against_app``."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from archon_search.cli.collection import collection
from tests._cli_testclient_bridge import cli_against_app
from tests.integration.conftest import ingest_doc, make_real_app

pytestmark = pytest.mark.integration


def test_infoJson_throughApp_matchesRest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        ingest_doc(client, "mid", "Some text about retrieval.", "/virtual/mid.txt", api_key=key)
        rest = client.get("/collections/mid", headers={"Authorization": f"Bearer {key}"})
        with cli_against_app(client, key, monkeypatch) as cli:
            shown = cli.invoke(collection, ["info", "mid", "--json"])

    assert rest.status_code == 200, rest.text
    assert shown.exit_code == 0, shown.output
    assert shown.stdout == json.dumps(rest.json(), indent=2, sort_keys=True) + "\n"


def test_infoText_throughApp_unsearchableFolder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = str(tmp_path / "corpora" / "wrong")
    with make_real_app(tmp_path, monkeypatch) as (client, config, key):
        config.collections = [folder]
        with cli_against_app(client, key, monkeypatch) as cli:
            shown = cli.invoke(collection, ["info", "wrong"])

    assert shown.exit_code == 0, shown.output
    lines = shown.stdout.splitlines()
    assert "searchable: False" in lines
    assert "status: not_yet_indexed" in lines
    assert f"path: {folder}" in lines


@pytest.mark.parametrize("mode", [[], ["--json"]], ids=["text", "json"])
def test_info_rejectedKey_oneCleanLine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: list[str]
) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key), cli_against_app(client, key, monkeypatch) as cli:
        shown = cli.invoke(collection, ["info", "mid", *mode], token="0" * 64)

    assert (shown.exit_code, shown.stdout) == (1, ""), shown.output
    assert shown.stderr.startswith("Error: ")
    assert len(shown.stderr.splitlines()) == 1, shown.stderr


def test_slashName_refusedBeforeRequest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    name = "mid/documents"
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        ingest_doc(client, "mid", "Some text about retrieval.", "/virtual/mid.txt", api_key=key)
        sent = Mock(wraps=client.send)
        monkeypatch.setattr(client, "send", sent)
        with cli_against_app(client, key, monkeypatch) as cli:
            results = {
                args[0]: cli.invoke(collection, args)
                for args in (
                    ["info", name],
                    ["describe", name],
                    ["set-description", name, "A text."],
                    ["clear-description", name],
                )
            }

    sent.assert_not_called()
    for command, result in results.items():
        line = f"Collection '{name}' not found." if command == "info" else f"Error: collection '{name}' not found."
        assert (result.exit_code, result.stdout, result.stderr) == (1, "", line + "\n"), command


def test_info_oddNames_notFound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    names = ["mid?x", "mid#x", "?", "#", ".", "..", "...", "mid\udcff"]
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        ingest_doc(client, "mid", "Some text about retrieval.", "/virtual/mid.txt", api_key=key)
        with cli_against_app(client, key, monkeypatch) as cli:
            results = {name: cli.invoke(collection, ["info", name]) for name in names}

    for name, result in results.items():
        shown = name.replace("\udcff", " ")
        assert (result.exit_code, result.stdout, result.stderr) == (1, "", f"Collection '{shown}' not found.\n"), name
