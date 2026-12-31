"""``DocumentsService.delete`` for the caller's own collection, over a real store and pipeline (BE-3)."""
from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from archon_search._types import ChunkRecord
from archon_search.config import SearchConfig
from archon_search.pipeline import SearchPipeline
from archon_search.services.authz import AuthIdentity
from archon_search.services.documents_service import (
    DocumentsDeleteCommand,
    DocumentsDeleteOutcome,
    DocumentsService,
)
from archon_search.store import SearchStore
from tests.integration.conftest import make_real_pipeline

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

_DIM = 4
_DOC_ID = hashlib.sha256(b"doc").hexdigest()
_ADMIN = AuthIdentity(namespace="default", admin=True)
_NORMAL = AuthIdentity(namespace="default", admin=False)


@pytest.fixture
def graph() -> AsyncMock:
    return AsyncMock()


@pytest_asyncio.fixture
async def real(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, graph: AsyncMock
) -> AsyncIterator[tuple[SearchStore, SearchPipeline]]:
    store, pipeline = await make_real_pipeline(tmp_path, monkeypatch, graph_store=graph)
    try:
        yield store, pipeline
    finally:
        await store.disconnect()


async def _seed(store: SearchStore, collection: str, *, acl: list[str] | None = None) -> None:
    await store.ensure_collection(collection, _DIM, namespace="default")
    chunk = ChunkRecord(
        doc_id=_DOC_ID,
        chunk_id=f"{_DOC_ID}-000000",
        text="text",
        vector=[0.1] * _DIM,
        source_path="/d/doc.md",
        indexed_at="2024-01-01T00:00:00+00:00",
        acl=acl,
    )
    await store.ingest_chunks(collection, [chunk], embedding_model="m", namespace="default")


async def test_documentsDelete_hiddenRefusalSkipsGraphAndFinalize(
    real: tuple[SearchStore, SearchPipeline], graph: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, pipeline = real
    await _seed(store, "col", acl=["team-b"])
    finalize = AsyncMock()
    monkeypatch.setattr(pipeline, "finalize_after_removal", finalize)

    service = DocumentsService(store, pipeline=pipeline)
    outcome = await service.delete(DocumentsDeleteCommand("col", _DOC_ID), _NORMAL)

    assert outcome == DocumentsDeleteOutcome(deleted=0)
    assert graph.method_calls == []
    finalize.assert_not_awaited()
    assert await store.count_chunks("col", "default") == 1


async def test_documentsDelete_neverSyncedFolder(real: tuple[SearchStore, SearchPipeline], tmp_path: Path) -> None:
    store, pipeline = real
    config = SearchConfig(
        db_path=str(tmp_path / "db"), collections=[str(tmp_path / "folder"), str(tmp_path / "leftover")]
    )
    for name in ("leftover", "orphan"):  # tables without a metadata row
        await _seed(store, name)
        await store.delete_collection_meta(name, "default")
    service = DocumentsService(store, config, pipeline=pipeline)
    other = AuthIdentity(namespace="team-b", admin=False)

    for name in ("folder", "leftover"):
        command = DocumentsDeleteCommand(name, _DOC_ID)
        for caller in (_NORMAL, _ADMIN):
            assert await service.delete(command, caller) == DocumentsDeleteOutcome(deleted=0)
        assert await service.delete(command, other) is None
    assert await service.delete(DocumentsDeleteCommand("orphan", _DOC_ID), _NORMAL) is None
    for name in ("leftover", "orphan"):
        assert await store.count_chunks(name, "default") == 1


async def test_documentsDelete_adminRemovesOwnHiddenDocument(real: tuple[SearchStore, SearchPipeline]) -> None:
    store, pipeline = real
    await _seed(store, "col", acl=["team-b"])

    service = DocumentsService(store, pipeline=pipeline)
    outcome = await service.delete(DocumentsDeleteCommand("col", _DOC_ID), _ADMIN)

    assert outcome == DocumentsDeleteOutcome(deleted=1)
    assert await store.count_chunks("col", "default") == 0
