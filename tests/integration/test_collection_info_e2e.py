"""End to end: the detail of one collection (S9), through the interfaces of a real app."""
from __future__ import annotations

from pathlib import Path

import pytest

from archon_search.cli.collection import collection
from tests._cli_testclient_bridge import cli_against_app
from tests.integration.conftest import ingest_doc, make_real_app
from tests.integration.test_collections_rest_list import _auth, _folder

pytestmark = pytest.mark.integration

_REJECTED_KEY = "0" * 64


def _rows(stdout: str) -> dict[str, str]:
    """The ``key: value`` rows of ``collection info``, one per line."""
    lines = stdout.splitlines()
    rows = dict(line.split(": ", 1) for line in lines)
    assert len(rows) == len(lines), stdout
    return rows


def test_e2e_infoTextRowsPerKind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stored = _folder(tmp_path, "stored")
    wrong = str((tmp_path / "corpora" / "no-such-folder").resolve())
    with make_real_app(
        tmp_path, monkeypatch, toml_content=f'[collections]\ncollections = ["{stored}", "{wrong}"]\n'
    ) as (client, _config, key):
        ingest_doc(client, "direct", "Some document text about retrieval.", "/virtual/direct.txt", api_key=key)
        described = client.put(
            "/collections/stored/description", json={"description": "Notes about retrieval."}, headers=_auth(key)
        )
        assert described.status_code == 200, described.text
        with cli_against_app(client, key, monkeypatch) as cli:
            shown = {name: cli.invoke(collection, ["info", name]) for name in ("stored", "direct", "no_such_folder")}

    rows: dict[str, dict[str, str]] = {}
    for name, result in shown.items():
        assert (result.exit_code, result.stderr) == (0, ""), f"{name}: {result.output}"
        rows[name] = _rows(result.stdout)

    expected = {
        "stored": {"status": "done", "searchable": "True", "path": stored},
        "direct": {"status": "indexed", "searchable": "True"},
        "no_such_folder": {"status": "not_yet_indexed", "searchable": "False", "path": wrong},
    }
    for name, values in expected.items():
        assert {field: rows[name].get(field) for field in values} == values, name
        # No sidecar: every chunk is open, and an unsearchable collection has none.
        assert rows[name]["acl_protected_count"] == "0", name
        assert rows[name]["acl_open_count"] == rows[name]["chunk_count"], name
    assert rows["no_such_folder"]["chunk_count"] == "0"
    assert int(rows["stored"]["chunk_count"]) >= 1
    assert "path" not in rows["direct"]
    assert rows["stored"]["last_described"].endswith("+00:00")
    assert "last_described" not in rows["direct"]
    assert "last_described" not in rows["no_such_folder"]


@pytest.mark.parametrize("mode", [[], ["--json"]], ids=["text", "json"])
def test_e2e_infoRejectedKey_exit1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: list[str]) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        ingest_doc(client, "mine", "Some text about retrieval.", "/virtual/mine.txt", api_key=key)
        with cli_against_app(client, key, monkeypatch) as cli:
            shown = cli.invoke(collection, ["info", "mine", *mode], token=_REJECTED_KEY)

    assert (shown.exit_code, shown.stdout) == (1, ""), shown.output
    (line,) = shown.stderr.splitlines()
    assert line.startswith("Error: ")
    assert "API key" in line
