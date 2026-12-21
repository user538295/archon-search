"""Revocation reaches every interface on the very next request, proven in-process on the real app (07-KEYS T-1).

A key revoked through REST or through the MCP tool is refused with ``401`` on REST and on ``/mcp`` with no restart; an MCP
session opened before the revoke answers ``401`` on its next request (the middleware rejects it before the MCP library,
and the session-to-credential binding is unchanged); a managed key that is not the default key may revoke itself and its
next request is ``401``.

The helpers are module-level and reusable: later tasks append more tests to this file.

Scenarios: S18, S22, S23, S25 (contract C10).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.integration.conftest import make_real_app
from tests.integration.test_mcp_smoke_t1 import (
    _assert_tool_response_valid,
    _mcp_call_tool,
    _mcp_headers,
    _mcp_initialize,
)

pytestmark = pytest.mark.integration

_HTTP_OK = 200
_HTTP_CREATED = 201
_HTTP_UNAUTHORIZED = 401
_HTTP_SESSION_NOT_FOUND = 404
_REVOKED_STATUS = "revoked"
_KEY_NAMESPACE = "revocation-e2e"
_KEYS_PATH = "/keys"
_MCP_PATH = "/mcp"
_MCP_LIST_TOOLS = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
_MCP_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2024-11-05",
        "capabilities": {},
        "clientInfo": {"name": "revocation-e2e", "version": "1.0"},
    },
}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _create_managed_key(client, admin_token: str, label: str) -> tuple[str, str]:
    """Issue a managed key of a dedicated namespace through REST and return ``(key_id, raw_token)``."""
    created = client.post(
        _KEYS_PATH,
        json={"namespace": _KEY_NAMESPACE, "label": label},
        headers=_bearer(admin_token),
    )
    assert created.status_code == _HTTP_CREATED, created.text
    body = created.json()
    return body["id"], body["token"]


def _rest_status(client, token: str) -> int:
    """The status REST answers a ``GET /keys`` with ``token``: ``200`` for a live key, ``401`` for a revoked one."""
    return client.get(_KEYS_PATH, headers=_bearer(token)).status_code


def _mcp_initialize_status(client, token: str) -> int:
    """The status ``/mcp`` answers an ``initialize`` with ``token`` (a new session, no session id)."""
    return client.post(_MCP_PATH, json=_MCP_INITIALIZE, headers=_mcp_headers(token)).status_code


def _mcp_session_status(client, token: str, session_id: str) -> int:
    """The status ``/mcp`` answers a request of an already open session with ``token``."""
    return client.post(_MCP_PATH, json=_MCP_LIST_TOOLS, headers=_mcp_headers(token, session_id)).status_code


def _assert_token_live(client, token: str) -> None:
    """Presence anchor: ``token`` is accepted on REST and on ``/mcp``."""
    assert _rest_status(client, token) == _HTTP_OK
    assert _mcp_initialize_status(client, token) == _HTTP_OK


def _assert_token_refused(client, token: str) -> None:
    """``token`` answers ``401`` on REST and on ``/mcp`` on the very next request."""
    assert _rest_status(client, token) == _HTTP_UNAUTHORIZED
    assert _mcp_initialize_status(client, token) == _HTTP_UNAUTHORIZED


def _revoke_through_mcp_tool(client, admin_token: str, key_id: str) -> dict[str, Any]:
    """Call the ``revoke_key`` MCP tool in a fresh session of ``admin_token`` and return its parsed body."""
    session_id = _mcp_initialize(client, admin_token)
    result = _mcp_call_tool(client, admin_token, session_id, "revoke_key", {"key_id": key_id})
    parsed = _assert_tool_response_valid(result, "revoke_key")
    assert isinstance(parsed, dict), parsed
    return parsed


def test_e2e_revoke_through_rest_then_the_old_token_is_401_on_rest_and_mcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S22: a key revoked through REST is refused on the very next REST and ``/mcp`` request."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, admin_token):
        key_id, token = _create_managed_key(client, admin_token, "revoked-over-rest")
        _assert_token_live(client, token)

        revoked = client.delete(f"{_KEYS_PATH}/{key_id}", headers=_bearer(admin_token))

        assert revoked.status_code == _HTTP_OK, revoked.text
        assert revoked.json() == {"id": key_id, "status": _REVOKED_STATUS}
        _assert_token_refused(client, token)
        # The caller that revoked it is untouched.
        _assert_token_live(client, admin_token)


def test_e2e_revoke_through_the_mcp_tool_then_the_old_token_is_401_on_rest_and_mcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S23: a key revoked through the MCP tool is refused on the very next REST and ``/mcp`` request."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, admin_token):
        key_id, token = _create_managed_key(client, admin_token, "revoked-over-mcp")
        _assert_token_live(client, token)

        body = _revoke_through_mcp_tool(client, admin_token, key_id)

        assert body == {"id": key_id, "status": _REVOKED_STATUS}
        _assert_token_refused(client, token)
        _assert_token_live(client, admin_token)


def test_e2e_an_mcp_session_opened_before_the_revoke_answers_401_on_its_next_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S25: the same session id with the old token is ``401`` after the revoke; the binding is unchanged before it."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, admin_token):
        key_id, token = _create_managed_key(client, admin_token, "session-owner")
        session_id = _mcp_initialize(client, token)
        assert _mcp_session_status(client, token, session_id) == _HTTP_OK
        assert _mcp_session_status(client, admin_token, session_id) == _HTTP_SESSION_NOT_FOUND

        revoked = client.delete(f"{_KEYS_PATH}/{key_id}", headers=_bearer(admin_token))
        assert revoked.status_code == _HTTP_OK, revoked.text

        assert _mcp_session_status(client, token, session_id) == _HTTP_UNAUTHORIZED
        # The binding is not rewritten: another credential still gets the answer for a session that is not its own.
        assert _mcp_session_status(client, admin_token, session_id) == _HTTP_SESSION_NOT_FOUND


def test_e2e_a_key_revokes_itself_and_its_next_request_is_401(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S18: a managed key that is not the default key revokes itself; the call succeeds and its next request is ``401``."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, admin_token):
        key_id, token = _create_managed_key(client, admin_token, "revokes-itself")
        assert token != admin_token
        _assert_token_live(client, token)

        revoked = client.delete(f"{_KEYS_PATH}/{key_id}", headers=_bearer(token))

        assert revoked.status_code == _HTTP_OK, revoked.text
        assert revoked.json() == {"id": key_id, "status": _REVOKED_STATUS}
        _assert_token_refused(client, token)
        _assert_token_live(client, admin_token)
