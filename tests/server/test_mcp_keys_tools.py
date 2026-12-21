"""The MCP ``revoke_key`` tool as an adapter on ``KeysService`` (BE-7)."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.datastructures import State

from archon_search.key_manager import ENV_VAR, KeyStore, hash_token
from archon_search.server import mcp as mcp_module
from archon_search.server.schemas import KeyRevokeResponse
from archon_search.services.authz import ADMIN_REQUIRED_DETAIL
from archon_search.services.keys_service import (
    DEFAULT_KEY_REVOKE_REFUSED_DETAIL,
    REVOKE_KEY_FAILED_DETAIL,
    key_not_found_detail,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from tests._fastmcp_stub import StubFastMCP, stubbed_fastmcp

_WIDE_MODE = 0o644
_MODE_BITS = 0o777
_INVALID_RENDER_DETAIL = {"error": "revoke_key response failed schema validation", "code": "schema_validation_error"}


def _app(key_store: Any, **kwargs: Any) -> StubFastMCP:
    with stubbed_fastmcp():
        return mcp_module.create_app(MagicMock(), "configured-default", key_store=key_store, **kwargs)


async def _revoke(app: StubFastMCP, key_id: str) -> Any:
    return await app.tools["revoke_key"](key_id=key_id)


@pytest.fixture
def key_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> KeyStore:
    # The default key comes from the files under the data dir; none exists, so nothing is guarded unless a test says so.
    monkeypatch.setenv("ARCHON_SEARCH_DATA_DIR", str(tmp_path))
    monkeypatch.delenv(ENV_VAR, raising=False)
    return KeyStore(path=tmp_path / "keys.json")


@pytest.mark.usefixtures("real_mcp_auth_context")
async def test_revoke_key_without_identity_fails_closed_and_builds_no_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastmcp.exceptions import ToolError

    builder = MagicMock()
    monkeypatch.setattr(mcp_module, "build_keys_service_from_state", builder)
    store = MagicMock()

    with pytest.raises(ToolError, match=mcp_module.NO_AUTH_CONTEXT_DETAIL):
        await _revoke(_app(store), "")

    builder.assert_not_called()
    assert store.mock_calls == []


@pytest.mark.parametrize(
    ("kind", "detail", "code"),
    [
        (ServiceErrorKind.KEY_NOT_FOUND, key_not_found_detail("x"), "not_found"),
        (ServiceErrorKind.KEY_CONFLICT, DEFAULT_KEY_REVOKE_REFUSED_DETAIL, "conflict"),
        (ServiceErrorKind.KEY_OPERATION_FAILED, REVOKE_KEY_FAILED_DETAIL, "internal_error"),
        (ServiceErrorKind.KEY_STORE_UNREADABLE, None, "internal_error"),
        (ServiceErrorKind.KEY_FORBIDDEN, ADMIN_REQUIRED_DETAIL, "forbidden"),
    ],
)
async def test_revoke_key_maps_not_found_conflict_and_internal_error_without_a_per_kind_branch(
    monkeypatch: pytest.MonkeyPatch, kind: ServiceErrorKind, detail: str | None, code: str
) -> None:
    error = ServiceError(kind, detail)
    service = MagicMock()
    service.revoke = AsyncMock(side_effect=error)
    monkeypatch.setattr(mcp_module, "build_keys_service_from_state", MagicMock(return_value=service))

    result = await _revoke(_app(MagicMock()), "x")

    assert result == {"error": error.detail, "code": code}


async def test_revoke_key_failed_render_answers_the_fixed_text_with_schema_validation_error_and_logs(
    monkeypatch: pytest.MonkeyPatch, key_store: KeyStore, caplog: pytest.LogCaptureFixture
) -> None:
    sentinel = "render-echo-canary-7731"
    created = await key_store.create("default", None, None)

    def _invalid(_outcome: Any) -> KeyRevokeResponse:
        return KeyRevokeResponse.model_validate({"id": created.id, "status": sentinel})

    monkeypatch.setattr(mcp_module, "render_key_revoke_outcome", _invalid)

    with caplog.at_level(logging.ERROR, logger=mcp_module.logger.name):
        result = await _revoke(_app(key_store), created.id)

    assert result == _INVALID_RENDER_DETAIL
    assert sentinel not in str(result)
    assert any("revoke_key: response schema validation failed" in r.getMessage() for r in caplog.records)


async def test_revoke_key_render_failure_log_line_holds_no_token_or_hash(
    monkeypatch: pytest.MonkeyPatch, key_store: KeyStore, caplog: pytest.LogCaptureFixture
) -> None:
    created = await key_store.create("default", None, None)

    def _invalid(outcome: Any) -> KeyRevokeResponse:
        return KeyRevokeResponse.model_validate({"id": outcome.id, "status": "not-revoked"})

    monkeypatch.setattr(mcp_module, "render_key_revoke_outcome", _invalid)

    with caplog.at_level(logging.DEBUG):
        await _revoke(_app(key_store), created.id)

    logged = "\n".join(f"{r.getMessage()}\n{r.exc_text or ''}" for r in caplog.records)
    assert "response schema validation failed" in logged, "precondition: the failure was logged"
    assert created.token not in logged
    assert hash_token(created.token) not in logged


async def test_revoke_key_answers_the_shared_body_and_the_shared_not_found_text(key_store: KeyStore) -> None:
    created = await key_store.create("default", None, None)
    app = _app(key_store)

    assert await _revoke(app, created.id) == {"id": created.id, "status": "revoked"}
    assert await _revoke(app, created.id) == {"id": created.id, "status": "revoked"}
    assert await _revoke(app, "no-such-id") == {"error": key_not_found_detail("no-such-id"), "code": "not_found"}
    assert [record.status for record in await key_store.list_keys()] == ["revoked"]


async def test_revoke_key_refuses_the_live_default_key_of_the_shared_api_key_state(key_store: KeyStore) -> None:
    default = await key_store.create("default", None, None)
    other = await key_store.create("default", None, None)
    state = State({"api_key": default.token})
    app = _app(key_store, api_key_state=state)

    assert await _revoke(app, default.id) == {"error": DEFAULT_KEY_REVOKE_REFUSED_DETAIL, "code": "conflict"}

    # A rotation through another interface publishes a new key to the same state; the next call sees it, no rebuild.
    state.api_key = other.token
    assert await _revoke(app, default.id) == {"id": default.id, "status": "revoked"}
    assert await _revoke(app, other.id) == {"error": DEFAULT_KEY_REVOKE_REFUSED_DETAIL, "code": "conflict"}


async def test_the_keys_service_is_built_on_every_call_over_the_apps_store_and_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = MagicMock()
    service.revoke = AsyncMock(side_effect=ServiceError(ServiceErrorKind.KEY_NOT_FOUND, key_not_found_detail("a")))
    builder = MagicMock(return_value=service)
    monkeypatch.setattr(mcp_module, "build_keys_service_from_state", builder)
    store, config, state = MagicMock(), MagicMock(), State({"api_key": "live"})
    app = _app(store, config=config, api_key_state=state)
    builder.assert_not_called()

    await _revoke(app, "a")
    await _revoke(app, "b")

    assert builder.call_count == 2
    for call in builder.call_args_list:
        (keys_state,) = call.args
        assert (keys_state.key_store, keys_state.config, keys_state.api_key) == (store, config, "live")


async def test_revoke_key_decides_between_the_live_key_and_the_key_file_on_every_call(
    key_store: KeyStore, tmp_path: Path
) -> None:
    """A state that gains its live ``api_key`` after the first call is guarded by it on the next, not by the file."""
    default = await key_store.create("default", None, None)
    other = await key_store.create("default", None, None)
    (tmp_path / ".search.env").write_text(f"{ENV_VAR}={default.token}\n")
    state = State()
    app = _app(key_store, api_key_state=state)

    assert await _revoke(app, default.id) == {"error": DEFAULT_KEY_REVOKE_REFUSED_DETAIL, "code": "conflict"}

    state.api_key = other.token
    assert await _revoke(app, default.id) == {"id": default.id, "status": "revoked"}
    assert await _revoke(app, other.id) == {"error": DEFAULT_KEY_REVOKE_REFUSED_DETAIL, "code": "conflict"}


async def test_revoke_key_building_the_service_failing_answers_the_fixed_internal_error_and_logs(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    builder = MagicMock(side_effect=RuntimeError("secret internal detail /var/keys"))
    monkeypatch.setattr(mcp_module, "build_keys_service_from_state", builder)

    with caplog.at_level(logging.ERROR):
        result = await _revoke(_app(MagicMock()), "a")

    assert result == {"error": mcp_module.INTERNAL_ERROR_DETAIL, "code": "internal_error"}
    assert any(r.exc_info and "secret internal detail" in str(r.exc_info[1]) for r in caplog.records)


async def test_revoke_key_peek_leaves_the_key_file_mode_alone(key_store: KeyStore, tmp_path: Path) -> None:
    """A stand-alone app peeks at the key file for the guard: a refused revoke must not chmod ``.search.env``."""
    default = await key_store.create("default", None, None)
    key_file = tmp_path / ".search.env"
    key_file.write_text(f"{ENV_VAR}={default.token}\n")
    key_file.chmod(_WIDE_MODE)

    assert await _revoke(_app(key_store), default.id) == {"error": DEFAULT_KEY_REVOKE_REFUSED_DETAIL, "code": "conflict"}

    assert key_file.stat().st_mode & _MODE_BITS == _WIDE_MODE


def test_keys_service_state_publishes_a_new_token_to_the_live_state() -> None:
    live = State({"api_key": "old"})
    keys_state = mcp_module._KeysServiceState(MagicMock(), None, live)

    keys_state.api_key = "new"

    assert (live.api_key, keys_state.api_key) == ("new", "new")


def test_keys_service_state_without_a_live_state_reads_none_and_refuses_a_publish() -> None:
    keys_state = mcp_module._KeysServiceState(MagicMock(), None, None)

    assert keys_state.api_key is None
    with pytest.raises(AttributeError, match=mcp_module._NO_LIVE_API_KEY_STATE_MESSAGE):
        keys_state.api_key = "new"
