"""BE-5 — the MCP ``reindex_metadata`` tool: its schema, annotations and refusal of an unidentified call (C5)."""
from __future__ import annotations

import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from archon_search.server import mcp as mcp_module
from archon_search.services.reindex_service import ReindexService


async def test_reindexMetadataTool_annotationsAndMissingIdentity(real_mcp_auth_context: None) -> None:
    app = mcp_module.create_app(MagicMock())
    request = types.SimpleNamespace(state=types.SimpleNamespace(namespace="ns-a", admin=False))
    refresh = AsyncMock()

    with patch.object(ReindexService, "reindex_metadata", refresh):
        with pytest.raises(ToolError, match=mcp_module.NO_AUTH_CONTEXT_DETAIL):
            await app.call_tool("reindex_metadata", {"collection": "docs"})
        with patch("archon_search.server.mcp.get_http_request", return_value=request):
            async with Client(app) as client:
                [tool] = [t for t in await client.list_tools() if t.name == "reindex_metadata"]
                # An app built without the server's state has no service to refresh with.
                stateless = await client.call_tool("reindex_metadata", {"collection": "docs"})

    refresh.assert_not_awaited()
    assert stateless.structured_content == {"error": mcp_module.INTERNAL_ERROR_DETAIL, "code": "internal_error"}
    assert tool.input_schema["required"] == ["collection"]
    assert set(tool.input_schema["properties"]) == {"collection", "dry_run", "normalize_timestamps"}
    hints = tool.annotations
    assert (hints.read_only_hint, hints.destructive_hint, hints.idempotent_hint, hints.open_world_hint) == (
        False, False, True, False,
    )
    assert "reindex_metadata" not in mcp_module.SEARCH_TOOL_NAMES
