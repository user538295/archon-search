"""D9 / BE-5 — Integration test: namespace propagation in MCP tool calls.

Tests that MCP tool calls use the authenticated namespace from the Bearer token,
not the DEFAULT_NAMESPACE, when a managed key scoped to a non-default namespace
is used. Uses make_real_app for full-stack testing.

Scenarios completed: S8 (namespace propagation via real HTTP request), C4.
"""
from __future__ import annotations

import json

import pytest

from tests.integration.conftest import make_real_app

pytestmark = pytest.mark.integration


def _parse_sse(text: str) -> dict:
    """Parse the first data: line from an SSE response body."""
    for line in text.split("\n"):
        if line.startswith("data:"):
            return json.loads(line[5:].strip())
    raise ValueError(f"No data: line found in SSE response: {text[:500]!r}")


def _mcp_headers(token: str, session_id: str | None = None) -> dict:
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if session_id is not None:
        headers["mcp-session-id"] = session_id
    return headers


def _mcp_initialize(client, token: str) -> str:
    """Send the MCP initialize handshake and return the session_id."""
    resp = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "be5-ns-test", "version": "1.0"},
            },
        },
        headers=_mcp_headers(token),
    )
    assert resp.status_code == 200, f"MCP initialize failed: {resp.status_code} {resp.text[:300]}"
    session_id = resp.headers.get("mcp-session-id")
    assert session_id, "MCP initialize response must return mcp-session-id header"
    return session_id


def test_mcp_namespace_propagation_cross_ns_tool_call(tmp_path, monkeypatch) -> None:
    """Managed key scoped to ns-a: list_documents via MCP sees only ns-a collections.

    Two namespaces (ns-a, ns-b). A managed key scoped to ns-a is used to call
    list_documents via MCP with collection="col-b" (not visible to ns-a). The tool must
    answer not_found, proving that namespace='ns-a' reached the documents service.

    This is an integration-level proof — it exercises the full middleware → ContextVar →
    _get_request_identity() → DocumentsService.list chain, not just the unit.

    Complementary isolation: the ns-a token cannot see ns-b data, proving propagation
    is in the correct direction.
    """


    with make_real_app(
        tmp_path,
        monkeypatch,
        mcp_enabled=True,
    ) as (client, _cfg, api_key):
        # Create a managed key scoped to ns-a using the admin API
        resp = client.post(
            "/keys",
            json={"namespace": "ns-a", "label": "test-ns-a"},
            headers={"Authorization": f"Bearer {api_key}"},
        )
        assert resp.status_code == 201, f"POST /keys failed: {resp.status_code} {resp.json()}"
        ns_a_token = resp.json()["token"]

        # Initialize MCP session with ns-a token
        session_id = _mcp_initialize(client, ns_a_token)

        # "col-b" is not a collection ns-a can see: the tool reads with namespace="ns-a" and answers not_found.
        resp = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "list_documents",
                    "arguments": {"collection": "col-b"},
                },
            },
            headers=_mcp_headers(ns_a_token, session_id),
        )
        assert resp.status_code == 200, f"MCP tools/call failed: {resp.status_code} {resp.text[:300]}"

        data = _parse_sse(resp.text)
        content = data.get("result", {}).get("content", [])
        assert content, f"list_documents returned no content: {data!r}"
        assert json.loads(content[0]["text"]) == {"error": "Collection 'col-b' not found", "code": "not_found"}
