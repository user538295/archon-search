"""Revocation reaches every interface on the very next request, proven in-process on the real app (07-KEYS T-1).

A key revoked through REST or through the MCP tool is refused with ``401`` on REST and on ``/mcp`` with no restart; an MCP
session opened before the revoke answers ``401`` on its next request (the middleware rejects it before the MCP library,
and the session-to-credential binding is unchanged); a managed key that is not the default key may revoke itself and its
next request is ``401``. An admin key is recognised as admin on REST and ``/mcp`` (the env-conflict answer to a rotate,
not ``403``) until it is revoked, and is ``401`` from the next request on, with nothing rotated.

The helpers are module-level and reusable: later tasks append more tests to this file.

Scenarios: S4, S18, S19, S22, S23, S24, S25 (contract C10).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from archon_search.cli.main import main
from archon_search.key_manager import ENV_VAR, get_keys_file
from tests._cli_testclient_bridge import cli_against_app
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


_ROTATE_PATH = "/keys/rotate"
_HTTP_FORBIDDEN = 403
_HTTP_CONFLICT = 409
_CONFLICT_CODE = "conflict"
_ENV_ROTATE_CONFLICT_TEXT = (
    "Cannot rotate: ARCHON_SEARCH_API_KEY env var is set; "
    "unset it first and restart the server to use managed key rotation."
)
_ADMIN_REQUIRED_TEXT = "this operation requires an admin API key"


def _create_admin_key(client, admin_token: str, label: str) -> tuple[str, str]:
    """Issue an admin key (for a short job) through REST and return ``(key_id, raw_token)``."""
    created = client.post(
        _KEYS_PATH,
        json={"namespace": _KEY_NAMESPACE, "label": label, "admin": True},
        headers=_bearer(admin_token),
    )
    assert created.status_code == _HTTP_CREATED, created.text
    body = created.json()
    assert body["admin"] is True
    return body["id"], body["token"]


def _rest_rotate(client, token: str):
    return client.post(_ROTATE_PATH, json={"grace_seconds": 0}, headers=_bearer(token))


def _mcp_rotate(client, token: str) -> dict[str, Any]:
    """Call the ``rotate_key`` tool in a fresh session of ``token`` and return its parsed body."""
    session_id = _mcp_initialize(client, token)
    result = _mcp_call_tool(client, token, session_id, "rotate_key", {"grace_seconds": 0})
    parsed = _assert_tool_response_valid(result, "rotate_key")
    assert isinstance(parsed, dict), parsed
    return parsed


def test_e2e_an_admin_key_gets_the_env_conflict_on_rest_and_mcp_before_the_revoke_and_401_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S4: an admin key is recognised as admin (the env conflict, not ``403``) until it is revoked, then ``401``; nothing rotates."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, default_token):
        # The variable is left set, as the suite has it: it is what turns an admin's rotate into the conflict.
        assert os.environ.get("ARCHON_SEARCH_API_KEY") == default_token
        admin_id, admin_key = _create_admin_key(client, default_token, "short-job-admin")
        _plain_id, plain_key = _create_managed_key(client, default_token, "short-job-plain")
        assert admin_key not in (default_token, plain_key)
        _assert_token_live(client, admin_key)
        keys_file = get_keys_file()
        before = keys_file.read_bytes()

        # Presence anchor: a non-admin key is refused with 403 on both interfaces, so the 409 below is the admin answer.
        assert _rest_rotate(client, plain_key).status_code == _HTTP_FORBIDDEN
        assert _mcp_rotate(client, plain_key) == {"error": _ADMIN_REQUIRED_TEXT, "code": "forbidden"}

        rest = _rest_rotate(client, admin_key)
        assert (rest.status_code, rest.json()) == (_HTTP_CONFLICT, {"detail": _ENV_ROTATE_CONFLICT_TEXT})
        assert _mcp_rotate(client, admin_key) == {"error": _ENV_ROTATE_CONFLICT_TEXT, "code": _CONFLICT_CODE}
        # Nothing rotated: the store is byte-identical and the default key still works.
        assert keys_file.read_bytes() == before
        assert _rest_status(client, default_token) == _HTTP_OK

        revoked = client.delete(f"{_KEYS_PATH}/{admin_id}", headers=_bearer(default_token))
        assert revoked.status_code == _HTTP_OK, revoked.text
        assert revoked.json() == {"id": admin_id, "status": _REVOKED_STATUS}

        assert _rest_rotate(client, admin_key).status_code == _HTTP_UNAUTHORIZED
        _assert_token_refused(client, admin_key)
        mcp_rotate = {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "rotate_key", "arguments": {"grace_seconds": 0}},
        }
        assert client.post(_MCP_PATH, json=mcp_rotate, headers=_mcp_headers(admin_key)).status_code == _HTTP_UNAUTHORIZED
        # The other keys are untouched.
        _assert_token_live(client, default_token)
        _assert_token_live(client, plain_key)


def test_e2e_revoke_through_the_cli_then_the_old_token_is_401_on_rest_and_mcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S24: a key revoked with ``key revoke <id> --yes`` is refused on the very next REST and ``/mcp`` request."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, admin_token):
        key_id, token = _create_managed_key(client, admin_token, "revoked-over-cli")
        _assert_token_live(client, token)

        with cli_against_app(client, admin_token, monkeypatch) as cli:
            result = cli.invoke(main, ["key", "revoke", key_id, "--yes"])

        assert result.exit_code == 0, result.output
        assert result.stdout == f"Key {key_id} revoked.\n"
        _assert_token_refused(client, token)
        _assert_token_live(client, admin_token)


_DEFAULT_REFUSED_TEXT = "the current default key cannot be revoked; run 'key rotate' to replace it"


def test_e2e_after_a_rotation_revoking_the_default_key_is_refused_on_rest_mcp_and_cli_and_the_key_still_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S19: the rotated default key's record is refused on REST, the MCP tool and the CLI with one text; nothing is written.

    The variable is unset before the rotation (else it answers ``409``), so the refusal is the first text, not the env one.
    The rotation retires the original token, so every leg carries the new default key.
    """
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, original_key):
        monkeypatch.delenv(ENV_VAR, raising=False)
        rotated = _rest_rotate(client, original_key)
        assert rotated.status_code == _HTTP_OK, rotated.text
        token, record_id = rotated.json()["token"], rotated.json()["new_key_id"]
        assert _rest_status(client, original_key) == _HTTP_UNAUTHORIZED
        _assert_token_live(client, token)
        keys_file = get_keys_file()
        before = keys_file.read_bytes()

        rest = client.delete(f"{_KEYS_PATH}/{record_id}", headers=_bearer(token))
        mcp = _revoke_through_mcp_tool(client, token, record_id)
        with cli_against_app(client, token, monkeypatch) as cli:
            refused = cli.invoke(main, ["key", "revoke", record_id, "--yes", "--api-key", token], use_env_key=False)
            still_works = cli.invoke(main, ["key", "list", "--api-key", token], use_env_key=False)

        assert (rest.status_code, rest.json()) == (_HTTP_CONFLICT, {"detail": _DEFAULT_REFUSED_TEXT})
        assert mcp == {"error": _DEFAULT_REFUSED_TEXT, "code": _CONFLICT_CODE}
        assert refused.exit_code == 1, refused.output
        assert refused.stdout == ""
        assert refused.stderr == f"Error: {_DEFAULT_REFUSED_TEXT}\n"
        # Nothing was written, and the key answers on all three interfaces.
        assert keys_file.read_bytes() == before
        _assert_token_live(client, token)
        assert still_works.exit_code == 0, still_works.output
        assert f"id: {record_id}" in still_works.stdout
