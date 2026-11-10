"""``RouteCommand`` and the normaliser of a route request.

Every interface (REST, MCP) hands the service the same transport-free command: REST's two field names, ``query`` and
``slots``.  ``slots`` omitted (``None``) means the configured ``routing_shortlist_size``; it has no upper bound.

The rules run in REST's order with REST's exact texts: a blank query first, then ``slots`` below one.  Unlike
:func:`~archon_search.services.search_command.normalize_query` the query is **not** stripped: the router receives it
exactly as the caller sent it.  The two checks are separate functions so the service can record ``empty_query`` or
``slot_out_of_range`` by the rule that failed, never by its text.

Nothing here imports a transport (``fastapi``, ``fastmcp``, ``click``): a failure is a :class:`ServiceError`.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Final

from archon_search.services.search_command import QUERY_EMPTY_DETAIL
from archon_search.services.service_error import ServiceError, ServiceErrorKind

ROUTE_SLOTS_MIN: Final[int] = 1
SLOTS_BELOW_MINIMUM_DETAIL: Final[str] = f"slots must be >= {ROUTE_SLOTS_MIN}"


@dataclass(frozen=True, slots=True)
class RouteCommand:
    """What an adapter asks of the route service; REST's request fields under the same names.

    ``slots`` is the cap on routable names; ``None`` means the configured ``routing_shortlist_size``.
    """

    query: str
    slots: int | None = None


def check_route_query(query: str) -> None:
    """Raise ``ServiceError(VALIDATION)`` when *query* is empty or whitespace-only; the query is not modified."""
    if not query.strip():
        raise ServiceError(ServiceErrorKind.VALIDATION, QUERY_EMPTY_DETAIL)


def check_route_slots(slots: int | None) -> None:
    """Raise ``ServiceError(VALIDATION)`` when *slots* is given and below one; ``None`` and any larger value pass."""
    if slots is not None and slots < ROUTE_SLOTS_MIN:
        raise ServiceError(ServiceErrorKind.VALIDATION, SLOTS_BELOW_MINIMUM_DETAIL)


class RouteRule(Enum):
    """The two validation rules, so a caller can tell which one failed without reading its text."""

    EMPTY_QUERY = "empty_query"
    SLOTS_OUT_OF_RANGE = "slot_out_of_range"


# REST's order: the one place it is written.  ``normalize_route_command`` and the service both walk it.
ROUTE_RULES: Final[tuple[tuple[RouteRule, Callable[[RouteCommand], None]], ...]] = (
    (RouteRule.EMPTY_QUERY, lambda command: check_route_query(command.query)),
    (RouteRule.SLOTS_OUT_OF_RANGE, lambda command: check_route_slots(command.slots)),
)


def normalize_route_command(command: RouteCommand) -> RouteCommand:
    """Return *command* unchanged after the blank-query check and then the ``slots`` check, or raise ``ServiceError``."""
    for _rule, check in ROUTE_RULES:
        check(command)
    return command
