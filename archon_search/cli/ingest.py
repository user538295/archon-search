"""archon-search ingest subcommand."""
from __future__ import annotations

from pathlib import Path
from typing import NoReturn

import click
import httpx

from archon_search.cli._helpers import (
    _DEFAULT_API_URL,
    _LOCK_WAITING_REQUEST_TIMEOUT_S,
    _clean,
    _error_message,
    _object_body_or_exit,
    _poll_job,
    _resolve_api_key,
    _send_or_exit,
    _unexpected_shape_exit,
)
from archon_search.sync import path_to_collection_name

# Process exit code of ``--wait`` when the job is DONE but not everything was added. 2 is taken: click's usage error,
# and an unsuccessful job under ``export --wait`` and ``import --wait``.
_EXIT_NOT_EVERYTHING_ADDED = 3


@click.command()
@click.option("--path", "ingest_path", default=None, type=click.Path(path_type=Path), help="File or directory to ingest")
@click.option("--collection", default=None, help="Collection name (defaults to path basename or file stem)")
@click.option("--wait", "wait_flag", is_flag=True, default=False, help="Poll until the ingest job completes")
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
def ingest(ingest_path: Path | None, collection: str | None, wait_flag: bool, api_url: str, api_key: str | None) -> None:
    """Ingest documents from a file or directory into a collection."""
    if ingest_path is None:
        click.echo("Error: --path is required.", err=True)
        raise SystemExit(1)

    collection_name = collection or path_to_collection_name(str(ingest_path))

    key = _resolve_api_key(api_key)
    headers = {"Authorization": f"Bearer {key}", "X-Ingested-By": "cli"}
    base_url = api_url.rstrip("/")
    post_url = f"{base_url}/ingest"

    body: dict = {"collection": collection_name, "path": str(Path(ingest_path).expanduser().resolve())}

    resp = _send_or_exit(
        base_url,
        lambda: httpx.post(post_url, json=body, headers=headers, timeout=_LOCK_WAITING_REQUEST_TIMEOUT_S),
    )
    if resp.status_code != 202:
        click.echo(_error_message(resp), err=True)
        raise SystemExit(1)

    job_id = _object_body_or_exit(resp).get("job_id")
    if not isinstance(job_id, str):
        _unexpected_shape_exit("a job_id")
    click.echo(f"Ingest job submitted: {_clean(job_id)}. Collection: '{_clean(collection_name)}'")
    click.echo(f"Track progress with: archon-search jobs show {_clean(job_id)}")

    if wait_flag:
        job = _poll_job(job_id, base_url, headers)
        if job:
            not_added = (job.get("result") or {}).get("file_results")
            if not_added:
                _exit_not_everything_added(collection_name, not_added)
            click.echo(f"Ingest complete for '{_clean(collection_name)}'.")


def _exit_not_everything_added(collection_name: str, not_added: list[dict]) -> NoReturn:
    """Print each item of *not_added* with its reason on stderr and exit ``_EXIT_NOT_EVERYTHING_ADDED``.

    An entry of an older server has no ``source_path`` and ``error``: its ``doc_id`` and ``code`` are printed.
    """
    click.echo(f"Not everything was added to '{_clean(collection_name)}': {len(not_added)} not added.", err=True)
    for entry in not_added:
        item = entry.get("source_path") or entry.get("doc_id")
        reason = entry.get("error") or entry.get("code")
        click.echo(f"{_clean(str(item))}: {_clean(str(reason))}", err=True)
    raise SystemExit(_EXIT_NOT_EVERYTHING_ADDED)
