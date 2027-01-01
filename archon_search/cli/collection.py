"""archon-search collection subcommands: list, add, remove, info, update, set-description, clear-description, describe, reindex."""
from __future__ import annotations

import logging
import shlex
from collections.abc import Callable
from enum import StrEnum
from typing import NamedTuple

import click
import httpx

from archon_search.cli._helpers import (
    _CONNECT_FAIL,
    _DEFAULT_API_URL,
    _DESCRIPTION_SET_REQUEST_TIMEOUT_S,
    _LOCK_WAITING_REQUEST_TIMEOUT_S,
    _clean,
    _collection_segment,
    _echo_json,
    _error_message,
    _exit_unless_done,
    _given,
    _jobs_show_hint,
    _json_body,
    _json_payload,
    _list_of_objects_body_or_exit,
    _object_body_or_exit,
    _poll_job,
    _poll_job_to_end,
    _resolve_api_key,
    _response_message,
    _send_or_exit,
    _server_connect_fail_msg,
    _unexpected_shape_exit,
)
from archon_search.collection_meta import (
    DESCRIPTION_SOURCE_MANUAL,
    DESCRIPTION_STATUS_FAILED,
)
from archon_search.constants import (
    DESCRIBE_MANUAL_DETAIL,
    DESCRIBE_NOT_CONFIGURED_DETAIL,
    TTL_SECONDS_MAX,
    TTL_SECONDS_MIN,
)
from archon_search.description_write import check_description_text
from archon_search.paths import get_data_dir
from archon_search.types import JobStatus

logger = logging.getLogger(__name__)

_INFO_OMIT_WHEN_EMPTY = frozenset({
    "pending_embedding_model", "reindex_job_id", "description",
    "description_source", "description_status",
    # The six rows a pre-S8 server does not send; path and last_described are also empty for many collections.
    "path", "status", "searchable", "last_described", "acl_protected_count", "acl_open_count",
})

# The ``code`` of the 503 the server answers when the collection lock is not free in time.
_STORE_BUSY_CODE = "store_busy"
_EMPTY_SERVER_MESSAGE = "the server refused the description"
_NOT_UTF8_MESSAGE = "the description is not valid UTF-8 text"
# Timeout of the `GET /status` preflight of `describe --all`.
_STATUS_PREFLIGHT_TIMEOUT_S = 5.0


def _shown(value: object) -> str:
    """*value* as one printable piece of a row."""
    return _clean(str(value))


@click.group()
def collection() -> None:
    """Manage collections."""


@collection.command("list")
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
@click.option("--json", "as_json", is_flag=True, default=False, help="Print the REST body as JSON.")
def list_cmd(api_url: str, api_key: str | None, as_json: bool) -> None:
    """List all collections (proxies GET /collections/; requires server running)."""
    base_url = api_url.rstrip("/")
    headers = {"Authorization": f"Bearer {_resolve_api_key(api_key)}"}
    resp = _send_or_exit(base_url, lambda: httpx.get(f"{base_url}/collections/", headers=headers))
    if resp.status_code != 200:
        click.echo(_error_message(resp), err=True)
        raise SystemExit(1)

    collections = _list_of_objects_body_or_exit(resp)
    if as_json:
        _echo_json(collections)
        return
    if not collections:
        click.echo("No collections found.")
    else:
        if not all("name" in c for c in collections):
            _unexpected_shape_exit("a name in every collection entry")
        any_empty = False
        for c in collections:
            doc_count = c.get("doc_count", 0)
            any_empty = any_empty or doc_count == 0
            row = (
                f"{_shown(c['name'])}  docs={_shown(doc_count)}  chunks={_shown(c.get('chunk_count', 0))}"
                f"  status={_shown(c.get('status', 'unknown'))}"
            )
            # Only an explicit false: a body from an older server has no `searchable` and marks nothing.
            if c.get("searchable") is False:
                row += f"  not searchable  path={_shown(c.get('path', ''))}"
            click.echo(row)
        if any_empty:
            log_path = get_data_dir() / "logs" / "archon-search.log"
            click.echo(
                "\nSome collections show docs=0. Check the folder path and run 'archon-search sync'. "
                "If ingestion failed, run 'archon-search jobs list' (then 'archon-search jobs show <id>') "
                f"and check the server log at {log_path}."
            )


def _submit_and_follow(
    base_url: str,
    path: str,
    body: dict | None,
    headers: dict[str, str],
    *,
    ticket_keys: tuple[str, ...] = ("job_id",),
    submitted: Callable[[dict], None],
    wait_flag: bool,
    as_json: bool,
    failure_note: Callable[[dict], str | None] | None = None,
) -> tuple[dict, dict]:
    """POST a job-starting request and, with *wait_flag*, follow the job; return ``(ticket, finished job)``.

    The job is ``{}`` when not waiting and when polling stopped before the job ended. A refusal and a ticket without
    the string *ticket_keys* exit 1. ``submitted`` prints the ticket's lines without ``as_json``. With ``as_json``
    stdout holds only the finished job, or the ticket when there is none (also when polling fails); progress goes to
    stderr. A job that ended other than DONE exits 1, after the JSON; without ``as_json`` what ``failure_note`` says
    about that job follows its error.
    """
    resp = _send_or_exit(
        base_url,
        lambda: httpx.post(f"{base_url}{path}", json=body, headers=headers, timeout=_LOCK_WAITING_REQUEST_TIMEOUT_S),
    )
    if resp.status_code != 202:
        click.echo(_error_message(resp), err=True)
        raise SystemExit(1)

    ticket = _object_body_or_exit(resp)
    if not all(isinstance(ticket.get(key), str) for key in ticket_keys):
        _unexpected_shape_exit(" and ".join(f"a {key}" for key in ticket_keys))
    if not as_json:
        submitted(ticket)

    job: dict = {}
    if wait_flag:
        progress = (lambda line: click.echo(line, err=True)) if as_json else None
        try:
            job = _poll_job_to_end(ticket["job_id"], base_url, headers, echo=progress)
        except SystemExit:  # polling failed: the caller still gets the ticket of the job that goes on
            if as_json:
                _echo_json(ticket)
            raise
    if as_json:
        _echo_json(job or ticket)
    _exit_unless_done(job, None if as_json else failure_note)
    return ticket, job


@collection.command("add")
@click.argument("path")
@click.option("--model", default=None, help="Embedding model of the new collection (default: the server's).")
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
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    default=False,
    help="Print the job as JSON (with --wait the finished job; progress goes to stderr).",
)
def add(path: str, model: str | None, wait_flag: bool, api_url: str, api_key: str | None, as_json: bool) -> None:
    """Add a path to collections and ingest it (needs an admin API key)."""
    key = _resolve_api_key(api_key)
    headers = {"Authorization": f"Bearer {key}", "X-Ingested-By": "cli"}
    base_url = api_url.rstrip("/")

    def submitted(ticket: dict) -> None:
        job_id = _shown(ticket["job_id"])
        click.echo(f"Add collection job submitted: {job_id}. Collection: '{_shown(ticket['collection'])}'")
        click.echo(f"Track progress with: archon-search jobs show {job_id}")

    ticket, job = _submit_and_follow(
        base_url,
        "/collections/",
        {"path": path, **_given(embedding_model=model)},
        headers,
        ticket_keys=("job_id", "collection"),
        submitted=submitted,
        wait_flag=wait_flag,
        as_json=as_json,
    )
    if job and not as_json:
        click.echo(f"Collection '{_shown(ticket['collection'])}' ingested successfully.")


@collection.command("remove")
@click.argument("name")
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
@click.option("--json", "as_json", is_flag=True, default=False, help="Print the REST body as JSON.")
def remove(name: str, api_url: str, api_key: str | None, as_json: bool) -> None:
    """Remove a collection (proxies DELETE /collections/{name}; requires server running).

    Removing a folder of the config's collection list needs an admin API key.
    """
    key = _resolve_api_key(api_key)
    headers = {"Authorization": f"Bearer {key}"}
    base_url = api_url.rstrip("/")
    url = f"{base_url}/collections/{_collection_segment(name)}"
    resp = _send_or_exit(
        base_url, lambda: httpx.delete(url, headers=headers, timeout=_LOCK_WAITING_REQUEST_TIMEOUT_S)
    )
    if resp.status_code != 200:
        click.echo(_error_message(resp), err=True)
        raise SystemExit(1)

    body = _object_body_or_exit(resp)
    if as_json:
        _echo_json(body)
        return
    click.echo(f"Removed collection '{_shown(name)}'.")


@collection.command("info")
@click.argument("collection_name")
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
@click.option("--json", "as_json", is_flag=True, default=False, help="Print the REST body as JSON.")
def info(collection_name: str, api_url: str, api_key: str | None, as_json: bool) -> None:
    """Show details for a collection (proxies GET /collections/{name}; requires server running)."""
    key = _resolve_api_key(api_key)
    headers = {"Authorization": f"Bearer {key}"}
    base_url = api_url.rstrip("/")
    url = f"{base_url}/collections/{_collection_segment(collection_name, not_found='Collection')}"
    resp = _send_or_exit(base_url, lambda: httpx.get(url, headers=headers))

    if resp.status_code == 404:
        click.echo(f"Collection '{_clean(collection_name)}' not found.", err=True)
        raise SystemExit(1)

    if resp.status_code != 200:
        click.echo(_error_message(resp), err=True)
        raise SystemExit(1)

    data = _object_body_or_exit(resp)
    if as_json:
        _echo_json(data)
        return
    _echo_detail(data)


@collection.command("update")
@click.argument("collection_name")
@click.option("--model", default=None, help="Embedding model; a collection with chunks needs a reindex to apply it.")
@click.option(
    "--default-ttl",
    type=click.IntRange(TTL_SECONDS_MIN, TTL_SECONDS_MAX),
    default=None,
    help="Default expiry, in seconds, of documents added from now on.",
)
@click.option("--no-default-ttl", is_flag=True, default=False, help="Remove the default expiry.")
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
@click.option("--json", "as_json", is_flag=True, default=False, help="Print the REST body as JSON.")
def update(
    collection_name: str,
    model: str | None,
    default_ttl: int | None,
    no_default_ttl: bool,
    api_url: str,
    api_key: str | None,
    as_json: bool,
) -> None:
    """Change a collection's model or default expiry (proxies PATCH /collections/{name}; requires server running).

    Give --model, --default-ttl or --no-default-ttl; a setting that is not given is kept.
    """
    if default_ttl is not None and no_default_ttl:
        raise click.UsageError("--default-ttl and --no-default-ttl cannot be used together.")
    body = _given(embedding_model=model, default_ttl_seconds=default_ttl)
    if no_default_ttl:
        body["default_ttl_seconds"] = None  # after `_given`, which drops None: the server removes the default on null
    if not body:
        raise click.UsageError("Nothing to change: give --model, --default-ttl or --no-default-ttl.")

    segment = _collection_segment(collection_name, not_found="Collection")
    headers = {"Authorization": f"Bearer {_resolve_api_key(api_key)}"}
    base_url = api_url.rstrip("/")
    url = f"{base_url}/collections/{segment}"
    resp = _send_or_exit(
        base_url, lambda: httpx.patch(url, json=body, headers=headers, timeout=_LOCK_WAITING_REQUEST_TIMEOUT_S)
    )

    if resp.status_code == 404:
        click.echo(f"Collection '{_clean(collection_name)}' not found.", err=True)
        raise SystemExit(1)

    if resp.status_code != 200:
        click.echo(_error_message(resp), err=True)
        raise SystemExit(1)

    data = _object_body_or_exit(resp)
    if as_json:
        _echo_json(data)
        return
    _echo_detail(data)
    if model is not None and data.get("pending_embedding_model"):
        shown = shlex.quote(_clean(collection_name))
        click.echo(f"Run 'archon-search collection reindex {shown}' to apply the new model.")


def _echo_detail(data: dict) -> None:
    """Print the field lines of a collection detail, as ``info`` and ``update`` show it."""
    fields = [
        "name", "description", "description_source", "description_status",
        "namespace", "path", "status", "searchable", "doc_count", "chunk_count",
        "active_embedding_model", "pending_embedding_model", "needs_reindex",
        "reindex_job_id", "last_indexed", "last_described", "default_ttl_seconds", "schema_version",
        "centroid_present", "acl_protected_count", "acl_open_count",
    ]
    for field in fields:
        val = data.get(field)
        if field == "last_indexed" and val is None:
            val = "never"
        # Every value is server data and description is derived from document content: strip terminal controls.
        text = _clean(str(val))
        if (val is None or not text.strip()) and field in _INFO_OMIT_WHEN_EMPTY:
            continue
        click.echo(f"{field}: {text}")


def _description_error(name: str, resp: httpx.Response) -> str:
    """The stderr line for a failed description request (404, 422, 503 or any other status).

    Server text is stripped of terminal control characters: the 503 ``service not ready`` and the 422 messages are the
    server's words, not ours.
    """
    body = _json_body(resp)
    shown = _clean(name)
    if resp.status_code == 404:
        return f"Error: collection '{shown}' not found."
    if resp.status_code == 503 and body.get("code") == _STORE_BUSY_CODE:
        return (
            f"Cannot change the description of '{shown}': the server has a write in progress on this collection."
            " Retry after the active job completes."
        )
    if resp.status_code in (422, 503):
        return f"Error: {_response_message(resp, empty_text=_EMPTY_SERVER_MESSAGE)}"
    return f"Error: server returned {resp.status_code}: {_clean(resp.text)}"


def _call_description_route(
    name: str, api_url: str, api_key: str | None, send: Callable[[str, dict[str, str]], httpx.Response]
) -> httpx.Response:
    """Call ``/collections/{name}/description`` through *send(url, headers)* and return the 200 response.

    Exits 1 with the mapped message on a connect failure or any other answer.
    """
    segment = _collection_segment(name)
    headers = {"Authorization": f"Bearer {_resolve_api_key(api_key)}"}
    base_url = api_url.rstrip("/")
    url = f"{base_url}/collections/{segment}/description"
    resp = _send_or_exit(base_url, lambda: send(url, headers))
    if resp.status_code != 200:
        click.echo(_description_error(name, resp), err=True)
        raise SystemExit(1)
    return resp


@collection.command("set-description", context_settings={"ignore_unknown_options": True})
@click.argument("name")
@click.argument("text")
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
def set_description(name: str, text: str, api_url: str, api_key: str | None) -> None:
    """Set a collection's description by hand (proxies PUT /collections/{name}/description).

    TEXT is one line of plain text of at most 600 characters; any other text is refused and never trimmed. A manual
    description is never overwritten by generation; to let generation write a new one, clear it first with
    `collection clear-description`.
    """
    try:
        check_description_text(text)
        text.encode("utf-8")  # a stray non-UTF-8 byte in argv is a lone surrogate the JSON body cannot carry
    except ValueError as exc:  # UnicodeEncodeError is a ValueError too
        click.echo(f"Error: {_NOT_UTF8_MESSAGE if isinstance(exc, UnicodeEncodeError) else exc}", err=True)
        raise SystemExit(1)
    resp = _call_description_route(
        name,
        api_url,
        api_key,
        lambda url, headers: httpx.put(
            url, json={"description": text}, headers=headers, timeout=_DESCRIPTION_SET_REQUEST_TIMEOUT_S
        ),
    )
    data = _json_body(resp)
    source = _clean(str(data.get("description_source")))
    status = _clean(str(data.get("description_status")))
    click.echo(f"Set the description of '{_clean(name)}' (description_source: {source}, description_status: {status}).")


@collection.command("clear-description")
@click.argument("name")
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
def clear_description(name: str, api_url: str, api_key: str | None) -> None:
    """Clear a collection's description (proxies DELETE /collections/{name}/description).

    Nothing is generated by a clear: the next qualifying ingest, an enabled startup backfill or `collection describe`
    writes a new description.
    """
    _call_description_route(
        name,
        api_url,
        api_key,
        lambda url, headers: httpx.delete(url, headers=headers, timeout=_LOCK_WAITING_REQUEST_TIMEOUT_S),
    )
    shown = _clean(name)
    click.echo(f"Cleared the description of '{shown}'.")
    click.echo(f"Run `archon-search collection describe {shlex.quote(shown)}` to generate a new one.")


_DESCRIBE_SUCCESS_OUTCOMES = frozenset({"generated", "alreadyRunning"})
_OUTCOME_GENERATED = "generated"
_NO_OUTCOME = "none"
_NO_STATUS = "none"
_REASON_NO_DOCUMENTS = "no documents"
_REASON_MANUAL = "manual description"
_REASON_DESCRIBED = "already described (status is not failed)"


class _Settled(NamedTuple):
    """How a describe job ended: whether that counts as success (C10) and the outcome word."""

    ok: bool
    outcome: str


def _describe_post(name: str, base_url: str, headers: dict[str, str]) -> httpx.Response:
    segment = _collection_segment(name)
    url = f"{base_url}/collections/{segment}/describe"
    return _send_or_exit(base_url, lambda: httpx.post(url, headers=headers))


def _is_manual_conflict(resp: httpx.Response) -> bool:
    """True for the 409 of a manual description; the other 409 is "descriptions not configured" (told apart by ``detail``)."""
    return _json_body(resp).get("detail") == DESCRIBE_MANUAL_DETAIL


def _manual_message(name: str) -> str:
    shown = _clean(name)
    return (
        f"Error: '{shown}' has a manual description: clear it first with "
        f"`archon-search collection clear-description {shlex.quote(shown)}`, then describe it."
    )


def _not_configured_message(resp: httpx.Response) -> str:
    return f"Error: {_response_message(resp, empty_text=_EMPTY_SERVER_MESSAGE)}"


def _started_job_id(resp: httpx.Response) -> str:
    job_id = _json_body(resp).get("job_id")
    if not isinstance(job_id, str) or not job_id:
        click.echo("Error: the server accepted the request but returned no job id.", err=True)
        raise SystemExit(1)
    return job_id


def _settle(name: str, job_id: str, base_url: str, headers: dict[str, str]) -> _Settled | None:
    """Poll the describe job to its end and print the result; ``None`` when the wait was interrupted (C10 exit rules).

    A ``DONE`` job succeeds on ``generated`` and ``alreadyRunning``; every other outcome, an unknown one and a job
    without a result fail. A job that is not ``DONE`` (``FAILED``: the job broke or the server is shutting down) fails
    with the job's error.
    """
    job = _poll_job_to_end(job_id, base_url, headers)
    if not job:
        return None
    shown = _clean(name)
    if job.get("status") != JobStatus.DONE:
        error = _clean(str(job.get("error") or "unknown error"))
        click.echo(f"Error: the describe job for '{shown}' ended {_clean(str(job.get('status')))}: {error}", err=True)
        return _Settled(False, _NO_OUTCOME)
    result = job.get("result")
    result = result if isinstance(result, dict) else {}
    outcome = _clean(str(result.get("outcome") or _NO_OUTCOME))
    status = _clean(str(result.get("description_status") or _NO_STATUS))
    ok = outcome in _DESCRIBE_SUCCESS_OUTCOMES
    click.echo(
        f"Describe '{shown}': outcome {outcome} (description_status: {status}).", err=not ok
    )
    return _Settled(ok, outcome)


def _show_description(name: str, base_url: str, headers: dict[str, str]) -> None:
    """Print the stored description and its source after a generation; a failed read prints nothing (it is only a courtesy)."""
    url = f"{base_url}/collections/{_collection_segment(name)}"
    try:
        resp = httpx.get(url, headers=headers)
    except httpx.HTTPError:
        return
    if resp.status_code != 200:
        return
    data = _json_body(resp)
    for field in ("description", "description_source"):
        click.echo(f"{field}: {_clean(str(data.get(field) or ''))}")


def _fetch_namespace(base_url: str, headers: dict[str, str]) -> list[dict]:
    resp = _send_or_exit(base_url, lambda: httpx.get(f"{base_url}/collections/", headers=headers))
    if resp.status_code != 200:
        click.echo(f"Error: server returned {resp.status_code}: {_clean(resp.text)}", err=True)
        raise SystemExit(1)
    try:
        body = _json_payload(resp)
    except ValueError:
        body = None
    if not isinstance(body, list):
        click.echo("Error: server returned an unexpected collection list.", err=True)
        raise SystemExit(1)
    return [entry for entry in body if isinstance(entry, dict) and isinstance(entry.get("name"), str)]


def _skip_reason(entry: dict) -> str | None:
    """Why ``describe --all`` leaves *entry* alone (C10): a manual description, no documents, or a description that is
    there and whose status is not ``failed``. ``None`` means fill it (empty description or stored status ``failed``)."""
    if entry.get("description_source") == DESCRIPTION_SOURCE_MANUAL:
        return _REASON_MANUAL
    if not entry.get("doc_count"):
        return _REASON_NO_DOCUMENTS
    if entry.get("description") and entry.get("description_status") != DESCRIPTION_STATUS_FAILED:
        return _REASON_DESCRIBED
    return None


def _describe_single(name: str, wait_flag: bool, base_url: str, headers: dict[str, str]) -> None:
    resp = _describe_post(name, base_url, headers)
    if resp.status_code == 409:
        click.echo(_manual_message(name) if _is_manual_conflict(resp) else _not_configured_message(resp), err=True)
        raise SystemExit(1)
    if resp.status_code != 202:
        click.echo(_description_error(name, resp), err=True)
        raise SystemExit(1)
    job_id = _clean(_started_job_id(resp))
    click.echo(f"Describe job started: {job_id}")
    if not wait_flag:
        click.echo(_jobs_show_hint(job_id))
        return
    settled = _settle(name, job_id, base_url, headers)
    if settled is None or not settled.ok:  # an interrupted wait has no outcome: not a success
        raise SystemExit(1)
    if settled.outcome == _OUTCOME_GENERATED:
        _show_description(name, base_url, headers)


class _Fill(StrEnum):
    """How one collection ended in ``describe --all``."""

    FILLED = "filled"
    RUNNING = "already running"
    FAILED = "failed"
    MANUAL = "manual"
    INTERRUPTED = "interrupted"


def _fill_one(name: str, base_url: str, headers: dict[str, str]) -> _Fill:
    """Describe one collection of ``describe --all`` and wait for it. A "not configured" 409 ends the whole run (exit 1)."""
    resp = _describe_post(name, base_url, headers)
    if resp.status_code == 409:
        if not _is_manual_conflict(resp):
            click.echo(_not_configured_message(resp), err=True)
            raise SystemExit(1)
        return _Fill.MANUAL  # became manual after the listing
    if resp.status_code != 202:
        click.echo(_description_error(name, resp), err=True)
        return _Fill.FAILED
    job_id = _clean(_started_job_id(resp))
    click.echo(f"Describing '{_clean(name)}' (job {job_id})")
    settled = _settle(name, job_id, base_url, headers)
    if settled is None:
        return _Fill.INTERRUPTED
    if not settled.ok:
        return _Fill.FAILED
    return _Fill.FILLED if settled.outcome == _OUTCOME_GENERATED else _Fill.RUNNING


def _descriptions_reported_off(base_url: str, headers: dict[str, str]) -> bool:
    """True when ``GET /status`` answers with ``description: null`` (descriptions not configured or disabled, BE-37).

    Any other answer (transport error, non-200, a body that is not an object, a server too old to carry the field)
    is "unknown": the per-collection 409 stays the authority and the guard against a config that changed meanwhile.
    """
    try:
        resp = httpx.get(f"{base_url}/status", headers=headers, timeout=_STATUS_PREFLIGHT_TIMEOUT_S)
    except httpx.HTTPError:
        return False
    if resp.status_code != 200:
        return False
    body = _json_body(resp)
    return "description" in body and body["description"] is None


def _describe_all(base_url: str, headers: dict[str, str]) -> None:
    if _descriptions_reported_off(base_url, headers):
        click.echo(f"Error: {DESCRIBE_NOT_CONFIGURED_DETAIL}", err=True)
        raise SystemExit(1)
    entries = _fetch_namespace(base_url, headers)
    if not entries:
        click.echo("No collections found.")
        return
    ended: dict[_Fill, int] = dict.fromkeys(_Fill, 0)
    skipped: list[tuple[str, str]] = []
    not_started = 0
    for position, entry in enumerate(entries):
        name = entry["name"]
        reason = _skip_reason(entry)
        if reason is not None:
            skipped.append((name, reason))
            continue
        result = _fill_one(name, base_url, headers)
        if result is _Fill.MANUAL:
            skipped.append((name, _REASON_MANUAL))
        elif result is _Fill.INTERRUPTED:
            not_started = sum(_skip_reason(rest) is None for rest in entries[position + 1 :])
            ended[result] += 1
            break
        else:
            ended[result] += 1
    for name, reason in skipped:
        click.echo(f"Skipped '{_clean(name)}': {reason}.")
    click.echo(
        f"Summary: filled {ended[_Fill.FILLED]}, already running {ended[_Fill.RUNNING]}, skipped {len(skipped)}, "
        f"failed {ended[_Fill.FAILED]}."
    )
    if ended[_Fill.INTERRUPTED]:
        click.echo(
            f"Interrupted: the job of the last collection (see 'Describing' above) continues on the server; "
            f"{not_started} more not started.",
            err=True,
        )
    if ended[_Fill.FAILED] or ended[_Fill.INTERRUPTED]:
        raise SystemExit(1)


@collection.command("describe")
@click.argument("name", required=False)
@click.option("--all", "all_flag", is_flag=True, default=False, help="Describe every collection of your namespace that has no description or whose last attempt failed")
@click.option("--wait", "wait_flag", is_flag=True, default=False, help="Poll until the describe job completes (--all always waits)")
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
def describe(name: str | None, all_flag: bool, wait_flag: bool, api_url: str, api_key: str | None) -> None:
    """Generate a description now (proxies POST /collections/{name}/describe; requires server running).

    Give NAME to describe one collection (a fresh generation replaces a generated or failed description; a manual one
    is refused: clear it first), or --all to describe each collection of your namespace that has documents and either
    no description or a last attempt that failed. Without --wait the command prints the job id and returns. Exit 1
    when a generation does not end as `generated` or `alreadyRunning`, or when descriptions are not configured.
    """
    if all_flag == (name is not None):
        raise click.UsageError("give a collection NAME or --all, not both and not neither.")
    headers = {"Authorization": f"Bearer {_resolve_api_key(api_key)}"}
    base_url = api_url.rstrip("/")
    if name is None:
        _describe_all(base_url, headers)
    else:
        _describe_single(name, wait_flag, base_url, headers)


@collection.command("reindex-metadata")
@click.argument("collection_name")
@click.option("--dry-run", is_flag=True, default=False, help="Report counts without writing")
@click.option(
    "--normalize-timestamps/--no-normalize-timestamps",
    default=True,
    help="Rewrite indexed_at/updated_at to fixed-width UTC (YYYY-MM-DDTHH:MM:SS.ffffffZ)",
)
@click.option("--wait", "wait_flag", is_flag=True, default=False, help="Poll until the reindex-metadata job completes")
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
@click.option("--json", "as_json", is_flag=True, default=False, help="Print the REST body as JSON.")
def reindex_metadata_cmd(
    collection_name: str,
    dry_run: bool,
    normalize_timestamps: bool,
    wait_flag: bool,
    api_url: str,
    api_key: str | None,
    as_json: bool,
) -> None:
    """Backfill metadata fields (file_type, updated_at, ingested_by) on an existing collection.

    Routes through the archon-search server (POST /collections/{name}/reindex-metadata).
    Use --wait to poll until the job completes.
    """
    segment = _collection_segment(collection_name)
    headers = {"Authorization": f"Bearer {_resolve_api_key(api_key)}"}
    base_url = api_url.rstrip("/")

    def submitted(ticket: dict) -> None:
        job_id = _shown(ticket["job_id"])
        click.echo(f"Reindex-metadata job submitted: {job_id}. Track progress with: archon-search jobs show {job_id}")

    _, job = _submit_and_follow(
        base_url,
        f"/collections/{segment}/reindex-metadata",
        {"dry_run": dry_run, "normalize_timestamps": normalize_timestamps},
        headers,
        submitted=submitted,
        wait_flag=wait_flag,
        as_json=as_json,
    )
    if job and not as_json:
        result = job.get("result") or {}
        click.echo(
            f"Reindex-metadata complete for '{_clean(collection_name)}'. "
            f"processed={result.get('processed', 0)}, "
            f"updated={result.get('updated', 0)}, "
            f"skipped={result.get('skipped', 0)}, "
            f"ts_normalized={result.get('ts_normalized', 0)}"
        )
        warnings = result.get("warnings") or []
        if warnings:
            click.echo("warnings:")
            for w in warnings:
                click.echo(f"  - {_shown(w)}")


@collection.command("migrate")
@click.argument("collection_name")
@click.option("--dry-run", is_flag=True, default=False, help="Print pending migrations without applying (default behaviour)")
@click.option("--apply", "apply_flag", is_flag=True, default=False, help="Apply migrations (synchronous for in-place; async job for rewrite)")
@click.option("--backup-first", "backup_first", is_flag=True, default=False, help="Confirm you have a backup (required for rewrite migrations)")
@click.option("--wait", "wait_flag", is_flag=True, default=False, help="When a rewrite job is created (202), poll until done and print progress")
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
def migrate_cmd(
    collection_name: str,
    dry_run: bool,
    apply_flag: bool,
    backup_first: bool,
    wait_flag: bool,
    api_url: str,
    api_key: str | None,
) -> None:
    """Show pending schema migrations for a collection.

    Without flags (or with --dry-run) prints the list of pending migrations
    and exits without modifying anything. Use --apply to apply in-place
    migrations synchronously. Use --apply --backup-first for rewrite migrations.
    Add --wait to poll the rewrite job until completion.
    """
    if dry_run and apply_flag:
        click.echo("Error: --dry-run and --apply are mutually exclusive.", err=True)
        raise SystemExit(1)

    if dry_run and backup_first:
        click.echo("Error: --backup-first has no effect with --dry-run (use --apply --backup-first).", err=True)
        raise SystemExit(1)

    if backup_first and not apply_flag:
        click.echo("Error: --backup-first requires --apply.", err=True)
        raise SystemExit(1)

    if wait_flag and not apply_flag:
        click.echo("Error: --wait requires --apply.", err=True)
        raise SystemExit(1)

    key = _resolve_api_key(api_key)
    headers = {"Authorization": f"Bearer {key}"}
    base_url = api_url.rstrip("/")

    if apply_flag:
        post_url = f"{base_url}/collections/{collection_name}/migrate"
        body: dict = {"dry_run": False, "backup_confirmed": backup_first}
        try:
            resp = httpx.post(post_url, json=body, headers=headers, timeout=_LOCK_WAITING_REQUEST_TIMEOUT_S)
        except _CONNECT_FAIL:
            click.echo(_server_connect_fail_msg(base_url), err=True)
            raise SystemExit(1)
        except httpx.HTTPError as exc:
            click.echo(f"Error contacting server: {exc}", err=True)
            raise SystemExit(1)

        if resp.status_code == 404:
            click.echo(f"Error: collection '{collection_name}' not found.", err=True)
            raise SystemExit(1)

        if resp.status_code == 202:
            # Rewrite job created — optionally poll
            job_data = resp.json()
            job_id: str = job_data["job_id"]
            click.echo(f"Migration job submitted: {job_id}")
            if wait_flag:
                _poll_migration_job(job_id, base_url, headers)
            return

        if resp.status_code != 200:
            click.echo(f"Error: server returned {resp.status_code}: {resp.text}", err=True)
            raise SystemExit(1)

        data = resp.json()
        applied = data.get("migrations_applied", [])
        if not applied:
            click.echo(f"Collection '{collection_name}' is up to date — no migrations applied.")
        else:
            click.echo(f"Applied {len(applied)} migration(s) to '{collection_name}':")
            for name in applied:
                click.echo(f"  - {name}")
        return

    url = f"{base_url}/collections/{collection_name}/migrations/pending"

    try:
        resp = httpx.get(url, headers=headers)
    except _CONNECT_FAIL:
        click.echo(_server_connect_fail_msg(base_url), err=True)
        raise SystemExit(1)
    except httpx.HTTPError as exc:
        click.echo(f"Error contacting server: {exc}", err=True)
        raise SystemExit(1)

    if resp.status_code == 404:
        click.echo(f"Error: collection '{collection_name}' not found.", err=True)
        raise SystemExit(1)

    if resp.status_code != 200:
        click.echo(f"Error: server returned {resp.status_code}: {resp.text}", err=True)
        raise SystemExit(1)

    data = resp.json()
    pending = data.get("pending", [])

    if not pending:
        click.echo(f"Collection '{collection_name}' is up to date — no pending migrations.")
        return

    click.echo(f"Pending migrations for '{collection_name}' (schema_version={data.get('schema_version', 0)}):")
    for spec in pending:
        click.echo(f"  - {spec['name']}  kind={spec['kind']}  {spec['description']}")


def _poll_migration_job(job_id: str, base_url: str, headers: dict) -> None:
    """Poll GET /jobs/{job_id} until terminal, printing progress. Exits 1 on FAILED/CANCELLED."""
    job = _poll_job(job_id, base_url, headers)
    if not job:
        # KeyboardInterrupt path — _poll_job already printed the message
        return
    click.echo("Migration complete.")


def _reindex_counts(job: dict) -> str | None:
    """The counts of a finished reindex *job*, or ``None`` when its server reports no ``result``."""
    result = job.get("result")
    if not result:
        return None
    unit, succeeded, failed = (_shown(result.get(key)) for key in ("unit", "succeeded", "failed"))
    return f"{succeeded} {unit} succeeded, {failed} failed."


@collection.command("reindex")
@click.argument("collection_name")
@click.option("--wait", "wait_flag", is_flag=True, default=False, help="Poll until the reindex job completes")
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
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    default=False,
    help="Print the job as JSON (with --wait the finished job; progress goes to stderr).",
)
def reindex(collection_name: str, wait_flag: bool, api_url: str, api_key: str | None, as_json: bool) -> None:
    """Force full reindex of a collection."""
    segment = _collection_segment(collection_name)
    headers = {"Authorization": f"Bearer {_resolve_api_key(api_key)}"}
    base_url = api_url.rstrip("/")

    def submitted(ticket: dict) -> None:
        click.echo(f"Reindex job submitted: {_shown(ticket['job_id'])}")

    _, job = _submit_and_follow(
        base_url,
        f"/collections/{segment}/reindex",
        None,
        headers,
        submitted=submitted,
        wait_flag=wait_flag,
        as_json=as_json,
        failure_note=_reindex_counts,
    )
    if job and not as_json:
        counts = _reindex_counts(job)
        done = f"Reindex complete for '{_clean(collection_name)}'"
        click.echo(f"{done}: {counts}" if counts else f"{done}.")
