"""FE-5 (interface-parity 05-JOBS, C7, S2, S4, S5, S10-S12, S24, S25, S30, S42, S43): ``archon-search jobs list``."""

from __future__ import annotations

import json
import re
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

from archon_search.cli._helpers import _BARE_401_MESSAGE, _SERVER_NOT_RUNNING_MSG
from archon_search.cli.jobs_cmd import jobs
from tests._cli_server_stub import server_reported_stopped

_GET = "archon_search.cli.jobs_cmd.httpx.get"
_UNEXPECTED = "Error: server returned unexpected response"
_FULL_ID = "11111111-2222-3333-4444-555555555555"
_OTHER_ID = "66666666-7777-8888-9999-000000000000"
_ID_WIDTH = 36
_HEADER = re.compile(r"^ID {34}  TYPE +COLLECTION +STATUS +STARTED +ELAPSED$")


def _job(job_id: str = _FULL_ID, **extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "job_id": job_id,
        "job_type": "export",
        "status": "DONE",
        "collection": "docs",
        "created_at": "2026-07-15T10:00:00+00:00",
        "updated_at": "2026-07-15T10:02:14+00:00",
        "progress": None,
        "error": None,
    }
    return {**base, **extra}


def _page(items: list[dict[str, Any]], total: int | None = None, next_cursor: str | None = None) -> dict[str, Any]:
    return {"items": items, "next_cursor": next_cursor, "total": len(items) if total is None else total}


def _list(response: httpx.Response, *args: str):
    with patch(_GET, return_value=response) as get:
        result = CliRunner().invoke(jobs, ["list", *args, "--api-key", "k"])
    return result, get


def _ok(body: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json=body)


def _params(get: Any) -> list[tuple[str, Any]]:
    return get.call_args[1]["params"]


def test_list_sends_kind_source_status_repeated_and_cursor_only_when_given() -> None:
    _, bare = _list(_ok(_page([])))
    assert _params(bare) == [("limit", 50)]

    _, full = _list(
        _ok(_page([])),
        "--limit", "7",
        "--status", "running", "--status", "queued",
        "--kind", "export", "--kind", "ingest",
        "--source", "api", "--source", "cli",
        "--cursor", _FULL_ID,
    )
    assert _params(full) == [
        ("limit", 7),
        ("status", "running"),
        ("status", "queued"),
        ("kind", "export"),
        ("kind", "ingest"),
        ("source", "api"),
        ("source", "cli"),
        ("cursor", _FULL_ID),
    ]
    assert full.call_args[0][0].endswith("/jobs")

    _, empty_cursor = _list(_ok(_page([])), "--cursor", "")
    assert _params(empty_cursor) == [("limit", 50), ("cursor", "")]


def test_list_table_shows_36_character_ids_footer_and_a_next_page_line_and_cleans_control_characters() -> None:
    items = [
        _job(_FULL_ID),
        _job(_OTHER_ID, collection="evil\nname\rrows", status="DO\x1b[31mNE"),
    ]
    result, _ = _list(_ok(_page(items, total=5, next_cursor="cur\nsor\x1b[0m")))

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    lines = result.stdout.splitlines()
    assert _HEADER.match(lines[0]), lines[0]
    assert set(lines[1]) == {"-"}
    assert len(lines[1]) == len(lines[0])
    assert lines[0].index("TYPE") == _ID_WIDTH + 2
    rows = lines[2:4]
    assert [row[:_ID_WIDTH] for row in rows] == [_FULL_ID, _OTHER_ID]
    assert all(row[_ID_WIDTH : _ID_WIDTH + 2] == "  " for row in rows)
    assert "evil name rows" in rows[1]
    assert "\x1b" not in result.stdout
    assert lines[4] == "Showing 2 of 5 jobs."
    assert lines[5] == "Next page: --cursor cur sor [0m"
    assert len(lines) == 6
    assert "use --limit" not in result.stdout


def test_list_has_no_next_page_line_when_next_cursor_is_null() -> None:
    result, _ = _list(_ok(_page([_job()])))

    assert result.exit_code == 0
    assert result.stdout.splitlines()[-1] == "Showing 1 of 1 jobs."
    assert "Next page" not in result.stdout


def test_list_empty_text_rules() -> None:
    nothing, _ = _list(_ok(_page([], total=0)))
    assert nothing.exit_code == 0
    assert nothing.stdout == "No jobs found.\n"

    past_the_end, _ = _list(_ok(_page([], total=3)), "--cursor", _FULL_ID)
    assert past_the_end.exit_code == 0
    lines = past_the_end.stdout.splitlines()
    assert len(lines) == 3
    assert _HEADER.match(lines[0])
    assert set(lines[1]) == {"-"}
    assert lines[2] == "Showing 0 of 3 jobs."
    assert "No jobs found" not in past_the_end.stdout

    as_json, _ = _list(_ok(_page([], total=0)), "--json")
    assert as_json.exit_code == 0
    assert json.loads(as_json.stdout) == _page([], total=0)
    assert "No jobs found" not in as_json.stdout


@pytest.mark.parametrize(
    "body",
    [
        _page([]),
        _page([_job(), _job(_OTHER_ID, result={"z": 1, "a": [1, 2]})], total=9, next_cursor=_OTHER_ID),
    ],
    ids=["empty", "paged"],
)
def test_list_json_prints_exactly_the_rest_body_sorted_with_indent_2_and_exit_codes_match_text_mode(
    body: dict[str, Any],
) -> None:
    result, _ = _list(_ok(body), "--json")

    assert result.exit_code == 0
    assert result.stderr == ""
    assert json.loads(result.stdout) == body
    assert result.stdout == json.dumps(body, indent=2, sort_keys=True) + "\n"

    for flags in ((), ("--json",)):
        failed, _ = _list(httpx.Response(422, json={"detail": "kind must be one of X"}), *flags)
        assert failed.exit_code == 1
        assert failed.stdout == ""


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx.Response(401), f"Error: {_BARE_401_MESSAGE}"),
        (httpx.Response(422, json={"detail": "status must be one of A, B"}), "Error: status must be one of A, B"),
        (
            httpx.Response(422, json={"detail": [{"loc": ["query", "limit"], "msg": "Input should be less than or equal to 200"}]}),
            "Error: query.limit: Input should be less than or equal to 200",
        ),
        (httpx.Response(422, json={"detail": "restart\x07 the listing"}), "Error: restart  the listing"),
        (httpx.Response(500, json={"detail": "boom"}), "Error: boom"),
        (httpx.Response(200, json=["not", "an", "object"]), _UNEXPECTED),
        (httpx.Response(200, text="<html>"), _UNEXPECTED),
        (httpx.Response(200, json={"items": "x", "total": 1, "next_cursor": None}), _UNEXPECTED),
        (httpx.Response(200, json={"items": ["x"], "total": 1, "next_cursor": None}), _UNEXPECTED),
        (httpx.Response(200, json={"items": [], "total": "1", "next_cursor": None}), _UNEXPECTED),
        (httpx.Response(200, json={"items": [], "total": 0, "next_cursor": 5}), _UNEXPECTED),
        (httpx.Response(200, json={}), _UNEXPECTED),
        (httpx.Response(200, json={"items": [], "total": 0}), _UNEXPECTED),
        (httpx.Response(200, json=_page([_job(status=["x"])])), _UNEXPECTED),
        (httpx.Response(200, json=_page([_job(_FULL_ID, created_at=5)])), _UNEXPECTED),
    ],
    ids=[
        "401", "422-string", "422-list", "422-controls", "500", "non-object-200", "non-json-200",
        "items-not-list", "item-not-object", "total-not-int", "cursor-not-text", "empty-object",
        "cursor-missing", "status-not-text", "created-at-not-text",
    ],
)
def test_list_prints_one_stderr_message_for_a_rejected_filter_a_stale_cursor_a_401_a_stopped_server_and_an_unexpected_body_and_limit_outside_1_to_200_is_exit_2(
    response: httpx.Response, expected: str, as_json: bool
) -> None:
    flags = ("--json",) if as_json else ()
    result, _ = _list(response, *flags)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1
    assert result.stderr.startswith(expected)
    if expected != _UNEXPECTED:
        assert result.stderr == expected + "\n"


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_list_with_a_stopped_server_prints_one_stderr_message_and_exits_1(as_json: bool) -> None:
    flags = ("--json",) if as_json else ()
    with server_reported_stopped(), patch(_GET, side_effect=httpx.ConnectError("refused")):
        result = CliRunner().invoke(jobs, ["list", *flags, "--api-key", "k"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr.strip() == _SERVER_NOT_RUNNING_MSG.strip()


@pytest.mark.parametrize("limit", ["0", "-1", "201"])
def test_list_limit_outside_1_to_200_is_a_usage_error_exit_2_with_no_request(limit: str) -> None:
    with patch(_GET) as get, patch("httpx.post") as post:
        result = CliRunner().invoke(jobs, ["list", "--limit", limit, "--api-key", "k"])

    assert result.exit_code == 2
    assert "Usage" in result.stderr
    get.assert_not_called()
    post.assert_not_called()
