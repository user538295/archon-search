"""``DocumentsService``: the one place the documents of a collection are listed (all of them, or the expiring ones;
ordered, paged and counted) and deleted.

Nothing here imports a transport: a failure is a :class:`ServiceError`, and "not visible" is a ``None`` result.
"""
from __future__ import annotations

import asyncio
import base64
import builtins
import json
import logging
import re
from bisect import bisect_right
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from archon_search._types import DocumentInfo, ExpiringDocumentInfo, normalize_iso_utc
from archon_search.constants import (
    DEFAULT_NAMESPACE,
    EXPIRING_DEFAULT_WITHIN_HOURS,
    EXPIRING_MAX_WITHIN_HOURS,
    EXPIRING_MIN_WITHIN_HOURS,
)
from archon_search.services.collections_service import lookup_visible
from archon_search.services.list_limits import LIST_DEFAULT_LIMIT, check_list_limit
from archon_search.services.service_error import (
    ServiceError,
    ServiceErrorKind,
    quarantined_error,
)
from archon_search.store import (
    CollectionOwnershipError,
    DocumentHidden,
    StoreBusyError,
    StoreQuarantinedError,
    StoreReadError,
    is_valid_collection_name,
    is_valid_doc_id,
)
from archon_search.sync import configured_collection_paths

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from archon_search.collection_meta import CollectionMeta
    from archon_search.config import SearchConfig
    from archon_search.pipeline import SearchPipeline
    from archon_search.services.authz import AuthIdentity
    from archon_search.store import SearchStore

logger = logging.getLogger(__name__)

CURSOR_NOT_A_MARKER_DETAIL: Final[str] = "cursor is not a document-list marker; restart the listing without a cursor"

WITHIN_HOURS_OUT_OF_RANGE_DETAIL: Final[str] = (
    f"within_hours must be between {EXPIRING_MIN_WITHIN_HOURS} and {EXPIRING_MAX_WITHIN_HOURS}"
)
CURSOR_NOT_AN_EXPIRING_MARKER_DETAIL: Final[str] = (
    "cursor is not an expiring-list marker; restart the listing without a cursor"
)
WINDOW_DIFFERS_FROM_CURSOR_DETAIL: Final[str] = (
    "within_hours differs from the window of the cursor; omit it or restart the listing without a cursor"
)

_MARKER_PREFIX: Final[str] = "d1."
_EXPIRING_MARKER_PREFIX: Final[str] = "e1."
_MARKER_PAYLOAD_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_-]+")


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
class DocumentsExpiringCommand:
    """What an adapter asks of ``DocumentsService.list_expiring``.

    ``within_hours`` absent means the cursor's window, else 24; ``cursor`` is the previous page's ``next_cursor``.
    """

    collection: str
    within_hours: int | None = None
    limit: int = LIST_DEFAULT_LIMIT
    cursor: str | None = None


@dataclass(frozen=True, slots=True)
class DocumentsExpiringOutcome:
    """One page: ``within_hours`` is the window applied; ``total`` counts every visible file it holds."""

    within_hours: int
    items: tuple[ExpiringDocumentInfo, ...]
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


def _expiring_position(document: ExpiringDocumentInfo) -> tuple[str, str]:
    """The order of the expiring list: earliest date (fixed-width UTC, so string order is time order), then id."""
    return document.earliest_expires_at, document.doc_id


def _encode_marker(prefix: str, fields: tuple[int | str, ...]) -> str:
    """*prefix* and the unpadded URL-safe base64 of the JSON array *fields*."""
    array = json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode()
    return prefix + base64.urlsafe_b64encode(array).rstrip(b"=").decode("ascii")


def _decode_marker[F: tuple[int | str, ...]](
    cursor: str, prefix: str, parse: Callable[[list], F | None], refusal: str
) -> F:
    """The fields *cursor* holds, or ``ServiceError(VALIDATION, refusal)``.

    Only the canonical encoding, under *prefix*, of an array that *parse* accepts passes.
    """
    if cursor.startswith(prefix) and _MARKER_PAYLOAD_RE.fullmatch(cursor, len(prefix)):
        payload = cursor.removeprefix(prefix)
        try:
            array = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode())
            fields = parse(array) if isinstance(array, list) else None
            if fields is not None and _encode_marker(prefix, fields) == cursor:
                return fields
        except (ValueError, RecursionError):  # bad base64, UTF-8 or JSON, a lone surrogate, deep nesting
            pass
    raise ServiceError(ServiceErrorKind.VALIDATION, refusal)


def _position_fields(array: list) -> tuple[str, str] | None:
    match array:
        case [str(first), str(second)]:
            return first, second
    return None


def _window_position_fields(array: list) -> tuple[int, str, str] | None:
    match array:
        case [int(window), str(earliest), str(doc_id)] if (
            type(window) is int  # not a bool
            and EXPIRING_MIN_WITHIN_HOURS <= window <= EXPIRING_MAX_WITHIN_HOURS
        ):
            return window, earliest, doc_id
    return None


def _page[T](
    rows: list[T],
    position: Callable[[T], tuple[str, str]],
    after: tuple[str, str] | None,
    limit: int,
    prefix: str,
    *leading: int,
) -> tuple[tuple[T, ...], str | None, int]:
    """Sort *rows* in place by *position* and cut the page of *limit* that follows the position *after*.

    Returns the page, the marker of its last row under *prefix* (*leading* fields first) when more rows follow, and the
    number of rows.
    """
    rows.sort(key=position)
    start = 0 if after is None else bisect_right(rows, after, key=position)
    items = tuple(rows[start : start + limit])
    more = start + limit < len(rows)
    return items, _encode_marker(prefix, (*leading, *position(items[-1]))) if more else None, len(rows)


class DocumentsService:
    """Lists the documents, or the expiring ones, of one collection the caller sees, and deletes one under the
    namespace that owns it.
    """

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

    async def _read_visible[T](
        self, name: str, caller: AuthIdentity, read: Callable[[], Awaitable[builtins.list[T]]]
    ) -> builtins.list[T] | None:
        """What *read* answers for *name*, or ``None`` when *caller* does not see the collection.

        A visible collection without a metadata row (a configured folder never synced) is empty and *read* is not
        called. A store refusal because another namespace owns the name by now is ``None``; an unreadable table is
        ``ServiceError(METADATA_STORE_ERROR)``.
        """
        visible, meta = await self._lookup(name, caller, configured=self._is_configured(name))
        if not visible:
            return None
        if meta is None:
            return []
        try:
            return await read()
        except StoreQuarantinedError as exc:
            raise quarantined_error() from exc
        except CollectionOwnershipError:  # re-created by another namespace since the metadata read
            return None
        except StoreReadError as exc:
            logger.exception("Listing: reading the chunks of collection %r failed", name)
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
        after = None
        if command.cursor is not None:
            after = _decode_marker(command.cursor, _MARKER_PREFIX, _position_fields, CURSOR_NOT_A_MARKER_DETAIL)
        name = command.collection
        documents = await self._read_visible(
            name, caller, lambda: self._search_store.list_documents(name, caller.namespace)
        )
        if documents is None:
            return None
        page = await asyncio.to_thread(_page, documents, _position, after, command.limit, _MARKER_PREFIX)
        return DocumentsListOutcome(*page)

    async def list_expiring(
        self, command: DocumentsExpiringCommand, caller: AuthIdentity
    ) -> DocumentsExpiringOutcome | None:
        """One page of the files of ``command.collection`` that are overdue or expire within the window, soonest first,
        or ``None`` when *caller* does not see the collection.

        Before any store call, in this order: the window's range, the limit, the cursor, then the window against the
        cursor's. The window is the given one, else the cursor's, else 24 hours. Visibility and failures are those of
        :meth:`list`. Nothing is written or removed.
        """
        within_hours = command.within_hours
        if within_hours is not None and not (
            type(within_hours) is int  # a bool or a float would go into a marker the decoder refuses
            and EXPIRING_MIN_WITHIN_HOURS <= within_hours <= EXPIRING_MAX_WITHIN_HOURS
        ):
            raise ServiceError(ServiceErrorKind.VALIDATION, WITHIN_HOURS_OUT_OF_RANGE_DETAIL)
        check_list_limit(command.limit)
        after = None
        window = EXPIRING_DEFAULT_WITHIN_HOURS if within_hours is None else within_hours
        if command.cursor is not None:
            window, earliest, doc_id = _decode_marker(
                command.cursor,
                _EXPIRING_MARKER_PREFIX,
                _window_position_fields,
                CURSOR_NOT_AN_EXPIRING_MARKER_DETAIL,
            )
            if within_hours is not None and within_hours != window:
                raise ServiceError(ServiceErrorKind.VALIDATION, WINDOW_DIFFERS_FROM_CURSOR_DETAIL)
            after = earliest, doc_id
        name = command.collection

        async def read() -> builtins.list[ExpiringDocumentInfo]:
            now = datetime.now(UTC)
            return await self._search_store.list_expiring_documents(
                name,
                caller.namespace,
                normalize_iso_utc(now),
                normalize_iso_utc(now + timedelta(hours=window)),
            )

        files = await self._read_visible(name, caller, read)
        if files is None:
            return None
        page = await asyncio.to_thread(
            _page, files, _expiring_position, after, command.limit, _EXPIRING_MARKER_PREFIX, window
        )
        return DocumentsExpiringOutcome(window, *page)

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
        except StoreQuarantinedError as exc:
            raise quarantined_error() from exc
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
