"""Tests for the keys commands, outcomes and normalisers (C1, C2)."""
from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, tzinfo

import pytest

from archon_search.services.keys_command import (
    INVALID_EXPIRES_AT_DETAIL,
    INVALID_NAMESPACE_DETAIL,
    INVALID_STATUS_DETAIL,
    KeysCreateCommand,
    KeysListCommand,
    KeysListOutcome,
    KeysRevokeCommand,
    KeysRevokeOutcome,
    normalize_keys_create_command,
    normalize_keys_list_command,
    normalize_keys_revoke_command,
    parse_key_expires_at,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind


class _NoOffset(tzinfo):
    """A tzinfo that carries no UTC offset: the value is attached to a zone yet still naive (``utcoffset()`` is None)."""

    def utcoffset(self, dt: datetime | None) -> None:
        return None

    def dst(self, dt: datetime | None) -> None:
        return None

    def tzname(self, dt: datetime | None) -> str:
        return "none"


@pytest.mark.parametrize("namespace", [None, 7, b"alice", ["alice"]], ids=["none", "int", "bytes", "list"])
def test_a_non_string_namespace_is_the_fixed_validation_error(namespace: object) -> None:
    with pytest.raises(ServiceError) as caught:
        normalize_keys_create_command(KeysCreateCommand(namespace=namespace))  # type: ignore[arg-type]

    assert caught.value.kind is ServiceErrorKind.VALIDATION
    assert caught.value.detail == INVALID_NAMESPACE_DETAIL
    assert caught.value.__cause__ is None


@pytest.mark.parametrize(
    "value",
    [datetime(2999, 1, 1), datetime(2999, 1, 1, tzinfo=_NoOffset()), "2999-01-01T00:00:00", 7],
    ids=["naive", "tzinfo-without-offset", "naive-string", "int"],
)
def test_a_value_without_a_utc_offset_is_rejected_with_the_fixed_text(value: object) -> None:
    with pytest.raises(ServiceError) as caught:
        parse_key_expires_at(value)  # type: ignore[arg-type]

    assert caught.value.kind is ServiceErrorKind.VALIDATION
    assert caught.value.detail == INVALID_EXPIRES_AT_DETAIL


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


_CREATE_COMMAND = KeysCreateCommand(namespace="alice", label="l", expires_at="2999-01-01T00:00:00Z", admin=True)


def test_commands_are_frozen_and_the_validators_never_echo_input() -> None:
    create = _CREATE_COMMAND
    listing = KeysListCommand(status="all", namespace="alice")
    outcome = KeysListOutcome(keys=(), hidden_revoked_count=0)
    with pytest.raises(dataclasses.FrozenInstanceError):
        create.namespace = "other"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        listing.status = "active"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        outcome.hidden_revoked_count = 1  # type: ignore[misc]
    assert not hasattr(create, "__dict__")
    assert not hasattr(listing, "__dict__")

    # Presence anchor: valid input normalises, with the ISO string parsed to an aware datetime.
    valid = normalize_keys_create_command(create)
    assert valid.expires_at == datetime(2999, 1, 1, tzinfo=UTC)
    assert normalize_keys_list_command(listing) is listing

    hostile = "SENTINEL-echo-9f3a"
    cases = (
        (
            lambda: normalize_keys_create_command(KeysCreateCommand(namespace=hostile + " bad!")),
            INVALID_NAMESPACE_DETAIL,
        ),
        (
            lambda: normalize_keys_create_command(KeysCreateCommand(namespace="alice", expires_at=hostile)),
            INVALID_EXPIRES_AT_DETAIL,
        ),
        (lambda: normalize_keys_list_command(KeysListCommand(status=hostile)), INVALID_STATUS_DETAIL),
    )
    for call, expected in cases:
        with pytest.raises(ServiceError) as caught:
            call()
        assert caught.value.kind is ServiceErrorKind.VALIDATION
        assert caught.value.detail == expected
        assert hostile not in caught.value.detail
        assert hostile not in repr(caught.value)
        assert caught.value.__cause__ is None
