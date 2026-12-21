"""Tests for the keys revoke command and its normaliser (C1)."""
from __future__ import annotations

import dataclasses

import pytest

from archon_search.services.keys_command import (
    KeysRevokeCommand,
    KeysRevokeOutcome,
    normalize_keys_revoke_command,
)


def test_command_and_outcome_are_frozen_and_slotted() -> None:
    command = KeysRevokeCommand(key_id="abc")
    outcome = KeysRevokeOutcome(id="abc")
    with pytest.raises(dataclasses.FrozenInstanceError):
        command.key_id = "other"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        outcome.id = "other"  # type: ignore[misc]
    assert not hasattr(command, "__dict__")
    assert not hasattr(outcome, "__dict__")


@pytest.mark.parametrize("key_id", ["", "null", "../collections/x", "a b"])
def test_normaliser_returns_the_id_unchanged_never_a_validation_error(key_id: str) -> None:
    command = KeysRevokeCommand(key_id=key_id)
    assert normalize_keys_revoke_command(command) is command
