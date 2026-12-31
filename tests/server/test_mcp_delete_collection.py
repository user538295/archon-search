"""BE-3 — the MCP ``delete_collection`` tool: its schema, annotations and refusal of an unidentified call (C5)."""
from __future__ import annotations

import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from archon_search.server import mcp as mcp_module
from archon_search.services.collection_registry_service import CollectionRegistryService


async def test_deleteCollectionTool_annotationsAndMissingIdentity(real_mcp_auth_context: None) -> None:
    app = mcp_module.create_app(MagicMock(), "docs")
    request = types.SimpleNamespace(state=types.SimpleNamespace(namespace="ns-a", admin=True))
    delete = AsyncMock()

    with patch.object(CollectionRegistryService, "delete", delete):
        with pytest.raises(ToolError, match=mcp_module.NO_AUTH_CONTEXT_DETAIL):
            await app.call_tool("delete_collection", {"collection": "col"})
        with patch("archon_search.server.mcp.get_http_request", return_value=request):
            async with Client(app) as client:
                [tool] = [t for t in await client.list_tools() if t.name == "delete_collection"]
                # An app built without the server's state has no service to delete with.
                stateless = await client.call_tool("delete_collection", {"collection": "col"})

    delete.assert_not_awaited()
    assert stateless.structured_content == {"error": mcp_module.INTERNAL_ERROR_DETAIL, "code": "internal_error"}
    assert tool.input_schema["required"] == ["collection"]
    assert set(tool.input_schema["properties"]) == {"collection"}
    hints = tool.annotations
    assert (hints.read_only_hint, hints.destructive_hint, hints.idempotent_hint, hints.open_world_hint) == (
        False, True, False, False,
    )
    assert "files on disk are kept" in tool.description
    assert "admin key" in tool.description
    assert "delete_collection" not in mcp_module.SEARCH_TOOL_NAMES
