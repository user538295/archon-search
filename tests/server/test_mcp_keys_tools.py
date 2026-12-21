"""The four MCP key-management tools as adapters on ``KeysService``."""
from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.datastructures import State

from archon_search.key_manager import (
    BLANK_CURRENT_KEY_DETAIL,
    ENV_VAR,
    KeyStore,
    hash_token,
)
from archon_search.server import mcp as mcp_module
from archon_search.server.schemas import (
    KeyCreateResponse,
    KeyListResponse,
    KeyRevokeResponse,
)
from archon_search.services.authz import (
    ADMIN_KEY_GRANT_DETAIL,
    ADMIN_REQUIRED_DETAIL,
    FOREIGN_NAMESPACE_DETAIL,
    AuthIdentity,
)
from archon_search.services.keys_command import (
    INVALID_EXPIRES_AT_DETAIL,
    INVALID_NAMESPACE_DETAIL,
    INVALID_STATUS_DETAIL,
    KeysCreateCommand,
    KeysListCommand,
    KeysRotateOutcome,
)
from archon_search.services.keys_service import (
    CREATE_KEY_FAILED_DETAIL,
    DEFAULT_KEY_REVOKE_REFUSED_DETAIL,
    ENV_KEY_ROTATE_CONFLICT_DETAIL,
    REVOKE_KEY_FAILED_DETAIL,
    key_not_found_detail,
)
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from tests._fastmcp_stub import StubFastMCP, stubbed_fastmcp

_WIDE_MODE = 0o644
_MODE_BITS = 0o777
_INVALID_RENDER_DETAIL = {"error": "revoke_key response failed schema validation", "code": "schema_validation_error"}
_ISO_8601 = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")
_INVALID_CREATE_RENDER = {"error": "create_key response failed schema validation", "code": "schema_validation_error"}
_INVALID_LIST_RENDER = {"error": "list_keys response failed schema validation", "code": "schema_validation_error"}
_NON_ADMIN = AuthIdentity(namespace="team-b", admin=False)


def _app(key_store: Any, **kwargs: Any) -> StubFastMCP:
    with stubbed_fastmcp():
        return mcp_module.create_app(MagicMock(), "configured-default", key_store=key_store, **kwargs)


async def _create(app: StubFastMCP, **arguments: Any) -> Any:
    return await app.tools["create_key"](**arguments)


async def _list(app: StubFastMCP, **arguments: Any) -> Any:
    return await app.tools["list_keys"](**arguments)


async def _rotate(app: StubFastMCP, **arguments: Any) -> Any:
    return await app.tools["rotate_key"](**arguments)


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

    # ``caplog.text`` formats each record, so a logged traceback (whose ValidationError text embeds the input values)
    # would show up here: the point of the scan.
    assert "revoke_key: response schema validation failed" in caplog.text, "precondition: the failure was logged"
    assert created.token not in caplog.text
    assert hash_token(created.token) not in caplog.text
    assert not any(record.exc_info for record in caplog.records), "the exception text must never be logged"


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


@pytest.mark.usefixtures("real_mcp_auth_context")
@pytest.mark.parametrize(("tool", "arguments"), [("create_key", {"namespace": "default"}), ("list_keys", {})])
async def test_create_and_list_without_identity_fail_closed_and_build_no_service(
    monkeypatch: pytest.MonkeyPatch, tool: str, arguments: dict[str, Any]
) -> None:
    from fastmcp.exceptions import ToolError

    builder = MagicMock()
    monkeypatch.setattr(mcp_module, "build_keys_service_from_state", builder)
    store = MagicMock()

    with pytest.raises(ToolError, match=mcp_module.NO_AUTH_CONTEXT_DETAIL):
        await _app(store).tools[tool](**arguments)

    builder.assert_not_called()
    assert store.mock_calls == []


async def test_create_key_passes_expires_at_raw_and_a_non_admin_with_a_bad_value_gets_the_forbidden_first(
    monkeypatch: pytest.MonkeyPatch, key_store: KeyStore
) -> None:
    # The raw string reaches the service untouched: the adapter neither parses nor rejects it.
    service = MagicMock()
    service.create = AsyncMock(side_effect=ServiceError(ServiceErrorKind.VALIDATION, INVALID_EXPIRES_AT_DETAIL))
    monkeypatch.setattr(mcp_module, "build_keys_service_from_state", MagicMock(return_value=service))
    identity = _NON_ADMIN
    monkeypatch.setattr(mcp_module, "_get_request_identity", lambda: identity)
    assert await _create(_app(MagicMock()), namespace="team-b", label="l", expires_at="not-a-date") == {
        "error": INVALID_EXPIRES_AT_DETAIL,
        "code": "validation_error",
    }
    service.create.assert_awaited_once_with(
        KeysCreateCommand(namespace="team-b", label="l", expires_at="not-a-date", admin=False), identity
    )


async def test_create_key_with_the_real_service_forbids_a_non_admin_before_it_parses_expires_at(
    monkeypatch: pytest.MonkeyPatch, key_store: KeyStore
) -> None:
    # S8: the raw string reaches the service untouched; authorization answers before the parse, and nothing is written.
    identity = _NON_ADMIN
    monkeypatch.setattr(mcp_module, "_get_request_identity", lambda: identity)
    app = _app(key_store)

    grant = await _create(app, namespace="team-b", expires_at="not-a-date", admin=True)
    foreign = await _create(app, namespace="default", expires_at="2030-01-01T00:00:00")

    assert grant == {"error": ADMIN_KEY_GRANT_DETAIL, "code": "forbidden"}
    assert foreign == {"error": FOREIGN_NAMESPACE_DETAIL, "code": "forbidden"}
    assert await key_store.list_keys() == []


@pytest.mark.parametrize("tool", ["create_key", "list_keys"])
@pytest.mark.parametrize(
    ("kind", "detail", "code"),
    [
        (ServiceErrorKind.KEY_FORBIDDEN, ADMIN_KEY_GRANT_DETAIL, "forbidden"),
        (ServiceErrorKind.VALIDATION, INVALID_NAMESPACE_DETAIL, "validation_error"),
        (ServiceErrorKind.KEY_OPERATION_FAILED, CREATE_KEY_FAILED_DETAIL, "internal_error"),
        (ServiceErrorKind.KEY_STORE_UNREADABLE, None, "internal_error"),
    ],
)
async def test_create_and_list_map_forbidden_validation_error_and_internal_error_without_a_per_kind_branch(
    monkeypatch: pytest.MonkeyPatch, tool: str, kind: ServiceErrorKind, detail: str | None, code: str
) -> None:
    error = ServiceError(kind, detail)
    service = MagicMock()
    service.create = AsyncMock(side_effect=error)
    service.list = AsyncMock(side_effect=error)
    monkeypatch.setattr(mcp_module, "build_keys_service_from_state", MagicMock(return_value=service))
    arguments = {"namespace": "default"} if tool == "create_key" else {}

    result = await _app(MagicMock()).tools[tool](**arguments)

    assert result == {"error": error.detail, "code": code}


@pytest.mark.parametrize("tool", ["create_key", "list_keys", "rotate_key"])
async def test_building_the_service_failing_answers_the_fixed_internal_error_and_logs(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tool: str
) -> None:
    monkeypatch.setattr(
        mcp_module, "build_keys_service_from_state", MagicMock(side_effect=RuntimeError("secret internal detail /var/keys"))
    )
    arguments = {"namespace": "default"} if tool == "create_key" else {}

    with caplog.at_level(logging.ERROR):
        result = await _app(MagicMock()).tools[tool](**arguments)

    assert result == {"error": mcp_module.INTERNAL_ERROR_DETAIL, "code": "internal_error"}
    assert any(r.exc_info and "secret internal detail" in str(r.exc_info[1]) for r in caplog.records)


async def test_failed_render_answers_the_fixed_text_per_tool_with_schema_validation_error_and_logs(
    monkeypatch: pytest.MonkeyPatch, key_store: KeyStore, caplog: pytest.LogCaptureFixture
) -> None:
    sentinel = "render-echo-canary-4417"
    created = await key_store.create("default", None, None)

    def _invalid_create(_outcome: Any) -> KeyCreateResponse:
        return KeyCreateResponse.model_validate(
            {"id": created.id, "token": created.token, "namespace": "default", "created_at": sentinel}
        )

    def _invalid_list(_outcome: Any) -> KeyListResponse:
        return KeyListResponse.model_validate({"keys": [{"id": created.id, "namespace": "default", "status": sentinel}]})

    monkeypatch.setattr(mcp_module, "render_key_create_outcome", _invalid_create)
    monkeypatch.setattr(mcp_module, "render_key_list_outcome", _invalid_list)
    app = _app(key_store)

    with caplog.at_level(logging.ERROR, logger=mcp_module.logger.name):
        create = await _create(app, namespace="default")
        listing = await _list(app)

    assert create == _INVALID_CREATE_RENDER
    assert listing == _INVALID_LIST_RENDER
    assert sentinel not in str(create) + str(listing)
    messages = [r.getMessage() for r in caplog.records]
    assert "create_key: response schema validation failed (ValidationError)" in messages
    assert "list_keys: response schema validation failed (ValidationError)" in messages


async def test_create_and_list_dates_are_iso_8601_and_the_str_datetime_form_is_gone(key_store: KeyStore) -> None:
    app = _app(key_store)

    created = await _create(app, namespace="default", expires_at="2030-01-01T00:00:00+00:00")
    listing = await _list(app)

    assert created["expires_at"] == "2030-01-01T00:00:00Z"
    (listed,) = listing["keys"]
    assert listed["expires_at"] == "2030-01-01T00:00:00Z"
    for value in (created["created_at"], created["expires_at"], listed["created_at"], listed["expires_at"]):
        assert _ISO_8601.match(value), value
        assert datetime.fromisoformat(value).tzinfo is not None
    assert "2030-01-01 00:00:00+00:00" not in str(created) + str(listing)


async def test_create_and_list_render_failure_log_lines_hold_no_token_or_hash(
    monkeypatch: pytest.MonkeyPatch, key_store: KeyStore, caplog: pytest.LogCaptureFixture
) -> None:
    seen: dict[str, str] = {}

    def _invalid_create(outcome: Any) -> KeyCreateResponse:
        seen["token"] = outcome.token
        return KeyCreateResponse.model_validate(
            {"id": outcome.key.id, "token": outcome.token, "namespace": "default", "created_at": "not-a-date"}
        )

    def _invalid_list(_outcome: Any) -> KeyListResponse:
        return KeyListResponse.model_validate({"keys": [{"id": "x", "namespace": "default", "status": "bogus"}]})

    monkeypatch.setattr(mcp_module, "render_key_create_outcome", _invalid_create)
    monkeypatch.setattr(mcp_module, "render_key_list_outcome", _invalid_list)
    app = _app(key_store)

    with caplog.at_level(logging.DEBUG):
        await _create(app, namespace="default")
        await _list(app)

    # ``caplog.text`` formats each record: a logged traceback would carry the ValidationError's input values (the token).
    assert "create_key: response schema validation failed" in caplog.text, "precondition: the failure was logged"
    assert "list_keys: response schema validation failed" in caplog.text, "precondition: the failure was logged"
    assert seen["token"] not in caplog.text
    assert hash_token(seen["token"]) not in caplog.text
    assert not any(record.exc_info for record in caplog.records), "the exception text must never be logged"


async def test_create_and_list_answer_the_shared_fixed_texts_for_a_bad_namespace_expiry_and_status(
    key_store: KeyStore,
) -> None:
    app = _app(key_store)

    assert await _create(app, namespace="bad ns!") == {"error": INVALID_NAMESPACE_DETAIL, "code": "validation_error"}
    assert await _create(app, namespace="default", expires_at="2030-01-01T00:00:00") == {
        "error": INVALID_EXPIRES_AT_DETAIL,
        "code": "validation_error",
    }
    assert await _list(app, status="bogus") == {"error": INVALID_STATUS_DETAIL, "code": "validation_error"}
    assert await key_store.list_keys() == []


async def test_list_keys_hands_the_service_the_status_and_namespace_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    service = MagicMock()
    service.list = AsyncMock(side_effect=ServiceError(ServiceErrorKind.KEY_FORBIDDEN, FOREIGN_NAMESPACE_DETAIL))
    monkeypatch.setattr(mcp_module, "build_keys_service_from_state", MagicMock(return_value=service))
    identity = _NON_ADMIN
    monkeypatch.setattr(mcp_module, "_get_request_identity", lambda: identity)

    result = await _list(_app(MagicMock()), status="all", namespace="team-c")

    assert result == {"error": FOREIGN_NAMESPACE_DETAIL, "code": "forbidden"}
    service.list.assert_awaited_once_with(KeysListCommand(status="all", namespace="team-c"), identity)


@pytest.mark.usefixtures("real_mcp_auth_context")
async def test_rotate_key_without_identity_fails_closed_and_makes_no_service_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastmcp.exceptions import ToolError

    builder = MagicMock()
    monkeypatch.setattr(mcp_module, "build_keys_service_from_state", builder)
    store = MagicMock()

    with pytest.raises(ToolError, match=mcp_module.NO_AUTH_CONTEXT_DETAIL):
        await _app(store).tools["rotate_key"]()

    builder.assert_not_called()
    assert store.mock_calls == []


async def test_rotate_key_blank_current_key_answers_blank_current_key_detail_with_internal_error_never_the_exception_text(
    key_store: KeyStore,
) -> None:
    app = _app(key_store, api_key_state=State({"api_key": "   "}))
    assert await _rotate(app) == {"error": BLANK_CURRENT_KEY_DETAIL, "code": "internal_error"}


async def test_rotate_key_env_conflict_and_non_admin_answer_conflict_and_forbidden(
    key_store: KeyStore, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV_VAR, "configured-key")
    app = _app(key_store)
    assert await _rotate(app) == {"error": ENV_KEY_ROTATE_CONFLICT_DETAIL, "code": "conflict"}

    monkeypatch.setattr(mcp_module, "_get_request_identity", lambda: _NON_ADMIN)
    assert await _rotate(app) == {"error": ADMIN_REQUIRED_DETAIL, "code": "forbidden"}
    assert await key_store.list_keys() == []


_RENDER_TOKEN = "private-rotation-token"


@pytest.fixture
def invalid_rotate_app(monkeypatch: pytest.MonkeyPatch) -> StubFastMCP:
    # Both rejected values contain sensitive data. Pydantic embeds them in its ValidationError.
    service = MagicMock()
    service.rotate = AsyncMock(return_value=KeysRotateOutcome(
        new_key_id="new", token=_RENDER_TOKEN, old_key_id="old",
        old_key_expires_at=hash_token(_RENDER_TOKEN), old_key_status=_RENDER_TOKEN,
    ))
    monkeypatch.setattr(mcp_module, "build_keys_service_from_state", MagicMock(return_value=service))
    return _app(MagicMock())


async def test_rotate_key_failed_render_answers_the_fixed_text_with_schema_validation_error(
    invalid_rotate_app: StubFastMCP,
) -> None:
    assert await _rotate(invalid_rotate_app) == {
        "error": "rotate_key response failed schema validation", "code": "schema_validation_error",
    }


async def test_rotate_key_render_failure_log_line_holds_no_token_or_hash(
    invalid_rotate_app: StubFastMCP, caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.ERROR, logger=mcp_module.logger.name):
        await _rotate(invalid_rotate_app)

    assert "rotate_key: response schema validation failed (ValidationError)" in caplog.text
    assert not any(record.exc_info for record in caplog.records), "the exception text must never be logged"
    assert _RENDER_TOKEN not in caplog.text
    assert hash_token(_RENDER_TOKEN) not in caplog.text
