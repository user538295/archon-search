"""Unit tests for ``archon-search collection remove`` CLI proxy (FE-8).

Tests:
- test_remove_sends_delete_exits_0: mocked 200 → exit 0, success message
- test_remove_nameSentAsOneSegment: the name is one encoded URL path segment (S23)
- test_remove_refusalPrintsServerReason: every refusal prints the server's detail (S24)
- test_remove_json: --json prints the REST body alone
- test_remove_force_option_no_longer_exists: --force absent from command options after conversion
"""
from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import httpx
import pytest
from _cli_server_stub import server_reported_stopped
from click.testing import CliRunner

from archon_search.cli.collection import collection


def _mock_response(status_code: int, body: dict | None = None, text: str = "") -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = body or {}
    resp.text = text or str(body or "")
    return resp


# ---------------------------------------------------------------------------
# test_remove_sends_delete_exits_0
# ---------------------------------------------------------------------------


def test_remove_sends_delete_exits_0() -> None:
    """Mocked 200 response → exit 0, success message printed."""
    runner = CliRunner()
    del_resp = _mock_response(200, {"name": "mycol", "deleted": True})

    with patch("archon_search.cli.collection.httpx.delete", return_value=del_resp) as mock_delete:
        result = runner.invoke(
            collection,
            ["remove", "mycol", "--api-url", "http://localhost:8765", "--api-key", "test-key"],
        )

    assert result.exit_code == 0, result.output
    assert "mycol" in result.output
    mock_delete.assert_called_once()
    call_url = mock_delete.call_args[0][0]
    assert "/collections/mycol" in call_url
    _, call_kwargs = mock_delete.call_args
    assert call_kwargs.get("headers", {}).get("Authorization") == "Bearer test-key"


# ---------------------------------------------------------------------------
# test_remove_nameSentAsOneSegment
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "segment"),
    [
        ("a#b", "a%23b"),
        ("a?b", "a%3Fb"),
        ("100%", "100%25"),
        ("my docs", "my%20docs"),
        ("..", "%2E%2E"),
        ("v1.2", "v1%2E2"),
        ("", None),
        ("a/b", None),
    ],
)
def test_remove_nameSentAsOneSegment(name: str, segment: str | None) -> None:
    resp = httpx.Response(200, json={"name": name, "deleted": True})

    with patch("archon_search.cli.collection.httpx.delete", return_value=resp) as mock_delete:
        result = CliRunner().invoke(
            collection, ["remove", name, "--api-url", "http://localhost:8765", "--api-key", "test-key"]
        )

    if segment is None:
        mock_delete.assert_not_called()
        assert (result.exit_code, result.stdout) == (1, "")
        assert len(result.stderr.splitlines()) == 1
    else:
        assert result.exit_code == 0, result.output
        assert mock_delete.call_args[0][0] == f"http://localhost:8765/collections/{segment}"


# ---------------------------------------------------------------------------
# test_remove_refusalPrintsServerReason
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "detail", "headers", "line"),
    [
        (403, "this operation requires an admin API key", {}, "Error: this operation requires an admin API key"),
        (404, "Collection 'mycol' not found", {}, "Error: Collection 'mycol' not found"),
        (409, "Collection 'mycol' is pinned-only", {}, "Error: Collection 'mycol' is pinned-only"),
        (500, "failed to drop\nthe collection", {}, "Error: failed to drop the collection"),
        (503, "a job is writing", {"Retry-After": "5"}, "Error: a job is writing (retry after 5s)"),
    ],
)
def test_remove_refusalPrintsServerReason(status: int, detail: str, headers: dict, line: str) -> None:
    resp = httpx.Response(status, json={"detail": detail}, headers=headers)

    with patch("archon_search.cli.collection.httpx.delete", return_value=resp):
        result = CliRunner().invoke(collection, ["remove", "mycol", "--api-key", "test-key"])

    assert (result.exit_code, result.stdout, result.stderr) == (1, "", line + "\n")


# ---------------------------------------------------------------------------
# test_remove_json
# ---------------------------------------------------------------------------


def test_remove_json() -> None:
    body = {"name": "mycol", "deleted": True}
    answers = [httpx.Response(200, json=body), httpx.Response(403, json={"detail": "no"})]

    with patch("archon_search.cli.collection.httpx.delete", side_effect=answers):
        args = ["remove", "mycol", "--json", "--api-key", "test-key"]
        done = CliRunner().invoke(collection, args)
        refused = CliRunner().invoke(collection, args)

    assert (done.exit_code, done.stderr) == (0, "")
    assert json.loads(done.stdout) == body
    assert (refused.exit_code, refused.stdout, refused.stderr) == (1, "", "Error: no\n")


# ---------------------------------------------------------------------------
# test_remove_force_option_no_longer_exists
# ---------------------------------------------------------------------------


def test_remove_force_option_no_longer_exists() -> None:
    """--force must not be a recognized option on the remove command after conversion."""
    runner = CliRunner()

    with patch("archon_search.cli.collection.httpx.delete", return_value=_mock_response(200)):
        result = runner.invoke(
            collection,
            ["remove", "mycol", "--force", "--api-key", "test-key"],
        )

    # Click returns exit_code 2 for unrecognized options
    assert result.exit_code == 2
    assert "no such option" in result.output.lower() or "Error" in result.output


# ---------------------------------------------------------------------------
# test_remove_server_not_running
# ---------------------------------------------------------------------------


def test_remove_server_not_running() -> None:
    """ConnectError → 'archon-search serve is not running. Start it first.', exit 1."""
    runner = CliRunner()

    with server_reported_stopped(), patch(
        "archon_search.cli.collection.httpx.delete",
        side_effect=httpx.ConnectError("Connection refused"),
    ):
        result = runner.invoke(
            collection,
            ["remove", "mycol", "--api-key", "test-key"],
        )

    assert result.exit_code == 1
    assert "not running" in result.output.lower()
    assert "start it first" in result.output.lower()


# ---------------------------------------------------------------------------
# test_remove_404_prints_not_found
# ---------------------------------------------------------------------------


def test_remove_404_prints_not_found() -> None:
    """404 response → 'collection not found' message, exit 1."""
    runner = CliRunner()
    del_resp = _mock_response(404, {"detail": "Collection 'mycol' not found"})

    with patch("archon_search.cli.collection.httpx.delete", return_value=del_resp):
        result = runner.invoke(
            collection,
            ["remove", "mycol", "--api-key", "test-key"],
        )

    assert result.exit_code == 1
    assert "mycol" in result.output
    assert "not found" in result.output.lower()


# ---------------------------------------------------------------------------
# test_remove_unexpected_status_code_prints_status_and_body
# ---------------------------------------------------------------------------


def test_remove_refusal_without_detail_prints_body() -> None:
    """A non-200 answer without a ``detail`` (a proxy's error page) → its body on stderr, exit 1."""
    runner = CliRunner()
    del_resp = _mock_response(500, text="internal server error")

    with patch("archon_search.cli.collection.httpx.delete", return_value=del_resp):
        result = runner.invoke(
            collection,
            ["remove", "mycol", "--api-key", "test-key"],
        )

    assert result.exit_code == 1
    combined = result.output
    assert "internal server error" in combined
