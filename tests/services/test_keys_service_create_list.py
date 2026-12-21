"""``KeysService.create`` and ``KeysService.list`` over a real ``KeyStore`` in ``tmp_path`` (unit): the C1 order of checks."""
from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from archon_search.key_manager import (
    KEY_STORE_UNREADABLE_DETAIL,
    KeyRecord,
    KeyStore,
    hash_token,
)
from archon_search.services.authz import (
    ADMIN_KEY_GRANT_DETAIL,
    FOREIGN_NAMESPACE_DETAIL,
    AuthIdentity,
)
from archon_search.services.keys_command import (
    INVALID_EXPIRES_AT_DETAIL,
    INVALID_NAMESPACE_DETAIL,
    INVALID_STATUS_DETAIL,
    KeysCreateCommand,
    KeysCreateOutcome,
    KeysListCommand,
    KeysListOutcome,
)
from archon_search.services.keys_service import CREATE_KEY_FAILED_DETAIL, KeysService
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from tests._keys_file_watch import KeysFileWatch

SENTINEL_PATH = "/SENTINEL-secret-dir-9f3a/keys.json"
ADMIN = AuthIdentity(namespace="default", admin=True)
ALICE = AuthIdentity(namespace="alice", admin=False)
SERVICE_LOGGER = "archon_search.services.keys_service"
FUTURE = datetime(2999, 1, 1, tzinfo=UTC)
PAST = datetime(2001, 1, 1, tzinfo=UTC)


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


async def _create(service: KeysService, caller: AuthIdentity = ADMIN, **fields: object) -> KeysCreateOutcome:
    return await service.create(KeysCreateCommand(**fields), caller)  # type: ignore[arg-type]


async def _create_refusal(service: KeysService, caller: AuthIdentity = ADMIN, **fields: object) -> ServiceError:
    with pytest.raises(ServiceError) as caught:
        await _create(service, caller, **fields)
    return caught.value


async def _list(service: KeysService, caller: AuthIdentity = ADMIN, **fields: object) -> KeysListOutcome:
    return await service.list(KeysListCommand(**fields), caller)  # type: ignore[arg-type]


async def _list_refusal(service: KeysService, caller: AuthIdentity = ADMIN, **fields: object) -> ServiceError:
    with pytest.raises(ServiceError) as caught:
        await _list(service, caller, **fields)
    return caught.value


async def test_create_non_admin_asking_admin_is_key_forbidden_with_the_admin_grant_text_and_writes_nothing(
    service: KeysService, keys_file_watch: KeysFileWatch
) -> None:
    error = await _create_refusal(service, ALICE, namespace="alice", admin=True)

    assert error.kind is ServiceErrorKind.KEY_FORBIDDEN
    assert error.code == "forbidden"
    assert error.detail == ADMIN_KEY_GRANT_DETAIL
    assert not keys_file_watch.rewritten

    # Presence anchor: the same caller creates an ordinary key of its own namespace.
    outcome = await _create(service, ALICE, namespace="alice")
    assert outcome.key.namespace == "alice"
    assert keys_file_watch.rewritten


async def test_create_foreign_namespace_non_admin_is_forbidden_before_the_namespace_is_validated(
    service: KeysService, keys_file_watch: KeysFileWatch
) -> None:
    for namespace in ("bob", "Bad Name!!", "deny-all", "a__b"):
        error = await _create_refusal(service, ALICE, namespace=namespace, expires_at="not-a-date")
        assert error.kind is ServiceErrorKind.KEY_FORBIDDEN
        assert error.detail == FOREIGN_NAMESPACE_DETAIL
    assert not keys_file_watch.rewritten

    # Presence anchor: an admin asking for the same bad name gets the validation outcome.
    admin_error = await _create_refusal(service, ADMIN, namespace="Bad Name!!")
    assert admin_error.kind is ServiceErrorKind.VALIDATION


@pytest.mark.parametrize("namespace", ["Bad Name!!", "deny-all", "a__b", "trailing_", "_lead", "x" * 65, ""])
async def test_create_invalid_namespace_is_the_fixed_validation_text_that_does_not_quote_the_name(
    service: KeysService, keys_file_watch: KeysFileWatch, namespace: str
) -> None:
    error = await _create_refusal(service, ADMIN, namespace=namespace)

    assert error.kind is ServiceErrorKind.VALIDATION
    assert error.code == "validation_error"
    assert error.detail == INVALID_NAMESPACE_DETAIL
    assert "Invalid namespace" not in error.detail
    assert not keys_file_watch.rewritten


@pytest.mark.parametrize(
    "expires_at",
    ["not-a-date", "", "2030-01-01T00:00:00", datetime(2030, 1, 1)],
    ids=["unparsable", "empty", "naive-string", "naive-datetime"],
)
async def test_create_unparsable_or_naive_expires_at_is_the_fixed_text_after_authorization(
    service: KeysService, keys_file_watch: KeysFileWatch, expires_at: object
) -> None:
    error = await _create_refusal(service, ADMIN, namespace="alice", expires_at=expires_at)
    assert error.kind is ServiceErrorKind.VALIDATION
    assert error.detail == INVALID_EXPIRES_AT_DETAIL
    assert str(expires_at) not in error.detail or expires_at == ""
    assert not keys_file_watch.rewritten

    # Authorization runs first: a non-admin asking for an admin key with the same bad value gets the 403 text.
    forbidden = await _create_refusal(service, ALICE, namespace="alice", admin=True, expires_at=expires_at)
    assert forbidden.kind is ServiceErrorKind.KEY_FORBIDDEN
    assert forbidden.detail == ADMIN_KEY_GRANT_DETAIL
    assert not keys_file_watch.rewritten

    # Presence anchor: an aware ISO string, with the Z suffix, is accepted and parsed to an aware datetime.
    accepted = await _create(service, ADMIN, namespace="alice", expires_at="2999-01-01T00:00:00Z")
    assert accepted.key.expires_at == FUTURE


async def test_create_past_expires_at_is_accepted_and_the_key_is_never_active(
    service: KeysService, store: KeyStore
) -> None:
    past = await _create(service, ADMIN, namespace="alice", expires_at=PAST)
    future = await _create(service, ADMIN, namespace="alice", expires_at=(datetime.now(UTC) + timedelta(days=1)).isoformat())

    assert past.key.expires_at == PAST
    assert past.key.status == "active"
    assert {r.id for r in await store.active_keys()} == {future.key.id}
    stored = {r.id: r for r in await store.list_keys()}
    assert stored[past.key.id].token_hash == hash_token(past.token)
    assert stored[past.key.id].created_at == past.key.created_at


async def _seed(store: KeyStore) -> dict[str, str]:
    """Active and revoked keys in two namespaces, an admin key and a TOML synthetic record; return ids by name."""
    ids = {
        "alice": (await store.create("alice", "a", None)).id,
        "alice_revoked": (await store.create("alice", "ar", None)).id,
        "alice_admin": (await store.create("alice", "aa", None, admin=True)).id,
        "bob": (await store.create("bob", "b", None)).id,
        "bob_revoked": (await store.create("bob", "br", None)).id,
    }
    await store.revoke(ids["alice_revoked"])
    await store.revoke(ids["bob_revoked"])
    await store.load_synthetic_records(
        [KeyRecord(id=None, token_hash=hash_token("toml-token"), namespace="alice", created_at=datetime.now(UTC))]
    )
    return ids


async def test_list_default_shows_active_keys_toml_null_id_and_the_namespace_scoped_hidden_revoked_count(
    service: KeysService, store: KeyStore
) -> None:
    ids = await _seed(store)

    everything = await _list(service, ADMIN)
    assert {k.id for k in everything.keys} == {ids["alice"], ids["alice_admin"], ids["bob"], None}
    assert everything.hidden_revoked_count == 2
    assert all(k.status == "active" for k in everything.keys)

    scoped = await _list(service, ADMIN, namespace="bob")
    assert [k.id for k in scoped.keys] == [ids["bob"]]
    assert scoped.hidden_revoked_count == 1

    alice = await _list(service, ADMIN, namespace="alice")
    toml = next(k for k in alice.keys if k.id is None)
    assert toml.namespace == "alice"
    assert toml.status == "active"
    assert alice.hidden_revoked_count == 1


async def test_list_revoked_and_all_have_no_hidden_count_and_an_unknown_status_is_the_validation_outcome(
    service: KeysService, store: KeyStore
) -> None:
    ids = await _seed(store)

    revoked = await _list(service, ADMIN, status="revoked")
    assert {k.id for k in revoked.keys} == {ids["alice_revoked"], ids["bob_revoked"]}
    assert revoked.hidden_revoked_count == 0

    everything = await _list(service, ADMIN, status="all", namespace="alice")
    assert {k.id for k in everything.keys} == {ids["alice"], ids["alice_revoked"], ids["alice_admin"], None}
    assert everything.hidden_revoked_count == 0

    for status in ("expired", "ACTIVE", ""):
        error = await _list_refusal(service, ADMIN, status=status)
        assert error.kind is ServiceErrorKind.VALIDATION
        assert error.detail == INVALID_STATUS_DETAIL

    # Status is validated before authorization: a non-admin naming a foreign namespace with a bad status gets the validation text.
    first = await _list_refusal(service, ALICE, status="expired", namespace="bob")
    assert first.kind is ServiceErrorKind.VALIDATION


async def test_list_non_admin_sees_own_non_admin_keys_foreign_namespace_is_forbidden_admin_sees_all(
    service: KeysService, store: KeyStore
) -> None:
    ids = await _seed(store)

    own = await _list(service, ALICE)
    assert {k.id for k in own.keys} == {ids["alice"], None}
    assert own.hidden_revoked_count == 1
    assert ids["alice_admin"] not in {k.id for k in (await _list(service, ALICE, status="all")).keys}
    assert {k.id for k in (await _list(service, ALICE, namespace="alice")).keys} == {ids["alice"], None}

    error = await _list_refusal(service, ALICE, namespace="bob")
    assert error.kind is ServiceErrorKind.KEY_FORBIDDEN
    assert error.detail == FOREIGN_NAMESPACE_DETAIL

    admin_all = await _list(service, ADMIN, status="all")
    assert len(admin_all.keys) == 6
    assert {k.namespace for k in admin_all.keys} == {"alice", "bob"}


async def test_list_of_an_unreadable_keys_json_is_the_empty_list_while_create_fails_closed(
    service: KeysService, tmp_path: Path, keys_file_watch: KeysFileWatch
) -> None:
    keys_file = tmp_path / "keys.json"
    corrupt = b'{"token_hash": "SENTINEL-stored-value-9f3a" not json'
    keys_file.write_bytes(corrupt)
    keys_file_watch.reset()

    for status in ("active", "revoked", "all"):
        assert await _list(service, ADMIN, status=status) == KeysListOutcome(keys=(), hidden_revoked_count=0)

    error = await _create_refusal(service, ADMIN, namespace="alice")

    assert error.kind is ServiceErrorKind.KEY_STORE_UNREADABLE
    assert error.code == "internal_error"
    assert error.detail == KEY_STORE_UNREADABLE_DETAIL
    assert "SENTINEL" not in error.detail
    assert not keys_file_watch.rewritten
    assert keys_file.read_bytes() == corrupt


async def test_create_unexpected_failure_answers_create_key_failed_detail_with_the_cause_only_in_the_log(
    service: KeysService, store: KeyStore, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def _boom(*args: object, **kwargs: object) -> None:
        raise OSError(f"cannot write {SENTINEL_PATH}")

    monkeypatch.setattr(store, "create", _boom)

    with caplog.at_level(logging.ERROR, logger=SERVICE_LOGGER):
        error = await _create_refusal(service, ADMIN, namespace="alice")

    assert error.kind is ServiceErrorKind.KEY_OPERATION_FAILED
    assert error.code == "internal_error"
    assert error.detail == CREATE_KEY_FAILED_DETAIL
    assert SENTINEL_PATH not in error.detail
    assert isinstance(error.__cause__, OSError)
    records = [r for r in caplog.records if r.name == SERVICE_LOGGER]
    assert len(records) == 1
    assert records[0].exc_info is not None
    assert SENTINEL_PATH in caplog.text
