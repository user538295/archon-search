"""Smoke tests for the jobs read surface (``GET /jobs``, ``GET /jobs/{id}``, the MCP ``list_jobs`` / ``get_job`` and ``archon-search jobs list`` / ``jobs show``) on a real server (S1, S2, S4, S7, S8, S10, S11, S12, S24, S28, S37).

The module fixture ``started_jobs`` starts jobs of four kinds one at a time on the session ``smoke_server`` (two
reindexes of ``smoke``, a metadata reindex, a sync and an export started through MCP) and waits until no job is
non-terminal, so the tests compare REST and MCP over a store that no longer changes. Other smoke modules leave jobs
behind in the same store, so no test asserts an absolute count or a fixed position: lists are narrowed to one ``kind``
and compared between interfaces.
"""

from __future__ import annotations

import asyncio
import gc
import json
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from archon_search.jobs.model import JOB_KINDS, JOB_SOURCES, JOB_STATUSES
from archon_search.services.jobs_command import (
    KIND_NOT_ALLOWED_DETAIL,
    SOURCE_NOT_ALLOWED_DETAIL,
    STATUS_NOT_ALLOWED_DETAIL,
)
from archon_search.services.jobs_service import CURSOR_STALE_DETAIL
from archon_search.services.service_error import NOT_FOUND_CODE
from tests.smoke.conftest import _TERMINAL_JOB_STATUSES, SmokeServer
from tests.smoke.test_cli_explain import _run_cli
from tests.smoke.test_cli_search import _ESCAPE_CHARACTER

pytestmark = pytest.mark.xdist_group("smoke_e2e")

_COLLECTION = "smoke"
_HTTP_TIMEOUT_S = 30.0
_MCP_CALL_TIMEOUT_S = 60.0
_POLL_INTERVAL_S = 0.5
#: An export of the three-file smoke corpus plus up to one 5 s scheduler tick in QUEUED.
_JOB_END_TIMEOUT_S = 90.0
_SETTLE_TIMEOUT_S = 120.0
_PAGE_LIMIT_CAP = 200
_LIST_KIND = "reindex"
_VALIDATION_ERROR_CODE = "validation_error"
_DONE = "DONE"
_BAD_FILTER_VALUE = "no-such-value"
_PAGE_SIZE = 1
#: Far above the jobs a smoke session leaves behind: a cursor that never ends fails the test instead of hanging it.
_MAX_PAGES = 250
_METADATA_REINDEX_KIND = "metadata_reindex"
_JOB_NOT_FOUND_TEXT = "Job not found"  # the wire text, spelled out so a change to it fails the test
_UNKNOWN_JOB_ID = "00000000-0000-4000-8000-000000000000"
_CLI_RUN_TIMEOUT_S = 60.0
_USAGE_ERROR_EXIT_CODE = 2
_NO_SUCH_COMMAND_TEXT = "No such command"
_FULL_ID_PATTERN = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_TABLE_ID_ROW = re.compile(rf"^({_FULL_ID_PATTERN})\s", re.MULTILINE)
_FOOTER = re.compile(r"^Showing (\d+) of (\d+) jobs\.$", re.MULTILINE)
_NEXT_PAGE = re.compile(rf"^Next page: --cursor ({_FULL_ID_PATTERN})$", re.MULTILINE)
_GENERAL_FAILURE_EXIT_CODE = 1


@dataclass(frozen=True)
class StartedJobs:
    """Ids of the jobs the fixture started and saw end in ``DONE``, one kind each except the reindex (two)."""

    reindex_ids: tuple[str, ...]
    metadata_reindex_id: str
    sync_id: str
    export_id: str


def _headers(server: SmokeServer) -> dict[str, str]:
    return {"Authorization": f"Bearer {server.api_key}"}


@asynccontextmanager
async def _mcp_session(server: SmokeServer) -> AsyncIterator[Client]:
    """One MCP session; the transport's sockets are released on exit, even when a call raised (an unclosed one is a ResourceWarning, which fails the suite)."""
    transport = StreamableHttpTransport(f"{server.base_url}/mcp/", headers=_headers(server))
    try:
        async with Client(transport, timeout=_MCP_CALL_TIMEOUT_S, init_timeout=_MCP_CALL_TIMEOUT_S) as mcp:
            yield mcp
    finally:
        gc.collect()


async def _mcp_payload(mcp: Client, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    payload = (await mcp.call_tool(name, arguments)).structured_content
    assert payload is not None, name
    assert "code" not in payload, payload  # a tool-level failure is a normal ``{error, code}`` dict
    return payload


def _rest_post(server: SmokeServer, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    response = httpx.post(f"{server.base_url}{path}", json=body or {}, headers=_headers(server), timeout=_HTTP_TIMEOUT_S)
    assert response.status_code == HTTPStatus.ACCEPTED, f"POST {path}: {response.status_code} {response.text}"
    return response.json()


def _rest_get(server: SmokeServer, path: str, params: dict[str, Any] | None = None) -> httpx.Response:
    return httpx.get(f"{server.base_url}{path}", params=params, headers=_headers(server), timeout=_HTTP_TIMEOUT_S)


def _rest_job(server: SmokeServer, job_id: str) -> dict[str, Any]:
    response = _rest_get(server, f"/jobs/{job_id}")
    assert response.status_code == HTTPStatus.OK, response.text
    return response.json()


def _wait_for(check: Callable[[], bool], *, timeout: float, what: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(_POLL_INTERVAL_S)
    pytest.fail(f"timed out after {timeout:g} s waiting for {what}")


def _wait_rest_job_ends(server: SmokeServer, job_id: str) -> dict[str, Any]:
    _wait_for(
        lambda: _rest_job(server, job_id)["status"] in _TERMINAL_JOB_STATUSES,
        timeout=_JOB_END_TIMEOUT_S,
        what=f"job {job_id} to end",
    )
    return _rest_job(server, job_id)


async def _poll_mcp_job_to_terminal(mcp: Client, job_id: str) -> dict[str, Any]:
    """Poll ``get_job`` until the job is terminal; return the terminal body."""
    deadline = time.monotonic() + _JOB_END_TIMEOUT_S
    seen: list[str] = []
    while time.monotonic() < deadline:
        body = await _mcp_payload(mcp, "get_job", {"job_id": job_id})
        if not seen or seen[-1] != body["status"]:
            seen.append(body["status"])
        if body["status"] in _TERMINAL_JOB_STATUSES:
            return body
        await asyncio.sleep(_POLL_INTERVAL_S)
    pytest.fail(f"job {job_id} did not end within {_JOB_END_TIMEOUT_S:g} s; statuses seen: {seen}")


async def _start_export_and_wait(mcp: Client) -> dict[str, Any]:
    started = await _mcp_payload(mcp, "export_collection", {"collection": _COLLECTION})
    return await _poll_mcp_job_to_terminal(mcp, started["job_id"])


def _all_jobs_settled(server: SmokeServer) -> bool:
    response = _rest_get(server, "/jobs", {"limit": _PAGE_LIMIT_CAP})
    assert response.status_code == HTTPStatus.OK, response.text
    return all(job["status"] in _TERMINAL_JOB_STATUSES for job in response.json()["items"])


def _start_rest_jobs(server: SmokeServer) -> tuple[tuple[str, str], str, str]:
    """Start the REST-started jobs one at a time (each ends before the next starts); every one must end ``DONE``."""

    def start(path: str) -> str:
        job_id = _rest_post(server, path)["job_id"]
        ended = _wait_rest_job_ends(server, job_id)
        assert ended["status"] == _DONE, ended
        return job_id

    first_reindex = start(f"/collections/{_COLLECTION}/reindex")
    second_reindex = start(f"/collections/{_COLLECTION}/reindex")
    return (first_reindex, second_reindex), start(f"/collections/{_COLLECTION}/reindex-metadata"), start("/sync")


@pytest.fixture(scope="module")
def started_jobs(smoke_server: SmokeServer) -> StartedJobs:
    """Start jobs of four kinds one at a time on the real server, then wait until none is non-terminal."""
    reindex_ids, metadata_reindex_id, sync_id = _start_rest_jobs(smoke_server)

    async def export() -> dict[str, Any]:
        async with _mcp_session(smoke_server) as mcp:
            return await _start_export_and_wait(mcp)

    exported = asyncio.run(export())
    assert exported["status"] == _DONE, exported
    _wait_for(lambda: _all_jobs_settled(smoke_server), timeout=_SETTLE_TIMEOUT_S, what="no non-terminal job")
    return StartedJobs(
        reindex_ids=reindex_ids,
        metadata_reindex_id=metadata_reindex_id,
        sync_id=sync_id,
        export_id=exported["job_id"],
    )


async def test_e2e_mcp_get_job_equals_rest_for_a_terminal_job(smoke_server: SmokeServer, started_jobs: StartedJobs) -> None:
    """An export started through MCP and polled to its end reads the same field for field on ``GET /jobs/{id}`` (S1, S37)."""
    async with _mcp_session(smoke_server) as mcp:
        mcp_body = await _start_export_and_wait(mcp)
    rest_body = _rest_job(smoke_server, mcp_body["job_id"])

    assert mcp_body == rest_body
    assert mcp_body["job_type"] == "export"
    assert mcp_body["status"] == _DONE, mcp_body
    assert mcp_body["result"] is not None, mcp_body
    assert mcp_body["job_id"] != started_jobs.export_id  # a new job, not the fixture's


def _cli_jobs_command(server: SmokeServer, *args: str) -> list[str]:
    return ["uv", "run", "archon-search", "jobs", *args, "--api-url", server.base_url, "--api-key", server.api_key]


@pytest.mark.parametrize("job_attribute", ["export_id", "metadata_reindex_id"])
async def test_e2e_cli_jobs_show_json_equals_rest_and_mcp_for_the_same_job(
    smoke_server: SmokeServer, started_jobs: StartedJobs, job_attribute: str
) -> None:
    """For one terminal job (an export, a metadata reindex) ``jobs show --json`` prints the body REST and ``get_job`` return, field for field (S1)."""
    job_id = getattr(started_jobs, job_attribute)
    completed = await asyncio.to_thread(_run_cli, _cli_jobs_command(smoke_server, "show", job_id, "--json"), timeout=_CLI_RUN_TIMEOUT_S)
    async with _mcp_session(smoke_server) as mcp:
        mcp_body = await _mcp_payload(mcp, "get_job", {"job_id": job_id})
    rest_body = _rest_job(smoke_server, job_id)

    assert completed.returncode == 0, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
    assert json.loads(completed.stdout) == rest_body == mcp_body
    assert rest_body["status"] == _DONE, rest_body


def test_e2e_cli_jobs_status_is_an_unknown_command(smoke_server: SmokeServer, started_jobs: StartedJobs) -> None:
    """``jobs status <id>`` was removed with no alias: Click's usage error, exit 2, ``No such command`` on stderr, nothing on stdout (S28)."""
    completed = _run_cli(_cli_jobs_command(smoke_server, "status", started_jobs.export_id), timeout=_CLI_RUN_TIMEOUT_S)

    assert completed.returncode == _USAGE_ERROR_EXIT_CODE, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
    assert _NO_SUCH_COMMAND_TEXT in completed.stderr
    assert completed.stdout == ""


def _rest_listing(server: SmokeServer, params: dict[str, Any]) -> dict[str, Any]:
    response = _rest_get(server, "/jobs", params)
    assert response.status_code == HTTPStatus.OK, response.text
    return response.json()


async def _page_through(fetch: Callable[[str | None], Awaitable[dict[str, Any]]]) -> tuple[list[dict[str, Any]], set[int]]:
    """Follow ``next_cursor`` from page 1 until it is null; return every item in order and the ``total`` each page reported."""
    items: list[dict[str, Any]] = []
    totals: set[int] = set()
    cursor: str | None = None
    for _ in range(_MAX_PAGES):
        page = await fetch(cursor)
        assert len(page["items"]) == _PAGE_SIZE, page
        items += page["items"]
        totals.add(page["total"])
        cursor = page["next_cursor"]
        if cursor is None:
            return items, totals
    pytest.fail(f"paging did not end within {_MAX_PAGES} pages")


def _rest_page_fetcher(server: SmokeServer) -> Callable[[str | None], Awaitable[dict[str, Any]]]:
    """A page fetcher over ``GET /jobs?kind=<_LIST_KIND>&limit=<_PAGE_SIZE>`` for ``_page_through``."""

    async def fetch(cursor: str | None) -> dict[str, Any]:
        params: dict[str, Any] = {"kind": _LIST_KIND, "limit": _PAGE_SIZE}
        if cursor is not None:
            params["cursor"] = cursor
        return _rest_listing(server, params)

    return fetch


def _mcp_page_fetcher(mcp: Client) -> Callable[[str | None], Awaitable[dict[str, Any]]]:
    """The same page fetcher over the ``list_jobs`` MCP tool."""

    async def fetch(cursor: str | None) -> dict[str, Any]:
        arguments: dict[str, Any] = {"kind": [_LIST_KIND], "limit": _PAGE_SIZE}
        if cursor is not None:
            arguments["cursor"] = cursor
        return await _mcp_payload(mcp, "list_jobs", arguments)

    return fetch


async def test_e2e_mcp_list_jobs_filters_and_pages_like_rest(smoke_server: SmokeServer, started_jobs: StartedJobs) -> None:
    """The same ``kind`` filter paged with ``limit`` 1 returns the same ids, order and ``total`` on REST and ``list_jobs`` (S2, S4)."""

    rest_page = _rest_page_fetcher(smoke_server)
    async with _mcp_session(smoke_server) as mcp:
        rest_items, rest_totals = await _page_through(rest_page)
        mcp_items, mcp_totals = await _page_through(_mcp_page_fetcher(mcp))

    rest_ids = [job["job_id"] for job in rest_items]
    assert len(rest_ids) == len(set(rest_ids)), "a job appeared on two pages"
    assert [job["job_id"] for job in mcp_items] == rest_ids
    assert mcp_totals == rest_totals == {len(rest_ids)}
    # The filter excludes the other kinds this module started, and matches the two reindexes, newest first.
    assert {job["job_type"] for job in rest_items} == {_LIST_KIND}
    other_ids = {started_jobs.metadata_reindex_id, started_jobs.sync_id, started_jobs.export_id}
    assert other_ids.isdisjoint(rest_ids)
    first_reindex, second_reindex = started_jobs.reindex_ids
    assert rest_ids.index(second_reindex) < rest_ids.index(first_reindex)


@pytest.mark.parametrize(
    ("filter_name", "allowed_values"),
    [("status", JOB_STATUSES), ("kind", JOB_KINDS), ("source", JOB_SOURCES)],
)
async def test_e2e_mcp_list_jobs_rejects_one_bad_value_per_filter_with_the_allowed_values(
    smoke_server: SmokeServer, filter_name: str, allowed_values: tuple[str, ...]
) -> None:
    """One unknown value in ``status``, ``kind`` or ``source`` is a ``validation_error`` naming every allowed value (S10)."""
    async with _mcp_session(smoke_server) as mcp:
        result = await mcp.call_tool("list_jobs", {filter_name: [_BAD_FILTER_VALUE]}, raise_on_error=False)

    payload = result.structured_content
    assert payload is not None, result
    assert payload["code"] == _VALIDATION_ERROR_CODE, payload
    assert payload["error"] == f"{filter_name} must be one of: " + ", ".join(allowed_values)
    assert _BAD_FILTER_VALUE not in payload["error"]  # the rejected value is never echoed (S36)


_REST_FILTER_DETAILS = (
    ("status", STATUS_NOT_ALLOWED_DETAIL),
    ("kind", KIND_NOT_ALLOWED_DETAIL),
    ("source", SOURCE_NOT_ALLOWED_DETAIL),
)


def test_e2e_rest_rejects_one_bad_value_per_filter_and_a_bad_cursor_with_the_text(smoke_server: SmokeServer, started_jobs: StartedJobs) -> None:
    """One unknown value per filter is a ``422`` ``{"detail": text}`` naming the allowed values; an unknown cursor answers the restart text; ``limit=0`` the framework list (S10, S11, S12)."""
    for filter_name, detail in _REST_FILTER_DETAILS:
        bad_filter = _rest_get(smoke_server, "/jobs", {filter_name: _BAD_FILTER_VALUE})
        assert bad_filter.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, bad_filter.text
        assert bad_filter.json() == {"detail": detail}
        assert _BAD_FILTER_VALUE not in bad_filter.text  # the rejected value is never echoed (S36)

    bad_cursor = _rest_get(smoke_server, "/jobs", {"cursor": _UNKNOWN_JOB_ID})
    assert bad_cursor.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, bad_cursor.text
    assert bad_cursor.json() == {"detail": CURSOR_STALE_DETAIL}
    assert _UNKNOWN_JOB_ID not in bad_cursor.text

    zero_limit = _rest_get(smoke_server, "/jobs", {"limit": 0})
    assert zero_limit.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, zero_limit.text
    framework_errors = zero_limit.json()["detail"]
    assert isinstance(framework_errors, list)
    assert framework_errors[0]["loc"] == ["query", "limit"]
    assert framework_errors[0]["type"] == "greater_than_equal"


async def test_e2e_rest_filters_metadata_reindex_and_returns_the_same_ids_as_list_jobs(
    smoke_server: SmokeServer, started_jobs: StartedJobs
) -> None:
    """``kind=metadata_reindex``, not filterable before the service, returns the same ids on REST and ``list_jobs`` (S8)."""
    rest = _rest_listing(smoke_server, {"kind": _METADATA_REINDEX_KIND, "limit": _PAGE_LIMIT_CAP})
    async with _mcp_session(smoke_server) as mcp:
        mcp_payload = await _mcp_payload(mcp, "list_jobs", {"kind": [_METADATA_REINDEX_KIND], "limit": _PAGE_LIMIT_CAP})

    rest_ids = [job["job_id"] for job in rest["items"]]
    assert started_jobs.metadata_reindex_id in rest_ids
    assert {job["job_type"] for job in rest["items"]} == {_METADATA_REINDEX_KIND}
    assert [job["job_id"] for job in mcp_payload["items"]] == rest_ids
    assert rest["next_cursor"] is None  # one page holds them all
    assert mcp_payload["total"] == rest["total"] == len(rest_ids)


async def test_e2e_rest_unknown_job_id_is_404_job_not_found_like_mcp(smoke_server: SmokeServer, started_jobs: StartedJobs) -> None:
    """An unknown id is ``404`` ``{"detail": "Job not found"}`` on REST and ``not_found`` with the same text on ``get_job`` (S7)."""
    response = _rest_get(smoke_server, f"/jobs/{_UNKNOWN_JOB_ID}")
    async with _mcp_session(smoke_server) as mcp:
        result = await mcp.call_tool("get_job", {"job_id": _UNKNOWN_JOB_ID}, raise_on_error=False)

    assert response.status_code == HTTPStatus.NOT_FOUND, response.text
    assert response.json() == {"detail": _JOB_NOT_FOUND_TEXT}
    payload = result.structured_content
    assert payload is not None, result
    assert payload["code"] == NOT_FOUND_CODE, payload
    assert payload["error"] == _JOB_NOT_FOUND_TEXT


async def test_e2e_list_same_ids_order_and_total_on_rest_mcp_and_cli_json(smoke_server: SmokeServer, started_jobs: StartedJobs) -> None:
    """The same ``kind`` filter paged with ``limit`` 1 returns the same ids, order and ``total`` on REST, ``list_jobs`` and ``jobs list --json`` (S2, S4)."""

    rest_page = _rest_page_fetcher(smoke_server)

    async def cli_page(cursor: str | None) -> dict[str, Any]:
        arguments = ["list", "--kind", _LIST_KIND, "--limit", str(_PAGE_SIZE), "--json"]
        if cursor is not None:
            arguments += ["--cursor", cursor]
        completed = await asyncio.to_thread(_run_cli, _cli_jobs_command(smoke_server, *arguments), timeout=_CLI_RUN_TIMEOUT_S)
        assert completed.returncode == 0, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
        return json.loads(completed.stdout)

    async with _mcp_session(smoke_server) as mcp:
        rest_items, rest_totals = await _page_through(rest_page)
        mcp_items, mcp_totals = await _page_through(_mcp_page_fetcher(mcp))
    cli_items, cli_totals = await _page_through(cli_page)

    rest_ids = [job["job_id"] for job in rest_items]
    assert len(rest_ids) == len(set(rest_ids)), "a job appeared on two pages"
    assert set(started_jobs.reindex_ids) <= set(rest_ids)
    assert [job["job_id"] for job in mcp_items] == rest_ids
    assert [job["job_id"] for job in cli_items] == rest_ids
    assert cli_totals == mcp_totals == rest_totals == {len(rest_ids)}
    assert cli_items == rest_items


async def test_e2e_cli_jobs_list_text_prints_full_ids_footer_and_no_escape_and_an_id_works_in_jobs_show(
    smoke_server: SmokeServer, started_jobs: StartedJobs
) -> None:
    """The text table has full 36-character ids, ``Showing N of T jobs.``, no escape character and a ``Next page: --cursor`` value the next call accepts; a table id goes into ``jobs show`` (S24)."""
    first = await asyncio.to_thread(
        _run_cli, _cli_jobs_command(smoke_server, "list", "--kind", _LIST_KIND, "--limit", str(_PAGE_SIZE)), timeout=_CLI_RUN_TIMEOUT_S
    )
    assert first.returncode == 0, f"stdout={first.stdout!r} stderr={first.stderr!r}"
    assert _ESCAPE_CHARACTER not in first.stdout
    first_ids = _TABLE_ID_ROW.findall(first.stdout)
    assert len(first_ids) == _PAGE_SIZE, first.stdout
    footer = _FOOTER.search(first.stdout)
    assert footer is not None, first.stdout
    assert int(footer.group(1)) == _PAGE_SIZE
    assert int(footer.group(2)) >= len(started_jobs.reindex_ids)
    next_page = _NEXT_PAGE.search(first.stdout)
    assert next_page is not None, first.stdout
    assert next_page.group(1) == first_ids[-1]  # the cursor is the last id of the page it came from

    second = await asyncio.to_thread(
        _run_cli,
        _cli_jobs_command(smoke_server, "list", "--kind", _LIST_KIND, "--limit", str(_PAGE_SIZE), "--cursor", next_page.group(1)),
        timeout=_CLI_RUN_TIMEOUT_S,
    )
    assert second.returncode == 0, f"stdout={second.stdout!r} stderr={second.stderr!r}"
    assert _ESCAPE_CHARACTER not in second.stdout
    second_ids = _TABLE_ID_ROW.findall(second.stdout)
    assert len(second_ids) == _PAGE_SIZE, second.stdout
    rest_second_page = _rest_listing(smoke_server, {"kind": _LIST_KIND, "limit": _PAGE_SIZE, "cursor": next_page.group(1)})
    assert second_ids == [job["job_id"] for job in rest_second_page["items"]]

    shown = await asyncio.to_thread(_run_cli, _cli_jobs_command(smoke_server, "show", first_ids[0]), timeout=_CLI_RUN_TIMEOUT_S)
    assert shown.returncode == 0, f"stdout={shown.stdout!r} stderr={shown.stderr!r}"
    assert _ESCAPE_CHARACTER not in shown.stdout
    assert first_ids[0] in shown.stdout


def test_e2e_cli_jobs_list_rejects_a_bad_kind_with_the_server_message_exit_1(smoke_server: SmokeServer, started_jobs: StartedJobs) -> None:
    """``jobs list --kind <unknown>`` prints the server's allowed-values text on stderr, nothing on stdout, exit 1 (S10)."""
    completed = _run_cli(_cli_jobs_command(smoke_server, "list", "--kind", _BAD_FILTER_VALUE), timeout=_CLI_RUN_TIMEOUT_S)

    assert completed.returncode == _GENERAL_FAILURE_EXIT_CODE, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
    assert KIND_NOT_ALLOWED_DETAIL in completed.stderr
    assert completed.stdout == ""
