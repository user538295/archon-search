"""The ingest job task: claim the job, execute the ingest, warm the models and write the terminal status.

``POST /ingest``, the first ingest of an added folder and a maintenance retry all run it, through
``CollectionRuntime.run_ingest``.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from archon_search._types import IngestTooManyFilesError
from archon_search.embedder_cache import (
    EMBEDDER_NOT_READY_DETAIL,
    EmbedderNotReadyError,
)
from archon_search.jobs.model import JobStatus
from archon_search.services.job_status import (
    complete_refused_claim,
    finish_requested_cancel,
    persist_job_status,
)
from archon_search.services.job_warmup import await_models_warm
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import COLLECTION_UNAVAILABLE_DETAIL, CollectionOwnershipError

if TYPE_CHECKING:
    from archon_search.jobs.store import JobStore
    from archon_search.pipeline import SearchPipeline
    from archon_search.services.collection_runtime import JobIngest
    from archon_search.services.ingest_command import ItemResult

logger = logging.getLogger(__name__)

#: Wire-facing job ``error`` (served by GET /jobs) for an unexpected ingest failure; the exception text can embed
#: server paths and library internals, so it is logged only.
INGEST_FAILED_DETAIL: Final[str] = "ingest failed; see the server log for details"
#: Log-line prefix naming the writer of a best-effort job status write (see ``persist_job_status``).
INGEST_LOG_CONTEXT: Final[str] = "background ingest"


@dataclass(frozen=True, slots=True)
class IngestExecutor:
    """What writes a job's ingest: ``IngestService.run``, or the server's test hook or no-op stub."""

    #: The pipeline takes the collection lock per write, so the handed lock is released first (it is not reentrant);
    #: otherwise it is held to the end.
    locks_per_write: bool
    execute: Callable[[JobIngest], Awaitable[Sequence[ItemResult]]]


async def run_ingest_job(
    ingest: JobIngest,
    lock: asyncio.Lock | None,
    executor: IngestExecutor,
    *,
    job_store: JobStore,
    pipeline: SearchPipeline | None,
) -> None:
    """Run the PENDING job of *ingest* to DONE, FAILED or CANCELLED; a handed *lock* is released in every case.

    RUNNING is claimed by compare-and-set from PENDING: a job cancelled before the task starts ends CANCELLED without
    running, and a failed persist of the claim (the job stays PENDING) is an ingest failure → FAILED. Cancellation
    propagates.
    """
    job_id = ingest.job_id
    # The lock while this task still owns it; None once released early, so the ``finally`` never releases an
    # acquisition another holder (e.g. a DELETE) made in between.
    owned_lock = lock
    try:
        if job_store.transition(job_id, {JobStatus.PENDING}, JobStatus.RUNNING) is None:
            complete_refused_claim(job_store, job_id, context=INGEST_LOG_CONTEXT)
            return
        if executor.locks_per_write and owned_lock is not None:
            if owned_lock.locked():
                owned_lock.release()
            owned_lock = None
        results = await executor.execute(ingest)
        await await_models_warm(pipeline, job_id)
    except asyncio.CancelledError:
        persist_job_status(job_store, job_id, JobStatus.CANCELLED, context=INGEST_LOG_CONTEXT)
        raise
    except ServiceError as exc:
        # A refusal of ``IngestService.run``: its detail is wire text. A busy store stays an unexpected failure.
        if exc.kind is ServiceErrorKind.STORE_BUSY:
            logger.exception("Ingest task %s failed", job_id)
            _fail(job_store, job_id, INGEST_FAILED_DETAIL)
        else:
            logger.warning("Ingest task %s failed: %s", job_id, exc.detail)
            _fail(job_store, job_id, exc.detail)
    # The next three are raised as they are by the test hook only.
    except EmbedderNotReadyError as exc:
        # Not a genuine failure. MaintenanceLoop._run_failed_ingest_retry re-enqueues a FAILED POST /ingest path job
        # (one with ingest_options); an inline or POST /collections/ ingest has no options and is never retried.
        logger.warning("Ingest task %s: embedder not ready — %s", job_id, exc)
        _fail(job_store, job_id, EMBEDDER_NOT_READY_DETAIL)
    except CollectionOwnershipError:
        logger.warning("Ingest task %s failed: %s", job_id, COLLECTION_UNAVAILABLE_DETAIL)
        _fail(job_store, job_id, COLLECTION_UNAVAILABLE_DETAIL)
    except IngestTooManyFilesError as exc:
        logger.warning("Ingest task %s failed: %s", job_id, exc.detail)
        _fail(job_store, job_id, exc.detail)
    except Exception:
        logger.exception("Ingest task %s failed", job_id)
        _fail(job_store, job_id, INGEST_FAILED_DETAIL)
    else:
        # Outside the ``try``: failing to persist a successful ingest's terminal status is no ingest failure — it is
        # logged, never reported FAILED (which MaintenanceLoop would then retry).
        _finish(job_store, job_id, results)
    finally:
        if owned_lock is not None and owned_lock.locked():
            owned_lock.release()


def _fail(job_store: JobStore, job_id: str, error: str) -> None:
    persist_job_status(job_store, job_id, JobStatus.FAILED, context=INGEST_LOG_CONTEXT, error=error)


def _finish(job_store: JobStore, job_id: str, results: Sequence[ItemResult]) -> None:
    """Write a successful ingest's terminal status: CANCELLED when cancellation was requested meanwhile, else DONE."""
    if finish_requested_cancel(job_store, job_id, context=INGEST_LOG_CONTEXT):
        return
    result: dict = {"warnings": [warning for item in results for warning in item.warnings]}
    # Every item not added, never capped.
    file_results = [
        {
            "doc_id": item.doc_id,
            "source_path": item.source_path,
            "status": item.status,
            "code": item.code,
            "error": item.error,
        }
        for item in results
        if item.status != "ok"
    ]
    if file_results:
        result["file_results"] = file_results
    persist_job_status(job_store, job_id, JobStatus.DONE, context=INGEST_LOG_CONTEXT, result=result)
