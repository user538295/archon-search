"""``JobsService``: the one implementation of a jobs list, a single-job read, a job resume and a job cancel that every
interface shares (C1).

REST and MCP build a :class:`JobsListCommand`, :class:`JobsGetCommand`, :class:`JobsResumeCommand` or
:class:`JobsCancelCommand`, call :meth:`JobsService.list`, :meth:`JobsService.get`, :meth:`JobsService.resume` or
:meth:`JobsService.cancel` with the resolved caller and render the outcome.  The service holds only the job store and
records no telemetry; the one thing it logs is the cause of a store write failure (:meth:`JobsService.resume` and
:meth:`JobsService.cancel` answer the fixed ``internal error`` text and keep the cause on ``__cause__``); every failure
is a :class:`ServiceError`.

``list``, ``get``, ``resume`` and ``cancel`` are plain synchronous methods: the store reads are synchronous and the flow
has no ``await``, so on the one event-loop thread nothing runs between the single ``store.list()`` copy and the page
built from it, or between the read, the rule checks and the compare-and-set of a resume or a cancel.

Nothing here imports a transport (``fastapi``, ``fastmcp``, ``click``, ``httpx``): ADR 20 rule 1.
"""
from __future__ import annotations

import logging
import os.path
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from archon_search.jobs.model import (
    KIND_FILTER_CLASSES,
    cancel_refused_while,
    is_resumable,
)
from archon_search.services.jobs_command import (
    JobsCancelCommand,
    JobsGetCommand,
    JobsListCommand,
    JobsResumeCommand,
    normalize_jobs_cancel_command,
    normalize_jobs_get_command,
    normalize_jobs_list_command,
    normalize_jobs_resume_command,
)
from archon_search.services.service_error import (
    COMMUNITY_REBUILD_JOB_NOT_CANCELLABLE_DETAIL,
    DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL,
    METADATA_REINDEX_JOB_NOT_CANCELLABLE_DETAIL,
    MIGRATION_JOB_NOT_CANCELLABLE_DETAIL,
    SYNC_JOB_NOT_CANCELLABLE_DETAIL,
    ServiceError,
    ServiceErrorKind,
)
from archon_search.types import (
    CommunityRebuildJob,
    DescriptionJob,
    ImportJob,
    JobStatus,
    MetadataReindexJob,
    MigrationJob,
    SyncJob,
)

if TYPE_CHECKING:
    from archon_search.jobs.store import JobStore
    from archon_search.services.authz import AuthIdentity
    from archon_search.types import IngestJob

logger = logging.getLogger(__name__)

#: Rule 5, the cursor: its text never echoes the rejected value.
CURSOR_STALE_DETAIL: Final[str] = "cursor does not match a job in this listing; restart the listing without a cursor"

#: A cancel is tried at most this many times: after a compare-and-set miss the job is re-read and the rules run again.
_CANCEL_ATTEMPTS: Final[int] = 2

_TERMINAL: Final[frozenset[JobStatus]] = frozenset(
    {JobStatus.DONE, JobStatus.FAILED, JobStatus.FAILED_EXPIRED, JobStatus.CANCELLED}
)

#: The refusal text of each class in ``NOT_CANCELLABLE_WHILE`` (the model owns the classification, the service the text).
_NOT_CANCELLABLE_DETAILS: Final[dict[type[IngestJob], str]] = {
    SyncJob: SYNC_JOB_NOT_CANCELLABLE_DETAIL,
    DescriptionJob: DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL,
    MigrationJob: MIGRATION_JOB_NOT_CANCELLABLE_DETAIL,
    CommunityRebuildJob: COMMUNITY_REBUILD_JOB_NOT_CANCELLABLE_DETAIL,
    MetadataReindexJob: METADATA_REINDEX_JOB_NOT_CANCELLABLE_DETAIL,
}


@dataclass(frozen=True, slots=True)
class JobsListOutcome:
    """What a list leaves the adapter with: the page of domain jobs, the next cursor and the total before paging."""

    items: list[IngestJob]
    next_cursor: str | None
    total: int


class JobsService:
    """Reads, resumes and cancels jobs for a resolved caller.  One class and one code path; each adapter builds its own instance."""

    def __init__(self, store: JobStore) -> None:
        self._store = store

    def list(self, command: JobsListCommand, caller: AuthIdentity) -> JobsListOutcome:
        """List *caller*'s jobs newest first, filtered by *command*, one page after ``command.cursor``.

        Raises :class:`ServiceError` ``VALIDATION`` for a bad ``limit``, ``status``, ``kind`` or ``source`` (in that
        order), then for a cursor that names no job of the filtered list (including an empty one).
        """
        command = normalize_jobs_list_command(command)
        jobs = [job for job in self._store.list() if job.namespace == caller.namespace]
        if command.status:
            jobs = [job for job in jobs if job.status.value in command.status]
        if command.source:
            jobs = [job for job in jobs if job.source in command.source]
        if command.kind:
            classes = {KIND_FILTER_CLASSES[kind] for kind in command.kind}
            jobs = [job for job in jobs if type(job) in classes]
        jobs.sort(key=lambda job: job.created_at, reverse=True)
        total = len(jobs)
        if command.cursor is not None:
            jobs = jobs[_after_cursor(jobs, command.cursor) :]
        page = jobs[: command.limit]
        next_cursor = page[-1].job_id if len(jobs) > command.limit else None
        return JobsListOutcome(items=page, next_cursor=next_cursor, total=total)

    def get(self, command: JobsGetCommand, caller: AuthIdentity) -> IngestJob:
        """Return the job *command* names; an unknown id and another namespace's job both raise ``JOB_NOT_FOUND``."""
        return self._get_scoped(normalize_jobs_get_command(command).job_id, caller)

    def resume(self, command: JobsResumeCommand, caller: AuthIdentity) -> IngestJob:
        """Move a ``FAILED`` export, import or migration job back to ``QUEUED`` and return it as stored.

        The first failing rule wins: ``JOB_NOT_FOUND`` (unknown id or another namespace's job), ``JOB_NOT_RESUMABLE``
        (any other job class), ``JOB_NOT_FAILED`` (the text names the current status), ``JOB_SOURCE_NOT_FOUND`` (an
        import whose archive is gone; an export starts over and a migration needs no file).  Then one compare-and-set
        ``FAILED`` to ``QUEUED`` that changes no other field.  A compare-and-set miss re-reads the job: gone is
        ``JOB_NOT_FOUND``, else ``JOB_NOT_FAILED`` naming the new status.  A store write failure of any kind is logged
        here and raised as ``JOB_STORE_WRITE_FAILED`` (fixed text, cause on ``__cause__``) with the status unchanged.
        """
        command = normalize_jobs_resume_command(command)
        job = self._get_scoped(command.job_id, caller)
        if not is_resumable(job):
            raise ServiceError(ServiceErrorKind.JOB_NOT_RESUMABLE)
        if job.status is not JobStatus.FAILED:
            raise _not_failed(job)
        # ``isfile`` answers ``False`` for a missing, replaced-by-a-directory or unreadable archive and never raises: an
        # ``OSError`` from here would bypass the ``ServiceError`` contract and could name the path.
        if isinstance(job, ImportJob) and not os.path.isfile(job.archive_path):
            raise ServiceError(ServiceErrorKind.JOB_SOURCE_NOT_FOUND)
        try:
            updated = self._store.transition(job.job_id, {JobStatus.FAILED}, JobStatus.QUEUED)
        except Exception as exc:
            logger.exception("Failed to persist the resume of job %s", job.job_id)
            raise ServiceError(ServiceErrorKind.JOB_STORE_WRITE_FAILED) from exc
        if updated is None:
            raise _not_failed(self._get_scoped(job.job_id, caller))
        return updated

    def cancel(self, command: JobsCancelCommand, caller: AuthIdentity) -> IngestJob:
        """Stop *command*'s job as far as its status allows and return it as it is after the call.

        The first matching rule wins: ``JOB_NOT_FOUND`` (unknown id or another namespace's job); a terminal job of any
        kind is returned unchanged; a job of a class that cannot be stopped (``NOT_CANCELLABLE_WHILE``) raises
        ``JOB_NOT_CANCELLABLE`` with the text of its class; ``CANCELLING`` is returned unchanged; ``PENDING`` and
        ``RUNNING`` move to ``CANCELLING`` with ``cancel_requested`` (and ``cancelled_before_start`` for ``PENDING``);
        ``QUEUED`` moves straight to ``CANCELLED`` with ``cancel_requested``, since no task ever started.  A
        compare-and-set miss re-reads the job and runs the rules once more on its new status (a job evicted meanwhile is
        ``JOB_NOT_FOUND``); after a second miss the re-read job is returned as it is.  A store write failure of any kind
        is logged here and raised as ``JOB_STORE_WRITE_FAILED`` (fixed text, cause on ``__cause__``), status unchanged.
        """
        command = normalize_jobs_cancel_command(command)
        job = self._get_scoped(command.job_id, caller)
        for _ in range(_CANCEL_ATTEMPTS):
            plan = _cancel_plan(job)
            if plan is None:
                return job
            status, fields = plan
            try:
                updated = self._store.transition(job.job_id, {job.status}, status, **fields)
            except Exception as exc:
                logger.exception("Failed to persist the cancel of job %s", job.job_id)
                raise ServiceError(ServiceErrorKind.JOB_STORE_WRITE_FAILED) from exc
            if updated is not None:
                return updated
            job = self._get_scoped(job.job_id, caller)
        return job

    def _get_scoped(self, job_id: str, caller: AuthIdentity) -> IngestJob:
        job = self._store.get(job_id)
        if job is None or job.namespace != caller.namespace:
            raise ServiceError(ServiceErrorKind.JOB_NOT_FOUND)
        return job


def _not_failed(job: IngestJob) -> ServiceError:
    """The resume conflict for a job that is not ``FAILED``; the text names its current status."""
    return ServiceError(ServiceErrorKind.JOB_NOT_FAILED, f"job is {job.status.value}; only a FAILED job can be resumed")


def _cancel_plan(job: IngestJob) -> tuple[JobStatus, dict[str, bool]] | None:
    """The status and extra fields a cancel writes for *job*, ``None`` when it is returned unchanged; raises a refusal."""
    if job.status in _TERMINAL:
        return None
    if job.status in cancel_refused_while(job):
        raise ServiceError(ServiceErrorKind.JOB_NOT_CANCELLABLE, _not_cancellable_detail(job))
    if job.status is JobStatus.CANCELLING:
        return None
    if job.status is JobStatus.QUEUED:
        return JobStatus.CANCELLED, {"cancel_requested": True}
    # PENDING or RUNNING. ``cancelled_before_start`` tells a cancel that landed before the task claimed the job (nothing
    # ran) from one the task keeps running through, for a restart that finds the job still CANCELLING.
    return JobStatus.CANCELLING, {"cancel_requested": True, "cancelled_before_start": job.status is JobStatus.PENDING}


def _not_cancellable_detail(job: IngestJob) -> str:
    return next(text for cls, text in _NOT_CANCELLABLE_DETAILS.items() if isinstance(job, cls))


def _after_cursor(jobs: list[IngestJob], cursor: str) -> int:
    """The index of the job after the one named *cursor*; the last job gives ``len(jobs)`` (an empty page)."""
    for index, job in enumerate(jobs):
        if job.job_id == cursor:
            return index + 1
    raise ServiceError(ServiceErrorKind.VALIDATION, CURSOR_STALE_DETAIL)
