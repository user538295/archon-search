"""Search, explain and export across a model switch on a real LanceDB (S17 BE-14, S7, S26).

Each test lets a switch run in the middle of a read, after the row was read with the old model, and checks that what
comes back was made of one model: the query vector, the stored vectors and the model named.
"""

from __future__ import annotations

import base64
import json
import struct
import tarfile
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest

from archon_search._types import ChunkRecord
from archon_search.chunker import DocumentChunker
from archon_search.collection_meta import CollectionMeta
from archon_search.config import SearchConfig
from archon_search.constants import DEFAULT_NAMESPACE
from archon_search.embedder import Embedder
from archon_search.jobs.store import JobStore
from archon_search.model_switch_store import Promotion
from archon_search.parser import DocumentParser
from archon_search.pipeline import SearchPipeline
from archon_search.reranker import Reranker
from archon_search.server.routes_export import _export_task
from archon_search.services.authz import AuthIdentity
from archon_search.services.explain_command import ExplainCommand
from archon_search.services.explain_service import ExplainService
from archon_search.services.search_command import (
    SearchCommand,
    SearchWithContextCommand,
)
from archon_search.services.search_service import SearchService
from archon_search.store import SearchStore
from archon_search.types import JobStatus
from tests._model_dependent_embedder import model_vector

pytestmark = pytest.mark.integration

_OLD_MODEL = "old-model"
_NEW_MODEL = "new-model"
_DIM = 8
_JOB = "0f1e2d3c-1111-2222-3333-444455556666"
_COL = "docs"
_OTHER = "other"
_QUERY = "alpha"
_CALLER = AuthIdentity(namespace=DEFAULT_NAMESPACE, admin=False)
_DOC_ID = "a" * 64
_TEXTS = ("alpha first", "alpha second", "alpha third")


class _Backend:
    def __init__(self, model_name: str) -> None:
        self.model_name = model_name
        self.is_warm = False

    def encode(self, texts: list[str]) -> list[list[float]]:
        self.is_warm = True  # or the search would serve a cold model full-text only
        return [model_vector(self.model_name, text, _DIM) for text in texts]


class _RerankerBackend:
    is_warm = False

    def predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        return [0.5] * len(pairs)


def _embedder(model: str) -> Embedder:
    return Embedder(_Backend(model))


def _config() -> SearchConfig:
    config = SearchConfig()
    config.embedding_model = _OLD_MODEL
    return config


def _cache() -> MagicMock:
    cache = MagicMock()
    cache.get_or_load = AsyncMock(side_effect=_embedder)
    return cache


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[SearchStore]:
    search_store = SearchStore(tmp_path / "db")
    await search_store.connect()
    yield search_store
    await search_store.disconnect()


def _pipeline(store: SearchStore) -> SearchPipeline:
    return SearchPipeline(
        store=store,
        embedder=_embedder(_OLD_MODEL),
        reranker=Reranker(_RerankerBackend()),
        chunker=DocumentChunker(chunk_size=128),
        parser=DocumentParser(),
        top_k_retrieve=10,
        top_k_return=5,
    )


def _chunks(collection: str) -> list[ChunkRecord]:
    return [
        ChunkRecord(
            doc_id=_DOC_ID,
            chunk_id=f"{_DOC_ID}-{index:06d}",
            text=text,
            vector=model_vector(_OLD_MODEL, text, _DIM),
            source_path=f"/tmp/{collection}.md",
            indexed_at="2026-01-01T00:00:00.000000Z",
        )
        for index, text in enumerate(_TEXTS)
    ]


async def _seed(store: SearchStore, collection: str = _COL) -> None:
    """A collection on the old model with a model change pending under job ``_JOB``."""
    await store.ensure_collection(collection, _DIM)
    await store.ingest_chunks(collection, _chunks(collection))
    await store.rebuild_fts_index(collection)
    await store.update_collection_meta(
        CollectionMeta(
            name=collection,
            centroid=model_vector(_OLD_MODEL, _TEXTS[0], _DIM),
            doc_count=1,
            chunk_count=len(_TEXTS),
            active_embedding_model=_OLD_MODEL,
            pending_embedding_model=_NEW_MODEL,
            reindex_job_id=_JOB,
        )
    )


async def _switch(store: SearchStore) -> None:
    ids = [chunk.chunk_id for chunk in _chunks(_COL)]
    vectors = np.asarray([model_vector(_NEW_MODEL, text, _DIM) for text in _TEXTS], dtype=np.float32)
    assert await store.model_switch.switch_model(
        _COL, ids, vectors, Promotion(_JOB, _NEW_MODEL, vectors[0].tolist(), None)
    )


def _switch_before_first_call(
    monkeypatch: pytest.MonkeyPatch, store: SearchStore, method: str, *, calls: list[tuple[Any, ...]] | None = None
) -> None:
    """Run the switch when *method* of the store is first called, before it reads; record every call's arguments."""
    real: Callable[..., Awaitable[Any]] = getattr(store, method)
    switched = False

    async def crossing(*args: Any, **kwargs: Any) -> Any:
        nonlocal switched
        if not switched:
            switched = True
            await _switch(store)
        if calls is not None:
            calls.append(args)
        return await real(*args, **kwargs)

    monkeypatch.setattr(store, method, crossing)


def _query_vectors(calls: list[tuple[Any, ...]], collection: str = _COL) -> list[list[float]]:
    return [args[1] for args in calls if args[0] == collection]


_OLD_QUERY = model_vector(_OLD_MODEL, _QUERY, _DIM)
_NEW_QUERY = model_vector(_NEW_MODEL, _QUERY, _DIM)


async def test_searchWithContextMultiAndExplain_acrossSwitch_oneModel(
    store: SearchStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = SearchService(_pipeline(store), _config(), embedder_cache=_cache())
    await _seed(store)
    searches: list[tuple[Any, ...]] = []
    _switch_before_first_call(monkeypatch, store, "fetch_adjacent_chunks")  # the search is done, its context is not
    real_search = store.hybrid_search_with_trace

    async def recorded(*args: Any, **kwargs: Any) -> Any:
        searches.append(args)
        return await real_search(*args, **kwargs)

    monkeypatch.setattr(store, "hybrid_search_with_trace", recorded)

    outcome = await service.search_with_context(
        SearchWithContextCommand(query=_QUERY, collection=_COL, context_window=1), _CALLER
    )

    assert _query_vectors(searches) == [_OLD_QUERY, _NEW_QUERY]
    assert outcome.embedding_model == _NEW_MODEL
    assert outcome.results


async def test_search_acrossSwitch_rereadsRowAndEmbedsWithNewModel(
    store: SearchStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = SearchService(_pipeline(store), _config(), embedder_cache=_cache())
    await _seed(store)
    searches: list[tuple[Any, ...]] = []
    _switch_before_first_call(monkeypatch, store, "hybrid_search_with_trace", calls=searches)

    outcome = await service.search(SearchCommand(query=_QUERY, collection=_COL), _CALLER)

    assert _query_vectors(searches) == [_OLD_QUERY, _NEW_QUERY]
    assert outcome.embedding_model == _NEW_MODEL


async def test_searchMulti_switchOfOneNamedCollection_rereadsEveryRow(
    store: SearchStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = SearchService(_pipeline(store), _config(), embedder_cache=_cache())
    await _seed(store)
    await _seed(store, _OTHER)
    _switch_before_first_call(monkeypatch, store, "hybrid_search_with_trace")

    outcome = await service.search(SearchCommand(query=_QUERY, collections=(_OTHER, _COL)), _CALLER)

    # The switched collection is on another model than the fan-out's now, so the repeat leaves it out.
    assert [(e.name, e.reason) for e in outcome.excluded_collections] == [(_COL, "embedding_model_mismatch")]
    assert {hit.result.collection for hit in outcome.results} == {_OTHER}


@pytest.mark.parametrize("command", [{"collection": _COL}, {"collections": (_COL,)}], ids=["pinned", "fanout"])
async def test_explain_acrossSwitch_oneModel(
    store: SearchStore, monkeypatch: pytest.MonkeyPatch, command: dict[str, Any]
) -> None:
    service = ExplainService(_pipeline(store), _config(), embedder_cache=_cache())
    await _seed(store)
    searches: list[tuple[Any, ...]] = []
    _switch_before_first_call(monkeypatch, store, "hybrid_search_with_trace", calls=searches)

    outcome = await service.explain(ExplainCommand(query=_QUERY, **command), _CALLER)

    if "collection" in command:
        assert _query_vectors(searches) == [_OLD_QUERY, _NEW_QUERY]
        assert outcome.embedding_model == _NEW_MODEL
    else:
        assert [e.reason for e in outcome.excluded_collections] == ["embedding_model_mismatch"]
        assert outcome.results == ()


async def test_explainRouted_switchAfterRanking_rereadsChosenRow_dropsRoutingVector(
    store: SearchStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = _pipeline(store)
    service = ExplainService(pipeline, _config(), embedder_cache=_cache())
    await _seed(store)
    searches: list[tuple[Any, ...]] = []
    real_search = store.hybrid_search_with_trace

    async def recorded(*args: Any, **kwargs: Any) -> Any:
        searches.append(args)
        return await real_search(*args, **kwargs)

    monkeypatch.setattr(store, "hybrid_search_with_trace", recorded)
    real_all_meta = pipeline.get_all_collections_meta

    async def ranked_then_switched(**kwargs: Any) -> list[CollectionMeta]:
        rows = await real_all_meta(**kwargs)
        await _switch(store)  # whole switch before the chosen collection's read starts
        return rows

    monkeypatch.setattr(pipeline, "get_all_collections_meta", ranked_then_switched)

    outcome = await service.explain(ExplainCommand(query=_QUERY), _CALLER)

    assert outcome.embedding_model == _NEW_MODEL
    assert _query_vectors(searches) == [_NEW_QUERY]


async def test_export_overlappingSwitch_vectorsMatchManifestModel(
    store: SearchStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _seed(store)
    real_rows = store.list_chunks_raw
    switched = False

    async def rows_then_switch(collection: str, namespace: str) -> AsyncIterator[dict]:
        nonlocal switched
        async for row in real_rows(collection, namespace):
            yield row
        if not switched:  # every old vector is written, the collection row is not read yet
            switched = True
            await _switch(store)

    monkeypatch.setattr(store, "list_chunks_raw", rows_then_switch)
    jobs = JobStore(path=tmp_path / "jobs.json")
    archive = tmp_path / "exports" / "docs.tar.gz"
    temp = tmp_path / "exports" / ".docs.jsonl.tmp"
    job = jobs.create_export(
        collection=_COL, output_path=str(archive), tmp_path=str(temp), namespace=DEFAULT_NAMESPACE
    )

    await _export_task(job, jobs, store, _config())

    finished = jobs.get(job.job_id)
    assert finished is not None and finished.status == JobStatus.DONE
    assert finished.progress == {"processed": len(_TEXTS), "total": len(_TEXTS), "phase": "packaging"}
    with tarfile.open(archive, "r:gz") as tf:
        manifest = json.loads(tf.extractfile("manifest.json").read())  # type: ignore[union-attr]
        docs = [json.loads(line) for line in tf.extractfile("documents.jsonl").read().splitlines()]  # type: ignore[union-attr]
    assert manifest["active_embedding_model"] == _NEW_MODEL
    assert manifest["doc_count"] == len(_TEXTS) == len(docs)
    for doc in docs:
        vector = list(struct.unpack(f"<{_DIM}f", base64.standard_b64decode(doc["vector"])))
        assert vector == model_vector(_NEW_MODEL, doc["text"], _DIM)
    assert not temp.exists()
