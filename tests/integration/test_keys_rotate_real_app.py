"""Rotating the default key on a real app and a real key store, over REST and MCP (07-KEYS, BE-17).

One ``make_real_app`` with MCP mounted and a real file-backed ``KeyStore`` (``keys.json`` and ``.search.env`` under the
test's data dir).  REST ``POST /keys/rotate`` and the MCP ``rotate_key`` tool rotate the one default key the two share,
so a rotation through either interface is seen by the next request of both.

``make_real_app`` sets ``ARCHON_SEARCH_API_KEY``, which turns every rotation into the env conflict: each success path
(and every path that must get past the conflict) removes the variable first with ``monkeypatch.delenv``.  Only the
conflict test leaves it set.  The CLI legs are FE-5's.

The wire texts are pinned here, not imported, so a change of the source text fails a test.

Run with:
    uv run pytest tests/integration/test_keys_rotate_real_app.py --no-cov
"""
from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from archon_search import key_manager
from archon_search.key_manager import ENV_VAR, KeyStore, get_key_file, get_keys_file
from archon_search.server.schemas import KeyRotateResponse
from tests.integration.conftest import (
    make_real_app,
    mcp_headers,
    mcp_initialize,
    mcp_tool_call,
)

pytestmark = pytest.mark.integration

_OK = 200
_UNAUTHORIZED = 401
_FORBIDDEN = 403
_CONFLICT = 409
_UNPROCESSABLE = 422
_SERVER_ERROR = 500

_FORBIDDEN_CODE = "forbidden"
_CONFLICT_CODE = "conflict"
_VALIDATION_CODE = "validation_error"
_INTERNAL_CODE = "internal_error"

_ROTATE_KEYS = frozenset({"new_key_id", "token", "status", "old_key_id", "old_key_expires_at", "old_key_status"})
_ADMIN_REQUIRED = "this operation requires an admin API key"
_ENV_CONFLICT = (
    "Cannot rotate: ARCHON_SEARCH_API_KEY env var is set; "
    "unset it first and restart the server to use managed key rotation."
)
_MAX_GRACE_SECONDS = 100 * 365 * 24 * 60 * 60
_INVALID_GRACE = f"grace_seconds must be between 0 and {_MAX_GRACE_SECONDS}"
_WRITE_FAILED = "Failed to write .search.env — rotation aborted; keys.json unchanged."
_INCOMPLETE = (
    "Rotation incomplete: .search.env holds the new key but keys.json was not updated; "
    "see the server log for details"
)
_BLANK_CURRENT_KEY = "the server's current default key is blank; see the server log for details"
_UNREADABLE = "keys.json could not be read; no key changes were made; see the server log for details"
_ROTATE_FAILED = "key rotation failed; see the server log for details"

_DEFAULT_GRACE_SECONDS = 7200
_OVERRIDE_GRACE_SECONDS = 60
_TOKEN_HEX_LENGTH = 64

_LEAKED_PATH = "/leaked/internal/keys-store-path/keys.json"
_CORRUPT_KEYS_JSON = b"{not valid json"
_SERVICE_LOGGER = "archon_search.services.keys_service"
_ISO_8601_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$")
_REAL_DATETIME = datetime


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _rest_rotate(client: TestClient, token: str, **body: Any):
    return client.post("/keys/rotate", json=body, headers=_bearer(token))


def _mcp_rotate(client: TestClient, token: str, **arguments: Any) -> dict[str, Any]:
    session_id = mcp_initialize(client, token)
    return mcp_tool_call(client, token, session_id, "rotate_key", arguments)


def _mcp_initialize_status(client: TestClient, token: str) -> int:
    return client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "integration-test", "version": "1.0"},
            },
        },
        headers=mcp_headers(token),
    ).status_code


def _statuses(client: TestClient, token: str) -> tuple[int, int]:
    """The status REST and MCP answer a request made with *token*."""
    return client.get("/keys", headers=_bearer(token)).status_code, _mcp_initialize_status(client, token)


def _assert_accepted(client: TestClient, token: str) -> None:
    assert _statuses(client, token) == (_OK, _OK)


def _assert_rejected(client: TestClient, token: str) -> None:
    assert _statuses(client, token) == (_UNAUTHORIZED, _UNAUTHORIZED)


def _create_key(client: TestClient, admin_token: str, *, admin: bool) -> dict[str, Any]:
    response = client.post("/keys", json={"namespace": "default", "admin": admin}, headers=_bearer(admin_token))
    assert response.status_code == 201, response.text
    return response.json()


def _status_of(client: TestClient, token: str, key_id: str) -> str | None:
    listed = client.get("/keys", params={"status": "all"}, headers=_bearer(token))
    assert listed.status_code == _OK, listed.text
    return next((row["status"] for row in listed.json()["keys"] if row["id"] == key_id), None)


def _assert_body_shape(body: dict[str, Any]) -> None:
    """The fields, the model and the value shapes every rotation answers, on either interface."""
    assert set(body) == _ROTATE_KEYS
    KeyRotateResponse.model_validate(body)
    assert body["status"] == "active"
    assert re.fullmatch(r"[0-9a-f]+", body["token"]) and len(body["token"]) == _TOKEN_HEX_LENGTH
    assert str(uuid.UUID(body["new_key_id"])) == body["new_key_id"]


def _assert_retired_immediately(body: dict[str, Any], old_key_id: str) -> None:
    assert body["old_key_id"] == old_key_id
    assert body["old_key_status"] == "revoked"
    assert body["old_key_expires_at"] is None


def _advance_clock(monkeypatch: pytest.MonkeyPatch, seconds: int) -> None:
    """Move the key store's clock *seconds* ahead of the real one (a grace period cannot be waited out in a test)."""

    class _Later(_REAL_DATETIME):
        @classmethod
        def now(cls, tz=None):
            return _REAL_DATETIME.now(tz) + timedelta(seconds=seconds)

    monkeypatch.setattr(key_manager, "datetime", _Later)


def _assert_expires_in(value: str, grace_seconds: int, before: datetime, after: datetime) -> None:
    assert _ISO_8601_UTC.match(value), value
    expires = datetime.fromisoformat(value)
    assert before + timedelta(seconds=grace_seconds) <= expires <= after + timedelta(seconds=grace_seconds)


def _keys_json_bytes() -> bytes:
    return get_keys_file().read_bytes()


def _key_file_bytes() -> bytes:
    """``.search.env``: startup writes the env key into it, and a successful rotation replaces its content."""
    return get_key_file().read_bytes()


def test_rotate_returns_one_body_on_rest_and_mcp_and_the_old_default_key_is_rejected_on_the_next_request(
    tmp_path, monkeypatch
) -> None:
    """S28, S35: grace 0 retires the old key at once; both interfaces answer the same body, ISO dates included."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, original_key):
        monkeypatch.delenv(ENV_VAR, raising=False)
        _assert_accepted(client, original_key)

        # REST rotates the auto-generated default key, which was never in keys.json: there is no old record.
        first = _rest_rotate(client, original_key, grace_seconds=0)
        assert first.status_code == _OK, first.text
        first_body = first.json()
        _assert_body_shape(first_body)
        assert (first_body["old_key_id"], first_body["old_key_status"], first_body["old_key_expires_at"]) == (None, None, None)
        _assert_rejected(client, original_key)
        _assert_accepted(client, first_body["token"])
        assert get_key_file().read_text() == f"{ENV_VAR}={first_body['token']}\n"

        # MCP rotates the key REST issued: the same fields, now with the old record, which it retired.
        second_body = _mcp_rotate(client, first_body["token"], grace_seconds=0)
        _assert_body_shape(second_body)
        _assert_retired_immediately(second_body, first_body["new_key_id"])
        _assert_rejected(client, first_body["token"])
        _assert_accepted(client, second_body["token"])

        # REST rotates the key MCP issued: the same answer as MCP's.
        third = _rest_rotate(client, second_body["token"], grace_seconds=0)
        assert third.status_code == _OK, third.text
        third_body = third.json()
        _assert_body_shape(third_body)
        _assert_retired_immediately(third_body, second_body["new_key_id"])
        _assert_rejected(client, second_body["token"])
        _assert_accepted(client, third_body["token"])

        assert [_status_of(client, third_body["token"], body["new_key_id"]) for body in (first_body, second_body, third_body)] == [
            "revoked",
            "revoked",
            "active",
        ]
        assert get_key_file().read_text() == f"{ENV_VAR}={third_body['token']}\n"

        # A rotation with a grace period answers the old key's expiry as the same ISO 8601 string on both interfaces.
        rest_graced = _rest_rotate(client, third_body["token"], grace_seconds=_OVERRIDE_GRACE_SECONDS)
        assert rest_graced.status_code == _OK, rest_graced.text
        rest_graced_body = rest_graced.json()
        mcp_graced_body = _mcp_rotate(client, rest_graced_body["token"], grace_seconds=_OVERRIDE_GRACE_SECONDS)
        for body, old_key_id in ((rest_graced_body, third_body["new_key_id"]), (mcp_graced_body, rest_graced_body["new_key_id"])):
            _assert_body_shape(body)
            assert body["old_key_id"] == old_key_id
            assert body["old_key_status"] == "active"
            assert _ISO_8601_UTC.match(body["old_key_expires_at"]), body["old_key_expires_at"]


def test_rotate_with_grace_the_old_key_works_before_and_is_rejected_after_and_the_argument_overrides_the_default(
    tmp_path, monkeypatch
) -> None:
    """S29: the old key is valid until ``old_key_expires_at``; an argument beats ``[auth].rotate_grace_seconds``."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, cfg, original_key):
        monkeypatch.delenv(ENV_VAR, raising=False)
        cfg.auth.rotate_grace_seconds = _DEFAULT_GRACE_SECONDS

        # Four rotations by two interfaces, alternating the configured default and the argument.  Each retires the key
        # the one before it issued; the first retires the auto-generated key, which gets a synthesized grace record.
        retired: dict[str, int] = {}
        current = original_key
        plan = [("rest", None), ("mcp", _OVERRIDE_GRACE_SECONDS), ("mcp", None), ("rest", _OVERRIDE_GRACE_SECONDS)]
        for interface, argument in plan:
            grace = _DEFAULT_GRACE_SECONDS if argument is None else argument
            arguments = {} if argument is None else {"grace_seconds": argument}
            before = _REAL_DATETIME.now(UTC)
            if interface == "rest":
                response = _rest_rotate(client, current, **arguments)
                assert response.status_code == _OK, response.text
                body = response.json()
            else:
                body = _mcp_rotate(client, current, **arguments)
            after = _REAL_DATETIME.now(UTC)
            _assert_body_shape(body)
            assert body["old_key_status"] == "active"  # grace-expiring, not revoked
            _assert_expires_in(body["old_key_expires_at"], grace, before, after)
            retired[current] = grace
            current = body["token"]

        # Before the expiry every retired key still works on both interfaces, and the current one does too.
        for token in retired:
            _assert_accepted(client, token)
        _assert_accepted(client, current)

        # Past the short grace only the keys rotated with the argument are rejected: it overrode the default.
        _advance_clock(monkeypatch, _OVERRIDE_GRACE_SECONDS + 1)
        for token, grace in retired.items():
            if grace == _OVERRIDE_GRACE_SECONDS:
                _assert_rejected(client, token)
            else:
                _assert_accepted(client, token)
        _assert_accepted(client, current)

        # Past the default grace every retired key is rejected; the current key is unaffected.
        _advance_clock(monkeypatch, _DEFAULT_GRACE_SECONDS + 1)
        for token in retired:
            _assert_rejected(client, token)
        _assert_accepted(client, current)


def test_non_admin_rotate_is_403_on_rest_and_mcp_and_rest_answers_it_before_the_body_is_validated(
    tmp_path, monkeypatch
) -> None:
    """S30: a non-admin key gets the admin-required text; REST refuses before the body fields, a malformed body is 422."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        monkeypatch.delenv(ENV_VAR, raising=False)
        non_admin = _create_key(client, api_key, admin=False)["token"]
        before = _keys_json_bytes()
        key_file_before = _key_file_bytes()

        for body in ({}, {"grace_seconds": 0}, {"grace_seconds": -1}, {"grace_seconds": _MAX_GRACE_SECONDS + 1}):
            rest = _rest_rotate(client, non_admin, **body)
            assert (rest.status_code, rest.json()) == (_FORBIDDEN, {"detail": _ADMIN_REQUIRED}), body
        assert _mcp_rotate(client, non_admin) == {"error": _ADMIN_REQUIRED, "code": _FORBIDDEN_CODE}
        assert _mcp_rotate(client, non_admin, grace_seconds=-1) == {"error": _ADMIN_REQUIRED, "code": _FORBIDDEN_CODE}

        malformed = client.post(
            "/keys/rotate", content=b"{not json", headers={**_bearer(non_admin), "Content-Type": "application/json"}
        )
        assert malformed.status_code == _UNPROCESSABLE

        # Nothing rotated: the same keys still work, and neither file was touched.
        assert _keys_json_bytes() == before
        assert _key_file_bytes() == key_file_before
        _assert_accepted(client, api_key)
        _assert_accepted(client, non_admin)

        # Presence: the admin key reaches the rotation that the non-admin key was refused.
        assert _rest_rotate(client, api_key, grace_seconds=0).status_code == _OK


def test_rotate_with_the_env_key_set_is_the_same_conflict_on_rest_and_mcp(tmp_path, monkeypatch) -> None:
    """S31: ``ARCHON_SEARCH_API_KEY`` left set as the suite has it; nothing is rotated or written."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        admin_key = _create_key(client, api_key, admin=True)["token"]
        before = _keys_json_bytes()
        key_file_before = _key_file_bytes()

        for token in (api_key, admin_key):
            rest = _rest_rotate(client, token)
            assert (rest.status_code, rest.json()) == (_CONFLICT, {"detail": _ENV_CONFLICT})
            assert _mcp_rotate(client, token) == {"error": _ENV_CONFLICT, "code": _CONFLICT_CODE}
            # The conflict comes before argument validation, so an out-of-range grace is the conflict too.
            assert _mcp_rotate(client, token, grace_seconds=-1) == {"error": _ENV_CONFLICT, "code": _CONFLICT_CODE}

        assert _keys_json_bytes() == before
        assert _key_file_bytes() == key_file_before
        _assert_accepted(client, api_key)
        _assert_accepted(client, admin_key)


def test_grace_out_of_range_is_the_fixed_text_on_mcp_and_the_framework_422_on_rest(tmp_path, monkeypatch) -> None:
    """S32: no input echo; nothing is rotated; the bounds themselves are valid."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        monkeypatch.delenv(ENV_VAR, raising=False)
        before = _keys_json_bytes()
        key_file_before = _key_file_bytes()

        for out_of_range in (-1, _MAX_GRACE_SECONDS + 1):
            mcp = _mcp_rotate(client, api_key, grace_seconds=out_of_range)
            assert mcp == {"error": _INVALID_GRACE, "code": _VALIDATION_CODE}
            assert str(out_of_range) not in mcp["error"]

            rest = _rest_rotate(client, api_key, grace_seconds=out_of_range)
            assert rest.status_code == _UNPROCESSABLE, rest.text
            issues = rest.json()["detail"]
            assert any(issue["loc"] == ["body", "grace_seconds"] for issue in issues)

        assert _keys_json_bytes() == before
        assert _key_file_bytes() == key_file_before
        _assert_accepted(client, api_key)

        # Presence: both bounds are accepted, one on each interface.
        lower = _rest_rotate(client, api_key, grace_seconds=0)
        assert lower.status_code == _OK, lower.text
        upper = _mcp_rotate(client, lower.json()["token"], grace_seconds=_MAX_GRACE_SECONDS)
        _assert_body_shape(upper)


@contextmanager
def _rotating_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, str]]:
    """A real app whose env key is removed, so a rotation gets past the conflict."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        monkeypatch.delenv(ENV_VAR, raising=False)
        yield client, api_key


def _assert_same_failure(client: TestClient, token: str, detail: str) -> None:
    """REST (500) and MCP (``internal_error``) answer the one fixed *detail*, never the exception's text."""
    rest = _rest_rotate(client, token)
    assert (rest.status_code, rest.json()) == (_SERVER_ERROR, {"detail": detail})
    assert _mcp_rotate(client, token) == {"error": detail, "code": _INTERNAL_CODE}
    assert _LEAKED_PATH not in rest.text


def _unwritable_key_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, key_file_path: str) -> None:
    """S33: a key file whose directory is a file, or whose configured path is unusable, aborts the rotation."""
    with _rotating_app(tmp_path, monkeypatch) as (client, api_key):
        before = _keys_json_bytes()
        key_file_before = _key_file_bytes()
        monkeypatch.setenv("ARCHON_SEARCH_KEY_FILE", key_file_path)

        _assert_same_failure(client, api_key, _WRITE_FAILED)

        monkeypatch.delenv("ARCHON_SEARCH_KEY_FILE")
        assert _keys_json_bytes() == before
        assert _key_file_bytes() == key_file_before
        _assert_accepted(client, api_key)


def _blocking_file_key_path(tmp_path: Path) -> str:
    blocking_file = tmp_path / "not-a-directory"
    blocking_file.write_text("a file where the key file's directory would have to be")
    return str(blocking_file / ".search.env")


def _write_failure_blocking_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _unwritable_key_file(tmp_path, monkeypatch, key_file_path=_blocking_file_key_path(tmp_path))


def _write_failure_relative_key_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _unwritable_key_file(tmp_path, monkeypatch, key_file_path="relative/.search.env")


def _blank_current_default_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S33: a blank current default key is a server fault: the fixed text, nothing written."""
    with _rotating_app(tmp_path, monkeypatch) as (client, api_key):
        admin_key = _create_key(client, api_key, admin=True)["token"]
        before = _keys_json_bytes()
        key_file_before = _key_file_bytes()

        client.app.state.api_key = ""
        _assert_same_failure(client, admin_key, _BLANK_CURRENT_KEY)

        assert _keys_json_bytes() == before
        assert _key_file_bytes() == key_file_before


class _Collected(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@contextmanager
def _collect_errors(logger_name: str) -> Iterator[list[logging.LogRecord]]:
    """The ERROR records *logger_name* emits inside the block (the real app's logging setup may swallow ``caplog``'s)."""
    logger = logging.getLogger(logger_name)
    handler = _Collected()
    previous_level = logger.level
    logger.setLevel(logging.ERROR)
    logger.addHandler(handler)
    try:
        yield handler.records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)


def _unexpected_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S33: the fixed text on both interfaces; the cause with its traceback is logged once per interface."""
    with _rotating_app(tmp_path, monkeypatch) as (client, api_key):
        before = _keys_json_bytes()
        key_file_before = _key_file_bytes()
        failure = OSError(f"cannot read {_LEAKED_PATH}")

        with (
            _collect_errors(_SERVICE_LOGGER) as records,
            patch.object(KeyStore, "verify_readable", side_effect=failure),
        ):
            _assert_same_failure(client, api_key, _ROTATE_FAILED)

        causes = [record for record in records if record.exc_info is not None and record.exc_info[1] is failure]
        assert len(causes) == 2
        assert _keys_json_bytes() == before
        assert _key_file_bytes() == key_file_before


def _unreadable_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S34: the sanitized text, never the parse error or the store path; keys.json and .search.env stay as they were."""
    with _rotating_app(tmp_path, monkeypatch) as (client, api_key):
        key_file_before = _key_file_bytes()
        keys_file = get_keys_file()
        keys_file.write_bytes(_CORRUPT_KEYS_JSON)

        _assert_same_failure(client, api_key, _UNREADABLE)

        assert keys_file.read_bytes() == _CORRUPT_KEYS_JSON
        assert str(keys_file) not in _rest_rotate(client, api_key).text
        assert _key_file_bytes() == key_file_before


def _incomplete_rotation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S33: the incomplete-rotation text on both; .search.env holds the new key, keys.json and the live key stay."""
    with _rotating_app(tmp_path, monkeypatch) as (client, api_key):
        before = _keys_json_bytes()
        key_file_before = _key_file_bytes()

        with patch.object(KeyStore, "record_rotation", side_effect=OSError(f"cannot write {_LEAKED_PATH}")):
            _assert_same_failure(client, api_key, _INCOMPLETE)

        assert _key_file_bytes() != key_file_before  # the new key is in .search.env, as the text says
        assert _keys_json_bytes() == before
        _assert_accepted(client, api_key)  # nothing was published: the live key is unchanged


@pytest.mark.parametrize(
    "scenario",
    [
        pytest.param(_write_failure_blocking_file, id="write-failure-blocking-file"),
        pytest.param(_write_failure_relative_key_file, id="write-failure-relative-key-file"),
        pytest.param(_blank_current_default_key, id="blank-current-default-key"),
        pytest.param(_unexpected_failure, id="unexpected-failure"),
        pytest.param(_unreadable_store, id="unreadable-store"),
        pytest.param(_incomplete_rotation, id="incomplete-rotation"),
    ],
)
def test_rotate_failures_answer_the_fixed_texts_on_rest_and_mcp_and_an_unreadable_store_is_the_fixed_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: Callable[[Path, pytest.MonkeyPatch], None],
) -> None:
    """S33, S34: each failure mode answers its one fixed text on REST and MCP, leaks no path, and writes only what its scenario allows."""
    scenario(tmp_path, monkeypatch)


def test_rotate_rest_body_equals_the_characterization_pin(tmp_path, monkeypatch) -> None:
    """S45: the REST body has the fields pinned here; MCP answers the same fields."""
    with make_real_app(tmp_path, monkeypatch, mcp_enabled=True) as (client, _cfg, api_key):
        conflict = _rest_rotate(client, api_key)
        assert (conflict.status_code, conflict.json()) == (_CONFLICT, {"detail": _ENV_CONFLICT})

        monkeypatch.delenv(ENV_VAR, raising=False)
        first = _rest_rotate(client, api_key)
        assert first.status_code == _OK, first.text
        first_body = first.json()
        _assert_body_shape(first_body)
        assert first_body["token"] != api_key
        assert first_body["old_key_id"] is None  # the auto-generated first key was never in keys.json
        assert first_body["old_key_status"] is None
        assert first_body["old_key_expires_at"] is None
        assert client.app.state.api_key == first_body["token"]

        second = _rest_rotate(client, first_body["token"], grace_seconds=0)
        assert second.status_code == _OK, second.text
        second_body = second.json()
        _assert_body_shape(second_body)
        _assert_retired_immediately(second_body, first_body["new_key_id"])
        assert client.get("/keys", headers=_bearer(first_body["token"])).status_code == _UNAUTHORIZED

        mcp_body = _mcp_rotate(client, second_body["token"], grace_seconds=0)
        _assert_body_shape(mcp_body)
        _assert_retired_immediately(mcp_body, second_body["new_key_id"])
