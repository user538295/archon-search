"""GET/POST/DELETE /collections/* endpoints — collection management."""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import assert_never

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.datastructures import State

from archon_search.collection_meta import (
    DESCRIPTION_SOURCE_MANUAL,
    CollectionMeta,
)
from archon_search.config import SearchConfig
from archon_search.constants import (
    DESCRIBE_MANUAL_DETAIL,
    DESCRIBE_NOT_CONFIGURED_DETAIL,
    EXPIRING_MAX_WITHIN_HOURS,
    EXPIRING_MIN_WITHIN_HOURS,
)
from archon_search.description_change import (
    DescriptionChangeStatus,
    apply_description_change,
)
from archon_search.description_lifecycle import DescriptionLifecycle, GenerationResult
from archon_search.description_writer import ClearChange, ManualSetChange
from archon_search.jobs.model import job_to_dict
from archon_search.jobs.store import JobStore
from archon_search.server._ingest_admission import (
    INGEST_BUSY_503_DESCRIPTION,
    ingest_busy_503,
)
from archon_search.server._ingest_lock import (
    SERVICE_NOT_READY_DETAIL,
    STORE_BUSY_503_DESCRIPTION,
    STORE_BUSY_DETAIL,
    store_busy_503,
)
from archon_search.server._ingested_by import parse_ingested_by_header
from archon_search.server.authz import (
    ADMIN_ONLY_RESPONSES,
    caller_identity,
    require_admin_dependency,
)
from archon_search.server.routes_jobs import (
    _REINDEX_COLLECTION_LOG_CONTEXT,
    REINDEX_FAILED_DETAIL,
    _reindex_task,
)
from archon_search.server.schemas import (
    CollectionDetail,
    CollectionSummary,
    DeleteResponse,
    DocumentDeleteResponse,
    DocumentListResponse,
    ErrorDetail,
    ExpiringDocumentsResponse,
    JobResponse,
    MigrateInPlaceResponse,
    MigrateRequest,
    MigrationPendingResponse,
    MigrationSpecSchema,
    PatchCollectionBody,
    SetDescriptionBody,
    add_collection_422_response,
    documents_422_response,
    expiring_422_response,
    render_collection_detail,
    render_collection_summary,
    render_documents_expiring_outcome,
    render_documents_list_outcome,
)
from archon_search.services.collection_job import (
    create_collection_job,
    refuse_active_job_or_fail_legacy,
)
from archon_search.services.collection_registry_service import (
    CollectionAddCommand,
    CollectionDeleteCommand,
)
from archon_search.services.collections_service import (
    CollectionUpdateCommand,
    lookup_visible,
)
from archon_search.services.container import (
    build_collection_registry_service_from_state,
    build_collections_service_from_state,
    build_documents_service_from_state,
)
from archon_search.services.documents_service import (
    DocumentsDeleteCommand,
    DocumentsExpiringCommand,
    DocumentsListCommand,
)
from archon_search.services.job_status import persist_job_status
from archon_search.services.service_error import (
    COLLECTION_DROP_FAILED_CODE,
    DOCUMENT_NOT_FOUND_DETAIL,
    REST_INTERNAL_ERROR_DETAIL,
    ServiceError,
    ServiceErrorKind,
    collection_not_found_detail,
)
from archon_search.store import (
    ReindexResult,
    SearchStore,
    StoreBusyError,
    is_valid_collection_name,
)
from archon_search.sync import configured_collection_paths
from archon_search.types import (
    DescriptionJob,
    JobStatus,
    MetadataReindexJob,
    MigrationJob,
    MigrationKind,
    MigrationSpec,
    ReindexJob,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/collections")

# Job ``error`` text for background-task failures: the caught exception's message
# may embed internals (LanceDB paths), so it goes to the server log only.
MIGRATION_FAILED_DETAIL = "migration failed; see the server log for details"
METADATA_REINDEX_FAILED_DETAIL = "metadata reindex failed; see the server log for details"


class NoPendingRewriteMigrationError(RuntimeError):
    """No pending REWRITE migration for a resumed MigrationJob (codebase-built, safe to surface)."""


# ---------------------------------------------------------------------------
# Request / response helpers
# ---------------------------------------------------------------------------


class AddCollectionRequest(BaseModel):
    path: str
    embedding_model: str | None = None


class ReindexMetadataRequest(BaseModel):
    dry_run: bool = False
    normalize_timestamps: bool = True


# ---------------------------------------------------------------------------
# Collection registry helpers
# ---------------------------------------------------------------------------


async def _visible_meta_or_404(
    search_store: SearchStore, name: str, ns: str, path_to_name: dict[str, str]
) -> CollectionMeta | None:
    """*name*'s meta row in namespace *ns*, or ``None`` for a config-only collection; 404 when *ns* cannot see *name*.

    Visibility is the list's rule (:func:`lookup_visible`).
    """
    visible, meta = await lookup_visible(search_store, name, ns, configured=name in path_to_name)
    if not visible:
        raise _collection_not_found(name)
    return meta


def _error_response(error: ServiceError) -> JSONResponse:
    """The one error table of the collection routes: a :class:`ServiceError` kind to its REST body and status.

    The service has already logged the failure with its exception; the wire body carries only the error's fixed,
    sanitized detail.  The collections and documents services raise ``METADATA_STORE_ERROR`` (``503``), the documents
    service and the collections update also ``VALIDATION`` (``422``) and ``STORE_BUSY`` (``503`` with ``Retry-After``);
    ``REINDEX_IN_PROGRESS``
    (``409``) is the collections service's conflict with a running reindex.  The collection registry service raises
    ``ADMIN_REQUIRED`` (``403``), ``COLLECTION_CONFLICT`` (``409``), ``COLLECTION_IN_USE`` (``503`` with
    ``Retry-After``) and ``CONFIG_PERSIST_FAILED`` and ``COLLECTION_DROP_FAILED`` (``500`` with their code); its
    ``add`` also ``INGEST_BUSY`` (``503`` ``ingest_busy``), ``PATH_UNSAFE`` (``400``) and ``ADD_FAILED`` (``500``).
    The job creation of a reindex and a metadata reindex (``create_collection_job``) raises ``STORE_BUSY``,
    ``COLLECTION_CONFLICT`` (``409``) and ``JOB_STORE_WRITE_FAILED`` (``500``).
    Every other kind is an unreachable row that keeps the table exhaustive.
    """
    kind = error.kind
    match kind:
        case ServiceErrorKind.METADATA_STORE_ERROR:
            return JSONResponse({"detail": error.detail, "code": error.code}, status_code=503)
        case ServiceErrorKind.VALIDATION:
            return JSONResponse({"detail": error.detail}, status_code=422)
        case ServiceErrorKind.STORE_BUSY:
            return store_busy_503(error.detail)
        case ServiceErrorKind.REINDEX_IN_PROGRESS | ServiceErrorKind.COLLECTION_CONFLICT:
            return JSONResponse({"detail": error.detail}, status_code=409)
        case ServiceErrorKind.ADMIN_REQUIRED:
            return JSONResponse({"detail": error.detail}, status_code=403)
        case ServiceErrorKind.COLLECTION_IN_USE:
            return store_busy_503(error.detail)
        case ServiceErrorKind.CONFIG_PERSIST_FAILED | ServiceErrorKind.COLLECTION_DROP_FAILED:
            return JSONResponse({"detail": error.detail, "code": error.code}, status_code=500)
        case ServiceErrorKind.INGEST_BUSY:
            return ingest_busy_503()
        case ServiceErrorKind.PATH_UNSAFE:
            return JSONResponse({"detail": error.detail}, status_code=400)
        case ServiceErrorKind.ADD_FAILED | ServiceErrorKind.JOB_STORE_WRITE_FAILED:
            return JSONResponse({"detail": error.detail}, status_code=500)
        case (
            ServiceErrorKind.INVALID_GRAPH_MODE
            | ServiceErrorKind.GRAPH_DISABLED
            | ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE
            | ServiceErrorKind.INVALID_SCOPE_FILTER
            | ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT
            | ServiceErrorKind.NOT_FOUND
            | ServiceErrorKind.EMBEDDER_NOT_READY
            | ServiceErrorKind.TIMEOUT
            | ServiceErrorKind.HYDE_FAILED
            | ServiceErrorKind.INTERNAL
            | ServiceErrorKind.EXPLAIN_FAILED
            | ServiceErrorKind.EXPLAIN_STAGE_FAILED
            | ServiceErrorKind.EMBEDDER_LOAD_FAILED
            | ServiceErrorKind.ROUTING_UNAVAILABLE
            | ServiceErrorKind.GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED
            | ServiceErrorKind.NO_COLLECTIONS_AVAILABLE
            | ServiceErrorKind.ROUTING_TIMED_OUT
            | ServiceErrorKind.ROUTE_FAILED
            | ServiceErrorKind.JOB_NOT_FOUND
            | ServiceErrorKind.JOB_NOT_RESUMABLE
            | ServiceErrorKind.JOB_NOT_FAILED
            | ServiceErrorKind.JOB_SOURCE_NOT_FOUND
            | ServiceErrorKind.JOB_NOT_CANCELLABLE
            | ServiceErrorKind.KEY_FORBIDDEN
            | ServiceErrorKind.KEY_NOT_FOUND
            | ServiceErrorKind.KEY_CONFLICT
            | ServiceErrorKind.KEY_STORE_UNREADABLE
            | ServiceErrorKind.KEY_OPERATION_FAILED
            | ServiceErrorKind.INVALID_PARAMETER
            | ServiceErrorKind.FILE_TOO_LARGE
            | ServiceErrorKind.COLLECTION_UNAVAILABLE
            | ServiceErrorKind.PATH_NOT_FOUND
        ):
            return JSONResponse({"detail": error.detail}, status_code=500)
    assert_never(kind)


def _write_error_response(error: ServiceError) -> JSONResponse:
    """:func:`_error_response` for a write under the collection lock: the lock-timeout body of every REST write names
    ``Retry-After``, while the service's text is for any interface."""
    if error.kind is ServiceErrorKind.STORE_BUSY:
        return store_busy_503(STORE_BUSY_DETAIL)
    return _error_response(error)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "/",
    response_model=list[CollectionSummary],
    responses={
        401: {"model": ErrorDetail},
        503: {
            "model": ErrorDetail,
            "description": "The collection metadata could not be read; no partial list is answered",
        },
    },
)
async def list_collections(request: Request) -> list[CollectionSummary] | JSONResponse:
    """Every collection the caller sees, sorted by name: stored ones and, in the default namespace, configured folders."""
    service = build_collections_service_from_state(request.app.state)
    try:
        outcome = await service.list(caller_identity(request))
    except ServiceError as error:
        return _error_response(error)
    return [render_collection_summary(record) for record in outcome.items]


_ERROR_401 = {401: {"model": ErrorDetail}}
_ERROR_401_404 = {401: {"model": ErrorDetail}, 404: {"model": ErrorDetail}}
_ERROR_401_409 = {401: {"model": ErrorDetail}, 409: {"model": ErrorDetail}}
_ERROR_400_401_409 = {
    400: {"model": ErrorDetail, "description": "Ingest path failed safety validation"},
    401: {"model": ErrorDetail},
    409: {"model": ErrorDetail},
}
_ERROR_400_401_409_503 = {
    400: {"model": ErrorDetail, "description": "Ingest path failed safety validation"},
    401: {"model": ErrorDetail},
    409: {"model": ErrorDetail},
    503: {"model": ErrorDetail, "description": "Store busy — another write holds the collection"},
}
_CONFIG_PERSIST_500_DESCRIPTION = "Config file could not be saved (code config_persist_failed); change rolled back"
_ERROR_500_REMOVE_COLLECTION = {
    500: {
        "model": ErrorDetail,
        "description": (
            f"{_CONFIG_PERSIST_500_DESCRIPTION}; or the graph data removal, table drop or meta-row delete failed "
            f"(code {COLLECTION_DROP_FAILED_CODE}); a failed graph data removal or table drop rolls the config "
            "change back"
        ),
    },
}
_ERROR_500_ADD_COLLECTION = {
    500: {
        "model": ErrorDetail,
        "description": (
            f"{_CONFIG_PERSIST_500_DESCRIPTION}; or reading the stored collection names, the collection meta write, "
            f'the job creation or the start of the ingest task failed (body {{"detail": "{REST_INTERNAL_ERROR_DETAIL}"}})'
        ),
    },
}
_ERROR_503_ADD_COLLECTION = {
    503: {
        "model": ErrorDetail,
        "description": (
            f"{STORE_BUSY_503_DESCRIPTION}; or {INGEST_BUSY_503_DESCRIPTION}. Both answer with a Retry-After header"
        ),
    },
}


@router.post(
    "/",
    status_code=202,
    response_model=JobResponse,
    responses={
        **_ERROR_400_401_409_503,
        **_ERROR_503_ADD_COLLECTION,
        422: add_collection_422_response(),
        **_ERROR_500_ADD_COLLECTION,
        **ADMIN_ONLY_RESPONSES,
    },
    dependencies=[Depends(require_admin_dependency)],
)
async def add_collection(
    body: AddCollectionRequest,
    request: Request,
    x_ingested_by: str | None = Header(default=None, alias="X-Ingested-By"),
) -> JobResponse | JSONResponse:
    """Add a new collection: persist config + enqueue ingest. Returns 202 + IngestJob.

    The collection takes the folder's name, or a longer one when another configured folder holds it; no other folder
    changes its name.

    Admin key required: it appends the path to the shared ``archon-search.toml`` collection list, which the
    startup sync and ``POST /sync`` process for every namespace.

    Refused ``503 ingest_busy`` while ``[ingest].max_concurrent_tasks`` ingest jobs are running, before any side effect.
    """
    service = build_collection_registry_service_from_state(request.app.state)
    command = CollectionAddCommand(
        path=body.path,
        embedding_model=body.embedding_model,
        ingested_by=parse_ingested_by_header(x_ingested_by),
    )
    try:
        job = await service.add(command, caller_identity(request))
    except ServiceError as error:
        return _write_error_response(error)
    return JobResponse(**job_to_dict(job))


@router.delete(
    "/{name}",
    response_model=DeleteResponse,
    responses={
        401: {"model": ErrorDetail},
        404: {"model": ErrorDetail},
        409: {"model": ErrorDetail},
        **ADMIN_ONLY_RESPONSES,
        503: {
            "model": ErrorDetail,
            "description": (
                f"{STORE_BUSY_503_DESCRIPTION}, "
                "or a job may still be writing to the collection (an ingest, reindex, import, migration, "
                "community rebuild, or a metadata reindex that is not a dry run), "
                "or a write that creates no job is (an MCP ingest_file / ingest_directory, a collection sync: startup, "
                "POST /sync or filesystem watcher); "
                "or the collection metadata could not be read (code metadata_store_error, no Retry-After)"
            ),
        },
        **_ERROR_500_REMOVE_COLLECTION,
    },
)
async def remove_collection(name: str, request: Request) -> DeleteResponse | JSONResponse:
    """Remove a collection: its entry in the config lists, its graph data, its LanceDB table and its metadata. Files
    on disk stay.

    Deleting a folder of the config's collection list needs an admin key (``403``); a pinned-only folder is refused
    for every key (``409``). A collection the caller does not see is ``404``, before either rule.

    Once the collection is dropped, its base ingest jobs that are `FAILED` or `PENDING` — in every namespace, as the
    table is shared by name — become `CANCELLED`, so no maintenance retry (re-)creates it (best-effort: a failed write
    is logged and the delete still succeeds).
    """
    service = build_collection_registry_service_from_state(request.app.state)
    try:
        outcome = await service.delete(CollectionDeleteCommand(name), caller_identity(request))
    except ServiceError as error:
        return _write_error_response(error)
    if outcome is None:
        raise _collection_not_found(name)
    return DeleteResponse(name=outcome.name, deleted=outcome.deleted)


@router.get(
    "/{name}",
    response_model=CollectionDetail,
    responses={
        **_ERROR_401_404,
        503: {"model": ErrorDetail, "description": "The collection metadata could not be read"},
    },
)
async def get_collection_info(name: str, request: Request) -> CollectionDetail | JSONResponse:
    """Return CollectionDetail for a single collection. 404 if not found, 503 if the metadata cannot be read."""
    service = build_collections_service_from_state(request.app.state)
    try:
        record = await service.detail(caller_identity(request), name)
    except ServiceError as error:
        return _error_response(error)
    if record is None:
        raise _collection_not_found(name)
    return render_collection_detail(record)


@router.get(
    "/{name}/documents",
    response_model=DocumentListResponse,
    responses={
        **_ERROR_401_404,
        422: documents_422_response(),
        503: {"model": ErrorDetail, "description": "The collection metadata or its chunks could not be read"},
    },
)
async def list_collection_documents(
    name: str,
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None),
) -> DocumentListResponse | JSONResponse:
    """List the documents of a collection, ordered by stored file path (document ID as tie-break).

    - ``limit``: 1–200, default 50.
    - ``cursor``: the opaque ``next_cursor`` of the previous response. It is a position, so a marker whose document was
      deleted resumes after it; anything that is not a marker is 422.
    - A configured folder never synced is an empty page in the default namespace.
    - Returns 404 when the caller cannot see the collection, 503 if it cannot be read.
    """
    service = build_documents_service_from_state(request.app.state)
    try:
        outcome = await service.list(
            DocumentsListCommand(collection=name, limit=limit, cursor=cursor), caller_identity(request)
        )
    except ServiceError as error:
        return _error_response(error)
    if outcome is None:
        raise _collection_not_found(name)
    return render_documents_list_outcome(outcome)


@router.delete(
    "/{name}/documents/{doc_id}",
    response_model=DocumentDeleteResponse,
    responses={
        **_ERROR_401_404,
        503: {"model": ErrorDetail, "description": "The collection is busy, or its metadata or chunks could not be read"},
    },
)
async def delete_collection_document(name: str, doc_id: str, request: Request) -> DocumentDeleteResponse | JSONResponse:
    """Remove one document from a collection's search index; ``deleted`` counts the removed chunks.

    - Only the index changes: the file stays on disk, and a later sync or reindex can add the document again.
    - ``doc_id`` comes from the document list.
    - Returns 404 for a collection the caller cannot see and for an unknown document (an already deleted or malformed
      ID included), 503 if the collection is busy or cannot be read.
    """
    service = build_documents_service_from_state(request.app.state)
    try:
        outcome = await service.delete(DocumentsDeleteCommand(collection=name, doc_id=doc_id), caller_identity(request))
    except ServiceError as error:
        return _error_response(error)
    if outcome is None:
        raise _collection_not_found(name)
    if not outcome.deleted:
        raise HTTPException(status_code=404, detail=DOCUMENT_NOT_FOUND_DETAIL)
    return DocumentDeleteResponse(deleted=outcome.deleted)


@router.get(
    "/{name}/expiring",
    response_model=ExpiringDocumentsResponse,
    responses={
        **_ERROR_401_404,
        422: expiring_422_response(),
        503: {"model": ErrorDetail, "description": "The collection metadata or its chunks could not be read"},
    },
)
async def list_expiring_documents(
    name: str,
    request: Request,
    within_hours: int | None = Query(
        default=None,
        ge=EXPIRING_MIN_WITHIN_HOURS,
        le=EXPIRING_MAX_WITHIN_HOURS,
        description="absent: the cursor's window, else 24",
    ),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None),
) -> ExpiringDocumentsResponse | JSONResponse:
    """List the files of a collection that are overdue or expire within the window, soonest first.

    - One row per file, counted over the chunks the caller may see; files without an expiry date never appear.
    - ``within_hours``: 1–8760; absent, the cursor's window, else 24.
    - ``limit``: 1–200, default 50.
    - ``cursor``: the opaque ``next_cursor`` of the previous response. It keeps that page's window; naming a
      different ``within_hours``, or passing anything that is not such a marker, is 422.
    - A configured folder never synced is an empty page in the default namespace.
    - Returns 404 when the caller cannot see the collection, 503 if it cannot be read.
    """
    service = build_documents_service_from_state(request.app.state)
    try:
        outcome = await service.list_expiring(
            DocumentsExpiringCommand(collection=name, within_hours=within_hours, limit=limit, cursor=cursor),
            caller_identity(request),
        )
    except ServiceError as error:
        return _error_response(error)
    if outcome is None:
        raise _collection_not_found(name)
    return render_documents_expiring_outcome(outcome)


_ERROR_401_404_409_422_503 = {
    401: {"model": ErrorDetail},
    404: {"model": ErrorDetail},
    409: {"model": ErrorDetail},
    422: {"model": ErrorDetail},
    503: {
        "model": ErrorDetail,
        "description": (
            f"{STORE_BUSY_503_DESCRIPTION}, or the model would switch at once while the collection is being written; "
            "or the collection metadata could not be read"
        ),
    },
}


@router.patch("/{name}", response_model=CollectionDetail, responses=_ERROR_401_404_409_422_503)
async def patch_collection(name: str, body: PatchCollectionBody, request: Request) -> CollectionDetail | JSONResponse:
    """Update a collection's embedding model and/or default TTL, on every collection the caller can see.

    A model change on stored chunks is pending until a reindex. 422 for a refused value or model change, 409 while a
    reindex runs, 503 ``store_busy`` when the collection is being written, 503 if its metadata cannot be read.
    """
    command = CollectionUpdateCommand(collection=name, **body.model_dump(exclude_unset=True))
    service = build_collections_service_from_state(request.app.state)
    try:
        record = await service.update(command, caller_identity(request))
    except ServiceError as error:
        return _write_error_response(error)
    if record is None:
        raise _collection_not_found(name)
    return render_collection_detail(record)


_ERROR_DESCRIPTION_CHANGE = {
    **_ERROR_401,
    404: {
        "model": ErrorDetail,
        "description": "The caller's namespace has no such collection (a foreign one reads the same)",
    },
    503: {
        "model": ErrorDetail,
        "description": (
            f'{STORE_BUSY_503_DESCRIPTION}; or no search store yet (body {{"detail": "{SERVICE_NOT_READY_DETAIL}"}})'
        ),
    },
}


def _collection_not_found(name: str) -> HTTPException:
    return HTTPException(status_code=404, detail=collection_not_found_detail(name))


async def _apply_description_change(
    request: Request, name: str, change: ManualSetChange | ClearChange
) -> CollectionDetail | JSONResponse:
    """Set or clear *name*'s description for the caller's namespace and answer the updated ``CollectionDetail`` (C6).

    The ownership rule, the shared writer call and its outcomes live in ``apply_description_change``, shared with the
    MCP tools: a collection of another namespace or an unknown one is 404 (a configured collection that has no meta row
    yet is 404 too, unlike on GET: there is no row to write), a lock not free in time is 503 ``store_busy``, and no admin
    key or config-path entry is needed. This route holds no lock while it calls it.
    """
    search_store = getattr(request.app.state, "search_store", None)
    if search_store is None:
        return JSONResponse({"detail": SERVICE_NOT_READY_DETAIL}, status_code=503)
    ns: str = request.state.namespace
    changed = await apply_description_change(search_store, request.app.state.description_writer, name, ns, change)
    if changed.status is DescriptionChangeStatus.STORE_BUSY:
        return store_busy_503(STORE_BUSY_DETAIL)
    if changed.meta is None:
        raise _collection_not_found(name)
    service = build_collections_service_from_state(request.app.state)
    # The response says what the write stored: a generation that began earlier is refused at its own write, so it must
    # not make the cleared (or manual) collection read ``pending``.
    return render_collection_detail(await service.detail_of(name, changed.meta, lifecycle_overlay=False))


@router.put("/{name}/description", response_model=CollectionDetail, responses=_ERROR_DESCRIPTION_CHANGE)
async def set_collection_description(
    name: str, body: SetDescriptionBody, request: Request
) -> CollectionDetail | JSONResponse:
    """Set a manual description (source ``manual``, status ``ok``) and refresh its routing vector.

    One line of plain text within ``MAX_DESCRIPTION_CHARS``, else 422 (never trimmed). Generation never overwrites it.
    Open to the key whose namespace owns the collection, admin or not (S26, S27).
    """
    return await _apply_description_change(request, name, ManualSetChange(text=body.description))


@router.delete("/{name}/description", response_model=CollectionDetail, responses=_ERROR_DESCRIPTION_CHANGE)
async def clear_collection_description(name: str, request: Request) -> CollectionDetail | JSONResponse:
    """Clear the description: text, source, status, last-described, baseline and routing vector are reset.

    Nothing is generated: the next qualifying trigger (an ingest that changes the collection enough, a describe) does
    that (S28). Open to the key whose namespace owns the collection, admin or not.
    """
    return await _apply_description_change(request, name, ClearChange())


#: ``error`` of a describe job that the shutdown ended (S85): the run was refused or its wait was cancelled; the
#: generation itself is cancelled by the lifecycle's own drain, which runs after the other background tasks.
DESCRIBE_SHUTTING_DOWN_DETAIL = "the server is shutting down"
_DESCRIBE_TASK_LOG_CONTEXT = "_describe_task"

_ERROR_DESCRIBE = {
    **_ERROR_401_404,
    409: {
        "model": ErrorDetail,
        "description": (
            f'The collection has a manual description (body {{"detail": "{DESCRIBE_MANUAL_DETAIL}"}}), or descriptions '
            f'are not configured (body {{"detail": "{DESCRIBE_NOT_CONFIGURED_DETAIL}"}}); told apart by ``detail``. '
            "No job is created."
        ),
    },
    500: {"model": ErrorDetail, "description": f'Creating the job failed (body {{"detail": "{REST_INTERNAL_ERROR_DETAIL}"}})'},
    503: {"model": ErrorDetail, "description": f'No search store yet (body {{"detail": "{SERVICE_NOT_READY_DETAIL}"}})'},
}


def _fail_describe_for_shutdown(job_store: JobStore, job_id: str) -> None:
    """End a describe job that is still ``RUNNING`` ``FAILED`` with the shutting-down text; any other state is left as it is."""
    job = job_store.get(job_id)
    if job is not None and job.status is JobStatus.RUNNING:
        persist_job_status(
            job_store, job_id, JobStatus.FAILED, context=_DESCRIBE_TASK_LOG_CONTEXT, error=DESCRIBE_SHUTTING_DOWN_DETAIL
        )


def _fail_cancelled_describe(task: asyncio.Task[None], job_store: JobStore, job_id: str) -> None:
    if task.cancelled():
        _fail_describe_for_shutdown(job_store, job_id)


def _spawn_describe_task(app_state: State, job: DescriptionJob, job_store: JobStore, lifecycle: DescriptionLifecycle) -> None:
    """Run ``_describe_task`` as a task kept in ``app_state._background_tasks``, which the lifespan cancels at shutdown.

    A task cancelled before its first step never runs its handler, so a done-callback ends such a job (a no-op for any
    other end, which wrote its own terminal state).
    """
    task = asyncio.create_task(_describe_task(job, job_store, lifecycle))
    app_state._background_tasks.add(task)
    task.add_done_callback(app_state._background_tasks.discard)
    task.add_done_callback(lambda finished: _fail_cancelled_describe(finished, job_store, job.job_id))



async def _describe_task(job: DescriptionJob, job_store: JobStore, lifecycle: DescriptionLifecycle) -> None:
    """Drive a RUNNING ``DescriptionJob`` to its end through the lifecycle's forced entry (C10).

    ``DONE`` with ``{outcome, description_status}`` whenever the run settled (a failed generation is an outcome, not a
    broken job). ``FAILED`` only when the job itself broke: an unexpected error, or the server shutting down, either as
    the cancellation of this task or as the lifecycle refusing or cancelling the run. The description job is not
    cancellable by its owner, so no ``CANCELLED`` state exists here. Terminal writes are best-effort
    (``persist_job_status``) and touch the job file only, never the closed store.
    """
    try:
        settled = await lifecycle.generate_now(job.collection, job.namespace)
    except asyncio.CancelledError:
        _fail_describe_for_shutdown(job_store, job.job_id)
        raise
    except Exception as failure:  # noqa: BLE001 — an exception escaping here would leave the job RUNNING forever
        # The type only: a raw message may echo document text (S76).
        logger.error("%s: job %s failed (%s)", _DESCRIBE_TASK_LOG_CONTEXT, job.job_id, type(failure).__name__)
        persist_job_status(
            job_store, job.job_id, JobStatus.FAILED, context=_DESCRIBE_TASK_LOG_CONTEXT, error=REST_INTERNAL_ERROR_DETAIL
        )
        return
    if settled.result is GenerationResult.SHUTTING_DOWN:
        _fail_describe_for_shutdown(job_store, job.job_id)
        return
    persist_job_status(
        job_store,
        job.job_id,
        JobStatus.DONE,
        context=_DESCRIBE_TASK_LOG_CONTEXT,
        result={"outcome": settled.result.value, "description_status": settled.description_status},
    )


@router.post("/{name}/describe", status_code=202, response_model=JobResponse, responses=_ERROR_DESCRIBE)
async def describe_collection(name: str, request: Request) -> JobResponse | JSONResponse:
    """Force a fresh description of a collection as a job (S29, S58): 202 with a RUNNING ``description`` job.

    A generated, failed or empty description is regenerated whatever the 20% rule says; the job is polled through
    ``GET /jobs/{id}`` and ends ``DONE`` with ``{outcome, description_status}``. Open to the key whose namespace owns the
    collection, admin or not: a collection of another namespace or an unknown one is the same 404. 409 (told apart by
    ``detail``, no job created) for a manual description and for descriptions not configured. A configured provider that
    is down is not a 409: the job settles ``failed``. Holds no collection lock, and the job never blocks a collection
    delete (the run then finds the collection gone and settles ``superseded``).
    """
    search_store = getattr(request.app.state, "search_store", None)
    if search_store is None:
        return JSONResponse({"detail": SERVICE_NOT_READY_DETAIL}, status_code=503)
    ns: str = request.state.namespace
    if not is_valid_collection_name(name):
        raise _collection_not_found(name)
    meta = await search_store.get_collection_meta(name, namespace=ns)
    if meta is None:
        raise _collection_not_found(name)
    lifecycle: DescriptionLifecycle | None = getattr(request.app.state, "description_lifecycle", None)
    if lifecycle is None:
        return JSONResponse({"detail": DESCRIBE_NOT_CONFIGURED_DETAIL}, status_code=409)
    if meta.description_source == DESCRIPTION_SOURCE_MANUAL:
        return JSONResponse({"detail": DESCRIBE_MANUAL_DETAIL}, status_code=409)
    job_store: JobStore = request.app.state.job_store
    try:
        job = job_store.create_description(name, namespace=ns)
    except Exception:
        logger.exception("describe_collection: could not create the description job for collection %s", name)
        return JSONResponse({"detail": REST_INTERNAL_ERROR_DETAIL}, status_code=500)
    _spawn_describe_task(request.app.state, job, job_store, lifecycle)
    return JobResponse(**job_to_dict(job))


_ERROR_REINDEX = {
    **_ERROR_401_404,
    409: {"model": ErrorDetail, "description": "A reindex of this collection is already in progress"},
    500: {
        "model": ErrorDetail,
        "description": (
            "Creating the reindex job or recording it on the collection meta failed "
            f'(body {{"detail": "{REST_INTERNAL_ERROR_DETAIL}"}})'
        ),
    },
    503: {
        "model": ErrorDetail,
        "description": (
            "Service not ready — the embedder cache, pipeline or search store is not initialised "
            f'(body {{"detail": "{SERVICE_NOT_READY_DETAIL}"}}). {STORE_BUSY_503_DESCRIPTION}'
        ),
    },
}


def _refuse_reindex_in_progress(job_store: JobStore, meta: CollectionMeta) -> None:
    """Refuse a reindex while ``meta.reindex_job_id`` names a PENDING/RUNNING job (a stale pointer — job missing or
    terminal — is overwritten by the new job's id)."""
    if meta.reindex_job_id is None:
        return
    existing_job = job_store.get(meta.reindex_job_id)
    if existing_job is not None and existing_job.status in {JobStatus.RUNNING, JobStatus.PENDING}:
        raise ServiceError(ServiceErrorKind.COLLECTION_CONFLICT, "reindex already in progress")


def _fail_unrecorded_reindex(job_store: JobStore, job: ReindexJob, name: str, error: Exception) -> None:
    """After the ``reindex_job_id`` write failed with *error*: log it and end *job* FAILED (best-effort, it never
    runs)."""
    logger.error("Failed to record the reindex job %s on collection %s", job.job_id, name, exc_info=error)
    persist_job_status(job_store, job.job_id, JobStatus.FAILED, context=_REINDEX_COLLECTION_LOG_CONTEXT, error=REINDEX_FAILED_DETAIL)


@router.post("/{name}/reindex", status_code=202, response_model=JobResponse, responses=_ERROR_REINDEX)
async def reindex_collection(name: str, request: Request) -> JobResponse | JSONResponse:
    """Start a reindex job for an existing collection. 404 if not found."""
    config: SearchConfig = request.app.state.config
    store: JobStore = request.app.state.job_store
    search_store = request.app.state.search_store
    ns: str = request.state.namespace

    # Readiness is checked first, before anything is read or written: no job, no meta pointer on a 503, and no 404
    # or 409 for a request that cannot run until the service is ready.
    embedder_cache = getattr(request.app.state, "embedder_cache", None)
    pipeline_obj = getattr(request.app.state, "pipeline", None)
    service_ready = embedder_cache is not None and pipeline_obj is not None and search_store is not None
    if not service_ready:
        return JSONResponse({"detail": SERVICE_NOT_READY_DETAIL}, status_code=503)

    # A collection is visible (and reindexable) if it has a meta row in this namespace — which a single-file
    # POST /ingest writes even without adding a config path (create_collection_job returns None without one: 404).
    try:
        job = await create_collection_job(
            search_store,
            name,
            ns,
            job_store=store,
            log_context=_REINDEX_COLLECTION_LOG_CONTEXT,
            refuse_duplicate=lambda meta: _refuse_reindex_in_progress(store, meta),
            create_job=lambda meta: store.create_reindex(
                name, namespace=ns, target_embedding_model=meta.pending_embedding_model
            ),
            pointer_field="reindex_job_id",
            on_pointer_write_failure=lambda job, error: _fail_unrecorded_reindex(store, job, name, error),
        )
    except ServiceError as error:
        return _write_error_response(error)
    if job is None:
        raise _collection_not_found(name)

    resolved = configured_collection_paths(config).get(name, "")
    task = asyncio.create_task(
        _reindex_task(
            job_id=job.job_id,
            store=search_store,
            job_store=store,
            embedder_cache=embedder_cache,
            pipeline=pipeline_obj,
            collection=name,
            namespace=ns,
            # None for a meta-only collection (single-file POST /ingest) with no
            # configured source directory — the task must not re-scan the CWD.
            collection_path=Path(resolved) if resolved else None,
            config=config,
        )
    )
    request.app.state._background_tasks.add(task)
    task.add_done_callback(request.app.state._background_tasks.discard)

    return JobResponse(**job_to_dict(job))


async def _migration_task(
    job: MigrationJob,
    job_store: JobStore,
    search_store: object,
    spec: MigrationSpec | None = None,
) -> None:
    """Coroutine that drives a single REWRITE MigrationJob to completion.

    The caller is responsible for ensuring the job is already in RUNNING state
    before invoking this coroutine.  Both the route handler and the scheduler
    dispatch function satisfy this contract:

    - **Route path**: ``migrate_collection`` creates the job directly as
      RUNNING (``create_migration(status=RUNNING)``), then passes it to
      ``asyncio.create_task``.
    - **Scheduler path**: ``JobScheduler._tick()`` calls
      ``store.transition({QUEUED}, RUNNING)`` before calling ``dispatch_fn``,
      which creates this task.

    Lifecycle (caller sets RUNNING → this task drives to terminal):
      1. Resolve spec from ``pending_migrations()`` when ``spec`` is ``None``
         (scheduler resume path).
      2. call ``apply_rewrite_migration`` with ``progress_cb``
      3. Transition to DONE with ``result.migrated_chunks`` on success.
      4. Transition to FAILED on any exception: the ``NoPendingRewriteMigrationError``
         message, else ``MIGRATION_FAILED_DETAIL``.

    When ``spec`` is ``None`` (scheduler resume path), the pending migrations
    list is fetched from the store and the first REWRITE spec is used.
    """
    job_id = job.job_id

    def _progress_cb(processed: int, total: int, phase: str) -> None:
        try:
            job_store.update_progress(job_id, processed, total, phase)
        except (KeyError, OSError):
            logger.warning("_migration_task: could not update progress for job %s", job_id)

    def _mark_failed(error: str) -> None:
        # Best-effort: any persist failure is logged with its traceback, never raised.
        persist_job_status(job_store, job_id, JobStatus.FAILED, context="_migration_task", error=error)

    try:
        if spec is None:
            pending = await search_store.pending_migrations(job.collection, job.namespace)  # type: ignore[attr-defined]
            rewrite_pending = [s for s in pending if s.kind == MigrationKind.REWRITE]
            if not rewrite_pending:
                raise NoPendingRewriteMigrationError(
                    f"MigrationJob {job_id}: no pending REWRITE migration found for "
                    f"collection {job.collection!r}"
                )
            spec = rewrite_pending[0]

        migrated = await search_store.apply_rewrite_migration(  # type: ignore[attr-defined]
            job.collection,
            job.namespace,
            spec,
            progress_cb=_progress_cb,
        )
        job_store.update(
            job_id,
            status=JobStatus.DONE,
            result={"migrated_chunks": migrated},
            migrations_applied=[spec.name],
        )
    except NoPendingRewriteMigrationError as exc:
        # Curated, expected outcome: no traceback.
        logger.warning("_migration_task: job %s failed: %s", job_id, exc)
        _mark_failed(str(exc))
    except Exception:
        logger.exception("_migration_task: job %s failed", job_id)
        _mark_failed(MIGRATION_FAILED_DETAIL)


def _migration_pending_response(
    name: str, meta: CollectionMeta | None, pending: list[MigrationSpec]
) -> MigrationPendingResponse:
    """The body of ``GET /migrations/pending`` and of a ``migrate`` dry run; ``schema_version`` 0 without a record."""
    return MigrationPendingResponse(
        collection=name,
        pending=[
            MigrationSpecSchema(
                name=spec.name,
                kind=spec.kind.value,
                description=spec.description,
                introduced_at=spec.introduced_at,
            )
            for spec in pending
        ],
        schema_version=0 if meta is None else meta.schema_version,
    )


@router.get("/{name}/migrations/pending", response_model=MigrationPendingResponse, responses=_ERROR_401_404)
async def get_migrations_pending(name: str, request: Request) -> MigrationPendingResponse:
    """Return the list of pending migrations for a collection.

    Returns 404 only when the caller cannot see the collection (the list's rule).
    Returns an empty ``pending`` list when the collection schema is current, and for a visible collection without a
    record (with ``schema_version`` 0).
    """
    config: SearchConfig = request.app.state.config
    search_store = request.app.state.search_store
    ns: str = request.state.namespace

    meta = await _visible_meta_or_404(search_store, name, ns, configured_collection_paths(config))
    pending = [] if meta is None else await search_store.pending_migrations(name, ns)
    return _migration_pending_response(name, meta, pending)


_MIGRATE_ERROR_RESPONSES = {
    401: {"model": ErrorDetail},
    404: {"model": ErrorDetail},
    409: {"model": ErrorDetail},
    422: {"model": ErrorDetail},
    500: {"model": ErrorDetail},
    503: {"model": ErrorDetail, "description": STORE_BUSY_503_DESCRIPTION},
}


async def _apply_in_place_or_refusal(
    search_store: SearchStore, name: str, ns: str, specs: list[MigrationSpec]
) -> JSONResponse | None:
    """Apply the in-place *specs* to collection *name*; the response refusing the request, or ``None`` once applied.

    404 when a concurrent DELETE dropped the collection meanwhile (``apply_in_place_migrations`` finds no row to
    record ``schema_version`` on), 503 ``store_busy`` when the collection lock is not acquired in time, else the
    sanitized 500 (the failure is logged, never sent).
    """
    try:
        applied = await search_store.apply_in_place_migrations(name, ns, specs)
    except StoreBusyError:
        return store_busy_503(STORE_BUSY_DETAIL)
    except Exception:
        logger.exception("apply_in_place_migrations failed for collection %r", name)
        return JSONResponse({"detail": "migration failed: internal error"}, status_code=500)
    if not applied:
        return JSONResponse({"detail": f"Collection {name!r} not found"}, status_code=404)
    return None


@router.post(
    "/{name}/migrate",
    response_model=MigrateInPlaceResponse | MigrationPendingResponse | JobResponse,
    responses=_MIGRATE_ERROR_RESPONSES,
)
async def migrate_collection(
    name: str, body: MigrateRequest, request: Request
) -> MigrateInPlaceResponse | MigrationPendingResponse | JobResponse | JSONResponse:
    """Apply pending migrations or report pending list (dry-run).

    **dry_run=true:** returns the same ``MigrationPendingResponse`` body as
    ``GET /migrations/pending`` without applying anything.

    **In-place-only migrations:** applies synchronously, returns 200 with
    ``{migrations_applied: [...]}``.  No ``MigrationJob`` is created.

    **Rewrite migrations:** requires ``backup_confirmed: true``; creates a
    ``MigrationJob`` directly as RUNNING in one write, spawns its task, and
    returns 202 with ``{job_id, status: "RUNNING"}``.  The job is never QUEUED,
    so the scheduler never runs it.

    **export_rebuild migrations:** always returns 422 — D3 does not execute
    export_rebuild; operators must re-ingest manually.

    A visible collection without a record has no pending migration: nothing is applied or written.

    Returns 404 only when the caller cannot see the collection, and when a concurrent ``DELETE`` dropped it while its
    in-place migrations ran (no ``schema_version`` is written then).
    Returns 409 if a ReindexJob is active for the same collection.
    Returns 422 if rewrite/export_rebuild migrations are pending without
    ``backup_confirmed: true``, or if export_rebuild migrations are present.
    Returns 500 (sanitized ``{"detail": "internal error"}``) if the rewrite's
    job could not be saved.
    Returns 503 ``store_busy`` if the in-place migrations' ``schema_version`` write could not take the collection
    lock in time.
    """
    config: SearchConfig = request.app.state.config
    search_store = request.app.state.search_store
    job_store: JobStore = request.app.state.job_store
    ns: str = request.state.namespace

    meta = await _visible_meta_or_404(search_store, name, ns, configured_collection_paths(config))
    pending = [] if meta is None else await search_store.pending_migrations(name, ns)

    # dry_run: return pending list, no side effects.
    if body.dry_run:
        return _migration_pending_response(name, meta, pending)

    # Classify pending specs by kind.
    in_place_specs = [s for s in pending if s.kind == MigrationKind.IN_PLACE]
    rewrite_specs = [s for s in pending if s.kind == MigrationKind.REWRITE]
    export_rebuild_specs = [s for s in pending if s.kind == MigrationKind.EXPORT_REBUILD]

    # Gate: export_rebuild migrations cannot be executed by D3.
    if export_rebuild_specs:
        names = ", ".join(s.name for s in export_rebuild_specs)
        raise HTTPException(
            status_code=422,
            detail=(
                f"export_rebuild migrations cannot be applied automatically: {names}. "
                "Operators must re-ingest the collection manually (D5)."
            ),
        )

    # Gate: rewrite migrations require backup_confirmed.
    if rewrite_specs and not body.backup_confirmed:
        raise HTTPException(
            status_code=422,
            detail=(
                "backup_confirmed: true is required before applying rewrite migrations. "
                "Confirm you have a backup of the collection before proceeding."
            ),
        )

    # Rewrite path: create a MigrationJob and dispatch asynchronously.
    if rewrite_specs:
        # Gate: reject if a ReindexJob is active for this collection.
        if meta.reindex_job_id is not None:
            existing_reindex = job_store.get(meta.reindex_job_id)
            if existing_reindex is not None and existing_reindex.status in {
                JobStatus.RUNNING, JobStatus.QUEUED, JobStatus.PENDING
            }:
                return JSONResponse(
                    {"detail": "reindex in progress; wait for reindex job to complete before migrating"},
                    status_code=409,
                )

        # Apply in-place migrations before queuing the rewrite job.
        if in_place_specs:
            refusal = await _apply_in_place_or_refusal(search_store, name, ns, in_place_specs)
            if refusal is not None:
                return refusal

        # Create the MigrationJob directly as RUNNING in one write. The route dispatches
        # the task itself (not via the scheduler), so the job must never be QUEUED —
        # in memory or on disk — or the scheduler would run a second _migration_task
        # for it (or, after a restart, run one whose caller was answered 500).
        try:
            running_job = job_store.create_migration(
                collection=name,
                kind=MigrationKind.REWRITE,
                backup_confirmed=body.backup_confirmed,
                namespace=ns,
                status=JobStatus.RUNNING,
            )
        except Exception:
            logger.exception("migrate_collection: failed to persist a rewrite MigrationJob for %r", name)
            return JSONResponse({"detail": REST_INTERNAL_ERROR_DETAIL}, status_code=500)

        # Use the first rewrite spec (D3 scope: one rewrite migration at a time).
        spec = rewrite_specs[0]

        task = asyncio.create_task(
            _migration_task(
                job=running_job,
                job_store=job_store,
                search_store=search_store,
                spec=spec,
            )
        )
        request.app.state._background_tasks.add(task)
        task.add_done_callback(request.app.state._background_tasks.discard)

        return JSONResponse(
            job_to_dict(running_job),
            status_code=202,
        )

    # In-place-only path: apply synchronously.
    refusal = await _apply_in_place_or_refusal(search_store, name, ns, in_place_specs)
    if refusal is not None:
        return refusal

    return MigrateInPlaceResponse(
        migrations_applied=[s.name for s in in_place_specs],
    )


# ---------------------------------------------------------------------------
# Metadata reindex endpoint (CSP120 BE-4)
# ---------------------------------------------------------------------------

# Active job statuses for the metadata_reindex_job_id 409 guard.
# Mirrors _REBUILD_ACTIVE_STATUSES from routes_graph.py: the route creates the
# job RUNNING and runs it itself; DELETE /jobs/{id} moves it to CANCELLING
# without stopping the task, so that still counts. QUEUED/PENDING are absent:
# nothing schedules a MetadataReindexJob, so such a row (written by an older
# server) never runs — it is stale: lazily cleared and marked FAILED, not a 409.
_REINDEX_METADATA_ACTIVE_STATUSES = {JobStatus.RUNNING, JobStatus.CANCELLING}

_ERROR_REINDEX_METADATA = {
    401: {"model": ErrorDetail},
    404: {"model": ErrorDetail},
    409: {"model": ErrorDetail},
    500: {
        "model": ErrorDetail,
        "description": f'Creating the metadata reindex job failed (body {{"detail": "{REST_INTERNAL_ERROR_DETAIL}"}})',
    },
    503: {
        "model": ErrorDetail,
        "description": (
            f'Service not ready — the search store is not initialised (body {{"detail": "{SERVICE_NOT_READY_DETAIL}"}}). '
            f"{STORE_BUSY_503_DESCRIPTION}"
        ),
    },
}


async def _reindex_metadata_task(
    job: MetadataReindexJob,
    job_store: JobStore,
    search_store: object,
    dry_run: bool,
    normalize_timestamps: bool,
) -> None:
    """Coroutine that drives a MetadataReindexJob to completion.

    The caller is responsible for ensuring the job is already in RUNNING state
    before invoking this coroutine (the route creates the job RUNNING in one
    write).

    Lifecycle (caller sets RUNNING -> this task drives to terminal):
      1. Call ``search_store.reindex_metadata(collection, dry_run=..., normalize_timestamps=...)``.
      2. In finally (also on cancellation): clear ``CollectionMeta.metadata_reindex_job_id``.
      3. Transition to DONE with all 5 ReindexResult fields on success.
      4. Transition to FAILED with ``METADATA_REINDEX_FAILED_DETAIL`` on any exception (the DONE write's included).

    The clear runs BEFORE the terminal write: DELETE /collections/{name} refuses only while this job is
    RUNNING/CANCELLING, so a client that sees the terminal status must also see the pointer cleared. The clear reads
    the meta row under the collection lock and upserts it as read, so a description write that landed meanwhile is
    carried and a collection dropped meanwhile is not re-created.

    Note: does NOT pre-acquire the per-collection lock — ``reindex_metadata``
    already acquires ``lock_for(collection)`` internally (non-reentrant).
    """
    job_id = job.job_id

    result: ReindexResult | None = None  # set only when the reindex succeeded
    try:
        result = await search_store.reindex_metadata(  # type: ignore[attr-defined]
            job.collection,
            dry_run=dry_run,
            normalize_timestamps=normalize_timestamps,
        )
    except Exception:
        logger.exception("_reindex_metadata_task: job %s failed", job_id)
    finally:
        try:
            async with search_store.locked_collection_meta(  # type: ignore[attr-defined]
                job.collection, job.namespace
            ) as meta:
                if meta is not None and meta.metadata_reindex_job_id == job_id:
                    meta.metadata_reindex_job_id = None
                    await search_store.update_collection_meta(  # type: ignore[attr-defined]
                        meta, _locked_by_caller=True
                    )
        except Exception:  # noqa: BLE001 — best-effort pointer cleanup in a background task; failure is logged, never raised
            logger.warning(
                "_reindex_metadata_task: failed to clear metadata_reindex_job_id for job %s",
                job_id,
            )

    if result is not None and _record_metadata_reindex_done(job_store, job_id, result):
        return
    persist_job_status(
        job_store, job_id, JobStatus.FAILED, context="_reindex_metadata_task", error=METADATA_REINDEX_FAILED_DETAIL
    )


def _record_metadata_reindex_done(job_store: JobStore, job_id: str, result: ReindexResult) -> bool:
    """Mark metadata reindex job *job_id* DONE with all 5 *result* fields; False (logged) when that write fails."""
    try:
        job_store.update(
            job_id,
            status=JobStatus.DONE,
            result={
                "processed": result.processed,
                "updated": result.updated,
                "skipped": result.skipped,
                "ts_normalized": result.ts_normalized,
                "warnings": result.warnings,
            },
        )
    except Exception:
        logger.exception("_reindex_metadata_task: could not record DONE for job %s", job_id)
        return False
    return True


def _finished_empty_metadata_reindex(job_store: JobStore, name: str, ns: str, dry_run: bool) -> JSONResponse:
    """The reindex-metadata answer for a visible collection without a record: its job, already DONE with zero counts.

    No meta pointer, duplicate guard or store call: there is nothing to refresh. The job is created RUNNING, so when
    the DONE write fails it is marked FAILED — left RUNNING it would block DELETE until a restart.
    """
    try:
        job = job_store.create_metadata_reindex(collection=name, namespace=ns, dry_run=dry_run)
    except Exception:
        logger.exception("reindex_metadata: failed to create the job for collection %r", name)
        return JSONResponse({"detail": REST_INTERNAL_ERROR_DETAIL}, status_code=500)
    if not _record_metadata_reindex_done(job_store, job.job_id, ReindexResult()):
        persist_job_status(
            job_store, job.job_id, JobStatus.FAILED, context="reindex_metadata", error=METADATA_REINDEX_FAILED_DETAIL
        )
    return JSONResponse(job_to_dict(job_store.get(job.job_id)), status_code=202)


@router.post(
    "/{name}/reindex-metadata",
    name="reindex_metadata",
    status_code=202,
    response_model=JobResponse,
    responses=_ERROR_REINDEX_METADATA,
)
async def reindex_metadata(
    name: str, body: ReindexMetadataRequest, request: Request
) -> JSONResponse:
    """Enqueue an async metadata reindex job for a collection — CSP120 BE-4.

    Follows the rebuild_communities pattern (``routes_graph.py``):
    validate -> create the job RUNNING in one write -> spawn task
    -> return 202 with the full JobResponse body, so the response reports RUNNING.

    Returns:
    - 202: JobResponse-shaped body, status RUNNING. A visible collection without a record has nothing to refresh:
      its job is answered already DONE with all counts 0 (no record is written).
    - 404: The caller cannot see the collection (also when a DELETE dropped it meanwhile).
    - 409: A metadata reindex is already in progress for this collection.
    - 500: The job could not be saved (sanitized ``{"detail": "internal error"}``).
    - 503: ``service not ready`` — no search store (checked before any 404); or ``store_busy`` — the
      collection lock was not acquired within ``INGEST_LOCK_TIMEOUT_S``.
    """
    config: SearchConfig = request.app.state.config
    search_store = request.app.state.search_store
    job_store: JobStore = request.app.state.job_store
    ns: str = request.state.namespace

    # Readiness, before the first store access: the visibility rule reads the store.
    if search_store is None:
        return JSONResponse({"detail": SERVICE_NOT_READY_DETAIL}, status_code=503)

    # Guard 1: 404 for a collection the caller cannot see.
    if await _visible_meta_or_404(search_store, name, ns, configured_collection_paths(config)) is None:
        return _finished_empty_metadata_reindex(job_store, name, ns, body.dry_run)

    # Guard 2 (404: the meta record was dropped meanwhile) and Guard 3 (409: metadata_reindex_job_id names an active job)
    # run on the meta row read before the collection lock, then again under it; the job and its meta pointer are
    # created under the same lock (create_collection_job). A pointer naming a missing, terminal or legacy
    # QUEUED/PENDING job is stale and is overwritten by the new job's id (a dry-run leaves it).
    # A dry-run is a read-only preview and must write NOTHING to the meta table:
    # the non-atomic delete-then-add in update_collection_meta would otherwise open a
    # window during which a lock-free get_collection_meta sees no rows and the
    # collection becomes transiently unresolvable (S52).
    # Consequence: a dry-run never registers metadata_reindex_job_id, so it never makes another
    # submission's Guard 3 answer 409. A dry-run is still refused by Guard 3 (an instant 409) while a non-dry-run
    # metadata reindex is active. Concurrent dry-runs are harmless (read-only) but serialise: each waits for the
    # collection lock here (create_collection_job) — held for the whole run of an earlier dry-run's
    # SearchStore.reindex_metadata — and answers 503 store_busy if that wait times out.
    try:
        running_job = await create_collection_job(
            search_store,
            name,
            ns,
            job_store=job_store,
            log_context="reindex_metadata",
            refuse_duplicate=lambda meta: refuse_active_job_or_fail_legacy(
                job_store,
                meta.metadata_reindex_job_id,
                active_statuses=_REINDEX_METADATA_ACTIVE_STATUSES,
                conflict_detail="metadata reindex already in progress for this collection",
                log_context="reindex_metadata",
            ),
            # Created RUNNING in one write: the route runs the task itself, so the response never
            # reports QUEUED (mirrors rebuild_communities).
            create_job=lambda _meta: job_store.create_metadata_reindex(
                collection=name, namespace=ns, dry_run=body.dry_run
            ),
            pointer_field=None if body.dry_run else "metadata_reindex_job_id",
        )
    except ServiceError as error:
        return _write_error_response(error)
    if running_job is None:
        raise _collection_not_found(name)

    task = asyncio.create_task(
        _reindex_metadata_task(
            job=running_job,
            job_store=job_store,
            search_store=search_store,
            dry_run=body.dry_run,
            normalize_timestamps=body.normalize_timestamps,
        )
    )
    request.app.state._background_tasks.add(task)
    task.add_done_callback(request.app.state._background_tasks.discard)

    return JSONResponse(job_to_dict(running_job), status_code=202)
