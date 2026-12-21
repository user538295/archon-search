"""``KeysRevokeCommand``, its outcome and normaliser (C1).

Every interface (REST, MCP) hands the keys service the same transport-free command and renders the same domain
outcome.  The key id is taken as the caller wrote it: an empty, unknown or non-string id is the service's not-found
answer (indistinguishable from a key the caller may not touch), never a validation error.

Nothing here imports a transport (``fastapi``, ``fastmcp``, ``click``): a failure is a :class:`ServiceError`.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class KeysRevokeCommand:
    """What an adapter asks of ``KeysService.revoke``: the key id, unchanged."""

    key_id: str


@dataclass(frozen=True, slots=True)
class KeysRevokeOutcome:
    """What a revoke leaves the adapter with: the id of the key that is now revoked (a repeat revoke answers the same)."""

    id: str


def normalize_keys_revoke_command(command: KeysRevokeCommand) -> KeysRevokeCommand:
    """Return *command* unchanged: an empty or unknown id is the service's not-found answer, not a validation error."""
    return command
