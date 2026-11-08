"""FE-3 (interface-parity 02-SEARCH-WITH-CONTEXT, S36, S38, S39): human rendering of ``search-with-context``.

The command is invoked directly here (not through ``main``), so the tests invoke the click command object directly.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

from archon_search.cli._helpers import _EXCERPT_MAX_CHARS
from archon_search.cli.search_with_context import search_with_context

_POST = "archon_search.cli.search_with_context.httpx.post"
_ARGS = ["q", "--collection", "docs", "--api-key", "k"]


def _hit(text: str = "hit text", *, score: float = 0.5, path: str = "/a.md") -> dict:
    return {"collection": "docs", "source_path": path, "text": text, "score": score, "chunk_id": "c-hit"}


def _item(hit: dict, before: list | None = None, after: list | None = None) -> dict:
    return {"result": hit, "context_before": before or [], "context_after": after or []}


def _run(body: Any):
    with patch(_POST, return_value=httpx.Response(200, json=body)):
        return CliRunner().invoke(search_with_context, _ARGS)


def _lines(output: str) -> list[str]:
    return output.splitlines()


def test_swc_human_mode_prints_each_hit_then_indented_before_and_after_lines_in_order() -> None:
    body = {
        "results": [
            _item(
                _hit("first hit", path="/a.md"),
                before=[{"text": "b1", "chunk_id": "c-b1"}, {"text": "b2", "chunk_id": "c-b2"}],
                after=[{"text": "a1", "chunk_id": "c-a1"}],
            ),
            _item(_hit("second hit", score=0.25, path="/b.md")),
        ]
    }
    result = _run(body)
    assert result.exit_code == 0, result.output
    lines = _lines(result.stdout)
    assert len(lines) == 5
    assert lines[0] == "1.  0.5000  docs  /a.md  first hit"
    assert lines[1:4] == ["    before: b1", "    before: b2", "    after: a1"]
    assert lines[4] == "2.  0.2500  docs  /b.md  second hit"
    for chunk_id in ("c-hit", "c-b1", "c-b2", "c-a1"):
        assert chunk_id not in result.stdout


def test_swc_expansion_warning_prints_as_a_note_on_stderr_after_the_results_and_never_on_stdout() -> None:
    body = {"results": [_item(_hit())], "expansion_warning": "hyde\x1b[31m fell back"}
    with patch(_POST, return_value=httpx.Response(200, json=body)):
        result = CliRunner().invoke(search_with_context, _ARGS)
    assert result.exit_code == 0, result.output
    assert result.stderr == "Note: hyde [31m fell back\n"
    assert "Note:" not in result.stdout
    assert "hit text" in result.stdout


def test_swc_control_characters_are_cleaned_and_excerpts_are_collapsed_and_cut_at_the_constant() -> None:
    long_text = "x" * (_EXCERPT_MAX_CHARS + 50)
    body = {
        "results": [
            _item(
                _hit("a\x1b[31mb\n\n  c", path="/p\x07q"),
                before=[{"text": "n\x1b[0m\x00o\t\tp"}, {"text": long_text}],
                after=[{"text": long_text}],
            )
        ]
    }
    result = _run(body)
    assert result.exit_code == 0, result.output
    assert "\x1b" not in result.stdout
    assert "\x00" not in result.stdout
    assert "\x07" not in result.stdout
    lines = _lines(result.stdout)
    assert lines[0].endswith("a [31mb c")
    assert lines[1].startswith("    before: n")
    assert lines[1].split("before: ", 1)[1] == "n [0m o p"
    assert lines[2] == "    before: " + "x" * _EXCERPT_MAX_CHARS
    assert lines[3] == "    after: " + "x" * _EXCERPT_MAX_CHARS


@pytest.mark.parametrize(
    "item",
    [
        "not-an-object",
        {"result": "nope", "context_before": [], "context_after": []},
        {"result": {"score": "high"}, "context_before": [], "context_after": []},
        {"result": {"score": True}, "context_before": [], "context_after": []},
        {"result": _hit(), "context_before": "x", "context_after": []},
        {"result": _hit(), "context_before": [], "context_after": ["x"]},
        {"result": _hit(), "context_before": [1], "context_after": []},
        {"result": _hit(), "context_before": None, "context_after": []},
    ],
)
def test_swc_ill_shaped_item_or_neighbour_list_exits_1_and_an_empty_result_prints_no_results_found_with_exit_0(
    item: Any,
) -> None:
    result = _run({"results": [item]})
    assert result.exit_code == 1
    assert result.stderr.startswith("Error: server returned unexpected response:")
    assert result.stdout == ""
    # the check runs before any output: a good item ahead of the bad one is not printed
    ahead = _run({"results": [_item(_hit()), item]})
    assert ahead.exit_code == 1
    assert ahead.stdout == ""

    for empty in ({"results": []}, {"results": None}, {}):
        ok = _run(empty)
        assert ok.exit_code == 0
        assert ok.stdout.strip() == "No results found."
    assert _run({"results": "x"}).exit_code == 1


def test_swc_note_prints_after_the_results_in_the_combined_stream_and_a_bad_excluded_list_exits_1() -> None:
    body = {"results": [_item(_hit())], "expansion_warning": "w"}
    with patch(_POST, return_value=httpx.Response(200, json=body)):
        result = CliRunner().invoke(search_with_context, _ARGS)
    assert result.output.index("hit text") < result.output.index("Note: w")
    assert _run({"results": [], "excluded_collections": ["x"]}).exit_code == 1
