"""``archon-search jobs`` CLI group.

Provides:

* ``archon-search jobs list``
  Tabular job listing with optional ``--status`` and ``--limit`` filters.

* ``archon-search jobs show <job_id>``
  Full-detail view of one job; ``--wait`` polls until completion.

* ``archon-search jobs status <job_id>``
  One-shot status check (legacy command, kept for backward compatibility).
"""
from __future__ import annotations

import functools
import json
from datetime import UTC

import click
import httpx

from archon_search.cli._helpers import (
    _CONNECT_FAIL,
    _DEFAULT_API_URL,
    _clean,
    _error_message,
    _json_payload,
    _poll_job,
    _poll_job_to_end,
    _resolve_api_key,
    _send_or_exit,
    _server_connect_fail_msg,
)

_EXIT_1_STATUSES = {"FAILED", "FAILED_EXPIRED", "CANCELLED"}
_DEFAULT_WAIT_TIMEOUT = 600  # 10 minutes
_OK_STATUS = 200
_NOT_FOUND_STATUS = 404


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
@click.option("--limit", default=50, show_default=True, type=click.IntRange(min=1, max=200), help="Maximum number of jobs to return (max: 200).")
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
def list_cmd(status: tuple[str, ...], limit: int, api_url: str, api_key: str | None) -> None:
    """List recent jobs, newest first."""
    key = _resolve_api_key(api_key)
    headers = {"Authorization": f"Bearer {key}"}
    base_url = api_url.rstrip("/")

    query_params: list[tuple[str, str | int]] = [("limit", limit)]
    for s in status:
        query_params.append(("status", s))

    try:
        resp = httpx.get(f"{base_url}/jobs", params=query_params, headers=headers)
    except _CONNECT_FAIL:
        click.echo(_server_connect_fail_msg(base_url), err=True)
        raise SystemExit(1)
    except httpx.HTTPError as exc:
        click.echo(f"Error contacting server: {exc}", err=True)
        raise SystemExit(1) from exc

    if resp.status_code != 200:
        click.echo(f"Error: server returned {resp.status_code}: {resp.text}", err=True)
        raise SystemExit(1)

    data = resp.json()
    items = data.get("items", [])
    total = data.get("total", len(items))

    if not items:
        click.echo("No jobs found.")
        return

    # Header
    click.echo(f"{'ID':<8}  {'TYPE':<18}  {'COLLECTION':<20}  {'STATUS':<14}  {'STARTED':<20}  ELAPSED")
    click.echo("-" * 94)
    for j in items:
        jid = _clean(j.get("job_id") or "")[:8]
        jtype = _clean(j.get("job_type") or "")[:18]
        col = _clean(j.get("collection") or "")[:20]
        st = _clean(j.get("status") or "")[:14]
        started = _clean(j.get("created_at") or "")[:19].replace("T", " ")
        elapsed = _fmt_elapsed(
            j.get("created_at", ""),
            j.get("updated_at", ""),
            j.get("status", ""),
        )
        click.echo(f"{jid:<8}  {jtype:<18}  {col:<20}  {st:<14}  {started:<20}  {elapsed}")

    if len(items) < total:
        click.echo(f"Showing {len(items)} of {total} jobs — use --limit to see more (max: 200).")
    else:
        click.echo(f"Showing {len(items)} of {total} jobs.")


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


@jobs.command("status")
@click.argument("job_id")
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
def status_cmd(job_id: str, api_url: str, api_key: str | None) -> None:
    """Print the current status of JOB_ID (one-shot, no polling).

    Exit codes:
    - 0 for DONE and all in-progress states (PENDING/QUEUED/RUNNING/CANCELLING)
    - 1 for FAILED, FAILED_EXPIRED, CANCELLED, or 404 (job not found)
    """
    key = _resolve_api_key(api_key)
    headers = {"Authorization": f"Bearer {key}"}
    base_url = api_url.rstrip("/")

    try:
        resp = httpx.get(f"{base_url}/jobs/{job_id}", headers=headers)
    except _CONNECT_FAIL:
        click.echo(_server_connect_fail_msg(base_url), err=True)
        raise SystemExit(1)
    except httpx.HTTPError as exc:
        click.echo(f"Error contacting server: {exc}", err=True)
        raise SystemExit(1) from exc

    if resp.status_code == 404:
        click.echo(f"Job not found: {job_id}", err=True)
        raise SystemExit(1)

    if resp.status_code != 200:
        click.echo(f"Error: server returned {resp.status_code}: {resp.text}", err=True)
        raise SystemExit(1)

    job = resp.json()
    current_status = job.get("status", "UNKNOWN")
    collection = job.get("collection", "")
    created_at = job.get("created_at", "")
    progress = job.get("progress")
    error = job.get("error")

    click.echo(f"job_id:     {_clean(job_id)}")
    click.echo(f"status:     {_clean(str(current_status))}")
    click.echo(f"collection: {_clean(str(collection))}")
    click.echo(f"created_at: {_clean(str(created_at))}")

    if progress is not None:
        click.echo(f"progress:   {_clean(str(progress))}")

    if current_status in _EXIT_1_STATUSES:
        if error:
            click.echo(f"error:      {_clean(str(error))}")
        raise SystemExit(1)
