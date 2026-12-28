"""Tests for MCP update_collection tool (Task 10.1).

Verifies:
- Tool #11 is registered.
- Returns updated meta dict with needs_reindex=True and pending_embedding_model set.
- Returns an error dict on unknown model (ModelValidationError → 422-equivalent).
- Returns an error dict when a reindex job is active (409-equivalent).
- Namespace isolation: returns an error when collection not found in caller's namespace.
- No-op cases: no store write when already in requested state.
- Revert case: clears pending model.
- Empty collection: sets active_embedding_model directly.
- Dimension mismatch: returns error dict.
- PENDING job status: returns 409-equivalent error.
- Stale job + no-op: store IS written to clear stale reindex_job_id.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests._collection_lock_stub import with_locked_collection_meta
from tests._fastmcp_stub import StubFastMCP, stubbed_fastmcp


def _make_mcp_app(
    pipeline: Any,
    *,
    config: Any = None,
    embedder_cache: Any = None,
    job_store: Any = None,
) -> StubFastMCP:
    with stubbed_fastmcp():
        from archon_search.server import mcp as mcp_module
        return mcp_module.create_app(
            pipeline, "default", config=config, embedder_cache=embedder_cache, job_store=job_store
        )


def _make_meta(
    name: str = "col",
    namespace: str = "default",
    active_model: str = "old-model",
    pending_model: str | None = None,
    needs_reindex: bool = False,
    reindex_job_id: str | None = None,
) -> Any:
    from archon_search.collection_meta import CollectionMeta

    return CollectionMeta(
        name=name,
        namespace=namespace,
        active_embedding_model=active_model,
        pending_embedding_model=pending_model,
        needs_reindex=needs_reindex,
        reindex_job_id=reindex_job_id,
    )


def _make_ctx(namespace: str = "default") -> MagicMock:
    ctx = MagicMock()
    ctx.meta = {"namespace": namespace}
    return ctx


def _make_config(db_path: Path, collections: list[str] | None = None) -> Any:
    from archon_search.config import SearchConfig

    cfg = SearchConfig(db_path=str(db_path))
    # Ensure the collection name "col" maps via path_to_collection_name.
    # The simplest way: set collections to a single path whose name resolves to "col".
    # path_to_collection_name uses the last path component (stem).
    if collections is not None:
        cfg.collections = collections
    else:
        cfg.collections = ["/data/col"]
    cfg.pinned_collections = []
    return cfg


# ---------------------------------------------------------------------------
# Test: tool count is 23 without a key store
# ---------------------------------------------------------------------------


def test_mcp_tool_count_is_23_without_key_store() -> None:
    """create_app must register exactly 23 tools without a key store (19 earlier tools + the 4 jobs tools)."""
    pipeline = MagicMock()
    pipeline.store = MagicMock()

    job_store = MagicMock()

    app = _make_mcp_app(pipeline, job_store=job_store)
    assert len(app.tools) == 23, f"Expected 23 tools, got {len(app.tools)}: {list(app.tools)}"


# ---------------------------------------------------------------------------
# Test 1: happy path — returns updated meta with needs_reindex=True
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_collection_returns_updated_meta(tmp_path: Path) -> None:
    """update_collection returns a dict with needs_reindex=True and pending_embedding_model set."""
    meta = _make_meta(active_model="old-model", needs_reindex=False)

    store = MagicMock()
    store.get_collection_meta = AsyncMock(return_value=meta)
    with_locked_collection_meta(store)
    store.get_stored_vector_dimension = AsyncMock(return_value=None)
    store.count_chunks = AsyncMock(return_value=5)  # > 0 → needs_reindex path
    store.update_collection_meta = AsyncMock()

    pipeline = MagicMock()
    pipeline.store = store

    job_store = MagicMock()
    job_store.get = MagicMock(return_value=None)

    config = _make_config(tmp_path)

    with patch(
        "archon_search.server.mcp.validate_embedding_model",
        new=AsyncMock(return_value=384),
    ):
        app = _make_mcp_app(pipeline, config=config, job_store=job_store)
        ctx = _make_ctx()
        result = await app.tools["update_collection"](
            collection_name="col", embedding_model="model-X", ctx=ctx
        )

    assert "error" not in result, f"Unexpected error: {result}"
    # After Task 2.6 migration, update_collection returns CollectionDetailSchema (internal fields excluded).
    # pending_embedding_model is a public field and must be present.
    assert result.get("pending_embedding_model") == "model-X"
    # needs_reindex is an internal field and must NOT appear in the response.
    assert "needs_reindex" not in result
    # Happy path writes meta to store
    store.update_collection_meta.assert_awaited_once()


# ---------------------------------------------------------------------------
# Test 2: unknown model → error with 422-equivalent message
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_collection_unknown_model_returns_error(tmp_path: Path) -> None:
    """validate_embedding_model raises ModelValidationError → returned dict has 'error' key."""
    from archon_search.model_validation import ModelValidationError

    meta = _make_meta()

    store = MagicMock()
    store.get_collection_meta = AsyncMock(return_value=meta)
    store.get_stored_vector_dimension = AsyncMock(return_value=None)

    pipeline = MagicMock()
    pipeline.store = store

    job_store = MagicMock()

    config = _make_config(tmp_path)

    with patch(
        "archon_search.server.mcp.validate_embedding_model",
        new=AsyncMock(side_effect=ModelValidationError("unknown model")),
    ):
        app = _make_mcp_app(pipeline, config=config, job_store=job_store)
        ctx = _make_ctx()
        result = await app.tools["update_collection"](
            collection_name="col", embedding_model="bad-model", ctx=ctx
        )

    assert "error" in result
    assert "422" in str(result.get("code", "")) or "validation" in str(result.get("code", "")).lower() or "model" in result["error"].lower()


# ---------------------------------------------------------------------------
# Test 3: active reindex job (RUNNING) → error with 409-equivalent message
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_collection_running_reindex_returns_error(tmp_path: Path) -> None:
    """When meta.reindex_job_id points to a RUNNING job, return a 409-equivalent error."""
    from archon_search.types import JobStatus

    meta = _make_meta(reindex_job_id="job-123")

    running_job = MagicMock()
    running_job.status = JobStatus.RUNNING

    store = MagicMock()
    store.get_collection_meta = AsyncMock(return_value=meta)
    with_locked_collection_meta(store)
    store.get_stored_vector_dimension = AsyncMock(return_value=None)

    pipeline = MagicMock()
    pipeline.store = store

    job_store = MagicMock()
    job_store.get = MagicMock(return_value=running_job)

    config = _make_config(tmp_path)

    with patch(
        "archon_search.server.mcp.validate_embedding_model",
        new=AsyncMock(return_value=384),
    ):
        app = _make_mcp_app(pipeline, config=config, job_store=job_store)
        ctx = _make_ctx()
        result = await app.tools["update_collection"](
            collection_name="col", embedding_model="model-X", ctx=ctx
        )

    assert "error" in result
    code = result.get("code", "")
    assert "409" in str(code) or "conflict" in str(code).lower() or "reindex" in result["error"].lower()


# ---------------------------------------------------------------------------
# Test 4: namespace isolation — meta not found for caller's namespace
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_collection_namespace_isolation(tmp_path: Path) -> None:
    """When get_collection_meta returns None for caller's namespace, return an error."""
    store = MagicMock()
    store.get_collection_meta = AsyncMock(return_value=None)  # not in caller's namespace

    pipeline = MagicMock()
    pipeline.store = store

    job_store = MagicMock()
    config = _make_config(tmp_path)

    app = _make_mcp_app(pipeline, config=config, job_store=job_store)
    ctx = _make_ctx(namespace="tenant-A")
    # BE-5: namespace now comes from _get_request_namespace(), not ctx.meta.
    with patch("archon_search.server.mcp._get_request_namespace", return_value="tenant-A"):
        result = await app.tools["update_collection"](
            collection_name="col", embedding_model="model-X", ctx=ctx
        )

    assert "error" in result
    # The store should have been called with the caller's namespace
    store.get_collection_meta.assert_awaited_once_with("col", namespace="tenant-A")


# ---------------------------------------------------------------------------
# Test 5: no-op case 1 — active == requested and pending is None → no store write
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_collection_noop_active_equals_requested(tmp_path: Path) -> None:
    """When active == requested and pending is None, no store write and returns meta."""
    meta = _make_meta(active_model="model-X", pending_model=None)

    store = MagicMock()
    store.get_collection_meta = AsyncMock(return_value=meta)
    with_locked_collection_meta(store)
    store.get_stored_vector_dimension = AsyncMock(return_value=None)
    store.update_collection_meta = AsyncMock()

    pipeline = MagicMock()
    pipeline.store = store

    job_store = MagicMock()
    job_store.get = MagicMock(return_value=None)

    config = _make_config(tmp_path)

    with patch(
        "archon_search.server.mcp.validate_embedding_model",
        new=AsyncMock(return_value=384),
    ):
        app = _make_mcp_app(pipeline, config=config, job_store=job_store)
        ctx = _make_ctx()
        result = await app.tools["update_collection"](
            collection_name="col", embedding_model="model-X", ctx=ctx
        )

    assert "error" not in result
    # No-op: store must NOT be written
    store.update_collection_meta.assert_not_awaited()


# ---------------------------------------------------------------------------
# Test 6: no-op case 2 — pending == requested → no store write
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_collection_noop_pending_equals_requested(tmp_path: Path) -> None:
    """When pending == requested, no store write and returns meta."""
    meta = _make_meta(active_model="old-model", pending_model="model-X")

    store = MagicMock()
    store.get_collection_meta = AsyncMock(return_value=meta)
    with_locked_collection_meta(store)
    store.get_stored_vector_dimension = AsyncMock(return_value=None)
    store.update_collection_meta = AsyncMock()

    pipeline = MagicMock()
    pipeline.store = store

    job_store = MagicMock()
    job_store.get = MagicMock(return_value=None)

    config = _make_config(tmp_path)

    with patch(
        "archon_search.server.mcp.validate_embedding_model",
        new=AsyncMock(return_value=384),
    ):
        app = _make_mcp_app(pipeline, config=config, job_store=job_store)
        ctx = _make_ctx()
        result = await app.tools["update_collection"](
            collection_name="col", embedding_model="model-X", ctx=ctx
        )

    assert "error" not in result
    # No-op: store must NOT be written
    store.update_collection_meta.assert_not_awaited()


# ---------------------------------------------------------------------------
# Test 7: revert case — pending is not None and active == requested → clears pending
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_collection_revert_clears_pending(tmp_path: Path) -> None:
    """When pending != None and active == requested, clears pending_embedding_model and writes store."""
    meta = _make_meta(active_model="model-A", pending_model="model-B")

    store = MagicMock()
    store.get_collection_meta = AsyncMock(return_value=meta)
    with_locked_collection_meta(store)
    store.get_stored_vector_dimension = AsyncMock(return_value=None)
    store.update_collection_meta = AsyncMock()

    pipeline = MagicMock()
    pipeline.store = store

    job_store = MagicMock()
    job_store.get = MagicMock(return_value=None)

    config = _make_config(tmp_path)

    with patch(
        "archon_search.server.mcp.validate_embedding_model",
        new=AsyncMock(return_value=384),
    ):
        app = _make_mcp_app(pipeline, config=config, job_store=job_store)
        ctx = _make_ctx()
        # Request active model — this reverts the pending change
        result = await app.tools["update_collection"](
            collection_name="col", embedding_model="model-A", ctx=ctx
        )

    assert "error" not in result
    assert result.get("pending_embedding_model") is None
    # needs_reindex is an internal field and must NOT appear in the response.
    assert "needs_reindex" not in result
    store.update_collection_meta.assert_awaited_once()


# ---------------------------------------------------------------------------
# Test 8: empty collection (chunk_count == 0) — model set directly as active
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_collection_empty_collection_sets_active_model(tmp_path: Path) -> None:
    """When chunk_count == 0, model is set directly as active_embedding_model, no reindex needed."""
    meta = _make_meta(active_model="old-model")
    meta.description = "a meta-only collection"
    meta.description_embedding = [0.1, 0.2]

    store = MagicMock()
    store.get_collection_meta = AsyncMock(return_value=meta)
    with_locked_collection_meta(store)
    store.get_stored_vector_dimension = AsyncMock(return_value=None)
    store.count_chunks = AsyncMock(return_value=0)  # empty collection
    store.update_collection_meta = AsyncMock()

    pipeline = MagicMock()
    pipeline.store = store

    job_store = MagicMock()
    job_store.get = MagicMock(return_value=None)

    config = _make_config(tmp_path)

    with patch(
        "archon_search.server.mcp.validate_embedding_model",
        new=AsyncMock(return_value=384),
    ):
        app = _make_mcp_app(pipeline, config=config, job_store=job_store)
        ctx = _make_ctx()
        result = await app.tools["update_collection"](
            collection_name="col", embedding_model="new-model", ctx=ctx
        )

    assert "error" not in result
    # After Task 2.6 migration, active_embedding_model is renamed to embedding_model.
    assert result.get("embedding_model") == "new-model"
    assert result.get("pending_embedding_model") is None
    # needs_reindex is an internal field and must NOT appear in the response.
    assert "needs_reindex" not in result
    store.update_collection_meta.assert_awaited_once()
    saved = store.update_collection_meta.call_args[0][0]
    assert saved.description == "a meta-only collection"
    assert saved.description_embedding is None, "the old model's description vector must not outlive the switch"


# ---------------------------------------------------------------------------
# Test 9: dimension mismatch → error dict returned
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_collection_dimension_mismatch_returns_error(tmp_path: Path) -> None:
    """When stored_dim != new_dim, return an error dict."""
    meta = _make_meta(active_model="old-model")

    store = MagicMock()
    store.get_collection_meta = AsyncMock(return_value=meta)
    store.get_stored_vector_dimension = AsyncMock(return_value=768)  # stored dimension

    pipeline = MagicMock()
    pipeline.store = store

    job_store = MagicMock()
    job_store.get = MagicMock(return_value=None)

    config = _make_config(tmp_path)

    with patch(
        "archon_search.server.mcp.validate_embedding_model",
        new=AsyncMock(return_value=384),  # new model produces different dimension
    ):
        app = _make_mcp_app(pipeline, config=config, job_store=job_store)
        ctx = _make_ctx()
        result = await app.tools["update_collection"](
            collection_name="col", embedding_model="new-model", ctx=ctx
        )

    assert "error" in result
    assert "dimension" in result["error"].lower() or "mismatch" in result["error"].lower()


# ---------------------------------------------------------------------------
# Test 10: PENDING job status → 409-equivalent error
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_collection_pending_reindex_returns_error(tmp_path: Path) -> None:
    """When meta.reindex_job_id points to a PENDING job, return a 409-equivalent error."""
    from archon_search.types import JobStatus

    meta = _make_meta(reindex_job_id="job-456")

    pending_job = MagicMock()
    pending_job.status = JobStatus.PENDING

    store = MagicMock()
    store.get_collection_meta = AsyncMock(return_value=meta)
    with_locked_collection_meta(store)
    store.get_stored_vector_dimension = AsyncMock(return_value=None)

    pipeline = MagicMock()
    pipeline.store = store

    job_store = MagicMock()
    job_store.get = MagicMock(return_value=pending_job)

    config = _make_config(tmp_path)

    with patch(
        "archon_search.server.mcp.validate_embedding_model",
        new=AsyncMock(return_value=384),
    ):
        app = _make_mcp_app(pipeline, config=config, job_store=job_store)
        ctx = _make_ctx()
        result = await app.tools["update_collection"](
            collection_name="col", embedding_model="model-X", ctx=ctx
        )

    assert "error" in result
    code = result.get("code", "")
    assert "conflict" in str(code).lower() or "reindex" in result["error"].lower()


# ---------------------------------------------------------------------------
# Test 11: stale job + no-op → store IS written to clear stale reindex_job_id
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_collection_stale_job_noop_writes_store(tmp_path: Path) -> None:
    """Stale reindex_job_id (job DONE) + no-op branch → store IS written to clear stale ID."""
    from archon_search.types import JobStatus

    meta = _make_meta(
        active_model="model-X",
        pending_model=None,
        reindex_job_id="job-stale",  # stale job
    )

    done_job = MagicMock()
    done_job.status = JobStatus.DONE

    store = MagicMock()
    store.get_collection_meta = AsyncMock(return_value=meta)
    with_locked_collection_meta(store)
    store.get_stored_vector_dimension = AsyncMock(return_value=None)
    store.update_collection_meta = AsyncMock()

    pipeline = MagicMock()
    pipeline.store = store

    job_store = MagicMock()
    job_store.get = MagicMock(return_value=done_job)

    config = _make_config(tmp_path)

    with patch(
        "archon_search.server.mcp.validate_embedding_model",
        new=AsyncMock(return_value=384),
    ):
        app = _make_mcp_app(pipeline, config=config, job_store=job_store)
        ctx = _make_ctx()
        # Request the same model as active → no-op branch, but stale_cleared=True
        result = await app.tools["update_collection"](
            collection_name="col", embedding_model="model-X", ctx=ctx
        )

    assert "error" not in result
    # stale_cleared=True → store MUST be written even though it's a no-op for the model state
    store.update_collection_meta.assert_awaited_once()
    # reindex_job_id is an internal field and must NOT appear in the response after Task 2.6 migration.
    assert "reindex_job_id" not in result
