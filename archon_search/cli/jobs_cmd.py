"""``archon-search jobs`` CLI group.

Provides:

* ``archon-search jobs list``
  Tabular job listing; ``--status``, ``--kind``, ``--source``, ``--limit`` and ``--cursor`` select the page,
  ``--json`` prints the REST body.

* ``archon-search jobs show <job_id>``
  Full-detail view of one job; ``--wait`` polls until completion.

* ``archon-search jobs resume <job_id>``
  Restart a ``FAILED`` export, import or migration job (``POST /jobs/{id}/resume``); prints the queued job. ``--wait``
  polls until the job ends and exits like ``jobs show``.

* ``archon-search jobs cancel <job_id>``
  Stop a waiting or running job (``DELETE /jobs/{id}``); never prompts and exits 0 for every success, a job that had
  already finished included (it prints ``Job <id> already <STATUS>.`` first for ``DONE``, ``FAILED`` and
  ``FAILED_EXPIRED``). ``--wait`` polls until the job ends and exits 0 for every end.
"""
from __future__ import annotations

import functools
import json
from collections.abc import Callable
from datetime import UTC

import click
import httpx

from archon_search.cli._helpers import (
    _DEFAULT_API_URL,
    _clean,
    _error_message,
    _given,
    _json_payload,
    _poll_job,
    _poll_job_to_end,
    _resolve_api_key,
    _send_or_exit,
)

_EXIT_1_STATUSES = {"FAILED", "FAILED_EXPIRED", "CANCELLED"}
# A `200` with one of these means the job had finished before the cancel; `CANCELLED` is left out because a fresh cancel
# of a QUEUED job answers the same `200` and REST cannot tell the two apart (plan Q30).
_ALREADY_FINISHED_STATUSES = frozenset({"DONE", "FAILED", "FAILED_EXPIRED"})
_DEFAULT_WAIT_TIMEOUT = 600  # 10 minutes
_OK_STATUS = 200
_ACCEPTED_STATUS = 202
_JOB_CONTROL_SUCCESS_STATUSES = frozenset({_OK_STATUS, _ACCEPTED_STATUS})
_NOT_FOUND_STATUS = 404
_ID_WIDTH = 36  # a full UUID, so an id copied from the table is accepted by ``jobs show``
_COLUMN_GAP = "  "
_ROW_TAIL_HEADER = f"{'TYPE':<18}  {'COLLECTION':<20}  {'STATUS':<14}  {'STARTED':<20}  ELAPSED"
_TABLE_WIDTH = _ID_WIDTH + len(_COLUMN_GAP) + len(_ROW_TAIL_HEADER)
_TEXT_ITEM_FIELDS = ("job_id", "job_type", "collection", "status", "created_at", "updated_at")


def _list_body_problem(data: object) -> str | None:
    """Why *data* is not a job-list body (``None`` when it is one)."""
    if not isinstance(data, dict):
        return "expected a JSON object"
    items = data.get("items")
    if not isinstance(items, list) or not all(isinstance(j, dict) for j in items):
        return "'items' is missing or not a list of objects"
    if any(not isinstance(j.get(field), str | None) for j in items for field in _TEXT_ITEM_FIELDS):
        return "a job has a field that is not text"
    total = data.get("total")
    if isinstance(total, bool) or not isinstance(total, int):
        return "'total' is missing or not a number"
    if "next_cursor" not in data or not isinstance(data["next_cursor"], str | None):
        return "'next_cursor' is missing or not text"
    return None


def _fmt_elapsed(created_at: str, updated_at: str, status: str) -> str:
    """Return a human-readable elapsed duration string."""
    from datetime import datetime

    try:
        start = datetime.fromisoformat(created_at)
        if status in _EXIT_1_STATUSES or status == "DONE":
            end = datetime.fromisoformat(updated_at)
        else:
            end = datetime.now(UTC)
        secs = max(0, int((end - start).total_seconds()))
    except (ValueError, TypeError):
        return "-"
    if secs < 60:
        return f"{secs}s"
    return f"{secs // 60}m {secs % 60}s"


def _print_job_detail(job: dict) -> None:
    """Print full detail of a job dict."""
    fields = [
        ("job_id", job.get("job_id", "")),
        ("job_type", job.get("job_type", "")),
        ("status", job.get("status", "")),
        ("collection", job.get("collection", "")),
        ("source", job.get("source", "")),
        ("source_path", job.get("source_path", "")),
        ("created_at", job.get("created_at", "")),
        ("updated_at", job.get("updated_at", "")),
    ]
    result = job.get("result")
    if result is not None:
        fields.append(("result", result))
    progress = job.get("progress")
    if progress is not None:
        fields.append(("progress", progress))
    error = job.get("error")
    if error:
        fields.append(("error", error))

    width = max(len(k) for k, _ in fields)
    for k, v in fields:
        click.echo(f"{k:<{width}}  {_clean(str(v))}")


def _echo_json(job: dict) -> None:
    """Print *job* as the REST body: indent 2, sorted keys, nothing else on stdout."""
    click.echo(json.dumps(job, indent=2, sort_keys=True))


def _job_body_or_exit(resp: httpx.Response) -> dict:
    """The job object of a successful job-control answer; any other body prints one stderr message and exits 1."""
    try:
        job = _json_payload(resp)
    except ValueError as exc:
        click.echo(f"Error: server returned unexpected response: {_clean(str(exc))}", err=True)
        raise SystemExit(1)
    if not isinstance(job, dict):
        click.echo("Error: server returned unexpected response: expected a JSON object", err=True)
        raise SystemExit(1)
    if not isinstance(job.get("status"), str):
        click.echo("Error: server returned unexpected response: 'status' is missing or not text", err=True)
        raise SystemExit(1)
    return job


def _job_control_answer_or_exit(base_url: str, job_id: str, send: Callable[[], httpx.Response]) -> dict:
    """Send a job-control request and return the job of its `200` or `202` answer.

    A `404` prints ``Job <id> not found.``, any other status prints the server's message, and an unexpected body
    prints one message; each exits 1.
    """
    resp = _send_or_exit(base_url, send)
    if resp.status_code == _NOT_FOUND_STATUS:
        click.echo(f"Job {job_id} not found.", err=True)
        raise SystemExit(1)
    if resp.status_code not in _JOB_CONTROL_SUCCESS_STATUSES:
        click.echo(_error_message(resp), err=True)
        raise SystemExit(1)
    return _job_body_or_exit(resp)


def _poll_control_job_to_end(job_id: str, base_url: str, headers: dict, timeout: int, json_flag: bool) -> dict:
    """Poll *job_id* to a terminal status; ``{}`` after a timeout or an interrupt (the helper printed why).

    With ``--json`` the progress and interrupt lines go to stderr so stdout holds only the body.
    """
    return _poll_job_to_end(
        job_id,
        base_url,
        headers,
        timeout_seconds=timeout,
        echo=functools.partial(click.echo, err=True) if json_flag else None,
    )


def _exit_for_failure_status(job: dict) -> None:
    """Exit 1 when *job* ended FAILED, FAILED_EXPIRED or CANCELLED."""
    status = job.get("status")
    if isinstance(status, str) and status in _EXIT_1_STATUSES:
        raise SystemExit(1)


@click.group("jobs")
def jobs() -> None:
    """Job management commands."""


@jobs.command("list")
@click.option(
    "--status",
    multiple=True,
    metavar="STATUS",
    help="Filter by status (repeatable: --status running --status queued).",
)
@click.option(
    "--kind",
    multiple=True,
    metavar="KIND",
    help="Filter by job kind (repeatable: --kind export --kind ingest).",
)
@click.option(
    "--source",
    multiple=True,
    metavar="SOURCE",
    help="Filter by job source (repeatable: --source user --source backup).",
)
@click.option("--limit", default=50, show_default=True, type=click.IntRange(min=1, max=200), help="Maximum number of jobs to return (max: 200).")
@click.option("--cursor", default=None, help="Continue after this job id (the value on the 'Next page:' line).")
@click.option("--json", "json_flag", is_flag=True, default=False, help="Print the full response as JSON.")
@click.option(
    "--api-url",
    default=_DEFAULT_API_URL,
    show_default=True,
    help="Base URL of the archon-search server.",
)
@click.option(
    "--api-key",
    default=None,
    help="API key (falls back to ARCHON_SEARCH_API_KEY env var or the key file).",
)
def list_cmd(
    status: tuple[str, ...],
    kind: tuple[str, ...],
    source: tuple[str, ...],
    limit: int,
    cursor: str | None,
    json_flag: bool,
    api_url: str,
    api_key: str | None,
) -> None:
    """List recent jobs, newest first."""
    key = _resolve_api_key(api_key)
    headers = {"Authorization": f"Bearer {key}"}
    base_url = api_url.rstrip("/")

    query_params: list[tuple[str, object]] = [("limit", limit)]
    query_params.extend(("status", s) for s in status)
    query_params.extend(("kind", k) for k in kind)
    query_params.extend(("source", s) for s in source)
    query_params.extend(_given(cursor=cursor).items())

    resp = _send_or_exit(base_url, lambda: httpx.get(f"{base_url}/jobs", params=query_params, headers=headers))
    if resp.status_code != _OK_STATUS:
        click.echo(_error_message(resp), err=True)
        raise SystemExit(1)

    try:
        data = _json_payload(resp)
    except ValueError as exc:
        click.echo(f"Error: server returned unexpected response: {_clean(str(exc))}", err=True)
        raise SystemExit(1)
    problem = _list_body_problem(data)
    if problem:
        click.echo(f"Error: server returned unexpected response: {problem}", err=True)
        raise SystemExit(1)

    if json_flag:
        _echo_json(data)
        return

    items = data["items"]
    total = data["total"]
    if total == 0 and not items:
        click.echo("No jobs found.")
        return

    click.echo(f"{'ID':<{_ID_WIDTH}}{_COLUMN_GAP}{_ROW_TAIL_HEADER}")
    click.echo("-" * _TABLE_WIDTH)
    for j in items:
        jid = _clean(j.get("job_id") or "")
        jtype = _clean(j.get("job_type") or "")[:18]
        col = _clean(j.get("collection") or "")[:20]
        st = _clean(j.get("status") or "")[:14]
        started = _clean(j.get("created_at") or "")[:19].replace("T", " ")
        elapsed = _fmt_elapsed(
            j.get("created_at", ""),
            j.get("updated_at", ""),
            j.get("status", ""),
        )
        click.echo(f"{jid:<{_ID_WIDTH}}  {jtype:<18}  {col:<20}  {st:<14}  {started:<20}  {elapsed}")

    click.echo(f"Showing {len(items)} of {total} jobs.")
    if data["next_cursor"] is not None:
        click.echo(f"Next page: --cursor {_clean(data['next_cursor'])}")


@jobs.command("show")
@click.argument("job_id")
@click.option(
    "--wait/--no-wait",
    default=False,
    help="Poll until the job reaches a terminal status.",
)
@click.option(
    "--timeout",
    default=_DEFAULT_WAIT_TIMEOUT,
    show_default=True,
    type=click.IntRange(min=1),
    metavar="SECONDS",
    help="Maximum seconds to wait (only with --wait).",
)
@click.option("--json", "json_flag", is_flag=True, default=False, help="Print the full response as JSON.")
@click.option(
    "--api-url",
    default=_DEFAULT_API_URL,
    show_default=True,
    help="Base URL of the archon-search server.",
)
@click.option(
    "--api-key",
    default=None,
    help="API key (falls back to ARCHON_SEARCH_API_KEY env var or the key file).",
)
def show_cmd(
    job_id: str,
    wait: bool,
    timeout: int,
    json_flag: bool,
    api_url: str,
    api_key: str | None,
) -> None:
    """Show full detail for JOB_ID. Use --wait to poll until completion."""
    key = _resolve_api_key(api_key)
    headers = {"Authorization": f"Bearer {key}"}
    base_url = api_url.rstrip("/")

    if wait and json_flag:
        job = _poll_job_to_end(
            job_id, base_url, headers, timeout_seconds=timeout, echo=functools.partial(click.echo, err=True)
        )
        if job:
            _echo_json(job)
            _exit_for_failure_status(job)
        return

    if wait:
        job = _poll_job(job_id, base_url, headers, timeout_seconds=timeout)
        if not job:
            # KeyboardInterrupt or timeout — _poll_job already printed a message.
            return
        _print_job_detail(job)
        return

    resp = _send_or_exit(base_url, lambda: httpx.get(f"{base_url}/jobs/{job_id}", headers=headers))
    if resp.status_code == _NOT_FOUND_STATUS:
        click.echo(f"Job {job_id} not found.", err=True)
        raise SystemExit(1)
    if resp.status_code != _OK_STATUS:
        click.echo(_error_message(resp), err=True)
        raise SystemExit(1)

    try:
        job = _json_payload(resp)
    except ValueError as exc:
        click.echo(f"Error: server returned unexpected response: {_clean(str(exc))}", err=True)
        raise SystemExit(1)
    if not isinstance(job, dict):
        click.echo("Error: server returned unexpected response: expected a JSON object", err=True)
        raise SystemExit(1)
    if not isinstance(job.get("status"), str):
        click.echo("Error: server returned unexpected response: 'status' is missing or not text", err=True)
        raise SystemExit(1)

    if json_flag:
        _echo_json(job)
    else:
        _print_job_detail(job)
    _exit_for_failure_status(job)


@jobs.command("resume")
@click.argument("job_id")
@click.option(
    "--wait/--no-wait",
    default=False,
    help="Poll until the resumed job reaches a terminal status.",
)
@click.option(
    "--timeout",
    default=_DEFAULT_WAIT_TIMEOUT,
    show_default=True,
    type=click.IntRange(min=1),
    metavar="SECONDS",
    help="Maximum seconds to wait (only with --wait).",
)
@click.option("--json", "json_flag", is_flag=True, default=False, help="Print the full response as JSON.")
@click.option(
    "--api-url",
    default=_DEFAULT_API_URL,
    show_default=True,
    help="Base URL of the archon-search server.",
)
@click.option(
    "--api-key",
    default=None,
    help="API key (falls back to ARCHON_SEARCH_API_KEY env var or the key file).",
)
def resume_cmd(
    job_id: str,
    wait: bool,
    timeout: int,
    json_flag: bool,
    api_url: str,
    api_key: str | None,
) -> None:
    """Restart the FAILED export, import or migration job JOB_ID. Use --wait to poll until it ends."""
    key = _resolve_api_key(api_key)
    headers = {"Authorization": f"Bearer {key}"}
    base_url = api_url.rstrip("/")

    job = _job_control_answer_or_exit(
        base_url, job_id, lambda: httpx.post(f"{base_url}/jobs/{job_id}/resume", headers=headers)
    )

    if wait:
        job = _poll_control_job_to_end(job_id, base_url, headers, timeout, json_flag)
        if not job:
            # KeyboardInterrupt or timeout — _poll_job_to_end already printed a message.
            return

    if json_flag:
        _echo_json(job)
    else:
        _print_job_detail(job)
    if wait:
        _exit_for_failure_status(job)


@jobs.command("cancel")
@click.argument("job_id")
@click.option(
    "--wait/--no-wait",
    default=False,
    help="Poll until the job reaches a terminal status.",
)
@click.option(
    "--timeout",
    default=_DEFAULT_WAIT_TIMEOUT,
    show_default=True,
    type=click.IntRange(min=1),
    metavar="SECONDS",
    help="Maximum seconds to wait (only with --wait).",
)
@click.option("--json", "json_flag", is_flag=True, default=False, help="Print the full response as JSON.")
@click.option(
    "--api-url",
    default=_DEFAULT_API_URL,
    show_default=True,
    help="Base URL of the archon-search server.",
)
@click.option(
    "--api-key",
    default=None,
    help="API key (falls back to ARCHON_SEARCH_API_KEY env var or the key file).",
)
def cancel_cmd(
    job_id: str,
    wait: bool,
    timeout: int,
    json_flag: bool,
    api_url: str,
    api_key: str | None,
) -> None:
    """Stop the waiting or running job JOB_ID; a finished job is shown as it is. Use --wait to poll until it ends."""
    key = _resolve_api_key(api_key)
    headers = {"Authorization": f"Bearer {key}"}
    base_url = api_url.rstrip("/")

    job = _job_control_answer_or_exit(
        base_url, job_id, lambda: httpx.delete(f"{base_url}/jobs/{job_id}", headers=headers)
    )

    if wait:
        job = _poll_control_job_to_end(job_id, base_url, headers, timeout, json_flag)
        if not job:
            # KeyboardInterrupt or timeout — _poll_job_to_end already printed a message.
            return

    if json_flag:
        _echo_json(job)
        return
    if not wait and job["status"] in _ALREADY_FINISHED_STATUSES:
        click.echo(f"Job {_clean(job_id)} already {_clean(job['status'])}.")
    _print_job_detail(job)
