"""``DocumentsService``: the one place the documents of a collection are listed, ordered, paged and counted (C2).

Nothing here imports a transport: a failure is a :class:`ServiceError`, and "not visible" is a ``None`` result.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from bisect import bisect_right
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from archon_search._types import DocumentInfo
from archon_search.services.collections_service import lookup_visible
from archon_search.services.list_limits import LIST_DEFAULT_LIMIT, check_list_limit
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import CollectionOwnershipError, StoreReadError
from archon_search.sync import configured_collection_paths

if TYPE_CHECKING:
    from archon_search.config import SearchConfig
    from archon_search.services.authz import AuthIdentity
    from archon_search.store import SearchStore

logger = logging.getLogger(__name__)

CURSOR_NOT_A_MARKER_DETAIL: Final[str] = "cursor is not a document-list marker; restart the listing without a cursor"

_MARKER_PREFIX: Final[str] = "d1."
_MARKER_RE: Final[re.Pattern[str]] = re.compile(r"d1\.[A-Za-z0-9_-]+")


@dataclass(frozen=True, slots=True)
class DocumentsListCommand:
    """What an adapter asks of ``DocumentsService.list``; ``cursor`` is the previous page's ``next_cursor``."""

    collection: str
    limit: int = LIST_DEFAULT_LIMIT
    cursor: str | None = None


@dataclass(frozen=True, slots=True)
class DocumentsListOutcome:
    """One page: ``total`` counts every document visible to the caller, from the same read as ``items``."""

    items: tuple[DocumentInfo, ...]
    next_cursor: str | None
    total: int


def _position(document: DocumentInfo) -> tuple[str, str]:
    """The order of the list: stored path, then document id."""
    return document.source_path, document.doc_id


def _encode_marker(position: tuple[str, str]) -> str:
    """``d1.`` and the unpadded URL-safe base64 of the JSON pair ``[source_path, doc_id]``."""
    pair = json.dumps(position, ensure_ascii=False, separators=(",", ":")).encode()
    return _MARKER_PREFIX + base64.urlsafe_b64encode(pair).rstrip(b"=").decode("ascii")


def _decode_marker(cursor: str) -> tuple[str, str]:
    """The position *cursor* names, or ``ServiceError(VALIDATION)``; only the canonical encoding of a pair passes."""
    if _MARKER_RE.fullmatch(cursor):
        payload = cursor.removeprefix(_MARKER_PREFIX)
        try:
            pair = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode())
            if isinstance(pair, list) and len(pair) == 2 and all(isinstance(part, str) for part in pair):
                position = (pair[0], pair[1])
                if _encode_marker(position) == cursor:
                    return position
        except (ValueError, RecursionError):  # bad base64, UTF-8 or JSON, a lone surrogate, deep nesting
            pass
    raise ServiceError(ServiceErrorKind.VALIDATION, CURSOR_NOT_A_MARKER_DETAIL)


def _page(documents: list[DocumentInfo], after: tuple[str, str] | None, limit: int) -> DocumentsListOutcome:
    """Sort *documents* in place and cut the page of *limit* that follows the position *after*."""
    documents.sort(key=_position)
    start = 0 if after is None else bisect_right(documents, after, key=_position)
    items = tuple(documents[start : start + limit])
    more = start + limit < len(documents)
    return DocumentsListOutcome(
        items=items, next_cursor=_encode_marker(_position(items[-1])) if more else None, total=len(documents)
    )


class DocumentsService:
    """Lists the documents of one collection the caller sees."""

    def __init__(self, search_store: SearchStore, config: SearchConfig | None = None) -> None:
        self._search_store = search_store
        self._config = config

    async def list(self, command: DocumentsListCommand, caller: AuthIdentity) -> DocumentsListOutcome | None:
        """One page of the documents of ``command.collection``, or ``None`` when *caller* does not see it.

        The limit and then the cursor are checked before any store call. A visible collection without a metadata row
        (a configured folder never synced) is an empty page with no chunk-table read. Raises
        ``ServiceError(VALIDATION)`` and, when the metadata or the chunk table cannot be read,
        ``ServiceError(METADATA_STORE_ERROR)``: never an empty page.
        """
        check_list_limit(command.limit)
        after = None if command.cursor is None else _decode_marker(command.cursor)
        name = command.collection
        paths = configured_collection_paths(self._config) if self._config is not None else {}
        try:
            visible, meta = await lookup_visible(self._search_store, name, caller.namespace, configured=name in paths)
        except Exception as exc:
            logger.exception("Listing documents: reading the metadata of collection %r failed", name)
            raise ServiceError(ServiceErrorKind.METADATA_STORE_ERROR) from exc
        if not visible:
            return None
        if meta is None:
            return DocumentsListOutcome(items=(), next_cursor=None, total=0)
        try:
            documents = await self._search_store.list_documents(name, caller.namespace)
        except CollectionOwnershipError:  # re-created by another namespace since the metadata read
            return None
        except StoreReadError as exc:
            logger.exception("Listing documents: reading collection %r failed", name)
            raise ServiceError(ServiceErrorKind.METADATA_STORE_ERROR) from exc
        return await asyncio.to_thread(_page, documents, after, command.limit)
