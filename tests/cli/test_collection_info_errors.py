"""``archon-search collection info``: every failure is one clean stderr line with exit 1 (roadmap S9, C5)."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import httpx
import pytest
from click.testing import CliRunner, Result

from archon_search.cli.collection import collection

_API_URL = "http://127.0.0.1:1"
_MODES = pytest.mark.parametrize("mode", [[], ["--json"]], ids=["text", "json"])


def _info(name: str, mode: list[str], **get: object) -> tuple[Result, MagicMock]:
    """``collection info`` over a patched ``httpx.get``: the result and the patch."""
    with patch("archon_search.cli.collection.httpx.get", **get) as sent:
        result = CliRunner().invoke(
            collection, ["info", name, "--api-url", _API_URL, "--api-key", "testkey", *mode]
        )
    return result, sent


@_MODES
@pytest.mark.parametrize(
    ("get", "expected"),
    [
        ({"side_effect": httpx.ConnectError("refused")}, "not running"),
        ({"side_effect": httpx.ReadError("cut\n\x1b[31moff")}, "Error contacting server: cut  [31moff"),
        ({"return_value": httpx.Response(500, text="Trace\r\n\x1b[31mboom")}, "Error: Trace   [31mboom"),
        ({"return_value": httpx.Response(500, json={"detail": "bad\nnews\x1b"})}, "Error: bad news"),
        ({"return_value": httpx.Response(200, json=["docs"])}, "expected a JSON object"),
        ({"return_value": httpx.Response(200, html="<html>\n<body>proxy</body>\n</html>")}, "unexpected response"),
    ],
    ids=["unreachable", "transport-error", "500-text", "500-detail", "non-object", "non-json"],
)
def test_info_failures_oneCleanLine(get: dict, expected: str, mode: list[str]) -> None:
    result, _ = _info("docs", mode, **get)

    assert (result.exit_code, result.stdout) == (1, ""), result.output
    assert len(result.stderr.splitlines()) == 1, result.stderr
    assert expected in result.stderr
    assert "\x1b" not in result.stderr


def test_info_invalidApiUrl_oneCleanLine() -> None:
    result = CliRunner().invoke(collection, ["info", "docs", "--api-url", "http://h:port", "--api-key", "k"])

    assert (result.exit_code, result.stdout) == (1, ""), result.output
    assert result.stderr.startswith("Error contacting server: ")
    assert len(result.stderr.splitlines()) == 1


def test_info_nonAsciiApiKey_oneCleanLine() -> None:
    result = CliRunner().invoke(collection, ["info", "docs", "--api-url", _API_URL, "--api-key", "kéy"])

    assert (result.exit_code, result.stdout) == (1, ""), result.output
    assert result.stderr == "Error: the API key holds a non-ASCII character, so it cannot be sent.\n"


@_MODES
def test_info_emptyName_refusedBeforeRequest(mode: list[str]) -> None:
    result, sent = _info("", mode)

    assert (result.exit_code, result.stderr) == (1, "Error: the collection name cannot be empty.\n")
    sent.assert_not_called()


def test_info_slashName_cleanedInTheNotFoundLine() -> None:
    result, sent = _info("a/b\n\x1b", [])

    assert (result.exit_code, result.stderr) == (1, "Collection 'a/b  ' not found.\n")
    sent.assert_not_called()
