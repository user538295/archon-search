"""``archon-search collection info`` against a real app, through ``cli_against_app``."""
from __future__ import annotations

import json
from pathlib import Path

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
