"""FE-4 (interface-parity 03-EXPL, C8, S40, S41): the wait notice and the read-timeout stop message of ``explain``.

The notice delay is patched small on ``archon_search.constants``, which the helper reads at call time.
"""

from __future__ import annotations

import threading
import time
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

from archon_search import constants
from archon_search.cli._helpers import _wait_notice
from archon_search.cli.explain import explain

_POST = "archon_search.cli.explain.httpx.post"
_PROBE = "archon_search.cli._helpers.httpx.get"
_NOTICE = "Still working. Explain can take 2 minutes or more on a cold start."
_STOP = "No answer after 155 s. The server may still be loading models. Run again."
_NOT_RUNNING = "archon-search serve is not running. Start it first with: archon-search serve\n"
_DELAY = 0.05
_PAST_DELAY = 0.4


@pytest.fixture
def small_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(constants, "CLI_WAIT_NOTICE_DELAY_SECONDS", _DELAY)


def test_wait_notice_prints_once_after_the_delay_and_not_on_a_fast_answer(
    small_delay: None, capsys: pytest.CaptureFixture[str]
) -> None:
    with _wait_notice("slow"):
        time.sleep(_PAST_DELAY)
    with _wait_notice("fast"):
        pass
    time.sleep(_PAST_DELAY)

    captured = capsys.readouterr()
    assert captured.err == "slow\n"
    assert captured.out == ""


def _normal() -> None:
    return None


def _raise(exc: BaseException):
    def run() -> None:
        raise exc

    return run


@pytest.mark.parametrize(
    "body",
    [_normal, _raise(SystemExit(1)), _raise(KeyboardInterrupt()), _raise(RuntimeError("boom"))],
    ids=["return", "system-exit", "keyboard-interrupt", "exception"],
)
def test_wait_notice_never_prints_after_exit_on_every_path(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], body
) -> None:
    monkeypatch.setattr(constants, "CLI_WAIT_NOTICE_DELAY_SECONDS", _PAST_DELAY / 2)

    try:
        with _wait_notice("late"):
            body()
    except (SystemExit, KeyboardInterrupt, RuntimeError):
        pass
    time.sleep(_PAST_DELAY)

    assert capsys.readouterr().err == ""


def test_wait_notice_in_flight_at_exit_finishes_before_the_block_returns(
    small_delay: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []
    started = threading.Event()

    def slow_echo(*_args, **_kwargs) -> None:
        started.set()
        time.sleep(_DELAY * 4)
        events.append("printed")

    monkeypatch.setattr("archon_search.cli._helpers.click.echo", slow_echo)

    with _wait_notice("late"):
        assert started.wait(_PAST_DELAY)
    events.append("returned")

    assert events == ["printed", "returned"]


def test_explain_read_timeout_prints_the_stop_message_from_the_constant_and_exits_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("archon_search.cli.explain.CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS", 90.0)
    with patch(_POST, side_effect=httpx.ReadTimeout("slow")):
        timed_out = CliRunner().invoke(explain, ["q", "--api-key", "k"])
    with patch(_PROBE, side_effect=httpx.ConnectError("refused")), patch(
        _POST, side_effect=httpx.ConnectTimeout("dropped")
    ):
        connect = CliRunner().invoke(explain, ["q", "--api-key", "k", "--api-url", "http://h:1"])

    assert timed_out.exit_code == 1
    assert timed_out.stderr == _STOP.replace("155", "90") + "\n"
    assert connect.exit_code == 1
    assert connect.stderr == _NOT_RUNNING


def test_explain_prints_the_wait_notice_on_stderr_only_for_a_slow_answer(small_delay: None) -> None:
    ok = httpx.Response(200, json={"rerank": True, "routing": None, "collection": "d", "acl_filtered": False,
                                   "results": [], "near_misses": [], "excluded_collections": []})

    def slow(*_args, **_kwargs) -> httpx.Response:
        time.sleep(_PAST_DELAY)
        return ok

    with patch(_POST, side_effect=slow):
        result = CliRunner().invoke(explain, ["q", "--api-key", "k", "--json"])

    assert result.exit_code == 0, result.output
    assert result.stderr == _NOTICE + "\n"
    assert _NOTICE not in result.stdout
