"""``POST /collections/`` over the collection registry service: the job ticket, the busy answers and a failed first
indexing."""
from __future__ import annotations

import asyncio
import functools
import math
import threading
from pathlib import Path
from typing import Any

import pytest

from archon_search import constants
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
