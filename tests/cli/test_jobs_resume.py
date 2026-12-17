"""FE-1 (interface-parity 06-JOBCTL, C7, S32, S34, S36, S37): ``archon-search jobs resume`` on the shared helpers."""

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

_POST = "archon_search.cli.jobs_cmd.httpx.post"
_GET = "archon_search.cli.jobs_cmd.httpx.get"
_POLL_TO_END = "archon_search.cli.jobs_cmd._poll_job_to_end"
_LOAD_KEY = "archon_search.cli._helpers.load_key"
_UNEXPECTED = "Error: server returned unexpected response"
_JOB_ID = "11111111-2222-3333-4444-555555555555"


def _body(status: str = "QUEUED", **extra: Any) -> dict[str, Any]:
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


def _resume(response: httpx.Response, *flags: str):
    with patch(_POST, return_value=response) as post:
        result = CliRunner().invoke(jobs, ["resume", _JOB_ID, *flags, "--api-key", "k"])
    return result, post


@pytest.mark.parametrize("code", [202, 200])
def test_resume_text_and_json_output_on_202_and_200(code: int) -> None:
    text, post = _resume(httpx.Response(code, json=_body()))
    assert text.exit_code == 0
    assert text.stderr == ""
    assert _JOB_ID in text.stdout
    assert "QUEUED" in text.stdout
    assert post.call_args.args[0] == f"{_DEFAULT_API_URL}/jobs/{_JOB_ID}/resume"
    assert post.call_args.kwargs["headers"] == {"Authorization": "Bearer k"}

    as_json, _ = _resume(httpx.Response(code, json=_body()), "--json")
    assert as_json.exit_code == 0
    assert as_json.stderr == ""
    assert as_json.stdout == json.dumps(_body(), indent=2, sort_keys=True) + "\n"


def test_resume_404_prints_job_not_found_and_409_422_500_print_the_server_detail_exit_1() -> None:
    missing, _ = _resume(httpx.Response(404, json={"detail": "Job not found"}))
    assert missing.exit_code == 1
    assert missing.stdout == ""
    assert missing.stderr == f"Job {_JOB_ID} not found.\n"

    for code, detail in (
        (409, "Job is not FAILED: it is DONE"),
        (422, "source archive not found"),
        (500, "internal error"),
    ):
        result, _ = _resume(httpx.Response(code, json={"detail": detail}))
        assert result.exit_code == 1
        assert result.stdout == ""
        assert result.stderr == f"Error: {detail}\n"


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx.Response(401), f"Error: {_BARE_401_MESSAGE}"),
        (httpx.Response(202, json=["not", "an", "object"]), _UNEXPECTED + ": expected a JSON object"),
        (httpx.Response(202, text="<html>"), None),
        (httpx.Response(200, json={"status": ["x"]}), _UNEXPECTED + ": 'status' is missing or not text"),
        (httpx.Response(202, json={}), _UNEXPECTED + ": 'status' is missing or not text"),
    ],
    ids=["401", "non-object", "non-json", "unhashable-status", "empty-object"],
)
def test_resume_bare_401_stopped_server_missing_key_and_unexpected_bodies_exit_1_with_one_message(
    response: httpx.Response, expected: str | None, as_json: bool
) -> None:
    flags = ("--json",) if as_json else ()
    result, _ = _resume(response, *flags)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1
    if expected is None:
        assert result.stderr.startswith(_UNEXPECTED + ": ")
    else:
        assert result.stderr == expected + "\n"


def test_resume_with_a_stopped_server_and_a_missing_key_exit_1_with_one_message() -> None:
    with server_reported_stopped(), patch(_POST, side_effect=httpx.ConnectError("refused")):
        stopped = CliRunner().invoke(jobs, ["resume", _JOB_ID, "--api-key", "k"])
    with patch(_LOAD_KEY, return_value=None), patch(_POST) as post:
        no_key = CliRunner().invoke(jobs, ["resume", _JOB_ID])

    assert stopped.exit_code == 1
    assert stopped.stdout == ""
    assert stopped.stderr.strip() == _SERVER_NOT_RUNNING_MSG.strip()
    assert no_key.exit_code == 1
    assert no_key.stdout == ""
    assert "No API key found. Pass --api-key" in no_key.stderr
    post.assert_not_called()


def test_resume_cleans_control_characters_in_text_mode_but_not_in_json() -> None:
    dirty = _body(
        "FAILED\x07",
        error="boom\x1b[31m\nforged: line",
        result={"note": "a\x07b"},
    )
    dirty["job_id"] = "id\x1b[2Jx"
    text, _ = _resume(httpx.Response(202, json=dirty))

    assert text.exit_code == 0
    assert "\x1b" not in text.stdout
    assert "\x07" not in text.stdout
    assert "boom [31m forged: line" in text.stdout
    assert "id [2Jx" in text.stdout
    assert not any(line.startswith("forged:") for line in text.stdout.splitlines())

    as_json, _ = _resume(httpx.Response(202, json=dirty), "--json")
    assert as_json.exit_code == 0
    assert json.loads(as_json.stdout) == dirty


@pytest.mark.parametrize(
    ("status", "exit_code"),
    [("DONE", 0), ("FAILED", 1), ("FAILED_EXPIRED", 1), ("CANCELLED", 1)],
)
@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_resume_wait_exit_codes_done_0_failed_failed_expired_cancelled_1(
    status: str, exit_code: int, as_json: bool
) -> None:
    flags = ("--wait", *(("--json",) if as_json else ()), "--timeout", "30")
    with patch(_POLL_TO_END, return_value=_body(status, error="boom")) as poll:
        result, post = _resume(httpx.Response(202, json=_body()), *flags)

    assert result.exit_code == exit_code
    post.assert_called_once()
    assert poll.call_args.args[0] == _JOB_ID
    assert poll.call_args.kwargs["timeout_seconds"] == 30
    if as_json:
        assert json.loads(result.stdout)["status"] == status
        assert poll.call_args.kwargs["echo"] is not None
    else:
        assert status in result.stdout
        assert poll.call_args.kwargs["echo"] is None


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_resume_wait_timeout_and_interrupt_exit_0_with_nothing_on_stdout(as_json: bool) -> None:
    flags = ("--wait", *(("--json",) if as_json else ()))
    with patch(_POLL_TO_END, return_value={}):
        result, _ = _resume(httpx.Response(202, json=_body()), *flags)

    assert result.exit_code == 0
    assert result.stdout == ""


def test_resume_wait_json_progress_goes_to_stderr_and_the_body_to_stdout_through_the_real_poll_helper() -> None:
    done = httpx.Response(200, json=_body("DONE", progress={"phase": "export", "processed": 1, "total": 2}))
    with patch(_POST, return_value=httpx.Response(202, json=_body())), patch(_GET, return_value=done):
        result = CliRunner().invoke(jobs, ["resume", _JOB_ID, "--wait", "--json", "--api-key", "k"])

    assert result.exit_code == 0
    assert result.stderr == "export: 1/2\n"
    assert json.loads(result.stdout)["status"] == "DONE"

    with patch(_POST, return_value=httpx.Response(202, json=_body())), patch(_GET, side_effect=KeyboardInterrupt):
        interrupted = CliRunner().invoke(jobs, ["resume", _JOB_ID, "--wait", "--json", "--api-key", "k"])
    assert interrupted.exit_code == 0
    assert interrupted.stdout == ""
    assert interrupted.stderr == "Polling stopped — job continues on server\n"


def test_resume_without_wait_makes_no_poll_and_exits_0_even_for_a_failed_body() -> None:
    with patch(_POLL_TO_END) as poll:
        result, _ = _resume(httpx.Response(200, json=_body("FAILED", error="boom")))

    assert result.exit_code == 0
    poll.assert_not_called()
