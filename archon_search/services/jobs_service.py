"""``JobsService``: the one implementation of a jobs list and a single-job read that every interface shares (C1).

REST and MCP build a :class:`JobsListCommand` or :class:`JobsGetCommand`, call :meth:`JobsService.list` or
:meth:`JobsService.get` with the resolved caller and render the outcome.  The service holds only the job store, records
no telemetry and logs nothing; every failure is a :class:`ServiceError`.

``list`` and ``get`` are plain synchronous methods: the store reads are synchronous and the flow has no ``await``, so on
the one event-loop thread nothing runs between the single ``store.list()`` copy and the page built from it.

Nothing here imports a transport (``fastapi``, ``fastmcp``, ``click``, ``httpx``): ADR 20 rule 1.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from archon_search.jobs.model import KIND_FILTER_CLASSES
from archon_search.services.jobs_command import (
    JobsGetCommand,
    JobsListCommand,
    normalize_jobs_get_command,
    normalize_jobs_list_command,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind

if TYPE_CHECKING:
    from archon_search.jobs.store import JobStore
    from archon_search.services.authz import AuthIdentity
    from archon_search.types import IngestJob

#: Rule 5, the cursor: its text never echoes the rejected value.
CURSOR_STALE_DETAIL: Final[str] = "cursor does not match a job in this listing; restart the listing without a cursor"


@dataclass(frozen=True, slots=True)
class JobsListOutcome:
    """What a list leaves the adapter with: the page of domain jobs, the next cursor and the total before paging."""

    items: list[IngestJob]
    next_cursor: str | None
    total: int


class JobsService:
    """Reads jobs for a resolved caller.  One class and one code path; each adapter builds its own instance."""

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
        command = normalize_jobs_get_command(command)
        job = self._store.get(command.job_id)
        if job is None or job.namespace != caller.namespace:
            raise ServiceError(ServiceErrorKind.JOB_NOT_FOUND)
        return job


def _after_cursor(jobs: list[IngestJob], cursor: str) -> int:
    """The index of the job after the one named *cursor*; the last job gives ``len(jobs)`` (an empty page)."""
    for index, job in enumerate(jobs):
        if job.job_id == cursor:
            return index + 1
    raise ServiceError(ServiceErrorKind.VALIDATION, CURSOR_STALE_DETAIL)
