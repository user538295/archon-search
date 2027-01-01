"""archon-search ingest subcommand."""
from __future__ import annotations

import json
from pathlib import Path
from typing import NoReturn

import click
import httpx

from archon_search.cli._helpers import (
    _DEFAULT_API_URL,
    _LOCK_WAITING_REQUEST_TIMEOUT_S,
    _clean,
    _error_message,
    _is_list_of_objects,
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
@click.option(
    "--documents",
    "documents_path",
    default=None,
    # readable=False: an unreadable file is one error line and exit 1, not click's usage error.
    type=click.Path(readable=False, path_type=Path),
    help="JSON file holding a list of {text, source_path} objects to ingest, instead of --path",
)
@click.option(
    "--collection",
    default=None,
    help="Collection name (required with --documents; with --path it defaults to the file or directory name)",
)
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
def ingest(
    ingest_path: Path | None,
    documents_path: Path | None,
    collection: str | None,
    wait_flag: bool,
    api_url: str,
    api_key: str | None,
) -> None:
    """Ingest a file or directory, or prepared documents, into a collection."""
    body: dict
    if documents_path is not None:
        if ingest_path is not None:
            raise click.UsageError("give either path or documents, not both")
        if collection is None:
            raise click.UsageError("--documents needs --collection")
        body = {"collection": collection, "documents": _documents_or_exit(documents_path)}
    elif ingest_path is not None:
        if collection is None:
            collection = path_to_collection_name(str(ingest_path))
        body = {"collection": collection, "path": str(ingest_path.expanduser().resolve())}
    else:
        click.echo("Error: give path or documents", err=True)
        raise SystemExit(1)
    _require_sendable(body, "the documents file" if documents_path is not None else "the path or collection name")

    key = _resolve_api_key(api_key)
    headers = {"Authorization": f"Bearer {key}", "X-Ingested-By": "cli"}
    base_url = api_url.rstrip("/")
    post_url = f"{base_url}/ingest"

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
    click.echo(f"Ingest job submitted: {_clean(job_id)}. Collection: '{_clean(collection)}'")
    click.echo(f"Track progress with: archon-search jobs show {_clean(job_id)}")

    if wait_flag:
        job = _poll_job(job_id, base_url, headers)
        if job:
            not_added = (job.get("result") or {}).get("file_results")
            if not_added:
                _exit_not_everything_added(collection, not_added)
            click.echo(f"Ingest complete for '{_clean(collection)}'.")


def _documents_or_exit(documents_path: Path) -> list[dict]:
    """The list of objects in *documents_path*, as it is; anything else prints one ``Error:`` line and exits 1."""
    try:
        documents = json.loads(documents_path.read_bytes(), parse_constant=_refuse_constant)
    except OSError as exc:
        click.echo(f"Error: cannot read the documents file: {_clean(exc.strerror or type(exc).__name__)}", err=True)
        raise SystemExit(1)
    except (ValueError, RecursionError):  # not text, not JSON, or nested too deep to read
        click.echo("Error: the documents file is not JSON", err=True)
        raise SystemExit(1)
    if not _is_list_of_objects(documents):
        click.echo("Error: the documents file is not a list of objects", err=True)
        raise SystemExit(1)
    return documents


def _require_sendable(body: dict, source: str) -> None:
    """Exit 1, naming *source*, when *body* cannot be encoded as the request is (a lone surrogate, an infinite number)."""
    try:
        json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
    except ValueError:
        click.echo(f"Error: {source} holds a value that cannot be sent", err=True)
        raise SystemExit(1)


def _refuse_constant(name: str) -> NoReturn:
    """``NaN`` and ``Infinity`` are not JSON, though ``json`` reads them unless told otherwise."""
    raise ValueError(name)


def _exit_not_everything_added(collection: str, not_added: list[dict]) -> NoReturn:
    """Print each item of *not_added* with its reason on stderr and exit ``_EXIT_NOT_EVERYTHING_ADDED``.

    An entry of an older server has no ``source_path`` and ``error``: its ``doc_id`` and ``code`` are printed.
    """
    click.echo(f"Not everything was added to '{_clean(collection)}': {len(not_added)} not added.", err=True)
    for entry in not_added:
        item = entry.get("source_path") or entry.get("doc_id")
        reason = entry.get("error") or entry.get("code")
        click.echo(f"{_clean(str(item))}: {_clean(str(reason))}", err=True)
    raise SystemExit(_EXIT_NOT_EVERYTHING_ADDED)
