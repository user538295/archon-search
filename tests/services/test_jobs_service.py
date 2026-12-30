"""``JobsService.list`` and ``JobsService.get`` on a store fake (unit): namespace scoping, filters, order, total, cursor, one read."""
from __future__ import annotations

import dataclasses
import inspect
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from archon_search.jobs.model import JOB_CLASS_KINDS, JOB_KINDS, NOT_CANCELLABLE_WHILE
from archon_search.jobs.store import JobStore
from archon_search.services.authz import AuthIdentity
from archon_search.services.jobs_command import (
    KIND_NOT_ALLOWED_DETAIL,
    SOURCE_NOT_ALLOWED_DETAIL,
    STATUS_NOT_ALLOWED_DETAIL,
    JobsCancelCommand,
    JobsGetCommand,
    JobsListCommand,
    JobsResumeCommand,
    normalize_jobs_cancel_command,
    normalize_jobs_resume_command,
)
from archon_search.services.jobs_service import (
    CURSOR_STALE_DETAIL,
    JobsListOutcome,
    JobsService,
)
from archon_search.services.list_limits import LIMIT_OUT_OF_RANGE_DETAIL
from archon_search.services.service_error import (
    COMMUNITY_REBUILD_JOB_NOT_CANCELLABLE_DETAIL,
    DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL,
    JOB_NOT_FOUND_DETAIL,
    JOB_NOT_RESUMABLE_DETAIL,
    JOB_SOURCE_NOT_FOUND_DETAIL,
    METADATA_REINDEX_JOB_NOT_CANCELLABLE_DETAIL,
    MIGRATION_JOB_NOT_CANCELLABLE_DETAIL,
    REST_INTERNAL_ERROR_DETAIL,
    SYNC_JOB_NOT_CANCELLABLE_DETAIL,
    ServiceError,
    ServiceErrorKind,
)
from archon_search.types import (
    CommunityRebuildJob,
    DescriptionJob,
    ExportJob,
    ImportJob,
    IngestJob,
    JobStatus,
    MetadataReindexJob,
    MigrationJob,
    MigrationKind,
    SyncJob,
)
from tests._job_store_faults import (
    JOB_WRITE_FAILURES,
    assert_error_logged_with_traceback,
    failing_job_writes,
)

SENTINEL = "SENTINEL-do-not-echo-9f3a"
ALICE = AuthIdentity(namespace="alice", admin=False)
BOB = AuthIdentity(namespace="bob", admin=False)
_EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


def _job(
    job_id: str,
    *,
    minute: int = 0,
    namespace: str = "alice",
    status: JobStatus = JobStatus.DONE,
    cls: type[IngestJob] = IngestJob,
    source: str = "user",
) -> IngestJob:
    stamp = (_EPOCH + timedelta(minutes=minute)).isoformat()
    job = cls.__new__(cls)  # subclasses have required fields of their own; the service reads only the base ones
    for name, value in (
        ("job_id", job_id),
        ("status", status),
        ("created_at", stamp),
        ("updated_at", stamp),
        ("namespace", namespace),
        ("source", source),
    ):
        object.__setattr__(job, name, value)
    return job


class FakeStore:
    """A job store fake that counts reads and records the copy ``list()`` hands out."""

    def __init__(self, jobs: list[IngestJob]) -> None:
        self.jobs = jobs
        self.list_calls = 0
        self.get_calls = 0
        self.copies: list[list[IngestJob]] = []

    def list(self) -> list[IngestJob]:
        self.list_calls += 1
        copy = list(self.jobs)
        self.copies.append(copy)
        return copy

    def get(self, job_id: str) -> IngestJob | None:
        self.get_calls += 1
        return next((j for j in self.jobs if j.job_id == job_id), None)


def _service(jobs: list[IngestJob]) -> tuple[JobsService, FakeStore]:
    store = FakeStore(jobs)
    return JobsService(store), store  # type: ignore[arg-type]


def _ids(outcome: JobsListOutcome) -> list[str]:
    return [job.job_id for job in outcome.items]


def _reject(service: JobsService, command: JobsListCommand, caller: AuthIdentity = ALICE) -> ServiceError:
    with pytest.raises(ServiceError) as caught:
        service.list(command, caller)
    return caught.value


def test_list_is_newest_first_counts_total_before_paging_and_returns_the_next_cursor() -> None:
    service, _ = _service([_job("j1", minute=1), _job("j3", minute=3), _job("j2", minute=2), _job("j4", minute=4)])

    first = service.list(JobsListCommand(limit=3), ALICE)
    assert _ids(first) == ["j4", "j3", "j2"]
    assert first.total == 4
    assert first.next_cursor == "j2"

    second = service.list(JobsListCommand(limit=3, cursor=first.next_cursor), ALICE)
    assert _ids(second) == ["j1"]
    assert second.total == 4
    assert second.next_cursor is None


def test_list_keeps_store_order_for_equal_created_at_and_a_new_job_never_shifts_later_pages() -> None:
    service, store = _service([_job("a", minute=5), _job("b", minute=5), _job("c", minute=5)])
    first = service.list(JobsListCommand(limit=1), ALICE)
    assert _ids(first) == ["a"]
    store.jobs.append(_job("new", minute=9))
    second = service.list(JobsListCommand(limit=1, cursor=first.next_cursor), ALICE)
    assert _ids(second) == ["b"]


def test_list_with_no_jobs_is_an_empty_outcome() -> None:
    service, _ = _service([])
    outcome = service.list(JobsListCommand(), ALICE)
    assert (outcome.items, outcome.next_cursor, outcome.total) == ([], None, 0)


def test_list_scopes_to_the_callers_namespace_and_other_namespaces_never_count() -> None:
    service, _ = _service(
        [_job("a1", minute=1), _job("b1", minute=2, namespace="bob"), _job("a2", minute=3), _job("b2", minute=4, namespace="bob")]
    )
    alice = service.list(JobsListCommand(), ALICE)
    assert _ids(alice) == ["a2", "a1"]
    assert alice.total == 2
    assert _ids(service.list(JobsListCommand(), BOB)) == ["b2", "b1"]

    error = _reject(service, JobsListCommand(cursor="b1"))
    assert error.kind is ServiceErrorKind.VALIDATION
    assert error.detail == CURSOR_STALE_DETAIL


def test_list_filters_or_within_a_filter_and_and_across_filters() -> None:
    service, _ = _service(
        [
            _job("run-user", minute=1, status=JobStatus.RUNNING),
            _job("done-user", minute=2, status=JobStatus.DONE),
            _job("failed-backup", minute=3, status=JobStatus.FAILED, source="backup"),
            _job("run-backup", minute=4, status=JobStatus.RUNNING, source="backup"),
        ]
    )
    both = service.list(JobsListCommand(status=("RUNNING", "FAILED")), ALICE)
    assert _ids(both) == ["run-backup", "failed-backup", "run-user"]
    assert both.total == 3
    narrowed = service.list(JobsListCommand(status=("running", "failed"), source=("backup",)), ALICE)
    assert _ids(narrowed) == ["run-backup", "failed-backup"]
    sources = service.list(JobsListCommand(source=("BACKUP", "user")), ALICE)
    assert sources.total == 4
    assert service.list(JobsListCommand(source=("maintenance",)), ALICE).total == 0


def test_kind_ingest_matches_only_plain_ingest_jobs_and_every_kind_filters() -> None:
    jobs = [_job(f"job-{kind}", minute=minute, cls=cls) for minute, (cls, kind) in enumerate(JOB_CLASS_KINDS)]
    service, _ = _service(jobs)
    assert len(JOB_KINDS) == len(JOB_CLASS_KINDS) == 10

    assert _ids(service.list(JobsListCommand(kind=("ingest",)), ALICE)) == ["job-ingest"]
    for _, kind in JOB_CLASS_KINDS:
        outcome = service.list(JobsListCommand(kind=(kind,)), ALICE)
        assert _ids(outcome) == [f"job-{kind}"], kind
        assert outcome.total == 1
    two = service.list(JobsListCommand(kind=("Community_Rebuild", "metadata_reindex")), ALICE)
    assert sorted(_ids(two)) == ["job-community_rebuild", "job-metadata_reindex"]


def test_a_subclass_of_a_known_class_matches_no_filter_but_its_exact_class() -> None:
    class CustomExport(ExportJob):
        pass

    custom = _job("custom", cls=CustomExport)
    service, _ = _service([custom])
    assert service.list(JobsListCommand(kind=("export",)), ALICE).total == 0
    assert service.list(JobsListCommand(), ALICE).total == 1


def test_cursor_failures_share_one_text_and_the_last_item_cursor_is_found() -> None:
    service, store = _service(
        [
            _job("old-run", minute=1, status=JobStatus.RUNNING),
            _job("mid-done", minute=2),
            _job("new-run", minute=3, status=JobStatus.RUNNING),
            _job("foreign", minute=4, namespace="bob"),
        ]
    )
    stale = [
        JobsListCommand(cursor="unknown"),
        JobsListCommand(cursor=""),
        JobsListCommand(cursor="mid-done", status=("RUNNING",)),  # filtered out
        JobsListCommand(cursor="foreign"),  # another namespace's
    ]
    for command in stale:
        error = _reject(service, command)
        assert error.kind is ServiceErrorKind.VALIDATION
        assert error.detail == CURSOR_STALE_DETAIL
    assert CURSOR_STALE_DETAIL == "cursor does not match a job in this listing; restart the listing without a cursor"

    last = service.list(JobsListCommand(cursor="old-run"), ALICE)
    assert (last.items, last.next_cursor) == ([], None)
    assert last.total == 3

    # paging status=RUNNING while the cursor's job finishes: the cursor is stale, never page 1
    page = service.list(JobsListCommand(status=("RUNNING",), limit=1), ALICE)
    assert page.next_cursor == "new-run"
    store.jobs[2] = _job("new-run", minute=3, status=JobStatus.DONE)
    error = _reject(service, JobsListCommand(status=("RUNNING",), limit=1, cursor=page.next_cursor))
    assert error.detail == CURSOR_STALE_DETAIL

    # a job gone from the store (evicted, restart) is stale too
    del store.jobs[0]
    assert _reject(service, JobsListCommand(cursor="old-run")).detail == CURSOR_STALE_DETAIL


def test_list_rejects_a_bad_limit_filter_before_reading_the_store() -> None:
    service, store = _service([_job("a")])
    for command in (JobsListCommand(limit=0), JobsListCommand(status=("nope",)), JobsListCommand(kind=("",)), JobsListCommand(source=("x",))):
        assert _reject(service, command).kind is ServiceErrorKind.VALIDATION
    assert store.list_calls == 0


def test_get_answers_the_same_job_not_found_for_unknown_and_foreign_ids() -> None:
    mine, theirs = _job("mine"), _job("theirs", namespace="bob")
    service, _ = _service([mine, theirs])

    assert service.get(JobsGetCommand("mine"), ALICE) is mine
    errors = []
    for job_id in ("unknown", "theirs", ""):
        with pytest.raises(ServiceError) as caught:
            service.get(JobsGetCommand(job_id), ALICE)
        errors.append(caught.value)
    assert {(e.kind, e.code, e.detail) for e in errors} == {
        (ServiceErrorKind.JOB_NOT_FOUND, "not_found", JOB_NOT_FOUND_DETAIL)
    }


class _TrackedCopy(list):  # type: ignore[type-arg]
    """The copy ``list()`` hands out; it records that it is iterated."""

    iterated = False

    def __iter__(self):  # type: ignore[no-untyped-def]
        self.iterated = True
        return super().__iter__()


def test_list_reads_the_store_once_and_only_from_that_copy() -> None:
    service, store = _service([_job("a", minute=1), _job("b", minute=2), _job("c", minute=3)])
    copy = _TrackedCopy(store.jobs)
    store.list = lambda: (setattr(store, "list_calls", store.list_calls + 1), copy)[1]  # type: ignore[method-assign]
    # the store's own list drifts after the copy is handed out; only the copy may feed the outcome
    store.jobs.append(_job("late", minute=9))

    outcome = service.list(JobsListCommand(limit=2), ALICE)
    assert store.list_calls == 1
    assert copy.iterated
    assert _ids(outcome) == ["c", "b"]
    assert "late" not in _ids(outcome)
    assert store.get_calls == 0

    service.get(JobsGetCommand("a"), ALICE)
    assert (store.get_calls, store.list_calls) == (1, 1)


def test_the_page_boundary_gives_no_next_cursor_when_exactly_limit_jobs_remain() -> None:
    service, _ = _service([_job(f"j{i}", minute=i) for i in range(4)])
    exact = service.list(JobsListCommand(limit=4), ALICE)
    assert len(exact.items) == 4
    assert exact.next_cursor is None
    assert service.list(JobsListCommand(limit=3), ALICE).next_cursor == "j1"


def test_paging_inside_a_filtered_listing_counts_the_filtered_total_on_every_page() -> None:
    service, _ = _service(
        [_job(f"r{i}", minute=2 * i, status=JobStatus.RUNNING) for i in range(3)]
        + [_job(f"d{i}", minute=2 * i + 1) for i in range(3)]
    )
    first = service.list(JobsListCommand(status=("RUNNING",), limit=2), ALICE)
    assert (_ids(first), first.total, first.next_cursor) == (["r2", "r1"], 3, "r1")
    second = service.list(JobsListCommand(status=("RUNNING",), limit=2, cursor=first.next_cursor), ALICE)
    assert (_ids(second), second.total, second.next_cursor) == (["r0"], 3, None)
    none = service.list(JobsListCommand(kind=("export",)), ALICE)
    assert (none.items, none.next_cursor, none.total) == ([], None, 0)


def test_the_cursor_rule_runs_after_limit_status_kind_and_source() -> None:
    service, _ = _service([_job("a")])
    assert _reject(service, JobsListCommand(limit=0, cursor="gone")).detail == LIMIT_OUT_OF_RANGE_DETAIL
    assert _reject(service, JobsListCommand(status=("x",), cursor="gone")).detail == STATUS_NOT_ALLOWED_DETAIL
    assert _reject(service, JobsListCommand(kind=("x",), cursor="gone")).detail == KIND_NOT_ALLOWED_DETAIL
    assert _reject(service, JobsListCommand(source=("x",), cursor="gone")).detail == SOURCE_NOT_ALLOWED_DETAIL


def test_list_and_get_are_plain_synchronous_methods() -> None:
    assert not inspect.iscoroutinefunction(JobsService.list)
    assert not inspect.iscoroutinefunction(JobsService.get)


def test_service_records_no_telemetry_and_never_logs_a_rejected_value(caplog: pytest.LogCaptureFixture) -> None:
    service, _ = _service([_job("a")])
    assert list(inspect.signature(JobsService.__init__).parameters) == ["self", "store"]

    commands = [
        JobsListCommand(status=(SENTINEL,)),
        JobsListCommand(kind=(SENTINEL,)),
        JobsListCommand(source=(SENTINEL,)),
        JobsListCommand(cursor=SENTINEL),
    ]
    with caplog.at_level(logging.DEBUG):
        for command in commands:
            error = _reject(service, command)
            assert SENTINEL.lower() not in error.detail.lower()
            assert SENTINEL not in repr(error)
    with caplog.at_level(logging.DEBUG), pytest.raises(ServiceError) as caught:
        service.get(JobsGetCommand(SENTINEL), ALICE)
    assert SENTINEL not in caught.value.detail
    assert caplog.records == []


# ---------------------------------------------------------------------------------------------------------------------
# resume (BE-3)
# ---------------------------------------------------------------------------------------------------------------------

_SERVICE_LOGGER = "archon_search.services.jobs_service"
_OTHER_STATUSES = [status for status in JobStatus if status is not JobStatus.FAILED]


def _real_store(tmp_path: Path) -> JobStore:
    return JobStore(path=tmp_path / "jobs.json")


def _failed(store: JobStore, job: IngestJob, **fields: object) -> IngestJob:
    return store.update(job.job_id, status=JobStatus.FAILED, **fields)


def _export(store: JobStore, tmp_path: Path, namespace: str = "alice") -> ExportJob:
    return store.create_export("docs", str(tmp_path / "out.tar.gz"), str(tmp_path / ".export.tmp"), namespace=namespace)


def _import(store: JobStore, tmp_path: Path, *, archive: bool = True, namespace: str = "alice") -> ImportJob:
    archive_path = tmp_path / "in.tar.gz"
    if archive:
        archive_path.write_bytes(b"x")
    return store.create_import("docs", str(archive_path), False, False, "fail", namespace=namespace)


def _migration(store: JobStore, namespace: str = "alice") -> MigrationJob:
    return store.create_migration("docs", MigrationKind.IN_PLACE, None, namespace=namespace)


def _resume(service: JobsService, job: IngestJob, caller: AuthIdentity = ALICE) -> IngestJob:
    return service.resume(JobsResumeCommand(job.job_id), caller)


def _resume_error(service: JobsService, job_id: str, caller: AuthIdentity = ALICE) -> ServiceError:
    with pytest.raises(ServiceError) as caught:
        service.resume(JobsResumeCommand(job_id), caller)
    return caught.value


@pytest.mark.parametrize("progress", [None, {"processed": 3, "total": 9, "phase": "exporting"}])
def test_resume_failed_export_with_and_without_progress_and_no_tmp_file_is_queued(
    tmp_path: Path, progress: dict | None
) -> None:
    store = _real_store(tmp_path)
    export = _failed(store, _export(store, tmp_path), progress=progress)
    assert not Path(export.tmp_path).exists()  # type: ignore[attr-defined]

    resumed = _resume(JobsService(store), export)

    assert resumed.status is JobStatus.QUEUED
    assert resumed.job_id == export.job_id
    assert store.get(export.job_id).status is JobStatus.QUEUED  # type: ignore[union-attr]


def test_resume_failed_migration_and_import_with_its_archive_are_queued(tmp_path: Path) -> None:
    store = _real_store(tmp_path)
    migration = _failed(store, _migration(store))
    imported = _failed(store, _import(store, tmp_path))
    service = JobsService(store)

    assert _resume(service, migration).status is JobStatus.QUEUED
    assert _resume(service, imported).status is JobStatus.QUEUED


def test_resume_source_check_is_for_imports_only(tmp_path: Path) -> None:
    store = _real_store(tmp_path)
    imported = _failed(store, _import(store, tmp_path, archive=False))
    service = JobsService(store)

    error = _resume_error(service, imported.job_id)

    assert error.kind is ServiceErrorKind.JOB_SOURCE_NOT_FOUND
    assert error.detail == JOB_SOURCE_NOT_FOUND_DETAIL == "source archive not found; cannot resume"
    assert store.get(imported.job_id).status is JobStatus.FAILED  # type: ignore[union-attr]


def test_resume_import_whose_archive_path_is_a_directory_is_source_not_found(tmp_path: Path) -> None:
    store = _real_store(tmp_path)
    imported = _failed(store, _import(store, tmp_path, archive=False))
    (tmp_path / "in.tar.gz").mkdir()  # the archive was replaced by a directory: nothing an import could read
    service = JobsService(store)

    error = _resume_error(service, imported.job_id)

    assert error.kind is ServiceErrorKind.JOB_SOURCE_NOT_FOUND
    assert store.get(imported.job_id).status is JobStatus.FAILED  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda s, t: s.create("docs"), id="ingest"),
        pytest.param(lambda s, t: s.create_reindex("docs"), id="reindex"),
        pytest.param(lambda s, t: s.create_sync(), id="sync"),
        pytest.param(lambda s, t: s.create_description("docs"), id="description"),
        pytest.param(lambda s, t: s.create_community_rebuild("docs"), id="community_rebuild"),
        pytest.param(lambda s, t: s.create_metadata_reindex("docs"), id="metadata_reindex"),
    ],
)
def test_resume_kind_check_runs_before_status_check(tmp_path: Path, build: Callable[[JobStore, Path], IngestJob]) -> None:
    store = _real_store(tmp_path)
    job = build(store, tmp_path)
    store.update(job.job_id, status=JobStatus.RUNNING, namespace="alice")
    service = JobsService(store)

    running = _resume_error(service, job.job_id)
    store.update(job.job_id, status=JobStatus.FAILED)
    failed = _resume_error(service, job.job_id)

    for error in (running, failed):
        assert error.kind is ServiceErrorKind.JOB_NOT_RESUMABLE
        assert error.detail == JOB_NOT_RESUMABLE_DETAIL


_BULK_BUILDERS = {
    "export": lambda store, tmp_path: _export(store, tmp_path),
    "import": lambda store, tmp_path: _import(store, tmp_path),
    "migration": lambda store, tmp_path: _migration(store),
}


@pytest.mark.parametrize("status", _OTHER_STATUSES)
@pytest.mark.parametrize("kind", sorted(_BULK_BUILDERS))
def test_resume_every_non_failed_status_names_the_status_and_leaves_the_job_unchanged(
    tmp_path: Path, kind: str, status: JobStatus
) -> None:
    store = _real_store(tmp_path)
    job = _BULK_BUILDERS[kind](store, tmp_path)
    before = store.update(job.job_id, status=status)

    error = _resume_error(JobsService(store), job.job_id)

    assert error.kind is ServiceErrorKind.JOB_NOT_FAILED
    assert error.detail == f"job is {status.value}; only a FAILED job can be resumed"
    assert store.get(job.job_id) == before


def test_resume_reports_the_first_failing_rule(tmp_path: Path) -> None:
    store = _real_store(tmp_path)
    service = JobsService(store)
    # foreign namespace + not resumable + not FAILED + source missing: not found wins
    foreign_ingest = store.create(namespace="bob", collection="docs")
    assert _resume_error(service, foreign_ingest.job_id).kind is ServiceErrorKind.JOB_NOT_FOUND
    # not resumable + not FAILED: the kind wins
    ingest = store.create(namespace="alice")
    assert _resume_error(service, ingest.job_id).kind is ServiceErrorKind.JOB_NOT_RESUMABLE
    # not FAILED + source missing: the status wins
    queued_import = _import(store, tmp_path, archive=False)
    assert _resume_error(service, queued_import.job_id).kind is ServiceErrorKind.JOB_NOT_FAILED
    # only the source is missing
    failed_import = _failed(store, queued_import)
    assert _resume_error(service, failed_import.job_id).kind is ServiceErrorKind.JOB_SOURCE_NOT_FOUND


def test_resume_of_an_unknown_id_and_another_namespaces_job_answer_the_same_not_found(tmp_path: Path) -> None:
    store = _real_store(tmp_path)
    foreign = _failed(store, _export(store, tmp_path, namespace="bob"))
    service = JobsService(store)

    unknown = _resume_error(service, "no-such-id")
    other = _resume_error(service, foreign.job_id)

    assert (unknown.kind, unknown.detail) == (other.kind, other.detail) == (ServiceErrorKind.JOB_NOT_FOUND, JOB_NOT_FOUND_DETAIL)
    assert store.get(foreign.job_id).status is JobStatus.FAILED  # type: ignore[union-attr]


class _MissingOnceStore:
    """A store whose first ``transition`` misses and applies a competing writer's resume instead."""

    def __init__(self, inner: JobStore, *, evict: bool = False) -> None:
        self._inner = inner
        self._evict = evict
        self.misses = 0

    def get(self, job_id: str) -> IngestJob | None:
        return self._inner.get(job_id)

    def transition(self, job_id: str, from_statuses: set[JobStatus], to_status: JobStatus, **fields: object):
        if self.misses == 0:
            self.misses += 1
            if self._evict:
                self._inner._jobs.pop(job_id)
            else:
                self._inner.transition(job_id, from_statuses, to_status, **fields)
            return None
        return self._inner.transition(job_id, from_statuses, to_status, **fields)


def test_second_resume_sees_queued_after_a_compare_and_set_miss(tmp_path: Path) -> None:
    store = _real_store(tmp_path)
    export = _failed(store, _export(store, tmp_path))
    service = JobsService(_MissingOnceStore(store))  # type: ignore[arg-type]

    error = _resume_error(service, export.job_id)

    assert error.kind is ServiceErrorKind.JOB_NOT_FAILED
    assert error.detail == "job is QUEUED; only a FAILED job can be resumed"
    assert store.get(export.job_id).status is JobStatus.QUEUED  # type: ignore[union-attr]


def test_resume_of_an_evicted_job_is_not_found(tmp_path: Path) -> None:
    store = _real_store(tmp_path)
    export = _failed(store, _export(store, tmp_path))
    service = JobsService(_MissingOnceStore(store, evict=True))  # type: ignore[arg-type]

    error = _resume_error(service, export.job_id)

    assert error.kind is ServiceErrorKind.JOB_NOT_FOUND
    assert error.detail == JOB_NOT_FOUND_DETAIL


@pytest.mark.parametrize("write_error", JOB_WRITE_FAILURES)
def test_resume_write_failure_keeps_status_logs_once_and_raises_the_fixed_text(
    tmp_path: Path, write_error: BaseException, caplog: pytest.LogCaptureFixture
) -> None:
    store = _real_store(tmp_path)
    export = _failed(store, _export(store, tmp_path))
    service = JobsService(store)

    with caplog.at_level(logging.DEBUG), failing_job_writes(count=1, exc=write_error):
        error = _resume_error(service, export.job_id)

    assert error.kind is ServiceErrorKind.JOB_STORE_WRITE_FAILED
    assert error.detail == REST_INTERNAL_ERROR_DETAIL == "internal error"
    assert error.__cause__ is write_error
    assert store.get(export.job_id).status is JobStatus.FAILED  # type: ignore[union-attr]
    assert_error_logged_with_traceback(caplog, _SERVICE_LOGGER)
    assert [r for r in caplog.records if r.name == _SERVICE_LOGGER] == [
        r for r in caplog.records if r.name == _SERVICE_LOGGER and r.levelno == logging.ERROR
    ]
    assert len([r for r in caplog.records if r.name == _SERVICE_LOGGER]) == 1
    assert export.job_id in caplog.text
    assert str(write_error) not in error.detail


def test_resume_keeps_error_progress_result_and_flags(tmp_path: Path) -> None:
    store = _real_store(tmp_path)
    progress = {"processed": 2, "total": 4, "phase": "exporting"}
    result = {"doc_count": 2}
    export = _failed(
        store,
        _export(store, tmp_path),
        error="process_restart",
        progress=progress,
        result=result,
        cancel_requested=True,
        cancelled_before_start=True,
    )

    resumed = _resume(JobsService(store), export)

    changed = {
        f.name
        for f in dataclasses.fields(export)
        if getattr(resumed, f.name) != getattr(export, f.name)
    }
    assert changed == {"status", "updated_at"}
    assert resumed.error == "process_restart"
    assert resumed.progress == progress
    assert resumed.result == result
    assert resumed.cancel_requested is True
    assert resumed.cancelled_before_start is True


def test_resume_on_a_real_job_store_reloaded_from_file(tmp_path: Path) -> None:
    path = tmp_path / "jobs.json"
    store = JobStore(path=path)
    export = _failed(store, _export(store, tmp_path))
    migration = _failed(store, _migration(store))
    service = JobsService(store)

    _resume(service, export)
    _resume(service, migration)

    reloaded = JobStore(path=path)
    assert reloaded.get(export.job_id).status is JobStatus.QUEUED  # type: ignore[union-attr]
    assert reloaded.get(migration.job_id).status is JobStatus.QUEUED  # type: ignore[union-attr]


def test_resume_is_a_plain_synchronous_method_and_the_command_is_frozen_and_normalised_unchanged() -> None:
    assert not inspect.iscoroutinefunction(JobsService.resume)
    command = JobsResumeCommand(job_id="")
    assert normalize_jobs_resume_command(command) == command
    with pytest.raises(dataclasses.FrozenInstanceError):
        command.job_id = "x"  # type: ignore[misc]
    assert not hasattr(command, "__dict__")


# ---------------------------------------------------------------------------------------------------------------------
# cancel (BE-4)
# ---------------------------------------------------------------------------------------------------------------------

_TERMINAL = [JobStatus.DONE, JobStatus.FAILED, JobStatus.FAILED_EXPIRED, JobStatus.CANCELLED]

#: kind -> (builder, the not-cancellable text of its class, or None for a class a cancel always handles)
_CANCEL_BUILDERS: dict[str, tuple[Callable[[JobStore, Path], IngestJob], str | None]] = {
    "ingest": (lambda s, t: s.create(namespace="alice"), None),
    "export": (lambda s, t: _export(s, t), None),
    "import": (lambda s, t: _import(s, t), None),
    "migration": (lambda s, t: _migration(s), MIGRATION_JOB_NOT_CANCELLABLE_DETAIL),
    "sync": (lambda s, t: s.create_sync(namespace="alice"), SYNC_JOB_NOT_CANCELLABLE_DETAIL),
    "description": (lambda s, t: s.create_description("docs", namespace="alice"), DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL),
    "community_rebuild": (
        lambda s, t: s.create_community_rebuild("docs", namespace="alice"),
        COMMUNITY_REBUILD_JOB_NOT_CANCELLABLE_DETAIL,
    ),
    "metadata_reindex": (
        lambda s, t: s.create_metadata_reindex("docs", namespace="alice"),
        METADATA_REINDEX_JOB_NOT_CANCELLABLE_DETAIL,
    ),
}


def _in_status(store: JobStore, tmp_path: Path, kind: str, status: JobStatus, **fields: object) -> IngestJob:
    job = _CANCEL_BUILDERS[kind][0](store, tmp_path)
    return store.update(job.job_id, status=status, **fields)


def _cancel(service: JobsService, job: IngestJob, caller: AuthIdentity = ALICE) -> IngestJob:
    return service.cancel(JobsCancelCommand(job.job_id), caller)


def _cancel_error(service: JobsService, job_id: str, caller: AuthIdentity = ALICE) -> ServiceError:
    with pytest.raises(ServiceError) as caught:
        service.cancel(JobsCancelCommand(job_id), caller)
    return caught.value


@pytest.mark.parametrize("kind", ["ingest", "export", "import"])
def test_cancel_pending_and_running_become_cancelling_and_only_pending_sets_cancelled_before_start(
    tmp_path: Path, kind: str
) -> None:
    store = _real_store(tmp_path)
    service = JobsService(store)
    pending = _in_status(store, tmp_path, kind, JobStatus.PENDING)
    running = _in_status(store, tmp_path, kind, JobStatus.RUNNING)

    cancelled_pending = _cancel(service, pending)
    cancelled_running = _cancel(service, running)

    assert cancelled_pending.status is JobStatus.CANCELLING
    assert cancelled_pending.cancel_requested is True
    assert cancelled_pending.cancelled_before_start is True
    assert cancelled_running.status is JobStatus.CANCELLING
    assert cancelled_running.cancel_requested is True
    assert cancelled_running.cancelled_before_start is False
    assert store.get(pending.job_id) == cancelled_pending
    assert store.get(running.job_id) == cancelled_running


@pytest.mark.parametrize("kind", ["export", "import", "migration"])
def test_cancel_queued_export_import_migration_ends_cancelled_without_cancelled_before_start(
    tmp_path: Path, kind: str
) -> None:
    store = _real_store(tmp_path)
    queued = _in_status(store, tmp_path, kind, JobStatus.QUEUED)

    cancelled = _cancel(JobsService(store), queued)

    assert cancelled.status is JobStatus.CANCELLED
    assert cancelled.cancel_requested is True
    assert cancelled.cancelled_before_start is False
    assert store.get(queued.job_id) == cancelled
    assert store.list_queued_bulk() == []  # the scheduler never starts it


class _WriteSpy:
    """A store wrapper that records every ``transition`` and ``update`` attempt."""

    def __init__(self, inner: JobStore) -> None:
        self._inner = inner
        self.writes = 0

    def get(self, job_id: str) -> IngestJob | None:
        return self._inner.get(job_id)

    def transition(self, *args: object, **kwargs: object) -> IngestJob | None:
        self.writes += 1
        return self._inner.transition(*args, **kwargs)  # type: ignore[arg-type]

    def update(self, *args: object, **kwargs: object) -> IngestJob:
        self.writes += 1
        return self._inner.update(*args, **kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize("status", _TERMINAL)
@pytest.mark.parametrize("kind", sorted(_CANCEL_BUILDERS))
def test_cancel_terminal_job_of_any_kind_is_returned_unchanged_and_writes_nothing(
    tmp_path: Path, kind: str, status: JobStatus
) -> None:
    store = _real_store(tmp_path)
    job = _in_status(store, tmp_path, kind, status)
    spy = _WriteSpy(store)

    result = _cancel(JobsService(spy), job)  # type: ignore[arg-type]

    assert result == job
    assert spy.writes == 0


@pytest.mark.parametrize("status", [JobStatus.CANCELLING])
@pytest.mark.parametrize("kind", ["ingest", "export", "import"])
def test_cancel_of_a_cancelling_job_is_returned_unchanged_and_writes_nothing(
    tmp_path: Path, kind: str, status: JobStatus
) -> None:
    store = _real_store(tmp_path)
    job = _in_status(store, tmp_path, kind, status, cancel_requested=True)
    spy = _WriteSpy(store)

    assert _cancel(JobsService(spy), job) == job  # type: ignore[arg-type]
    assert spy.writes == 0


@pytest.mark.parametrize("status", [s for s in JobStatus if s not in _TERMINAL])
@pytest.mark.parametrize(
    ("kind", "text"),
    [("sync", SYNC_JOB_NOT_CANCELLABLE_DETAIL), ("description", DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL)],
)
def test_cancel_unfinished_sync_and_description_answer_their_conflict_text(
    tmp_path: Path, kind: str, text: str, status: JobStatus
) -> None:
    store = _real_store(tmp_path)
    job = _in_status(store, tmp_path, kind, status)

    error = _cancel_error(JobsService(store), job.job_id)

    assert error.kind is ServiceErrorKind.JOB_NOT_CANCELLABLE
    assert error.code == "job_not_cancellable"
    assert error.detail == text
    assert store.get(job.job_id) == job


def test_cancel_running_and_cancelling_migration_is_refused_but_queued_is_cancelled(tmp_path: Path) -> None:
    store = _real_store(tmp_path)
    service = JobsService(store)
    for status in (JobStatus.RUNNING, JobStatus.CANCELLING):
        job = _in_status(store, tmp_path, "migration", status)

        error = _cancel_error(service, job.job_id)

        assert error.kind is ServiceErrorKind.JOB_NOT_CANCELLABLE
        assert error.detail == MIGRATION_JOB_NOT_CANCELLABLE_DETAIL == (
            "a running migration cannot be cancelled; it cannot stop safely"
        )
        assert store.get(job.job_id) == job
    queued = _in_status(store, tmp_path, "migration", JobStatus.QUEUED)
    assert _cancel(service, queued).status is JobStatus.CANCELLED


@pytest.mark.parametrize("status", [s for s in JobStatus if s not in _TERMINAL])
@pytest.mark.parametrize(
    ("kind", "text"),
    [
        ("community_rebuild", "a running community rebuild cannot be cancelled; it cannot stop safely"),
        ("metadata_reindex", "a running metadata reindex cannot be cancelled; it cannot stop safely"),
    ],
)
def test_cancel_unfinished_community_rebuild_and_metadata_reindex_refused_each_with_its_own_text_in_each_status(
    tmp_path: Path, kind: str, text: str, status: JobStatus
) -> None:
    store = _real_store(tmp_path)
    job = _in_status(store, tmp_path, kind, status)
    spy = _WriteSpy(store)

    error = _cancel_error(JobsService(spy), job.job_id)  # type: ignore[arg-type]

    assert error.kind is ServiceErrorKind.JOB_NOT_CANCELLABLE
    assert error.detail == text
    assert spy.writes == 0
    assert store.get(job.job_id) == job


def test_every_not_cancellable_class_has_its_own_refusal_text() -> None:
    texts = {text for _, text in _CANCEL_BUILDERS.values() if text is not None}
    assert len(texts) == len(NOT_CANCELLABLE_WHILE) == 5
    for cls in NOT_CANCELLABLE_WHILE:
        assert cls in {SyncJob, DescriptionJob, MigrationJob, CommunityRebuildJob, MetadataReindexJob}


class _PromotingStore:
    """A store that moves *job_id* to *promote_to* the first *misses* times a transition is attempted, then misses."""

    def __init__(self, inner: JobStore, promote_to: list[JobStatus]) -> None:
        self._inner = inner
        self._promote_to = list(promote_to)
        self.attempts = 0

    def get(self, job_id: str) -> IngestJob | None:
        return self._inner.get(job_id)

    def transition(self, job_id: str, from_statuses: set[JobStatus], to_status: JobStatus, **fields: object):
        self.attempts += 1
        if self._promote_to:
            self._inner.update(job_id, status=self._promote_to.pop(0))
            return None
        return self._inner.transition(job_id, from_statuses, to_status, **fields)


@pytest.mark.parametrize("kind", ["export", "import"])
def test_cancel_promoted_between_read_and_write_is_handled_as_running_after_one_reread(
    tmp_path: Path, kind: str
) -> None:
    store = _real_store(tmp_path)
    queued = _in_status(store, tmp_path, kind, JobStatus.QUEUED)
    service = JobsService(_PromotingStore(store, [JobStatus.RUNNING]))  # type: ignore[arg-type]

    result = _cancel(service, queued)

    assert result.status is JobStatus.CANCELLING
    assert result.cancel_requested is True
    assert result.cancelled_before_start is False


def test_cancel_of_a_promoted_migration_answers_the_running_migration_conflict(tmp_path: Path) -> None:
    store = _real_store(tmp_path)
    queued = _in_status(store, tmp_path, "migration", JobStatus.QUEUED)
    service = JobsService(_PromotingStore(store, [JobStatus.RUNNING]))  # type: ignore[arg-type]

    error = _cancel_error(service, queued.job_id)

    assert error.kind is ServiceErrorKind.JOB_NOT_CANCELLABLE
    assert error.detail == MIGRATION_JOB_NOT_CANCELLABLE_DETAIL
    assert store.get(queued.job_id).status is JobStatus.RUNNING  # type: ignore[union-attr]


def test_cancel_after_a_second_miss_returns_the_reread_job_as_it_is(tmp_path: Path) -> None:
    store = _real_store(tmp_path)
    queued = _in_status(store, tmp_path, "export", JobStatus.QUEUED)
    # QUEUED -> RUNNING on the first miss, RUNNING -> PENDING on the second (still active): bounded at two attempts
    spy = _PromotingStore(store, [JobStatus.RUNNING, JobStatus.PENDING])
    service = JobsService(spy)  # type: ignore[arg-type]

    result = _cancel(service, queued)

    assert spy.attempts == 2
    assert result.status is JobStatus.PENDING
    assert result.cancel_requested is False
    assert store.get(queued.job_id) == result


@pytest.mark.parametrize("ended", [JobStatus.DONE, JobStatus.FAILED, JobStatus.CANCELLED])
def test_cancel_of_a_job_that_ended_between_read_and_write_returns_it_as_it_is(
    tmp_path: Path, ended: JobStatus
) -> None:
    store = _real_store(tmp_path)
    running = _in_status(store, tmp_path, "export", JobStatus.RUNNING)
    spy = _PromotingStore(store, [ended])

    result = _cancel(JobsService(spy), running)  # type: ignore[arg-type]

    assert result.status is ended
    assert spy.attempts == 1
    assert result.cancel_requested is False


@pytest.mark.parametrize("write_error", JOB_WRITE_FAILURES)
@pytest.mark.parametrize("status", [JobStatus.PENDING, JobStatus.RUNNING, JobStatus.QUEUED])
def test_cancel_write_failure_keeps_status_logs_once_and_raises_the_fixed_text(
    tmp_path: Path, write_error: BaseException, status: JobStatus, caplog: pytest.LogCaptureFixture
) -> None:
    store = _real_store(tmp_path)
    job = _in_status(store, tmp_path, "export", status)
    service = JobsService(store)

    with caplog.at_level(logging.DEBUG), failing_job_writes(count=1, exc=write_error):
        error = _cancel_error(service, job.job_id)

    assert error.kind is ServiceErrorKind.JOB_STORE_WRITE_FAILED
    assert error.detail == REST_INTERNAL_ERROR_DETAIL == "internal error"
    assert error.__cause__ is write_error
    assert store.get(job.job_id) == job
    assert_error_logged_with_traceback(caplog, _SERVICE_LOGGER)
    assert len([r for r in caplog.records if r.name == _SERVICE_LOGGER]) == 1
    assert job.job_id in caplog.text
    assert str(write_error) not in error.detail


def test_cancel_of_an_evicted_job_is_not_found(tmp_path: Path) -> None:
    store = _real_store(tmp_path)
    queued = _in_status(store, tmp_path, "export", JobStatus.QUEUED)
    service = JobsService(_MissingOnceStore(store, evict=True))  # type: ignore[arg-type]

    error = _cancel_error(service, queued.job_id)

    assert (error.kind, error.detail) == (ServiceErrorKind.JOB_NOT_FOUND, JOB_NOT_FOUND_DETAIL)


def test_cancel_of_an_unknown_id_and_another_namespaces_job_answer_the_same_not_found(tmp_path: Path) -> None:
    store = _real_store(tmp_path)
    foreign = _export(store, tmp_path, namespace="bob")
    service = JobsService(store)

    unknown = _cancel_error(service, "no-such-id")
    other = _cancel_error(service, foreign.job_id)

    assert (unknown.kind, unknown.detail) == (other.kind, other.detail) == (ServiceErrorKind.JOB_NOT_FOUND, JOB_NOT_FOUND_DETAIL)
    assert store.get(foreign.job_id) == foreign


def test_cancel_on_a_real_job_store_reloaded_from_file(tmp_path: Path) -> None:
    path = tmp_path / "jobs.json"
    store = JobStore(path=path)
    queued = {kind: _in_status(store, tmp_path, kind, JobStatus.QUEUED) for kind in ("export", "import", "migration")}
    live = JobStore(path=path)  # the cancel works on a store reloaded from the file (a PENDING row would load FAILED)
    ingest = live.create(namespace="alice")
    service = JobsService(live)
    for job in queued.values():
        assert _cancel(service, job).status is JobStatus.CANCELLED
    assert _cancel(service, ingest).status is JobStatus.CANCELLING

    reloaded = JobStore(path=path)
    for job in queued.values():
        assert reloaded.get(job.job_id).status is JobStatus.CANCELLED  # type: ignore[union-attr]
        assert reloaded.get(job.job_id).cancel_requested is True  # type: ignore[union-attr]
    loaded_ingest = reloaded.get(ingest.job_id)
    assert loaded_ingest is not None
    assert loaded_ingest.cancelled_before_start is True
    assert loaded_ingest.status is JobStatus.CANCELLED  # a PENDING + CANCELLING job that never started loads CANCELLED


def test_cancel_is_a_plain_synchronous_method_and_the_commands_are_frozen_and_normalised_unchanged() -> None:
    assert not inspect.iscoroutinefunction(JobsService.cancel)
    for command_type, normalise in (
        (JobsResumeCommand, normalize_jobs_resume_command),
        (JobsCancelCommand, normalize_jobs_cancel_command),
    ):
        command = command_type(job_id="")
        assert normalise(command) == command  # type: ignore[operator]
        with pytest.raises(dataclasses.FrozenInstanceError):
            command.job_id = "x"  # type: ignore[misc]
        assert not hasattr(command, "__dict__")


def test_cancel_with_an_empty_id_is_a_service_not_found() -> None:
    service, _ = _service([])
    assert _cancel_error(service, "").kind is ServiceErrorKind.JOB_NOT_FOUND
