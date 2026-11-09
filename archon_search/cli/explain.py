"""archon-search explain: the retrieval trace of a query through the running server (POST /explain)."""
from __future__ import annotations

import json

import click
import httpx

from archon_search.cli._helpers import (
    _DEFAULT_API_URL,
    _clean,
    _error_message,
    _given,
    _is_list_of_objects,
    _is_printable_score,
    _json_payload,
    _resolve_api_key,
    _result_line,
    _send_or_exit,
)
from archon_search.constants import (
    CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS,
    VALID_GRAPH_MODES,
)


def _shape_problem(payload: dict) -> str | None:
    """What is wrong with the shape of a 200 body the plain output reads, or ``None`` when it can be printed.

    A missing or ``null`` ``results`` or ``excluded_collections`` is an empty list; any other non-list is a problem.
    """
    results = payload.get("results")
    results = [] if results is None else results
    if not _is_list_of_objects(results):
        return "results is not a list of objects"
    if not all(_is_printable_score(result.get("score", 0.0)) for result in results):
        return "a result score is not a number"
    excluded = payload.get("excluded_collections")
    if not _is_list_of_objects([] if excluded is None else excluded):
        return "excluded_collections is not a list of objects"
    return None


@click.command("explain")
@click.argument("query")
@click.option(
    "--collection",
    "collections",
    multiple=True,
    help="Collection to explain (repeat for several; none lets the server route the query).",
)
@click.option(
    "--top-k",
    "top_k",
    type=int,
    default=None,
    help="Number of results to return (the server validates the range; default: the server's).",
)
@click.option("--no-rerank", "no_rerank", is_flag=True, default=False, help="Skip the reranker.")
@click.option("--hyde", is_flag=True, default=False, help="Expand the query with a hypothetical document (HyDE).")
@click.option("--rag-fusion", is_flag=True, default=False, help="Fuse the results of several rewritten queries.")
@click.option(
    "--graph-mode",
    default=None,
    help=f"Graph retrieval mode: {', '.join(VALID_GRAPH_MODES)} (the server validates the value).",
)
@click.option(
    "--scope-filter",
    default=None,
    help="Scope tag to match, exact ('user:alice') or one trailing-'*' prefix ('user:alice*'); not with --graph-mode.",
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
def explain(
    query: str,
    collections: tuple[str, ...],
    top_k: int | None,
    no_rerank: bool,
    hyde: bool,
    rag_fusion: bool,
    graph_mode: str | None,
    scope_filter: str | None,
    json_flag: bool,
    api_url: str,
    api_key: str | None,
) -> None:
    """Explain how a query ranks (proxies POST /explain; requires server running)."""
    key = _resolve_api_key(api_key)
    base_url = api_url.rstrip("/")
    body: dict = {"query": query}
    if len(collections) == 1:
        body["collection"] = collections[0]
    elif collections:
        body["collections"] = list(collections)
    body |= _given(
        top_k=top_k,
        rerank=False if no_rerank else None,
        hyde=hyde or None,
        rag_fusion=rag_fusion or None,
        graph_mode=graph_mode,
        scope_filter=scope_filter,
    )

    resp = _send_or_exit(
        base_url,
        lambda: httpx.post(
            f"{base_url}/explain",
            json=body,
            headers={"Authorization": f"Bearer {key}"},
            timeout=CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS,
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
    for rank, result in enumerate(results, start=1):
        click.echo(_result_line(rank, result))
