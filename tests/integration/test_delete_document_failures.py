"""BE-6 — document delete under concurrent writers and partial failures, over REST against the real app."""
from __future__ import annotations

import functools
import os
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from archon_search.jobs.model import JobStatus
from archon_search.jobs.scheduler import JobScheduler
from archon_search.pipeline import SearchPipeline
from archon_search.services.service_error import DOCUMENT_NOT_FOUND_DETAIL
from archon_search.store import SearchStore, StoreBusyError
from archon_search.sync import configured_collection_paths
from tests.integration._delete_world import COLLECTION, LONG_TEXT, World, world_fixture  # noqa: F401 — the `world` fixture
from tests.integration.conftest import ingest_file_via_path, make_real_app

pytestmark = pytest.mark.integration

_NOT_FOUND = (404, {"detail": DOCUMENT_NOT_FOUND_DETAIL})


@pytest.mark.parametrize("running", [False, True], ids=["queued", "running"])
@pytest.mark.parametrize("kind", ["reindex", "ingest", "import"])
def test_deleteDocument_doesNotWaitForJobs(
    world: World, monkeypatch: pytest.MonkeyPatch, kind: str, running: bool
) -> None:
    """S20: the job never finishes (nothing runs it), so a delete that waited for it or refused would fail here."""
    monkeypatch.setattr(JobScheduler, "_tick", Mock())  # a queued import stays queued
    store = world.client.app.state.pipeline.store
    job_store = world.client.app.state.job_store
    target = {"collection": COLLECTION, "namespace": "ns-a"}

    async def _seed_job() -> str:
        if kind == "reindex":
            job = job_store.create_reindex(**target)
            meta = await store.get_collection_meta(COLLECTION, "ns-a")
            meta.reindex_job_id = job.job_id
            await store.update_collection_meta(meta)
        elif kind == "ingest":
            job = job_store.create(**target)
        else:
            job = job_store.create_import(
                **target, archive_path="a.tar", force_overwrite=False, ignore_schema_version=False, on_error="abort"
            )
        if running:
            assert job_store.transition(job.job_id, {job.status}, JobStatus.RUNNING) is not None
        return job.job_id

    job_id = world.client.portal.call(_seed_job)
    status = job_store.get(job_id).status
    chunks = world.listed()[world.alpha]

    response = world.delete(world.alpha)

    assert (response.status_code, response.json()) == (200, {"deleted": chunks})
    assert job_store.get(job_id).status == status


def test_deleteDocument_graphAndFtsFailures(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """S21, S22: failed graph clean-up succeeds; failed full-text maintenance errors with the chunks already gone."""
    pipeline = world.client.app.state.pipeline
    graph = AsyncMock()
    graph.delete_mentions_by_doc.side_effect = OSError("graph mentions")
    graph.delete_graph_by_doc.side_effect = OSError("graph edges")
    monkeypatch.setattr(pipeline, "_graph_store", graph)
    chunks = world.listed()

    cleanup_failed = world.delete(world.alpha)
    repeat = world.delete(world.alpha)

    assert (cleanup_failed.status_code, cleanup_failed.json()) == (200, {"deleted": chunks[world.alpha]})
    assert (repeat.status_code, repeat.json()) == _NOT_FOUND
    assert graph.delete_mentions_by_doc.await_count == 2
    assert graph.delete_graph_by_doc.await_count == 2

    def _found(query_vector: list[float] | None, query_text: str) -> set[str]:
        """``doc_id``s of one leg: full-text without a vector, vector when the text matches nothing."""
        candidates = world.client.portal.call(
            pipeline.store.hybrid_search_with_trace, COLLECTION, query_vector, query_text, 50
        )
        return {candidate.doc_id for candidate in candidates}

    vector = [0.0] * pipeline._global_embedder.embedding_dim
    legs = [(None, "lighthouses"), (vector, "zzqqxx")]
    assert [_found(*leg) for leg in legs] == [{world.beta}, {world.beta}]
    graph.reset_mock(side_effect=True)
    fts = AsyncMock(side_effect=RuntimeError("/private/fts.lance"))
    # A second client of the running app, so that the 500 is answered instead of raised into the test.
    server_errors = TestClient(world.client.app, raise_server_exceptions=False)
    server_errors.portal = world.client.portal
    with monkeypatch.context() as patched:
        patched.setattr(SearchStore, "optimize_fts", fts)
        url = f"/collections/{COLLECTION}/documents/{world.beta}"
        failed = server_errors.delete(url, headers=world.headers)

    fts.assert_awaited_once()
    assert failed.status_code == 500
    assert "/private" not in failed.text
    assert [_found(*leg) for leg in legs] == [set(), set()]
    assert world.searched() == set()
    assert world.listed() == {}
    assert graph.method_calls == []

    repeat = world.delete(world.beta)

    assert (repeat.status_code, repeat.json()) == _NOT_FOUND
    graph.delete_mentions_by_doc.assert_awaited_once()
    graph.delete_graph_by_doc.assert_awaited_once()


def test_deleteDocument_partlyIndexed(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """S23: an ingest that stops after two of its batches leaves a document whose stored chunks all go."""
    pipeline: SearchPipeline = world.client.app.state.pipeline
    before, counts = world.listed(), world.counts()
    ingest_chunks = SearchStore.ingest_chunks
    batches: list[int] = []

    async def _third_batch_is_busy(store: SearchStore, collection: str, batch: list, **kwargs: object):
        if len(batches) == 2:
            raise StoreBusyError(timeout_s=0)
        batches.append(len(batch))
        return await ingest_chunks(store, collection, batch, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr("archon_search.pipeline._INGEST_CHUNK_BATCH_SIZE", 2)
        patched.setattr(SearchStore, "ingest_chunks", _third_batch_is_busy)
        [result] = world.client.portal.call(
            functools.partial(
                pipeline.ingest_documents,
                [{"text": LONG_TEXT * 5, "source_path": "/notes/gamma.md"}],
                COLLECTION,
                embedder=pipeline._global_embedder,
                namespace="ns-a",
            )
        )
    assert result.status == "error"
    [partial] = world.listed().keys() - before.keys()
    assert world.listed()[partial] == sum(batches) == 4

    response = world.delete(partial)

    assert (response.status_code, response.json()) == (200, {"deleted": 4})
    assert world.listed() == before
    assert world.counts() == counts


def test_deleteDocument_nextSync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S25: after a delete, a sync leaves an unchanged synced file out and brings back a changed or hand-added one."""
    folder = tmp_path / "synced"
    folder.mkdir()
    unchanged, changed, by_hand = (folder / name for name in ("unchanged.md", "changed.md", "by_hand.md"))
    unchanged.write_text("unchanged text")
    changed.write_text("first version")
    with make_real_app(tmp_path, monkeypatch) as (client, cfg, key):
        cfg.collections.append(str(folder))
        [name] = configured_collection_paths(cfg)
        headers = {"Authorization": f"Bearer {key}"}
        sync = functools.partial(client.app.state.collection_sync.sync, list(cfg.collections))

        def _listed() -> dict[str, str]:
            """File name → ``doc_id``."""
            response = client.get(f"/collections/{name}/documents", headers=headers)
            assert response.status_code == 200, response.text
            return {Path(item["source_path"]).name: item["doc_id"] for item in response.json()["items"]}

        client.portal.call(sync)
        by_hand.write_text("added by hand")  # after the sync, so the sync state does not know it
        ingest_file_via_path(client, name, str(by_hand), api_key=key)
        documents = _listed()
        assert documents.keys() == {"unchanged.md", "changed.md", "by_hand.md"}
        for doc_id in documents.values():
            assert client.delete(f"/collections/{name}/documents/{doc_id}", headers=headers).status_code == 200
        assert _listed() == {}

        changed.write_text("second version")
        later = changed.stat().st_mtime + 10
        os.utime(changed, (later, later))
        client.portal.call(sync)

        assert _listed().keys() == {"changed.md", "by_hand.md"}
