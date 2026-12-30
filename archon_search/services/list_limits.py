"""The page size of a paged list: default, bounds and the one range check, shared by every paged list service.

Nothing here imports a transport: a failure is a :class:`ServiceError`.
"""
from __future__ import annotations

from typing import Final

from archon_search.services.service_error import ServiceError, ServiceErrorKind

LIST_DEFAULT_LIMIT: Final[int] = 50
LIST_MIN_LIMIT: Final[int] = 1
LIST_MAX_LIMIT: Final[int] = 200

LIMIT_OUT_OF_RANGE_DETAIL: Final[str] = f"limit must be between {LIST_MIN_LIMIT} and {LIST_MAX_LIMIT}"


def check_list_limit(limit: int) -> None:
    """Raise ``ServiceError(VALIDATION)`` when *limit* is outside 1 to 200."""
    if not LIST_MIN_LIMIT <= limit <= LIST_MAX_LIMIT:
        raise ServiceError(ServiceErrorKind.VALIDATION, LIMIT_OUT_OF_RANGE_DETAIL)
