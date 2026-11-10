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


def _post_route(base_url: str, key: str, body: dict) -> httpx.Response:
    return httpx.post(
        f"{base_url}/route",
        json=body,
        headers={"Authorization": f"Bearer {key}"},
        timeout=CLI_ROUTE_REQUEST_TIMEOUT_SECONDS,
    )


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
