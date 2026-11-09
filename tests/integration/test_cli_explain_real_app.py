"""FE-3 (interface-parity 03-EXPL, C7, S43, S46): ``archon-search explain`` against the real app.

The real app (real store and pipeline) is reached through ``cli_against_app`` (``tests/_cli_testclient_bridge.py``), so the
printed text and ``--json`` output are what ``POST /explain`` answers, with no port bound. The bridge drops ``timeout=``, so
this file proves the command with no request timeout.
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
_ALPHA = "expl-alpha"
_BETA = "expl-beta"
_DOC_TEXT = "# Widgets\n\nThe widget factory builds a widget every minute.\nEach widget is tested twice.\n"
_ROUTE = "/explain"
_ROUTING_LINE = "Routing: chose "
_RESULT_PREFIX = "1.  "
_NO_THRESHOLD = 0.0  # the stub embedder gives equal scores; the routing gate is not under test


def _headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def _rest(client: TestClient, api_key: str, body: dict[str, Any]) -> dict[str, Any]:
    response = client.post(_ROUTE, json={"query": _QUERY, **body}, headers=_headers(api_key))
    assert response.status_code == 200, response.text
    return response.json()


def _seed(client: TestClient, api_key: str, *names: str) -> None:
    for name in names:
        ingest_doc(client, name, _DOC_TEXT, f"/corpus/expl/{name}.md", api_key=api_key)


def _without_timings(body: dict[str, Any]) -> dict[str, Any]:
    """The body minus ``stage_timings_ms``, whose values are wall-clock and differ between two calls."""
    return {key: value for key, value in body.items() if key != "stage_timings_ms"}


def test_cli_explain_json_equals_post_explain_pinned_routed_and_fanout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, config, api_key):
        config.routing_confidence_threshold = _NO_THRESHOLD
        _seed(client, api_key, _ALPHA, _BETA)
        cases = {
            "pinned": (("--collection", _ALPHA), {"collection": _ALPHA}),
            "routed": ((), {}),
            "fanout": (("--collection", _ALPHA, "--collection", _BETA), {"collections": [_ALPHA, _BETA]}),
        }
        expected = {name: _rest(client, api_key, body) for name, (_args, body) in cases.items()}
        with cli_against_app(client, api_key, monkeypatch) as cli:
            runs = {
                name: cli.invoke(main, ["explain", _QUERY, *args, "--json"]) for name, (args, _body) in cases.items()
            }

    for name, run in runs.items():
        assert run.exit_code == 0, f"{name}: {run.output}"
        assert run.stderr == "", name
        printed = json.loads(run.stdout)
        assert run.stdout == json.dumps(printed, indent=2, sort_keys=True) + "\n", name
        assert _without_timings(printed) == _without_timings(expected[name]), name
        assert printed.get("stage_timings_ms", {}).keys() == expected[name].get("stage_timings_ms", {}).keys(), name
    assert expected["pinned"]["collection"] == _ALPHA and expected["pinned"]["routing"] is None
    assert expected["routed"]["routing"] is not None
    assert expected["fanout"]["collection"] == "" and expected["fanout"]["routing"] is None
    assert all(body["results"] for body in expected.values())


def test_cli_explain_human_mode_against_the_real_app_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, config, api_key):
        config.routing_confidence_threshold = _NO_THRESHOLD
        _seed(client, api_key, _ALPHA, _BETA)
        with cli_against_app(client, api_key, monkeypatch) as cli:
            pinned = cli.invoke(main, ["explain", _QUERY, "--collection", _ALPHA])
            routed = cli.invoke(main, ["explain", _QUERY])

    for run in (pinned, routed):
        assert run.exit_code == 0, run.output
        assert run.stderr == ""
        assert run.stdout.startswith(_RESULT_PREFIX)
    assert _ROUTING_LINE in routed.stdout
    assert _ROUTING_LINE not in pinned.stdout
