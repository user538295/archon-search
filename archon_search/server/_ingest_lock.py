"""Pre-acquire per-collection ingest lock for REST handlers.

Shared lock-acquisition logic of POST /ingest, POST /collections/,
POST /collections/{name}/reindex, POST /collections/{name}/reindex-metadata and
POST /graph/{collection}/rebuild-communities (the last three through ``_collection_job.create_collection_job``,
which creates their job and its meta pointer under the lock).
On timeout it builds a 503 with a ``Retry-After`` header and the body
``{"detail": "collection is busy with another write; retry after Retry-After seconds", "code": "store_busy"}``
(:data:`STORE_BUSY_DETAIL`: the lock holder may be any write — an ingest, a DELETE, a job's creation, a reindex —
so the detail names none of them):
every caller but POST /collections/ returns that response unchanged, while
POST /collections/ rolls back its config entry and folder name record (it has written no stub meta row yet: it takes
the lock first) and answers with its own
body ``{"detail": "store busy; retry in N seconds"}`` (N = the same ``Retry-After`` value).
:func:`store_busy_503` also builds DELETE /collections/{name}'s 503 refusal while a job — or a write that creates no job,
registered in ``SearchStore.collection_writer`` — may still be writing to the collection; the texts of that refusal are in
``services/collection_registry_service.py``.
"""
from __future__ import annotations

import asyncio
import math

from fastapi.responses import JSONResponse

import archon_search.constants as _constants
from archon_search.services.service_error import STORE_BUSY_CODE
from archon_search.store import CollectionOwnershipError

#: ``detail`` of the lock-timeout 503 of every :func:`acquire_collection_lock_or_503` caller, and of
#: DELETE /collections/{name}, which answers it through :func:`store_busy_503`. Names no operation
#: because the write holding the lock is unknown and need not be a reindex.
STORE_BUSY_DETAIL = "collection is busy with another write; retry after Retry-After seconds"
#: OpenAPI description of the 503 :func:`acquire_collection_lock_or_503` answers when the lock wait times out.
STORE_BUSY_503_DESCRIPTION = "Store busy (code store_busy): the collection lock was not acquired in time"
def store_busy_503(detail: str) -> JSONResponse:
    """Build the 503 ``store_busy`` response refusing a write because the collection is busy.

    ``Retry-After`` is a polling hint equal to the lock-wait bound ``INGEST_LOCK_TIMEOUT_S`` (read live,
    so a patched value applies), not an estimate of how long the blocking write still runs.
    """
    return JSONResponse(
        {"detail": detail, "code": STORE_BUSY_CODE},
        status_code=503,
        headers={"Retry-After": str(math.ceil(_constants.INGEST_LOCK_TIMEOUT_S))},
    )


async def acquire_collection_lock_or_503(
    store,
    collection_name: str,
    namespace: str | None = None,
):
    """Pre-acquire the per-collection ingest lock.

    With a *namespace*, the lock is taken only for a collection that namespace may write: a collection another
    namespace owns gets no lock (the caller would hold it for up to ``INGEST_LOCK_TIMEOUT_S`` and make the owner's
    own writes answer ``store_busy``). The caller then proceeds as if the store were unavailable, and its job
    is refused by the pipeline's own ownership check with the fixed ``COLLECTION_UNAVAILABLE_DETAIL``.

    Returns:
        The acquired asyncio.Lock on success.
        A 503 JSONResponse on acquisition timeout.
        None when store is unavailable, or *namespace* may not write the collection (handler proceeds best-effort).
    """
    if store is None:
        return None

    if namespace is not None:
        try:
            await store.assert_collection_access(collection_name, namespace)
        except CollectionOwnershipError:
            return None

    lock = store.lock_for(collection_name)
    try:
        await asyncio.wait_for(lock.acquire(), timeout=_constants.INGEST_LOCK_TIMEOUT_S)
    except TimeoutError:
        return store_busy_503(STORE_BUSY_DETAIL)
    return lock
