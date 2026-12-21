"""``KeysService.rotate`` over a real ``KeyStore`` in ``tmp_path`` (unit): the C1 order of checks and the fixed C2 texts (S29-S34, S47)."""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from archon_search.constants import MAX_ROTATE_GRACE_SECONDS
from archon_search.key_manager import (
    BLANK_CURRENT_KEY_DETAIL,
    ENV_VAR,
    KEY_STORE_UNREADABLE_DETAIL,
    ROTATE_KEYS_JSON_FAILED_DETAIL,
    ROTATE_WRITE_FAILED_DETAIL,
    BlankCurrentKeyError,
    KeyFileWriteError,
    KeyStore,
    KeyStoreUnreadableError,
    RotationIncompleteError,
    hash_token,
)
from archon_search.services.authz import ADMIN_REQUIRED_DETAIL, AuthIdentity
from archon_search.services.keys_command import (
    INVALID_GRACE_DETAIL,
    KeysCreateCommand,
    KeysListCommand,
    KeysRevokeCommand,
    KeysRotateCommand,
)
from archon_search.services.keys_service import (
    ENV_KEY_ROTATE_CONFLICT_DETAIL,
    ROTATE_KEY_FAILED_DETAIL,
    KeysService,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from tests._keys_file_watch import KeysFileWatch

ADMIN = AuthIdentity(namespace="default", admin=True)
ALICE = AuthIdentity(namespace="alice", admin=False)
ORIGINAL_TOKEN = "original-default-token"
SERVICE_LOGGER = "archon_search.services.keys_service"
SENTINEL = "SENTINEL-/private/path/keys.json"
CONFIGURED_GRACE_SECONDS = 30
ARGUMENT_GRACE_SECONDS = 600
GRACE_TOLERANCE = timedelta(seconds=30)


class _Current:
    """The current default key as REST holds it: a reader, a read-only peek and a publisher over one value."""

    def __init__(self, token: str) -> None:
        self.token = token
        self.reads = 0

    async def read(self) -> str:
        self.reads += 1
        return self.token

    async def peek(self) -> str | None:
        return self.token

    def publish(self, token: str) -> None:
        self.token = token


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    monkeypatch.setenv("ARCHON_SEARCH_KEY_FILE", str(tmp_path / ".search.env"))


@pytest.fixture
def store(tmp_path: Path) -> KeyStore:
    return KeyStore(tmp_path / "keys.json")


@pytest.fixture
def current() -> _Current:
    return _Current(ORIGINAL_TOKEN)


def _service(store: KeyStore, current: _Current, default_grace_seconds: int = 0) -> KeysService:
    return KeysService(store, default_grace_seconds, current.read, current.peek, current.publish)


def _nothing_written(tmp_path: Path, watch: KeysFileWatch) -> bool:
    return not (tmp_path / ".search.env").exists() and not watch.rewritten


async def test_rotate_non_admin_is_key_forbidden_with_the_admin_required_text(
    tmp_path: Path, store: KeyStore, current: _Current, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The env variable is set too: the admin check runs first, so the caller never learns about the conflict.
    monkeypatch.setenv(ENV_VAR, "any")
    watch = KeysFileWatch(tmp_path / "keys.json")

    with pytest.raises(ServiceError) as caught:
        await _service(store, current).rotate(KeysRotateCommand(grace_seconds=MAX_ROTATE_GRACE_SECONDS + 1), ALICE)

    assert caught.value.kind is ServiceErrorKind.KEY_FORBIDDEN
    assert caught.value.detail == ADMIN_REQUIRED_DETAIL
    assert _nothing_written(tmp_path, watch)
    assert current.reads == 0
    assert current.token == ORIGINAL_TOKEN


async def test_rotate_with_the_env_key_set_is_the_key_conflict(
    tmp_path: Path, store: KeyStore, current: _Current, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_VAR, "env-supplied-token")
    watch = KeysFileWatch(tmp_path / "keys.json")

    with pytest.raises(ServiceError) as caught:
        await _service(store, current).rotate(KeysRotateCommand(), ADMIN)

    assert caught.value.kind is ServiceErrorKind.KEY_CONFLICT
    assert caught.value.detail == ENV_KEY_ROTATE_CONFLICT_DETAIL
    assert "ARCHON_SEARCH_API_KEY" in caught.value.detail
    assert _nothing_written(tmp_path, watch)
    assert current.reads == 0
    assert current.token == ORIGINAL_TOKEN


@pytest.mark.parametrize("bad", [-1, MAX_ROTATE_GRACE_SECONDS + 1, 10**18, True, "sixty-seven", 1.5])
async def test_grace_argument_out_of_range_is_the_fixed_validation_text_without_the_value(
    tmp_path: Path, store: KeyStore, current: _Current, bad: Any
) -> None:
    watch = KeysFileWatch(tmp_path / "keys.json")

    with pytest.raises(ServiceError) as caught:
        await _service(store, current, CONFIGURED_GRACE_SECONDS).rotate(KeysRotateCommand(grace_seconds=bad), ADMIN)

    assert caught.value.kind is ServiceErrorKind.VALIDATION
    assert caught.value.detail == INVALID_GRACE_DETAIL
    assert str(MAX_ROTATE_GRACE_SECONDS) in INVALID_GRACE_DETAIL
    assert str(bad) not in caught.value.detail
    assert _nothing_written(tmp_path, watch)
    assert current.reads == 0


async def _seeded_default(store: KeyStore, current: _Current) -> str:
    """Make the current default key a recorded one, so a rotation has an old record to retire; return its id."""
    outcome = await store.record_rotation(ORIGINAL_TOKEN, 0, "seeded-default-token")
    current.token = "seeded-default-token"
    return outcome.new_key_id


@pytest.mark.parametrize(
    ("argument", "configured", "expected_grace_seconds"),
    [
        pytest.param(ARGUMENT_GRACE_SECONDS, CONFIGURED_GRACE_SECONDS, ARGUMENT_GRACE_SECONDS, id="argument-wins"),
        pytest.param(None, CONFIGURED_GRACE_SECONDS, CONFIGURED_GRACE_SECONDS, id="configured-default"),
        pytest.param(None, 0, 0, id="no-config-is-zero"),
        pytest.param(0, CONFIGURED_GRACE_SECONDS, 0, id="explicit-zero-beats-the-configured-default"),
        pytest.param(MAX_ROTATE_GRACE_SECONDS, 0, MAX_ROTATE_GRACE_SECONDS, id="upper-bound-accepted"),
    ],
)
async def test_grace_argument_is_validated_else_the_configured_default_else_zero(
    store: KeyStore, current: _Current, argument: int | None, configured: int, expected_grace_seconds: int
) -> None:
    old_id = await _seeded_default(store, current)
    before = datetime.now(UTC)

    outcome = await _service(store, current, configured).rotate(KeysRotateCommand(grace_seconds=argument), ADMIN)

    after = datetime.now(UTC)
    assert outcome.old_key_id == old_id
    if expected_grace_seconds == 0:
        assert outcome.old_key_status == "revoked"
    else:
        assert outcome.old_key_status == "active"
        assert outcome.old_key_expires_at is not None
        window = timedelta(seconds=expected_grace_seconds)
        assert before + window - GRACE_TOLERANCE <= outcome.old_key_expires_at <= after + window + GRACE_TOLERANCE
    assert current.token == outcome.token
    assert outcome.new_key_id != old_id


_EXCEPTION_CASES: list[tuple[Exception, ServiceErrorKind, str]] = [
    (KeyFileWriteError(SENTINEL), ServiceErrorKind.KEY_OPERATION_FAILED, ROTATE_WRITE_FAILED_DETAIL),
    (RotationIncompleteError(SENTINEL), ServiceErrorKind.KEY_OPERATION_FAILED, ROTATE_KEYS_JSON_FAILED_DETAIL),
    (BlankCurrentKeyError(SENTINEL), ServiceErrorKind.KEY_OPERATION_FAILED, BLANK_CURRENT_KEY_DETAIL),
    (KeyStoreUnreadableError(SENTINEL), ServiceErrorKind.KEY_STORE_UNREADABLE, KEY_STORE_UNREADABLE_DETAIL),
    (RuntimeError(SENTINEL), ServiceErrorKind.KEY_OPERATION_FAILED, ROTATE_KEY_FAILED_DETAIL),
]


@pytest.mark.parametrize(
    ("raised", "kind", "detail"),
    _EXCEPTION_CASES,
    ids=["key-file-write", "rotation-incomplete", "blank-current-key", "store-unreadable", "any-other"],
)
async def test_each_rotation_exception_answers_its_own_fixed_text_never_str_exc(
    store: KeyStore,
    current: _Current,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    raised: Exception,
    kind: ServiceErrorKind,
    detail: str,
) -> None:
    # The use case is stubbed, so this pins only the mapping; what a failure leaves on disk is pinned by the real-failure tests below.
    async def fail(*_args: object, **_kwargs: object) -> None:
        raise raised

    monkeypatch.setattr("archon_search.services.keys_service.rotate_and_persist_default_key", fail)

    with caplog.at_level(logging.INFO, logger=SERVICE_LOGGER), pytest.raises(ServiceError) as caught:
        await _service(store, current).rotate(KeysRotateCommand(), ADMIN)

    assert caught.value.kind is kind
    assert caught.value.detail == detail
    assert SENTINEL not in caught.value.detail
    assert caught.value.__cause__ is raised
    # Only an unexpected exception is logged by the service (with its traceback); the use case logged the others.
    service_records = [r for r in caplog.records if r.name == SERVICE_LOGGER]
    assert any(r.exc_info for r in service_records) is isinstance(raised, RuntimeError)
    assert not [r for r in service_records if r.getMessage().startswith("rotate: new_key_id=")]


async def test_a_key_file_that_cannot_be_written_is_the_write_text_and_leaves_keys_json_and_the_current_key_alone(
    tmp_path: Path, store: KeyStore, current: _Current, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The key file's directory is a regular file, so the real write step raises the real ``KeyFileWriteError``.
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("")
    monkeypatch.setenv("ARCHON_SEARCH_KEY_FILE", str(blocker / ".search.env"))
    old_id = await _seeded_default(store, current)
    seeded_token = current.token
    watch = KeysFileWatch(tmp_path / "keys.json")

    with pytest.raises(ServiceError) as caught:
        await _service(store, current).rotate(KeysRotateCommand(), ADMIN)

    assert caught.value.kind is ServiceErrorKind.KEY_OPERATION_FAILED
    assert caught.value.detail == ROTATE_WRITE_FAILED_DETAIL
    assert isinstance(caught.value.__cause__, KeyFileWriteError)
    assert current.reads == 1, "the failure came from the write step, after the current key was read"
    assert not watch.rewritten
    assert current.token == seeded_token
    assert {record.id: record.status for record in await store.load()}[old_id] == "active"


async def test_a_keys_json_update_that_fails_after_the_key_file_landed_is_the_incomplete_text_and_publishes_nothing(
    tmp_path: Path, store: KeyStore, current: _Current, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_id = await _seeded_default(store, current)
    seeded_token = current.token
    watch = KeysFileWatch(tmp_path / "keys.json")

    async def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError(SENTINEL)

    monkeypatch.setattr(store, "record_rotation", fail)

    with pytest.raises(ServiceError) as caught:
        await _service(store, current).rotate(KeysRotateCommand(), ADMIN)

    assert caught.value.kind is ServiceErrorKind.KEY_OPERATION_FAILED
    assert caught.value.detail == ROTATE_KEYS_JSON_FAILED_DETAIL
    assert SENTINEL not in caught.value.detail
    assert isinstance(caught.value.__cause__, RotationIncompleteError)
    # The half-done state the text warns about: the key file holds a new key, keys.json and the published key do not.
    assert (tmp_path / ".search.env").read_text().startswith(f"{ENV_VAR}=")
    assert not watch.rewritten
    assert current.token == seeded_token
    assert {record.id: record.status for record in await store.load()}[old_id] == "active"


async def test_an_unusable_key_file_setting_is_the_key_file_write_text_and_writes_nothing(
    tmp_path: Path, store: KeyStore, current: _Current, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARCHON_SEARCH_KEY_FILE", "relative/.search.env")
    watch = KeysFileWatch(tmp_path / "keys.json")

    with pytest.raises(ServiceError) as caught:
        await _service(store, current).rotate(KeysRotateCommand(), ADMIN)

    assert caught.value.kind is ServiceErrorKind.KEY_OPERATION_FAILED
    assert caught.value.detail == ROTATE_WRITE_FAILED_DETAIL
    assert "relative" not in caught.value.detail
    assert _nothing_written(tmp_path, watch)
    assert not Path("relative/.search.env").exists()
    assert current.reads == 0


async def test_an_unreadable_keys_json_and_a_blank_current_key_answer_their_fixed_texts_on_the_real_use_case(
    tmp_path: Path, store: KeyStore, current: _Current
) -> None:
    (tmp_path / "keys.json").write_text(f"{{not json {SENTINEL}")
    watch = KeysFileWatch(tmp_path / "keys.json")

    with pytest.raises(ServiceError) as unreadable:
        await _service(store, current).rotate(KeysRotateCommand(), ADMIN)
    assert _nothing_written(tmp_path, watch)
    (tmp_path / "keys.json").unlink()
    current.token = "   "
    with pytest.raises(ServiceError) as blank:
        await _service(store, current).rotate(KeysRotateCommand(), ADMIN)

    assert unreadable.value.kind is ServiceErrorKind.KEY_STORE_UNREADABLE
    assert unreadable.value.detail == KEY_STORE_UNREADABLE_DETAIL
    assert blank.value.kind is ServiceErrorKind.KEY_OPERATION_FAILED
    assert blank.value.detail == BLANK_CURRENT_KEY_DETAIL
    assert not (tmp_path / ".search.env").exists()
    assert not (tmp_path / "keys.json").exists()


class _CountingLock(asyncio.Lock):
    """An ``asyncio.Lock`` that counts how often it is taken."""

    def __init__(self) -> None:
        super().__init__()
        self.acquisitions = 0

    async def acquire(self) -> bool:
        self.acquisitions += 1
        return await super().acquire()


async def test_one_rotation_takes_the_rotation_lock_once_and_logs_one_audit_line_without_a_token(
    tmp_path: Path, store: KeyStore, current: _Current, caplog: pytest.LogCaptureFixture
) -> None:
    lock = _CountingLock()
    store.rotation_lock = lock
    old_id = await _seeded_default(store, current)
    seeded_token = current.token

    with caplog.at_level(logging.DEBUG, logger=SERVICE_LOGGER):
        outcome = await _service(store, current).rotate(KeysRotateCommand(grace_seconds=ARGUMENT_GRACE_SECONDS), ADMIN)

    assert lock.acquisitions == 1
    assert not lock.locked()
    audit = [r for r in caplog.records if r.name == SERVICE_LOGGER and r.getMessage().startswith("rotate:")]
    assert len(audit) == 1
    assert audit[0].getMessage() == (
        f"rotate: new_key_id={outcome.new_key_id} old_key_id={old_id} grace_seconds={ARGUMENT_GRACE_SECONDS}"
    )
    for secret in (outcome.token, seeded_token, hash_token(outcome.token), hash_token(seeded_token)):
        assert secret not in caplog.text
    assert (tmp_path / ".search.env").read_text() == f"{ENV_VAR}={outcome.token}\n"
    assert current.token == outcome.token


def _log_text(record: logging.LogRecord) -> list[str]:
    """The message, the template and every argument of *record* as strings (the traceback is not covered, S47)."""
    args = record.args if isinstance(record.args, tuple) else tuple((record.args or {}).values())
    return [record.getMessage(), str(record.msg), *(str(arg) for arg in args)]


async def test_no_log_message_or_argument_of_any_service_operation_holds_a_raw_token_or_a_hash(
    tmp_path: Path,
    store: KeyStore,
    current: _Current,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    service = _service(store, current)
    old_id = await _seeded_default(store, current)
    secrets: set[str] = {ORIGINAL_TOKEN, current.token}
    clean_failure = RuntimeError("the store is unhappy")

    async def fail(*_args: object, **_kwargs: object) -> None:
        raise clean_failure

    with caplog.at_level(logging.DEBUG, logger=SERVICE_LOGGER):
        # Success paths of all four operations.
        created = await service.create(KeysCreateCommand(namespace="alice", label="ci"), ADMIN)
        await service.list(KeysListCommand(status="all"), ADMIN)
        assert created.key.id is not None
        await service.revoke(KeysRevokeCommand(key_id=created.key.id), ADMIN)
        rotated = await service.rotate(KeysRotateCommand(grace_seconds=ARGUMENT_GRACE_SECONDS), ADMIN)
        assert rotated.old_key_id == old_id
        secrets |= {created.token, rotated.token}
        # Injected exceptions whose text holds neither a token nor a hash.
        with monkeypatch.context() as patch:
            patch.setattr(store, "create", fail)
            patch.setattr(store, "revoke", fail)
            patch.setattr("archon_search.services.keys_service.rotate_and_persist_default_key", fail)
            for operation in (
                lambda: service.create(KeysCreateCommand(namespace="alice"), ADMIN),
                lambda: service.revoke(KeysRevokeCommand(key_id=created.key.id), ADMIN),
                lambda: service.rotate(KeysRotateCommand(), ADMIN),
            ):
                with pytest.raises(ServiceError):
                    await operation()
    secrets |= {record.token_hash for record in await store.load()}
    secrets |= {hash_token(secret) for secret in secrets}

    records = [r for r in caplog.records if r.name == SERVICE_LOGGER]
    # Presence anchors: the rotation audit line and the three failure lines were logged.
    assert any(r.getMessage().startswith("rotate: new_key_id=") for r in records)
    assert sum(1 for r in records if r.exc_info is not None) == len(("create", "revoke", "rotate"))
    leaked = [text for r in records for text in _log_text(r) for secret in secrets if secret in text]
    assert leaked == []
