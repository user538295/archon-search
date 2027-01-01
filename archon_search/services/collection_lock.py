"""The one bounded wait for a collection's write lock, shared by every interface's ingest, add and delete."""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, overload

from archon_search import constants as _constants
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import CollectionOwnershipError

if TYPE_CHECKING:
    from archon_search.store import SearchStore

@overload
async def acquire_collection_lock(store: SearchStore, collection: str, namespace: None = None) -> asyncio.Lock: ...
@overload
async def acquire_collection_lock(store: SearchStore, collection: str, namespace: str | None) -> asyncio.Lock | None: ...


async def acquire_collection_lock(
    store: SearchStore, collection: str, namespace: str | None = None
) -> asyncio.Lock | None:
    """``store.lock_for(collection)``, acquired; the caller releases it.

    With a *namespace*, the lock is taken only for a collection that namespace may write: ``None`` for one another
    namespace owns (the caller would hold it for up to ``INGEST_LOCK_TIMEOUT_S`` and make the owner's own writes
    answer ``store_busy``). Without one there is no ownership check, and a lock is always returned.

    Only the call without a namespace skips name validation (unlike ``SearchStore.locked_collection``): a configured
    folder's invalid name stays deletable.

    Raises ``ServiceError(STORE_BUSY)`` if the lock is not free within ``INGEST_LOCK_TIMEOUT_S``.
    """
    if namespace is not None:
        try:
            await store.assert_collection_access(collection, namespace)
        except CollectionOwnershipError:
            return None

    lock = store.lock_for(collection)
    try:
        await asyncio.wait_for(lock.acquire(), timeout=_constants.INGEST_LOCK_TIMEOUT_S)
    except TimeoutError as exc:
        raise ServiceError(ServiceErrorKind.STORE_BUSY) from exc
    return lock
