"""The default-key revoke guard over a real ``KeyStore`` after a real rotation (S52)."""
from __future__ import annotations

from pathlib import Path

import pytest

from archon_search.key_manager import ENV_VAR, KeyStore, rotate_and_persist_default_key
from archon_search.services.authz import AuthIdentity
from archon_search.services.keys_command import KeysRevokeCommand
from archon_search.services.keys_service import (
    DEFAULT_KEY_REVOKE_REFUSED_DETAIL,
    DEFAULT_KEY_REVOKE_REFUSED_ENV_DETAIL,
    KeysService,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind

pytestmark = pytest.mark.integration

ADMIN = AuthIdentity(namespace="default", admin=True)
ORIGINAL_TOKEN = "original-default-token"


async def test_revoke_of_a_rotated_default_record_is_refused_and_an_env_set_variant_answers_the_second_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    store = KeyStore(tmp_path / "keys.json")
    current = {"token": ORIGINAL_TOKEN}

    async def read_current() -> str:
        return current["token"]

    async def peek_current() -> str | None:
        return current["token"]

    def publish(token: str) -> None:
        current["token"] = token

    outcome = await rotate_and_persist_default_key(
        store,
        key_file=tmp_path / ".search.env",
        read_current_token=read_current,
        grace_seconds=0,
        publish_new_token=publish,
    )
    assert current["token"] == outcome.new_token
    service = KeysService(store, 0, read_current, peek_current, publish)
    command = KeysRevokeCommand(key_id=outcome.new_key_id)
    keys_json_before = (tmp_path / "keys.json").read_bytes()

    with pytest.raises(ServiceError) as unset:
        await service.revoke(command, ADMIN)
    monkeypatch.setenv(ENV_VAR, outcome.new_token)
    with pytest.raises(ServiceError) as env_set:
        await service.revoke(command, ADMIN)

    assert unset.value.kind is ServiceErrorKind.KEY_CONFLICT
    assert unset.value.detail == DEFAULT_KEY_REVOKE_REFUSED_DETAIL
    assert env_set.value.kind is ServiceErrorKind.KEY_CONFLICT
    assert env_set.value.detail == DEFAULT_KEY_REVOKE_REFUSED_ENV_DETAIL
    assert (tmp_path / "keys.json").read_bytes() == keys_json_before
    assert [r.status for r in await store.load() if r.id == outcome.new_key_id] == ["active"]
