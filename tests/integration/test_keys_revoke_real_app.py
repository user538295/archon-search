"""Revoking a key on a real app and a real key store, over REST and MCP (07-KEYS, BE-8).

One ``make_real_app`` with MCP mounted and a real file-backed ``KeyStore`` (``keys.json`` under the test's data dir).
One key per interface: the same state is seeded twice, the REST ``DELETE /keys/{id}`` acts on one key and the MCP
``revoke_key`` tool on the other, and the two answers must carry the same body, the same text, the same status family.

The wire texts are pinned here, not imported, so a change of the source text fails a test.  The CLI legs are FE-3's.

Run with:
    uv run pytest tests/integration/test_keys_revoke_real_app.py --no-cov
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from archon_search.key_manager import ENV_VAR, KeyStore, get_keys_file
from tests.integration.conftest import (
    make_real_app,
    mcp_headers,
    mcp_initialize,
    mcp_tool_call,
)

pytestmark = pytest.mark.integration

_OK = 200
_CREATED = 201
_UNAUTHORIZED = 401
_NOT_FOUND = 404
_CONFLICT = 409
_SERVER_ERROR = 500

_NS_A = "revoke-ns-a"
_NS_B = "revoke-ns-b"
_DEFAULT_NS = "default"

_NOT_FOUND_CODE = "not_found"
_CONFLICT_CODE = "conflict"
_INTERNAL_CODE = "internal_error"

_TOML_HINT = (
    "This key is managed via archon-search.toml [namespaces] — "
    "remove it from the config file and restart the server."
)
_DEFAULT_REFUSED = "the current default key cannot be revoked; run 'key rotate' to replace it"
_DEFAULT_REFUSED_ENV = (
    "the current default key cannot be revoked; it comes from ARCHON_SEARCH_API_KEY: "
    "unset that variable and restart the server, then run 'key rotate' to replace it"
)
_UNREADABLE = "keys.json could not be read; no key changes were made; see the server log for details"
_REVOKE_FAILED = "key revocation failed; see the server log for details"

_CORRUPT_KEYS_JSON = b"{not valid json"
_LEAKED_PATH = "/leaked/internal/keys-store-path/keys.json"
_SERVICE_LOGGER = "archon_search.services.keys_service"


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _not_found(key_id: object) -> str:
    return f"Key not found: {key_id!r}"


def _create_key(client: TestClient, admin_token: str, namespace: str, *, admin: bool = False) -> dict[str, Any]:
    resp = client.post("/keys", json={"namespace": namespace, "admin": admin}, headers=_bearer(admin_token))
    assert resp.status_code == _CREATED, resp.text
    return resp.json()


def _rest_revoke(client: TestClient, token: str, key_id: str):
    return client.delete(f"/keys/{key_id}", headers=_bearer(token))


def _mcp_revoke(client: TestClient, token: str, key_id: str) -> dict[str, Any]:
    session_id = mcp_initialize(client, token)
    return mcp_tool_call(client, token, session_id, "revoke_key", {"key_id": key_id})


def _keys_json_bytes() -> bytes:
    return get_keys_file().read_bytes()


def _status_of(client: TestClient, admin_token: str, key_id: str) -> str | None:
    listed = client.get("/keys", params={"status": "all"}, headers=_bearer(admin_token))
    assert listed.status_code == _OK, listed.text
    return next((k["status"] for k in listed.json()["keys"] if k["id"] == key_id), None)


def _mcp_initialize_status(client: TestClient, token: str) -> int:
    return client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "integration-test", "version": "1.0"},
            },
        },
        headers=mcp_headers(token),
    ).status_code


def test_revoke_returns_one_body_on_rest_and_mcp_and_a_repeat_succeeds_with_no_write(tmp_path, monkeypatch) -> None:
    """S14: the same body from both interfaces; revoking again answers the same and leaves ``keys.json`` untouched."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        rest_key = _create_key(client, api_key, _DEFAULT_NS)
        mcp_key = _create_key(client, api_key, _DEFAULT_NS)
        before_first_revoke = _keys_json_bytes()

        rest_first = _rest_revoke(client, api_key, rest_key["id"])
        mcp_first = _mcp_revoke(client, api_key, mcp_key["id"])
        after_first_revoke = _keys_json_bytes()

        rest_repeat = _rest_revoke(client, api_key, rest_key["id"])
        mcp_repeat = _mcp_revoke(client, api_key, mcp_key["id"])

        assert rest_first.status_code == _OK, rest_first.text
        assert rest_first.json() == {"id": rest_key["id"], "status": "revoked"}
        assert mcp_first == {"id": mcp_key["id"], "status": "revoked"}
        assert after_first_revoke != before_first_revoke  # presence: a first revoke does write
        assert rest_repeat.status_code == _OK, rest_repeat.text
        assert rest_repeat.json() == rest_first.json()
        assert mcp_repeat == mcp_first
        assert _keys_json_bytes() == after_first_revoke  # absence: the repeats wrote nothing
        assert _status_of(client, api_key, rest_key["id"]) == "revoked"
        assert _status_of(client, api_key, mcp_key["id"]) == "revoked"


def test_unknown_null_and_foreign_ids_answer_the_same_texts_on_rest_and_mcp(tmp_path, monkeypatch) -> None:
    """S15, S16, S17: unknown id, literal ``null`` and ids a non-admin key may not touch; nothing is written."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        foreign_key = _create_key(client, api_key, _NS_B)
        admin_key = _create_key(client, api_key, _NS_A, admin=True)
        caller = _create_key(client, api_key, _NS_A)
        own_namespace_key = _create_key(client, api_key, _NS_A)
        unknown_id = str(uuid.uuid4())
        before = _keys_json_bytes()

        # (id, caller token, expected text): the admin key reaches the store, the non-admin caller never does.
        cases = [
            (unknown_id, api_key, _not_found(unknown_id)),
            ("null", api_key, _TOML_HINT),
            (unknown_id, caller["token"], _not_found(unknown_id)),
            (foreign_key["id"], caller["token"], _not_found(foreign_key["id"])),
            (admin_key["id"], caller["token"], _not_found(admin_key["id"])),
        ]
        for key_id, token, text in cases:
            rest = _rest_revoke(client, token, key_id)
            mcp = _mcp_revoke(client, token, key_id)
            assert rest.status_code == _NOT_FOUND, (key_id, rest.text)
            assert rest.json() == {"detail": text}
            assert mcp == {"error": text, "code": _NOT_FOUND_CODE}

        assert _keys_json_bytes() == before
        assert _status_of(client, api_key, foreign_key["id"]) == "active"
        assert _status_of(client, api_key, admin_key["id"]) == "active"

        # Presence: the same non-admin caller does revoke a non-admin key of its own namespace.
        own = _rest_revoke(client, caller["token"], own_namespace_key["id"])
        assert own.status_code == _OK, own.text
        assert own.json() == {"id": own_namespace_key["id"], "status": "revoked"}
        assert _keys_json_bytes() != before


def test_revoke_through_a_second_keystore_instance_is_rejected_on_the_very_next_request(tmp_path, monkeypatch) -> None:
    """S27: a revoke by another process (a second ``KeyStore`` on the same file) is seen at once, with no sleep."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        managed = _create_key(client, api_key, _DEFAULT_NS)
        token = managed["token"]
        # The middleware's cache is warm: the key has just authenticated on both interfaces.
        assert client.get("/keys", headers=_bearer(token)).status_code == _OK
        assert _mcp_initialize_status(client, token) == _OK

        asyncio.run(KeyStore(get_keys_file()).revoke(managed["id"]))

        assert client.get("/keys", headers=_bearer(token)).status_code == _UNAUTHORIZED
        assert _mcp_initialize_status(client, token) == _UNAUTHORIZED
        assert client.get("/keys", headers=_bearer(api_key)).status_code == _OK


def test_revoking_the_default_record_after_a_rotation_is_refused_on_rest_and_mcp_with_the_env_variant_when_set(
    tmp_path, monkeypatch
) -> None:
    """S52 (and S19): the rotated default key's record is refused with the first text, and with the env text once set."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, original_key):
        # Setup rotation: it answers ``409`` while the variable is set, so unset it for this one call.
        monkeypatch.delenv(ENV_VAR, raising=False)
        rotated = client.post("/keys/rotate", json={"grace_seconds": 0}, headers=_bearer(original_key))
        assert rotated.status_code == _OK, rotated.text
        token = rotated.json()["token"]
        record_id = rotated.json()["new_key_id"]
        # The setup rotation retired the original token, which has no record: every leg uses the rotated one.
        assert client.get("/keys", headers=_bearer(original_key)).status_code == _UNAUTHORIZED
        before = _keys_json_bytes()

        refusals = {}
        for label in ("variable unset", "variable set"):
            if label == "variable set":
                monkeypatch.setenv(ENV_VAR, token)
            text = _DEFAULT_REFUSED_ENV if label == "variable set" else _DEFAULT_REFUSED
            rest = _rest_revoke(client, token, record_id)
            mcp = _mcp_revoke(client, token, record_id)
            assert rest.status_code == _CONFLICT, (label, rest.text)
            assert rest.json() == {"detail": text}, label
            assert mcp == {"error": text, "code": _CONFLICT_CODE}, label
            refusals[label] = text

        assert refusals["variable unset"] != refusals["variable set"]
        assert _keys_json_bytes() == before
        assert _status_of(client, token, record_id) == "active"
        assert client.get("/keys", headers=_bearer(token)).status_code == _OK
        assert _mcp_initialize_status(client, token) == _OK


def test_unreadable_keys_json_revoke_answers_the_fixed_text_on_rest_and_mcp(tmp_path, monkeypatch) -> None:
    """S34: an unreadable ``keys.json`` answers the fixed sanitized text, never the exception's, and nothing is written."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        target = _create_key(client, api_key, _DEFAULT_NS)
        keys_file = get_keys_file()
        keys_file.write_bytes(_CORRUPT_KEYS_JSON)

        rest = _rest_revoke(client, api_key, target["id"])
        mcp = _mcp_revoke(client, api_key, target["id"])

        assert rest.status_code == _SERVER_ERROR, rest.text
        assert rest.json() == {"detail": _UNREADABLE}
        assert mcp == {"error": _UNREADABLE, "code": _INTERNAL_CODE}
        assert str(keys_file) not in rest.text
        assert str(keys_file) not in str(mcp)
        assert keys_file.read_bytes() == _CORRUPT_KEYS_JSON


def test_unexpected_revoke_failure_answers_the_fixed_500_text_on_rest_and_mcp_and_leaks_no_path(
    tmp_path: Path, monkeypatch, caplog: pytest.LogCaptureFixture
) -> None:
    """S53: a store failure naming a path answers the fixed text; the cause is only in the log, with its traceback."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        target = _create_key(client, api_key, _DEFAULT_NS)
        before = _keys_json_bytes()
        failure = OSError(f"cannot write {_LEAKED_PATH}")

        with (
            caplog.at_level(logging.ERROR, logger=_SERVICE_LOGGER),
            patch.object(KeyStore, "revoke", side_effect=failure),
        ):
            rest = _rest_revoke(client, api_key, target["id"])
            mcp = _mcp_revoke(client, api_key, target["id"])

        assert rest.status_code == _SERVER_ERROR, rest.text
        assert rest.json() == {"detail": _REVOKE_FAILED}
        assert mcp == {"error": _REVOKE_FAILED, "code": _INTERNAL_CODE}
        assert _LEAKED_PATH not in rest.text
        assert _LEAKED_PATH not in str(mcp)
        # Presence of the cause in the log, once per interface, with its traceback.
        causes = [
            record
            for record in caplog.records
            if record.name == _SERVICE_LOGGER and record.exc_info is not None and record.exc_info[1] is failure
        ]
        assert len(causes) == 2
        assert _keys_json_bytes() == before
        assert _status_of(client, api_key, target["id"]) == "active"
