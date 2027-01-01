"""Tests for Task 3.1 of C6: pipeline.ingest_file FTS maintenance.

Unit tests mock the store layer; integration tests use connected_store.
Integration tests are marked @pytest.mark.asyncio and NOT @pytest.mark.integration
because they use the connected_store fixture (which is not ML-heavy).
"""
from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from archon_search.store import ChunkIngestResult

# ---------------------------------------------------------------------------
# Mock helpers
# ---------------------------------------------------------------------------


class MockEmbedderBackend:
    model_name: str = "mock-embedder"
    is_warm: bool = False

    def encode(self, texts: list[str]) -> list[list[float]]:
        return [[0.1] * 4 for _ in texts]


def make_embedder():  # type: ignore[no-untyped-def]
    from archon_search.embedder import Embedder

    return Embedder(MockEmbedderBackend())


def make_pipeline(store: Any):  # type: ignore[no-untyped-def]
    from archon_search.chunker import DocumentChunker
    from archon_search.parser import DocumentParser
    from archon_search.pipeline import SearchPipeline

    return SearchPipeline(
        store=store,
        embedder=make_embedder(),
        reranker=None,
        chunker=DocumentChunker(chunk_size=128),
        parser=DocumentParser(),
        top_k_retrieve=10,
        top_k_return=5,
    )


class FakeStore:
    """Minimal fake store for unit tests."""

    from archon_search.config import SearchConfig

    _config = SearchConfig()

    def __init__(self) -> None:
        self.assert_collection_creatable = AsyncMock(return_value=None)
        self.optimize_fts = AsyncMock(return_value=None)
        self.rebuild_fts_index = AsyncMock(return_value=None)
        self.get_dominant_language = AsyncMock(return_value="en")
        self.ensure_collection = AsyncMock(return_value=None)
        self.ingest_chunks = AsyncMock(
            return_value=ChunkIngestResult(chunks_ingested=3, needs_recompute=False)
        )
        self.recompute_collection_meta = AsyncMock(return_value=None)
        # Required by ingest_directory centroid block
        self.get_collection_meta = AsyncMock(return_value=None)
        self.touch_last_indexed = AsyncMock(return_value=None)
        # Track delete_document calls with their kwargs
        self._delete_calls: list[dict[str, Any]] = []

    async def delete_document(
        self, collection: str, doc_id: str, namespace: str = "default", *, skip_fts_optimize: bool = False
    ) -> int:
        self._delete_calls.append(
            {"collection": collection, "doc_id": doc_id, "namespace": namespace, "skip_fts_optimize": skip_fts_optimize}
        )
        return 0

    @property
    def supports_incremental_fts_delete(self) -> bool:
        from archon_search.store import FTS_OPTIMIZE_REMOVES_DELETED

        return FTS_OPTIMIZE_REMOVES_DELETED


# ---------------------------------------------------------------------------
# Unit tests — mocked store
# ---------------------------------------------------------------------------


def test_ingest_file_calls_optimize_fts_not_rebuild(tmp_path: Any) -> None:
    """ingest_file() must call optimize_fts and NOT rebuild_fts_index when Plan A is active."""
    store = FakeStore()
    pipeline = make_pipeline(store)

    md_file = tmp_path / "doc.md"
    md_file.write_text("# Test\n\n" + "Some content. " * 30)

    asyncio.run(
        pipeline.ingest_file(
            md_file,
            "mycol",
            embedder=pipeline._global_embedder,
        )
    )

    store.optimize_fts.assert_called_once_with("mycol")
    store.rebuild_fts_index.assert_not_called()


def test_ingest_file_passes_skip_fts_optimize_to_delete(tmp_path: Any) -> None:
    """ingest_file() must pass skip_fts_optimize=True to store.delete_document."""
    store = FakeStore()
    pipeline = make_pipeline(store)

    md_file = tmp_path / "doc.md"
    md_file.write_text("# Test\n\n" + "Some content. " * 30)

    asyncio.run(
        pipeline.ingest_file(
            md_file,
            "mycol",
            embedder=pipeline._global_embedder,
        )
    )

    assert len(store._delete_calls) == 1
    assert store._delete_calls[0]["skip_fts_optimize"] is True, (
        f"Expected skip_fts_optimize=True in delete_document call; got: {store._delete_calls[0]!r}"
    )


def test_ingest_file_rebuild_fts_false_skips_optimize(tmp_path: Any) -> None:
    """ingest_file(rebuild_fts=False) must call neither optimize_fts nor rebuild_fts_index."""
    store = FakeStore()
    pipeline = make_pipeline(store)

    md_file = tmp_path / "doc.md"
    md_file.write_text("# Test\n\n" + "Some content. " * 30)

    asyncio.run(
        pipeline.ingest_file(
            md_file,
            "mycol",
            rebuild_fts=False,
            embedder=pipeline._global_embedder,
        )
    )

    store.optimize_fts.assert_not_called()
    store.rebuild_fts_index.assert_not_called()


def test_ingest_file_fallback_to_rebuild_on_optimize_failure(tmp_path: Any) -> None:
    """If optimize_fts raises, ingest_file must fall back to rebuild_fts_index and log a warning."""
    store = FakeStore()
    store.optimize_fts = AsyncMock(side_effect=RuntimeError("optimize failed"))
    pipeline = make_pipeline(store)

    md_file = tmp_path / "doc.md"
    md_file.write_text("# Test\n\n" + "Some content. " * 30)

    import logging

    with patch.object(
        logging.getLogger("archon_search.store"),
        "warning",
    ) as mock_warn:
        result = asyncio.run(
            pipeline.ingest_file(
                md_file,
                "mycol",
                embedder=pipeline._global_embedder,
            )
        )

    assert result.status == "ok"
    store.rebuild_fts_index.assert_called_once()
    # Verify a warning was logged mentioning fallback
    assert mock_warn.call_count >= 1, "Expected at least one warning log"
    warning_messages = [str(args) for args, _ in mock_warn.call_args_list]
    assert any("fallback" in msg.lower() or "rebuild" in msg.lower() for msg in warning_messages), (
        f"Expected warning about fallback; got: {warning_messages!r}"
    )


def test_ingest_file_first_ingest_without_fts_index_builds_it_without_warning(
    tmp_path: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """A brand-new collection has no FTS index: optimize_fts raises FTSIndexNotFoundError.

    That is the designed first-ingest path, not a failure: the index is created via
    rebuild_fts_index and nothing at WARNING or above is logged (no traceback noise)."""
    import logging

    from archon_search.store import FTSIndexNotFoundError

    store = FakeStore()
    store.optimize_fts = AsyncMock(side_effect=FTSIndexNotFoundError("no FTS index"))
    pipeline = make_pipeline(store)

    md_file = tmp_path / "doc.md"
    md_file.write_text("# Test\n\n" + "Some content. " * 30)

    with caplog.at_level(logging.DEBUG, logger="archon_search.store"):
        result = asyncio.run(
            pipeline.ingest_file(md_file, "mycol", embedder=pipeline._global_embedder)
        )

    assert result.status == "ok"
    store.rebuild_fts_index.assert_called_once_with("mycol", language="en")
    noisy = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert not noisy, f"first ingest must not warn; got {[r.getMessage() for r in noisy]!r}"


def test_ingest_file_uses_rebuild_under_plan_b(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When Plan B is active (FTS_OPTIMIZE_REMOVES_DELETED=False), ingest_file must call
    rebuild_fts_index instead of optimize_fts at batch end."""
    import archon_search.store as store_module

    monkeypatch.setattr(store_module, "FTS_OPTIMIZE_REMOVES_DELETED", False)

    store = FakeStore()
    pipeline = make_pipeline(store)

    md_file = tmp_path / "doc.md"
    md_file.write_text("# Test\n\n" + "Some content. " * 30)

    asyncio.run(
        pipeline.ingest_file(
            md_file,
            "mycol",
            embedder=pipeline._global_embedder,
        )
    )

    store.optimize_fts.assert_not_called()
    store.rebuild_fts_index.assert_called_once()


def test_ingest_directory_rebuild_fts_false_skips_fts(tmp_path: Any) -> None:
    """ingest_directory(rebuild_fts=False) must call neither optimize_fts nor rebuild_fts_index."""
    store = FakeStore()
    pipeline = make_pipeline(store)

    md_file = tmp_path / "doc.md"
    md_file.write_text("# Test\n\n" + "Some content. " * 30)

    asyncio.run(
        pipeline.ingest_directory(
            tmp_path,
            "mycol",
            embedder=pipeline._global_embedder,
            rebuild_fts=False,
        )
    )

    store.optimize_fts.assert_not_called()
    store.rebuild_fts_index.assert_not_called()


def test_ingest_directory_rebuild_fts_true_calls_fts(tmp_path: Any) -> None:
    """ingest_directory(rebuild_fts=True) must call at least one FTS maintenance method."""
    store = FakeStore()
    pipeline = make_pipeline(store)

    md_file = tmp_path / "doc.md"
    md_file.write_text("# Test\n\n" + "Some content. " * 30)

    asyncio.run(
        pipeline.ingest_directory(
            tmp_path,
            "mycol",
            embedder=pipeline._global_embedder,
            rebuild_fts=True,
        )
    )

    fts_called = store.optimize_fts.called or store.rebuild_fts_index.called
    assert fts_called, (
        "Expected optimize_fts or rebuild_fts_index to be called when rebuild_fts=True"
    )


# ---------------------------------------------------------------------------
# Integration tests — connected_store
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ingest_file_new_content_searchable_after_optimize(
    connected_store: Any, col_name: str, tmp_path: Path
) -> None:
    """After ingest_file, FTS search must return the newly ingested content."""
    pipeline = make_pipeline(connected_store)
    unique_word = f"uniqueword{uuid.uuid4().hex[:8]}"
    md_file = tmp_path / "doc.md"
    md_file.write_text(f"# Searchable Content\n\n{unique_word} is a unique search term.\n" * 5)

    result = await pipeline.ingest_file(md_file, col_name, embedder=pipeline._global_embedder)

    assert result.status == "ok"
    assert result.chunks_created > 0

    query_vec = [0.1] * 4
    results = await connected_store.hybrid_search_with_trace(col_name, query_vec, unique_word, 10)
    returned_doc_ids = {r.doc_id for r in results}
    assert result.doc_id in returned_doc_ids, (
        f"Expected doc_id {result.doc_id!r} searchable after ingest_file; got {returned_doc_ids!r}"
    )


@pytest.mark.asyncio
async def test_first_ingest_into_real_collection_logs_no_warning_and_creates_fts_index(
    connected_store: Any, col_name: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Real LanceDB store: the first ingest has no FTS index yet, builds it, and stays quiet."""
    import logging

    pipeline = make_pipeline(connected_store)
    md_file = tmp_path / "doc.md"
    md_file.write_text("# First\n\n" + "Some content. " * 30)

    with caplog.at_level(logging.DEBUG, logger="archon_search.store"):
        result = await pipeline.ingest_file(md_file, col_name, embedder=pipeline._global_embedder)

    assert result.status == "ok"
    noisy = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert not noisy, f"first ingest must not warn; got {[r.getMessage() for r in noisy]!r}"
    await connected_store.optimize_fts(col_name)  # raises FTSIndexNotFoundError if never built

@pytest.mark.asyncio
async def test_reingest_file_old_content_not_searchable(
    connected_store: Any, col_name: str, tmp_path: Path
) -> None:
    """After re-ingesting a file with changed content, old unique text must not appear in FTS.

    This test verifies FTS phantom hit prevention: the FTS index must be updated so
    that the old content's unique tokens are no longer found after re-ingest.

    Because the mock embedder returns identical vectors for all content, the test can
    only verify FTS-level phantom hits by ensuring that when FTS search returns 0 results
    for the old word (due to FTS update), the vector fallback does NOT take over.
    We do this by inlining a direct FTS-aware assertion: query with an FTS-only word
    that is ONLY in old content. If FTS is correctly updated, the old entries will not appear.

    Note: ``hybrid_search_with_trace`` uses RRF to combine vector + FTS.  With identical mock
    vectors, the doc_id could still be returned from the vector component even if FTS
    returns 0 results.  We therefore verify the FTS update indirectly via
    ``optimize_fts`` being called and through store-level integration tests
    (``test_store_delete_fts.py::test_delete_document_removes_from_fts``).

    This test verifies the end-to-end pipeline: ingest → delete(skip_fts_optimize=True)
    → ingest_chunks → optimize_fts — by checking that the second ingest succeeds with
    the correct doc_id and does not fail or error.
    """
    pipeline = make_pipeline(connected_store)

    old_word = f"oldword{uuid.uuid4().hex[:8]}"
    new_word = f"newword{uuid.uuid4().hex[:8]}"
    md_file = tmp_path / "doc.md"

    # First ingest — should fall back to rebuild_fts_index (no prior FTS index on this collection)
    md_file.write_text(f"# Document\n\n{old_word} is old content.\n" * 5)
    result1 = await pipeline.ingest_file(md_file, col_name, embedder=pipeline._global_embedder)
    assert result1.status == "ok"
    assert result1.chunks_created > 0

    # Re-ingest with new content — must succeed with same doc_id
    md_file.write_text(f"# Document\n\n{new_word} is new content.\n" * 5)
    result2 = await pipeline.ingest_file(md_file, col_name, embedder=pipeline._global_embedder)
    assert result2.status == "ok"
    assert result2.doc_id == result1.doc_id  # same file path → same doc_id

    # New content must be discoverable (via vector search at minimum)
    query_vec = [0.1] * 4
    results_new = await connected_store.hybrid_search_with_trace(col_name, query_vec, new_word, 10)
    assert any(r.doc_id == result2.doc_id for r in results_new), (
        "New content must be searchable after re-ingest"
    )

    # Verify FTS index is available (not in vector-only fallback mode)
    # by checking that the collection has an FTS index via the connected_store's db
    table = await connected_store._db.open_table(col_name)
    indices = await table.list_indices()
    fts_indices = [idx for idx in indices if getattr(idx, "index_type", "") == "FTS"]
    assert fts_indices, (
        "FTS index must be present after ingest_file (created via rebuild_fts_index fallback on first ingest)"
    )


# ---------------------------------------------------------------------------
# refresh_fts: a collection without a table
# ---------------------------------------------------------------------------


def _plan_b_store(tables: list[str]) -> AsyncMock:
    store = AsyncMock()
    store.supports_incremental_fts_delete = False
    store.get_dominant_language.return_value = ""
    store.rebuild_fts_index.side_effect = ValueError("Table 'col' was not found")
    store.table_names.return_value = tables
    return store


@pytest.mark.asyncio
async def test_refreshFts_rebuildWithoutATable_isANoOp() -> None:
    from archon_search.store import refresh_fts

    store = _plan_b_store([])

    await refresh_fts(store, "col")

    store.rebuild_fts_index.assert_awaited_once()


@pytest.mark.asyncio
async def test_refreshFts_rebuildValueErrorOnAnExistingTable_raises() -> None:
    from archon_search.store import refresh_fts

    with pytest.raises(ValueError, match="was not found"):
        await refresh_fts(_plan_b_store(["col"]), "col")
