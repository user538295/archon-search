"""archon-search search-with-context: search one collection and show each hit with its neighbour chunks (POST /search-with-context)."""
from __future__ import annotations

import json

import click
import httpx

from archon_search.cli._helpers import (
    _DEFAULT_API_URL,
    _clean,
    _echo_notes,
    _error_message,
    _excerpt,
    _given,
    _is_list_of_objects,
    _is_printable_score,
    _json_payload,
    _resolve_api_key,
    _result_line,
    _send_or_exit,
)
from archon_search.constants import CLI_SEARCH_REQUEST_TIMEOUT_SECONDS

_NEIGHBOUR_INDENT = "    "
_NEIGHBOUR_SIDES = (("before", "context_before"), ("after", "context_after"))


def _shape_problem(payload: dict) -> str | None:
    """What is wrong with the nested shape of a 200 body the human output reads, or ``None`` when it can be printed.

    A missing or ``null`` ``results`` is an empty list; every item needs an object ``result`` with a printable score
    and ``context_before`` and ``context_after`` lists of objects.
    """
    results = payload.get("results")
    results = [] if results is None else results
    if not isinstance(results, list):
        return "results is not a list"
    for item in results:
        if not isinstance(item, dict):
            return "a result item is not an object"
        hit = item.get("result")
        if not isinstance(hit, dict):
            return "a result item has no result object"
        if not _is_printable_score(hit.get("score", 0.0)):
            return "a result score is not a number"
        for side in ("context_before", "context_after"):
            if not _is_list_of_objects(item.get(side)):
                return f"{side} is not a list of objects"
    excluded = payload.get("excluded_collections")
    if not _is_list_of_objects([] if excluded is None else excluded):
        return "excluded_collections is not a list of objects"
    return None


@click.command("search-with-context")
@click.argument("query")
@click.option("--collection", required=True, help="Collection to search.")
@click.option(
    "--context-window",
    "context_window",
    type=int,
    default=None,
    help="Neighbour chunks fetched on each side of a hit (the server validates the range; default: the server's).",
)
@click.option(
    "--top-k",
    "top_k",
    type=int,
    default=None,
    help="Number of results to return (the server validates the range; default: the server's).",
)
@click.option("--file-type", default=None, help="Only files of this type.")
@click.option("--source-path-prefix", default=None, help="Only sources whose path starts with this prefix.")
@click.option("--source-path-glob", default=None, help="Only sources whose path matches this glob.")
@click.option("--indexed-after", default=None, help="Only documents indexed after this date or timestamp.")
@click.option("--indexed-before", default=None, help="Only documents indexed before this date or timestamp.")
@click.option("--language", default=None, help="Only documents in this language code.")
@click.option(
    "--include-metadata",
    is_flag=True,
    default=False,
    help="Include each result's metadata (visible with --json).",
)
@click.option("--hyde", is_flag=True, default=False, help="Expand the query with a hypothetical document (HyDE).")
@click.option("--rag-fusion", is_flag=True, default=False, help="Fuse the results of several rewritten queries.")
@click.option(
    "--scope-filter",
    default=None,
    help="Scope tag to match, exact ('user:alice') or one trailing-'*' prefix ('user:alice*').",
)
@click.option(
    "--acl-context",
    is_flag=True,
    default=False,
    help="Include the ACL gate on every result (visible with --json).",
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
def search_with_context(
    query: str,
    collection: str,
    context_window: int | None,
    top_k: int | None,
    file_type: str | None,
    source_path_prefix: str | None,
    source_path_glob: str | None,
    indexed_after: str | None,
    indexed_before: str | None,
    language: str | None,
    include_metadata: bool,
    hyde: bool,
    rag_fusion: bool,
    scope_filter: str | None,
    acl_context: bool,
    json_flag: bool,
    api_url: str,
    api_key: str | None,
) -> None:
    """Search one collection and show each hit with its neighbour chunks (proxies POST /search-with-context)."""
    key = _resolve_api_key(api_key)
    base_url = api_url.rstrip("/")
    body: dict = {"query": query, "collection": collection}
    filters = _given(
        file_type=file_type,
        source_path_prefix=source_path_prefix,
        source_path_glob=source_path_glob,
        indexed_after=indexed_after,
        indexed_before=indexed_before,
        language=language,
    )
    if filters:
        body["filters"] = filters
    body |= _given(
        context_window=context_window,
        top_k=top_k,
        include_metadata=include_metadata or None,
        hyde=hyde or None,
        rag_fusion=rag_fusion or None,
        acl_context=acl_context or None,
        scope_filter=scope_filter,
    )

    resp = _send_or_exit(
        base_url,
        lambda: httpx.post(
            f"{base_url}/search-with-context",
            json=body,
            headers={"Authorization": f"Bearer {key}"},
            timeout=CLI_SEARCH_REQUEST_TIMEOUT_SECONDS,
        ),
    )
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
        return
    problem = _shape_problem(payload)
    if problem is not None:
        click.echo(f"Error: server returned unexpected response: {problem}", err=True)
        raise SystemExit(1)
    results = payload.get("results") or []
    if not results:
        click.echo("No results found.")
    for rank, item in enumerate(results, start=1):
        click.echo(_result_line(rank, item["result"]))
        for marker, side in _NEIGHBOUR_SIDES:
            for neighbour in item[side]:
                click.echo(f"{_NEIGHBOUR_INDENT}{marker}: {_excerpt(str(neighbour.get('text', '')))}")
    _echo_notes(payload)
