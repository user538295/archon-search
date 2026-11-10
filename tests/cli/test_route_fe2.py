"""FE-2 (interface-parity 04-ROUTE, S29, S30, S33, S34): the human output of ``archon-search route``."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

from archon_search.cli.route import route

_POST = "archon_search.cli.route.httpx.post"
_UNEXPECTED = "Error: server returned unexpected response"
_NOTE_NO_COLLECTIONS = (
    "Note: pre_context is null: no collections to search: nothing matched, nothing exists, or every collection is pinned."
)
_BLOCK = "<search_collections>\n<collection>secret-block-marker</collection>\n</search_collections>"


def _body(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "pre_context": None,
        "pinned_names": [],
        "routable_names": ["docs"],
        "decomposer_invoked": False,
    }
    return {**base, **extra}


def _run(payload: dict[str, Any], *flags: str):
    with patch(_POST, return_value=httpx.Response(200, json=payload)):
        return CliRunner().invoke(route, ["q", *flags, "--api-key", "k"])


def test_route_human_prints_pinned_then_routable_one_per_line_in_two_groups() -> None:
    result = _run(_body(pinned_names=["p1", "p2"], routable_names=["r1", "r2"], pre_context=_BLOCK))
    assert result.exit_code == 0
    assert result.stderr == ""
    lines = result.stdout.splitlines()
    names = [line.strip() for line in lines if line.strip() in {"p1", "p2", "r1", "r2"}]
    assert names == ["p1", "p2", "r1", "r2"]
    assert len(lines) == 6
    assert lines[1].startswith("  ") and lines[2].startswith("  ")
    assert not lines[0].startswith(" ") and not lines[3].startswith(" ")
    assert lines[0] != lines[3]


@pytest.mark.parametrize(
    ("routable", "needle"),
    [(["a", "b"], "search them all"), ([], "no collection")],
    ids=["filled", "empty"],
)
def test_route_human_null_pre_context_adds_one_note_for_filled_and_for_empty_routable_names(
    routable: list[str], needle: str
) -> None:
    result = _run(_body(routable_names=routable))
    assert result.exit_code == 0
    notes = [line for line in result.stdout.splitlines() if needle in line]
    assert len(notes) == 1
    assert notes[0].startswith("Note: pre_context is null:")
    other = "no collection" if needle == "search them all" else "search them all"
    assert other not in result.stdout
    quiet = _run(_body(routable_names=routable, pre_context=_BLOCK, decomposer_invoked=True))
    assert "search them all" not in quiet.stdout
    assert "no collection" not in quiet.stdout


def test_route_human_never_prints_the_pre_context_block() -> None:
    payload = _body(pre_context=_BLOCK, decomposer_invoked=True)
    human = _run(payload)
    assert human.exit_code == 0
    assert "secret-block-marker" not in human.stdout
    assert "search_collections" not in human.stdout
    assert json.loads(_run(payload, "--json").stdout)["pre_context"] == _BLOCK


def test_route_human_cleans_control_characters_in_every_name() -> None:
    payload = _body(pinned_names=["p\x1b[31m\nx"], routable_names=["r\x07\ty"])
    human = _run(payload)
    assert human.exit_code == 0
    assert "\x1b" not in human.stdout and "\x07" not in human.stdout and "\t" not in human.stdout
    assert len(human.stdout.splitlines()) == 5
    assert json.loads(_run(payload, "--json").stdout)["pinned_names"] == ["p\x1b[31m\nx"]


@pytest.mark.parametrize(
    "payload",
    [
        {"pre_context": None, "decomposer_invoked": None},
        {"pre_context": None, "pinned_names": None, "routable_names": None},
    ],
    ids=["missing", "null"],
)
def test_route_human_treats_a_missing_or_null_list_as_empty(payload: dict[str, Any]) -> None:
    result = _run(payload)
    assert result.exit_code == 0
    assert result.stderr == ""
    assert result.stdout.splitlines() == ["Pinned:", "Routable:", _NOTE_NO_COLLECTIONS]


@pytest.mark.parametrize(
    ("bad", "problem"),
    [
        ({"pre_context": 5}, "pre_context is not a string"),
        ({"pinned_names": "p"}, "pinned_names is not a list of strings"),
        ({"routable_names": {"a": 1}}, "routable_names is not a list of strings"),
        ({"pinned_names": ["ok", 3]}, "pinned_names is not a list of strings"),
        ({"routable_names": [None]}, "routable_names is not a list of strings"),
        ({"decomposer_invoked": "yes"}, "decomposer_invoked is not a boolean"),
    ],
)
def test_route_human_exits_one_for_a_wrong_type_but_json_does_not(bad: dict[str, Any], problem: str) -> None:
    payload = _body(**bad)
    human = _run(payload)
    assert human.exit_code == 1
    assert human.stderr == f"{_UNEXPECTED}: {problem}\n"
    assert human.stdout == ""
    assert _run(payload, "--json").exit_code == 0
