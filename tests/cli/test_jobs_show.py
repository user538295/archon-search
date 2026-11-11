"""FE-3 (interface-parity 05-JOBS, C7, S7, S26, S27, S30): ``archon-search jobs show`` on the shared helpers."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

from archon_search.cli._helpers import _BARE_401_MESSAGE, _SERVER_NOT_RUNNING_MSG
from archon_search.cli.jobs_cmd import jobs
from tests._cli_server_stub import server_reported_stopped

_GET = "archon_search.cli.jobs_cmd.httpx.get"
_POLL_TO_END = "archon_search.cli.jobs_cmd._poll_job_to_end"
_POLL_JOB = "archon_search.cli.jobs_cmd._poll_job"
_UNEXPECTED = "Error: server returned unexpected response"
_JOB_ID = "11111111-2222-3333-4444-555555555555"


def _body(status: str = "DONE", **extra: Any) -> dict[str, Any]:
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


def _show(response: httpx.Response, *flags: str):
    with patch(_GET, return_value=response):
        return CliRunner().invoke(jobs, ["show", _JOB_ID, *flags, "--api-key", "k"])


@pytest.mark.parametrize(
    ("status", "exit_code"),
    [("DONE", 0), ("RUNNING", 0), ("FAILED", 1), ("FAILED_EXPIRED", 1), ("CANCELLED", 1)],
)
@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_show_matrix_of_done_failed_failed_expired_and_cancelled_in_text_and_json(
    status: str, exit_code: int, as_json: bool
) -> None:
    flags = ("--json",) if as_json else ()
    result = _show(httpx.Response(200, json=_body(status)), *flags)

    assert result.exit_code == exit_code
    assert result.stderr == ""
    if as_json:
        printed = json.loads(result.stdout)
        assert printed == _body(status)
        assert result.stdout == json.dumps(printed, indent=2, sort_keys=True) + "\n"
    else:
        assert status in result.stdout
        assert _JOB_ID in result.stdout


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_show_unknown_id_prints_not_found_on_stderr_and_exits_1(as_json: bool) -> None:
    flags = ("--json",) if as_json else ()
    result = _show(httpx.Response(404, json={"detail": "Job not found"}), *flags)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == f"Job {_JOB_ID} not found.\n"


def test_show_wait_json_stdout_holds_only_the_body_and_progress_goes_to_stderr() -> None:
    def fake_poll(*args: Any, echo: Any = None, **kwargs: Any) -> dict:
        assert echo is not None
        echo("export: 1/2")
        return _body("DONE")

    with patch(_POLL_TO_END, side_effect=fake_poll) as poll:
        result = CliRunner().invoke(jobs, ["show", _JOB_ID, "--wait", "--json", "--timeout", "30", "--api-key", "k"])

    assert result.exit_code == 0
    assert result.stderr == "export: 1/2\n"
    assert json.loads(result.stdout) == _body("DONE")
    assert result.stdout == json.dumps(_body("DONE"), indent=2, sort_keys=True) + "\n"
    assert poll.call_args.args[0] == _JOB_ID
    assert poll.call_args.args[:3] == (_JOB_ID, "http://localhost:8765", {"Authorization": "Bearer k"})
    assert poll.call_args.kwargs["timeout_seconds"] == 30


@pytest.mark.parametrize("status", ["FAILED", "FAILED_EXPIRED", "CANCELLED"])
def test_show_wait_json_prints_the_body_and_exits_1_for_a_failure_status(status: str) -> None:
    with patch(_POLL_TO_END, return_value=_body(status, error="boom")):
        result = CliRunner().invoke(jobs, ["show", _JOB_ID, "--wait", "--json", "--api-key", "k"])

    assert result.exit_code == 1
    assert json.loads(result.stdout)["status"] == status


def test_show_wait_json_prints_nothing_on_stdout_after_a_timeout_or_an_interrupt_and_exits_0() -> None:
    with patch(_POLL_TO_END, return_value={}):
        result = CliRunner().invoke(jobs, ["show", _JOB_ID, "--wait", "--json", "--api-key", "k"])

    assert result.exit_code == 0
    assert result.stdout == ""


def test_show_wait_text_keeps_poll_job_and_an_unknown_id_prints_the_shared_poll_error() -> None:
    with patch(_POLL_JOB, return_value=_body("DONE")) as poll:
        done = CliRunner().invoke(jobs, ["show", _JOB_ID, "--wait", "--api-key", "k"])
    assert done.exit_code == 0
    assert _JOB_ID in done.stdout
    poll.assert_called_once()

    with patch(_GET, return_value=httpx.Response(404, text="Job not found")):
        missing = CliRunner().invoke(jobs, ["show", _JOB_ID, "--wait", "--api-key", "k"])
    assert missing.exit_code == 1
    assert missing.stdout == ""
    assert "Error polling job: server returned 404: Job not found" in missing.stderr


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx.Response(401), f"Error: {_BARE_401_MESSAGE}"),
        (httpx.Response(422, json={"detail": "status must be one of X"}), "Error: status must be one of X"),
        (httpx.Response(500, json={"detail": "boom\x07x"}), "Error: boom x"),
        (httpx.Response(200, json=["not", "an", "object"]), _UNEXPECTED + ": expected a JSON object"),
        (httpx.Response(200, text="<html>"), None),
        (httpx.Response(200, json={"status": ["x"]}), _UNEXPECTED + ": 'status' is missing or not text"),
        (httpx.Response(200, json={}), _UNEXPECTED + ": 'status' is missing or not text"),
    ],
    ids=["401", "422", "500", "non-object-200", "non-json-200", "unhashable-status", "empty-object"],
)
def test_show_prints_one_stderr_message_for_a_401_a_stopped_server_a_422_and_a_non_object_200_body(
    response: httpx.Response, expected: str | None, as_json: bool
) -> None:
    flags = ("--json",) if as_json else ()
    result = _show(response, *flags)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1
    if expected is None:
        assert result.stderr.startswith(_UNEXPECTED + ": ")
    else:
        assert result.stderr == expected + "\n"


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_show_with_a_stopped_server_prints_one_stderr_message_and_exits_1(as_json: bool) -> None:
    flags = ("--json",) if as_json else ()
    with server_reported_stopped(), patch(_GET, side_effect=httpx.ConnectError("refused")):
        result = CliRunner().invoke(jobs, ["show", _JOB_ID, *flags, "--api-key", "k"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr.strip() == _SERVER_NOT_RUNNING_MSG.strip()


def test_show_wait_json_through_the_real_poll_helper_sends_progress_to_stderr_and_the_body_to_stdout() -> None:
    running = httpx.Response(200, json=_body("DONE", progress={"phase": "export", "processed": 1, "total": 2}))
    with patch(_GET, return_value=running):
        result = CliRunner().invoke(jobs, ["show", _JOB_ID, "--wait", "--json", "--api-key", "k"])

    assert result.exit_code == 0
    assert result.stderr == "export: 1/2\n"
    assert json.loads(result.stdout)["status"] == "DONE"


def test_show_wait_json_through_the_real_poll_helper_prints_the_interrupt_line_on_stderr_only() -> None:
    with patch(_GET, side_effect=KeyboardInterrupt):
        result = CliRunner().invoke(jobs, ["show", _JOB_ID, "--wait", "--json", "--api-key", "k"])

    assert result.exit_code == 0
    assert result.stdout == ""
    assert result.stderr == "Polling stopped — job continues on server\n"


def test_show_wait_json_on_an_unknown_id_prints_the_shared_poll_error_and_exits_1() -> None:
    with patch(_GET, return_value=httpx.Response(404, text="Job not found")):
        result = CliRunner().invoke(jobs, ["show", _JOB_ID, "--wait", "--json", "--api-key", "k"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "Error polling job: server returned 404: Job not found" in result.stderr
