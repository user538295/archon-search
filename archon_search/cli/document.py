"""``archon-search document`` CLI group.

* ``archon-search document list <name>``
  One page of a collection's documents, ordered by path (``GET /collections/{name}/documents``); ``--limit`` and
  ``--cursor`` select the page, ``--json`` prints the REST body.
* ``archon-search document expiring <collection>``
  One page of the files that are overdue or expire within a window, soonest first
  (``GET /collections/{name}/expiring``); ``--within-hours``, ``--limit`` and ``--cursor`` select it, ``--json``
  prints the REST body.
* ``archon-search document delete <collection> <doc_id>``
  Remove one document from the search index (``DELETE /collections/{name}/documents/{doc_id}``) with no prompt;
  the file on disk is kept. ``--json`` prints the REST body.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import NoReturn

import click
import httpx

from archon_search.cli._helpers import (
    _DEFAULT_API_URL,
    _LOCK_WAITING_REQUEST_TIMEOUT_S,
    _clean,
    _collection_segment,
    _echo_json,
    _error_message,
    _given,
    _is_int,
    _object_body_or_exit,
    _page_envelope_problem,
    _path_segment,
    _resolve_api_key,
    _send_or_exit,
)
from archon_search.constants import EXPIRING_MAX_WITHIN_HOURS, EXPIRING_MIN_WITHIN_HOURS

_ID_WIDTH = 64  # a full document id (SHA-256 hex)
_CHUNKS_WIDTH = 6
_INDEXED_WIDTH = 19  # ``YYYY-MM-DD HH:MM:SS``
_HEADER = f"{'ID':<{_ID_WIDTH}}  {'CHUNKS':<{_CHUNKS_WIDTH}}  {'INDEXED':<{_INDEXED_WIDTH}}  PATH"
_TEXT_ITEM_FIELDS = ("doc_id", "source_path", "indexed_at")
_EXPIRES_WIDTH = 19  # ``YYYY-MM-DD HH:MM:SS``
_EXPIRING_WIDTH = 14  # ``N of M``
_STATUS_WIDTH = 7  # ``overdue``
_EXPIRING_HEADER = (
    f"{'ID':<{_ID_WIDTH}}  {'EXPIRES (UTC)':<{_EXPIRES_WIDTH}}  {'EXPIRING':<{_EXPIRING_WIDTH}}  "
    f"{'STATUS':<{_STATUS_WIDTH}}  PATH"
)
_EXPIRING_TEXT_FIELDS = ("doc_id", "source_path", "earliest_expires_at")
_EXPIRING_COUNT_FIELDS = ("expiring_chunk_count", "chunk_count")
_RETURN_NOTE = "The file on disk is kept: a later sync or reindex can add the document again if it is still there."


def _list_body_problem(data: dict) -> str | None:
    """Why *data* is not a document page (``None`` when it is one)."""
    problem = _page_envelope_problem(data)
    if problem:
        return problem
    for item in data["items"]:
        if not all(isinstance(item.get(field), str) for field in _TEXT_ITEM_FIELDS):
            return "a document has a field that is not text"
        if not _is_int(item.get("chunk_count")):
            return "a document's 'chunk_count' is missing or not a number"
        scopes = item.get("scopes")
        if not isinstance(scopes, list) or not all(isinstance(scope, str) for scope in scopes):
            return "a document's 'scopes' is missing or not a list of text"
    return None


def _row(item: dict) -> str:
    indexed = item["indexed_at"][:_INDEXED_WIDTH].replace("T", " ")
    row = (
        f"{_clean(item['doc_id']):<{_ID_WIDTH}}  {item['chunk_count']:<{_CHUNKS_WIDTH}}  "
        f"{_clean(indexed):<{_INDEXED_WIDTH}}  {_clean(item['source_path'])}"
    )
    if item["scopes"]:
        row += f"  scopes={_clean(','.join(item['scopes']))}"
    return row


def _expiring_body_problem(data: dict) -> str | None:
    """Why *data* is not an expiring-files page (``None`` when it is one)."""
    problem = _page_envelope_problem(data)
    if problem:
        return problem
    if not _is_int(data.get("within_hours")):
        return "'within_hours' is missing or not a number"
    for item in data["items"]:
        if not all(isinstance(item.get(field), str) for field in _EXPIRING_TEXT_FIELDS):
            return "a file has a field that is not text"
        if not all(_is_int(item.get(field)) for field in _EXPIRING_COUNT_FIELDS):
            return "a file's chunk count is missing or not a number"
        if not isinstance(item.get("overdue"), bool):
            return "a file's 'overdue' is missing or not true or false"
    return None


def _expiring_row(item: dict) -> str:
    expires = item["earliest_expires_at"][:_EXPIRES_WIDTH].replace("T", " ")
    counts = f"{item['expiring_chunk_count']} of {item['chunk_count']}"
    status = "overdue" if item["overdue"] else ""
    return (
        f"{_clean(item['doc_id']):<{_ID_WIDTH}}  {_clean(expires):<{_EXPIRES_WIDTH}}  "
        f"{counts:<{_EXPIRING_WIDTH}}  {status:<{_STATUS_WIDTH}}  {_clean(item['source_path'])}"
    )


def _refuse(line: str) -> NoReturn:
    click.echo(line, err=True)
    raise SystemExit(1)


def _page_or_exit(
    collection: str,
    route: str,
    body_problem: Callable[[dict], str | None],
    api_url: str,
    api_key: str | None,
    *,
    cursor: str | None,
    **query: object,
) -> dict:
    """The checked page of ``GET /collections/{collection}/{route}``; any failure prints one line and exits 1."""
    segment = _collection_segment(collection, not_found="Collection")
    headers = {"Authorization": f"Bearer {_resolve_api_key(api_key)}"}
    base_url = api_url.rstrip("/")
    if cursor is not None:
        cursor = cursor.encode(errors="replace").decode()  # a non-UTF-8 byte of argv becomes "?": the server answers 422
    params = _given(**query, cursor=cursor)
    url = f"{base_url}/collections/{segment}/{route}"

    resp = _send_or_exit(base_url, lambda: httpx.get(url, params=params, headers=headers))
    if resp.status_code == 404:
        _refuse(f"Collection '{_clean(collection)}' not found.")
    if resp.status_code != 200:
        _refuse(_error_message(resp))

    data = _object_body_or_exit(resp)
    problem = body_problem(data)
    if problem:
        _refuse(f"Error: server returned unexpected response: {problem}")
    return data


@click.group("document")
def document() -> None:
    """Document commands."""


@document.command("list")
@click.argument("name")
@click.option("--limit", default=50, show_default=True, type=click.IntRange(min=1, max=200), help="Maximum number of documents to return (max: 200).")
@click.option("--cursor", default=None, help="Continue after this marker (the value on the 'Next page:' line).")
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
def list_cmd(name: str, limit: int, cursor: str | None, json_flag: bool, api_url: str, api_key: str | None) -> None:
    """List the documents of collection NAME, ordered by path."""
    data = _page_or_exit(name, "documents", _list_body_problem, api_url, api_key, limit=limit, cursor=cursor)

    if json_flag:
        _echo_json(data)
        return

    items = data["items"]
    total = data["total"]
    if total == 0 and not items:
        click.echo("No documents found.")
        return

    click.echo(_HEADER)
    click.echo("-" * len(_HEADER))
    for item in items:
        click.echo(_row(item))
    click.echo(f"Showing {len(items)} of {total} documents.")
    if data["next_cursor"] is not None:
        click.echo(f"Next page: --cursor {_clean(data['next_cursor'])}")


@document.command("expiring")
@click.argument("collection")
@click.option(
    "--within-hours",
    default=None,
    type=click.IntRange(min=EXPIRING_MIN_WITHIN_HOURS, max=EXPIRING_MAX_WITHIN_HOURS),
    help="List files expiring within this many hours. Default: the window of --cursor, else 24.",
)
@click.option("--limit", default=50, show_default=True, type=click.IntRange(min=1, max=200), help="Maximum number of files to return (max: 200).")
@click.option("--cursor", default=None, help="Continue after this marker (the value on the 'Next page:' line).")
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
def expiring_cmd(
    collection: str,
    within_hours: int | None,
    limit: int,
    cursor: str | None,
    json_flag: bool,
    api_url: str,
    api_key: str | None,
) -> None:
    """List the files of COLLECTION that are overdue or expire soon, soonest first."""
    data = _page_or_exit(
        collection,
        "expiring",
        _expiring_body_problem,
        api_url,
        api_key,
        limit=limit,
        within_hours=within_hours,
        cursor=cursor,
    )

    if json_flag:
        _echo_json(data)
        return

    items = data["items"]
    total = data["total"]
    window = f"{data['within_hours']}h"
    if total == 0 and not items:
        click.echo(f"No files are overdue or expiring within {window}.")
        return

    click.echo(_EXPIRING_HEADER)
    click.echo("-" * len(_EXPIRING_HEADER))
    for item in items:
        click.echo(_expiring_row(item))
    click.echo(f"Showing {len(items)} of {total} files overdue or expiring within {window}.")
    if data["next_cursor"] is not None:
        click.echo(f"Next page: --cursor {_clean(data['next_cursor'])}")


@document.command("delete")
@click.argument("collection")
@click.argument("doc_id")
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
def delete_cmd(collection: str, doc_id: str, json_flag: bool, api_url: str, api_key: str | None) -> None:
    """Remove the document DOC_ID of COLLECTION from the search index; the file on disk is kept."""
    # The document id first, so its refusal wins whatever the collection. The words are the server's.
    doc_segment = _path_segment(doc_id)
    if doc_segment is None:
        _refuse("Error: Document not found")
    collection_segment = _path_segment(collection)
    if collection_segment is None:
        if not collection:
            _refuse("Error: the collection name cannot be empty.")
        _refuse(f"Error: Collection '{_clean(collection)}' not found")
    headers = {"Authorization": f"Bearer {_resolve_api_key(api_key)}"}
    base_url = api_url.rstrip("/")
    url = f"{base_url}/collections/{collection_segment}/documents/{doc_segment}"

    resp = _send_or_exit(
        base_url, lambda: httpx.delete(url, headers=headers, timeout=_LOCK_WAITING_REQUEST_TIMEOUT_S)
    )
    if resp.status_code != 200:
        _refuse(_error_message(resp))

    data = _object_body_or_exit(resp)
    deleted = data.get("deleted")
    if not _is_int(deleted):
        _refuse("Error: server returned unexpected response: 'deleted' is missing or not a number")

    if json_flag:
        _echo_json(data)
        return

    click.echo(f"Deleted document {_clean(doc_id)} from collection '{_clean(collection)}' (chunks removed: {deleted}).")
    click.echo(_RETURN_NOTE)
