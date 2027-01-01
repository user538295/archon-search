"""Pre-acquire per-collection ingest lock for REST handlers.

REST wrapper of ``services/collection_lock.py`` for POST /ingest,
POST /collections/{name}/reindex, POST /collections/{name}/reindex-metadata and
POST /graph/{collection}/rebuild-communities (the last three through ``_collection_job.create_collection_job``,
which creates their job and its meta pointer under the lock).
On timeout it builds a 503 with a ``Retry-After`` header and the body
``{"detail": "collection is busy with another write; retry after Retry-After seconds", "code": "store_busy"}``
(:data:`STORE_BUSY_DETAIL`: the lock holder may be any write — an ingest, a DELETE, a job's creation, a reindex —
so the detail names none of them), which every caller returns unchanged.
POST /collections/ takes the lock in ``CollectionRegistryService`` and answers the same body through
:func:`store_busy_503`.
:func:`store_busy_503` also builds DELETE /collections/{name}'s 503 refusal while a job — or a write that creates no job,
registered in ``SearchStore.collection_writer`` — may still be writing to the collection; the texts of that refusal are in
``services/collection_registry_service.py``.
"""
from __future__ import annotations

import math

from fastapi.responses import JSONResponse

import archon_search.constants as _constants
from archon_search.services.collection_lock import acquire_collection_lock
from archon_search.services.service_error import STORE_BUSY_CODE, ServiceError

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
    """:func:`~archon_search.services.collection_lock.acquire_collection_lock` with REST's answer to a busy lock.

    Returns:
        The acquired asyncio.Lock on success.
        A 503 JSONResponse on acquisition timeout.
        None when store is unavailable, or *namespace* may not write the collection (handler proceeds best-effort; its
        job is then refused by the pipeline's own ownership check with the fixed ``COLLECTION_UNAVAILABLE_DETAIL``).
    """
    if store is None:
        return None

    try:
        return await acquire_collection_lock(store, collection_name, namespace)
    except ServiceError:
        return store_busy_503(STORE_BUSY_DETAIL)
