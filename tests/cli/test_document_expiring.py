"""FE-1 (interface-parity 12-DOCS, C5): ``archon-search document expiring``."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

from archon_search.cli._helpers import _BARE_401_MESSAGE, _SERVER_NOT_RUNNING_MSG
from archon_search.cli.document import document
from tests._cli_server_stub import server_reported_stopped

_GET = "archon_search.cli.document.httpx.get"
_UNEXPECTED = "Error: server returned unexpected response"
_ID = "a" * 64
_OTHER_ID = "b" * 64
_HEADER = f"{'ID':<64}  {'EXPIRES (UTC)':<19}  {'EXPIRING':<14}  {'STATUS':<7}  PATH"


def _file(doc_id: str = _ID, **extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "doc_id": doc_id,
        "source_path": "/data/notes.md",
        "earliest_expires_at": "2026-07-15T10:00:00.123456Z",
        "expiring_chunk_count": 2,
        "chunk_count": 3,
        "overdue": False,
    }
    return {**base, **extra}


def _page(
    items: list[dict[str, Any]], total: int | None = None, next_cursor: str | None = None, within_hours: int = 24
) -> dict[str, Any]:
    return {
        "within_hours": within_hours,
        "items": items,
        "next_cursor": next_cursor,
        "total": len(items) if total is None else total,
    }


def _run(response: httpx.Response, *args: str, name: str = "docs"):
    with patch(_GET, return_value=response) as get:
        result = CliRunner().invoke(document, ["expiring", name, *args, "--api-key", "k"])
    return result, get


def _ok(body: Any) -> httpx.Response:
    return httpx.Response(200, json=body)


def test_documentExpiring_requestAndText() -> None:
    bare_run, bare = _run(_ok(_page([])))
    assert bare_run.exit_code == 0, bare_run.output
    bare.assert_called_once()
    assert bare.call_args[0][0] == "http://localhost:8765/collections/docs/expiring"
    assert bare.call_args[1]["params"] == {"limit": 50}
    assert bare.call_args[1]["headers"] == {"Authorization": "Bearer k"}
    given_run, given = _run(_ok(_page([])), "--within-hours", "8760", "--limit", "200", "--cursor", "e1.abc")
    assert given.call_args[1]["params"] == {"limit": 200, "within_hours": 8760, "cursor": "e1.abc"}
    assert given_run.exit_code == 0, given_run.output
    smallest_run, smallest = _run(_ok(_page([])), "--within-hours", "1", "--limit", "1", "--cursor", "")
    assert smallest.call_args[1]["params"] == {"limit": 1, "within_hours": 1, "cursor": ""}
    assert smallest_run.exit_code == 0, smallest_run.output

    long_path = "/data/" + "deep/" * 60 + "end.md"
    items = [
        _file(source_path=long_path, expiring_chunk_count=12345, chunk_count=67890, overdue=True),
        _file(_OTHER_ID, earliest_expires_at="2026-07-16T23:59:59.999999Z"),
    ]
    result, _ = _run(_ok(_page(items, total=9, next_cursor="e1.next", within_hours=72)))
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [
        _HEADER,
        "-" * len(_HEADER),
        f"{_ID}  2026-07-15 10:00:00  12345 of 67890  overdue  {long_path}",
        f"{_OTHER_ID}  2026-07-16 23:59:59  2 of 3                   /data/notes.md",
        "Showing 2 of 9 files overdue or expiring within 72h.",
        "Next page: --cursor e1.next",
    ]

    last, _ = _run(_ok(_page([_file()], within_hours=5)))
    assert last.stdout.splitlines()[3:] == ["Showing 1 of 1 files overdue or expiring within 5h."]
    nothing, _ = _run(_ok(_page([], within_hours=7)))
    assert (nothing.exit_code, nothing.stdout) == (0, "No files are overdue or expiring within 7h.\n")
    empty_json, _ = _run(_ok(_page([])), "--json")
    assert (empty_json.exit_code, json.loads(empty_json.stdout)) == (0, _page([]))
    past_end, _ = _run(_ok(_page([], total=4)))
    assert past_end.stdout.splitlines() == [
        _HEADER,
        "-" * len(_HEADER),
        "Showing 0 of 4 files overdue or expiring within 24h.",
    ]


@pytest.mark.parametrize(
    "option", [("--within-hours", "0"), ("--within-hours", "8761"), ("--limit", "0"), ("--limit", "201")]
)
def test_documentExpiring_refusalsAndCleaning_outOfRange(option: tuple[str, str]) -> None:
    result, get = _run(_ok(_page([])), *option)
    assert (result.exit_code, result.stdout) == (2, "")
    assert option[0] in result.stderr
    get.assert_not_called()


def test_documentExpiring_refusalsAndCleaning() -> None:
    for name, line in (
        ("", "Error: the collection name cannot be empty."),
        ("a/b\x1b", "Collection 'a/b ' not found."),
    ):
        result, get = _run(_ok(_page([])), name=name)
        assert (result.exit_code, result.stdout, result.stderr.strip()) == (1, "", line)
        get.assert_not_called()

    for name, segment in (("..", "%2E%2E"), ("a?b#c", "a%3Fb%23c"), ("bad\udcff", "bad%3F")):
        _, get = _run(_ok(_page([])), name=name)
        assert get.call_args[0][0].endswith(f"/collections/{segment}/expiring")

    _, get = _run(_ok(_page([])), "--cursor", "e1.\udcff")
    assert get.call_args[1]["params"]["cursor"] == "e1.?"

    body = _page(
        [
            _file(
                "id\n1",
                source_path="/data/evil\nname\x1b[31m é 文.md",
                earliest_expires_at="2026-07-15T10:00\x1b00.000000Z",
            )
        ],
        total=2,
        next_cursor="e1.next\r\x1b",
    )
    text, _ = _run(_ok(body))
    assert text.exit_code == 0, text.output
    lines = text.stdout.splitlines()
    assert len(lines) == 5 and "\x1b" not in text.stdout
    assert lines[2] == f"{'id 1':<64}  2026-07-15 10:00 00  2 of 3                   /data/evil name [31m é 文.md"
    assert lines[4] == "Next page: --cursor e1.next  "

    as_json, _ = _run(_ok(body), "--json")
    assert as_json.exit_code == 0, as_json.output
    assert json.loads(as_json.stdout) == body
    assert not any(ch in as_json.stdout for ch in "\x1b\r")


def test_documentExpiring_errors() -> None:
    missing_window = [{"type": "missing", "loc": ["query", "within_hours"], "msg": "Field required", "input": None}]
    errors = (
        (httpx.Response(401), f"Error: {_BARE_401_MESSAGE}"),
        (httpx.Response(404, json={"detail": "Collection 'docs' not found"}), "Collection 'docs' not found."),
        (
            httpx.Response(422, json={"detail": "cursor is not an expiring-list marker\x1b"}),
            "Error: cursor is not an expiring-list marker",
        ),
        (httpx.Response(422, json={"detail": missing_window}), "Error: query.within_hours: Field required"),
        (
            httpx.Response(503, json={"detail": "service unavailable: metadata store could not be reached"}),
            "Error: service unavailable: metadata store could not be reached",
        ),
        (httpx.Response(500, text="boom\x1b"), "Error: boom"),
    )
    old_server = {"items": [{"doc_id": _ID, "chunk_id": f"{_ID}-000000"}], "next_cursor": None, "page_count": 1}
    bad_bodies: list[Any] = [
        [],
        old_server,
        {**_page([]), "within_hours": True},
        {**_page([]), "within_hours": "24"},
        {key: value for key, value in _page([]).items() if key != "within_hours"},
        {**_page([]), "total": False},
        {**_page([]), "next_cursor": 1},
        {**_page([]), "items": ["x"]},
        _page([_file(doc_id=1)]),
        _page([_file(source_path=None)]),
        _page([_file(earliest_expires_at=None)]),
        _page([_file(expiring_chunk_count=True)]),
        _page([_file(chunk_count="3")]),
        _page([_file(overdue=0)]),
    ]
    for mode in ((), ("--json",)):
        for response, line in errors:
            result, _ = _run(response, *mode)
            assert (result.exit_code, result.stdout, result.stderr.strip()) == (1, "", line)
        for response in [_ok(body) for body in bad_bodies] + [httpx.Response(200, text="<html>")]:
            result, _ = _run(response, *mode)
            assert (result.exit_code, result.stdout) == (1, ""), response.content
            assert result.stderr.startswith(_UNEXPECTED) and result.stderr.count("\n") == 1, response.content

        with server_reported_stopped(), patch(_GET, side_effect=httpx.ConnectError("refused")):
            result = CliRunner().invoke(document, ["expiring", "docs", "--api-key", "k", *mode])
        assert (result.exit_code, result.stdout, result.stderr.strip()) == (1, "", _SERVER_NOT_RUNNING_MSG.strip())
