"""The resumable and not-cancellable job-kind rules of ``jobs/model.py`` (06-JOBCTL C3, S42)."""
from __future__ import annotations

import pytest

from archon_search.jobs.model import (
    JOB_CLASS_KINDS,
    NOT_CANCELLABLE_WHILE,
    RESUMABLE_JOB_CLASSES,
    cancel_refused_while,
    is_resumable,
)
from archon_search.types import (
    CommunityRebuildJob,
    DeleteJob,
    DescriptionJob,
    ExportJob,
    ImportJob,
    IngestJob,
    JobStatus,
    MetadataReindexJob,
    MigrationJob,
    ReindexJob,
    SyncJob,
)
from tests.test_job_store import _archon_job_kinds

#: Classes that restart after a failure, spelled out independently of the set under test.
_NOT_RESUMABLE: frozenset[type[IngestJob]] = frozenset(
    {IngestJob, ReindexJob, DeleteJob, SyncJob, MetadataReindexJob, CommunityRebuildJob, DescriptionJob}
)
#: Classes whose task reads CANCELLING (or that settle before a task starts), so a cancel is always accepted.
_CANCELLABLE: frozenset[type[IngestJob]] = frozenset({IngestJob, ReindexJob, DeleteJob, ExportJob, ImportJob})

_TERMINAL = {JobStatus.DONE, JobStatus.FAILED, JobStatus.FAILED_EXPIRED, JobStatus.CANCELLED}
_NOT_TERMINAL = frozenset(set(JobStatus) - _TERMINAL)


def _job(cls: type[IngestJob]) -> IngestJob:
    return cls(job_id="j", status=JobStatus.FAILED, created_at="t", updated_at="t")


def test_every_job_class_is_classified_for_resume_and_cancel() -> None:
    kinds = _archon_job_kinds()
    assert {IngestJob, ExportJob, MigrationJob, DescriptionJob}.issubset(kinds), "precondition: kinds collected"

    unresumable = kinds - RESUMABLE_JOB_CLASSES - _NOT_RESUMABLE
    assert not unresumable, f"unclassified for resume: {sorted(c.__name__ for c in unresumable)}"
    assert RESUMABLE_JOB_CLASSES.isdisjoint(_NOT_RESUMABLE)

    uncancel = kinds - set(NOT_CANCELLABLE_WHILE) - _CANCELLABLE
    assert not uncancel, f"unclassified for cancel: {sorted(c.__name__ for c in uncancel)}"
    assert set(NOT_CANCELLABLE_WHILE).isdisjoint(_CANCELLABLE)


def test_rule_sets_are_subsets_of_the_kind_table() -> None:
    table = {cls for cls, _ in JOB_CLASS_KINDS}
    assert RESUMABLE_JOB_CLASSES <= table
    assert set(NOT_CANCELLABLE_WHILE) <= table
    assert RESUMABLE_JOB_CLASSES == {ExportJob, ImportJob, MigrationJob}


@pytest.mark.parametrize(
    "cls", [SyncJob, DescriptionJob, CommunityRebuildJob, MetadataReindexJob], ids=lambda c: c.__name__
)
def test_not_cancellable_rule_statuses(cls: type[IngestJob]) -> None:
    """These kinds refuse every non-terminal status, QUEUED and PENDING included."""
    assert NOT_CANCELLABLE_WHILE[cls] == _NOT_TERMINAL
    assert JobStatus.PENDING in _NOT_TERMINAL and JobStatus.QUEUED in _NOT_TERMINAL  # presence anchor


def test_migration_refuses_only_running_and_cancelling() -> None:
    assert NOT_CANCELLABLE_WHILE[MigrationJob] == {JobStatus.RUNNING, JobStatus.CANCELLING}
    assert JobStatus.QUEUED not in NOT_CANCELLABLE_WHILE[MigrationJob]


def test_helpers_read_the_rules_for_a_job_instance() -> None:
    assert is_resumable(_job(ExportJob)) is True
    assert is_resumable(_job(IngestJob)) is False
    assert cancel_refused_while(_job(MigrationJob)) == {JobStatus.RUNNING, JobStatus.CANCELLING}
    assert cancel_refused_while(_job(ImportJob)) == frozenset()
