"""``collection list`` text rows: status, the not-searchable mark, control-character cleaning and the hint."""
from __future__ import annotations

import httpx
import pytest

from archon_search.paths import get_data_dir
from tests.cli._collection_list import BAD_SHAPE_BODIES, BAD_SHAPE_MESSAGE, run_list


def _entry(name: str, **fields: object) -> dict:
    return {
        "name": name,
        "path": f"/corpora/{name}",
        "doc_count": 2,
        "chunk_count": 5,
        "status": "done",
        "searchable": True,
        **fields,
    }


def test_listRows_showStatusAndNotSearchableMark() -> None:
    older_server = _entry("old", status="pending")
    del older_server["searchable"]
    result = run_list(
        httpx.Response(
            200,
            json=[_entry("docs"), _entry("gone", status="not_yet_indexed", searchable=False), older_server],
        )
    )

    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [
        "docs  docs=2  chunks=5  status=done",
        "gone  docs=2  chunks=5  status=not_yet_indexed  not searchable  path=/corpora/gone",
        "old  docs=2  chunks=5  status=pending",
    ]


@pytest.mark.parametrize("body", BAD_SHAPE_BODIES.values(), ids=BAD_SHAPE_BODIES.keys())
def test_listText_badBody_exit1(body: object) -> None:
    result = run_list(httpx.Response(200, json=body))

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert result.stdout == ""
    assert BAD_SHAPE_MESSAGE in result.stderr


def test_listText_entryWithoutName_exit1() -> None:
    result = run_list(httpx.Response(200, json=[_entry("docs"), {"doc_count": 1}]))

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert result.stdout == ""
    assert "unexpected response: expected a name in every collection entry" in result.stderr


def test_listRows_cleanControlCharacters() -> None:
    result = run_list(
        httpx.Response(
            200,
            json=[_entry("a\nb\x1b[2J", status="done\r", path="/x\u2028y\tz", searchable=False)],
        )
    )

    assert result.exit_code == 0, result.output
    assert result.stdout == "a b [2J  docs=2  chunks=5  status=done   not searchable  path=/x y z\n"


def test_listHint_mentionsPathAndSync() -> None:
    result = run_list(httpx.Response(200, json=[_entry("good"), _entry("other", doc_count=0)]))

    assert result.exit_code == 0, result.output
    hint = result.stdout.partition("\n\n")[2]
    for text in (
        "docs=0",
        "Check the folder path",
        "'archon-search sync'",
        "'archon-search jobs list'",
        "'archon-search jobs show <id>'",
        str(get_data_dir() / "logs" / "archon-search.log"),
    ):
        assert text in hint


def test_listHint_absentWhenEveryCollectionHasDocs() -> None:
    result = run_list(httpx.Response(200, json=[_entry("good"), _entry("other", doc_count=3)]))

    assert result.exit_code == 0, result.output
    assert [line.split("  ")[0] for line in result.stdout.splitlines()] == ["good", "other"]
