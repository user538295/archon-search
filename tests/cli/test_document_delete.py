"""FE-1 (interface-parity 11-DOCS, C5): ``archon-search document delete``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

from archon_search.cli._helpers import (
    _BARE_401_MESSAGE,
    _LOCK_WAITING_REQUEST_TIMEOUT_S,
    _SERVER_NOT_RUNNING_MSG,
)
from archon_search.cli.document import document
from tests._cli_server_stub import server_reported_stopped
from tests._cli_testclient_bridge import cli_against_app
from tests.integration.conftest import make_real_app
from tests.integration.test_list_documents_e2e import _chunks, _doc_id, _seed

_DELETE = "archon_search.cli.document.httpx.delete"
_UNEXPECTED = "Error: server returned unexpected response"
_ID = "a" * 64
_NOTE = "The file on disk is kept: a later sync or reindex can add the document again if it is still there."


def _delete(response: httpx.Response, *args: str, collection: str = "docs", doc_id: str = _ID):
    with patch(_DELETE, return_value=response) as delete:
        result = CliRunner().invoke(document, ["delete", collection, doc_id, *args, "--api-key", "k"])
    return result, delete


def _ok(body: Any) -> httpx.Response:
    return httpx.Response(200, json=body)


def test_documentDelete_textAndJson() -> None:
    result, delete = _delete(_ok({"deleted": 3}))
    assert result.exit_code == 0, result.output
    delete.assert_called_once_with(
        f"http://localhost:8765/collections/docs/documents/{_ID}",
        headers={"Authorization": "Bearer k"},
        timeout=_LOCK_WAITING_REQUEST_TIMEOUT_S,
    )
    assert result.stdout.splitlines() == [
        f"Deleted document {_ID} from collection 'docs' (chunks removed: 3).",
        _NOTE,
    ]
    assert result.stderr == ""

    dirty, _ = _delete(_ok({"deleted": 1}), collection="do\ncs", doc_id="ab\x1bcd")
    assert dirty.stdout.splitlines() == [
        "Deleted document ab cd from collection 'do cs' (chunks removed: 1).",
        _NOTE,
    ]

    as_json, _ = _delete(_ok({"deleted": 3}), "--json")
    assert (as_json.exit_code, as_json.stderr) == (0, "")
    assert json.loads(as_json.stdout) == {"deleted": 3}


def test_documentDelete_refusalsAndEncoding() -> None:
    for collection, doc_id, line in (
        ("", _ID, "Error: the collection name cannot be empty."),
        ("a/b\x1b", _ID, "Error: Collection 'a/b ' not found"),
        ("docs", "", "Error: Document not found"),
        ("docs", "a/b", "Error: Document not found"),
        ("", "a/b", "Error: Document not found"),
        ("a/b", "", "Error: Document not found"),
    ):
        result, delete = _delete(_ok({"deleted": 1}), collection=collection, doc_id=doc_id)
        assert (result.exit_code, result.stdout, result.stderr.strip()) == (1, "", line)
        delete.assert_not_called()

    for value, segment in (("..", "%2E%2E"), ("a?b#c", "a%3Fb%23c"), ("bad\udcff", "bad%3F")):
        _, delete = _delete(_ok({"deleted": 1}), collection=value, doc_id=value)
        assert delete.call_args[0][0].endswith(f"/collections/{segment}/documents/{segment}")


@pytest.mark.parametrize("flags", [(), ("--json",)])
def test_documentDelete_errors(flags: tuple[str, ...]) -> None:
    for response, line in (
        (httpx.Response(401), f"Error: {_BARE_401_MESSAGE}"),
        (httpx.Response(404, json={"detail": "Collection 'docs' not found"}), "Error: Collection 'docs' not found"),
        (httpx.Response(404, json={"detail": "Document not found\x1b"}), "Error: Document not found"),
        (
            httpx.Response(503, json={"detail": "collection is busy"}, headers={"Retry-After": "5"}),
            "Error: collection is busy (retry after 5s)",
        ),
        (httpx.Response(500, text="Internal Server Error"), "Error: Internal Server Error"),
        (httpx.Response(418), "Error: the server answered 418 without an error message."),
    ):
        result, _ = _delete(response, *flags)
        assert (result.exit_code, result.stdout, result.stderr) == (1, "", line + "\n")

    bad = [_ok(body) for body in ([], {}, {"deleted": "1"}, {"deleted": True}, {"deleted": 1.5}, {"deleted": None})]
    for response in [*bad, httpx.Response(200, text="<html>")]:
        result, _ = _delete(response, *flags)
        assert (result.exit_code, result.stdout) == (1, ""), response.content
        assert result.stderr.startswith(_UNEXPECTED) and result.stderr.count("\n") == 1, response.content

    with server_reported_stopped(), patch(_DELETE, side_effect=httpx.ConnectError("refused")):
        result = CliRunner().invoke(document, ["delete", "docs", _ID, *flags, "--api-key", "k"])
    assert (result.exit_code, result.stdout, result.stderr.strip()) == (1, "", _SERVER_NOT_RUNNING_MSG.strip())


@pytest.mark.integration
def test_documentDelete_againstTheApp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gone, kept = "/corpus/gone.md", "/corpus/kept.md"
    with make_real_app(tmp_path, monkeypatch) as (client, _config, key):
        _seed(client, "docs", [*_chunks(gone, 2), *_chunks(kept, 1)])
        with cli_against_app(client, key, monkeypatch) as cli:
            first = cli.invoke(document, ["delete", "docs", _doc_id(gone)])
            after = cli.invoke(document, ["list", "docs", "--json"])
            repeat = cli.invoke(document, ["delete", "docs", _doc_id(gone)])
            odd = [cli.invoke(document, ["delete", "docs", value]) for value in ("..", "?", "#", f"{_doc_id(kept)}?")]
            elsewhere = {
                value: cli.invoke(document, ["delete", value, _doc_id(kept)]) for value in ("..", "?", "#")
            }
            end = cli.invoke(document, ["list", "docs", "--json"])

    assert first.exit_code == 0, first.output
    assert "(chunks removed: 2)." in first.stdout
    assert [item["source_path"] for item in json.loads(after.stdout)["items"]] == [kept]
    for refused in (repeat, *odd):
        assert refused.exit_code == 1, refused.output
        assert "Error: Document not found" in refused.output
    for value, refused in elsewhere.items():
        assert refused.exit_code == 1, refused.output
        assert f"Error: Collection '{value}' not found" in refused.output
    assert json.loads(end.stdout) == json.loads(after.stdout)
