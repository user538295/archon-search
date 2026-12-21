"""Characterization of the REST ``/keys`` behaviour that must survive the service cutover.

Pins the four routes (``POST /keys``, ``GET /keys``, ``DELETE /keys/{id}``, ``POST /keys/rotate``): statuses, body
fields, the ``403`` and ``404`` texts, the rotate ``409`` and ``403``, and a ``keys.json`` written before the ``admin``
field existed. Written against the pre-cutover handlers; later cutovers keep them green except documented deltas.
"""
from __future__ import annotations

import json
import secrets
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from archon_search.config import SearchConfig
from archon_search.constants import DEFAULT_NAMESPACE
from archon_search.jobs.scheduler import JobScheduler
from archon_search.jobs.store import JobStore
from archon_search.key_manager import ENV_VAR, get_keys_file, hash_token
from archon_search.server.app import create_app
from archon_search.services.authz import (
    ADMIN_KEY_GRANT_DETAIL,
    ADMIN_REQUIRED_DETAIL,
    FOREIGN_NAMESPACE_DETAIL,
)
from archon_search.services.keys_command import (
    INVALID_NAMESPACE_DETAIL as _INVALID_NAMESPACE_DETAIL,
)

_FOREIGN_NAMESPACE = "other"
_TOML_NAMESPACE = "toml-ns"
_CREATE_KEYS = frozenset(
    {"id", "token", "namespace", "label", "created_at", "expires_at", "status", "admin"}
)
_LIST_KEYS = frozenset({"id", "namespace", "label", "created_at", "expires_at", "status", "admin"})
_ROTATE_KEYS = frozenset(
    {"new_key_id", "token", "status", "old_key_id", "old_key_expires_at", "old_key_status"}
)
_TOML_KEY_HINT = (
    "This key is managed via archon-search.toml [namespaces] — "
    "remove it from the config file and restart the server."
)
_INVALID_NAMESPACE = "bad ns"
_LEGACY_STAMP_AFTER_STARTUP = "2030-01-01T00:00:00Z"
_BLANK_CURRENT_KEY_DETAIL = "current_token must not be empty"
_FROZEN_NOW = datetime(2030, 6, 7, 8, 9, 10, 123456, tzinfo=UTC)
_FROZEN_CREATED_AT = "2030-06-07T08:09:10.123456Z"
_EXPIRES_AT_REQUEST = "2031-02-03T04:05:06+00:00"
_EXPIRES_AT_CREATE_BODY = "2031-02-03T04:05:06Z"
_EXPIRES_AT_LIST_BODY = "2031-02-03T04:05:06Z"
_ROTATE_ENV_CONFLICT = (
    "Cannot rotate: ARCHON_SEARCH_API_KEY env var is set; "
    "unset it first and restart the server to use managed key rotation."
)


def _build_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, env_key: str | None, toml_token: str | None = None):
    monkeypatch.setenv("ARCHON_SEARCH_DATA_DIR", str(tmp_path))
    if env_key is None:
        monkeypatch.delenv(ENV_VAR, raising=False)
    else:
        monkeypatch.setenv(ENV_VAR, env_key)
    config = SearchConfig()
    config.db_path = str(tmp_path / "db")
    if toml_token is not None:
        config.namespaces = {toml_token: _TOML_NAMESPACE}
    store = JobStore(path=tmp_path / "jobs.json")
    scheduler = JobScheduler(store=store, max_concurrent=config.jobs.max_concurrent_bulk, dispatch_fn=lambda job: None)
    return create_app(config, store, scheduler=scheduler)


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def admin_token() -> str:
    return secrets.token_hex(32)


@pytest.fixture
def toml_token() -> str:
    return secrets.token_hex(32)


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, admin_token: str, toml_token: str) -> Iterator[TestClient]:
    app = _build_app(tmp_path, monkeypatch, env_key=admin_token, toml_token=toml_token)
    with TestClient(app, headers=_bearer(admin_token)) as test_client:
        yield test_client


def _create(client: TestClient, namespace: str = DEFAULT_NAMESPACE, **extra: object) -> dict:
    response = client.post("/keys", json={"namespace": namespace, **extra})
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.integration
def test_post_keys_201_body_fields_and_token_only_in_the_create_answer(client: TestClient) -> None:
    created = _create(client, _FOREIGN_NAMESPACE, label="ci")

    assert set(created) == _CREATE_KEYS
    assert created["namespace"] == _FOREIGN_NAMESPACE
    assert created["label"] == "ci"
    assert created["status"] == "active"
    assert created["admin"] is False
    assert created["expires_at"] is None
    assert created["id"]
    assert len(created["token"]) == 64

    listing = client.get("/keys?status=all").json()
    row = next(r for r in listing["keys"] if r["id"] == created["id"])
    assert set(row) == _LIST_KEYS
    assert row["created_at"] == created["created_at"]
    assert all("token" not in r for r in listing["keys"])
    assert created["token"] not in json.dumps(listing)

    admin_key = _create(client, admin=True)
    assert admin_key["admin"] is True


@pytest.mark.integration
def test_get_keys_default_filter_hidden_revoked_count_and_toml_token_with_null_id(client: TestClient) -> None:
    kept = _create(client, _FOREIGN_NAMESPACE)
    revoked = _create(client, _FOREIGN_NAMESPACE)
    other_ns_revoked = _create(client, "third")
    for key in (revoked, other_ns_revoked):
        assert client.delete(f"/keys/{key['id']}").status_code == 200

    default_view = client.get("/keys").json()
    assert set(default_view) == {"keys", "hidden_revoked_count"}
    assert {r["status"] for r in default_view["keys"]} == {"active"}
    assert kept["id"] in {r["id"] for r in default_view["keys"]}
    assert revoked["id"] not in {r["id"] for r in default_view["keys"]}
    assert default_view["hidden_revoked_count"] == 2

    toml_rows = [r for r in default_view["keys"] if r["id"] is None]
    assert [(r["namespace"], r["status"], r["admin"]) for r in toml_rows] == [(_TOML_NAMESPACE, "active", False)]

    scoped = client.get(f"/keys?namespace={_FOREIGN_NAMESPACE}").json()
    assert {r["id"] for r in scoped["keys"]} == {kept["id"]}
    assert scoped["hidden_revoked_count"] == 1

    revoked_only = client.get(f"/keys?status=revoked&namespace={_FOREIGN_NAMESPACE}").json()
    assert [r["id"] for r in revoked_only["keys"]] == [revoked["id"]]
    assert revoked_only["hidden_revoked_count"] == 0
    everything = client.get("/keys?status=all").json()
    assert everything["hidden_revoked_count"] == 0
    assert {revoked["id"], other_ns_revoked["id"], kept["id"]} <= {r["id"] for r in everything["keys"]}


@pytest.mark.integration
def test_non_admin_key_is_pinned_to_its_namespace_and_refused_foreign_scope_with_403(client: TestClient) -> None:
    own = _create(client, _FOREIGN_NAMESPACE)
    sibling = _create(client, _FOREIGN_NAMESPACE)
    foreign = _create(client, "third")
    admin_in_ns = _create(client, _FOREIGN_NAMESPACE, admin=True)
    caller = {"headers": _bearer(own["token"])}

    listed = client.get("/keys", **caller).json()
    assert {r["id"] for r in listed["keys"]} == {own["id"], sibling["id"]}
    assert admin_in_ns["id"] not in {r["id"] for r in listed["keys"]}

    refused = client.get("/keys?namespace=third", **caller)
    assert (refused.status_code, refused.json()) == (403, {"detail": FOREIGN_NAMESPACE_DETAIL})
    refused = client.post("/keys", json={"namespace": "third"}, **caller)
    assert (refused.status_code, refused.json()) == (403, {"detail": FOREIGN_NAMESPACE_DETAIL})
    refused = client.post("/keys", json={"namespace": _FOREIGN_NAMESPACE, "admin": True}, **caller)
    assert (refused.status_code, refused.json()) == (403, {"detail": ADMIN_KEY_GRANT_DETAIL})
    assert client.post("/keys", json={"namespace": _FOREIGN_NAMESPACE}, **caller).status_code == 201

    for key_id in (foreign["id"], admin_in_ns["id"]):
        response = client.delete(f"/keys/{key_id}", **caller)
        assert (response.status_code, response.json()) == (404, {"detail": f"Key not found: {key_id!r}"})
    assert client.delete(f"/keys/{sibling['id']}", **caller).status_code == 200


@pytest.mark.integration
def test_delete_key_200_idempotent_and_404_for_unknown_and_foreign_ids(client: TestClient) -> None:
    key = _create(client, _FOREIGN_NAMESPACE)

    for _ in range(2):
        response = client.delete(f"/keys/{key['id']}")
        assert (response.status_code, response.json()) == (200, {"id": key["id"], "status": "revoked"})

    unknown = "no-such-id"
    response = client.delete(f"/keys/{unknown}")
    assert (response.status_code, response.json()) == (404, {"detail": f"Key not found: {unknown!r}"})

    response = client.delete("/keys/null")
    assert (response.status_code, response.json()) == (404, {"detail": _TOML_KEY_HINT})

    # a non-admin key of another namespace sees an existing key as unknown
    foreign_caller = _create(client, "third")
    target = _create(client, _FOREIGN_NAMESPACE)
    response = client.delete(f"/keys/{target['id']}", headers=_bearer(foreign_caller["token"]))
    assert (response.status_code, response.json()) == (404, {"detail": f"Key not found: {target['id']!r}"})
    assert client.get("/keys?status=revoked").json()["hidden_revoked_count"] == 0
    assert target["id"] in {r["id"] for r in client.get("/keys").json()["keys"]}


@pytest.mark.integration
def test_rotate_200_body_the_403_for_a_non_admin_and_409_with_the_env_key_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, admin_token: str
) -> None:
    app = _build_app(tmp_path, monkeypatch, env_key=admin_token)
    with TestClient(app, headers=_bearer(admin_token)) as env_client:
        conflict = env_client.post("/keys/rotate", json={})
        assert (conflict.status_code, conflict.json()) == (409, {"detail": _ROTATE_ENV_CONFLICT})
        non_admin = env_client.post("/keys", json={"namespace": _FOREIGN_NAMESPACE}).json()
        forbidden = env_client.post("/keys/rotate", json={}, headers=_bearer(non_admin["token"]))
        assert (forbidden.status_code, forbidden.json()) == (403, {"detail": ADMIN_REQUIRED_DETAIL})

    monkeypatch.delenv(ENV_VAR, raising=False)
    app = _build_app(tmp_path / "fresh", monkeypatch, env_key=None)
    first_token = app.state.api_key
    with TestClient(app) as client:
        response = client.post("/keys/rotate", json={}, headers=_bearer(first_token))
        assert response.status_code == 200, response.text
        body = response.json()
        assert set(body) == _ROTATE_KEYS
        assert body["status"] == "active"
        assert body["token"] != first_token
        assert body["old_key_id"] is None  # the auto-generated first key was never in keys.json
        assert app.state.api_key == body["token"]

        second = client.post("/keys/rotate", json={"grace_seconds": 0}, headers=_bearer(body["token"]))
        assert second.status_code == 200, second.text
        assert second.json()["old_key_id"] == body["new_key_id"]
        assert second.json()["old_key_status"] == "revoked"
        assert client.get("/keys", headers=_bearer(body["token"])).status_code == 401


@pytest.mark.integration
def test_post_keys_422_for_an_invalid_namespace_is_the_fixed_text_and_creates_nothing(client: TestClient) -> None:
    # The delta the keys service cutover (BE-10) landed: the text no longer quotes the caller's namespace.
    before = {r["id"] for r in client.get("/keys?status=all").json()["keys"]}

    response = client.post("/keys", json={"namespace": _INVALID_NAMESPACE})

    assert (response.status_code, response.json()) == (422, {"detail": _INVALID_NAMESPACE_DETAIL})
    assert {r["id"] for r in client.get("/keys?status=all").json()["keys"]} == before


@pytest.mark.integration
def test_rotate_500_for_a_blank_current_key_carries_the_exception_text_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Delta pin: today ``detail`` is ``str(exc)`` of BlankCurrentKeyError; BE-14 answers a sanitized constant.
    app = _build_app(tmp_path, monkeypatch, env_key=None)
    with TestClient(app) as client:
        admin = client.post(
            "/keys", json={"namespace": DEFAULT_NAMESPACE, "admin": True}, headers=_bearer(app.state.api_key)
        )
        assert admin.status_code == 201, admin.text
        app.state.api_key = ""  # the blank default key a rotation reads from server state
        keys_before = get_keys_file().read_bytes()

        response = client.post("/keys/rotate", json={}, headers=_bearer(admin.json()["token"]))

        assert (response.status_code, response.json()) == (500, {"detail": _BLANK_CURRENT_KEY_DETAIL})
        assert get_keys_file().read_bytes() == keys_before


@pytest.mark.integration
def test_key_dates_are_iso_8601_strings_in_the_create_and_list_bodies(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return _FROZEN_NOW

    monkeypatch.setattr("archon_search.key_manager.datetime", _FrozenDatetime)

    created = _create(client, _FOREIGN_NAMESPACE, expires_at=_EXPIRES_AT_REQUEST)

    assert created["created_at"] == _FROZEN_CREATED_AT
    assert created["expires_at"] == _EXPIRES_AT_CREATE_BODY
    row = next(r for r in client.get("/keys?status=all").json()["keys"] if r["id"] == created["id"])
    assert row["created_at"] == _FROZEN_CREATED_AT
    assert row["expires_at"] == _EXPIRES_AT_LIST_BODY


@pytest.mark.integration
def test_keys_json_without_the_admin_field_parses_as_today_and_a_read_never_rewrites_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, admin_token: str
) -> None:
    monkeypatch.setenv("ARCHON_SEARCH_DATA_DIR", str(tmp_path))
    legacy_default_token = secrets.token_hex(32)
    legacy_foreign_token = secrets.token_hex(32)
    stamp = "2030-01-01T00:00:00+00:00"

    def legacy(key_id: str, token: str, namespace: str) -> dict:
        return {
            "id": key_id,
            "token_hash": hash_token(token),
            "namespace": namespace,
            "label": None,
            "created_at": stamp,
            "expires_at": None,
            "status": "active",
        }

    keys_file = get_keys_file()
    keys_file.parent.mkdir(parents=True, exist_ok=True)
    stored = [
        legacy("legacy-default", legacy_default_token, DEFAULT_NAMESPACE),
        legacy("legacy-foreign", legacy_foreign_token, _FOREIGN_NAMESPACE),
    ]
    assert all("admin" not in entry for entry in stored)
    keys_file.write_text(json.dumps(stored))

    app = _build_app(tmp_path, monkeypatch, env_key=admin_token)
    with TestClient(app) as client:
        # Startup DOES rewrite a legacy keys.json once: it adds the resolved ``admin`` field (the default-namespace
        # key becomes admin, the other does not) and normalizes ``created_at`` to the ``Z`` form. Pin that
        # post-startup content, then require that reads leave it byte-identical.
        migrated = json.loads(keys_file.read_text())
        assert migrated == [
            {**stored[0], "created_at": _LEGACY_STAMP_AFTER_STARTUP, "admin": True},
            {**stored[1], "created_at": _LEGACY_STAMP_AFTER_STARTUP, "admin": False},
        ]
        before_bytes = keys_file.read_bytes()
        before_mtime = keys_file.stat().st_mtime_ns

        listing = client.get("/keys?status=all", headers=_bearer(legacy_default_token))
        assert listing.status_code == 200, listing.text
        admin_by_id = {r["id"]: r["admin"] for r in listing.json()["keys"]}
        assert admin_by_id == {"legacy-default": True, "legacy-foreign": False}

        # the foreign legacy key resolves to non-admin: pinned to its own namespace
        scoped = client.get("/keys", headers=_bearer(legacy_foreign_token))
        assert scoped.status_code == 200, scoped.text
        refused = client.get(f"/keys?namespace={DEFAULT_NAMESPACE}", headers=_bearer(legacy_foreign_token))
        assert (refused.status_code, refused.json()) == (403, {"detail": FOREIGN_NAMESPACE_DETAIL})

        assert keys_file.read_bytes() == before_bytes
        assert keys_file.stat().st_mtime_ns == before_mtime
