"""A key an HTTP header cannot carry must never be echoed (httpx's ``Illegal header value`` prints it)."""

from __future__ import annotations

import pytest

from archon_search.cli._helpers import _resolve_api_key

_KEY = "s3cretkey0123"


@pytest.mark.parametrize("raw", [f"{_KEY}\n", f"{_KEY}\r\n", f"  {_KEY}\t"])
def test_resolveApiKey_stripsSurroundingWhitespace(raw: str) -> None:
    assert _resolve_api_key(raw) == _KEY


@pytest.mark.parametrize("raw", ["s3cret\nkey0123", "s3cret\x00key0123", "s3cret\x1bkey0123", "s3cret\x7fkey0123"])
def test_resolveApiKey_refusesNonPrintableWithoutEchoingIt(raw: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        _resolve_api_key(raw)

    captured = capsys.readouterr()
    assert exit_info.value.code == 1
    assert captured.out == ""
    assert captured.err == "Error: the API key holds a non-printable character, so it cannot be sent.\n"
