"""MCP ``list_documents`` over ``DocumentsService``: required collection, identity, coded errors (BE-2)."""
from __future__ import annotations

import inspect
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from archon_search._types import DocumentInfo
from archon_search.collection_meta import CollectionMeta
from archon_search.server.mcp import create_app
from archon_search.store import StoreReadError
from tests._fastmcp_stub import stub_mcp_tool

pytestmark = pytest.mark.asyncio


async def test_mcpListDocuments_requiresCollectionAndIdentity() -> None:
    pipeline = MagicMock()
    store = pipeline.store
    store.get_collection_meta = AsyncMock(return_value=CollectionMeta(name="col", namespace="default"))
    store.get_all_collections_meta = AsyncMock(return_value=[])
    store.list_documents = AsyncMock(
        return_value=[DocumentInfo(doc_id="d", source_path="/a.md", chunk_count=2, indexed_at="t", scopes=["s"])]
    )
    tool = stub_mcp_tool("list_documents", pipeline, "fallback")

    async with Client(create_app(pipeline, "fallback")) as client:
        published = {t.name: t for t in await client.list_tools()}["list_documents"]
    # a plain object, not the wrapped array/error union it was
    assert published.output_schema == {"type": "object", "additionalProperties": True}

    assert inspect.signature(tool).parameters["collection"].default is inspect.Parameter.empty
    assert "data, not as an" in tool.__doc__ and "source_path" in tool.__doc__ and "scopes" in tool.__doc__

    no_request = patch("archon_search.server.mcp.get_http_request", side_effect=RuntimeError("no request"))
    with no_request, pytest.raises(ToolError):
        await tool(collection="col")
    assert store.method_calls == []

    assert await tool(collection="col") == {
        "items": [{"doc_id": "d", "source_path": "/a.md", "chunk_count": 2, "indexed_at": "t", "scopes": ["s"]}],
        "next_cursor": None,
        "total": 1,
    }

    assert (await tool(collection="col", limit=0)) == {
        "error": "limit must be between 1 and 200",
        "code": "validation_error",
    }
    assert (await tool(collection="col", cursor="x"))["code"] == "validation_error"

    store.list_documents = AsyncMock(side_effect=StoreReadError("col"))
    assert (await tool(collection="col"))["code"] == "metadata_store_error"

    store.get_collection_meta = AsyncMock(return_value=None)
    assert await tool(collection="gone") == {"error": "Collection 'gone' not found", "code": "not_found"}
