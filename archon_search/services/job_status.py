"""Job status helpers shared by the job tasks and routes: best-effort status writes, requested cancels and refused claims."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from archon_search.jobs.model import JobStatus

if TYPE_CHECKING:
    from archon_search.jobs.model import IngestJob
    from archon_search.jobs.store import JobStore

logger = logging.getLogger(__name__)

#: Wire-facing job ``error`` for a legacy QUEUED/PENDING community-rebuild / metadata-reindex / sync job (an older
#: server created those QUEUED first; nothing schedules any of these kinds) that a newer request of its route
#: supersedes (POST /graph/{collection}/rebuild-communities, POST /collections/{name}/reindex-metadata, POST /sync).
JOB_SUPERSEDED_DETAIL = "never started; superseded by a newer request"


def persist_job_status(job_store: JobStore, job_id: str, status: JobStatus, *, context: str, **fields: object) -> None:
    """Best-effort job status write: any failure is logged with its traceback, never raised.

    That covers a persist failure (OSError, or a JSON-serialization TypeError/ValueError from
    ``JobStore._write_atomic``) and, defensively, a KeyError for a job no longer in the store.
    *context* names the writer in the log line (e.g. ``background ingest``).
    """
    try:
        job_store.update(job_id, status=status, **fields)
    except Exception:
        logger.exception("%s: could not persist %s status for job %s", context, status.value, job_id)


def is_cancelling(job_store: JobStore, job_id: str) -> bool:
    """True when a DELETE /jobs/{id} has moved the job to CANCELLING and its task has not completed the cancel yet."""
    job = job_store.get(job_id)
    return job is not None and job.status == JobStatus.CANCELLING


def finish_requested_cancel(job_store: JobStore, job_id: str, *, context: str) -> bool:
    """If a cancel is pending (CANCELLING), write CANCELLED and return True; else False.

    A DELETE /jobs/{id} moves an active job to CANCELLING and leaves the rest to the job's task; a task that will
    run no (further) work completes the cancel here. The write is best-effort (a failure is logged, and True is
    still returned); any other status, or a missing job, is left untouched.
    """
    if not is_cancelling(job_store, job_id):
        return False
    persist_job_status(job_store, job_id, JobStatus.CANCELLED, context=context)
    return True


def log_refused_claim(job_id: str, job: IngestJob | None, *, context: str) -> None:
    """Log why a PENDING -> RUNNING claim refused for a reason other than a requested cancel runs nothing.

    Already CANCELLED is where a cancel would leave the job anyway, so it is logged at DEBUG only; a missing job or
    any other status (RUNNING from a second task for the same job, or terminal) is unexpected and logged as WARNING.
    """
    level = logging.DEBUG if job is not None and job.status == JobStatus.CANCELLED else logging.WARNING
    status = "missing" if job is None else job.status.value
    logger.log(level, "%s: job %s not claimed as RUNNING (status %s); nothing run", context, job_id, status)


def complete_refused_claim(job_store: JobStore, job_id: str, *, context: str) -> None:
    """A task's PENDING -> RUNNING claim was refused, so it runs nothing: complete a requested cancel, else log why."""
    if not finish_requested_cancel(job_store, job_id, context=context):
        log_refused_claim(job_id, job_store.get(job_id), context=context)
