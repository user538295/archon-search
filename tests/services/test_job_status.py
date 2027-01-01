"""The job status helpers shared by the job tasks: completing a requested cancel and refused claims."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from archon_search.jobs.model import JobStatus
from archon_search.jobs.store import JobStore
from archon_search.services.job_status import (
    complete_refused_claim,
    finish_requested_cancel,
)

_LOGGER = "archon_search.services.job_status"


def test_finishRequestedCancel_andRefusedClaim(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    store = JobStore(path=tmp_path / "jobs.json")
    cancelling, running, cancelled, refused_cancel = (store.create().job_id for _ in range(4))
    store.transition(cancelling, {JobStatus.PENDING}, JobStatus.CANCELLING)
    store.transition(running, {JobStatus.PENDING}, JobStatus.RUNNING)
    store.transition(cancelled, {JobStatus.PENDING}, JobStatus.CANCELLED)
    store.transition(refused_cancel, {JobStatus.PENDING}, JobStatus.CANCELLING)
    caplog.set_level(logging.DEBUG, logger=_LOGGER)

    assert finish_requested_cancel(store, cancelling, context="t") is True
    assert store.get(cancelling).status == JobStatus.CANCELLED
    assert finish_requested_cancel(store, running, context="t") is False
    assert finish_requested_cancel(store, "missing", context="t") is False
    assert store.get(running).status == JobStatus.RUNNING
    assert caplog.records == []

    complete_refused_claim(store, refused_cancel, context="t")
    assert store.get(refused_cancel).status == JobStatus.CANCELLED
    assert caplog.records == []

    for job_id in (cancelled, running, "missing"):
        complete_refused_claim(store, job_id, context="t")
    assert [(record.levelno, record.getMessage()) for record in caplog.records] == [
        (level, f"t: job {job_id} not claimed as RUNNING (status {status}); nothing run")
        for level, job_id, status in (
            (logging.DEBUG, cancelled, JobStatus.CANCELLED.value),
            (logging.WARNING, running, JobStatus.RUNNING.value),
            (logging.WARNING, "missing", "missing"),
        )
    ]
    assert store.get(running).status == JobStatus.RUNNING
