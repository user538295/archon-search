"""Smoke tests for resuming and cancelling a job through the MCP ``resume_job`` and ``cancel_job`` tools, the REST ``POST /jobs/{id}/resume`` and ``DELETE /jobs/{id}`` routes and ``archon-search jobs resume`` and ``jobs cancel`` on a real server (S1, S4, S6, S7, S11, S16, S17, S19, S27, S32, S33, S34, S35, S36, S49).

The helpers here (``_FailedImport``, the factory fixture, one step per interface) are the shared ground of every leg.
A ``FAILED`` import is made on the real server the way a real one fails: export ``smoke`` through
the server, corrupt a copy of the archive (one ``NOT_JSON`` line appended to ``documents.jsonl``, every valid line
before it intact) and import it into a unique new collection with ``on_error`` set to ``fail``. The reader accepts the
archive (its manifest is fine) and the import fails on the bad line while validating, so the job ends ``FAILED`` with its
archive still on disk and no target collection.

Measured on a real server (macOS, the session ``smoke_server`` with its 5 s scheduler tick, the three-file smoke
corpus), the numbers Q38 and Q40 asked for:

- A corrupted import is ``FAILED`` about 4.3 s after it is queued (one tick plus the validation pass), a resumed one
  ``FAILED`` again about 5 s after the resume. ``RUNNING`` lasts milliseconds: no test relies on seeing it.
- It fails in the ``validating`` phase, before any batch is stored, and its target collection does not exist afterwards
  (``GET /collections/<name>`` is ``404``). So the teardown deletes a collection only if there is one (``404`` is fine).
  Every name is unique and no test counts collections.
- ``resume_job`` followed at once by ``cancel_job`` found the job still ``QUEUED`` and answered ``CANCELLED``. A
  ``uv run archon-search jobs show`` takes about 0.4 s (six runs: 0.32 to 0.74 s) against a 5 s tick, and the job was
  still ``QUEUED`` after it in all six, so the CLI leg of the later resume-then-cancel e2e is workable with the bounded
  retry of three (Q40); it is not dropped.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import io
import json
import os
import re
import signal
import subprocess
import tarfile
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from archon_search._path_safety import DOCUMENTS_MEMBER
from archon_search.services.service_error import (
    JOB_NOT_FAILED_CODE,
    JOB_SOURCE_NOT_FOUND_DETAIL,
    NOT_FOUND_CODE,
    SOURCE_NOT_FOUND_CODE,
)
from tests.smoke.conftest import _TERMINAL_JOB_STATUSES, SmokeServer

pytestmark = pytest.mark.xdist_group("smoke_e2e")

_COLLECTION = "smoke"
_HTTP_TIMEOUT_S = 30.0
_MCP_CALL_TIMEOUT_S = 60.0
_POLL_INTERVAL_S = 0.5
#: A job's task starts on the next 5 s scheduler tick, and the smoke corpus is three files: generous for a loaded host.
_JOB_END_TIMEOUT_S = 90.0
_DONE = "DONE"
_FAILED = "FAILED"
_QUEUED = "QUEUED"
_CANCELLED = "CANCELLED"
_CANCELLING = "CANCELLING"
#: Resume then cancel straight away finds the job ``QUEUED`` unless the 5 s scheduler tick promoted it in between (a
#: window of milliseconds, Q22): a fresh failed job is tried at most this many times, never more.
_STRAIGHT_AWAY_ATTEMPTS = 3
#: One 5 s scheduler tick plus a second: after it a ``CANCELLED`` job that the scheduler wrongly picked up would have moved.
_ONE_TICK_AND_A_SECOND_S = 6.0
_JOB_NOT_FOUND_TEXT = "Job not found"  # the wire text, spelled out so a change to it fails the test
_UNKNOWN_JOB_ID = "00000000-0000-4000-8000-000000000000"
_CORRUPT_LINE = b"NOT_JSON\n"
_TOOL_COUNT_WITH_A_KEY_STORE = 27
_JOB_BODY_KEYS = 18  # ``job_to_dict`` returns the same 18 keys for every job
#: What differs between two jobs of the same kind that were resumed the same way: their identity and their clock.
_VOLATILE_KEYS = ("created_at", "updated_at")
_REST_ERROR_KEYS_OF_THE_OLD_BODY = ("error", "reason", "current_status")
_ONLY_FAILED_RESUMES_TEXT = "only a FAILED job can be resumed"
_CLI_RUN_TIMEOUT_S = 60.0
_CLI_WAIT_TIMEOUT_S = 90  # ``--timeout`` of a ``--wait`` run: far above one tick plus a failing validation pass
_CLI_WAIT_RUN_TIMEOUT_S = _CLI_WAIT_TIMEOUT_S + 30.0  # the process outlives its own ``--timeout``, so the CLI's message wins
_GENERAL_FAILURE_EXIT_CODE = 1
_NO_API_KEY_TEXT = "No API key found"
_INTERFACES = ("rest", "mcp", "cli")


@dataclass(frozen=True)
class _FailedImport:
    """A ``FAILED`` import job, its archive (still on disk) and the new collection it was importing into."""

    job_id: str
    archive: Path
    collection: str


@dataclass(frozen=True)
class _ResumedThenCancelled:
    """A failed import that was resumed and then cancelled while it was still ``QUEUED``, with the answer of each step."""

    failed: _FailedImport
    resumed: dict[str, Any]
    cancelled: dict[str, Any]


#: One job-control step on one interface: the job id in, the job body of its ``200`` or ``202`` answer out.
_Step = Callable[[str], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class _ExportedArchive:
    """The ``DONE`` export job of ``smoke`` and the archive it wrote under ``<data_dir>/exports/<namespace>/``."""

    job_id: str
    archive: Path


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


async def _mcp_call(mcp: Client, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """The structured body of a tool call, a ``{error, code}`` failure included (the caller asserts which one it expects)."""
    result = await mcp.call_tool(name, arguments, raise_on_error=False)
    assert result.structured_content is not None, result
    return result.structured_content


async def _mcp_ok(mcp: Client, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """The body of a tool call that must succeed; a ``{error, code}`` failure body fails the test."""
    body = await _mcp_call(mcp, name, arguments)
    assert "code" not in body, body
    return body


async def _mcp_job(mcp: Client, tool: str, job_id: str) -> dict[str, Any]:
    """The job body of a ``get_job``, ``resume_job`` or ``cancel_job`` call."""
    return await _mcp_ok(mcp, tool, {"job_id": job_id})


async def _wait_mcp_job_ends(mcp: Client, job_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + _JOB_END_TIMEOUT_S
    seen: list[str] = []
    while time.monotonic() < deadline:
        body = await _mcp_job(mcp, "get_job", job_id)
        if not seen or seen[-1] != body["status"]:
            seen.append(body["status"])
        if body["status"] in _TERMINAL_JOB_STATUSES:
            return body
        await asyncio.sleep(_POLL_INTERVAL_S)
    pytest.fail(f"job {job_id} did not end within {_JOB_END_TIMEOUT_S:g} s; statuses seen: {seen}")


def _rest_send(server: SmokeServer, method: str, path: str) -> httpx.Response:
    """One REST request whatever it answers (the caller asserts the status it expects); ``/jobs/{id}/resume`` answers ``202`` and ``DELETE /jobs/{id}`` ``200`` or ``202``."""
    return httpx.request(method, f"{server.base_url}{path}", headers=_headers(server), timeout=_HTTP_TIMEOUT_S)


async def _wait_rest_job_ends(server: SmokeServer, job_id: str) -> dict[str, Any]:
    """Poll ``GET /jobs/{id}`` until the job is terminal; the body of that last read."""
    deadline = time.monotonic() + _JOB_END_TIMEOUT_S
    seen: list[str] = []
    while time.monotonic() < deadline:
        response = _rest_send(server, "GET", f"/jobs/{job_id}")
        assert response.status_code == HTTPStatus.OK, response.text
        body = response.json()
        if not seen or seen[-1] != body["status"]:
            seen.append(body["status"])
        if body["status"] in _TERMINAL_JOB_STATUSES:
            return body
        await asyncio.sleep(_POLL_INTERVAL_S)
    pytest.fail(f"job {job_id} did not end within {_JOB_END_TIMEOUT_S:g} s; statuses seen: {seen}")


async def _resume_then_cancel_straight_away(
    server: SmokeServer, factory: Callable[[], Awaitable[_FailedImport]], resume: _Step, cancel: _Step
) -> _ResumedThenCancelled:
    """Resume a fresh failed import and cancel it at once, on the interface *resume* and *cancel* speak, until the cancel finds it ``QUEUED``.

    The 5 s tick may promote the resumed job before the cancel arrives; that job is then ``CANCELLING`` (or already
    ``FAILED`` again) and ends as its task ends, so it is waited for and a fresh failed job takes its place, at most
    ``_STRAIGHT_AWAY_ATTEMPTS`` times in all (Q22, Q40). The deterministic proof of the race is the integration tests.
    """
    missed: list[str] = []
    for _ in range(_STRAIGHT_AWAY_ATTEMPTS):
        failed = await factory()
        resumed = await resume(failed.job_id)
        cancelled = await cancel(failed.job_id)
        assert resumed["job_id"] == cancelled["job_id"] == failed.job_id
        assert resumed["status"] == _QUEUED, resumed
        if cancelled["status"] == _CANCELLED:
            return _ResumedThenCancelled(failed=failed, resumed=resumed, cancelled=cancelled)
        assert cancelled["status"] in {_CANCELLING, _FAILED}, cancelled
        ended = await _wait_rest_job_ends(server, failed.job_id)
        assert ended["status"] in {_CANCELLED, _FAILED}, ended
        missed.append(f"{cancelled['status']} then {ended['status']}")
    pytest.fail(f"the scheduler promoted the resumed job before the cancel in all {_STRAIGHT_AWAY_ATTEMPTS} attempts: {missed}")


def _jobs_cli_command(server: SmokeServer, *args: str, with_key: bool = True) -> list[str]:
    command = ["uv", "run", "archon-search", "jobs", *args, "--api-url", server.base_url]
    return [*command, "--api-key", server.api_key] if with_key else command


def _run_cli(
    command: list[str], *, env: dict[str, str] | None = None, timeout: float = _CLI_RUN_TIMEOUT_S
) -> subprocess.CompletedProcess[str]:
    """Run *command* with stdin closed (a prompt would read end-of-file and fail instead of hanging) and wait up to *timeout*; on a timeout kill the whole process group (``uv run`` starts the CLI as a child)."""
    with subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        start_new_session=True,
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            raise
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


async def _cli_jobs(
    server: SmokeServer,
    *args: str,
    with_key: bool = True,
    env: dict[str, str] | None = None,
    timeout: float = _CLI_RUN_TIMEOUT_S,
) -> subprocess.CompletedProcess[str]:
    """``archon-search jobs <args> --api-url <server> --api-key <key>`` in a real process, off the event loop."""
    return await asyncio.to_thread(
        _run_cli, _jobs_cli_command(server, *args, with_key=with_key), env=env, timeout=timeout
    )


async def _cli_job(server: SmokeServer, command: str, job_id: str, *, exit_code: int = 0) -> dict[str, Any]:
    """The ``--json`` body of ``jobs <command> <job_id>``, which must have exited with *exit_code* and nothing but that body on stdout."""
    completed = await _cli_jobs(server, command, job_id, "--json")
    assert completed.returncode == exit_code, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
    return json.loads(completed.stdout)


def _rest_steps(server: SmokeServer, cancel_statuses: dict[str, int]) -> tuple[_Step, _Step]:
    """The resume and cancel steps over REST; every ``DELETE`` answer's status is kept by job id in *cancel_statuses*."""

    async def resume(job_id: str) -> dict[str, Any]:
        return _rest_job_body(_rest_send(server, "POST", f"/jobs/{job_id}/resume"), HTTPStatus.ACCEPTED)

    async def cancel(job_id: str) -> dict[str, Any]:
        response = _rest_send(server, "DELETE", f"/jobs/{job_id}")
        cancel_statuses[job_id] = response.status_code
        return _rest_job_body(response, HTTPStatus.OK, HTTPStatus.ACCEPTED)

    return resume, cancel


def _mcp_steps(mcp: Client) -> tuple[_Step, _Step]:
    """The resume and cancel steps over the MCP tools of one open session."""

    async def resume(job_id: str) -> dict[str, Any]:
        return await _mcp_job(mcp, "resume_job", job_id)

    async def cancel(job_id: str) -> dict[str, Any]:
        return await _mcp_job(mcp, "cancel_job", job_id)

    return resume, cancel


def _cli_steps(server: SmokeServer) -> tuple[_Step, _Step]:
    """The resume and cancel steps through ``jobs resume --json`` and ``jobs cancel --json`` in real processes."""

    async def resume(job_id: str) -> dict[str, Any]:
        return await _cli_job(server, "resume", job_id)

    async def cancel(job_id: str) -> dict[str, Any]:
        return await _cli_job(server, "cancel", job_id)

    return resume, cancel


def _comparable(body: dict[str, Any], failed: _FailedImport) -> dict[str, Any]:
    """*body* with *failed*'s own archive path, collection name and job id replaced by placeholders and the clock fields dropped.

    Two failed imports of the same corrupted archive differ only in those names, so their bodies compare equal after a
    resume exactly when the interfaces agree (S1). ``updated_at`` is the volatile field the plan names; ``created_at`` is
    the other timestamp of a job made at another moment.
    """
    text = json.dumps(body, sort_keys=True)
    for value, placeholder in ((str(failed.archive), "<archive>"), (failed.job_id, "<job_id>"), (failed.collection, "<collection>")):
        text = text.replace(value, placeholder)
    return {key: value for key, value in json.loads(text).items() if key not in _VOLATILE_KEYS}


def _rest_job_body(response: httpx.Response, *statuses: HTTPStatus) -> dict[str, Any]:
    """The job body of a REST answer that must have one of *statuses*."""
    assert response.status_code in statuses, f"{response.request.method} {response.request.url.path}: {response.status_code} {response.text}"
    return response.json()


def _corrupted_copy(source: Path, target: Path) -> None:
    """Write *target* as *source* with one ``NOT_JSON`` line appended to ``documents.jsonl`` (members, names and every valid line unchanged)."""
    with tarfile.open(source, "r:gz") as reader, tarfile.open(target, "w:gz") as writer:
        for member in reader.getmembers():
            extracted = reader.extractfile(member)
            assert extracted is not None, member.name
            data = extracted.read()
            if member.name == DOCUMENTS_MEMBER:
                if data and not data.endswith(b"\n"):
                    data += b"\n"
                data += _CORRUPT_LINE
            member.size = len(data)
            writer.addfile(member, fileobj=io.BytesIO(data))


@pytest.fixture(scope="module")
def exported_archive(smoke_server: SmokeServer) -> _ExportedArchive:
    """Export ``smoke`` through the real server once and wait for ``DONE``: the source of every corrupted copy and the ``DONE`` job S6 and S17 use."""

    async def export() -> dict[str, Any]:
        async with _mcp_session(smoke_server) as mcp:
            started = await _mcp_ok(mcp, "export_collection", {"collection": _COLLECTION})
            return await _wait_mcp_job_ends(mcp, started["job_id"])

    ended = asyncio.run(export())
    assert ended["status"] == _DONE, ended
    archive = Path(ended["result"]["archive_path"])
    assert archive.is_file(), archive
    return _ExportedArchive(job_id=ended["job_id"], archive=archive)


@pytest.fixture(scope="module")
def failed_import_factory(
    smoke_server: SmokeServer, exported_archive: _ExportedArchive
) -> Iterator[Callable[[], Awaitable[_FailedImport]]]:
    """An async factory of ``FAILED`` imports (each with its own corrupted archive copy and a unique target collection); teardown deletes the collections and the copies."""
    collections: list[str] = []
    archives: list[Path] = []

    async def make() -> _FailedImport:
        suffix = uuid.uuid4().hex[:12]
        collection = f"resume-cancel-{suffix}"
        archive = exported_archive.archive.with_name(f"resume-cancel-{suffix}.tar.gz")
        _corrupted_copy(exported_archive.archive, archive)
        archives.append(archive)
        collections.append(collection)
        async with _mcp_session(smoke_server) as mcp:
            started = await _mcp_ok(
                mcp,
                "import_collection",
                {"collection": collection, "path": str(archive), "on_error": "fail"},
            )
            ended = await _wait_mcp_job_ends(mcp, started["job_id"])
        assert ended["status"] == _FAILED, ended
        assert archive.is_file()  # a resume needs it
        return _FailedImport(job_id=ended["job_id"], archive=archive, collection=collection)

    yield make

    for collection in collections:
        # A failed import creates no target (it fails while validating), so 404 is the normal answer.
        response = httpx.delete(f"{smoke_server.base_url}/collections/{collection}", headers=_headers(smoke_server), timeout=_HTTP_TIMEOUT_S)
        assert response.status_code in {HTTPStatus.OK, HTTPStatus.NOT_FOUND}, f"DELETE {collection}: {response.status_code} {response.text}"
    for archive in archives:
        archive.unlink(missing_ok=True)


async def test_e2e_mcp_resume_of_a_failed_import_answers_queued(
    smoke_server: SmokeServer, failed_import_factory: Callable[[], Awaitable[_FailedImport]]
) -> None:
    """``resume_job`` of a ``FAILED`` import (archive present) answers ``QUEUED`` with the same ``job_id``; the scheduler then runs it again and the corrupt line fails it again (S1 MCP leg)."""
    failed = await failed_import_factory()

    async with _mcp_session(smoke_server) as mcp:
        before = await _mcp_job(mcp, "get_job", failed.job_id)
        resumed = await _mcp_job(mcp, "resume_job", failed.job_id)
        ended = await _wait_mcp_job_ends(mcp, failed.job_id)

    assert before["status"] == _FAILED, before
    assert resumed["job_id"] == failed.job_id
    assert resumed["status"] == _QUEUED, resumed
    assert resumed["job_type"] == "import"
    assert resumed["collection"] == failed.collection
    assert set(resumed) == set(before)
    # The task really started again: the corrupt line is still there, so it ends ``FAILED`` once more.
    assert ended["status"] == _FAILED, ended
    assert ended["job_id"] == failed.job_id


async def test_e2e_mcp_resume_with_the_archive_unlinked_answers_source_not_found(
    smoke_server: SmokeServer, failed_import_factory: Callable[[], Awaitable[_FailedImport]]
) -> None:
    """Without its archive an import cannot resume: ``source_not_found`` with the fixed text, and the job is still ``FAILED`` (S4 MCP leg)."""
    failed = await failed_import_factory()
    failed.archive.unlink()

    async with _mcp_session(smoke_server) as mcp:
        refusal = await _mcp_call(mcp, "resume_job", {"job_id": failed.job_id})
        after = await _mcp_job(mcp, "get_job", failed.job_id)

    assert refusal["code"] == SOURCE_NOT_FOUND_CODE, refusal
    assert refusal["error"] == JOB_SOURCE_NOT_FOUND_DETAIL
    assert after["status"] == _FAILED, after


async def test_e2e_mcp_resume_of_a_done_export_names_done(smoke_server: SmokeServer, exported_archive: _ExportedArchive) -> None:
    """A ``DONE`` export is not resumable: ``job_not_failed`` whose text names ``DONE``, and the job is unchanged (S6 MCP leg)."""
    async with _mcp_session(smoke_server) as mcp:
        before = await _mcp_job(mcp, "get_job", exported_archive.job_id)
        refusal = await _mcp_call(mcp, "resume_job", {"job_id": exported_archive.job_id})
        after = await _mcp_job(mcp, "get_job", exported_archive.job_id)

    assert refusal["code"] == JOB_NOT_FAILED_CODE, refusal
    assert refusal["error"] == f"job is {_DONE}; {_ONLY_FAILED_RESUMES_TEXT}"
    assert before == after
    assert after["status"] == _DONE


@pytest.mark.parametrize("tool", ["resume_job", "cancel_job"])
async def test_e2e_mcp_resume_and_cancel_of_an_unknown_id_answer_not_found(smoke_server: SmokeServer, tool: str) -> None:
    """An unknown id answers ``not_found`` with ``Job not found`` on both tools (S7, S19 MCP legs)."""
    async with _mcp_session(smoke_server) as mcp:
        refusal = await _mcp_call(mcp, tool, {"job_id": _UNKNOWN_JOB_ID})

    assert refusal == {"error": _JOB_NOT_FOUND_TEXT, "code": NOT_FOUND_CODE}


async def test_e2e_mcp_cancel_of_a_done_export_returns_it_unchanged(smoke_server: SmokeServer, exported_archive: _ExportedArchive) -> None:
    """Cancelling a finished job writes nothing: the body equals ``get_job``'s before and after, field for field (S17 MCP leg)."""
    async with _mcp_session(smoke_server) as mcp:
        before = await _mcp_job(mcp, "get_job", exported_archive.job_id)
        cancelled = await _mcp_job(mcp, "cancel_job", exported_archive.job_id)
        after = await _mcp_job(mcp, "get_job", exported_archive.job_id)

    assert before["status"] == _DONE, before
    assert len(before) == _JOB_BODY_KEYS
    assert cancelled == before == after


async def test_e2e_mcp_resume_then_cancel_straight_away_ends_cancelled(
    smoke_server: SmokeServer, failed_import_factory: Callable[[], Awaitable[_FailedImport]]
) -> None:
    """A failed import is resumed and cancelled at once: ``QUEUED`` then ``CANCELLED``, still ``CANCELLED`` after a scheduler tick, and a later resume names ``CANCELLED`` (S16, S49 MCP leg)."""
    async with _mcp_session(smoke_server) as mcp:

        async def resume(job_id: str) -> dict[str, Any]:
            return await _mcp_job(mcp, "resume_job", job_id)

        async def cancel(job_id: str) -> dict[str, Any]:
            return await _mcp_job(mcp, "cancel_job", job_id)

        run = await _resume_then_cancel_straight_away(smoke_server, failed_import_factory, resume, cancel)
        job_id = run.failed.job_id
        await asyncio.sleep(_ONE_TICK_AND_A_SECOND_S)
        after = await _mcp_job(mcp, "get_job", job_id)
        later_resume = await _mcp_call(mcp, "resume_job", {"job_id": job_id})

    assert run.cancelled["job_type"] == "import"
    assert run.cancelled["collection"] == run.failed.collection
    assert after == run.cancelled  # the scheduler never started it: not a field moved, ``updated_at`` included
    assert later_resume["code"] == JOB_NOT_FAILED_CODE, later_resume
    assert later_resume["error"] == f"job is {_CANCELLED}; {_ONLY_FAILED_RESUMES_TEXT}"


async def test_e2e_rest_resume_of_a_failed_import_equals_the_mcp_body_minus_updated_at(
    smoke_server: SmokeServer, failed_import_factory: Callable[[], Awaitable[_FailedImport]]
) -> None:
    """One failed import per interface, each resumed: REST ``202`` and ``resume_job`` return the same body, status ``QUEUED``, and both jobs then fail again (S1 REST leg)."""
    rest_failed = await failed_import_factory()
    mcp_failed = await failed_import_factory()

    rest_response = _rest_send(smoke_server, "POST", f"/jobs/{rest_failed.job_id}/resume")
    async with _mcp_session(smoke_server) as mcp:
        mcp_body = await _mcp_job(mcp, "resume_job", mcp_failed.job_id)
    rest_body = _rest_job_body(rest_response, HTTPStatus.ACCEPTED)
    rest_ended = await _wait_rest_job_ends(smoke_server, rest_failed.job_id)
    mcp_ended = await _wait_rest_job_ends(smoke_server, mcp_failed.job_id)

    assert rest_body["status"] == mcp_body["status"] == _QUEUED
    assert len(rest_body) == len(mcp_body) == _JOB_BODY_KEYS
    assert rest_body["job_id"] == rest_failed.job_id
    assert mcp_body["job_id"] == mcp_failed.job_id
    assert _comparable(rest_body, rest_failed) == _comparable(mcp_body, mcp_failed)
    # The scheduler started both again: the corrupt line is still there.
    assert rest_ended["status"] == mcp_ended["status"] == _FAILED


async def test_e2e_rest_resume_errors_are_detail_bodies(
    smoke_server: SmokeServer, failed_import_factory: Callable[[], Awaitable[_FailedImport]], exported_archive: _ExportedArchive
) -> None:
    """Every REST resume error is ``{"detail": text}`` and nothing else: archive unlinked ``422``, ``DONE`` export ``409`` naming ``DONE``, unknown id ``404`` (S4, S6, S7, S11)."""
    failed = await failed_import_factory()
    failed.archive.unlink()

    source_missing = _rest_send(smoke_server, "POST", f"/jobs/{failed.job_id}/resume")
    not_failed = _rest_send(smoke_server, "POST", f"/jobs/{exported_archive.job_id}/resume")
    unknown = _rest_send(smoke_server, "POST", f"/jobs/{_UNKNOWN_JOB_ID}/resume")
    after = _rest_send(smoke_server, "GET", f"/jobs/{failed.job_id}")

    assert source_missing.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, source_missing.text
    assert source_missing.json() == {"detail": JOB_SOURCE_NOT_FOUND_DETAIL}
    assert not_failed.status_code == HTTPStatus.CONFLICT, not_failed.text
    assert not_failed.json() == {"detail": f"job is {_DONE}; {_ONLY_FAILED_RESUMES_TEXT}"}
    assert unknown.status_code == HTTPStatus.NOT_FOUND, unknown.text
    assert unknown.json() == {"detail": _JOB_NOT_FOUND_TEXT}
    for refusal in (source_missing, not_failed, unknown):
        assert set(refusal.json()) == {"detail"}, refusal.json()
        assert not set(_REST_ERROR_KEYS_OF_THE_OLD_BODY) & set(refusal.json())
    assert after.json()["status"] == _FAILED, after.text  # the refusal left the job alone


async def test_e2e_rest_cancel_of_a_done_export_answers_200_unchanged_and_unknown_id_404(
    smoke_server: SmokeServer, exported_archive: _ExportedArchive
) -> None:
    """``DELETE`` of a finished job writes nothing and answers ``200`` with the body ``GET`` reads before and after; an unknown id is ``404`` ``Job not found`` (S17, S19)."""
    path = f"/jobs/{exported_archive.job_id}"
    before = _rest_job_body(_rest_send(smoke_server, "GET", path), HTTPStatus.OK)
    cancelled = _rest_job_body(_rest_send(smoke_server, "DELETE", path), HTTPStatus.OK)
    after = _rest_job_body(_rest_send(smoke_server, "GET", path), HTTPStatus.OK)
    unknown = _rest_send(smoke_server, "DELETE", f"/jobs/{_UNKNOWN_JOB_ID}")

    assert before["status"] == _DONE, before
    assert len(before) == _JOB_BODY_KEYS
    assert cancelled == before == after
    assert unknown.status_code == HTTPStatus.NOT_FOUND, unknown.text
    assert unknown.json() == {"detail": _JOB_NOT_FOUND_TEXT}


async def test_e2e_cli_jobs_resume_json_equals_rest_and_mcp_for_one_failed_job_each(
    smoke_server: SmokeServer, failed_import_factory: Callable[[], Awaitable[_FailedImport]]
) -> None:
    """One failed import per interface, each resumed: ``jobs resume --json`` prints the REST ``202`` body and the ``resume_job`` body, status ``QUEUED`` (S1 CLI leg)."""
    cli_failed = await failed_import_factory()
    rest_failed = await failed_import_factory()
    mcp_failed = await failed_import_factory()

    cli_body = await _cli_job(smoke_server, "resume", cli_failed.job_id)
    rest_body = _rest_job_body(_rest_send(smoke_server, "POST", f"/jobs/{rest_failed.job_id}/resume"), HTTPStatus.ACCEPTED)
    async with _mcp_session(smoke_server) as mcp:
        mcp_body = await _mcp_job(mcp, "resume_job", mcp_failed.job_id)

    assert cli_body["status"] == rest_body["status"] == mcp_body["status"] == _QUEUED
    assert cli_body["job_id"] == cli_failed.job_id
    assert len(cli_body) == len(rest_body) == len(mcp_body) == _JOB_BODY_KEYS
    assert _comparable(cli_body, cli_failed) == _comparable(rest_body, rest_failed) == _comparable(mcp_body, mcp_failed)


async def test_e2e_cli_jobs_resume_text_mode_prints_the_detail_exit_0(
    smoke_server: SmokeServer, failed_import_factory: Callable[[], Awaitable[_FailedImport]]
) -> None:
    """Without ``--json`` the queued job prints as the detail (``key  value`` rows), exit 0 (S32)."""
    failed = await failed_import_factory()

    completed = await _cli_jobs(smoke_server, "resume", failed.job_id)

    assert completed.returncode == 0, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
    assert re.search(rf"^job_id\s+{re.escape(failed.job_id)}$", completed.stdout, re.MULTILINE), completed.stdout
    assert re.search(rf"^status\s+{_QUEUED}$", completed.stdout, re.MULTILINE), completed.stdout
    assert re.search(rf"^collection\s+{re.escape(failed.collection)}$", completed.stdout, re.MULTILINE), completed.stdout
    assert not completed.stdout.lstrip().startswith("{")  # the detail, not JSON


async def test_e2e_cli_jobs_resume_errors_print_server_text_exit_1(
    smoke_server: SmokeServer,
    failed_import_factory: Callable[[], Awaitable[_FailedImport]],
    exported_archive: _ExportedArchive,
    tmp_path: Path,
) -> None:
    """Each refusal prints one message on stderr and exits 1 with nothing on stdout: unknown id ``Job <id> not found.``, archive gone the ``422`` text, ``DONE`` export the ``409`` text, a missing ``--api-key`` the key hint (S36)."""
    failed = await failed_import_factory()
    failed.archive.unlink()
    no_key_env = {k: v for k, v in os.environ.items() if k not in ("ARCHON_SEARCH_API_KEY", "ARCHON_SEARCH_KEY_FILE")}
    no_key_env["ARCHON_SEARCH_DATA_DIR"] = str(tmp_path)  # an empty data dir: no key file to fall back on

    unknown = await _cli_jobs(smoke_server, "resume", _UNKNOWN_JOB_ID)
    source_missing = await _cli_jobs(smoke_server, "resume", failed.job_id)
    not_failed = await _cli_jobs(smoke_server, "resume", exported_archive.job_id)
    no_key = await _cli_jobs(smoke_server, "resume", exported_archive.job_id, with_key=False, env=no_key_env)

    expected = (
        (unknown, f"Job {_UNKNOWN_JOB_ID} not found."),
        (source_missing, JOB_SOURCE_NOT_FOUND_DETAIL),
        (not_failed, f"job is {_DONE}; {_ONLY_FAILED_RESUMES_TEXT}"),
        (no_key, _NO_API_KEY_TEXT),
    )
    for completed, text in expected:
        assert completed.returncode == _GENERAL_FAILURE_EXIT_CODE, f"{text!r}: stdout={completed.stdout!r} stderr={completed.stderr!r}"
        assert text in completed.stderr, completed.stderr
        assert completed.stdout == ""
    after = _rest_send(smoke_server, "GET", f"/jobs/{failed.job_id}")
    assert after.json()["status"] == _FAILED  # the refusal left the job alone


async def test_e2e_cli_jobs_resume_wait_on_a_job_that_fails_again_exits_1(
    smoke_server: SmokeServer, failed_import_factory: Callable[[], Awaitable[_FailedImport]]
) -> None:
    """``--wait`` polls the resumed job to its end: it fails on the corrupt line again, so the exit code is 1 and ``--json`` stdout holds only the final body (S34)."""
    failed = await failed_import_factory()

    completed = await _cli_jobs(
        smoke_server,
        "resume",
        failed.job_id,
        "--wait",
        "--json",
        "--timeout",
        str(_CLI_WAIT_TIMEOUT_S),
        timeout=_CLI_WAIT_RUN_TIMEOUT_S,
    )

    assert completed.returncode == _GENERAL_FAILURE_EXIT_CODE, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
    body = json.loads(completed.stdout)  # nothing but the body: progress lines go to stderr
    assert body["job_id"] == failed.job_id
    assert body["status"] == _FAILED, body
    assert body == _rest_job_body(_rest_send(smoke_server, "GET", f"/jobs/{failed.job_id}"), HTTPStatus.OK)


async def test_e2e_cli_jobs_cancel_of_a_done_export_prints_already_done_exit_0_and_repeat_cancel_has_no_already_line(
    smoke_server: SmokeServer,
    failed_import_factory: Callable[[], Awaitable[_FailedImport]],
    exported_archive: _ExportedArchive,
) -> None:
    """``jobs cancel`` never prompts (stdin is closed) and exits 0 for a finished job: a ``DONE`` export prints ``already DONE.`` and then the detail, a ``CANCELLED`` one the detail alone, twice over; ``--json`` prints the body REST and MCP return, never the ``already`` line (S17, S33)."""
    done_id = exported_archive.job_id
    already_done = f"Job {done_id} already {_DONE}."

    async with _mcp_session(smoke_server) as mcp:
        resume, cancel = _mcp_steps(mcp)
        cancelled = (await _resume_then_cancel_straight_away(smoke_server, failed_import_factory, resume, cancel)).cancelled
        cancelled_id = cancelled["job_id"]
        done_text = await _cli_jobs(smoke_server, "cancel", done_id)
        done_again = await _cli_jobs(smoke_server, "cancel", done_id)
        done_json = await _cli_job(smoke_server, "cancel", done_id)
        done_mcp = await _mcp_job(mcp, "cancel_job", done_id)
        cancelled_text = await _cli_jobs(smoke_server, "cancel", cancelled_id)
        cancelled_again = await _cli_jobs(smoke_server, "cancel", cancelled_id)
        cancelled_json = await _cli_job(smoke_server, "cancel", cancelled_id)
        cancelled_mcp = await _mcp_job(mcp, "cancel_job", cancelled_id)
    done_rest = _rest_job_body(_rest_send(smoke_server, "DELETE", f"/jobs/{done_id}"), HTTPStatus.OK)
    cancelled_rest = _rest_job_body(_rest_send(smoke_server, "DELETE", f"/jobs/{cancelled_id}"), HTTPStatus.OK)

    for completed in (done_text, done_again):
        assert completed.returncode == 0, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
        assert completed.stdout.splitlines()[0] == already_done, completed.stdout
        assert re.search(rf"^status\s+{_DONE}$", completed.stdout, re.MULTILINE), completed.stdout
    for completed in (cancelled_text, cancelled_again):
        assert completed.returncode == 0, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
        assert "already" not in completed.stdout, completed.stdout
        assert re.search(rf"^job_id\s+{re.escape(cancelled_id)}$", completed.stdout, re.MULTILINE), completed.stdout
        assert re.search(rf"^status\s+{_CANCELLED}$", completed.stdout, re.MULTILINE), completed.stdout
    assert done_json == done_rest == done_mcp
    assert cancelled_json == cancelled_rest == cancelled_mcp == cancelled
    assert done_json["status"] == _DONE
    assert cancelled_json["status"] == _CANCELLED


async def test_e2e_resume_then_cancel_on_each_interface_agree_with_get_job_and_jobs_show(
    smoke_server: SmokeServer, failed_import_factory: Callable[[], Awaitable[_FailedImport]]
) -> None:
    """A fresh failed import per interface is resumed and cancelled on that interface (``FAILED``, ``QUEUED``, ``CANCELLED``); ``get_job``, ``GET /jobs/{id}`` and ``jobs show`` read it back identically, it stays ``CANCELLED`` through a tick, and every interface refuses a resume naming ``CANCELLED`` (S16, S49)."""
    cancel_statuses: dict[str, int] = {}
    runs: dict[str, _ResumedThenCancelled] = {}
    async with _mcp_session(smoke_server) as mcp:
        steps = {"rest": _rest_steps(smoke_server, cancel_statuses), "mcp": _mcp_steps(mcp), "cli": _cli_steps(smoke_server)}
        for interface in _INTERFACES:
            resume, cancel = steps[interface]
            runs[interface] = await _resume_then_cancel_straight_away(smoke_server, failed_import_factory, resume, cancel)
        await asyncio.sleep(_ONE_TICK_AND_A_SECOND_S)

        conflict_text = f"job is {_CANCELLED}; {_ONLY_FAILED_RESUMES_TEXT}"
        for interface, run in runs.items():
            job_id = run.failed.job_id
            via_mcp = await _mcp_job(mcp, "get_job", job_id)
            via_rest = _rest_job_body(_rest_send(smoke_server, "GET", f"/jobs/{job_id}"), HTTPStatus.OK)
            via_cli = await _cli_job(smoke_server, "show", job_id, exit_code=_GENERAL_FAILURE_EXIT_CODE)  # ``jobs show`` exits 1 for a CANCELLED job
            assert via_mcp == via_rest == via_cli == run.cancelled, interface  # the scheduler never started it, ``updated_at`` included
            assert run.cancelled["status"] == _CANCELLED
            mcp_refusal = await _mcp_call(mcp, "resume_job", {"job_id": job_id})
            rest_refusal = _rest_send(smoke_server, "POST", f"/jobs/{job_id}/resume")
            cli_refusal = await _cli_jobs(smoke_server, "resume", job_id)
            assert mcp_refusal == {"error": conflict_text, "code": JOB_NOT_FAILED_CODE}, interface
            assert rest_refusal.status_code == HTTPStatus.CONFLICT, rest_refusal.text
            assert rest_refusal.json() == {"detail": conflict_text}
            assert cli_refusal.returncode == _GENERAL_FAILURE_EXIT_CODE
            assert conflict_text in cli_refusal.stderr, cli_refusal.stderr

    assert cancel_statuses[runs["rest"].failed.job_id] == HTTPStatus.OK  # ``CANCELLED`` is ``200``, ``202`` is for ``CANCELLING``
    assert (
        _comparable(runs["rest"].cancelled, runs["rest"].failed)
        == _comparable(runs["mcp"].cancelled, runs["mcp"].failed)
        == _comparable(runs["cli"].cancelled, runs["cli"].failed)
    )


async def test_e2e_cli_jobs_cancel_wait_on_a_just_resumed_job_exits_0(
    smoke_server: SmokeServer, failed_import_factory: Callable[[], Awaitable[_FailedImport]]
) -> None:
    """``jobs cancel --wait`` of a job resumed a moment ago exits 0 whichever way it ends: ``CANCELLED``, or ``FAILED`` again when the tick promoted it first; ``--json`` stdout holds only the final body (S35)."""
    failed = await failed_import_factory()
    resumed = _rest_job_body(_rest_send(smoke_server, "POST", f"/jobs/{failed.job_id}/resume"), HTTPStatus.ACCEPTED)

    completed = await _cli_jobs(smoke_server, "cancel", failed.job_id, "--wait", "--json", "--timeout", str(_CLI_WAIT_TIMEOUT_S))

    assert resumed["status"] == _QUEUED
    assert completed.returncode == 0, f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
    body = json.loads(completed.stdout)  # nothing but the body: progress lines go to stderr
    assert body["job_id"] == failed.job_id
    assert body["status"] in {_CANCELLED, _FAILED}, body
    assert body == _rest_job_body(_rest_send(smoke_server, "GET", f"/jobs/{failed.job_id}"), HTTPStatus.OK)


async def test_e2e_mcp_tools_list_names_resume_job_and_cancel_job_with_27_tools(smoke_server: SmokeServer) -> None:
    """On the real server (key store configured) both tools are listed with their ``job_id`` argument among exactly 27 tools; ``cancel_job`` is the destructive one (S27)."""
    async with _mcp_session(smoke_server) as mcp:
        tools = await mcp.list_tools()

    by_name = {tool.name: tool for tool in tools}
    assert len(tools) == len(by_name) == _TOOL_COUNT_WITH_A_KEY_STORE, sorted(by_name)
    for name in ("resume_job", "cancel_job"):
        schema = by_name[name].input_schema
        assert schema["required"] == ["job_id"], (name, schema)
        assert set(schema["properties"]) == {"job_id"}, (name, schema)
    assert by_name["cancel_job"].annotations is not None
    assert by_name["cancel_job"].annotations.destructive_hint is True
    assert by_name["resume_job"].annotations is not None
    assert by_name["resume_job"].annotations.destructive_hint is False
