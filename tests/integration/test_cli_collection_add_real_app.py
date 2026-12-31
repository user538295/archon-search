"""``archon-search collection add`` against a real app, through ``cli_against_app``."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from archon_search.cli import _helpers
from archon_search.cli.collection import collection
from archon_search.services.authz import ADMIN_REQUIRED_DETAIL
from tests._cli_testclient_bridge import cli_against_app
from tests.integration._collection_helpers import list_entries, make_folder, persisting
from tests.integration.conftest import make_real_app

pytestmark = pytest.mark.integration

_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
_TENANT_KEY = "ab" * 32


def test_cliAdd_againstApp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_helpers, "_POLL_INTERVAL_SECONDS", 0.05)
    folder = make_folder(tmp_path, "docs")
    other = make_folder(tmp_path, "other")
    too_long = make_folder(tmp_path, "n" * 65)
    with make_real_app(tmp_path, monkeypatch, namespaces={_TENANT_KEY: "tenant"}) as (client, config, key):
        persisting(client, tmp_path, key)
        with cli_against_app(client, key, monkeypatch) as cli:
            added = cli.invoke(collection, ["add", folder, "--model", _MODEL, "--wait", "--json"])
            assert added.exit_code == 0, added.output
            job = json.loads(added.stdout)
            assert (job["status"], job["collection"]) == ("DONE", "docs")
            assert list_entries(client)["docs"]["active_embedding_model"] == _MODEL

            before = (list(config.collections), sorted(list_entries(client)))
            refusals = {
                ADMIN_REQUIRED_DETAIL: cli.invoke(collection, ["add", other], token=_TENANT_KEY),
                "already registered": cli.invoke(collection, ["add", folder]),
                "path is unsafe: not_absolute": cli.invoke(collection, ["add", "corpora/other"]),
                "path is unsafe: contains_dotdot": cli.invoke(collection, ["add", f"{folder}/../other"]),
                "not valid or is longer than 64 characters": cli.invoke(collection, ["add", too_long]),
                "unsupported model 'no-such/model'": cli.invoke(collection, ["add", other, "--model", "no-such/model"]),
            }
            after = (list(config.collections), sorted(list_entries(client)))

    for words, result in refusals.items():
        assert (result.exit_code, result.stdout) == (1, ""), (words, result.output)
        assert len(result.stderr.splitlines()) == 1, result.stderr
        assert result.stderr.startswith("Error: ")
        assert words in result.stderr
    assert after == before
