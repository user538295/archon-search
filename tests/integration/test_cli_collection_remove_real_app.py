"""``archon-search collection remove`` against a real app, through ``cli_against_app``."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from archon_search.cli.collection import collection
from archon_search.services.authz import ADMIN_REQUIRED_DETAIL
from tests._cli_testclient_bridge import cli_against_app
from tests.integration._collection_helpers import list_entries, make_folder, persisting
from tests.integration.conftest import ingest_doc, make_real_app

pytestmark = pytest.mark.integration


def test_cliRemove_againstApp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    listed = make_folder(tmp_path, "listed")
    pinned = make_folder(tmp_path, "pin")
    toml = f"[collections]\ncollections = {json.dumps([listed])}\npinned_collections = {json.dumps([pinned])}\n"
    with make_real_app(tmp_path, monkeypatch, toml_content=toml) as (client, config, key):
        persisting(client, tmp_path, key)
        user = client.portal.call(client.app.state.key_store.create, "default", None, None).token
        ingest_doc(client, "own", "own text", str(tmp_path / "own.txt"), api_key=user)
        with cli_against_app(client, key, monkeypatch) as cli:
            refusals = {
                ADMIN_REQUIRED_DETAIL: cli.invoke(collection, ["remove", "listed"], token=user),
                "is pinned-only": cli.invoke(collection, ["remove", "pin"]),
            }
            # Each answer names the whole argument: the request reached the delete route with it, and no other.
            for name in ("own#", "own?x", "own%", "..", "ghost"):
                refusals[f"Collection '{name}' not found"] = cli.invoke(collection, ["remove", name])
            untouched = (list(config.collections), sorted(list_entries(client)))
            removed = cli.invoke(collection, ["remove", "own", "--json"], token=user)
            removed_listed = cli.invoke(collection, ["remove", "listed"])
            left = sorted(list_entries(client))

    for words, result in refusals.items():
        assert (result.exit_code, result.stdout) == (1, ""), (words, result.output)
        assert len(result.stderr.splitlines()) == 1, result.stderr
        assert result.stderr.startswith("Error: ")
        assert words in result.stderr
    assert untouched == ([listed], ["listed", "own", "pin"])
    assert removed.exit_code == 0, removed.output
    assert json.loads(removed.stdout) == {"name": "own", "deleted": True}
    assert removed_listed.exit_code == 0, removed_listed.output
    assert "Removed collection 'listed'." in removed_listed.stdout
    assert left == ["pin"]
