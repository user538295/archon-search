"""Keys commands, outcomes and normalisers (C1, C2).

Every interface (REST, MCP) hands the keys service the same transport-free commands and renders the same domain
outcomes.  A revoke key id is taken as the caller wrote it: an empty, unknown or non-string id is the service's
not-found answer (indistinguishable from a key the caller may not touch), never a validation error.

The create and list rules each fail with one fixed ``ServiceError(VALIDATION)`` text that never echoes the rejected
input (C2).  The service calls them in the order of C1: for a create the normaliser runs after authorization (an
unauthorised caller never learns whether a namespace is valid), for a list the status rule runs before it.

Nothing here imports a transport (``fastapi``, ``fastmcp``, ``click``): a failure is a :class:`ServiceError`.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal

from archon_search.constants import MAX_ROTATE_GRACE_SECONDS, _validate_namespace
from archon_search.services.service_error import ServiceError, ServiceErrorKind

#: The ``status`` values a key listing accepts; the first is the default.
KEY_LIST_STATUSES: Final[tuple[str, ...]] = ("active", "revoked", "all")

INVALID_STATUS_DETAIL: Final[str] = "status must be 'active', 'revoked', or 'all'"
INVALID_EXPIRES_AT_DETAIL: Final[str] = "expires_at must be a timezone-aware ISO 8601 datetime"
#: The fixed text for a rotation ``grace_seconds`` argument outside ``[0, MAX_ROTATE_GRACE_SECONDS]``; it never quotes the value.
INVALID_GRACE_DETAIL: Final[str] = f"grace_seconds must be between 0 and {MAX_ROTATE_GRACE_SECONDS}"
INVALID_NAMESPACE_DETAIL: Final[str] = (
    "namespace must start with a letter or digit, use only letters, digits, '_' and '-', "
    "be at most 64 characters, not end with '_', not contain '__' and not be 'deny-all'"
)


@dataclass(frozen=True, slots=True)
class KeysCreateCommand:
    """What an adapter asks of ``KeysService.create``.

    ``expires_at`` is the aware datetime REST already validated, or the ISO 8601 string MCP passes raw (the service
    parses it after authorization); ``None`` means the key never expires.
    """

    namespace: str
    label: str | None = None
    expires_at: datetime | str | None = None
    admin: bool = False


@dataclass(frozen=True, slots=True)
class ValidKeysCreateCommand:
    """A create command that passed the namespace and ``expires_at`` rules: ``expires_at`` is an aware datetime or ``None``."""

    namespace: str
    label: str | None
    expires_at: datetime | None
    admin: bool


@dataclass(frozen=True, slots=True)
class KeysListCommand:
    """What an adapter asks of ``KeysService.list``: ``status`` and an optional namespace filter."""

    status: str = KEY_LIST_STATUSES[0]
    namespace: str | None = None


@dataclass(frozen=True, slots=True)
class KeysRevokeCommand:
    """What an adapter asks of ``KeysService.revoke``: the key id, unchanged."""

    key_id: str


@dataclass(frozen=True, slots=True)
class KeysRotateCommand:
    """What an adapter asks of ``KeysService.rotate``: the grace argument, or ``None`` for the configured default."""

    grace_seconds: int | None = None


@dataclass(frozen=True, slots=True)
class KeyView:
    """One key as every interface shows it; never the token hash.  ``id`` is ``None`` only for a TOML namespace token."""

    id: str | None
    namespace: str
    label: str | None
    created_at: datetime
    expires_at: datetime | None
    status: Literal["active", "revoked"]
    admin: bool


@dataclass(frozen=True, slots=True)
class KeysCreateOutcome:
    """What a create leaves the adapter with: the new key and its raw token (shown once, never stored)."""

    key: KeyView
    token: str


@dataclass(frozen=True, slots=True)
class KeysListOutcome:
    """What a list leaves the adapter with: the keys and the revoked ones the ``active`` view hid (0 for any other status)."""

    keys: tuple[KeyView, ...]
    hidden_revoked_count: int


@dataclass(frozen=True, slots=True)
class KeysRevokeOutcome:
    """What a revoke leaves the adapter with: the id of the key that is now revoked (a repeat revoke answers the same)."""

    id: str


@dataclass(frozen=True, slots=True)
class KeysRotateOutcome:
    """What a rotation leaves the adapter with: the new default key, its raw token (shown once, never stored) and the old record.

    The ``old_key_*`` fields are ``None`` when no active record matched the old key and the grace period was ``0``.
    """

    new_key_id: str
    token: str
    old_key_id: str | None
    old_key_expires_at: datetime | None
    old_key_status: Literal["active", "revoked"] | None


def check_key_namespace(namespace: str) -> None:
    """Raise ``ServiceError(VALIDATION)`` with the fixed text when *namespace* breaks a namespace rule (the name is not echoed)."""
    if not isinstance(namespace, str):
        raise ServiceError(ServiceErrorKind.VALIDATION, INVALID_NAMESPACE_DETAIL)
    try:
        _validate_namespace(namespace)
    except ValueError:
        raise ServiceError(ServiceErrorKind.VALIDATION, INVALID_NAMESPACE_DETAIL) from None


def parse_key_expires_at(value: datetime | str | None) -> datetime | None:
    """Return *value* as an aware datetime (``None`` stays ``None``), or raise ``ServiceError(VALIDATION)`` with the fixed text.

    One text covers an unparsable string, a naive value (no UTC offset) and any other type; a past value is accepted.
    """
    if value is None:
        return None
    parsed: object = value
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            raise ServiceError(ServiceErrorKind.VALIDATION, INVALID_EXPIRES_AT_DETAIL) from None
    if not isinstance(parsed, datetime) or parsed.utcoffset() is None:
        raise ServiceError(ServiceErrorKind.VALIDATION, INVALID_EXPIRES_AT_DETAIL)
    return parsed


def check_keys_status(status: str) -> None:
    """Raise ``ServiceError(VALIDATION)`` with the fixed text unless *status* is ``active``, ``revoked`` or ``all``."""
    if status not in KEY_LIST_STATUSES:
        raise ServiceError(ServiceErrorKind.VALIDATION, INVALID_STATUS_DETAIL)


def check_rotate_grace(grace_seconds: object) -> None:
    """Raise ``ServiceError(VALIDATION)`` with the fixed text unless *grace_seconds* is an integer in ``[0, MAX_ROTATE_GRACE_SECONDS]``.

    A ``bool`` is not an integer here, and the rejected value is never echoed.
    """
    if (
        not isinstance(grace_seconds, int)
        or isinstance(grace_seconds, bool)
        or not 0 <= grace_seconds <= MAX_ROTATE_GRACE_SECONDS
    ):
        raise ServiceError(ServiceErrorKind.VALIDATION, INVALID_GRACE_DETAIL)


def normalize_keys_create_command(command: KeysCreateCommand) -> ValidKeysCreateCommand:
    """Apply the create rules in order, namespace then ``expires_at``, and return the command with a parsed ``expires_at``."""
    check_key_namespace(command.namespace)
    return ValidKeysCreateCommand(
        namespace=command.namespace,
        label=command.label,
        expires_at=parse_key_expires_at(command.expires_at),
        admin=command.admin,
    )


def normalize_keys_list_command(command: KeysListCommand) -> KeysListCommand:
    """Return *command* after the status rule, or raise ``ServiceError(VALIDATION)``."""
    check_keys_status(command.status)
    return command


def normalize_keys_rotate_command(command: KeysRotateCommand) -> KeysRotateCommand:
    """Return *command* after the grace rule (an absent grace is the service's configured default), or raise ``ServiceError(VALIDATION)``."""
    if command.grace_seconds is not None:
        check_rotate_grace(command.grace_seconds)
    return command


def normalize_keys_revoke_command(command: KeysRevokeCommand) -> KeysRevokeCommand:
    """Return *command* unchanged: an empty or unknown id is the service's not-found answer, not a validation error."""
    return command
