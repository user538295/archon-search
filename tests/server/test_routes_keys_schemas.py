"""Shared key wire render (C8): a revoke outcome to ``KeyRevokeResponse``."""
from __future__ import annotations

from archon_search.server.schemas import KeyRevokeResponse, render_key_revoke_outcome
from archon_search.services.keys_command import KeysRevokeOutcome


def test_render_key_revoke_outcome_builds_the_revoke_model() -> None:
    rendered = render_key_revoke_outcome(KeysRevokeOutcome(id="key-1"))

    assert isinstance(rendered, KeyRevokeResponse)
    assert rendered.model_dump() == {"id": "key-1", "status": "revoked"}
    assert list(rendered.model_dump()) == ["id", "status"]
