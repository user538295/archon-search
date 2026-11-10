"""FE-4 (interface-parity 04-ROUTE, C7, C8, S16, S32): the read-timeout line and the run-again hint of ``route``."""

from __future__ import annotations

from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

from archon_search.cli.route import route

_POST = "archon_search.cli.route.httpx.post"
_PROBE = "archon_search.cli._helpers.httpx.get"
_HINT = "The server may still be loading models. Run again."
_STOP = f"No answer after 90 s. {_HINT}"
_NOT_RUNNING = "archon-search serve is not running. Start it first with: archon-search serve\n"


def test_route_read_timeout_prints_the_stop_line_from_the_constant_and_exits_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("archon_search.cli.route.CLI_ROUTE_REQUEST_TIMEOUT_SECONDS", 90.0)
    with patch(_POST, side_effect=httpx.ReadTimeout("slow")):
        result = CliRunner().invoke(route, ["q", "--api-key", "k"])

    assert result.exit_code == 1
    assert result.stderr == _STOP + "\n"


def test_route_504_prints_the_server_message_then_the_run_again_hint() -> None:
    answer = httpx.Response(504, json={"detail": "routing timed out"})
    with patch(_POST, return_value=answer):
        result = CliRunner().invoke(route, ["q", "--api-key", "k"])

    assert result.exit_code == 1
    assert result.stderr == f"Error: routing timed out\n{_HINT}\n"


def test_route_connect_timeout_still_means_the_server_is_not_running() -> None:
    with patch(_PROBE, side_effect=httpx.ConnectError("refused")), patch(
        _POST, side_effect=httpx.ConnectTimeout("dropped")
    ):
        result = CliRunner().invoke(route, ["q", "--api-key", "k", "--api-url", "http://h:1"])

    assert result.exit_code == 1
    assert result.stderr == _NOT_RUNNING
