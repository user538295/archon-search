"""archon-search explain: the retrieval trace of a query through the running server (POST /explain)."""
from __future__ import annotations

import json

import click
import httpx

from archon_search.cli._helpers import (
    _DEFAULT_API_URL,
    _clean,
    _error_message,
    _excerpt,
    _given,
    _is_list_of_objects,
    _is_printable_score,
    _json_payload,
    _resolve_api_key,
    _result_line,
    _send_or_exit,
    _wait_notice,
)
from archon_search.constants import (
    CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS,
    VALID_GRAPH_MODES,
)

_BREAKDOWN_INDENT = "    "
_SECTION_INDENT = "  "
_NEAR_MISS_BREAKDOWN_INDENT = _BREAKDOWN_INDENT + _SECTION_INDENT
_NULL = "-"
_SCORE_KEYS = ("vector_score", "fts_score", "rrf_score", "reranker_score")
_RANK_KEYS = ("vector_rank", "fts_rank")
_KIND_KEYS = ("vector_score_kind", "fts_score_kind")
_CANDIDATE_TEXT_KEYS = ("collection", "source_path", "text")
_FLAG_KEYS = ("rerank", "hyde_applied", "rag_fusion_applied", "acl_filtered")
_WAIT_NOTICE = "Still working. Explain can take 2 minutes or more on a cold start."
_STOP_MESSAGE = "No answer after {seconds:g} s. The server may still be loading models. Run again."


def _is_number_or_null(value: object) -> bool:
    return value is None or _is_printable_score(value)


def _is_rank_or_null(value: object) -> bool:
    return value is None or (isinstance(value, int) and not isinstance(value, bool))


def _is_text_or_null(value: object) -> bool:
    return value is None or isinstance(value, str)


def _is_bool_or_null(value: object) -> bool:
    return value is None or isinstance(value, bool)


def _list_or_empty(value: object) -> object:
    """A missing or ``null`` list is an empty list; anything else is returned for the caller to check."""
    return [] if value is None else value


def _candidate_problem(candidate: dict) -> str | None:
    """What is wrong with a result or near-miss the plain output prints, or ``None``."""
    if not _is_printable_score(candidate.get("score", 0.0)):
        return "a result or near-miss score is not a number"
    if not all(isinstance(candidate.get(key, ""), str) for key in _CANDIDATE_TEXT_KEYS):
        return "a result or near-miss text field is not a string"
    breakdown = candidate.get("breakdown")
    if breakdown is None:
        return None
    if not isinstance(breakdown, dict):
        return "a breakdown is not an object"
    if not all(_is_number_or_null(breakdown.get(key)) for key in _SCORE_KEYS):
        return "a breakdown score is not a number"
    if not all(_is_rank_or_null(breakdown.get(key)) for key in _RANK_KEYS):
        return "a breakdown rank is not an integer"
    if not all(_is_text_or_null(breakdown.get(key)) for key in _KIND_KEYS):
        return "a breakdown score kind is not a string"
    return None


def _routing_problem(routing: object) -> str | None:
    if routing is None:
        return None
    if not isinstance(routing, dict):
        return "routing is not an object"
    if not _is_number_or_null(routing.get("confidence_threshold")):
        return "the routing threshold is not a number"
    if not _is_text_or_null(routing.get("chosen_collection")):
        return "the chosen collection is not a string"
    if not _is_bool_or_null(routing.get("chosen_below_threshold")):
        return "chosen_below_threshold is not a boolean"
    candidates = _list_or_empty(routing.get("candidates"))
    if not _is_list_of_objects(candidates):
        return "routing candidates is not a list of objects"
    if not all(_is_number_or_null(candidate.get("centroid_score")) for candidate in candidates):
        return "a routing centroid score is not a number"
    if not all(_is_text_or_null(candidate.get("collection")) for candidate in candidates):
        return "a routing candidate collection is not a string"
    return None


def _excluded_problem(excluded: object) -> str | None:
    if not _is_list_of_objects(excluded):
        return "excluded_collections is not a list of objects"
    if not all(_is_text_or_null(item.get(key)) for item in excluded for key in ("name", "reason")):
        return "an excluded collection field is not a string"
    return None


def _shape_problem(payload: dict) -> str | None:
    """What is wrong with the shape of a 200 body the plain output reads, or ``None`` when it can be printed.

    A missing or ``null`` ``results``, ``near_misses`` or ``excluded_collections`` is an empty list;
    any other non-list is a problem.
    """
    results = _list_or_empty(payload.get("results"))
    if not _is_list_of_objects(results):
        return "results is not a list of objects"
    near_misses = _list_or_empty(payload.get("near_misses"))
    if not _is_list_of_objects(near_misses):
        return "near_misses is not a list of objects"
    for candidate in (*results, *near_misses):
        problem = _candidate_problem(candidate)
        if problem is not None:
            return problem
    problem = _excluded_problem(_list_or_empty(payload.get("excluded_collections")))
    if problem is not None:
        return problem
    if not all(_is_bool_or_null(payload.get(key)) for key in _FLAG_KEYS):
        return "a flag is not a boolean"
    if not all(_is_text_or_null(payload.get(key)) for key in ("rag_fusion_failure_reason", "graph_mode_applied")):
        return "a note is not a string"
    return _routing_problem(payload.get("routing"))


def _number(value: object) -> str:
    return _NULL if value is None else f"{value:.4f}"


def _field(item: dict, key: str) -> str:
    """The server string at *key* on one line (cleaned and cut), or the null mark when it is missing or ``null``."""
    value = item.get(key)
    return _NULL if value is None else _excerpt(str(value))


def _breakdown_line(breakdown: dict, indent: str) -> str:
    """The score parts of one candidate; a null part prints as the null mark and a null score kind is left out."""
    parts = []
    for name, rank, score, kind in (
        ("vector", "vector_rank", "vector_score", "vector_score_kind"),
        ("fts", "fts_rank", "fts_score", "fts_score_kind"),
    ):
        part = f"{name} rank={_field(breakdown, rank)} score={_number(breakdown.get(score))}"
        if breakdown.get(kind) is not None:
            part += f" {_field(breakdown, kind)}"
        parts.append(part)
    parts.append(f"rrf={_number(breakdown.get('rrf_score'))}")
    parts.append(f"reranker={_number(breakdown.get('reranker_score'))}")
    return indent + " | ".join(parts)


def _echo_candidate_breakdown(candidate: dict, indent: str) -> None:
    if candidate.get("breakdown") is not None:
        click.echo(_breakdown_line(candidate["breakdown"], indent))


def _echo_routing(routing: dict) -> None:
    below = "yes" if routing.get("chosen_below_threshold") else "no"
    click.echo(
        f"Routing: chose {_field(routing, 'chosen_collection')}"
        f" (threshold {_number(routing.get('confidence_threshold'))}, below threshold: {below})"
    )
    for candidate in _list_or_empty(routing.get("candidates")):
        click.echo(f"{_SECTION_INDENT}{_field(candidate, 'collection')}  {_number(candidate.get('centroid_score'))}")


def _echo_near_misses(near_misses: list[dict], first_rank: int) -> None:
    """One line per near-miss; ``ExplainNearMiss`` has no ``text``, so its line is a result line with no excerpt."""
    if near_misses:
        click.echo("Near misses:")
    for rank, near_miss in enumerate(near_misses, start=first_rank):
        click.echo(_SECTION_INDENT + _result_line(rank, {**near_miss, "text": ""}).rstrip())
        _echo_candidate_breakdown(near_miss, _NEAR_MISS_BREAKDOWN_INDENT)


def _echo_excluded(excluded: list[dict]) -> None:
    if excluded:
        click.echo("Excluded collections:")
    for item in excluded:
        click.echo(f"{_SECTION_INDENT}{_field(item, 'name')}: {_field(item, 'reason')}")


def _applied_flags(payload: dict) -> list[str]:
    flags = []
    if payload.get("rerank") is False:
        flags.append("no rerank")
    if payload.get("hyde_applied"):
        flags.append("hyde")
    if payload.get("rag_fusion_applied"):
        flags.append("rag-fusion")
    if payload.get("graph_mode_applied"):
        flags.append(f"graph-mode={_field(payload, 'graph_mode_applied')}")
    if payload.get("acl_filtered"):
        flags.append("acl-filtered")
    return flags


def _echo_human(payload: dict) -> None:
    """Print results with their breakdown, then the routing, near-miss and excluded sections and the applied flags."""
    results = _list_or_empty(payload.get("results"))
    if not results:
        click.echo("No results found.")
    for rank, result in enumerate(results, start=1):
        click.echo(_result_line(rank, result))
        _echo_candidate_breakdown(result, _BREAKDOWN_INDENT)
    if payload.get("routing") is not None:
        _echo_routing(payload["routing"])
    _echo_near_misses(_list_or_empty(payload.get("near_misses")), first_rank=len(results) + 1)
    _echo_excluded(_list_or_empty(payload.get("excluded_collections")))
    if payload.get("rag_fusion_failure_reason"):
        click.echo(f"RAG Fusion failed: {_field(payload, 'rag_fusion_failure_reason')}")
    flags = _applied_flags(payload)
    if flags:
        click.echo(f"Applied: {', '.join(flags)}")


def _post_explain(base_url: str, key: str, body: dict) -> httpx.Response:
    """POST *body* with the wait notice shown while it runs; a read timeout prints the stop message and exits 1."""
    try:
        with _wait_notice(_WAIT_NOTICE):
            return httpx.post(
                f"{base_url}/explain",
                json=body,
                headers={"Authorization": f"Bearer {key}"},
                timeout=CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS,
            )
    except httpx.ReadTimeout:
        click.echo(_STOP_MESSAGE.format(seconds=CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS), err=True)
        raise SystemExit(1)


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

    resp = _send_or_exit(base_url, lambda: _post_explain(base_url, key, body))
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
    _echo_human(payload)
