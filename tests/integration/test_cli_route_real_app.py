"""FE-3 (interface-parity 04-ROUTE, C7, S29, S36): ``archon-search route`` against the real app.

The real app is reached through ``cli_against_app`` (``tests/_cli_testclient_bridge.py``), so the printed text and ``--json``
output are what ``POST /route`` answers, with no port bound. The bridge drops ``timeout=``, so this file proves no timeout.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from archon_search.cli.main import main
from tests._cli_testclient_bridge import cli_against_app
from tests.integration.conftest import ingest_doc, make_real_app

pytestmark = pytest.mark.integration

_QUERY = "widget"
_DOC_TEXT = "# Widgets\n\nThe widget factory builds a widget every minute.\n"
_ROUTE = "/route"
_NO_THRESHOLD = 0.0  # the stub embedder returns zero vectors; the routing gate is not under test
_MANY_COLLECTIONS = ("route-a", "route-b", "route-c", "route-d")  # more than the 3-collection search-them-all limit
_NOTE_FEW = "Note: pre_context is null: few collections (3 or fewer), search them all."
_NOTE_NONE = "Note: pre_context is null: no collections to search: nothing matched, nothing exists, or every collection is pinned."


def _headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def _rest(client: TestClient, api_key: str) -> dict[str, Any]:
    response = client.post(_ROUTE, json={"query": _QUERY}, headers=_headers(api_key))
    assert response.status_code == 200, response.text
    return response.json()


def _seed(client: TestClient, api_key: str, *names: str) -> None:
    for name in names:
        ingest_doc(client, name, _DOC_TEXT, f"/corpus/route/{name}.md", api_key=api_key)


def test_cli_route_json_equals_post_route_for_the_same_query(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, config, api_key):
        config.routing_confidence_threshold = _NO_THRESHOLD
        _seed(client, api_key, "route-a", "route-b")
        expected = _rest(client, api_key)
        with cli_against_app(client, api_key, monkeypatch) as cli:
            run = cli.invoke(main, ["route", _QUERY, "--json"])

    assert run.exit_code == 0, run.output
    assert run.stderr == ""
    printed = json.loads(run.stdout)
    assert run.stdout == json.dumps(printed, indent=2, sort_keys=True) + "\n"
    assert printed == expected
    assert sorted(printed["routable_names"]) == ["route-a", "route-b"]
    assert set(printed) == {"pre_context", "pinned_names", "routable_names", "decomposer_invoked"}


def test_cli_route_human_mode_against_the_real_app_exits_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, config, api_key):
        config.routing_confidence_threshold = _NO_THRESHOLD
        _seed(client, api_key, "route-a", "route-b")
        with cli_against_app(client, api_key, monkeypatch) as cli:
            filled = cli.invoke(main, ["route", _QUERY])
    assert filled.exit_code == 0, filled.output
    assert filled.stderr == ""
    assert "route-a" in filled.stdout and "route-b" in filled.stdout
    assert filled.stdout.splitlines()[-1] == _NOTE_FEW

    with make_real_app(tmp_path / "empty", monkeypatch) as (client, config, api_key):
        config.routing_confidence_threshold = _NO_THRESHOLD
        with cli_against_app(client, api_key, monkeypatch) as cli:
            empty = cli.invoke(main, ["route", _QUERY])
    assert empty.exit_code == 0, empty.output
    assert empty.stderr == ""
    assert empty.stdout.splitlines() == ["Pinned:", "Routable:", _NOTE_NONE]


def test_cli_route_four_collections_json_has_the_block_and_human_mode_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, config, api_key):
        config.routing_confidence_threshold = _NO_THRESHOLD
        _seed(client, api_key, *_MANY_COLLECTIONS)
        with cli_against_app(client, api_key, monkeypatch) as cli:
            as_json = cli.invoke(main, ["route", _QUERY, "--json"])
            human = cli.invoke(main, ["route", _QUERY])

    assert as_json.exit_code == 0 and human.exit_code == 0, (as_json.output, human.output)
    body = json.loads(as_json.stdout)
    assert body["pre_context"] is not None and body["decomposer_invoked"] is True
    assert body["pre_context"] not in human.stdout
    assert "<search_collections>" not in human.stdout
