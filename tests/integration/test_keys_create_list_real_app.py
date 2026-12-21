"""Create and list keys through REST and the mounted MCP tools on one durable store (BE-12)."""
from __future__ import annotations

import json
import logging
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from http import HTTPStatus
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from archon_search.key_manager import (
    API_KEY_ENTROPY_BYTES,
    KEY_STORE_UNREADABLE_DETAIL,
    get_keys_file,
)
from archon_search.server.schemas import KeyCreateResponse, KeyListResponse
from archon_search.services.authz import (
    ADMIN_KEY_GRANT_DETAIL,
    FOREIGN_NAMESPACE_DETAIL,
)
from archon_search.services.keys_command import (
    INVALID_EXPIRES_AT_DETAIL,
    INVALID_NAMESPACE_DETAIL,
    INVALID_STATUS_DETAIL,
)
from archon_search.services.keys_service import CREATE_KEY_FAILED_DETAIL
from tests.integration.conftest import make_real_app, mcp_initialize, mcp_tool_call

pytestmark = pytest.mark.integration

_TEAM = "team-a"
_OTHER = "team-b"
_TOML_NS = "toml-team"
_ROW_FIELDS = {"id", "namespace", "label", "created_at", "expires_at", "status", "admin"}


class _Caller:
    def __init__(self, client: TestClient, token: str) -> None:
        self.client = client
        self.headers = {"Authorization": f"Bearer {token}"}
        self._token = token
        self._session = mcp_initialize(client, token)

    def mcp(self, tool: str, **arguments: Any) -> dict:
        # ``mcp_tool_call`` parses the SSE reply, asserts it is not an error and returns the tool's own JSON payload.
        return mcp_tool_call(self.client, self._token, self._session, tool, arguments)

    def create(self, namespace: str = _TEAM, **fields: Any) -> dict:
        response = self.client.post("/keys", headers=self.headers, json={"namespace": namespace, **fields})
        assert response.status_code == HTTPStatus.CREATED, response.text
        return response.json()

    def listing(self, **filters: str) -> dict:
        """Both transports list exactly the same rows and hidden count from the same store."""
        rest = self.client.get("/keys", headers=self.headers, params=filters)
        assert rest.status_code == HTTPStatus.OK, rest.text
        body = self.mcp("list_keys", **filters)
        KeyListResponse.model_validate(body)
        assert body == rest.json()
        return body

    def assert_create_refused(self, arguments: dict, status: HTTPStatus, detail: str, code: str) -> None:
        rest = self.client.post("/keys", headers=self.headers, json=arguments)
        assert (rest.status_code, rest.json()) == (status, {"detail": detail})
        assert self.mcp("create_key", **arguments) == {"error": detail, "code": code}


@pytest.fixture
def admin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Caller]:
    namespaces = {secrets.token_hex(API_KEY_ENTROPY_BYTES): _TOML_NS}
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True, namespaces=namespaces) as (client, _, token):
        yield _Caller(client, token)


@contextmanager
def _unchanged_store() -> Iterator[None]:
    """Even a rewrite with identical bytes would change the file identity or modification time."""
    path = get_keys_file()
    before, before_stat = path.read_bytes(), path.stat()
    yield
    after = path.stat()
    assert (path.read_bytes(), after.st_ino, after.st_mtime_ns) == (
        before,
        before_stat.st_ino,
        before_stat.st_mtime_ns,
    )


def _assert_framework_422(response, location: list[str]) -> None:
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    issues = response.json()["detail"]
    assert isinstance(issues, list)
    assert any(issue["loc"] == location for issue in issues)


def test_create_returns_the_same_fields_and_iso_dates_on_rest_and_mcp_and_the_token_only_in_the_create_answer(admin: _Caller) -> None:
    arguments = {"namespace": _TEAM, "label": "release", "expires_at": "2099-06-07T08:09:10+00:00"}
    rest, mcp = admin.create(**arguments), admin.mcp("create_key", **arguments)
    assert rest["id"] != mcp["id"]
    listing = admin.listing(namespace=_TEAM)
    assert set(listing) == {"keys", "hidden_revoked_count"}
    assert listing["hidden_revoked_count"] == 0
    rows = {row["id"]: row for row in listing["keys"]}
    assert set(rows) == {rest["id"], mcp["id"]}
    for created in (rest, mcp):
        KeyCreateResponse.model_validate(created)
        assert set(created) == _ROW_FIELDS | {"token"}
        assert created["namespace"] == _TEAM
        assert created["label"] == "release"
        assert created["status"] == "active"
        assert created["admin"] is False
        assert created["expires_at"] == "2099-06-07T08:09:10Z"
        stamp = created["created_at"]
        assert stamp.endswith("Z") and "T" in stamp
        assert datetime.fromisoformat(stamp).tzinfo is not None
        assert rows[created["id"]] == {field: created[field] for field in _ROW_FIELDS}
        token = created["token"]
        assert admin.client.get("/keys", headers={"Authorization": f"Bearer {token}"}).status_code == HTTPStatus.OK
        assert token not in json.dumps(listing)
        assert token not in get_keys_file().read_text()


def test_non_admin_cannot_create_an_admin_key_or_a_foreign_namespace_key_on_rest_and_mcp(admin: _Caller) -> None:
    caller = _Caller(admin.client, admin.create()["token"])
    with _unchanged_store():
        for arguments, detail in [
            ({"namespace": _TEAM, "admin": True}, ADMIN_KEY_GRANT_DETAIL),
            ({"namespace": _OTHER}, FOREIGN_NAMESPACE_DETAIL),
            ({"namespace": "bad space"}, FOREIGN_NAMESPACE_DETAIL),  # authorization before validation
        ]:
            caller.assert_create_refused(arguments, HTTPStatus.FORBIDDEN, detail, "forbidden")
        assert caller.mcp("create_key", namespace=_TEAM, admin=True, expires_at="not a date") == {
            "error": ADMIN_KEY_GRANT_DETAIL, "code": "forbidden",
        }


def test_invalid_namespace_is_one_fixed_validation_text_on_rest_and_mcp(admin: _Caller) -> None:
    with _unchanged_store():
        for namespace in ("invalid space", "team__bad"):
            admin.assert_create_refused(
                {"namespace": namespace}, HTTPStatus.UNPROCESSABLE_ENTITY, INVALID_NAMESPACE_DETAIL, "validation_error"
            )


def test_naive_expires_at_is_the_fixed_text_on_mcp_and_the_framework_422_on_rest_and_a_past_one_is_accepted(admin: _Caller) -> None:
    with _unchanged_store():
        for expiry in ("2030-01-01T12:00:00", "not an ISO date"):
            arguments = {"namespace": _TEAM, "expires_at": expiry}
            rest = admin.client.post("/keys", json=arguments, headers=admin.headers)
            _assert_framework_422(rest, ["body", "expires_at"])
            assert admin.mcp("create_key", **arguments) == {"error": INVALID_EXPIRES_AT_DETAIL, "code": "validation_error"}

    past = {"namespace": _TEAM, "expires_at": "2000-01-01T00:00:00Z"}
    created = [admin.create(**past), admin.mcp("create_key", **past)]
    for key in created:
        assert key["expires_at"] == past["expires_at"]
        response = admin.client.get("/keys", headers={"Authorization": f"Bearer {key['token']}"})
        assert response.status_code == HTTPStatus.UNAUTHORIZED
    assert {row["id"] for row in admin.listing(status="all", namespace=_TEAM)["keys"]} == {key["id"] for key in created}


def test_list_default_revoked_all_and_unknown_status_on_rest_and_mcp(admin: _Caller) -> None:
    active = admin.create(admin=True)
    retired = [admin.create(namespace=ns) for ns in (_TEAM, _OTHER)]
    for key in retired:
        assert admin.client.delete(f"/keys/{key['id']}", headers=admin.headers).status_code == HTTPStatus.OK

    default = admin.listing()
    assert default["hidden_revoked_count"] == len(retired)
    assert {(r["id"], r["namespace"], r["status"], r["admin"]) for r in default["keys"]} == {
        (None, _TOML_NS, "active", False), (active["id"], _TEAM, "active", True),
    }
    scoped = admin.listing(namespace=_TEAM)
    assert scoped["hidden_revoked_count"] == 1
    assert [r["id"] for r in scoped["keys"]] == [active["id"]]
    revoked = admin.listing(status="revoked")
    assert revoked["hidden_revoked_count"] == 0
    assert {(r["id"], r["status"]) for r in revoked["keys"]} == {(k["id"], "revoked") for k in retired}
    everything = admin.listing(status="all")
    assert everything["hidden_revoked_count"] == 0
    assert {r["id"]: r for r in everything["keys"]} == {r["id"]: r for r in default["keys"] + revoked["keys"]}
    invalid = {"status": "expired"}
    _assert_framework_422(admin.client.get("/keys", params=invalid, headers=admin.headers), ["query", "status"])
    assert admin.mcp("list_keys", **invalid) == {"error": INVALID_STATUS_DETAIL, "code": "validation_error"}


def test_non_admin_list_scope_foreign_namespace_forbidden_and_unreadable_store_is_empty(
    admin: _Caller, caplog: pytest.LogCaptureFixture
) -> None:
    own = admin.create()
    caller = _Caller(admin.client, own["token"])
    sibling = caller.create()
    privileged = admin.create(admin=True)
    foreign = admin.create(namespace=_OTHER)
    assert {r["id"] for r in admin.listing()["keys"]} == {own["id"], sibling["id"], privileged["id"], foreign["id"], None}
    assert {r["id"] for r in caller.listing()["keys"]} == {own["id"], sibling["id"]}
    with _unchanged_store():
        rest = caller.client.get("/keys", params={"namespace": _OTHER}, headers=caller.headers)
        assert (rest.status_code, rest.json()) == (HTTPStatus.FORBIDDEN, {"detail": FOREIGN_NAMESPACE_DETAIL})
        assert caller.mcp("list_keys", namespace=_OTHER) == {"error": FOREIGN_NAMESPACE_DETAIL, "code": "forbidden"}

    caplog.clear()
    get_keys_file().write_bytes(b"not valid JSON")
    with _unchanged_store():
        assert admin.listing() == {"keys": [], "hidden_revoked_count": 0}
    assert any(r.levelno >= logging.ERROR and "keys.json" in r.getMessage() for r in caplog.records)


def test_create_unreadable_store_and_unexpected_failure_answer_the_fixed_texts_on_rest_and_mcp(
    admin: _Caller, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    arguments = {"namespace": _TEAM}
    store = get_keys_file()
    failure = OSError(f"cannot write {store}")
    with monkeypatch.context() as patch, _unchanged_store():
        patch.setattr(admin.client.app.state.key_store, "create", AsyncMock(side_effect=failure))
        rest = admin.client.post("/keys", headers=admin.headers, json=arguments)
        assert (rest.status_code, rest.json()) == (HTTPStatus.INTERNAL_SERVER_ERROR, {"detail": CREATE_KEY_FAILED_DETAIL})
        assert any(r.exc_info and r.exc_info[1] is failure and r.exc_info[2] is not None for r in caplog.records)
        caplog.clear()
        assert admin.mcp("create_key", **arguments) == {"error": CREATE_KEY_FAILED_DETAIL, "code": "internal_error"}
        assert any(r.exc_info and r.exc_info[1] is failure and r.exc_info[2] is not None for r in caplog.records)

    store.write_bytes(b"corrupt private record")
    caplog.clear()
    with _unchanged_store():
        admin.assert_create_refused(arguments, HTTPStatus.INTERNAL_SERVER_ERROR, KEY_STORE_UNREADABLE_DETAIL, "internal_error")
    assert any(r.levelno >= logging.ERROR and "keys.json" in r.getMessage() for r in caplog.records)


def test_the_wire_texts_this_module_pins_are_the_published_literals() -> None:
    """The assertions below read these constants: this pin makes a wording change fail here, not silently pass."""
    assert ADMIN_KEY_GRANT_DETAIL == "only an admin API key can create an admin key"
    assert FOREIGN_NAMESPACE_DETAIL == "a non-admin API key can only manage keys in its own namespace"
    assert INVALID_NAMESPACE_DETAIL == (
        "namespace must start with a letter or digit, use only letters, digits, '_' and '-', be at most 64 "
        "characters, not end with '_', not contain '__' and not be 'deny-all'"
    )
    assert INVALID_EXPIRES_AT_DETAIL == "expires_at must be a timezone-aware ISO 8601 datetime"
    assert INVALID_STATUS_DETAIL == "status must be 'active', 'revoked', or 'all'"
    assert CREATE_KEY_FAILED_DETAIL == "key creation failed; see the server log for details"
    assert KEY_STORE_UNREADABLE_DETAIL == (
        "keys.json could not be read; no key changes were made; see the server log for details"
    )
