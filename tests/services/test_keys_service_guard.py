"""``KeysService.revoke`` default-key guard (C3) over a real ``KeyStore`` in ``tmp_path`` (unit)."""
from __future__ import annotations

from pathlib import Path

import pytest

from archon_search.key_manager import ENV_VAR, KEY_STORE_UNREADABLE_DETAIL, KeyStore
from archon_search.services.authz import AuthIdentity
from archon_search.services.keys_command import KeysRevokeCommand
from archon_search.services.keys_service import (
    DEFAULT_KEY_REVOKE_REFUSED_DETAIL,
    DEFAULT_KEY_REVOKE_REFUSED_ENV_DETAIL,
    KeysService,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from tests._keys_file_watch import KeysFileWatch

ADMIN = AuthIdentity(namespace="default", admin=True)
ALICE = AuthIdentity(namespace="alice", admin=False)
OLD_TOKEN = "old-default-token"
NEW_TOKEN = "new-default-token"
GRACE_SECONDS = 60


class _Peek:
    """A ``peek_current_token`` stand-in that records its calls and whether the rotation lock was held."""

    def __init__(self, store: KeyStore, token: str | None) -> None:
        self._store = store
        self.token = token
        self.calls = 0
        self.lock_held: list[bool] = []

    async def __call__(self) -> str | None:
        self.calls += 1
        self.lock_held.append(self._store.rotation_lock.locked())
        return self.token


class _ForbiddenRead:
    """A ``read_current_token`` stand-in the revoke guard must never call: it raises when called."""

    async def __call__(self) -> str:
        raise AssertionError("the revoke guard must read the current token through peek_current_token only")


def _publish(token: str) -> None:
    del token


@pytest.fixture(autouse=True)
def _env_key_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)


@pytest.fixture
def store(tmp_path: Path) -> KeyStore:
    return KeyStore(tmp_path / "keys.json")


@pytest.fixture
def read_current() -> _ForbiddenRead:
    return _ForbiddenRead()


def _service(store: KeyStore, peek: _Peek, read_current: _ForbiddenRead) -> KeysService:
    return KeysService(store, 0, read_current, peek, _publish)


async def _rotated_default(store: KeyStore, grace_seconds: int = 0) -> tuple[str, str | None]:
    """Rotate OLD_TOKEN to NEW_TOKEN in *store*; return the new record's id and the old record's id (``None`` without one)."""
    outcome = await store.record_rotation(OLD_TOKEN, grace_seconds, NEW_TOKEN)
    old = outcome.old_record
    return outcome.new_key_id, old.id if old is not None else None


async def _revoke(service: KeysService, key_id: str, caller: AuthIdentity = ADMIN) -> None:
    await service.revoke(KeysRevokeCommand(key_id=key_id), caller)


async def _refusal(service: KeysService, key_id: str, caller: AuthIdentity = ADMIN) -> ServiceError:
    with pytest.raises(ServiceError) as caught:
        await _revoke(service, key_id, caller)
    return caught.value


async def test_guard_refuses_the_current_default_records_revoke_and_writes_nothing(
    store: KeyStore, read_current: _ForbiddenRead, keys_file_watch: KeysFileWatch
) -> None:
    new_id, _ = await _rotated_default(store)
    keys_file_watch.reset()
    peek = _Peek(store, NEW_TOKEN)

    error = await _refusal(_service(store, peek, read_current), new_id)

    assert error.kind is ServiceErrorKind.KEY_CONFLICT
    assert error.detail == DEFAULT_KEY_REVOKE_REFUSED_DETAIL
    assert "key rotate" in error.detail
    assert not keys_file_watch.rewritten
    assert [r.status for r in await store.load() if r.id == new_id] == ["active"]


async def test_guard_with_the_env_variable_set_answers_the_second_text(
    store: KeyStore, read_current: _ForbiddenRead, monkeypatch: pytest.MonkeyPatch, keys_file_watch: KeysFileWatch
) -> None:
    new_id, _ = await _rotated_default(store)
    keys_file_watch.reset()
    monkeypatch.setenv(ENV_VAR, NEW_TOKEN)

    error = await _refusal(_service(store, _Peek(store, NEW_TOKEN), read_current), new_id)

    assert error.kind is ServiceErrorKind.KEY_CONFLICT
    assert error.detail == DEFAULT_KEY_REVOKE_REFUSED_ENV_DETAIL
    assert "unset that variable and restart" in error.detail
    assert not keys_file_watch.rewritten


@pytest.mark.parametrize(
    ("target", "caller", "current_token", "writes"),
    [
        ("old_in_grace", ADMIN, NEW_TOKEN, True),
        ("ordinary", ALICE, NEW_TOKEN, True),
        ("already_revoked", ADMIN, NEW_TOKEN, False),
        ("new_default", ADMIN, "token-no-record-holds", True),
    ],
    ids=[
        "old-default-key-in-grace",
        "ordinary-key",
        "already-revoked-key-no-write",
        "current-token-held-by-no-record",
    ],
)
async def test_guard_leaves_old_in_grace_revoked_and_record_less_keys_alone(
    store: KeyStore,
    read_current: _ForbiddenRead,
    keys_file_watch: KeysFileWatch,
    target: str,
    caller: AuthIdentity,
    current_token: str,
    writes: bool,
) -> None:
    new_id, old_id = await _rotated_default(store, GRACE_SECONDS)
    assert old_id is not None
    ordinary = await store.create("alice", None, None)
    revoked = await store.create("alice", None, None)
    await store.revoke(revoked.id)
    ids = {"old_in_grace": old_id, "ordinary": ordinary.id, "already_revoked": revoked.id, "new_default": new_id}
    keys_file_watch.reset()

    await _revoke(_service(store, _Peek(store, current_token), read_current), ids[target], caller)

    assert keys_file_watch.rewritten is writes
    assert {r.id: r.status for r in await store.load()}[ids[target]] == "revoked"


async def test_a_revoked_record_holding_the_current_token_is_not_guarded(
    store: KeyStore, read_current: _ForbiddenRead, keys_file_watch: KeysFileWatch
) -> None:
    created = await store.create("alice", None, None)
    await store.revoke(created.id)
    keys_file_watch.reset()

    await _revoke(_service(store, _Peek(store, created.token), read_current), created.id)

    assert not keys_file_watch.rewritten


async def test_peek_none_skips_the_guard_and_the_revoke_goes_on(
    store: KeyStore, read_current: _ForbiddenRead
) -> None:
    new_id, _ = await _rotated_default(store)
    peek = _Peek(store, None)

    await _revoke(_service(store, peek, read_current), new_id)

    assert peek.calls == 1
    assert [r.status for r in await store.load() if r.id == new_id] == ["revoked"]


async def test_guard_reads_through_peek_current_token_never_the_rotation_reader(
    store: KeyStore, read_current: _ForbiddenRead
) -> None:
    new_id, _ = await _rotated_default(store)
    ordinary = await store.create("alice", None, None)
    peek = _Peek(store, NEW_TOKEN)
    service = _service(store, peek, read_current)

    await _refusal(service, new_id)
    await _revoke(service, ordinary.id)  # a read through ``read_current`` would raise and fail this revoke

    assert peek.calls == 2
    assert peek.lock_held == [True, True]  # the check runs inside the rotation lock


async def test_a_transient_read_failure_before_the_revoke_never_lets_the_default_key_be_revoked(
    store: KeyStore,
    read_current: _ForbiddenRead,
    tmp_path: Path,
    keys_file_watch: KeysFileWatch,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The guard's single read of ``keys.json`` fails and every later one succeeds: a guard that read leniently would see
    # an empty store, let the admin's revoke through, and the revoke's own strict read would then revoke the default key.
    new_id, _ = await _rotated_default(store)
    keys_file = tmp_path / "keys.json"
    keys_file_watch.reset()
    real_read_bytes = Path.read_bytes
    failures = []

    def _read_bytes_failing_once(self: Path) -> bytes:
        if self == keys_file and not failures:
            failures.append(self)
            raise OSError("transient read failure")
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", _read_bytes_failing_once)

    error = await _refusal(_service(store, _Peek(store, NEW_TOKEN), read_current), new_id)

    assert failures
    assert error.kind is ServiceErrorKind.KEY_STORE_UNREADABLE
    assert error.detail == KEY_STORE_UNREADABLE_DETAIL
    assert not keys_file_watch.rewritten
    assert [r.status for r in await store.load() if r.id == new_id] == ["active"]


async def test_the_guard_looks_the_record_up_in_one_read_of_keys_json(
    store: KeyStore,
    read_current: _ForbiddenRead,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Two reads (verify, then load) leave a window where only the first can fail; one strict read leaves none.
    new_id, _ = await _rotated_default(store)
    keys_file = tmp_path / "keys.json"
    real_read_bytes = Path.read_bytes
    reads: list[Path] = []

    def _counting_read_bytes(self: Path) -> bytes:
        if self == keys_file:
            reads.append(self)
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", _counting_read_bytes)

    await _refusal(_service(store, _Peek(store, NEW_TOKEN), read_current), new_id)

    assert len(reads) == 1
