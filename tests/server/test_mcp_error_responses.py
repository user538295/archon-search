"""Tests for structured MCP error responses"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from archon_search.config import SearchConfig
from tests._fastmcp_stub import StubFastMCP, stubbed_fastmcp
from tests._mcp_ingest_state import ingest_app_state

# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _make_app(pipeline: MagicMock, config: SearchConfig | None = None) -> StubFastMCP:
    with stubbed_fastmcp():
        from archon_search.server import mcp as mcp_module
        return mcp_module.create_app(  # type: ignore[call-arg]
            pipeline, "default", writer=None, config=config, app_state=ingest_app_state(pipeline, config)
        )


# ---------------------------------------------------------------------------
# Tests — : structured MCP error responses
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_search_error_returns_structured_error() -> None:
    """When pipeline.search() raises, tool returns dict with error and code keys."""
    pipeline = MagicMock()
    pipeline.get_collection_meta = AsyncMock(return_value=MagicMock())
    pipeline.search = AsyncMock(side_effect=RuntimeError("boom"))
    pipeline.warmup_models = AsyncMock(return_value=True)
    app = _make_app(pipeline, config=SearchConfig())
    result = await app.tools["search"](query="q", collection="col")
    assert isinstance(result, dict)
    assert set(result.keys()) == {"error", "code"}
    assert result["code"] == "internal_error"
    # Sanitized: the exception text is logged, never echoed on the wire.
    assert result["error"] == "search failed"


@pytest.mark.asyncio
async def test_search_with_context_error_returns_structured_error() -> None:
    """When pipeline.search_with_context() raises, tool returns structured error dict."""
    pipeline = MagicMock()
    pipeline.get_collection_meta = AsyncMock(return_value=MagicMock())
    pipeline.search_with_context = AsyncMock(side_effect=RuntimeError("swc boom"))
    pipeline.warmup_models = AsyncMock(return_value=True)
    app = _make_app(pipeline, config=SearchConfig())
    result = await app.tools["search_with_context"](query="q", collection="col")
    pipeline.search_with_context.assert_awaited_once()
    assert result == {"error": "search failed", "code": "internal_error"}


@pytest.mark.asyncio
async def test_ingest_file_error_has_internal_error_code(tmp_path: Path) -> None:
    """When pipeline.ingest_file() raises, tool returns code='internal_error'."""
    pipeline = MagicMock()
    pipeline.ingest_file = AsyncMock(side_effect=OSError("no file"))
    app = _make_app(pipeline)
    (tmp_path / "file.txt").write_text("text")
    result = await app.tools["ingest_file"](path=str(tmp_path / "file.txt"), collection="col")
    assert isinstance(result, dict)
    assert result.get("code") == "internal_error"
    assert "error" in result


@pytest.mark.asyncio
async def test_ingest_directory_error_returns_structured_error(tmp_path: Path) -> None:
    """When pipeline.ingest_directory() raises, tool returns structured error dict."""
    pipeline = MagicMock()
    pipeline.ingest_directory = AsyncMock(side_effect=RuntimeError("dir error"))
    app = _make_app(pipeline)
    result = await app.tools["ingest_directory"](path=str(tmp_path), collection="col")
    assert isinstance(result, dict)
    assert result.get("code") == "internal_error"


@pytest.mark.asyncio
async def test_list_collections_error_returns_structured_error() -> None:
    """When the metadata read raises, tool returns structured error dict."""
    pipeline = MagicMock()
    pipeline.store.get_all_collections_meta = AsyncMock(side_effect=RuntimeError("store error"))
    app = _make_app(pipeline)
    result = await app.tools["list_collections"]()
    assert isinstance(result, dict)
    assert result.get("code") == "metadata_store_error"


@pytest.mark.asyncio
async def test_get_collection_meta_not_found_has_not_found_code() -> None:
    """When collection is missing, tool returns code='not_found' with collection name in error."""
    pipeline = MagicMock()
    pipeline.store.get_collection_meta = AsyncMock(return_value=None)
    app = _make_app(pipeline)
    result = await app.tools["get_collection_meta"](name="nonexistent")
    assert result == {"error": "Collection 'nonexistent' not found", "code": "not_found"}


@pytest.mark.asyncio
async def test_get_collection_meta_exception_has_internal_error_code() -> None:
    """An unexpected failure (not the metadata read) answers code='internal_error'."""
    pipeline = MagicMock()
    pipeline.store.get_collection_meta = AsyncMock(return_value=MagicMock())
    app = _make_app(pipeline)
    with patch(
        "archon_search.services.collections_service.CollectionsService.detail",
        AsyncMock(side_effect=RuntimeError("boom")),
    ):
        result = await app.tools["get_collection_meta"](name="col")
    assert result.get("code") == "internal_error"


@pytest.mark.asyncio
async def test_list_documents_error_returns_structured_error() -> None:
    """When the store read raises unexpectedly, tool returns structured error dict."""
    pipeline = MagicMock()
    pipeline.store.get_collection_meta = AsyncMock(return_value=MagicMock())
    pipeline.store.list_documents = AsyncMock(side_effect=RuntimeError("list error"))
    app = _make_app(pipeline)
    result = await app.tools["list_documents"](collection="col")
    assert isinstance(result, dict)
    assert result.get("code") == "internal_error"


@pytest.mark.asyncio
async def test_list_expiring_documents_error_returns_structured_error() -> None:
    """When the store read raises unexpectedly, tool returns structured error dict."""
    pipeline = MagicMock()
    pipeline.store.get_collection_meta = AsyncMock(return_value=MagicMock())
    pipeline.store.list_expiring_documents = AsyncMock(side_effect=RuntimeError("expiring error"))
    app = _make_app(pipeline)
    result = await app.tools["list_expiring_documents"](collection="col")
    pipeline.store.list_expiring_documents.assert_awaited_once()
    assert result.get("code") == "internal_error"


@pytest.mark.asyncio
async def test_delete_document_error_returns_structured_error() -> None:
    """When pipeline.delete_document() raises, tool returns structured error dict."""
    pipeline = MagicMock()
    pipeline.store.get_collection_meta = AsyncMock(return_value=MagicMock())
    pipeline.delete_document = AsyncMock(side_effect=RuntimeError("delete error"))
    app = _make_app(pipeline)
    result = await app.tools["delete_document"](doc_id="a" * 64, collection="col")
    pipeline.delete_document.assert_awaited_once()
    assert isinstance(result, dict)
    assert result.get("code") == "internal_error"


# ---------------------------------------------------------------------------
# Task 1.4 — path-safety wiring for MCP ingest_file
# ---------------------------------------------------------------------------


def test_mcp_path_unsafe_message_maps_all_reasons() -> None:
    """_path_unsafe_message maps all five reason codes to non-empty LLM-readable phrases."""
    from archon_search.server.mcp import _path_unsafe_message

    for reason in ("empty", "whitespace_only", "nul_byte", "contains_dotdot", "not_absolute"):
        msg = _path_unsafe_message(reason)
        assert isinstance(msg, str) and len(msg) > 0, f"empty message for reason={reason!r}"
        assert msg.startswith("path is unsafe:"), f"bad prefix for reason={reason!r}: {msg!r}"


@pytest.mark.asyncio
async def test_mcp_ingest_file_rejects_dotdot() -> None:
    """ingest_file rejects a path with '..' and returns code='path_unsafe'."""
    pipeline = MagicMock()
    app = _make_app(pipeline)
    result = await app.tools["ingest_file"](path="/foo/../bar", collection="col")
    assert isinstance(result, dict)
    assert result.get("code") == "path_unsafe"
    assert result.get("error") == "path is unsafe: contains_dotdot"


@pytest.mark.asyncio
async def test_mcp_ingest_file_rejects_relative() -> None:
    """ingest_file rejects a relative path and returns code='path_unsafe' with not-absolute phrasing."""
    pipeline = MagicMock()
    app = _make_app(pipeline)
    result = await app.tools["ingest_file"](path="rel/path", collection="col")
    assert isinstance(result, dict)
    assert result.get("code") == "path_unsafe"
    assert result.get("error") == "path is unsafe: not_absolute"


@pytest.mark.asyncio
async def test_mcp_ingest_file_rejects_empty() -> None:
    """ingest_file rejects an empty path and returns code='path_unsafe' with 'empty' phrasing."""
    pipeline = MagicMock()
    app = _make_app(pipeline)
    result = await app.tools["ingest_file"](path="", collection="col")
    assert isinstance(result, dict)
    assert result.get("code") == "path_unsafe"
    assert result.get("error") == "path is unsafe: empty"


@pytest.mark.asyncio
async def test_mcp_ingest_file_rejects_whitespace_only() -> None:
    """ingest_file rejects a whitespace-only path and returns code='path_unsafe'."""
    pipeline = MagicMock()
    app = _make_app(pipeline)
    result = await app.tools["ingest_file"](path="   ", collection="col")
    assert isinstance(result, dict)
    assert result.get("code") == "path_unsafe"
    assert "whitespace" in result.get("error", "")


@pytest.mark.asyncio
async def test_mcp_ingest_file_rejects_nul_byte() -> None:
    """ingest_file rejects a path with a NUL byte and returns code='path_unsafe'."""
    pipeline = MagicMock()
    app = _make_app(pipeline)
    result = await app.tools["ingest_file"](path="/tmp/x\x00.md", collection="col")
    assert isinstance(result, dict)
    assert result.get("code") == "path_unsafe"
    assert result.get("error") == "path is unsafe: nul_byte"


@pytest.mark.asyncio
async def test_mcp_ingest_file_accepts_legitimate_absolute_path(tmp_path: Path) -> None:
    """ingest_file returns success shape (no 'code' error key) for a valid absolute path."""
    from archon_search._types import IngestResult

    legit = tmp_path / "legit.md"
    legit.write_text("text")
    expected = IngestResult(doc_id="doc1", source_path=str(legit), chunks_created=3, status="ok")
    pipeline = MagicMock()
    pipeline.ingest_file = AsyncMock(return_value=expected)
    app = _make_app(pipeline)
    result = await app.tools["ingest_file"](path=str(legit), collection="col")
    assert isinstance(result, dict)
    assert result == {"doc_id": "doc1", "source_path": str(legit), "chunks_created": 3, "status": "ok", "error": None, "warnings": [], "code": None}


# ---------------------------------------------------------------------------
# Task 1.5 — path-safety wiring for MCP ingest_directory
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mcp_ingest_directory_rejects_dotdot() -> None:
    """ingest_directory rejects a path with '..' and returns code='path_unsafe'."""
    pipeline = MagicMock()
    app = _make_app(pipeline)
    result = await app.tools["ingest_directory"](path="/foo/../bar", collection="col")
    assert isinstance(result, dict)
    assert result.get("code") == "path_unsafe"
    assert result.get("error") == "path is unsafe: contains_dotdot"


@pytest.mark.asyncio
async def test_mcp_ingest_directory_accepts_legitimate_absolute_path(tmp_path: Path) -> None:
    """ingest_directory returns success list (not an error envelope) for a valid absolute path."""
    from archon_search._types import IngestResult

    expected = IngestResult(doc_id="d", source_path="/corpus/a.md", chunks_created=1, status="ok")
    pipeline = MagicMock()
    pipeline.ingest_directory = AsyncMock(return_value=[expected])
    app = _make_app(pipeline)
    result = await app.tools["ingest_directory"](path=str(tmp_path), collection="col")
    assert isinstance(result, list)
    assert result == [{"doc_id": "d", "source_path": "/corpus/a.md", "chunks_created": 1, "status": "ok", "error": None, "warnings": [], "code": None}]
