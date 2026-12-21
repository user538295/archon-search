"""A revoke of the current default key's record racing a rotation, forced into both orders by event hooks (S21).

The hooks sit in the service's ``read_current_token`` (called by the rotation inside ``rotation_lock``) and
``peek_current_token`` (called by the revoke guard inside the same lock), so the operation that holds the lock is stopped
at a known point and the other one must wait for it.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from archon_search.key_manager import ENV_VAR, KeyStore, hash_token
from archon_search.services.authz import AuthIdentity
from archon_search.services.keys_command import (
    KeysRevokeCommand,
    KeysRevokeOutcome,
    KeysRotateCommand,
    KeysRotateOutcome,
)
from archon_search.services.keys_service import (
    DEFAULT_KEY_REVOKE_REFUSED_DETAIL,
    KeysService,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind

pytestmark = pytest.mark.integration

ADMIN = AuthIdentity(namespace="default", admin=True)
ORIGINAL_TOKEN = "original-default-token"
DEFAULT_TOKEN = "rotated-default-token"
GRACE_SECONDS = 600
WAITER_PATIENCE_SECONDS = 0.2


class _Hooked:
    """The current default key with the two reads the service takes, each able to stop its caller at a known point."""

    def __init__(self, token: str) -> None:
        self.token = token
        self.read_calls = 0
        self.peek_calls = 0
        self.hold_read: asyncio.Event | None = None
        self.hold_peek: asyncio.Event | None = None
        self.read_reached = asyncio.Event()
        self.peek_reached = asyncio.Event()

    async def read(self) -> str:
        self.read_calls += 1
        self.read_reached.set()
        if self.hold_read is not None:
            await self.hold_read.wait()
        return self.token

    async def peek(self) -> str | None:
        self.peek_calls += 1
        self.peek_reached.set()
        if self.hold_peek is not None:
            await self.hold_peek.wait()
        return self.token

    def publish(self, token: str) -> None:
        self.token = token


@pytest.fixture
async def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[KeyStore, _Hooked, KeysService, str]:
    """A store whose default key was rotated once, so the current default key has a record; the record's id is last."""
    monkeypatch.delenv(ENV_VAR, raising=False)
    monkeypatch.setenv("ARCHON_SEARCH_KEY_FILE", str(tmp_path / ".search.env"))
    store = KeyStore(tmp_path / "keys.json")
    seeded = await store.record_rotation(ORIGINAL_TOKEN, 0, DEFAULT_TOKEN)
    hooked = _Hooked(DEFAULT_TOKEN)
    service = KeysService(store, GRACE_SECONDS, hooked.read, hooked.peek, hooked.publish)
    return store, hooked, service, seeded.new_key_id


async def _statuses(store: KeyStore) -> dict[str | None, str]:
    return {record.id: record.status for record in await store.load()}


async def _store_accepts(store: KeyStore, token: str) -> bool:
    """Whether the store authenticates *token*: an active, unexpired record holds its hash (the check the auth middleware makes)."""
    return any(record.token_hash == hash_token(token) for record in await store.active_keys())


async def _assert_current_default_key_works(store: KeyStore, hooked: _Hooked, new_key_id: str) -> None:
    """The final current default key has an active record of its own and the store accepts its token."""
    assert (await _statuses(store))[new_key_id] == "active"
    assert await _store_accepts(store, hooked.token)


async def _still_waiting(task: asyncio.Task[object]) -> bool:
    done, _ = await asyncio.wait({task}, timeout=WAITER_PATIENCE_SECONDS)
    return not done


async def test_revoke_of_the_default_record_racing_a_rotation_in_both_orders(
    world: tuple[KeyStore, _Hooked, KeysService, str],
) -> None:
    store, hooked, service, default_id = world
    revoke_command = KeysRevokeCommand(key_id=default_id)

    # Order 1: the rotation is held inside its lock; the revoke starts and must wait for it.
    hooked.hold_read = asyncio.Event()
    rotation: asyncio.Task[KeysRotateOutcome] = asyncio.create_task(service.rotate(KeysRotateCommand(), ADMIN))
    await asyncio.wait_for(hooked.read_reached.wait(), timeout=5)
    assert store.rotation_lock.locked()
    revoke: asyncio.Task[KeysRevokeOutcome] = asyncio.create_task(service.revoke(revoke_command, ADMIN))
    assert await _still_waiting(revoke)
    assert hooked.peek_calls == 0, "the revoke guard must not read the default key while a rotation holds the lock"
    hooked.hold_read.set()
    rotated = await asyncio.wait_for(rotation, timeout=5)
    revoked = await asyncio.wait_for(revoke, timeout=5)
    # The revoke saw the rotation's result: the old record is no longer the default, so it is revocable; the new one stays.
    assert hooked.peek_calls == 1
    assert revoked.id == default_id
    assert hooked.token == rotated.token
    assert await _statuses(store) == {default_id: "revoked", rotated.new_key_id: "active"}
    await _assert_current_default_key_works(store, hooked, rotated.new_key_id)
    assert not await _store_accepts(store, DEFAULT_TOKEN), "the revoked old default key no longer authenticates"

    # Order 2: the revoke is held inside its lock (at its guard read); the rotation starts and must wait for it.
    hooked.hold_read = None
    hooked.read_calls = 0
    hooked.peek_calls = 0
    hooked.peek_reached.clear()
    hooked.hold_peek = asyncio.Event()
    guarded_id = rotated.new_key_id
    revoke_default = asyncio.create_task(service.revoke(KeysRevokeCommand(key_id=guarded_id), ADMIN))
    await asyncio.wait_for(hooked.peek_reached.wait(), timeout=5)
    assert store.rotation_lock.locked()
    second_rotation: asyncio.Task[KeysRotateOutcome] = asyncio.create_task(service.rotate(KeysRotateCommand(), ADMIN))
    assert await _still_waiting(second_rotation)
    assert hooked.read_calls == 0, "the rotation must not read the default key while a revoke holds the lock"
    hooked.hold_peek.set()
    with pytest.raises(ServiceError) as refused:
        await asyncio.wait_for(revoke_default, timeout=5)
    second = await asyncio.wait_for(second_rotation, timeout=5)
    # The revoke ran first and was refused (the record was the default key); the rotation then retired that record.
    assert refused.value.kind is ServiceErrorKind.KEY_CONFLICT
    assert refused.value.detail == DEFAULT_KEY_REVOKE_REFUSED_DETAIL
    assert second.old_key_id == guarded_id
    assert hooked.token == second.token
    statuses = await _statuses(store)
    assert statuses[second.new_key_id] == "active"
    assert statuses[guarded_id] == "active", "the graced old default key stays active until its expiry"
    await _assert_current_default_key_works(store, hooked, second.new_key_id)
