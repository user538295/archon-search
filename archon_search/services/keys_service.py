"""``KeysService``: the one implementation of key management that every interface shares (C1).

REST and MCP build a command, call the matching method with the resolved caller and render the outcome.  The service
holds the one :class:`KeyStore`, the default rotation grace and three callables (the two the rotation use case takes,
and a read-only peek at the current default token for the revoke guard, C4) so it stays free of framework state.
It records no telemetry and logs no token; every failure is a :class:`ServiceError` whose text is fixed or built
from typed data, never from an exception (the cause rides on ``__cause__`` and in the log).

Nothing here imports a transport (``fastapi``, ``fastmcp``, ``click``, ``httpx``): ADR 20 rule 1.
"""
from __future__ import annotations

import hmac
import logging
import os
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Final

from archon_search.key_manager import (
    BLANK_CURRENT_KEY_DETAIL,
    ENV_VAR,
    ROTATE_KEYS_JSON_FAILED_DETAIL,
    ROTATE_WRITE_FAILED_DETAIL,
    BlankCurrentKeyError,
    KeyFileWriteError,
    KeyRecord,
    KeyStoreUnreadableError,
    RotationIncompleteError,
    hash_token,
    resolve_rotation_key_file,
    rotate_and_persist_default_key,
)
from archon_search.services.authz import (
    AuthIdentity,
    ForbiddenError,
    authorize_key_create,
    authorize_key_listing_namespace,
    caller_may_revoke,
    can_manage_key,
    require_admin,
)
from archon_search.services.keys_command import (
    KeysCreateCommand,
    KeysCreateOutcome,
    KeysListCommand,
    KeysListOutcome,
    KeysRevokeCommand,
    KeysRevokeOutcome,
    KeysRotateCommand,
    KeysRotateOutcome,
    KeyView,
    normalize_keys_create_command,
    normalize_keys_list_command,
    normalize_keys_revoke_command,
    normalize_keys_rotate_command,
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

#: Wire-safe text for an unexpected create failure: a store error can name the ``keys.json`` path or stored data, so the
#: cause is logged with its traceback and never sent.
CREATE_KEY_FAILED_DETAIL: Final[str] = "key creation failed; see the server log for details"

#: Wire-safe text for an unexpected revoke failure: a store error can name the ``keys.json`` path or stored data, so the
#: cause is logged with its traceback and never sent.
REVOKE_KEY_FAILED_DETAIL: Final[str] = "key revocation failed; see the server log for details"

#: Wire-safe text for an unexpected rotation failure: a store or file error can name the key-file path or stored data,
#: so the cause is logged with its traceback and never sent.
ROTATE_KEY_FAILED_DETAIL: Final[str] = "key rotation failed; see the server log for details"

#: ``409`` text for a rotation while ``ARCHON_SEARCH_API_KEY`` is set: the variable overrides ``.search.env`` in the
#: running process, so a rotation would change nothing the operator can see.
ENV_KEY_ROTATE_CONFLICT_DETAIL: Final[str] = (
    "Cannot rotate: ARCHON_SEARCH_API_KEY env var is set; "
    "unset it first and restart the server to use managed key rotation."
)

#: ``409`` text for a revoke of the current default key's record: revoking it would lock every interface out (C3).
DEFAULT_KEY_REVOKE_REFUSED_DETAIL: Final[str] = (
    "the current default key cannot be revoked; run 'key rotate' to replace it"
)

#: The same refusal when ``ARCHON_SEARCH_API_KEY`` is set: ``key rotate`` answers ``409`` while it is, so the first text
#: would be a dead end (C3, Q19).
DEFAULT_KEY_REVOKE_REFUSED_ENV_DETAIL: Final[str] = (
    "the current default key cannot be revoked; it comes from ARCHON_SEARCH_API_KEY: "
    "unset that variable and restart the server, then run 'key rotate' to replace it"
)


def key_not_found_detail(key_id: object) -> str:
    """The ``404`` text for a key id the caller may not revoke or that does not exist (the caller's own id, as written)."""
    return f"Key not found: {key_id!r}"


def _key_view(record: KeyRecord) -> KeyView:
    """The wire-safe view of *record* (no token hash)."""
    return KeyView(
        id=record.id,
        namespace=record.namespace,
        label=record.label,
        created_at=record.created_at,
        expires_at=record.expires_at,
        status=record.status,
        admin=record.admin,
    )


class KeysService:
    """Creates, lists, revokes and rotates keys for a resolved caller.  One class and one code path; each adapter builds its own instance."""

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

    async def create(self, command: KeysCreateCommand, caller: AuthIdentity) -> KeysCreateOutcome:
        """Issue a key for *command* and return it with its raw token (shown once, never stored).

        The first failing rule wins: authorization (a non-admin caller asking for an admin key, or for another
        namespace's key) is ``KEY_FORBIDDEN`` with the authz text, before the namespace is validated, so an
        unauthorised caller never learns whether a name is valid; an invalid namespace is ``VALIDATION``
        (``INVALID_NAMESPACE_DETAIL``); an unparsable or naive ``expires_at`` is ``VALIDATION``
        (``INVALID_EXPIRES_AT_DETAIL``; a past value is accepted); an unreadable ``keys.json`` is
        ``KEY_STORE_UNREADABLE`` (create fails closed); any other store failure is logged with its traceback and raised
        as ``KEY_OPERATION_FAILED`` (``CREATE_KEY_FAILED_DETAIL``).
        """
        try:
            authorize_key_create(caller, namespace=command.namespace, admin=command.admin)
        except ForbiddenError as exc:
            raise ServiceError(ServiceErrorKind.KEY_FORBIDDEN, exc.detail) from exc
        valid = normalize_keys_create_command(command)
        try:
            created = await self._store.create(
                ns=valid.namespace,
                label=valid.label,
                expires_at=valid.expires_at,
                admin=valid.admin,
            )
        except KeyStoreUnreadableError as exc:
            raise ServiceError(ServiceErrorKind.KEY_STORE_UNREADABLE) from exc
        except Exception as exc:
            logger.exception("Failed to create a key in namespace %r", valid.namespace)
            raise ServiceError(ServiceErrorKind.KEY_OPERATION_FAILED, CREATE_KEY_FAILED_DETAIL) from exc
        # ``created_at`` is the store record's own value, so this answer and a later listing agree.
        stored = KeyRecord(
            id=created.id,
            token_hash=hash_token(created.token),
            namespace=valid.namespace,
            label=valid.label,
            created_at=created.created_at,
            expires_at=valid.expires_at,
            admin=valid.admin,
        )
        return KeysCreateOutcome(key=_key_view(stored), token=created.token)

    async def list(self, command: KeysListCommand, caller: AuthIdentity) -> KeysListOutcome:
        """List the keys *caller* may manage, narrowed by ``command.namespace`` and ``command.status``.

        The first failing rule wins: an unknown status is ``VALIDATION`` (``INVALID_STATUS_DETAIL``); a non-admin caller
        naming another namespace is ``KEY_FORBIDDEN`` (a non-admin caller is otherwise pinned to its own namespace, an
        admin may ask for any or none).  The listing reads leniently (an unreadable ``keys.json`` is an empty list),
        keeps what the caller may manage, applies the namespace scope, then the status filter.  ``hidden_revoked_count``
        is the revoked keys of that scope the ``active`` view hid, and 0 for any other status.
        """
        status = normalize_keys_list_command(command).status
        try:
            namespace = authorize_key_listing_namespace(caller, command.namespace)
        except ForbiddenError as exc:
            raise ServiceError(ServiceErrorKind.KEY_FORBIDDEN, exc.detail) from exc
        scope = [
            record
            for record in await self._store.list_keys()
            if can_manage_key(caller, record) and (namespace is None or record.namespace == namespace)
        ]
        shown = scope if status == "all" else [record for record in scope if record.status == status]
        hidden_revoked_count = sum(1 for record in scope if record.status == "revoked") if status == "active" else 0
        return KeysListOutcome(keys=tuple(_key_view(record) for record in shown), hidden_revoked_count=hidden_revoked_count)

    async def revoke(self, command: KeysRevokeCommand, caller: AuthIdentity) -> KeysRevokeOutcome:
        """Revoke the key *command* names and return its id; a repeat revoke succeeds without a write.

        The first failing rule wins: the literal id ``null`` (a TOML token) is ``KEY_NOT_FOUND`` with the TOML hint; an
        empty or non-string id is ``KEY_NOT_FOUND`` with the text of an unknown id before the store is read; an
        unreadable ``keys.json`` is ``KEY_STORE_UNREADABLE`` (read strictly for every caller: a non-admin caller's
        authorization lookup is verified first and the default-key guard looks the record up in one strict read, so an
        unreadable store is never taken for an empty one); an id the caller may not revoke (a non-admin caller and a
        foreign namespace's key or an admin key) is ``KEY_NOT_FOUND`` with the text of an unknown id, so a key's
        existence is not revealed; the active record of the current default key is ``KEY_CONFLICT`` (``DEFAULT_KEY_REVOKE_REFUSED_DETAIL``, or
        ``DEFAULT_KEY_REVOKE_REFUSED_ENV_DETAIL`` while ``ARCHON_SEARCH_API_KEY`` is set), decided after authorization
        and before the store's own answer for an unknown id; an id the store does not know is ``KEY_NOT_FOUND``
        likewise; any other failure is logged with its traceback and raised as ``KEY_OPERATION_FAILED`` (fixed text).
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
            # Lock order: the rotation lock, then the store's own lock inside ``revoke`` (as the rotation takes them), so
            # a rotation cannot change the current default key between the guard and the write.
            async with self._store.rotation_lock:
                await self._refuse_current_default_key(key_id)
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

    async def rotate(self, command: KeysRotateCommand, caller: AuthIdentity) -> KeysRotateOutcome:
        """Rotate the default key and return the new key with its raw token and the old key's record.

        The first failing rule wins: a non-admin caller is ``KEY_FORBIDDEN`` (``ADMIN_REQUIRED_DETAIL``); while
        ``ARCHON_SEARCH_API_KEY`` is set the answer is ``KEY_CONFLICT`` (``ENV_KEY_ROTATE_CONFLICT_DETAIL``), nothing is
        rotated; a ``grace_seconds`` argument outside ``[0, MAX_ROTATE_GRACE_SECONDS]`` is ``VALIDATION``
        (``INVALID_GRACE_DETAIL``, the value is not echoed).  The grace is the argument, else the configured default.
        The rotation use case then takes ``rotation_lock`` once and runs under it: each of its failures is raised as a
        ``ServiceError`` with the fixed text of its exception (an unreadable ``keys.json`` is ``KEY_STORE_UNREADABLE``;
        the key-file write, the incomplete rotation, the blank current key and any other exception are
        ``KEY_OPERATION_FAILED`` with ``ROTATE_WRITE_FAILED_DETAIL``, ``ROTATE_KEYS_JSON_FAILED_DETAIL``,
        ``BLANK_CURRENT_KEY_DETAIL`` and ``ROTATE_KEY_FAILED_DETAIL``); the use case has logged the first three, an
        unexpected exception is logged here with its traceback.  One audit line carries the ids and the grace, never a token.
        """
        try:
            require_admin(caller)
        except ForbiddenError as exc:
            raise ServiceError(ServiceErrorKind.KEY_FORBIDDEN, exc.detail) from exc
        if os.environ.get(ENV_VAR):
            raise ServiceError(ServiceErrorKind.KEY_CONFLICT, ENV_KEY_ROTATE_CONFLICT_DETAIL)
        requested_grace = normalize_keys_rotate_command(command).grace_seconds
        grace_seconds = self._default_grace_seconds if requested_grace is None else requested_grace
        try:
            result = await rotate_and_persist_default_key(
                self._store,
                key_file=resolve_rotation_key_file(),
                read_current_token=self._read_current_token,
                grace_seconds=grace_seconds,
                publish_new_token=self._publish_new_token,
            )
        except KeyStoreUnreadableError as exc:
            raise ServiceError(ServiceErrorKind.KEY_STORE_UNREADABLE) from exc
        except KeyFileWriteError as exc:
            raise ServiceError(ServiceErrorKind.KEY_OPERATION_FAILED, ROTATE_WRITE_FAILED_DETAIL) from exc
        except RotationIncompleteError as exc:
            raise ServiceError(ServiceErrorKind.KEY_OPERATION_FAILED, ROTATE_KEYS_JSON_FAILED_DETAIL) from exc
        except BlankCurrentKeyError as exc:
            raise ServiceError(ServiceErrorKind.KEY_OPERATION_FAILED, BLANK_CURRENT_KEY_DETAIL) from exc
        except Exception as exc:
            logger.exception("Failed to rotate the default key")
            raise ServiceError(ServiceErrorKind.KEY_OPERATION_FAILED, ROTATE_KEY_FAILED_DETAIL) from exc
        old = result.old_record
        logger.info(
            "rotate: new_key_id=%s old_key_id=%s grace_seconds=%d",
            result.new_key_id,
            old.id if old is not None else None,
            grace_seconds,
        )
        return KeysRotateOutcome(
            new_key_id=result.new_key_id,
            token=result.new_token,
            old_key_id=old.id if old is not None else None,
            old_key_expires_at=old.expires_at if old is not None else None,
            old_key_status=old.status if old is not None else None,
        )

    async def _refuse_current_default_key(self, key_id: str) -> None:
        """Raise ``KEY_CONFLICT`` when *key_id* is the active record of the current default key (call under the rotation lock).

        The current token comes from ``peek_current_token`` only (never the rotation reader); ``None`` guards nothing.
        An unknown or already revoked record is left to ``KeyStore.revoke`` (not found, idempotent no-op).  The record is
        looked up in ONE strict read, for every caller: the lenient ``load`` reads a transient read error as an empty
        store, which would let the revoke past the guard when ``KeyStore.revoke``'s own strict read then succeeded, and a
        verify-then-load pair would leave that same gap between its two reads.
        """
        record = next((r for r in await self._store.load_strict() if r.id == key_id), None)
        if record is None or record.status != "active":
            return
        current_token = await self._peek_current_token()
        if current_token is None:
            return
        if hmac.compare_digest(record.token_hash.encode(), hash_token(current_token).encode()):
            detail = DEFAULT_KEY_REVOKE_REFUSED_ENV_DETAIL if os.environ.get(ENV_VAR) else DEFAULT_KEY_REVOKE_REFUSED_DETAIL
            raise ServiceError(ServiceErrorKind.KEY_CONFLICT, detail)
