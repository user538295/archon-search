"""BE-8 — the MCP ``reindex_collection`` tool: schema, annotations, unidentified and not-ready calls (C5)."""
from __future__ import annotations

import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from archon_search.server import mcp as mcp_module
from archon_search.server._ingest_lock import SERVICE_NOT_READY_DETAIL
from archon_search.services.reindex_service import ReindexService


async def test_reindexCollectionTool_annotationsMissingIdentityAndNotReady(real_mcp_auth_context: None) -> None:
    stateless_app = mcp_module.create_app(MagicMock())
    request = types.SimpleNamespace(state=types.SimpleNamespace(namespace="ns-a", admin=False))
    reindex = AsyncMock()

    with patch.object(ReindexService, "reindex", reindex):
        with pytest.raises(ToolError, match=mcp_module.NO_AUTH_CONTEXT_DETAIL):
            await stateless_app.call_tool("reindex_collection", {"collection": "docs"})
        with patch("archon_search.server.mcp.get_http_request", return_value=request):
            async with Client(stateless_app) as client:
                [tool] = [t for t in await client.list_tools() if t.name == "reindex_collection"]
                # An app built without the server's state has no service to reindex with.
                stateless = await client.call_tool("reindex_collection", {"collection": "docs"})
            for missing in ("search_store", "pipeline", "embedder_cache"):
                state = MagicMock()
                setattr(state, missing, None)
                async with Client(mcp_module.create_app(MagicMock(), app_state=state)) as client:
                    answer = await client.call_tool("reindex_collection", {"collection": "docs"})
                assert answer.structured_content == {"error": SERVICE_NOT_READY_DETAIL, "code": "internal_error"}

    reindex.assert_not_awaited()
    assert stateless.structured_content == {"error": mcp_module.INTERNAL_ERROR_DETAIL, "code": "internal_error"}
    assert tool.input_schema["required"] == ["collection"]
    assert set(tool.input_schema["properties"]) == {"collection"}
    hints = tool.annotations
    assert (hints.read_only_hint, hints.destructive_hint, hints.idempotent_hint, hints.open_world_hint) == (
        False, True, False, False,
    )
    assert "reindex_collection" not in mcp_module.SEARCH_TOOL_NAMES
