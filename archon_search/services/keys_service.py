"""``KeysService``: the one implementation of key management that every interface shares (C1).

REST and MCP build a command, call the matching method with the resolved caller and render the outcome.  The service
holds the one :class:`KeyStore`, the default rotation grace and three callables (the two the rotation use case takes,
and a read-only peek at the current default token for the revoke guard, C4) so it stays free of framework state.
It records no telemetry and logs no token; every failure is a :class:`ServiceError` whose text is fixed or built
from typed data, never from an exception (the cause rides on ``__cause__`` and in the log).

Nothing here imports a transport (``fastapi``, ``fastmcp``, ``click``, ``httpx``): ADR 20 rule 1.
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Final

from archon_search.key_manager import KeyStoreUnreadableError
from archon_search.services.authz import AuthIdentity, caller_may_revoke
from archon_search.services.keys_command import (
    KeysRevokeCommand,
    KeysRevokeOutcome,
    normalize_keys_revoke_command,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind

if TYPE_CHECKING:
    from archon_search.key_manager import KeyStore

logger = logging.getLogger(__name__)

#: The id a TOML namespace token carries on the wire in a listing (it has no record id): a revoke of it cannot work.
TOML_KEY_ID: Final[str] = "null"

#: ``404`` text for the literal id ``null``: a TOML token has no record to revoke, the hint names where it lives.
TOML_KEY_HINT_DETAIL: Final[str] = (
    "This key is managed via archon-search.toml [namespaces] — "
    "remove it from the config file and restart the server."
)

#: Wire-safe text for an unexpected revoke failure: a store error can name the ``keys.json`` path or stored data, so the
#: cause is logged with its traceback and never sent.
REVOKE_KEY_FAILED_DETAIL: Final[str] = "key revocation failed; see the server log for details"


def key_not_found_detail(key_id: object) -> str:
    """The ``404`` text for a key id the caller may not revoke or that does not exist (the caller's own id, as written)."""
    return f"Key not found: {key_id!r}"


class KeysService:
    """Revokes keys for a resolved caller.  One class and one code path; each adapter builds its own instance."""

    def __init__(
        self,
        store: KeyStore,
        default_grace_seconds: int,
        read_current_token: Callable[[], Awaitable[str]],
        peek_current_token: Callable[[], Awaitable[str | None]],
        publish_new_token: Callable[[str], None],
    ) -> None:
        self._store = store
        self._default_grace_seconds = default_grace_seconds
        self._read_current_token = read_current_token
        self._peek_current_token = peek_current_token
        self._publish_new_token = publish_new_token

    async def revoke(self, command: KeysRevokeCommand, caller: AuthIdentity) -> KeysRevokeOutcome:
        """Revoke the key *command* names and return its id; a repeat revoke succeeds without a write.

        The first failing rule wins: the literal id ``null`` (a TOML token) is ``KEY_NOT_FOUND`` with the TOML hint; an
        empty or non-string id is ``KEY_NOT_FOUND`` with the text of an unknown id before the store is read; an
        unreadable ``keys.json`` is ``KEY_STORE_UNREADABLE`` (a non-admin caller's authorization lookup reads the store
        strictly, so it never mistakes an unreadable store for an empty one); an id the caller may not revoke (a
        non-admin caller and a foreign namespace's key or an admin key) is ``KEY_NOT_FOUND`` with the text of an unknown
        id, so a key's existence is not revealed; an id the store does not know is ``KEY_NOT_FOUND`` likewise; any other
        failure is logged with its traceback and raised as ``KEY_OPERATION_FAILED`` (fixed text).
        """
        key_id = normalize_keys_revoke_command(command).key_id
        if key_id == TOML_KEY_ID:
            raise ServiceError(ServiceErrorKind.KEY_NOT_FOUND, TOML_KEY_HINT_DETAIL)
        if not isinstance(key_id, str) or not key_id:
            raise ServiceError(ServiceErrorKind.KEY_NOT_FOUND, key_not_found_detail(key_id))
        try:
            if not caller.admin:
                # ``caller_may_revoke`` reads through the lenient ``list_keys`` (unreadable = empty); fail closed first.
                await self._store.verify_readable()
            if not await caller_may_revoke(self._store, caller, key_id):
                raise ServiceError(ServiceErrorKind.KEY_NOT_FOUND, key_not_found_detail(key_id))
            try:
                await self._store.revoke(key_id)
            except KeyError as exc:
                raise ServiceError(ServiceErrorKind.KEY_NOT_FOUND, key_not_found_detail(key_id)) from exc
        except ServiceError:
            raise
        except KeyStoreUnreadableError as exc:
            raise ServiceError(ServiceErrorKind.KEY_STORE_UNREADABLE) from exc
        except Exception as exc:
            logger.exception("Failed to revoke key %r", key_id)
            raise ServiceError(ServiceErrorKind.KEY_OPERATION_FAILED, REVOKE_KEY_FAILED_DETAIL) from exc
        return KeysRevokeOutcome(id=key_id)
