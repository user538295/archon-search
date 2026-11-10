"""archon-search route: the collections a query routes to, through the running server (POST /route)."""
from __future__ import annotations

import json

import click
import httpx

from archon_search.cli._helpers import (
    _DEFAULT_API_URL,
    _clean,
    _error_message,
    _given,
    _json_payload,
    _resolve_api_key,
    _send_or_exit,
)
from archon_search.constants import CLI_ROUTE_REQUEST_TIMEOUT_SECONDS

_INDENT = "  "
_PINNED_HEADING = "Pinned:"
_ROUTABLE_HEADING = "Routable:"
_NOTE_FEW_COLLECTIONS = "Note: pre_context is null: few collections (3 or fewer), search them all."
_RUN_AGAIN_HINT = "The server may still be loading models. Run again."
_READ_TIMEOUT_MESSAGE = "No answer after {seconds:g} s. " + _RUN_AGAIN_HINT
_GATEWAY_TIMEOUT_STATUS = 504
_NOTE_NO_COLLECTIONS = "Note: pre_context is null: no collections to search: nothing matched, nothing exists, or every collection is pinned."


def _names_or_empty(value: object) -> object:
    """A missing or ``null`` list is an empty list; anything else is returned for the caller to check."""
    return [] if value is None else value


def _is_list_of_text(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _shape_problem(payload: dict) -> str | None:
    """What is wrong with the shape of a 200 body the plain output reads, or ``None`` when it can be printed.

    ``pre_context`` is text or ``null``; a missing or ``null`` ``pinned_names`` or ``routable_names`` is an empty
    list, any other non-list of text is a problem; ``decomposer_invoked`` is a boolean or ``null``.
    """
    pre_context = payload.get("pre_context")
    if pre_context is not None and not isinstance(pre_context, str):
        return "pre_context is not a string"
    for key in ("pinned_names", "routable_names"):
        if not _is_list_of_text(_names_or_empty(payload.get(key))):
            return f"{key} is not a list of strings"
    flag = payload.get("decomposer_invoked")
    if flag is not None and not isinstance(flag, bool):
        return "decomposer_invoked is not a boolean"
    return None


def _echo_human(payload: dict) -> None:
    """Print the pinned names, then the routable names, one per line; never the ``pre_context`` block."""
    pinned = _names_or_empty(payload.get("pinned_names"))
    routable = _names_or_empty(payload.get("routable_names"))
    click.echo(_PINNED_HEADING)
    for name in pinned:
        click.echo(f"{_INDENT}{_clean(name)}")
    click.echo(_ROUTABLE_HEADING)
    for name in routable:
        click.echo(f"{_INDENT}{_clean(name)}")
    if payload.get("pre_context") is None:
        click.echo(_NOTE_FEW_COLLECTIONS if routable else _NOTE_NO_COLLECTIONS)


def _post_route(base_url: str, key: str, body: dict) -> httpx.Response:
    """POST *body*; a read timeout prints the stop line with the run-again hint and exits 1."""
    try:
        return httpx.post(
            f"{base_url}/route",
            json=body,
            headers={"Authorization": f"Bearer {key}"},
            timeout=CLI_ROUTE_REQUEST_TIMEOUT_SECONDS,
        )
    except httpx.ReadTimeout:
        click.echo(_READ_TIMEOUT_MESSAGE.format(seconds=CLI_ROUTE_REQUEST_TIMEOUT_SECONDS), err=True)
        raise SystemExit(1)


@click.command("route")
@click.argument("query")
@click.option(
    "--slots",
    type=int,
    default=None,
    help="Number of routable collections to return (the server validates the range; default: the server's).",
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
def route(query: str, slots: int | None, json_flag: bool, api_url: str, api_key: str | None) -> None:
    """Route a query to collections (proxies POST /route; requires server running)."""
    key = _resolve_api_key(api_key)
    base_url = api_url.rstrip("/")
    body: dict = {"query": query} | _given(slots=slots)

    resp = _send_or_exit(base_url, lambda: _post_route(base_url, key, body))
    if resp.status_code != 200:
        click.echo(_error_message(resp), err=True)
        if resp.status_code == _GATEWAY_TIMEOUT_STATUS:
            click.echo(_RUN_AGAIN_HINT, err=True)
        raise SystemExit(1)

    try:
        payload = _json_payload(resp)
    except ValueError as exc:
        click.echo(f"Error: server returned unexpected response: {_clean(str(exc))}", err=True)
        raise SystemExit(1)
    if not isinstance(payload, dict):
        click.echo("Error: server returned unexpected response: expected a JSON object", err=True)
        raise SystemExit(1)

    if json_flag:
        click.echo(json.dumps(payload, indent=2, sort_keys=True))
        return
    problem = _shape_problem(payload)
    if problem is not None:
        click.echo(f"Error: server returned unexpected response: {problem}", err=True)
        raise SystemExit(1)
    _echo_human(payload)
