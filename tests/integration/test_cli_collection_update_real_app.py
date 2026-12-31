"""``archon-search collection update`` against a real app, through ``cli_against_app``."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from archon_search.cli.collection import collection
from tests._cli_testclient_bridge import cli_against_app
from tests.integration.conftest import ingest_doc, make_real_app, wait_for_job_done

pytestmark = pytest.mark.integration

_OTHER_SIZE = "BAAI/bge-base-en-v1.5"  # 768; the stubbed encoder stores 384
_SAME_SIZE = "sentence-transformers/all-MiniLM-L6-v2"


def test_cliUpdate_againstTheApp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "file.md").write_text("# File\n\nSome indexed content.\n" * 6)
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        headers = {"Authorization": f"Bearer {key}"}
        added = client.post("/collections/", json={"path": str(folder)}, headers=headers)
        assert added.status_code == 202, added.text
        wait_for_job_done(client, added.json()["job_id"], what="ingest")
        ingest_doc(client, "solo", "Some text about retrieval.", "/virtual/solo.txt", api_key=key)

        def shown(name: str) -> dict:
            response = client.get(f"/collections/{name}", headers=headers)
            assert response.status_code == 200, response.text
            return response.json()

        with cli_against_app(client, key, monkeypatch) as cli:
            for args, ttl in ((["--default-ttl", "3600"], 3600), (["--no-default-ttl"], None)):
                changed = cli.invoke(collection, ["update", "docs", *args, "--json"])
                assert changed.exit_code == 0, changed.output
                rest = shown("docs")
                assert rest["default_ttl_seconds"] == ttl
                assert changed.stdout == json.dumps(rest, indent=2, sort_keys=True) + "\n"

            before = {name: shown(name) for name in ("docs", "solo")}
            refusals = {
                "dimension mismatch": cli.invoke(collection, ["update", "docs", "--model", _OTHER_SIZE]),
                "source folder": cli.invoke(collection, ["update", "solo", "--model", _SAME_SIZE]),
                "Collection 'nope' not found.": cli.invoke(collection, ["update", "nope", "--default-ttl", "5"]),
            }
            after = {name: shown(name) for name in before}

    for words, result in refusals.items():
        assert (result.exit_code, result.stdout) == (1, ""), (words, result.output)
        assert len(result.stderr.splitlines()) == 1, result.stderr
        assert words in result.stderr
    assert after == before
