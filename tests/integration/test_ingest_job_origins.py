"""The ingest job of ``POST /ingest``, of ``POST /collections/`` and of a maintenance retry: status, error text and
lock release (S46)."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from archon_search._types import IngestTooManyFilesError
from archon_search.embedder_cache import (
    EMBEDDER_NOT_READY_DETAIL,
    EmbedderNotReadyError,
)
from archon_search.jobs.store import _TERMINAL_STATUSES
from archon_search.server.routes_jobs import make_retry_dispatcher
from archon_search.store import (
    COLLECTION_UNAVAILABLE_DETAIL,
    CollectionOwnershipError,
    StoreBusyError,
)
from archon_search.types import IngestOptions, JobStatus
from tests.integration._collection_helpers import (
    add_collection,
    make_folder,
    persisting,
)
from tests.integration.conftest import make_real_app

pytestmark = pytest.mark.integration

_FAILED = "ingest failed; see the server log for details"
_JOB_TIMEOUT_S = 30.0

#: What the pipeline raises (``None``: it succeeds) and the job it leaves.
_OUTCOMES: list[tuple[str, BaseException | None, JobStatus, str | None]] = [
    ("done", None, JobStatus.DONE, None),
    ("unexpected", RuntimeError("/srv/secret/store.lance"), JobStatus.FAILED, _FAILED),
    ("storebusy", StoreBusyError(timeout_s=1.0), JobStatus.FAILED, _FAILED),
    ("notready", EmbedderNotReadyError("loading"), JobStatus.FAILED, EMBEDDER_NOT_READY_DETAIL),
    ("foreign", CollectionOwnershipError("docs", "default"), JobStatus.FAILED, COLLECTION_UNAVAILABLE_DETAIL),
    ("toomany", IngestTooManyFilesError(7), JobStatus.FAILED, IngestTooManyFilesError(7).detail),
    ("cancelled", asyncio.CancelledError(), JobStatus.CANCELLED, None),
]


def _wait_terminal(client: Any, job_id: str) -> Any:
    deadline = time.monotonic() + _JOB_TIMEOUT_S
    while time.monotonic() < deadline:
        job = client.app.state.job_store.get(job_id)
        if job is not None and job.status in _TERMINAL_STATUSES:
            return job
        time.sleep(0.02)
    pytest.fail(f"job {job_id} did not end")


def _start(client: Any, origin: str, collection: str, folder: str) -> str:
    """Start the ingest of *folder* into *collection* as *origin* does; return the job id."""
    if origin == "rest":
        response = client.post("/ingest", json={"collection": collection, "path": folder})
        assert response.status_code == 202, response.text
        return response.json()["job_id"]
    if origin == "add":
        response = add_collection(client, folder)
        assert response.status_code == 202, response.text
        return response.json()["job_id"]
    job = client.app.state.job_store.create(
        source="maintenance",
        path=folder,
        collection=collection,
        ingest_options=IngestOptions(submitted_path=folder, ingested_by="http"),
    )
    client.portal.call(make_retry_dispatcher(client.app.state), job)
    return job.job_id


@pytest.mark.parametrize("origin", ["rest", "add", "retry"])
def test_restAddAndRetry_runThroughThePort_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, origin: str
) -> None:
    folders = {name: make_folder(tmp_path, name) for name, *_ in _OUTCOMES}
    with make_real_app(tmp_path, monkeypatch) as (client, _, key):
        persisting(client, tmp_path, key)
        state = client.app.state
        run_ingest = state.collection_runtime.run_ingest
        ran: list[str] = []

        def _spy(ingest: Any, lock: Any, **kwargs: Any) -> Any:
            ran.append(ingest.job_id)
            return run_ingest(ingest, lock, **kwargs)

        monkeypatch.setattr(state.collection_runtime, "run_ingest", _spy)
        for name, raised, status, error in _OUTCOMES:
            with monkeypatch.context() as patched:
                if raised is not None:
                    patched.setattr(state.pipeline, "ingest_directory", AsyncMock(side_effect=raised))

                job = _wait_terminal(client, _start(client, origin, name, folders[name]))

            assert (name, job.status, job.error) == (name, status, error)
            assert ran.pop() == job.job_id, name
            assert not state.search_store.lock_for(name).locked(), name

        if origin != "add":  # an add refuses a missing folder before any job
            missing = str(tmp_path / "missing")
            job = _wait_terminal(client, _start(client, origin, "gone", missing))

            assert (job.status, job.error) == (
                JobStatus.FAILED,
                f"path does not exist or is not a file/directory: {missing}",
            )
            assert not state.search_store.lock_for("gone").locked()
