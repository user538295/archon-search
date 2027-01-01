"""Overlapping loads of one document store one copy of it (S48).

A load deletes the document's chunks and then adds the new ones, each under its own store call, so two loads of one
``source_path`` that interleave between the two would both add. Real LanceDB store and real pipeline; the overlap is
forced with events.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from archon_search.constants import DEFAULT_NAMESPACE
from archon_search.store import SearchStore, doc_id_for_source_path
from tests.pipeline.conftest import make_pipeline

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_LOADS_PER_KIND = 2
_LOADS = 2 * _LOADS_PER_KIND


async def test_overlappingLoadsOfOneDocument_storeOneCopy(
    connected_store: SearchStore, col_name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # One chunk per batch, so a load has writes left after its first one: the whole write must be one at a time.
    monkeypatch.setattr("archon_search.pipeline._INGEST_CHUNK_BATCH_SIZE", 1)
    text = "# Title\n\n" + "A sentence that fills the chunk. " * 200
    document = tmp_path / "doc.md"
    document.write_text(text)
    pipeline = make_pipeline(connected_store)
    embedder = pipeline._global_embedder

    release = asyncio.Event()
    held = 0
    real_ingest_chunks = connected_store.ingest_chunks

    async def held_ingest_chunks(*args: Any, **kwargs: Any) -> Any:
        nonlocal held
        if kwargs["_is_continuation"]:
            held += 1
            await release.wait()
        return await real_ingest_chunks(*args, **kwargs)

    monkeypatch.setattr(connected_store, "ingest_chunks", held_ingest_chunks)

    file_loads = [
        asyncio.create_task(pipeline.ingest_file(document, col_name, embedder=embedder))
        for _ in range(_LOADS_PER_KIND)
    ]
    text_loads = [
        asyncio.create_task(
            pipeline.ingest_documents(
                [{"text": text, "source_path": str(document)}], col_name, embedder=embedder
            )
        )
        for _ in range(_LOADS_PER_KIND)
    ]

    # Every load is at the write, or waiting for the one that is.
    key = (col_name.casefold(), doc_id_for_source_path(document))
    async with asyncio.timeout(10):
        while held < _LOADS and getattr(pipeline._document_locks._entries.get(key), "users", 0) < _LOADS:
            await asyncio.sleep(0.01)
    release.set()

    results = await asyncio.gather(*file_loads)
    results += [result for batch in await asyncio.gather(*text_loads) for result in batch]
    assert [result.status for result in results] == ["ok"] * _LOADS
    assert len({result.doc_id for result in results}) == 1
    chunks = results[0].chunks_created
    assert chunks > 1
    stored = [row["chunk_id"] async for row in connected_store.list_chunks_raw(col_name, DEFAULT_NAMESPACE)]
    assert sorted(stored) == [f"{results[0].doc_id}-{index:06d}" for index in range(chunks)]


@pytest.mark.parametrize("documents", [1, 2], ids=["one-document", "two-documents"])
async def test_overlappingLoadsIntoOneCollection_allSucceed(
    connected_store: SearchStore, col_name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, documents: int
) -> None:
    paths = [tmp_path / f"doc-{index % documents}.md" for index in range(_LOADS_PER_KIND)]
    for path in paths:
        path.write_text(f"# {path.stem}\n\nThe text of {path.stem}.")
    pipeline = make_pipeline(connected_store)
    embedder = pipeline._global_embedder

    # Every load has written before any of them refreshes the full-text index, so the refreshes overlap.
    written = asyncio.Barrier(_LOADS)
    real_optimize_fts = connected_store.optimize_fts

    async def optimize_fts_together(collection: str) -> None:
        async with asyncio.timeout(10):
            await written.wait()
        await real_optimize_fts(collection)

    monkeypatch.setattr(connected_store, "optimize_fts", optimize_fts_together)

    # The first round builds the collection's index, the second one updates it.
    for _ in range(2):
        batches = await asyncio.gather(
            *(pipeline.ingest_file(path, col_name, embedder=embedder) for path in paths),
            *(
                pipeline.ingest_documents(
                    [{"text": path.read_text(), "source_path": str(path)}], col_name, embedder=embedder
                )
                for path in paths
            ),
        )
        results = batches[:_LOADS_PER_KIND] + [result for batch in batches[_LOADS_PER_KIND:] for result in batch]
        assert [result.status for result in results] == ["ok"] * _LOADS

    stored = [row["doc_id"] async for row in connected_store.list_chunks_raw(col_name, DEFAULT_NAMESPACE)]
    assert sorted(stored) == sorted({result.doc_id for result in results})
