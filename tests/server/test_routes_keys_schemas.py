"""Shared key wire renders (C8): create, list and revoke outcomes to their response models."""
from __future__ import annotations

from datetime import UTC, datetime

from archon_search.server.schemas import (
    KeyRevokeResponse,
    render_key_create_outcome,
    render_key_list_outcome,
    render_key_revoke_outcome,
)
from archon_search.services.keys_command import (
    KeysCreateOutcome,
    KeysListOutcome,
    KeysRevokeOutcome,
    KeyView,
)


def test_render_key_revoke_outcome_builds_the_revoke_model() -> None:
    rendered = render_key_revoke_outcome(KeysRevokeOutcome(id="key-1"))

    assert isinstance(rendered, KeyRevokeResponse)
    assert rendered.model_dump() == {"id": "key-1", "status": "revoked"}
    assert list(rendered.model_dump()) == ["id", "status"]


def test_render_key_create_and_list_outcomes_build_the_models_with_iso_dates_and_the_hidden_count() -> None:
    """C8: create keeps the token in the answer only; both renders answer ISO 8601 dates."""
    created = datetime(2030, 6, 7, 8, 9, 10, 123456, tzinfo=UTC)
    expires = datetime(2031, 2, 3, 4, 5, 6, tzinfo=UTC)
    key = KeyView(
        id="key-1",
        namespace="default",
        label="l",
        created_at=created,
        expires_at=expires,
        status="active",
        admin=True,
    )

    create = render_key_create_outcome(KeysCreateOutcome(key=key, token="raw-token")).model_dump(mode="json")
    listing = render_key_list_outcome(KeysListOutcome(keys=(key,), hidden_revoked_count=3)).model_dump(mode="json")

    assert create == {
        "id": "key-1",
        "token": "raw-token",
        "namespace": "default",
        "label": "l",
        "created_at": "2030-06-07T08:09:10.123456Z",
        "expires_at": "2031-02-03T04:05:06Z",
        "status": "active",
        "admin": True,
    }
    assert listing == {
        "keys": [{k: v for k, v in create.items() if k != "token"}],
        "hidden_revoked_count": 3,
    }
