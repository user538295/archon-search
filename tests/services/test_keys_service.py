"""``KeysService.revoke`` over a real ``KeyStore`` in ``tmp_path`` (unit): outcome, idempotence, not-found rules, failures."""
from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from archon_search.key_manager import KEY_STORE_UNREADABLE_DETAIL, KeyStore, hash_token
from archon_search.services.authz import AuthIdentity
from archon_search.services.keys_command import KeysRevokeCommand, KeysRevokeOutcome
from archon_search.services.keys_service import (
    REVOKE_KEY_FAILED_DETAIL,
    TOML_KEY_HINT_DETAIL,
    KeysService,
    key_not_found_detail,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind

SENTINEL_PATH = "/SENTINEL-secret-dir-9f3a/keys.json"
ADMIN = AuthIdentity(namespace="default", admin=True)
ALICE = AuthIdentity(namespace="alice", admin=False)
SERVICE_LOGGER = "archon_search.services.keys_service"


async def _read_current() -> str:
    return "current-default-token"


async def _peek_current() -> str | None:
    return None


def _publish(token: str) -> None:
    del token


@pytest.fixture
def store(tmp_path: Path) -> KeyStore:
    return KeyStore(tmp_path / "keys.json")


@pytest.fixture
def service(store: KeyStore) -> KeysService:
    return KeysService(store, 0, _read_current, _peek_current, _publish)


@pytest.fixture
def write_count(store: KeyStore, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """One entry per ``keys.json`` write the store performs after this fixture is set up."""
    writes: list[int] = []
    real_write = store._write

    def _spy(records: list) -> None:
        writes.append(len(records))
        real_write(records)

    monkeypatch.setattr(store, "_write", _spy)
    return writes


async def _revoke(service: KeysService, key_id: object, caller: AuthIdentity = ADMIN) -> KeysRevokeOutcome:
    return await service.revoke(KeysRevokeCommand(key_id=key_id), caller)  # type: ignore[arg-type]


async def _refusal(service: KeysService, key_id: object, caller: AuthIdentity = ADMIN) -> ServiceError:
    with pytest.raises(ServiceError) as caught:
        await _revoke(service, key_id, caller)
    return caught.value


async def test_revoke_active_key_returns_the_outcome_and_a_second_revoke_writes_nothing(
    service: KeysService, store: KeyStore, write_count: list[int]
) -> None:
    created = await store.create("alice", None, None)
    write_count.clear()

    assert await _revoke(service, created.id) == KeysRevokeOutcome(id=created.id)
    assert write_count == [1]
    assert [r.status for r in await store.list_keys()] == ["revoked"]

    assert await _revoke(service, created.id) == KeysRevokeOutcome(id=created.id)
    assert write_count == [1]


@pytest.mark.parametrize("key_id", ["no-such-id", "", 123, None], ids=["unknown", "empty", "int", "none"])
async def test_revoke_unknown_and_non_string_ids_are_not_found_with_the_id_text(
    service: KeysService, store: KeyStore, write_count: list[int], key_id: object
) -> None:
    await store.create("alice", None, None)
    write_count.clear()

    error = await _refusal(service, key_id)

    assert error.kind is ServiceErrorKind.KEY_NOT_FOUND
    assert error.code == "not_found"
    assert error.detail == key_not_found_detail(key_id) == f"Key not found: {key_id!r}"
    assert write_count == []


@pytest.mark.parametrize("caller", [ADMIN, ALICE], ids=["admin", "non-admin"])
async def test_revoke_literal_null_answers_the_toml_hint(
    service: KeysService, write_count: list[int], caller: AuthIdentity
) -> None:
    error = await _refusal(service, "null", caller)

    assert error.kind is ServiceErrorKind.KEY_NOT_FOUND
    assert error.detail == TOML_KEY_HINT_DETAIL
    assert "archon-search.toml" in error.detail
    assert write_count == []


async def test_non_admin_revoking_a_foreign_namespace_or_an_admin_key_is_not_found_and_writes_nothing(
    service: KeysService, store: KeyStore, write_count: list[int]
) -> None:
    foreign = await store.create("bob", None, None)
    admin_in_own_namespace = await store.create("alice", None, None, admin=True)
    own = await store.create("alice", None, None)
    write_count.clear()

    for key_id in (foreign.id, admin_in_own_namespace.id):
        error = await _refusal(service, key_id, ALICE)
        assert error.kind is ServiceErrorKind.KEY_NOT_FOUND
        assert error.detail == key_not_found_detail(key_id)
    unknown = await _refusal(service, "no-such-id", ALICE)
    assert unknown.detail == key_not_found_detail("no-such-id")
    assert write_count == []
    assert {r.id: r.status for r in await store.list_keys()}[foreign.id] == "active"

    # Presence anchor: the same caller does revoke a non-admin key of its own namespace.
    assert await _revoke(service, own.id, ALICE) == KeysRevokeOutcome(id=own.id)
    assert write_count == [3]


@pytest.mark.parametrize("caller", [ADMIN, ALICE], ids=["admin", "non-admin"])
async def test_revoke_unreadable_store_answers_the_fixed_text_never_the_exception_text(
    service: KeysService, tmp_path: Path, write_count: list[int], caller: AuthIdentity
) -> None:
    keys_file = tmp_path / "keys.json"
    corrupt = b'{"token_hash": "SENTINEL-stored-value-9f3a" not json'
    keys_file.write_bytes(corrupt)

    error = await _refusal(service, "any-id", caller)

    assert error.kind is ServiceErrorKind.KEY_STORE_UNREADABLE
    assert error.code == "internal_error"
    assert error.detail == KEY_STORE_UNREADABLE_DETAIL
    assert "SENTINEL" not in error.detail
    assert write_count == []
    assert keys_file.read_bytes() == corrupt


@pytest.mark.parametrize("caller", [ADMIN, ALICE], ids=["admin", "non-admin"])
async def test_revoke_empty_id_is_not_found_even_when_a_stored_record_has_that_id(
    service: KeysService, store: KeyStore, tmp_path: Path, caller: AuthIdentity
) -> None:
    created = await store.create("alice", None, None)
    keys_file = tmp_path / "keys.json"
    records = json.loads(keys_file.read_bytes())
    records[0]["id"] = ""
    keys_file.write_text(json.dumps(records))
    before = keys_file.read_bytes()

    error = await _refusal(service, "", caller)

    assert error.kind is ServiceErrorKind.KEY_NOT_FOUND
    assert error.detail == key_not_found_detail("")
    assert keys_file.read_bytes() == before
    assert json.loads(before)[0]["token_hash"] == hash_token(created.token)  # the record with id "" is present


async def test_revoke_unexpected_failure_answers_revoke_key_failed_detail_with_the_cause_only_in_the_log(
    service: KeysService, store: KeyStore, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    created = await store.create("alice", None, None)

    async def _boom(key_id: str) -> None:
        raise OSError(f"cannot write {SENTINEL_PATH}")

    monkeypatch.setattr(store, "revoke", _boom)

    with caplog.at_level(logging.ERROR, logger=SERVICE_LOGGER):
        error = await _refusal(service, created.id)

    assert error.kind is ServiceErrorKind.KEY_OPERATION_FAILED
    assert error.code == "internal_error"
    assert error.detail == REVOKE_KEY_FAILED_DETAIL
    assert SENTINEL_PATH not in error.detail
    assert isinstance(error.__cause__, OSError)
    records = [r for r in caplog.records if r.name == SERVICE_LOGGER]
    assert len(records) == 1
    assert records[0].exc_info is not None
    assert SENTINEL_PATH in caplog.text
    assert created.token not in caplog.text
    assert hash_token(created.token) not in caplog.text
