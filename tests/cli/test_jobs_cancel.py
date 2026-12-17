"""FE-4 (interface-parity 06-JOBCTL, C7, S33, S35, S36, S37): ``archon-search jobs cancel`` on the shared helpers."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

from archon_search.cli._helpers import (
    _BARE_401_MESSAGE,
    _DEFAULT_API_URL,
    _SERVER_NOT_RUNNING_MSG,
)
from archon_search.cli.jobs_cmd import jobs
from tests._cli_server_stub import server_reported_stopped

_DELETE = "archon_search.cli.jobs_cmd.httpx.delete"
_GET = "archon_search.cli.jobs_cmd.httpx.get"
_POLL_TO_END = "archon_search.cli.jobs_cmd._poll_job_to_end"
_LOAD_KEY = "archon_search.cli._helpers.load_key"
_UNEXPECTED = "Error: server returned unexpected response"
_JOB_ID = "11111111-2222-3333-4444-555555555555"


def _body(status: str = "CANCELLING", **extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "job_id": _JOB_ID,
        "job_type": "export",
        "status": status,
        "collection": "docs",
        "created_at": "2026-07-15T10:00:00Z",
        "updated_at": "2026-07-15T10:01:00Z",
        "progress": None,
        "error": None,
    }
    return {**base, **extra}


def _cancel(response: httpx.Response, *flags: str):
    with patch(_DELETE, return_value=response) as delete:
        result = CliRunner().invoke(jobs, ["cancel", _JOB_ID, *flags, "--api-key", "k"])
    return result, delete


def _already(status: str) -> str:
    return f"Job {_JOB_ID} already {status}."


@pytest.mark.parametrize(
    ("code", "status"),
    [(202, "CANCELLING"), (202, "RUNNING"), (200, "QUEUED"), (200, "CANCELLED")],
)
def test_cancel_prints_the_detail_alone_for_running_queued_cancelled_and_cancelling(code: int, status: str) -> None:
    result, delete = _cancel(httpx.Response(code, json=_body(status)))

    assert result.exit_code == 0
    assert result.stderr == ""
    assert _JOB_ID in result.stdout
    assert status in result.stdout
    assert "already" not in result.stdout
    assert delete.call_args.args[0] == f"{_DEFAULT_API_URL}/jobs/{_JOB_ID}"
    assert delete.call_args.kwargs["headers"] == {"Authorization": "Bearer k"}


@pytest.mark.parametrize("status", ["DONE", "FAILED", "FAILED_EXPIRED"])
def test_cancel_prints_the_already_line_first_for_done_failed_and_failed_expired(status: str) -> None:
    result, _ = _cancel(httpx.Response(200, json=_body(status, error="boom")))

    assert result.exit_code == 0
    assert result.stderr == ""
    lines = result.stdout.splitlines()
    assert lines[0] == _already(status)
    assert any(line.startswith("job_id") and _JOB_ID in line for line in lines[1:])
    assert any(line.startswith("status") and status in line for line in lines[1:])


@pytest.mark.parametrize(("code", "status"), [(200, "DONE"), (200, "CANCELLED"), (202, "CANCELLING")])
def test_cancel_json_prints_the_body_only_never_the_already_line(code: int, status: str) -> None:
    result, _ = _cancel(httpx.Response(code, json=_body(status)), "--json")

    assert result.exit_code == 0
    assert result.stderr == ""
    assert result.stdout == json.dumps(_body(status), indent=2, sort_keys=True) + "\n"
    assert "already" not in result.stdout


def test_cancel_never_prompts() -> None:
    with patch(_DELETE, return_value=httpx.Response(200, json=_body("DONE"))) as delete:
        result = CliRunner().invoke(jobs, ["cancel", _JOB_ID, "--api-key", "k"], input="")

    assert result.exit_code == 0
    assert "?" not in result.stdout
    assert "[y/N]" not in result.stdout
    delete.assert_called_once()


def test_cancel_409_404_422_500_401_and_unexpected_bodies_exit_1_with_one_stderr_message() -> None:
    missing, _ = _cancel(httpx.Response(404, json={"detail": "Job not found"}))
    assert missing.exit_code == 1
    assert missing.stdout == ""
    assert missing.stderr == f"Job {_JOB_ID} not found.\n"

    for code, detail in (
        (409, "a sync job cannot be cancelled"),
        (409, "a description job cannot be cancelled"),
        (409, "a running migration cannot be cancelled; it cannot stop safely"),
        (409, "a running community rebuild cannot be cancelled; it cannot stop safely"),
        (409, "a running metadata reindex cannot be cancelled; it cannot stop safely"),
        (422, "unprocessable"),
        (500, "internal error"),
    ):
        result, _ = _cancel(httpx.Response(code, json={"detail": detail}))
        assert result.exit_code == 1
        assert result.stdout == ""
        assert result.stderr == f"Error: {detail}\n"


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx.Response(401), f"Error: {_BARE_401_MESSAGE}"),
        (httpx.Response(200, json=["not", "an", "object"]), _UNEXPECTED + ": expected a JSON object"),
        (httpx.Response(202, text="<html>"), None),
        (httpx.Response(200, json={"status": ["x"]}), _UNEXPECTED + ": 'status' is missing or not text"),
        (httpx.Response(202, json={}), _UNEXPECTED + ": 'status' is missing or not text"),
    ],
    ids=["401", "non-object", "non-json", "unhashable-status", "empty-object"],
)
def test_cancel_bare_401_and_unexpected_bodies_exit_1_with_one_message(
    response: httpx.Response, expected: str | None, as_json: bool
) -> None:
    flags = ("--json",) if as_json else ()
    result, _ = _cancel(response, *flags)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1
    if expected is None:
        assert result.stderr.startswith(_UNEXPECTED + ": ")
    else:
        assert result.stderr == expected + "\n"


def test_cancel_with_a_stopped_server_and_a_missing_key_exit_1_with_one_message() -> None:
    with server_reported_stopped(), patch(_DELETE, side_effect=httpx.ConnectError("refused")):
        stopped = CliRunner().invoke(jobs, ["cancel", _JOB_ID, "--api-key", "k"])
    with patch(_LOAD_KEY, return_value=None), patch(_DELETE) as delete:
        no_key = CliRunner().invoke(jobs, ["cancel", _JOB_ID])

    assert stopped.exit_code == 1
    assert stopped.stdout == ""
    assert stopped.stderr.strip() == _SERVER_NOT_RUNNING_MSG.strip()
    assert no_key.exit_code == 1
    assert no_key.stdout == ""
    assert "No API key found. Pass --api-key" in no_key.stderr
    delete.assert_not_called()


def test_cancel_cleans_control_characters_in_text_mode_only() -> None:
    dirty = _body(
        "DONE",
        error="boom\x1b[31m\nforged: line",
        result={"note": "a\x07b"},
    )
    dirty["job_id"] = "id\x1b[2Jx"
    text, _ = _cancel(httpx.Response(200, json=dirty))

    assert text.exit_code == 0
    assert "\x1b" not in text.stdout
    assert "\x07" not in text.stdout
    assert text.stdout.splitlines()[0] == _already("DONE")
    assert "id [2Jx" in text.stdout
    assert "boom [31m forged: line" in text.stdout
    assert not any(line.startswith("forged:") for line in text.stdout.splitlines())

    dirty_status = _body("DONE\x07")
    status_text, _ = _cancel(httpx.Response(200, json=dirty_status))
    assert status_text.exit_code == 0
    assert "\x07" not in status_text.stdout

    as_json, _ = _cancel(httpx.Response(200, json=dirty), "--json")
    assert as_json.exit_code == 0
    assert json.loads(as_json.stdout) == dirty


@pytest.mark.parametrize("status", ["CANCELLED", "DONE", "FAILED", "FAILED_EXPIRED"])
@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_cancel_wait_exits_0_for_every_terminal_status_timeout_and_interrupt(status: str, as_json: bool) -> None:
    flags = ("--wait", *(("--json",) if as_json else ()), "--timeout", "30")
    with patch(_POLL_TO_END, return_value=_body(status, error="boom")) as poll:
        result, delete = _cancel(httpx.Response(202, json=_body()), *flags)

    assert result.exit_code == 0
    delete.assert_called_once()
    assert poll.call_args.args[0] == _JOB_ID
    assert poll.call_args.kwargs["timeout_seconds"] == 30
    assert "already" not in result.stdout
    if as_json:
        assert json.loads(result.stdout)["status"] == status
        assert poll.call_args.kwargs["echo"] is not None
    else:
        assert status in result.stdout
        assert poll.call_args.kwargs["echo"] is None


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_cancel_wait_timeout_and_interrupt_exit_0_with_nothing_on_stdout(as_json: bool) -> None:
    flags = ("--wait", *(("--json",) if as_json else ()))
    with patch(_POLL_TO_END, return_value={}):
        result, _ = _cancel(httpx.Response(202, json=_body()), *flags)

    assert result.exit_code == 0
    assert result.stdout == ""


def test_cancel_wait_polls_even_when_the_first_answer_is_already_terminal() -> None:
    with patch(_POLL_TO_END, return_value=_body("DONE")) as poll:
        result, _ = _cancel(httpx.Response(200, json=_body("DONE")), "--wait")

    assert result.exit_code == 0
    poll.assert_called_once()
    assert "already" not in result.stdout


def test_cancel_wait_json_progress_goes_to_stderr_and_the_body_to_stdout_through_the_real_poll_helper() -> None:
    cancelled = httpx.Response(200, json=_body("CANCELLED", progress={"phase": "export", "processed": 1, "total": 2}))
    with patch(_DELETE, return_value=httpx.Response(202, json=_body())), patch(_GET, return_value=cancelled):
        result = CliRunner().invoke(jobs, ["cancel", _JOB_ID, "--wait", "--json", "--api-key", "k"])

    assert result.exit_code == 0
    assert result.stderr == "export: 1/2\n"
    assert json.loads(result.stdout)["status"] == "CANCELLED"

    with patch(_DELETE, return_value=httpx.Response(202, json=_body())), patch(_GET, side_effect=KeyboardInterrupt):
        interrupted = CliRunner().invoke(jobs, ["cancel", _JOB_ID, "--wait", "--json", "--api-key", "k"])
    assert interrupted.exit_code == 0
    assert interrupted.stdout == ""
    assert interrupted.stderr == "Polling stopped — job continues on server\n"


def test_cancel_without_wait_makes_no_poll() -> None:
    with patch(_POLL_TO_END) as poll:
        result, _ = _cancel(httpx.Response(202, json=_body()))

    assert result.exit_code == 0
    poll.assert_not_called()
