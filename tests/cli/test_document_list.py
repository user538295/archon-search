"""FE-1 (interface-parity 10-DOCS, C5): ``archon-search document list``."""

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
_HEADER = f"{'ID':<64}  {'CHUNKS':<6}  {'INDEXED':<19}  PATH"


def _doc(doc_id: str = _ID, **extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "doc_id": doc_id,
        "source_path": "/data/notes.md",
        "chunk_count": 3,
        "indexed_at": "2026-07-15T10:00:00.123456+00:00",
        "scopes": [],
    }
    return {**base, **extra}


def _page(items: list[dict[str, Any]], total: int | None = None, next_cursor: str | None = None) -> dict[str, Any]:
    return {"items": items, "next_cursor": next_cursor, "total": len(items) if total is None else total}


def _list(response: httpx.Response, *args: str, name: str = "docs"):
    with patch(_GET, return_value=response) as get:
        result = CliRunner().invoke(document, ["list", name, *args, "--api-key", "k"])
    return result, get


def _ok(body: Any) -> httpx.Response:
    return httpx.Response(200, json=body)


def test_documentList_textOutput() -> None:
    _, bare = _list(_ok(_page([])))
    assert bare.call_args[0][0] == "http://localhost:8765/collections/docs/documents"
    assert bare.call_args[1]["params"] == {"limit": 50}
    assert bare.call_args[1]["headers"] == {"Authorization": "Bearer k"}
    _, given = _list(_ok(_page([])), "--limit", "7", "--cursor", "d1.abc")
    assert given.call_args[1]["params"] == {"limit": 7, "cursor": "d1.abc"}
    _, largest = _list(_ok(_page([])), "--limit", "200")
    assert largest.call_args[1]["params"] == {"limit": 200}
    _, empty_cursor = _list(_ok(_page([])), "--cursor", "")
    assert empty_cursor.call_args[1]["params"] == {"limit": 50, "cursor": ""}

    long_path = "/data/" + "deep/" * 60 + "end.md"
    items = [
        _doc(source_path=long_path, scopes=["a", "b"]),
        _doc(_OTHER_ID, source_path="/data/evil\nname\x1b[31m.md", chunk_count=12, scopes=["x\ry"]),
    ]
    result, _ = _list(_ok(_page(items, total=9, next_cursor="d1.next\x1b")))
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [
        _HEADER,
        "-" * len(_HEADER),
        f"{_ID}  3       2026-07-15 10:00:00  {long_path}  scopes=a,b",
        f"{_OTHER_ID}  12      2026-07-15 10:00:00  /data/evil name [31m.md  scopes=x y",
        "Showing 2 of 9 documents.",
        "Next page: --cursor d1.next ",
    ]

    plain, _ = _list(_ok(_page([_doc()])))
    assert plain.stdout.splitlines()[2:] == [
        f"{_ID}  3       2026-07-15 10:00:00  /data/notes.md",
        "Showing 1 of 1 documents.",
    ]

    none_at_all, _ = _list(_ok(_page([])))
    assert (none_at_all.exit_code, none_at_all.stdout) == (0, "No documents found.\n")
    past_end, _ = _list(_ok(_page([], total=4)))
    assert past_end.stdout.splitlines() == [_HEADER, "-" * len(_HEADER), "Showing 0 of 4 documents."]


@pytest.mark.parametrize("limit", ["0", "201"])
def test_documentList_refusalsAndErrors_limit(limit: str) -> None:
    result, get = _list(_ok(_page([])), "--limit", limit)
    assert result.exit_code == 2
    get.assert_not_called()


def test_documentList_refusalsAndErrors() -> None:
    for name, line in (
        ("", "Error: the collection name cannot be empty."),
        ("a/b\x1b", "Collection 'a/b ' not found."),
    ):
        result, get = _list(_ok(_page([])), name=name)
        assert (result.exit_code, result.stdout, result.stderr.strip()) == (1, "", line)
        get.assert_not_called()

    for name, segment in (("..", "%2E%2E"), ("a?b#c", "a%3Fb%23c"), ("bad\udcff", "bad%3F")):
        _, get = _list(_ok(_page([])), name=name)
        assert get.call_args[0][0].endswith(f"/collections/{segment}/documents")

    _, get = _list(_ok(_page([])), "--cursor", "d1.\udcff")
    assert get.call_args[1]["params"]["cursor"] == "d1.?"

    for response, line in (
        (httpx.Response(401), f"Error: {_BARE_401_MESSAGE}"),
        (httpx.Response(404, json={"detail": "Collection 'docs' not found"}), "Collection 'docs' not found."),
        (httpx.Response(422, json={"detail": "cursor is not a marker\x1b"}), "Error: cursor is not a marker"),
        (httpx.Response(503, json={"detail": "service unavailable: metadata store could not be reached"}),
         "Error: service unavailable: metadata store could not be reached"),
        (httpx.Response(500, text="boom"), "Error: boom"),
    ):
        result, _ = _list(response)
        assert (result.exit_code, result.stdout, result.stderr.strip()) == (1, "", line)

    bad_bodies: list[Any] = [
        [],
        {"next_cursor": None, "total": 0},
        _page(["x"]),  # type: ignore[list-item]
        _page([_doc(doc_id=1)]),
        _page([_doc(source_path=None)]),
        _page([_doc(indexed_at=None)]),
        _page([_doc(chunk_count=True)]),
        _page([_doc(chunk_count="3")]),
        _page([_doc(scopes=None)]),
        _page([_doc(scopes=[1])]),
        {"items": [], "next_cursor": None, "total": False},
        {"items": [], "total": 0},
        {"items": [], "next_cursor": 1, "total": 0},
    ]
    for response in [_ok(body) for body in bad_bodies] + [httpx.Response(200, text="<html>")]:
        result, _ = _list(response)
        assert (result.exit_code, result.stdout) == (1, ""), response.content
        assert result.stderr.startswith(_UNEXPECTED) and result.stderr.count("\n") == 1, response.content

    with server_reported_stopped(), patch(_GET, side_effect=httpx.ConnectError("refused")):
        result = CliRunner().invoke(document, ["list", "docs", "--api-key", "k"])
    assert (result.exit_code, result.stdout, result.stderr.strip()) == (1, "", _SERVER_NOT_RUNNING_MSG.strip())


def test_documentList_json() -> None:
    body = _page([_doc(source_path="/data/\x1b.md", scopes=["a"])], total=2, next_cursor="d1.n")
    result, _ = _list(_ok(body), "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == body
    assert "\x1b" not in result.stdout

    empty, _ = _list(_ok(_page([])), "--json")
    assert json.loads(empty.stdout) == _page([])

    for response in (
        httpx.Response(401),
        httpx.Response(404, json={"detail": "nope"}),
        httpx.Response(503, json={"detail": "down"}),
        _ok({"items": []}),
    ):
        failed, _ = _list(response, "--json")
        assert (failed.exit_code, failed.stdout) == (1, "")
        assert failed.stderr.strip()
