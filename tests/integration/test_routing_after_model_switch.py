"""After a model switch, routing holds no vector of the old model (S17 BE-11, contract C3; S8, S25)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from archon_search.collection_meta import CollectionMeta
from archon_search.description_write import DescriptionWriteOutcome
from archon_search.description_writer import (
    DescriptionWriter,
    ManualSetChange,
    VectorOutcome,
    WriteResult,
)
from archon_search.embedder import Embedder
from archon_search.model_switch_store import Promotion
from archon_search.pipeline import SearchPipeline
from archon_search.router import MultiCollectionRouter, _cosine_similarity
from archon_search.store import SearchStore
from archon_search.sync import path_to_collection_name
from archon_search.types import JobStatus
from tests._parked_lock import reaping, until_parked
from tests.integration.conftest import (
    ingest_file_via_path,
    make_real_app,
    make_real_pipeline,
)
from tests.integration.test_model_switch_store import _COL, _JOB, _NEW, _seed

pytestmark = pytest.mark.integration

_NEW_MODEL = "new-model"
_OLD_DESCRIPTION_VECTOR = [0.5, 0.5, 0.0, 0.0]
_NEW_DESCRIPTION_VECTOR = [0.0, 0.0, 0.5, 0.5]
_TEXT = "Notes about the alphabet."
_QUERY = [0.5, 0.5, 1.0, 0.0]


class _OldModelEmbedder:
    """The old model's embedder and its cache; a call parks until ``release`` is set."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        # Recorded, not asserted here: the writer swallows whatever the embedder step raises.
        self.requested: list[str] = []

    async def get_or_load(self, model_name: str) -> _OldModelEmbedder:
        self.requested.append(model_name)
        return self

    async def embed_one(self, text: str) -> list[float]:
        self.started.set()
        await self.release.wait()
        return list(_OLD_DESCRIPTION_VECTOR)


class _NewModelBackend:
    model_name = _NEW_MODEL
    is_warm = False

    def encode(self, texts: list[str]) -> list[list[float]]:
        return [list(_NEW_DESCRIPTION_VECTOR) for _ in texts]


def _writer(store: SearchStore, embedder: _OldModelEmbedder) -> DescriptionWriter:
    return DescriptionWriter(store, embedder, default_embedding_model="old-model")


async def _switch(store: SearchStore) -> bool:
    promotion = Promotion(job_id=_JOB, target_model=_NEW_MODEL, centroid=_NEW, centroid_sum=[0.0, 0.0, 2.0, 0.0])
    vectors = np.array([_NEW, _NEW], dtype=np.float32)
    return await store.model_switch.switch_model(_COL, ["a-0", "b-0"], vectors, promotion)


async def _row_of(store: SearchStore) -> CollectionMeta:
    meta = await store.get_collection_meta(_COL)
    assert meta is not None
    return meta


@pytest.fixture
async def real(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[tuple[SearchStore, SearchPipeline]]:
    store, pipeline = await make_real_pipeline(tmp_path, monkeypatch)
    await _seed(store)
    yield store, pipeline
    await store.disconnect()


async def test_routingAfterSwitch_newCentroid_noDescriptionVector(
    real: tuple[SearchStore, SearchPipeline], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A recompute that scanned the old vectors and a description the old model embedded both finish after the
    switch: routing still scores the new centroid alone, under the new model (S8)."""
    store, pipeline = real
    # The flag and counter a promotion leaves, so that only the switch counter can tell the scan is stale.
    await store.update_collection_meta(
        replace(await _row_of(store), mutations_since_recompute=0, needs_recompute=True)
    )
    embedder = _OldModelEmbedder()
    real_scan = store.get_all_vectors

    async def scan_then_switch(collection: str) -> list[list[float]]:
        vectors = await real_scan(collection)
        assert await _switch(store)
        return vectors

    monkeypatch.setattr(store, "get_all_vectors", scan_then_switch)
    tasks: set[asyncio.Task[WriteResult]] = set()
    async with reaping(tasks):
        described = asyncio.create_task(_writer(store, embedder).apply(_COL, "default", ManualSetChange(text=_TEXT)))
        tasks.add(described)
        await embedder.started.wait()

        await pipeline.recompute_collection_meta(_COL, pipeline.global_embedder, force=True)
        embedder.release.set()
        assert (await described).outcome is DescriptionWriteOutcome.WRITTEN
    assert embedder.requested == ["old-model"]

    router = MultiCollectionRouter(
        pipeline.global_embedder,
        shortlist_size=5,
        confidence_threshold=0.0,
        embedding_model=_NEW_MODEL,
        initial_metadata=await store.get_all_collections_meta(),
        strategy="hybrid",
    )
    [(routed, score)] = router.rank_with_scores(_QUERY, await store.get_all_collections_meta())
    assert routed.active_embedding_model == _NEW_MODEL
    assert routed.centroid == _NEW
    assert routed.description == _TEXT
    assert routed.description_embedding is None
    assert score == pytest.approx(_cosine_similarity(_QUERY, _NEW))


async def test_descriptionEditDuringSwitch_textKept_noOldVector(
    real: tuple[SearchStore, SearchPipeline], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An edit that reads the row and embeds while the switch holds the lock lands after it: the text is saved, the
    old model's vector is not, and the row is marked so that a recompute embeds it with the new model (S25)."""
    store, pipeline = real
    # No earlier vector and no flag: the promotion then marks nothing, so the mark is the late write's own.
    await store.update_collection_meta(
        replace(await _row_of(store), description_embedding=None, needs_recompute=False)
    )
    embedder = _OldModelEmbedder()
    embedder.release.set()
    switching, release_switch = asyncio.Event(), asyncio.Event()
    write_row = store.model_switch._write_promoted_row

    async def held_write(*args: object) -> None:
        switching.set()
        await release_switch.wait()
        await write_row(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(store.model_switch, "_write_promoted_row", held_write)
    tasks: set[asyncio.Task[object]] = set()
    async with reaping(tasks):
        switch = asyncio.create_task(_switch(store))
        tasks.add(switch)
        await switching.wait()
        edit = asyncio.create_task(_writer(store, embedder).apply(_COL, "default", ManualSetChange(text=_TEXT)))
        tasks.add(edit)
        await until_parked(store.lock_for(_COL))
        release_switch.set()
        assert await switch
        written = await edit
    assert embedder.requested == ["old-model"] and embedder.started.is_set()
    assert written == WriteResult(DescriptionWriteOutcome.WRITTEN, VectorOutcome.KEPT_WITHOUT_VECTOR)

    row = await _row_of(store)
    assert row.description == _TEXT
    assert row.active_embedding_model == _NEW_MODEL
    assert row.centroid == _NEW
    assert row.description_embedding is None
    assert row.needs_recompute is True

    await pipeline.recompute_collection_meta(_COL, Embedder(_NewModelBackend()))
    assert (await _row_of(store)).description_embedding == pytest.approx(_NEW_DESCRIPTION_VECTOR)


# Both are registered 384-dim models, the size of the stubbed encoder's vectors.
_MODEL_B = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
_MODEL_C = "sentence-transformers/all-MiniLM-L6-v2"
_DIM = 384


def test_expiryEditDuringRebuild_kept_secondModelChangeRefused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While a rebuild job owns the row, the default expiry is saved and survives the switch, and neither another
    model nor the current one is accepted (S25)."""
    folder = tmp_path / "col-expiry"
    folder.mkdir()
    document = folder / "sample.md"
    document.write_text("# Expiry\n\nContent of the collection.\n" * 6)
    name = path_to_collection_name(str(folder))

    with make_real_app(tmp_path, monkeypatch) as (client, cfg, api_key):
        cfg.collections.append(str(folder))
        ingest_file_via_path(client, name, str(document), api_key=api_key)
        headers = {"Authorization": f"Bearer {api_key}"}

        def patch(**body: object) -> tuple[int, dict]:
            response = client.patch(f"/collections/{name}", json=body, headers=headers)
            return response.status_code, response.json()

        assert patch(embedding_model=_MODEL_B)[0] == 200
        store: SearchStore = client.app.state.search_store
        jobs = client.app.state.job_store

        async def start_rebuild() -> str:
            job = jobs.create_reindex(name, target_embedding_model=_MODEL_B)
            jobs.transition(job.job_id, {JobStatus.PENDING}, JobStatus.RUNNING)
            meta = await store.get_collection_meta(name)
            assert meta is not None
            await store.update_collection_meta(replace(meta, reindex_job_id=job.job_id))
            return job.job_id

        job_id = client.portal.call(start_rebuild)  # type: ignore[union-attr]

        assert patch(default_ttl_seconds=3600)[0] == 200
        for model in (_MODEL_C, cfg.embedding_model):
            status, body = patch(embedding_model=model)
            assert status == 409, body

        async def switch() -> bool:
            chunk_ids = [text.chunk_id async for batch in store.model_switch.read_chunk_texts(name, "default") for text in batch]
            promotion = Promotion(
                job_id=job_id,
                target_model=_MODEL_B,
                centroid=[1.0] * _DIM,
                centroid_sum=[float(len(chunk_ids))] * _DIM,
            )
            vectors = np.ones((len(chunk_ids), _DIM), dtype=np.float32)
            return await store.model_switch.switch_model(name, chunk_ids, vectors, promotion)

        assert client.portal.call(switch)  # type: ignore[union-attr]
        jobs.transition(job_id, {JobStatus.RUNNING}, JobStatus.DONE)

        detail = client.get(f"/collections/{name}", headers=headers).json()
        assert detail["default_ttl_seconds"] == 3600
        assert detail["active_embedding_model"] == _MODEL_B
        assert detail["pending_embedding_model"] is None
