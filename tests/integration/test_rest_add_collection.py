"""``POST /collections/`` over the collection registry service: the job ticket, the busy answers and a failed first
indexing."""
from __future__ import annotations

import asyncio
import functools
import math
import os
import threading
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from archon_search import constants
from archon_search.progress import IndexingStatus
from archon_search.services import ingest_job
from archon_search.services.collection_runtime import IngestOutcome, JobIngest
from archon_search.services.ingest_command import IngestCommand, ResolvedIngest
from archon_search.sync import SyncResult
from archon_search.types import JobStatus
from tests.integration._collection_helpers import (
    add_collection,
    list_entries,
    make_folder,
    persisting,
)
from tests.integration.conftest import make_real_app, search, wait_for_job_done
from tests.integration.test_collection_add_naming import _meta_rows

pytestmark = pytest.mark.integration

_OTHER_NAMESPACE = "tenant"
_NAMED_MODEL = "BAAI/bge-base-en-v1.5"
_INGEST_BUSY_BODY = {"detail": "too many ingest jobs are running; retry after Retry-After seconds", "code": "ingest_busy"}
_STORE_BUSY_BODY = {
    "detail": "collection is busy with another write; retry after Retry-After seconds",
    "code": "store_busy",
}
_HELD_LOCK_TIMEOUT_S = 0.05
_GATE_TIMEOUT_S = 30.0


def test_restAdd_jobTicketThenDone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plain = make_folder(tmp_path, "plain")
    modelled = make_folder(tmp_path, "modelled")
    with make_real_app(tmp_path, monkeypatch) as (client, cfg, key):
        persisting(client, tmp_path, key)
        create_key = functools.partial(client.app.state.key_store.create, _OTHER_NAMESPACE, None, None, admin=True)
        admin = client.portal.call(create_key).token
        client.headers["Authorization"] = f"Bearer {admin}"

        for name, body in (("plain", {"path": plain}), ("modelled", {"path": modelled, "embedding_model": _NAMED_MODEL})):
            response = client.post("/collections/", json=body)

            assert response.status_code == 202, response.text
            ticket = response.json()
            assert (ticket["status"], ticket["collection"], ticket["namespace"]) == (
                JobStatus.PENDING.value,
                name,
                _OTHER_NAMESPACE,
            )
            wait_for_job_done(client, ticket["job_id"], what="collection add")
            hits = search(client, name, f"{name} document text", api_key=admin)
            assert [hit["text"].strip() for hit in hits] == [f"{name} document text."]

        assert client.app.state.config.collections == [plain, modelled]
        assert list_entries(client).keys() == {"plain", "modelled"}
        rows = {row.name: (row.namespace, row.active_embedding_model) for row in _meta_rows(client)}
        assert rows == {
            "plain": (_OTHER_NAMESPACE, cfg.embedding_model),
            "modelled": (_OTHER_NAMESPACE, _NAMED_MODEL),
        }


def test_restAdd_busyAnswers_keepRetryAfter_slotCountRight(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = make_folder(tmp_path, "docs")
    loose = tmp_path / "loose.txt"
    loose.write_text("loose text\n")
    with make_real_app(tmp_path, monkeypatch, toml_content="[ingest]\nmax_concurrent_tasks = 1\n") as (client, _, key):
        persisting(client, tmp_path, key)
        gate = threading.Event()

        async def _gated_pipeline(*args: Any, **kwargs: Any) -> None:
            await asyncio.to_thread(gate.wait, _GATE_TIMEOUT_S)

        client.app.state.ingest_pipeline = _gated_pipeline
        ingest = {"collection": "loose", "path": str(loose)}

        def _finish(response: Any) -> None:
            gate.set()
            wait_for_job_done(client, response.json()["job_id"], what="gated ingest")
            gate.clear()

        def _stored() -> tuple[list[str], list[Any]]:
            return [job.job_id for job in client.app.state.job_store.list()], _meta_rows(client)

        running = client.post("/ingest", json=ingest)
        assert running.status_code == 202, running.text
        before = _stored()
        refused = add_collection(client, folder)
        assert (refused.status_code, refused.json()) == (503, _INGEST_BUSY_BODY), refused.text
        assert refused.headers["Retry-After"] == str(math.ceil(constants.INGEST_LOCK_TIMEOUT_S))
        assert client.app.state.config.collections == []
        assert _stored() == before
        _finish(running)
        before = _stored()

        with monkeypatch.context() as patched:
            patched.setattr(constants, "INGEST_LOCK_TIMEOUT_S", _HELD_LOCK_TIMEOUT_S)
            lock = client.app.state.search_store.lock_for("docs")
            client.portal.call(lock.acquire)
            busy = add_collection(client, folder)
            client.portal.call(lock.release)
        assert (busy.status_code, busy.json()) == (503, _STORE_BUSY_BODY), busy.text
        assert busy.headers["Retry-After"] == str(math.ceil(_HELD_LOCK_TIMEOUT_S))
        assert client.app.state.config.collections == []
        assert _stored() == before

        # Neither refusal kept the one slot, and the add's ingest counts against the cap of POST /ingest.
        added = add_collection(client, folder)
        assert added.status_code == 202, added.text
        over_cap = client.post("/ingest", json=ingest)
        assert (over_cap.status_code, over_cap.json()) == (503, _INGEST_BUSY_BODY), over_cap.text
        _finish(added)
        after = client.post("/ingest", json=ingest)
        assert after.status_code == 202, after.text
        _finish(after)


def test_restAdd_failedIndexing_staysListed_syncIndexes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = make_folder(tmp_path, "docs")
    with make_real_app(tmp_path, monkeypatch) as (client, _, key):
        persisting(client, tmp_path, key)

        async def _fail(*args: Any, **kwargs: Any) -> None:
            raise OSError("disk gone")

        with monkeypatch.context() as patched:
            patched.setattr(client.app.state.pipeline, "ingest_directory", _fail)
            response = add_collection(client, folder)
            assert response.status_code == 202, response.text
            job_id = response.json()["job_id"]
            with pytest.raises(pytest.fail.Exception, match="ingest failed; see the server log"):
                wait_for_job_done(client, job_id, what="collection add")

        assert client.app.state.config.collections == [folder]
        assert list_entries(client).keys() == {"docs"}
        assert not client.app.state.search_store.lock_for("docs").locked()

        sync = client.post("/sync")
        assert sync.status_code == 202, sync.text
        wait_for_job_done(client, sync.json()["job_id"], what="sync")

        hits = search(client, "docs", "docs document text", api_key=key)
        assert [hit["text"].strip() for hit in hits] == ["docs document text."]


def _added(job_id: str, collection: str, folder: Path) -> JobIngest:
    """The first ingest of an added *folder*."""
    command = IngestCommand(collection=collection, ingested_by="http", path_kind="any", path=str(folder))
    return JobIngest(job_id, "default", ResolvedIngest(command, str(folder)), cancel_if_unstarted=True)


@pytest.mark.parametrize("status", [JobStatus.DONE, JobStatus.FAILED])
def test_ingestTask_perFileCallback_reportsIngestedOnly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: JobStatus
) -> None:
    """The ingest task of an added folder reports the files it ingested, not the failed or skipped ones, also when the
    job then ends ``FAILED`` (S36)."""
    if status == JobStatus.FAILED:
        # Fails the job after the folder was ingested.
        monkeypatch.setattr(ingest_job, "await_models_warm", AsyncMock(side_effect=RuntimeError("warm-up failed")))
    folder = Path(make_folder(tmp_path, "mixed"))
    (folder / "too_large.txt").write_text("x" * (2 * 1024 * 1024))
    (folder / "binary.png").write_bytes(b"\x89PNG")
    (folder / ".hidden.txt").write_text("hidden")
    with make_real_app(tmp_path, monkeypatch, toml_content="[ingest]\nmax_file_mb = 1\n") as (client, _cfg, _key):
        state = client.app.state

        async def _ingest() -> tuple[str, IngestOutcome]:
            job = state.job_store.create(namespace="default", collection="mixed")
            lock = state.search_store.lock_for("mixed")
            await lock.acquire()
            ingest = _added(job.job_id, "mixed", folder)
            return job.job_id, await state.collection_runtime.run_ingest(ingest, lock, collect_files=True)

        job_id, outcome = client.portal.call(_ingest)

        assert state.job_store.get(job_id).status == status
        assert outcome == IngestOutcome(done=status == JobStatus.DONE, ingested_files=[str(folder / "doc.txt")])


def test_failedRecord_resumedBySync_rereadsChangedKeepsRemoved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sync resumes a folder recorded ``FAILED``: an edited file is read again, a removed one keeps its chunks."""
    folder = Path(make_folder(tmp_path, "resumed"))
    (folder / "edited.txt").write_text("first wording.\n")
    (folder / "removed.txt").write_text("removed text.\n")
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, _key):
        state = client.app.state
        sync = state.collection_sync
        # The sync writes only folders the live config holds, as after an add.
        state.config.collections.append(str(folder))

        async def _add_then_resume() -> SyncResult:
            snapshot = await sync.snapshot_folder(folder)
            job = state.job_store.create(namespace="default", collection="resumed")
            lock = state.search_store.lock_for("resumed")
            await lock.acquire()
            ingest = _added(job.job_id, "resumed", folder)
            outcome = await state.collection_runtime.run_ingest(ingest, lock, collect_files=True)
            (folder / "edited.txt").write_text("second wording.\n")
            os.utime(folder / "edited.txt", (snapshot[str(folder / "edited.txt")] + 10,) * 2)
            (folder / "removed.txt").unlink()
            meta = await state.search_store.get_collection_meta("resumed", "default")
            sync.record_added_folder(
                "resumed",
                done=False,
                model=meta.active_embedding_model,
                snapshot=snapshot,
                ingested_files=outcome.ingested_files,
            )
            return await sync.sync([str(folder)])

        result = client.portal.call(_add_then_resume)

        assert (result.added, result.errors) == (["resumed"], [])
        entry = state.state_store.read().collections["resumed"]
        assert (entry.status, entry.error) == (IndexingStatus.DONE, None)
        assert sorted(entry.file_mtimes) == [str(folder / "doc.txt"), str(folder / "edited.txt")]
        texts = sorted(hit["text"].strip() for hit in search(client, "resumed", "wording text", api_key=_key))
        assert texts == ["removed text.", "resumed document text.", "second wording."]
