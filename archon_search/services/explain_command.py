"""``ExplainCommand`` and the normaliser of an explain request.

Every interface (REST, MCP) hands the service the same transport-free command: REST's nine field names, none of
``filters``, ``include_metadata`` or ``acl_context`` (explain always returns metadata and the ACL gate).  Unlike search,
giving neither ``collection`` nor ``collections`` is valid and means centroid routing.

The rules run in REST's effective order, with REST's exact texts, because clients and tests pin those strings: the
request model's field rules (query, collection names, ``top_k`` at least one, ``graph_mode`` value), its model rules
(``collection`` with ``collections``, ``rerank`` off with several collections), then the handler body (fan-out limit,
``top_k`` maximum, ``scope_filter`` syntax, ``scope_filter`` with ``graph_mode``, the ``[graph] enabled`` switch,
``graph_mode`` with any ``collections`` list).  The first failure wins.

Nothing here imports a transport (``fastapi``, ``fastmcp``, ``click``): a failure is a :class:`ServiceError`.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Final

from archon_search.constants import TOP_K_MIN, VALID_GRAPH_MODES
from archon_search.services.search_command import (
    COLLECTION_AND_COLLECTIONS_DETAIL,
    GRAPH_DISABLED_DETAIL,
    INVALID_GRAPH_MODE_DETAIL,
    SCOPE_FILTER_GRAPH_MODE_DETAIL,
    TOP_K_BELOW_MINIMUM_DETAIL,
    dedupe_collections,
    normalize_collection,
    normalize_query,
)
from archon_search.services.service_error import (
    ServiceError,
    ServiceErrorKind,
    fanout_exceeded_detail,
    top_k_exceeded_detail,
)
from archon_search.services.validators import validate_scope_filter

EXPLAIN_TOP_K_DEFAULT: Final[int] = 5

_NO_RERANK_MULTI_COLLECTION_DETAIL: Final[str] = "reranking cannot be disabled for multi-collection search in v1"


@dataclass(frozen=True, slots=True)
class ExplainCommand:
    """What an adapter asks of the explain service; the fields REST's request carries, under the same names.

    At most one of ``collection`` (pinned) or ``collections`` (fan-out) is set; neither means centroid routing.
    ``top_k`` defaults to 5 (explain's default, never the configured ``top_k_return``).
    """

    query: str
    collection: str | None = None
    collections: tuple[str, ...] | None = None
    top_k: int = EXPLAIN_TOP_K_DEFAULT
    rerank: bool = True
    hyde: bool = False
    rag_fusion: bool = False
    graph_mode: str | None = None
    scope_filter: str | None = None


def check_explain_selection(
    collection: str | None,
    collections: Sequence[str] | None,
    *,
    rerank: bool,
) -> None:
    """The two model-level rules on already normalised names, in order, or raise ``ServiceError``.

    ``collection`` with ``collections`` is rejected, then ``rerank`` off with more than one collection.  Giving neither
    is valid (centroid routing).  REST's request model calls this after its field rules.
    """
    if collection is not None and collections is not None:
        raise ServiceError(ServiceErrorKind.VALIDATION, COLLECTION_AND_COLLECTIONS_DETAIL)
    if not rerank and collections is not None and len(collections) > 1:
        raise ServiceError(ServiceErrorKind.VALIDATION, _NO_RERANK_MULTI_COLLECTION_DETAIL)


def normalize_explain_command(
    command: ExplainCommand,
    *,
    max_fanout: int,
    top_k_max: int,
    graph_enabled: bool,
) -> ExplainCommand:
    """Return *command* normalised and checked against the operator's limits, or raise ``ServiceError``.

    Strips the query and the names, removes duplicate names keeping their order, and applies the rules in the order the
    module docstring gives.  The first failure wins.
    """
    query = normalize_query(command.query)
    collection = normalize_collection(command.collection)
    collections = dedupe_collections(command.collections)
    if command.top_k < TOP_K_MIN:
        raise ServiceError(ServiceErrorKind.VALIDATION, TOP_K_BELOW_MINIMUM_DETAIL)
    if command.graph_mode is not None and command.graph_mode not in VALID_GRAPH_MODES:
        raise ServiceError(ServiceErrorKind.INVALID_GRAPH_MODE, INVALID_GRAPH_MODE_DETAIL)
    check_explain_selection(collection, collections, rerank=command.rerank)
    if collections is not None and len(collections) > max_fanout:
        raise ServiceError(ServiceErrorKind.VALIDATION, fanout_exceeded_detail(max_fanout))
    if command.top_k > top_k_max:
        raise ServiceError(ServiceErrorKind.VALIDATION, top_k_exceeded_detail(command.top_k, top_k_max))

    scope_filter_error = validate_scope_filter(command.scope_filter)
    if scope_filter_error is not None:
        raise ServiceError(ServiceErrorKind.INVALID_SCOPE_FILTER, scope_filter_error)
    if command.scope_filter is not None and command.graph_mode is not None:
        raise ServiceError(ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE, SCOPE_FILTER_GRAPH_MODE_DETAIL)
    if command.graph_mode is not None and not graph_enabled:
        raise ServiceError(ServiceErrorKind.GRAPH_DISABLED, GRAPH_DISABLED_DETAIL)
    if command.graph_mode is not None and collections is not None:
        raise ServiceError(ServiceErrorKind.GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED)
    return replace(command, query=query, collection=collection, collections=collections)
