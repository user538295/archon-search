"""``JobsService.list`` and ``JobsService.get`` on a store fake (unit): namespace scoping, filters, order, total, cursor, one read."""
from __future__ import annotations

import inspect
import logging
from datetime import UTC, datetime, timedelta

import pytest

from archon_search.jobs.model import JOB_CLASS_KINDS, JOB_KINDS
from archon_search.services.authz import AuthIdentity
from archon_search.services.jobs_command import (
    KIND_NOT_ALLOWED_DETAIL,
    LIMIT_OUT_OF_RANGE_DETAIL,
    SOURCE_NOT_ALLOWED_DETAIL,
    STATUS_NOT_ALLOWED_DETAIL,
    JobsGetCommand,
    JobsListCommand,
)
from archon_search.services.jobs_service import (
    CURSOR_STALE_DETAIL,
    JobsListOutcome,
    JobsService,
)
from archon_search.services.service_error import (
    JOB_NOT_FOUND_DETAIL,
    ServiceError,
    ServiceErrorKind,
)
from archon_search.types import ExportJob, IngestJob, JobStatus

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
