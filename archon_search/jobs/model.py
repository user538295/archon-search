"""Job domain model — re-exports from types, the job vocabulary and the default store path.

Vocabulary (C3): ``JOB_CLASS_KINDS`` is the one ordered class-to-kind table (``_job_type`` and
``KIND_FILTER_CLASSES`` derive from it; the base ``IngestJob`` is last, so it is the fallback), and
``JOB_KINDS``, ``JOB_STATUSES`` and ``JOB_SOURCES`` are the allowed filter values. A job class missing
from the table is caught by a guard test, not at import time (``store.py`` imports this module).

Kind rules (06-JOBCTL C3): ``RESUMABLE_JOB_CLASSES`` are the classes a ``FAILED`` job may restart as, and
``NOT_CANCELLABLE_WHILE`` maps a class whose task cannot be interrupted to the statuses in which a cancel is
refused. The refusal texts belong to the service (this module must not import ``services/``).

Path resolution (C9 Task 2.4): the jobs JSON file location is resolved lazily
via ``get_jobs_file()`` on every call so ``ARCHON_SEARCH_DATA_DIR`` (the
container-friendly base data dir) redirects the jobs file. No module-level
capture of the env var: a stale binding would break tests that flip the env
after import and the container bootstrap where the env is set after the
package is loaded.
"""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from archon_search.paths import get_data_dir
from archon_search.types import (
    CommunityRebuildJob,
    DeleteJob,
    DescriptionJob,
    ExportJob,
    ImportJob,
    IngestJob,
    JobKind,
    JobStatus,
    MetadataReindexJob,
    MigrationJob,
    ReindexJob,
    SyncJob,
)


def get_jobs_file() -> Path:
    """Return the jobs JSON file path, resolved fresh on every call.

    Always derived from ``get_data_dir()``; there is no per-path env var
    override (deliberately scoped to ``ARCHON_SEARCH_DATA_DIR`` only — see
    the Phase 2 env-var-scope note in the C9 plan).
    """
    return get_data_dir() / "archon-search-jobs.json"


#: Job class -> ``job_type`` string, in match order (a subclass before its base; ``IngestJob`` last = the fallback).
JOB_CLASS_KINDS: tuple[tuple[type[IngestJob], str], ...] = (
    (MigrationJob, "migration"),
    (ExportJob, "export"),
    (ImportJob, "import"),
    (ReindexJob, "reindex"),
    (DeleteJob, "delete"),
    (CommunityRebuildJob, "community_rebuild"),
    (SyncJob, JobKind.sync.value),
    (MetadataReindexJob, JobKind.metadata_reindex.value),
    (DescriptionJob, "description"),
    (IngestJob, "ingest"),
)

#: ``kind`` filter value -> the exact job class it matches (the reverse of ``JOB_CLASS_KINDS``).
KIND_FILTER_CLASSES: dict[str, type[IngestJob]] = {kind: cls for cls, kind in JOB_CLASS_KINDS}

#: Job classes a ``FAILED`` job can be resumed as (an import continues, an export and a migration start over).
RESUMABLE_JOB_CLASSES: frozenset[type[IngestJob]] = frozenset({ExportJob, ImportJob, MigrationJob})

_NOT_FINISHED: frozenset[JobStatus] = frozenset(
    {JobStatus.PENDING, JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.CANCELLING}
)

#: Job class -> the statuses in which a cancel is refused, because nothing can interrupt the task. Sync,
#: description, community-rebuild and metadata-reindex tasks never read ``CANCELLING``: refused until finished.
#: A migration is refused only while it runs; a ``QUEUED`` (resumed, never started) one cancels straight away.
NOT_CANCELLABLE_WHILE: Mapping[type[IngestJob], frozenset[JobStatus]] = {
    SyncJob: _NOT_FINISHED,
    DescriptionJob: _NOT_FINISHED,
    CommunityRebuildJob: _NOT_FINISHED,
    MetadataReindexJob: _NOT_FINISHED,
    MigrationJob: frozenset({JobStatus.RUNNING, JobStatus.CANCELLING}),
}


def is_resumable(job: IngestJob) -> bool:
    """True when *job* is of a class that can restart after a failure (the status is not checked)."""
    return isinstance(job, tuple(RESUMABLE_JOB_CLASSES))


def cancel_refused_while(job: IngestJob) -> frozenset[JobStatus]:
    """The statuses in which a cancel of *job* is refused; empty for a class that can always be cancelled."""
    for cls, statuses in NOT_CANCELLABLE_WHILE.items():
        if isinstance(job, cls):
            return statuses
    return frozenset()


#: Allowed ``kind`` filter values, in the display order of the validation message.
JOB_KINDS: tuple[str, ...] = (
    "ingest",
    "reindex",
    "delete",
    "export",
    "import",
    "migration",
    "community_rebuild",
    "sync",
    "metadata_reindex",
    "description",
)

#: Allowed ``status`` filter values, in ``JobStatus`` order.
JOB_STATUSES: tuple[str, ...] = tuple(status.value for status in JobStatus)

#: Allowed ``source`` filter values, in the display order of the validation message; a test pins the set to
#: ``VALID_INGEST_SOURCES`` (``types.py`` owns it).
JOB_SOURCES: tuple[str, ...] = ("user", "backup", "maintenance")


def _job_type(job: IngestJob) -> str:
    """Return the canonical job_type string: the kind of the first ``JOB_CLASS_KINDS`` entry *job* is an instance of."""
    return next((kind for cls, kind in JOB_CLASS_KINDS if isinstance(job, cls)), "ingest")


def job_to_dict(job: IngestJob) -> dict:
    """Serialize an IngestJob to a plain dict for JSON responses.

    Base ``IngestJob`` fields (``source``, ``source_path``, ``collection``,
    ``retry_count``) are accessed directly since D5-BE-7 moved them to the
    base class. Subclass-specific fields that remain on subclasses only are
    surfaced via :func:`getattr`:

    - D2-1.4: ``output_path``, ``archive_path`` (``ExportJob`` / ``ImportJob``)
    - D3: ``kind``, ``migrations_applied``, ``backup_confirmed`` (``MigrationJob``)
    """
    k = getattr(job, "kind", None)
    return {
        "job_id": job.job_id,
        "status": job.status.value,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "result": job.result,
        "error": job.error,
        "namespace": job.namespace,
        "progress": job.progress,
        "source": job.source,
        "source_path": job.source_path,
        "collection": job.collection,
        "retry_count": job.retry_count,
        "output_path": getattr(job, "output_path", None),
        "archive_path": getattr(job, "archive_path", None),
        "kind": k.value if k is not None else None,
        "migrations_applied": getattr(job, "migrations_applied", None),
        "backup_confirmed": getattr(job, "backup_confirmed", None),
        "job_type": _job_type(job),
    }


__all__ = [
    "JOB_CLASS_KINDS",
    "JOB_KINDS",
    "JOB_SOURCES",
    "JOB_STATUSES",
    "KIND_FILTER_CLASSES",
    "NOT_CANCELLABLE_WHILE",
    "RESUMABLE_JOB_CLASSES",
    "IngestJob",
    "JobStatus",
    "cancel_refused_while",
    "get_jobs_file",
    "is_resumable",
    "job_to_dict",
]
