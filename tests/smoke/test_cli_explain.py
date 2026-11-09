"""Smoke tests for the wait notice and the abandon path of ``archon-search explain`` as a real subprocess (S40, S41, S55, S60).

A purpose-built fake ``/explain`` server (a slow answer and a never-answering one) proves the stderr notice and the
stop message; the real ``smoke_server`` with the session fake LLM held proves the server logs the disconnect when the
CLI is killed mid-call.

The stop message needs a real 155 s wait (``CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS`` is a plain float, so a subprocess
cannot shorten it), so that test runs only with ``ARCHON_SEARCH_RUN_EXPLAIN_STOP_SMOKE=1``; the shorter proof is the
integration test over a real socket.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from archon_search.constants import (
    CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS,
    CLI_WAIT_NOTICE_DELAY_SECONDS,
)
from tests._fake_model_server import FakeModelServer
from tests._threaded_http import serving_in_thread
from tests.smoke.conftest import SmokeServer

pytestmark = pytest.mark.xdist_group("smoke_e2e")

STOP_SMOKE_OPT_IN_ENV = "ARCHON_SEARCH_RUN_EXPLAIN_STOP_SMOKE"
_WAIT_NOTICE = "Still working. Explain can take 2 minutes or more on a cold start."
_STOP_MESSAGE = "No answer after 155 s. The server may still be loading models. Run again."
_DISCONNECT_LOG_LINE = "client disconnected from POST /explain: cancelling the request"
_CHAT_PATH = "/api/chat"
_QUERY = "hybrid retrieval"
_COLLECTION = "smoke"
_LOOPBACK = "127.0.0.1"
_SLOW_ANSWER_SECONDS = CLI_WAIT_NOTICE_DELAY_SECONDS + 2.0
_CLI_RUN_TIMEOUT_S = 120
_STOP_RUN_TIMEOUT_S = CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS + 60.0
_POLL_INTERVAL_S = 0.2
_CHAT_REQUEST_TIMEOUT_S = 60.0
_LOG_POLL_TIMEOUT_S = 30.0
_KILL_WAIT_S = 10.0
_HUNG_HANDLER_MAX_S = CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS + 30.0
_ANSWER = {
    "query": _QUERY,
    "collection": _COLLECTION,
    "results": [
        {
            "score": 0.5,
            "collection": _COLLECTION,
            "source_path": "fake/doc.txt",
            "text": "a fake answer",
            "breakdown": None,
        }
    ],
    "near_misses": [],
}


class _FakeExplainServer(ThreadingHTTPServer):
    """Answers ``POST /explain`` after ``delay_seconds``, or never (until ``stop`` is set) when ``delay_seconds`` is ``None``."""

    daemon_threads = True

    def __init__(self, delay_seconds: float | None) -> None:
        super().__init__((_LOOPBACK, 0), _ExplainHandler)
        self.delay_seconds = delay_seconds
        self.stop = threading.Event()

    def handle_error(self, request, client_address) -> None:
        # A client that gives up (the CLI at its timeout) resets the connection; anything else is a real handler bug.
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


class _ExplainHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _FakeExplainServer

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        delay = self.server.delay_seconds
        if self.path != "/explain":
            self._send(404, {"detail": "no route"})
        elif delay is None:
            self.server.stop.wait(_HUNG_HANDLER_MAX_S)
        else:
            self.server.stop.wait(delay)
            self._send(200, _ANSWER)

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
def fake_explain_server(request: pytest.FixtureRequest) -> Iterator[str]:
    """A fake ``/explain`` server whose answer delay is the test's ``request.param`` (``None`` = never answers)."""
    server = _FakeExplainServer(request.param)
    with serving_in_thread(server, name="fake-explain-server"):
        try:
            yield f"http://{_LOOPBACK}:{server.server_address[1]}"
        finally:
            server.stop.set()


def _explain_command(api_url: str, api_key: str, *flags: str) -> list[str]:
    return ["uv", "run", "archon-search", "explain", _QUERY, "--collection", _COLLECTION, "--api-url", api_url, "--api-key", api_key, *flags]


def _run_cli(command: list[str], *, timeout: float) -> subprocess.CompletedProcess[str]:
    """Run *command* and wait; on a timeout kill the whole process group (``uv run`` starts the CLI as a child)."""
    with subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            raise
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


@pytest.mark.parametrize("fake_explain_server", [_SLOW_ANSWER_SECONDS], indirect=True)
def test_e2e_explain_cli_prints_the_wait_notice_for_a_slow_answer(fake_explain_server: str) -> None:
    """A slow answer (notice delay plus 2 s): the one-line notice is on stderr, the answer on stdout, exit 0 (S55, S40)."""
    completed = _run_cli(_explain_command(fake_explain_server, "fake-key"), timeout=_CLI_RUN_TIMEOUT_S)

    assert completed.returncode == 0, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
    assert completed.stderr.splitlines() == [_WAIT_NOTICE]
    assert "a fake answer" in completed.stdout


@pytest.mark.skipif(
    os.environ.get(STOP_SMOKE_OPT_IN_ENV) != "1",
    reason=f"a real {CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS:g} s wait; opt in with {STOP_SMOKE_OPT_IN_ENV}=1",
)
@pytest.mark.parametrize("fake_explain_server", [None], indirect=True)
def test_e2e_explain_cli_stop_message_against_a_hung_server(fake_explain_server: str) -> None:
    """A server that never answers: after the real read timeout the stop message is printed and the exit code is 1 (S41, S55)."""
    completed = _run_cli(_explain_command(fake_explain_server, "fake-key"), timeout=_STOP_RUN_TIMEOUT_S)

    assert completed.returncode == 1, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
    assert completed.stdout == ""
    assert completed.stderr.splitlines() == [_WAIT_NOTICE, _STOP_MESSAGE]


def _wait_for(condition: Callable[[], bool], *, timeout: float, what: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(_POLL_INTERVAL_S)
    pytest.fail(f"timed out after {timeout:g} s waiting for {what}")


def _log_text(data_dir: Path) -> str:
    log = data_dir / "logs" / "archon-search.log"
    return log.read_text(errors="replace") if log.exists() else ""


def test_e2e_explain_server_logs_the_disconnect_when_the_cli_is_killed(
    smoke_server: SmokeServer, smoke_fake_llm: FakeModelServer
) -> None:
    """With the fake LLM held, ``explain --hyde`` parks on the model call; killing the CLI makes the server log the disconnect (S60)."""
    chats_before = len(smoke_fake_llm.requests_to(_CHAT_PATH))
    disconnects_before = _log_text(smoke_server.data_dir).count(_DISCONNECT_LOG_LINE)
    cli: subprocess.Popen[str] | None = None
    try:
        smoke_fake_llm.hold()
        # ``uv run`` starts the CLI as a child, so the whole process group is killed, not just ``uv``.
        cli = subprocess.Popen(
            _explain_command(smoke_server.base_url, smoke_server.api_key, "--hyde"),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        running = cli
        _wait_for(
            lambda: len(smoke_fake_llm.requests_to(_CHAT_PATH)) > chats_before or running.poll() is not None,
            timeout=_CHAT_REQUEST_TIMEOUT_S,
            what=f"the server to request {_CHAT_PATH} (HyDE)",
        )
        assert cli.poll() is None, f"the CLI exited early: {cli.returncode} {cli.stderr.read() if cli.stderr else ''!r}"
        os.killpg(cli.pid, signal.SIGKILL)
        cli.wait(timeout=_KILL_WAIT_S)
        _wait_for(
            lambda: _log_text(smoke_server.data_dir).count(_DISCONNECT_LOG_LINE) > disconnects_before,
            timeout=_LOG_POLL_TIMEOUT_S,
            what=f"the log line {_DISCONNECT_LOG_LINE!r}",
        )
    finally:
        smoke_fake_llm.release()  # the fake LLM is session-scoped: a held gate would stall every later test
        if cli is not None:
            if cli.poll() is None:
                os.killpg(cli.pid, signal.SIGKILL)
                cli.wait(timeout=_KILL_WAIT_S)
            if cli.stderr:
                cli.stderr.close()
