"""Smoke tests for the ``archon-search key`` CLI as a real subprocess against the real smoke server (07-KEYS T-3, T-6).

T-3 (S2, S3): ``key create --admin`` streams the token alone on stdout. T-6 (S26, S31): a key issued over REST is revoked
through the CLI and its token then answers ``401``, and a rotate answers the env-key conflict on REST, MCP and the CLI.

An admin key is server-wide and the smoke server is shared by the whole session, so every key a test here creates is
revoked in a ``finally`` teardown, and the teardown checks that the revoked token then answers ``401``. The smoke
default key issues every key under test (the CLI ``create`` passes it as ``--api-key``, the REST issue sends it as the
bearer) and performs the teardown revoke through REST; a key under test never revokes anything. Labels are unique per
run so a teardown revokes only what its own test issued; no test here revokes or rotates the default key itself
(the smoke server runs with ``ARCHON_SEARCH_API_KEY`` set, so a rotate is refused and changes nothing).
"""

from __future__ import annotations

import gc
import os
import signal
import subprocess
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from http import HTTPStatus

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from archon_search.constants import CLI_ROUTE_REQUEST_TIMEOUT_SECONDS
from tests.smoke.conftest import SmokeServer

pytestmark = pytest.mark.xdist_group("smoke_e2e")

_CLI_RUN_TIMEOUT_S = 120
_HTTP_TIMEOUT_S = 30.0
_KEYS_PATH = "/keys"
_NAMESPACE = "smoke-keys"
_FOREIGN_NAMESPACE = "default"
_LONG_EXPIRY = "1d"
# Wire texts, spelled out so a change to them fails the test.
_STORE_TOKEN_WARNING = "WARNING: Store this token safely — it will not be shown again."
_ADMIN_KEY_NOTE = (
    "NOTE: an admin key manages keys in every namespace and runs the server-wide admin operations, "
    "whatever its --namespace; its searches and ingests stay in its own namespace."
)
_ADMIN_NO_EXPIRY_WARNING = (
    "WARNING: this admin key never expires; revoke it with `archon-search key revoke <id>` when the job is done."
)


def _run_cli(command: list[str], *, timeout: float) -> subprocess.CompletedProcess[str]:
    """Run *command* and wait; on a timeout kill the whole process group (``uv run`` starts the CLI as a child)."""
    with subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            raise
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def _create_command(server: SmokeServer, label: str, *flags: str) -> list[str]:
    return [
        "uv", "run", "archon-search", "key", "create",
        "--namespace", _NAMESPACE, "--label", label, "--api-url", server.base_url, "--api-key", server.api_key, *flags,
    ]  # fmt: skip


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _get_keys(server: SmokeServer, token: str, **params: str) -> httpx.Response:
    return httpx.get(f"{server.base_url}{_KEYS_PATH}", params=params, headers=_bearer(token), timeout=_HTTP_TIMEOUT_S)


def _unique_label(test_name: str) -> str:
    return f"{test_name}-{uuid.uuid4().hex[:8]}"


@contextmanager
def _keys_revoked_afterwards(server: SmokeServer, label_prefix: str) -> Iterator[list[str]]:
    """Yield a list the test fills with the tokens it issued; on exit revoke every key labelled ``label_prefix*``.

    The revoke goes through REST with the smoke default key. Every collected token must then answer ``401``. Every
    leftover key is revoked before anything is asserted: a failed revoke never stops the loop (a key would leak), and
    the failures are raised once, after the sweep.
    """
    tokens: list[str] = []
    try:
        yield tokens
    finally:
        failures: list[str] = []
        listed = _get_keys(server, server.api_key, namespace=_NAMESPACE, status="active")
        if listed.status_code != HTTPStatus.OK:
            failures.append(f"listing the keys to revoke answered {listed.status_code}: {listed.text}")
        else:
            leftovers = [
                record["id"] for record in listed.json()["keys"] if str(record.get("label", "")).startswith(label_prefix)
            ]
            for key_id in leftovers:
                revoked = httpx.delete(
                    f"{server.base_url}{_KEYS_PATH}/{key_id}", headers=_bearer(server.api_key), timeout=_HTTP_TIMEOUT_S
                )
                if revoked.status_code != HTTPStatus.OK:
                    failures.append(f"revoking {key_id} answered {revoked.status_code}: {revoked.text}")
        for token in tokens:
            refused = _get_keys(server, token)
            if refused.status_code != HTTPStatus.UNAUTHORIZED:
                failures.append(f"a revoked key is still accepted: {refused.status_code}")
        assert not failures, "; ".join(failures)


def test_e2e_cli_key_create_admin_streams_the_token_alone_on_stdout_and_its_teardown_revoke_makes_the_token_401(
    smoke_server: SmokeServer,
) -> None:
    """S2: stdout is the token and a newline, stderr holds ``admin: true`` and the server-wide note; the token is an admin key."""
    label = _unique_label("stream")
    with _keys_revoked_afterwards(smoke_server, label) as tokens:
        completed = _run_cli(_create_command(smoke_server, label, "--admin"), timeout=_CLI_RUN_TIMEOUT_S)
        assert completed.returncode == 0, completed.stderr
        token = completed.stdout.rstrip("\n")
        tokens.append(token)

        assert completed.stdout == f"{token}\n"
        assert token.strip() == token
        assert " " not in token
        assert token not in completed.stderr
        assert "admin:      true" in completed.stderr
        assert f"namespace:  {_NAMESPACE}" in completed.stderr
        assert f"label:      {label}" in completed.stderr
        assert _ADMIN_KEY_NOTE in completed.stderr
        # The token is an admin key: it lists a namespace that is not its own (a non-admin key would get ``403``).
        as_new_key = _get_keys(smoke_server, token, namespace=_FOREIGN_NAMESPACE)
        assert as_new_key.status_code == HTTPStatus.OK, as_new_key.text
        assert "keys" in as_new_key.json()
        # ...and it sees itself in its own namespace.
        own_namespace = _get_keys(smoke_server, token, namespace=_NAMESPACE)
        assert own_namespace.status_code == HTTPStatus.OK, own_namespace.text
        assert label in {record.get("label") for record in own_namespace.json()["keys"]}

    # The teardown has revoked it by now: the same token is refused.
    assert _get_keys(smoke_server, token).status_code == HTTPStatus.UNAUTHORIZED


def test_e2e_cli_key_create_admin_with_and_without_expires_prints_the_warning_only_without_it(
    smoke_server: SmokeServer,
) -> None:
    """S3: with ``--admin`` the note is always printed after the token, the no-expiry warning only without ``--expires``."""
    label = _unique_label("expiry")
    with _keys_revoked_afterwards(smoke_server, label) as tokens:
        without_expires = _run_cli(_create_command(smoke_server, f"{label}-open", "--admin"), timeout=_CLI_RUN_TIMEOUT_S)
        assert without_expires.returncode == 0, without_expires.stderr
        tokens.append(without_expires.stdout.strip())
        with_expires = _run_cli(
            _create_command(smoke_server, f"{label}-timed", "--admin", "--expires", _LONG_EXPIRY), timeout=_CLI_RUN_TIMEOUT_S
        )
        assert with_expires.returncode == 0, with_expires.stderr
        tokens.append(with_expires.stdout.strip())

        for completed in (without_expires, with_expires):
            assert completed.stdout == f"{completed.stdout.strip()}\n"
            assert completed.stdout.strip()
            assert _STORE_TOKEN_WARNING in completed.stderr
            assert _ADMIN_KEY_NOTE in completed.stderr
        assert _ADMIN_NO_EXPIRY_WARNING in without_expires.stderr
        assert without_expires.stderr.index(_ADMIN_KEY_NOTE) < without_expires.stderr.index(_ADMIN_NO_EXPIRY_WARNING)
        assert "expires_at:" not in without_expires.stderr
        assert "never expires" not in with_expires.stderr
        assert "expires_at: " in with_expires.stderr


# ---------------------------------------------------------------------------
# T-6 (S26, S31): the CLI revoke then ``401``, and the rotate conflict on all three interfaces, on the real server
# ---------------------------------------------------------------------------

_MCP_CALL_TIMEOUT_S = CLI_ROUTE_REQUEST_TIMEOUT_SECONDS
_CONFLICT_CODE = "conflict"
_ROTATE_PATH = "/keys/rotate"
_ENV_ROTATE_CONFLICT_TEXT = (
    "Cannot rotate: ARCHON_SEARCH_API_KEY env var is set; "
    "unset it first and restart the server to use managed key rotation."
)


def _key_command(server: SmokeServer, *args: str) -> list[str]:
    """``archon-search key <args>`` aimed at *server* with its default key."""
    return [
        "uv", "run", "archon-search", "key", *args, "--api-url", server.base_url, "--api-key", server.api_key,
    ]  # fmt: skip


def _issue_throwaway_key(server: SmokeServer, label: str) -> tuple[str, str]:
    """Issue a plain (non-admin) key through REST with the smoke default key and return ``(key_id, raw_token)``."""
    created = httpx.post(
        f"{server.base_url}{_KEYS_PATH}",
        json={"namespace": _NAMESPACE, "label": label},
        headers=_bearer(server.api_key),
        timeout=_HTTP_TIMEOUT_S,
    )
    assert created.status_code == HTTPStatus.CREATED, created.text
    body = created.json()
    return body["id"], body["token"]


def test_e2e_cli_key_revoke_then_a_rest_call_with_the_revoked_token_is_401(smoke_server: SmokeServer) -> None:
    """S26: the CLI revokes a throwaway key on a real server; the very next REST call with its token is ``401``."""
    label = _unique_label("cli-revoke")
    with _keys_revoked_afterwards(smoke_server, label) as tokens:
        key_id, token = _issue_throwaway_key(smoke_server, label)
        tokens.append(token)
        # Presence anchor: the key works before the revoke, so the 401 below is the revoke's doing.
        before = _get_keys(smoke_server, token, namespace=_NAMESPACE)
        assert before.status_code == HTTPStatus.OK, before.text
        assert label in {record.get("label") for record in before.json()["keys"]}

        revoked = _run_cli(_key_command(smoke_server, "revoke", key_id, "--yes"), timeout=_CLI_RUN_TIMEOUT_S)
        assert revoked.returncode == 0, revoked.stderr
        assert revoked.stdout == f"Key {key_id} revoked.\n"

        after = _get_keys(smoke_server, token, namespace=_NAMESPACE)
        assert after.status_code == HTTPStatus.UNAUTHORIZED, after.text
        # The default key is untouched and the record is revoked, not removed.
        listed = _get_keys(smoke_server, smoke_server.api_key, namespace=_NAMESPACE, status="revoked")
        assert listed.status_code == HTTPStatus.OK, listed.text
        assert key_id in {record["id"] for record in listed.json()["keys"]}


async def _mcp_rotate(server: SmokeServer) -> dict[str, object]:
    transport = StreamableHttpTransport(f"{server.base_url}/mcp/", headers=_bearer(server.api_key))
    async with Client(transport, timeout=_MCP_CALL_TIMEOUT_S, init_timeout=_MCP_CALL_TIMEOUT_S) as mcp:
        result = await mcp.call_tool("rotate_key", {"grace_seconds": 0}, raise_on_error=False)
    gc.collect()
    payload = result.structured_content
    assert payload is not None, result
    return payload


async def test_e2e_rotate_with_the_env_key_set_answers_the_conflict_on_rest_mcp_and_the_cli(
    smoke_server: SmokeServer,
) -> None:
    """S31: the smoke server runs with ``ARCHON_SEARCH_API_KEY`` set, so a rotate is the one conflict on all three; nothing rotates."""
    keys_before = _get_keys(smoke_server, smoke_server.api_key, namespace=_FOREIGN_NAMESPACE, status="all")
    assert keys_before.status_code == HTTPStatus.OK, keys_before.text

    async with httpx.AsyncClient(base_url=smoke_server.base_url, timeout=_HTTP_TIMEOUT_S) as http:
        rest = await http.post(_ROTATE_PATH, json={"grace_seconds": 0}, headers=_bearer(smoke_server.api_key))
    assert (rest.status_code, rest.json()) == (HTTPStatus.CONFLICT, {"detail": _ENV_ROTATE_CONFLICT_TEXT})

    mcp = await _mcp_rotate(smoke_server)
    assert mcp == {"error": _ENV_ROTATE_CONFLICT_TEXT, "code": _CONFLICT_CODE}

    cli = _run_cli(_key_command(smoke_server, "rotate"), timeout=_CLI_RUN_TIMEOUT_S)
    assert cli.returncode == 1, cli.stderr
    assert cli.stdout == ""
    assert cli.stderr == f"Error: {_ENV_ROTATE_CONFLICT_TEXT}\n"

    # Nothing was rotated or revoked: the default key still answers and the key records are unchanged.
    keys_after = _get_keys(smoke_server, smoke_server.api_key, namespace=_FOREIGN_NAMESPACE, status="all")
    assert keys_after.status_code == HTTPStatus.OK, keys_after.text
    assert keys_after.json() == keys_before.json()
