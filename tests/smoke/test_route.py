"""Smoke tests: ``archon-search route`` run as a real subprocess against a real server (S29, S30).

``smoke_server`` (``tests/smoke/conftest.py``) runs a real ``archon-search serve`` subprocess. Other smoke modules leave
their own collections in the namespace, so the tests derive every expected line from the ``--json`` run and never assert
a fixed winner, order or null-versus-block.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from archon_search.constants import CLI_ROUTE_REQUEST_TIMEOUT_SECONDS
from tests._threaded_http import serving_in_thread
from tests.smoke.conftest import SmokeServer
from tests.smoke.test_cli_explain import _run_cli
from tests.smoke.test_cli_search import _ESCAPE_CHARACTER

pytestmark = pytest.mark.xdist_group("smoke_e2e")

_QUERY = "hybrid retrieval reranker"
#: Above the CLI's own request timeout, so a hung server surfaces as the CLI's stop message, not a subprocess kill.
_CLI_RUN_TIMEOUT_S = CLI_ROUTE_REQUEST_TIMEOUT_SECONDS + 60.0
_HTTP_TIMEOUT_S = CLI_ROUTE_REQUEST_TIMEOUT_SECONDS
_RESPONSE_KEYS = {"pre_context", "pinned_names", "routable_names", "decomposer_invoked"}
_INDENT = "  "  # cli/route.py ``_INDENT``
_PINNED_HEADING = "Pinned:"  # cli/route.py ``_PINNED_HEADING``
_ROUTABLE_HEADING = "Routable:"  # cli/route.py ``_ROUTABLE_HEADING``
_NOTE_PREFIX = "Note: "  # both null-``pre_context`` notes of cli/route.py start with it


def _warm_up(smoke_server: SmokeServer) -> None:
    """One REST route call first: no cold-embedder or cold-router state may skew the CLI runs."""
    response = httpx.post(
        f"{smoke_server.base_url}/route",
        json={"query": _QUERY},
        headers={"Authorization": f"Bearer {smoke_server.api_key}"},
        timeout=_HTTP_TIMEOUT_S,
    )
    assert response.status_code == 200, response.text


def _route(smoke_server: SmokeServer, *extra: str) -> subprocess.CompletedProcess[str]:
    command = [
        "uv",
        "run",
        "archon-search",
        "route",
        _QUERY,
        "--api-url",
        smoke_server.base_url,
        "--api-key",
        smoke_server.api_key,
        *extra,
    ]
    return _run_cli(command, timeout=_CLI_RUN_TIMEOUT_S)


def test_e2e_route_cli_human_mode_exits_zero_with_clean_output(smoke_server: SmokeServer) -> None:
    """Exit 0, empty stderr, no ANSI escape; every name line comes from the ``--json`` run; the null note iff null."""
    _warm_up(smoke_server)
    human = _route(smoke_server)
    as_json = _route(smoke_server, "--json")

    assert human.returncode == 0, f"stdout={human.stdout!r} stderr={human.stderr!r}"
    assert as_json.returncode == 0, f"stdout={as_json.stdout!r} stderr={as_json.stderr!r}"
    payload = json.loads(as_json.stdout)

    lines = human.stdout.splitlines()
    name_lines = [line for line in lines if line.startswith(_INDENT)]
    expected_names = [f"{_INDENT}{name}" for name in payload["pinned_names"] + payload["routable_names"]]
    assert name_lines == expected_names
    assert lines[0] == _PINNED_HEADING
    assert lines.index(_ROUTABLE_HEADING) == 1 + len(payload["pinned_names"])
    notes = [line for line in lines if line.startswith(_NOTE_PREFIX)]
    assert len(notes) == (1 if payload["pre_context"] is None else 0)
    assert len(lines) == 2 + len(expected_names) + len(notes)

    assert human.stderr == ""
    assert _ESCAPE_CHARACTER not in human.stdout
    assert _ESCAPE_CHARACTER not in as_json.stdout


def test_e2e_route_cli_json_stdout_parses_and_has_the_four_fields(smoke_server: SmokeServer) -> None:
    """``--json`` stdout is one JSON object with exactly the four REST keys; the smoke config pins nothing."""
    _warm_up(smoke_server)
    as_json = _route(smoke_server, "--json")

    assert as_json.returncode == 0, f"stdout={as_json.stdout!r} stderr={as_json.stderr!r}"
    assert as_json.stderr == ""
    payload = json.loads(as_json.stdout)
    assert set(payload) == _RESPONSE_KEYS
    assert payload["pinned_names"] == []
    assert isinstance(payload["routable_names"], list)


_LOOPBACK = "127.0.0.1"
_HUNG_HANDLER_SLACK_S = 30.0
_HUNG_HANDLER_MAX_S = CLI_ROUTE_REQUEST_TIMEOUT_SECONDS + _HUNG_HANDLER_SLACK_S
_RUN_AGAIN_HINT = "The server may still be loading models. Run again."  # cli/route.py ``_RUN_AGAIN_HINT``
_READ_TIMEOUT_LINE = f"No answer after {CLI_ROUTE_REQUEST_TIMEOUT_SECONDS:g} s. {_RUN_AGAIN_HINT}"
_TIMED_OUT_DETAIL = "routing timed out"
_GATEWAY_TIMEOUT_STATUS = 504


class _FakeRouteServer(ThreadingHTTPServer):
    """Answers ``POST /route`` with 504 at once, or never (until ``stop`` is set) when ``hang`` is true."""

    daemon_threads = True

    def __init__(self, *, hang: bool) -> None:
        super().__init__((_LOOPBACK, 0), _RouteHandler)
        self.hang = hang
        self.stop = threading.Event()

    def handle_error(self, request, client_address) -> None:
        # A client that gives up (the CLI at its timeout) resets the connection; anything else is a real handler bug.
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


class _RouteHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _FakeRouteServer

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        if self.path != "/route":
            self._send(404, {"detail": "no route"})
        elif self.server.hang:
            self.server.stop.wait(_HUNG_HANDLER_MAX_S)
        else:
            self._send(_GATEWAY_TIMEOUT_STATUS, {"detail": _TIMED_OUT_DETAIL})

    def _send(self, status: int, body: dict) -> None:
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture
def fake_route_server(request: pytest.FixtureRequest) -> Iterator[str]:
    """A fake ``/route`` server; ``request.param`` is ``True`` for one that never answers, ``False`` for an instant 504."""
    server = _FakeRouteServer(hang=request.param)
    with serving_in_thread(server, name="fake-route-server"):
        try:
            yield f"http://{_LOOPBACK}:{server.server_address[1]}"
        finally:
            server.stop.set()


def _route_against(api_url: str) -> subprocess.CompletedProcess[str]:
    command = ["uv", "run", "archon-search", "route", _QUERY, "--api-url", api_url, "--api-key", "fake-key"]
    return _run_cli(command, timeout=_CLI_RUN_TIMEOUT_S)


@pytest.mark.parametrize("fake_route_server", [True], indirect=True)
def test_e2e_route_cli_prints_the_read_timeout_line_against_a_hung_server(fake_route_server: str) -> None:
    """A server that never answers: after the real 35 s read timeout, the stop line with the hint, exit 1 (S32)."""
    completed = _route_against(fake_route_server)

    assert completed.returncode == 1, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
    assert completed.stdout == ""
    assert completed.stderr.splitlines() == [_READ_TIMEOUT_LINE]


@pytest.mark.parametrize("fake_route_server", [False], indirect=True)
def test_e2e_route_cli_prints_the_server_504_message_and_the_hint(fake_route_server: str) -> None:
    """A 504 answer: the server's message, then the run-again hint, exit 1 (S16, S32)."""
    completed = _route_against(fake_route_server)

    assert completed.returncode == 1, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
    assert completed.stdout == ""
    assert completed.stderr.splitlines() == [f"Error: {_TIMED_OUT_DETAIL}", _RUN_AGAIN_HINT]
