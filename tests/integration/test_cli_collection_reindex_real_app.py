"""``archon-search collection reindex-metadata`` against a real app, through ``cli_against_app``."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from archon_search.cli import _helpers
from archon_search.cli.collection import collection
from tests._cli_testclient_bridge import cli_against_app
from tests.integration._collection_helpers import make_folder, persisting
from tests.integration.conftest import make_real_app

pytestmark = pytest.mark.integration


def test_refreshCli_realApp_jsonWaitAndNotFound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_helpers, "_POLL_INTERVAL_SECONDS", 0.05)
    folder = make_folder(tmp_path, "docs")
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        persisting(client, tmp_path, key)
        with cli_against_app(client, key, monkeypatch) as cli:
            added = cli.invoke(collection, ["add", folder, "--wait"])
            assert added.exit_code == 0, added.output

            waited = cli.invoke(collection, ["reindex-metadata", "docs", "--wait", "--json"])
            submitted = cli.invoke(collection, ["reindex-metadata", "docs", "--dry-run", "--json"])
            missing = cli.invoke(collection, ["reindex-metadata", "nope", "--wait", "--json"])

    assert waited.exit_code == 0, waited.output
    job = json.loads(waited.stdout)
    assert job["status"] == "DONE"
    assert job["result"]["processed"] > 0
    assert submitted.exit_code == 0, submitted.output
    assert json.loads(submitted.stdout)["job_id"] != job["job_id"]
    assert (missing.exit_code, missing.stdout) == (1, "")
    assert missing.stderr.startswith("Error: ")
    assert "nope" in missing.stderr
