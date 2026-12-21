"""Smoke tests for ``archon-search key create --admin`` as a real subprocess against the real smoke server (07-KEYS T-3, S2, S3).

An admin key is server-wide and the smoke server is shared by the whole session, so every key a test here creates is
revoked in a ``finally`` teardown, and the teardown checks that the revoked token then answers ``401``. The smoke
default key issues every key under test (``_create_command`` passes it as ``--api-key``) and performs the teardown
revoke through REST; a key under test never revokes anything. Labels are unique per run so a teardown revokes only
what its own test issued; no test here revokes or rotates the default key itself.
"""

from __future__ import annotations

import os
import signal
import subprocess
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from http import HTTPStatus

import httpx
import pytest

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
                failures.append(f"a revoked admin key is still accepted: {refused.status_code}")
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
