"""``DocumentsService``: the one place the documents of a collection are listed (ordered, paged and counted) and deleted.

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
from archon_search.constants import DEFAULT_NAMESPACE
from archon_search.services.collections_service import lookup_visible
from archon_search.services.list_limits import LIST_DEFAULT_LIMIT, check_list_limit
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import (
    CollectionOwnershipError,
    DocumentHidden,
    StoreBusyError,
    StoreReadError,
    is_valid_collection_name,
    is_valid_doc_id,
)
from archon_search.sync import configured_collection_paths

if TYPE_CHECKING:
    from archon_search.collection_meta import CollectionMeta
    from archon_search.config import SearchConfig
    from archon_search.pipeline import SearchPipeline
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


@dataclass(frozen=True, slots=True)
class DocumentsDeleteCommand:
    """What an adapter asks of ``DocumentsService.delete``."""

    collection: str
    doc_id: str


@dataclass(frozen=True, slots=True)
class DocumentsDeleteOutcome:
    """``deleted`` counts the removed chunks; 0 means "no such document" for this caller."""

    deleted: int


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
    """Lists the documents of one collection the caller sees, and deletes one under the namespace that owns it."""

    def __init__(
        self, search_store: SearchStore, config: SearchConfig | None = None, *, pipeline: SearchPipeline
    ) -> None:
        self._search_store = search_store
        self._config = config
        self._pipeline = pipeline

    def _is_configured(self, name: str) -> bool:
        return self._config is not None and name in configured_collection_paths(self._config)

    async def _lookup(
        self, name: str, caller: AuthIdentity, *, configured: bool
    ) -> tuple[bool, CollectionMeta | None]:
        """:func:`lookup_visible`; a failure is ``ServiceError(METADATA_STORE_ERROR)``."""
        try:
            return await lookup_visible(self._search_store, name, caller.namespace, configured=configured)
        except Exception as exc:
            logger.exception("Documents: reading the metadata of collection %r failed", name)
            raise ServiceError(ServiceErrorKind.METADATA_STORE_ERROR) from exc

    async def _delete_owner(self, name: str, caller: AuthIdentity) -> tuple[bool, str | None]:
        """Whether *caller* may delete from *name*, and the namespace to delete under (``None``: no row anywhere).

        A row in the caller's namespace wins. Without one, an admin reaches the row of another namespace: ``default``'s
        if there is one, else the first in sort order (a legacy name can have rows in several).
        """
        configured = self._is_configured(name)
        # An admin's sight of a folder without a row is decided below, so the other rows are not read for it here.
        visible, meta = await self._lookup(name, caller, configured=configured and not caller.admin)
        if meta is not None:
            return True, caller.namespace
        if not caller.admin:
            return visible, None
        owners: set[str] = set()
        if is_valid_collection_name(name):
            try:
                owners = await self._search_store.collection_owners(name)
            except Exception as exc:
                logger.exception("Documents: reading the owners of collection %r failed", name)
                raise ServiceError(ServiceErrorKind.METADATA_STORE_ERROR) from exc
        if not owners:
            return configured, None
        return True, DEFAULT_NAMESPACE if DEFAULT_NAMESPACE in owners else min(owners)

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
        visible, meta = await self._lookup(name, caller, configured=self._is_configured(name))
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

    async def delete(self, command: DocumentsDeleteCommand, caller: AuthIdentity) -> DocumentsDeleteOutcome | None:
        """Remove one document of ``command.collection``, or ``None`` when *caller* does not see the collection.

        An admin reaches every namespace's collection; the delete then runs under the owner's namespace and, when it
        removed chunks, writes one audit line.

        In this order: the collection, the document ID (malformed is 0), a configured folder never synced (0, no
        chunk-table read), then the delete. A document hidden from a non-admin is 0. Raises
        ``ServiceError(METADATA_STORE_ERROR)`` and ``ServiceError(STORE_BUSY)``; nothing is removed then.
        """
        name = command.collection
        visible, owner = await self._delete_owner(name, caller)
        if not visible:
            return None
        if owner is None or not is_valid_doc_id(command.doc_id):
            return DocumentsDeleteOutcome(deleted=0)
        try:
            deleted = await self._pipeline.delete_document(
                command.doc_id, name, owner, visible_to=None if caller.admin else caller.namespace
            )
        except DocumentHidden:
            return DocumentsDeleteOutcome(deleted=0)
        except CollectionOwnershipError:  # re-created by another namespace since the metadata read
            return None
        except StoreBusyError as exc:
            raise ServiceError(ServiceErrorKind.STORE_BUSY) from exc
        except StoreReadError as exc:
            logger.exception("Deleting a document: reading collection %r failed", name)
            raise ServiceError(ServiceErrorKind.METADATA_STORE_ERROR) from exc
        if deleted and owner != caller.namespace:
            logger.info(
                "delete document: caller_namespace=%r owner_namespace=%r collection=%r doc_id=%s deleted=%d",
                caller.namespace,
                owner,
                name,
                command.doc_id,
                deleted,
            )
        return DocumentsDeleteOutcome(deleted=deleted)
