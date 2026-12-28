"""``archon-search collection list`` against a real app, through ``cli_against_app``."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from archon_search.cli.collection import collection
from tests._cli_testclient_bridge import cli_against_app
from tests.integration.conftest import ingest_doc, make_real_app

pytestmark = pytest.mark.integration


def test_listJson_throughApp_matchesRest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "corpora" / "zeta"
    folder.mkdir(parents=True)
    with make_real_app(tmp_path, monkeypatch) as (client, config, key):
        auth = {"Authorization": f"Bearer {key}"}
        with cli_against_app(client, key, monkeypatch) as cli:
            empty = cli.invoke(collection, ["list", "--json"])
            ingest_doc(client, "mid", "Some text about retrieval.", "/virtual/mid.txt", api_key=key)
            config.collections = [str(folder.resolve())]
            rest = client.get("/collections/", headers=auth)
            listed = cli.invoke(collection, ["list", "--json"])

    assert (empty.exit_code, empty.stdout) == (0, "[]\n"), empty.output
    assert rest.status_code == 200, rest.text
    assert [entry["name"] for entry in rest.json()] == ["mid", "zeta"]
    assert listed.exit_code == 0, listed.output
    assert listed.stdout == json.dumps(rest.json(), indent=2, sort_keys=True) + "\n"


def test_listText_throughApp_marksMissingFolder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    missing = tmp_path / "corpora" / "gone"
    with make_real_app(tmp_path, monkeypatch) as (client, config, key):
        ingest_doc(client, "mid", "Some text about retrieval.", "/virtual/mid.txt", api_key=key)
        config.collections = [str(missing.resolve())]
        with cli_against_app(client, key, monkeypatch) as cli:
            listed = cli.invoke(collection, ["list"])

    assert listed.exit_code == 0, listed.output
    rows = {line.split("  ")[0]: line for line in listed.stdout.splitlines() if "  docs=" in line}
    assert rows["gone"] == (
        f"gone  docs=0  chunks=0  status=not_yet_indexed  not searchable  path={missing.resolve()}"
    )
    assert "status=indexed" in rows["mid"]
    assert "not searchable" not in rows["mid"]


@pytest.mark.parametrize("flags", [[], ["--json"]], ids=["text", "json"])
def test_list_throughApp_rejectedKeyAnd503_exit1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str]
) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):

        async def fail() -> None:
            raise OSError("/secret/store/path is unreadable")

        with cli_against_app(client, key, monkeypatch) as cli:
            rejected = cli.invoke(collection, ["list", *flags], token="0" * 64)
            monkeypatch.setattr(client.app.state.search_store, "get_all_collections_meta", fail)
            unavailable = cli.invoke(collection, ["list", *flags])
        rest_rejected = client.get("/collections/", headers={"Authorization": f"Bearer {'0' * 64}"})

    assert rest_rejected.status_code == 401
    assert (rejected.exit_code, rejected.stdout) == (1, "")
    assert rejected.stderr == (
        "Error: the server rejected the API key. Check --api-key, ARCHON_SEARCH_API_KEY or the key file.\n"
    )
    assert (unavailable.exit_code, unavailable.stdout) == (1, "")
    assert unavailable.stderr == "Error: service unavailable: metadata store could not be reached\n"
