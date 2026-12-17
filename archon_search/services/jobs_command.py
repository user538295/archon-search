"""``JobsListCommand``, ``JobsGetCommand``, ``JobsResumeCommand``, ``JobsCancelCommand`` and their normalisers (C1, C2).

Every interface (REST, MCP) hands the jobs service the same transport-free commands.  ``status``, ``kind`` and ``source``
are repeatable (an empty tuple means no filter); matching is case-insensitive: ``status`` is upper-cased, ``kind`` and
``source`` lower-cased, repeats are kept.  ``limit`` defaults to 50 and must be 1 to 200 (the service checks it itself,
MCP has no framework bound).

The rules run in a fixed order: ``limit``, then ``status``, ``kind``, ``source``.  Each failure is a
``ServiceError(VALIDATION)`` whose text names the allowed values and never echoes the rejected value.  The fifth rule
(the cursor) needs the filtered list, so it lives in the service.

Nothing here imports a transport (``fastapi``, ``fastmcp``, ``click``): a failure is a :class:`ServiceError`.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Final

from archon_search.jobs.model import JOB_KINDS, JOB_SOURCES, JOB_STATUSES
from archon_search.services.service_error import ServiceError, ServiceErrorKind

JOBS_DEFAULT_LIMIT: Final[int] = 50
JOBS_MIN_LIMIT: Final[int] = 1
JOBS_MAX_LIMIT: Final[int] = 200

LIMIT_OUT_OF_RANGE_DETAIL: Final[str] = f"limit must be between {JOBS_MIN_LIMIT} and {JOBS_MAX_LIMIT}"
STATUS_NOT_ALLOWED_DETAIL: Final[str] = "status must be one of: " + ", ".join(JOB_STATUSES)
KIND_NOT_ALLOWED_DETAIL: Final[str] = "kind must be one of: " + ", ".join(JOB_KINDS)
SOURCE_NOT_ALLOWED_DETAIL: Final[str] = "source must be one of: " + ", ".join(JOB_SOURCES)


@dataclass(frozen=True, slots=True)
class JobsListCommand:
    """What an adapter asks of ``JobsService.list``; REST's query names.

    ``cursor`` is the ``job_id`` of the last item of the previous page, or ``None`` for page 1.
    """

    status: tuple[str, ...] = ()
    kind: tuple[str, ...] = ()
    source: tuple[str, ...] = ()
    limit: int = JOBS_DEFAULT_LIMIT
    cursor: str | None = None


@dataclass(frozen=True, slots=True)
class JobsGetCommand:
    """What an adapter asks of ``JobsService.get``: the job id, unchanged (an unknown or empty id is not-found)."""

    job_id: str


@dataclass(frozen=True, slots=True)
class JobsResumeCommand:
    """What an adapter asks of ``JobsService.resume``: the job id, unchanged (an unknown or empty id is not-found)."""

    job_id: str


@dataclass(frozen=True, slots=True)
class JobsCancelCommand:
    """What an adapter asks of ``JobsService.cancel``: the job id, unchanged (an unknown or empty id is not-found)."""

    job_id: str


def _check_allowed(values: tuple[str, ...], allowed: tuple[str, ...], detail: str) -> None:
    if any(value not in allowed for value in values):
        raise ServiceError(ServiceErrorKind.VALIDATION, detail)


def check_jobs_limit(limit: int) -> None:
    """Raise ``ServiceError(VALIDATION)`` when *limit* is outside 1 to 200."""
    if not JOBS_MIN_LIMIT <= limit <= JOBS_MAX_LIMIT:
        raise ServiceError(ServiceErrorKind.VALIDATION, LIMIT_OUT_OF_RANGE_DETAIL)


def check_jobs_status(status: tuple[str, ...]) -> None:
    """Raise ``ServiceError(VALIDATION)`` when a (normalised) status is blank or not in ``JOB_STATUSES``."""
    _check_allowed(status, JOB_STATUSES, STATUS_NOT_ALLOWED_DETAIL)


def check_jobs_kind(kind: tuple[str, ...]) -> None:
    """Raise ``ServiceError(VALIDATION)`` when a (normalised) kind is blank or not in ``JOB_KINDS``."""
    _check_allowed(kind, JOB_KINDS, KIND_NOT_ALLOWED_DETAIL)


def check_jobs_source(source: tuple[str, ...]) -> None:
    """Raise ``ServiceError(VALIDATION)`` when a (normalised) source is blank or not in ``JOB_SOURCES``."""
    _check_allowed(source, JOB_SOURCES, SOURCE_NOT_ALLOWED_DETAIL)


# The fixed order: the one place it is written.
JOBS_LIST_RULES: Final[tuple[Callable[[JobsListCommand], None], ...]] = (
    lambda command: check_jobs_limit(command.limit),
    lambda command: check_jobs_status(command.status),
    lambda command: check_jobs_kind(command.kind),
    lambda command: check_jobs_source(command.source),
)


def normalize_jobs_list_command(command: JobsListCommand) -> JobsListCommand:
    """Return *command* with ``status`` upper-cased and ``kind``/``source`` lower-cased, after the rules, or raise."""
    normalised = replace(
        command,
        status=tuple(value.upper() for value in command.status),
        kind=tuple(value.lower() for value in command.kind),
        source=tuple(value.lower() for value in command.source),
    )
    for check in JOBS_LIST_RULES:
        check(normalised)
    return normalised


def normalize_jobs_get_command(command: JobsGetCommand) -> JobsGetCommand:
    """Return *command* unchanged: an empty or unknown id is the service's not-found answer, not a validation error."""
    return command


def normalize_jobs_resume_command(command: JobsResumeCommand) -> JobsResumeCommand:
    """Return *command* unchanged: an empty or unknown id is the service's not-found answer, not a validation error."""
    return command


def normalize_jobs_cancel_command(command: JobsCancelCommand) -> JobsCancelCommand:
    """Return *command* unchanged: an empty or unknown id is the service's not-found answer, not a validation error."""
    return command
