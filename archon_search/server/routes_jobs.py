"""POST /ingest, GET /jobs, GET /jobs/{job_id}, POST /jobs/{job_id}/resume, DELETE /jobs/{job_id} endpoints."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any, Final, assert_never

from fastapi import APIRouter, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import (
    BaseModel,
    ValidatorFunctionWrapHandler,
    field_validator,
)
from starlette.datastructures import State

from archon_search._path_safety import validate_glob_pattern
from archon_search.config import SearchConfig, resolve_active_model
from archon_search.embedder_cache import (
    EMBEDDER_NOT_READY_DETAIL,
    EmbedderCache,
    EmbedderNotReadyError,
)
from archon_search.jobs.model import IngestJob, JobStatus, job_to_dict
from archon_search.jobs.store import JobStore
from archon_search.server._ingest_admission import (
    INGEST_BUSY_503_DESCRIPTION,
    ingest_busy_503,
)
from archon_search.server._ingest_lock import (
    STORE_BUSY_503_DESCRIPTION,
    STORE_BUSY_DETAIL,
    store_busy_503,
)
from archon_search.server._ingested_by import parse_ingested_by_header
from archon_search.server.authz import caller_identity
from archon_search.server.schemas import (
    CodedErrorDetail,
    ErrorDetail,
    JobListResponse,
    JobResponse,
    ingest_422_response,
    jobs_422_response,
    render_job_outcome,
    render_jobs_list_outcome,
)
from archon_search.services.collection_runtime import (
    IngestSlot,
    JobIngest,
)
from archon_search.services.container import (
    build_ingest_service_from_state,
    build_jobs_service_from_state,
)
from archon_search.services.ingest_command import (
    IngestCommand,
    ResolvedIngest,
    chunk_scopes_problem,
    chunk_ttl_problem,
    collection_problem,
)
from archon_search.services.ingest_command import IngestDocument as CommandDocument
from archon_search.services.ingest_job import INGEST_LOG_CONTEXT
from archon_search.services.job_status import (
    finish_requested_cancel,
    is_cancelling,
    log_refused_claim,
    persist_job_status,
)
from archon_search.services.jobs_command import (
    JobsCancelCommand,
    JobsGetCommand,
    JobsListCommand,
    JobsResumeCommand,
)
from archon_search.services.service_error import (
    COMMUNITY_REBUILD_JOB_NOT_CANCELLABLE_DETAIL,
    DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL,
    METADATA_REINDEX_JOB_NOT_CANCELLABLE_DETAIL,
    MIGRATION_JOB_NOT_CANCELLABLE_DETAIL,
    REST_INTERNAL_ERROR_DETAIL,
    SYNC_JOB_NOT_CANCELLABLE_DETAIL,
    ServiceError,
    ServiceErrorKind,
)
from archon_search.store import SearchStore
from archon_search.types import ReindexJob

logger = logging.getLogger(__name__)

router = APIRouter()


#: Wire-facing job ``error`` (served by GET /jobs) for an unexpected reindex failure; the
#: exception text can embed server paths and library internals, so it is logged only.
REINDEX_FAILED_DETAIL = "reindex failed; see the server log for details"
#: Log-line prefixes naming the writer of a best-effort job status write (see ``persist_job_status``).
_REINDEX_LOG_CONTEXT = "_reindex_task"
_REINDEX_COLLECTION_LOG_CONTEXT = "reindex_collection"

class IngestDocument(BaseModel):
    """One document whose text is sent inline rather than read from the server host.

    ``source_path`` is the document's logical identity: it must be an absolute,
    traversal-free path but need not name a file on the server, and it seeds the
    document id, so re-posting the same ``source_path`` replaces that document.
    """

    text: str
    source_path: str


class IngestRequest(BaseModel):
    collection: str
    path: str | None = None
    documents: list[IngestDocument] | None = None
    glob_pattern: str | None = None
    ingested_by: str = "http"
    # E2a BE-4: optional per-request TTL and scope tags forwarded to the pipeline.
    chunk_ttl_seconds: int | None = None
    chunk_scopes: list[str] | None = None
    @field_validator("collection")
    @classmethod
    def collection_must_be_non_empty(cls, v: str) -> str:
        _refuse_field(collection_problem(v))
        return v

    @field_validator("chunk_ttl_seconds", mode="wrap")
    @classmethod
    def chunk_ttl_seconds_must_be_positive(cls, v: object, handler: ValidatorFunctionWrapHandler) -> int | None:
        # A boolean is checked as sent: the coercion would turn ``true`` into a one-second expiry.
        ttl = v if isinstance(v, bool) else handler(v)
        _refuse_field(chunk_ttl_problem(ttl))
        return ttl

    @field_validator("chunk_scopes")
    @classmethod
    def chunk_scopes_must_be_valid(cls, v: list[str] | None) -> list[str] | None:
        _refuse_field(chunk_scopes_problem(v))
        return v


def _refuse_field(problem: str | None) -> None:
    """Raise a shared check's refusal as the field error pydantic answers 422 with."""
    if problem is not None:
        raise ValueError(problem)


async def _clear_reindex_job_id(search_store: SearchStore, collection: str, namespace: str, job_id: str) -> None:
    """Best-effort: clear the collection's ``reindex_job_id`` if it still names *job_id*; a failure is logged, never raised.

    A pointer to another job is left alone: once this job is CANCELLING, the reindex route's 409 guard treats it as
    stale, so a newer reindex may already own the collection.
    """
    try:
        async with search_store.locked_collection_meta(collection, namespace) as meta:
            if meta is not None and meta.reindex_job_id == job_id:
                meta.reindex_job_id = None
                await search_store.update_collection_meta(meta, _locked_by_caller=True)
    except Exception:
        logger.exception("_reindex_task: failed to clear reindex_job_id for job %s", job_id)


async def _end_reindex_cancelled_or_failed(
    search_store: SearchStore, job_store: JobStore, collection: str, namespace: str, job_id: str, *,
    error: str | None = None,
) -> None:
    """End a reindex that runs nothing more: clear the collection's ``reindex_job_id``, THEN write the job CANCELLED
    when a DELETE requested a cancel (CANCELLING), else FAILED with *error*.

    ``error=None`` never writes FAILED: only a requested cancel is completed (the job is already terminal, or the
    caller has checked that a cancel is pending). The clear comes first so that a client that waits for the terminal
    status and then starts a new reindex or PATCH finds the pointer already cleared. The clear reads the row under the
    collection lock and writes it as read. Both steps are best-effort (failures are logged, never raised).
    """
    await _clear_reindex_job_id(search_store, collection, namespace, job_id)
    if finish_requested_cancel(job_store, job_id, context=_REINDEX_LOG_CONTEXT) or error is None:
        return
    persist_job_status(job_store, job_id, JobStatus.FAILED, context=_REINDEX_LOG_CONTEXT, error=error)


async def _claim_reindex(
    search_store: SearchStore, job_store: JobStore, collection: str, namespace: str, job_id: str
) -> bool:
    """Claim a reindex job RUNNING by compare-and-set from PENDING; on False the caller runs nothing more.

    Unlike the ingest job's claim, a failed persist of the claim is handled here and never raised: it leaves the job
    PENDING, which nothing would ever run, so the job is ended FAILED — or CANCELLED, when a DELETE landed meanwhile
    (``_end_reindex_cancelled_or_failed``). A refused claim ends the same way with no FAILED write: a requested
    cancel is completed, any other status is logged (``log_refused_claim``). A RUNNING job is the exception — owned
    by another task, so its pointer names a live job and still drives the reindex/PATCH 409 guards: it is only logged.
    """
    try:
        if job_store.transition(job_id, {JobStatus.PENDING}, JobStatus.RUNNING) is not None:
            return True
    except Exception:
        logger.exception("_reindex_task: failed to persist job %s as RUNNING", job_id)
        await _end_reindex_cancelled_or_failed(
            search_store, job_store, collection, namespace, job_id, error=REINDEX_FAILED_DETAIL
        )
        return False
    job = job_store.get(job_id)
    if job is None or job.status != JobStatus.CANCELLING:
        log_refused_claim(job_id, job, context=_REINDEX_LOG_CONTEXT)
    if job is None or job.status != JobStatus.RUNNING:
        await _end_reindex_cancelled_or_failed(search_store, job_store, collection, namespace, job_id)
    return False


async def _reindex_task(
    job_id: str,
    store: Any,
    job_store: JobStore,
    embedder_cache: EmbedderCache,
    pipeline: Any,
    collection: str,
    namespace: str,
    collection_path: Path | None,
    config: SearchConfig,
) -> None:
    """Lifecycle wrapper for reindex: resolves embedder, ingests, promotes model on success.

    Embedder-resolution and ingest failures (a cancelled ingest included), collection-meta read/write
    failures, and job-status write failures (see ``persist_job_status``) are logged, never raised. Not
    caught: ``asyncio.CancelledError`` outside the ingest step (e.g. while the embedder loads).

    RUNNING is claimed by compare-and-set from PENDING after the embedder loads: a job cancelled before
    the claim ends CANCELLED without any ingest or model promotion (also when the embedder load then fails);
    a failed persist of the claim → FAILED, or CANCELLED when a DELETE landed meanwhile. A cancel landing
    during the model promotion ends CANCELLED with the model promoted (the vectors were re-embedded).

    On every non-success exit the collection's ``reindex_job_id`` is cleared (only while it names this job)
    BEFORE the terminal status is written (``_end_reindex_cancelled_or_failed`` has why); a non-cancel failure
    before any work ran (embedder load, "not a ReindexJob", claim persist) ends CANCELLED instead of FAILED when a
    DELETE requested a cancel meanwhile; a failed ingest ends FAILED regardless (the work's outcome wins).
    """
    # --- Guards ---
    job = job_store.get(job_id)
    if job is None:
        await _clear_reindex_job_id(store, collection, namespace, job_id)
        logger.error("_reindex_task: job %s not found", job_id)
        return

    if not isinstance(job, ReindexJob):
        logger.error("_reindex_task: job %s is not a ReindexJob (got %s)", job_id, type(job))
        await _end_reindex_cancelled_or_failed(store, job_store, collection, namespace, job_id, error="not a ReindexJob")
        return

    if job.status in (JobStatus.CANCELLING, JobStatus.CANCELLED):
        await _end_reindex_cancelled_or_failed(store, job_store, collection, namespace, job_id)
        return

    # --- Step 1 & 2: resolve embedder ---
    target_model = job.target_embedding_model
    try:
        if target_model is not None:
            embedder = await embedder_cache.get_or_load(target_model)
        else:
            meta = await store.get_collection_meta(collection, namespace)
            embedder = await embedder_cache.get_or_load(resolve_active_model(meta, config))
    except EmbedderNotReadyError as exc:
        # Unlike an IngestJob, a FAILED ReindexJob is not
        # auto-retried by MaintenanceLoop._run_failed_ingest_retry (base ingest
        # jobs only, ``is_base_ingest``) — an operator must manually re-run
        # `collection reindex`. That gap predates this fix and is out of scope
        # here; this only sanitizes the error message (never str(exc) on the wire).
        logger.warning("_reindex_task: embedder not ready for job %s — %s", job_id, exc)
        await _end_reindex_cancelled_or_failed(
            store, job_store, collection, namespace, job_id, error=EMBEDDER_NOT_READY_DETAIL
        )
        return
    except Exception:
        logger.exception("_reindex_task: embedder resolution failed for job %s", job_id)
        await _end_reindex_cancelled_or_failed(store, job_store, collection, namespace, job_id, error=REINDEX_FAILED_DETAIL)
        return

    # --- Step 3: claim RUNNING (a DELETE may have landed during the embedder load) ---
    if not await _claim_reindex(store, job_store, collection, namespace, job_id):
        return

    # --- Step 4: ingest ---
    ingest_error: Exception | None = None
    cancelled: bool = False
    # A meta-only collection (e.g. created by a single-file POST /ingest) has no
    # configured source directory to re-scan; the route passes collection_path=None.
    # Skip the directory scan entirely — otherwise Path("") would coerce to "." and
    # walk the entire server CWD. The reindex becomes a data-only no-op that still
    # completes DONE, so `collection reindex --wait` exits 0 with a message.
    if collection_path is None:
        logger.info(
            "_reindex_task: collection %r has no configured source directory; "
            "skipping directory re-scan (no-op reindex) for job %s",
            collection, job_id,
        )
    else:
        try:
            await pipeline.ingest_directory(
                collection_path,
                collection,
                embedder=embedder,
                namespace=namespace,
                ingested_by="reindex",
                collection_root=collection_path,
                reread=True,
            )
        except asyncio.CancelledError:
            cancelled = True
        except Exception as exc:  # noqa: BLE001 — any reindex ingest failure is captured and recorded on the job as FAILED
            ingest_error = exc

    if cancelled or ingest_error is not None:
        if ingest_error is not None:
            # Outside the ``except`` block, so the exception is passed explicitly for the traceback.
            logger.error("_reindex_task: ingest failed for job %s", job_id, exc_info=ingest_error)
        # Step 6: failure path — do NOT touch active_embedding_model
        # The work itself ended, so its outcome wins over a pending cancel (as in the ingest tasks): CANCELLED
        # when the task was cancelled (a DELETE, or shutdown while still RUNNING), FAILED when the ingest failed —
        # so this exit cannot use _end_reindex_cancelled_or_failed; same clear-first order.
        await _clear_reindex_job_id(store, collection, namespace, job_id)
        if cancelled:
            persist_job_status(job_store, job_id, JobStatus.CANCELLED, context=_REINDEX_LOG_CONTEXT)
        else:
            persist_job_status(job_store, job_id, JobStatus.FAILED, context=_REINDEX_LOG_CONTEXT, error=REINDEX_FAILED_DETAIL)
        return

    # Check for cancellation between ingest and DONE (mirrors _persist_final_ingest_status): skip the promotion
    if is_cancelling(job_store, job_id):
        await _end_reindex_cancelled_or_failed(store, job_store, collection, namespace, job_id)
        return

    # --- Step 5: success path — promote model ---
    try:
        # Read under the collection lock and written back as read (``update_collection_meta`` upserts), so a
        # description write or a drop that landed during the reindex is carried, not overwritten or re-inserted.
        async with store.locked_collection_meta(collection, namespace) as meta:
            if meta is not None:
                if meta.reindex_job_id == job_id:  # another job's pointer is left alone (see _clear_reindex_job_id)
                    meta.reindex_job_id = None
                # Only promote the model when the chunks were actually re-embedded.
                # A source-less no-op reindex (collection_path is None) skipped the
                # scan, so promoting active_embedding_model would advertise a model the
                # stored vectors were never produced with — silent search corruption.
                # Leave pending_embedding_model/needs_reindex intact in that case.
                if target_model is not None and collection_path is not None:
                    # Model-change path
                    if meta.active_embedding_model != target_model and meta.description_embedding is not None:
                        # The description vector belongs to the model it was computed with: a vector of the old
                        # model must not route against the new one. The shared write refreshes it with the text; the
                        # flag lets the next recompute repair it when its embedder has the new model.
                        meta.description_embedding = None
                        meta.needs_recompute = True
                    meta.active_embedding_model = target_model
                    pending = meta.pending_embedding_model
                    if pending == target_model:
                        meta.pending_embedding_model = None
                        meta.needs_reindex = False
                    elif pending is not None:
                        # Different pending set concurrently — leave pending and needs_reindex as-is
                        pass
                    else:
                        # pending is None
                        meta.needs_reindex = False
                await store.update_collection_meta(meta, _locked_by_caller=True)
            else:
                logger.warning("_reindex_task: collection meta not found at success for job %s", job_id)
    except Exception:
        logger.exception("_reindex_task: failed to update collection meta for job %s", job_id)

    # A DELETE may have landed during the promotion awaits: the model is promoted (the vectors were re-embedded with
    # it), so CANCELLED is truthful. No await between this check and the write, so no DELETE can slip in between.
    if not finish_requested_cancel(job_store, job_id, context=_REINDEX_LOG_CONTEXT):
        persist_job_status(job_store, job_id, JobStatus.DONE, context=_REINDEX_LOG_CONTEXT)


_ERROR_401 = {401: {"model": ErrorDetail}}
_ERROR_400_401 = {
    400: {"model": ErrorDetail, "description": "Ingest path failed safety validation"},
    401: {"model": ErrorDetail},
}
_INGEST_ERRORS: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorDetail, "description": "Ingest path or glob_pattern failed safety validation"},
    401: {"model": ErrorDetail},
    413: {
        "model": CodedErrorDetail | ErrorDetail,
        "description": (
            "A single-file path or an inline document exceeds the configured max_file_mb limit (`CodedErrorDetail`); or "
            "the request body exceeds max_request_body_mb (`ErrorDetail`, code request_body_too_large)"
        ),
    },
    422: ingest_422_response(),
    500: {"model": ErrorDetail, "description": f'Creating the ingest job failed (body {{"detail": "{REST_INTERNAL_ERROR_DETAIL}"}})'},
    503: {
        "model": ErrorDetail,
        "description": f"{STORE_BUSY_503_DESCRIPTION}; or {INGEST_BUSY_503_DESCRIPTION}",
        "headers": {"Retry-After": {"schema": {"type": "integer"}}},
    },
}


@router.post("/ingest", status_code=202, response_model=JobResponse, responses=_INGEST_ERRORS)
async def ingest(
    body: IngestRequest,
    request: Request,
    x_ingested_by: str | None = Header(default=None, alias="X-Ingested-By"),
) -> JobResponse | JSONResponse:
    # Populate ingested_by from HTTP header (normalized at boundary).
    body.ingested_by = parse_ingested_by_header(x_ingested_by)
    try:
        job = await build_ingest_service_from_state(request.app.state).submit(
            _ingest_command(body), caller_identity(request)
        )
    except ServiceError as exc:
        return _ingest_error_response(exc)
    return JobResponse(**job_to_dict(job))


def _ingest_error_response(error: ServiceError) -> JSONResponse:
    """POST /ingest's error table; the kinds it answers as the jobs routes do go to :func:`_error_response`.

    ``VALIDATION`` and ``JOB_STORE_WRITE_FAILED`` (``500``) are among those. ``FILE_TOO_LARGE`` keeps the nested
    ``code`` and ``message``, and the busy answers carry ``Retry-After``.
    """
    match error.kind:
        case ServiceErrorKind.INVALID_PARAMETER:
            return JSONResponse({"detail": error.detail}, status_code=422)
        case ServiceErrorKind.PATH_UNSAFE:
            return JSONResponse({"detail": error.detail}, status_code=400)
        case ServiceErrorKind.FILE_TOO_LARGE:
            return JSONResponse({"detail": {"code": error.code, "message": error.detail}}, status_code=413)
        case ServiceErrorKind.INGEST_BUSY:
            return ingest_busy_503()
        case ServiceErrorKind.STORE_BUSY:
            return store_busy_503(STORE_BUSY_DETAIL)
        case _:
            return _error_response(error)


def _ingest_command(body: IngestRequest) -> IngestCommand:
    documents = None
    if body.documents is not None:
        documents = [CommandDocument(text=d.text, source_path=d.source_path) for d in body.documents]
    return IngestCommand(
        collection=body.collection,
        ingested_by=body.ingested_by,
        path_kind="any",
        path=body.path,
        documents=documents,
        glob_pattern=body.glob_pattern,
        chunk_ttl_seconds=body.chunk_ttl_seconds,
        chunk_scopes=body.chunk_scopes,
    )


def _track_background_task[T](
    app_state: State, coro: Coroutine[Any, Any, T], *, slot: IngestSlot | None = None
) -> asyncio.Task[T]:
    """Run *coro* as a task kept in ``app_state._background_tasks`` until it finishes (the lifespan cancels them).

    A *slot* (the ingest admission slot of the request that started the task) belongs to the task from here on and is
    released when the task ends, however it ends — including a cancellation before its first step.
    """
    task = asyncio.create_task(coro)
    app_state._background_tasks.add(task)
    task.add_done_callback(app_state._background_tasks.discard)
    if slot is not None:
        slot.attached = True
        task.add_done_callback(lambda _task: slot.release())
    return task


async def _run_maintenance_retry(app_state: State, ingest: JobIngest) -> None:
    """Run a MaintenanceLoop retry job as POST /ingest runs its job, taking the collection lock BEFORE the
    PENDING -> RUNNING claim, as POST /ingest does.

    That serializes the claim with DELETE /collections/{name}: a DELETE holding the lock cancels this still-PENDING
    job, so the claim is refused and nothing re-creates the dropped collection; a DELETE that gets the lock after the
    claim finds the job RUNNING and refuses with 503. Unlike POST /ingest, the wait has no bound: no client waits on
    a background retry, so contention neither fails the job nor burns a retry attempt. Cancelling the task while it
    waits (lifespan shutdown) takes no lock and completes only a cancel a client requested (CANCELLING ->
    CANCELLED); otherwise the job stays PENDING — a shutdown is no client's cancel — and the next start's recovery
    marks it FAILED "never started", which ``MaintenanceLoop`` retries.
    """
    search_store = getattr(app_state, "search_store", None)
    collection = ingest.ingest.command.collection
    lock: asyncio.Lock | None = search_store.lock_for(collection) if search_store is not None else None
    if lock is not None:
        try:
            await lock.acquire()
        except asyncio.CancelledError:
            finish_requested_cancel(app_state.job_store, ingest.job_id, context=INGEST_LOG_CONTEXT)
            raise
    await app_state.collection_runtime.run_ingest(ingest, lock)


def make_retry_dispatcher(app_state: State) -> Callable[[IngestJob], None]:
    """Build ``MaintenanceLoop``'s ``dispatch_retry``: it runs an already-created PENDING path ``IngestJob`` (a retry).

    The job runs through POST /ingest's own task, through ``CollectionRuntime.run_ingest``, on the request the original ingest made — its ``ingest_options``:
    ``path`` as submitted (resolved: the job's ``source_path``), ``glob_pattern``, ``ingested_by``,
    ``chunk_ttl_seconds`` and ``chunk_scopes`` — with the same collection lock, PENDING -> RUNNING claim and
    sanitized terminal status
    (``_run_maintenance_retry``). *app_state* is read when a job is dispatched, so the dispatcher may be built before
    the lifespan wires its dependencies. Raises ``ValueError`` for a job without ``ingest_options`` (it is never run
    with request defaults, which would drop its scopes), ``pydantic.ValidationError`` when the options no longer
    validate as an ``IngestRequest`` and ``PathUnsafeError`` when the stored ``glob_pattern`` is unsafe.
    """

    def dispatch_retry(job: IngestJob) -> None:
        options = job.ingest_options
        if options is None:
            raise ValueError(f"job {job.job_id} has no ingest options to retry with")
        body = IngestRequest(
            collection=job.collection,
            path=options.submitted_path,
            glob_pattern=options.glob_pattern,
            ingested_by=options.ingested_by,
            chunk_ttl_seconds=options.chunk_ttl_seconds,
            chunk_scopes=list(options.chunk_scopes) if options.chunk_scopes is not None else None,
        )
        command = _ingest_command(body)  # reads "**/*" as no pattern
        if command.glob_pattern is not None:
            validate_glob_pattern(command.glob_pattern)
        resolved = ResolvedIngest(command, job.source_path)
        ingest = JobIngest(job.job_id, job.namespace, resolved, cancel_if_unstarted=False)
        _track_background_task(app_state, _run_maintenance_retry(app_state, ingest))

    return dispatch_retry


def _error_response(error: ServiceError) -> JSONResponse:
    """The error table of the jobs routes (list, get, resume, cancel), to which :func:`_ingest_error_response` falls back
    for the kinds ``POST /ingest`` answers alike: a :class:`ServiceError` kind to its REST body and status.

    The jobs service raises ``VALIDATION`` (a rejected filter or cursor, ``422``), ``JOB_NOT_FOUND`` (``404``) and, for resume
    and cancel, ``JOB_NOT_RESUMABLE``, ``JOB_NOT_FAILED`` and ``JOB_NOT_CANCELLABLE`` (``409``),
    ``JOB_SOURCE_NOT_FOUND`` (``422``) and ``JOB_STORE_WRITE_FAILED`` (``500``); every other kind is an unreachable row
    that keeps the table exhaustive.
    """
    kind = error.kind
    match kind:
        case ServiceErrorKind.VALIDATION | ServiceErrorKind.JOB_SOURCE_NOT_FOUND:
            return JSONResponse({"detail": error.detail}, status_code=422)
        case ServiceErrorKind.JOB_NOT_FOUND:
            return JSONResponse({"detail": error.detail}, status_code=404)
        case (
            ServiceErrorKind.JOB_NOT_RESUMABLE
            | ServiceErrorKind.JOB_NOT_FAILED
            | ServiceErrorKind.JOB_NOT_CANCELLABLE
        ):
            return JSONResponse({"detail": error.detail}, status_code=409)
        case ServiceErrorKind.JOB_STORE_WRITE_FAILED:
            return JSONResponse({"detail": error.detail}, status_code=500)
        case (
            ServiceErrorKind.STORE_BUSY
            | ServiceErrorKind.REINDEX_IN_PROGRESS
            | ServiceErrorKind.INVALID_GRAPH_MODE
            | ServiceErrorKind.GRAPH_DISABLED
            | ServiceErrorKind.SCOPE_FILTER_GRAPH_MODE_INCOMPATIBLE
            | ServiceErrorKind.INVALID_SCOPE_FILTER
            | ServiceErrorKind.GRAPH_COMMUNITIES_NOT_BUILT
            | ServiceErrorKind.NOT_FOUND
            | ServiceErrorKind.METADATA_STORE_ERROR
            | ServiceErrorKind.EMBEDDER_NOT_READY
            | ServiceErrorKind.TIMEOUT
            | ServiceErrorKind.HYDE_FAILED
            | ServiceErrorKind.INTERNAL
            | ServiceErrorKind.EXPLAIN_FAILED
            | ServiceErrorKind.EXPLAIN_STAGE_FAILED
            | ServiceErrorKind.EMBEDDER_LOAD_FAILED
            | ServiceErrorKind.ROUTING_TIMED_OUT
            | ServiceErrorKind.ROUTE_FAILED
            | ServiceErrorKind.ROUTING_UNAVAILABLE
            | ServiceErrorKind.GRAPH_MODE_MULTI_COLLECTION_UNSUPPORTED
            | ServiceErrorKind.NO_COLLECTIONS_AVAILABLE
            | ServiceErrorKind.KEY_FORBIDDEN
            | ServiceErrorKind.KEY_NOT_FOUND
            | ServiceErrorKind.KEY_CONFLICT
            | ServiceErrorKind.KEY_STORE_UNREADABLE
            | ServiceErrorKind.KEY_OPERATION_FAILED
            | ServiceErrorKind.ADMIN_REQUIRED
            | ServiceErrorKind.COLLECTION_CONFLICT
            | ServiceErrorKind.COLLECTION_IN_USE
            | ServiceErrorKind.CONFIG_PERSIST_FAILED
            | ServiceErrorKind.COLLECTION_DROP_FAILED
            | ServiceErrorKind.INGEST_BUSY
            | ServiceErrorKind.PATH_UNSAFE
            | ServiceErrorKind.ADD_FAILED
            | ServiceErrorKind.INVALID_PARAMETER
            | ServiceErrorKind.FILE_TOO_LARGE
            | ServiceErrorKind.COLLECTION_UNAVAILABLE
            | ServiceErrorKind.PATH_NOT_FOUND
        ):
            # The jobs routes never raise these, and POST /ingest answers its own of them in _ingest_error_response; the
            # row keeps the table exhaustive.
            return JSONResponse({"detail": error.detail}, status_code=500)
    assert_never(kind)


# ``Query(...)`` in a default is flagged by B008, a module-level name is not. One instance per parameter: FastAPI binds a
# ``FieldInfo`` to a single parameter, so sharing one across the three filters breaks them.
_STATUS_FILTER_QUERY: Final = Query(default=[])
_KIND_FILTER_QUERY: Final = Query(default=[])
_SOURCE_FILTER_QUERY: Final = Query(default=[])


@router.get(
    "/jobs",
    response_model=JobListResponse,
    responses={401: {"model": ErrorDetail}, 422: jobs_422_response()},
)
async def list_jobs(
    request: Request,
    status: list[str] = _STATUS_FILTER_QUERY,
    kind: list[str] = _KIND_FILTER_QUERY,
    source: list[str] = _SOURCE_FILTER_QUERY,
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None),
) -> JobListResponse | JSONResponse:
    caller = caller_identity(request)
    service = build_jobs_service_from_state(request.app.state)
    command = JobsListCommand(status=tuple(status), kind=tuple(kind), source=tuple(source), limit=limit, cursor=cursor)
    try:
        outcome = service.list(command, caller)
    except ServiceError as error:
        return _error_response(error)
    return render_jobs_list_outcome(outcome)


@router.get("/jobs/{job_id}", response_model=JobResponse, responses={401: {"model": ErrorDetail}, 404: {"model": ErrorDetail}})
async def get_job(job_id: str, request: Request) -> JobResponse | JSONResponse:
    caller = caller_identity(request)
    service = build_jobs_service_from_state(request.app.state)
    try:
        job = service.get(JobsGetCommand(job_id=job_id), caller)
    except ServiceError as error:
        return _error_response(error)
    return render_job_outcome(job)


@router.post(
    "/jobs/{job_id}/resume",
    status_code=202,
    response_model=JobResponse,
    responses={
        202: {"model": JobResponse},
        401: {"model": ErrorDetail},
        404: {"model": ErrorDetail},
        409: {"model": ErrorDetail},
        422: {"model": ErrorDetail},
        500: {"model": ErrorDetail, "description": f'Persisting the resume failed (body {{"detail": "{REST_INTERNAL_ERROR_DETAIL}"}})'},
    },
)
async def resume_job(job_id: str, request: Request) -> JobResponse | JSONResponse:
    """Transition a FAILED export, import, or migration job back to QUEUED so the scheduler can retry it."""
    caller = caller_identity(request)
    service = build_jobs_service_from_state(request.app.state)
    try:
        job = service.resume(JobsResumeCommand(job_id=job_id), caller)
    except ServiceError as error:
        return _error_response(error)
    return render_job_outcome(job)


@router.delete(
    "/jobs/{job_id}",
    response_model=JobResponse,
    responses={
        200: {"model": JobResponse},
        202: {"model": JobResponse},
        401: {"model": ErrorDetail},
        404: {"model": ErrorDetail},
        409: {
            "model": ErrorDetail,
            "description": (
                "The job cannot be cancelled while it is not finished: a sync "
                f'(body {{"detail": "{SYNC_JOB_NOT_CANCELLABLE_DETAIL}"}}), '
                f'a description job (body {{"detail": "{DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL}"}}), '
                f'a running migration (body {{"detail": "{MIGRATION_JOB_NOT_CANCELLABLE_DETAIL}"}}), '
                f'a community rebuild (body {{"detail": "{COMMUNITY_REBUILD_JOB_NOT_CANCELLABLE_DETAIL}"}}) '
                f'or a metadata reindex (body {{"detail": "{METADATA_REINDEX_JOB_NOT_CANCELLABLE_DETAIL}"}})'
            ),
        },
        500: {
            "model": ErrorDetail,
            "description": f'Persisting the cancel failed (body {{"detail": "{REST_INTERNAL_ERROR_DETAIL}"}})',
        },
    },
)
async def delete_job(job_id: str, request: Request, response: Response) -> JobResponse | JSONResponse:
    # No docstring: it would become the OpenAPI operation description.  ``202`` only while the job is ``CANCELLING``.
    caller = caller_identity(request)
    service = build_jobs_service_from_state(request.app.state)
    try:
        job = service.cancel(JobsCancelCommand(job_id=job_id), caller)
    except ServiceError as error:
        return _error_response(error)
    if job.status is JobStatus.CANCELLING:
        response.status_code = 202
    return render_job_outcome(job)
