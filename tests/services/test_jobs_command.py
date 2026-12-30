"""Tests for the jobs command, its normalisers and the C2 validation rules."""
from __future__ import annotations

import dataclasses

import pytest

from archon_search.jobs.model import JOB_KINDS, JOB_SOURCES, JOB_STATUSES
from archon_search.services.jobs_command import (
    KIND_NOT_ALLOWED_DETAIL,
    SOURCE_NOT_ALLOWED_DETAIL,
    STATUS_NOT_ALLOWED_DETAIL,
    JobsGetCommand,
    JobsListCommand,
    normalize_jobs_get_command,
    normalize_jobs_list_command,
)
from archon_search.services.list_limits import (
    LIMIT_OUT_OF_RANGE_DETAIL,
    LIST_DEFAULT_LIMIT,
    LIST_MAX_LIMIT,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind

SENTINEL = "SENTINEL-do-not-echo-9f3a"


def _reject(**fields: object) -> ServiceError:
    with pytest.raises(ServiceError) as caught:
        normalize_jobs_list_command(JobsListCommand(**fields))  # type: ignore[arg-type]
    assert caught.value.kind is ServiceErrorKind.VALIDATION
    return caught.value


def test_defaults_and_frozen_slots() -> None:
    command = JobsListCommand()
    assert (command.status, command.kind, command.source, command.cursor) == ((), (), (), None)
    assert command.limit == LIST_DEFAULT_LIMIT == 50
    assert LIST_MAX_LIMIT == 200
    with pytest.raises(dataclasses.FrozenInstanceError):
        command.limit = 1  # type: ignore[misc]
    assert not hasattr(command, "__dict__")
    assert not hasattr(JobsGetCommand("x"), "__dict__")


def test_normaliser_is_case_insensitive_and_keeps_repeats() -> None:
    command = JobsListCommand(
        status=("running", "Running", "DONE"), kind=("Export", "EXPORT", "ingest"), source=("USER", "user"), cursor="abc"
    )
    normalised = normalize_jobs_list_command(command)
    assert normalised.status == ("RUNNING", "RUNNING", "DONE")
    assert normalised.kind == ("export", "export", "ingest")
    assert normalised.source == ("user", "user")
    assert normalised.cursor == "abc"
    assert normalised.limit == 50


def test_get_normaliser_returns_the_command_unchanged() -> None:
    command = JobsGetCommand(job_id="")
    assert normalize_jobs_get_command(command) == command


@pytest.mark.parametrize("limit", [1, 50, 200])
def test_valid_command_passes_every_boundary(limit: int) -> None:
    assert normalize_jobs_list_command(JobsListCommand(limit=limit)).limit == limit


@pytest.mark.parametrize("limit", [0, 201, -1])
def test_each_rule_rejects_with_its_text_naming_the_allowed_values_limit_rule(limit: int) -> None:
    assert _reject(limit=limit).detail == LIMIT_OUT_OF_RANGE_DETAIL == "limit must be between 1 and 200"


@pytest.mark.parametrize(
    ("field", "bad", "detail"),
    [
        ("status", "bogus", STATUS_NOT_ALLOWED_DETAIL),
        ("status", "", STATUS_NOT_ALLOWED_DETAIL),
        ("status", " ", STATUS_NOT_ALLOWED_DETAIL),
        ("status", " DONE", STATUS_NOT_ALLOWED_DETAIL),
        ("kind", "bogus", KIND_NOT_ALLOWED_DETAIL),
        ("kind", "", KIND_NOT_ALLOWED_DETAIL),
        ("source", "bogus", SOURCE_NOT_ALLOWED_DETAIL),
        ("source", "", SOURCE_NOT_ALLOWED_DETAIL),
    ],
)
def test_each_rule_rejects_unknown_and_blank_alone_and_beside_a_valid_value(field: str, bad: str, detail: str) -> None:
    valid = {"status": "DONE", "kind": "ingest", "source": "user"}[field]
    assert _reject(**{field: (bad,)}).detail == detail
    assert _reject(**{field: (valid, bad)}).detail == detail
    assert _reject(**{field: (bad, valid)}).detail == detail


def test_texts_are_built_from_the_tuples_and_pinned_byte_for_byte() -> None:
    assert STATUS_NOT_ALLOWED_DETAIL == "status must be one of: " + ", ".join(JOB_STATUSES)
    assert KIND_NOT_ALLOWED_DETAIL == "kind must be one of: " + ", ".join(JOB_KINDS)
    assert SOURCE_NOT_ALLOWED_DETAIL == "source must be one of: " + ", ".join(JOB_SOURCES)
    assert STATUS_NOT_ALLOWED_DETAIL == (
        "status must be one of: PENDING, QUEUED, RUNNING, DONE, FAILED, FAILED_EXPIRED, CANCELLED, CANCELLING"
    )
    assert KIND_NOT_ALLOWED_DETAIL == (
        "kind must be one of: ingest, reindex, delete, export, import, migration, community_rebuild, sync, "
        "metadata_reindex, description"
    )
    assert SOURCE_NOT_ALLOWED_DETAIL == "source must be one of: user, backup, maintenance"


def test_every_allowed_value_is_accepted() -> None:
    normalised = normalize_jobs_list_command(
        JobsListCommand(status=JOB_STATUSES, kind=JOB_KINDS, source=JOB_SOURCES)
    )
    assert normalised.status == JOB_STATUSES
    assert normalised.kind == JOB_KINDS
    assert normalised.source == JOB_SOURCES


def test_the_first_failing_rule_in_the_fixed_order_wins() -> None:
    bad = {"status": ("bogus",), "kind": ("bogus",), "source": ("bogus",)}
    assert _reject(limit=0, **bad).detail == LIMIT_OUT_OF_RANGE_DETAIL
    assert _reject(**bad).detail == STATUS_NOT_ALLOWED_DETAIL
    assert _reject(kind=("bogus",), source=("bogus",)).detail == KIND_NOT_ALLOWED_DETAIL
    assert _reject(source=("bogus",)).detail == SOURCE_NOT_ALLOWED_DETAIL


@pytest.mark.parametrize("field", ["status", "kind", "source"])
@pytest.mark.parametrize("position", ["alone", "after_valid", "before_valid"])
def test_a_rejected_value_is_never_echoed(field: str, position: str) -> None:
    valid = {"status": "DONE", "kind": "ingest", "source": "user"}[field]
    values = {"alone": (SENTINEL,), "after_valid": (valid, SENTINEL), "before_valid": (SENTINEL, valid)}[position]
    error = _reject(**{field: values})
    for text in (error.detail, str(error), repr(error)):
        assert SENTINEL.casefold() not in text.casefold()


@pytest.mark.parametrize("cursor", [SENTINEL, ""])
def test_a_cursor_is_not_checked_or_changed_by_the_command(cursor: str) -> None:
    assert normalize_jobs_list_command(JobsListCommand(cursor=cursor)).cursor == cursor
