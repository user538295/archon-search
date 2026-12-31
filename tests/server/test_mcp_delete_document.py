"""BE-4 — the MCP ``delete_document`` tool: its schema, annotations and every answer (C4)."""
from __future__ import annotations

import json
import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastmcp import Client

from archon_search.server import mcp as mcp_module
from archon_search.services.documents_service import (
    DocumentsDeleteOutcome,
    DocumentsService,
)
from archon_search.services.service_error import (
    DOCUMENT_NOT_FOUND_DETAIL,
    ServiceError,
    ServiceErrorKind,
)

_DOC_ID = "a" * 64
_SECRET = "/private/store/path.lance"


async def test_mcpDeleteDocument_schemaAndAnswers() -> None:
    app = mcp_module.create_app(MagicMock(), "docs")
    request = types.SimpleNamespace(state=types.SimpleNamespace(namespace="ns-a", admin=False))
    cases = [
        ({"return_value": DocumentsDeleteOutcome(deleted=3)}, {"deleted": 3}),
        ({"return_value": None}, {"error": "Collection 'col' not found", "code": "not_found"}),
        ({"return_value": DocumentsDeleteOutcome(deleted=0)}, {"error": DOCUMENT_NOT_FOUND_DETAIL, "code": "not_found"}),
        (
            {"side_effect": ServiceError(ServiceErrorKind.STORE_BUSY)},
            {"error": "collection is busy with another write; retry later", "code": "store_busy"},
        ),
        (
            {"side_effect": ServiceError(ServiceErrorKind.METADATA_STORE_ERROR)},
            {"error": ServiceError(ServiceErrorKind.METADATA_STORE_ERROR).detail, "code": "metadata_store_error"},
        ),
        (
            {"return_value": DocumentsDeleteOutcome(deleted=_SECRET)},
            {"error": mcp_module.SCHEMA_VALIDATION_DETAIL, "code": "schema_validation_error"},
        ),
        ({"side_effect": RuntimeError(_SECRET)}, {"error": mcp_module.INTERNAL_ERROR_DETAIL, "code": "internal_error"}),
    ]

    with patch("archon_search.server.mcp.get_http_request", return_value=request):
        async with Client(app) as client:
            [tool] = [t for t in await client.list_tools() if t.name == "delete_document"]
            answers = []
            for behaviour, _expected in cases:
                with patch.object(DocumentsService, "delete", AsyncMock(**behaviour)):
                    result = await client.call_tool("delete_document", {"collection": "col", "doc_id": _DOC_ID})
                answers.append(result.structured_content)

    assert sorted(tool.input_schema["required"]) == ["collection", "doc_id"]
    assert set(tool.input_schema["properties"]) == {"collection", "doc_id"}
    hints = tool.annotations
    assert (hints.read_only_hint, hints.destructive_hint, hints.idempotent_hint, hints.open_world_hint) == (
        False, True, False, False,
    )
    assert "the file stays on disk" in tool.description
    assert "a later sync or reindex can add the document again" in tool.description
    assert answers == [expected for _behaviour, expected in cases]
    assert _SECRET not in json.dumps(answers)


@pytest.mark.parametrize("admin", [True, False])
async def test_mcpDeleteDocument_passesTheFullIdentity(admin: bool) -> None:
    app = mcp_module.create_app(MagicMock(), "docs")
    request = types.SimpleNamespace(state=types.SimpleNamespace(namespace="ns-a", admin=admin))
    delete = AsyncMock(return_value=DocumentsDeleteOutcome(deleted=1))

    with patch("archon_search.server.mcp.get_http_request", return_value=request), patch.object(
        DocumentsService, "delete", delete
    ):
        async with Client(app) as client:
            await client.call_tool("delete_document", {"collection": "col", "doc_id": _DOC_ID})

    command, caller = delete.await_args.args
    assert (command.collection, command.doc_id) == ("col", _DOC_ID)
    assert (caller.namespace, caller.admin) == ("ns-a", admin)
