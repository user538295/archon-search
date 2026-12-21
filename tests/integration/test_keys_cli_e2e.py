"""``$(archon-search key create ...)`` yields the token only, proven in-process on the real app (07-KEYS T-3, S2, S3).

The CLI reaches the real app through ``cli_against_app``, with ``CliRunner`` keeping stdout and stderr apart as a shell
does: the token and a newline are the whole of stdout, everything else is on stderr, and the token a shell would capture
is a working credential for the next command.

The real-process counterpart is ``tests/smoke/test_keys.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from archon_search.cli.main import main
from tests._cli_testclient_bridge import cli_against_app
from tests.integration.conftest import make_real_app

pytestmark = pytest.mark.integration

_NAMESPACE_ADMIN = "e2e-admin"
_NAMESPACE_OTHER = "e2e-other"
_ADMIN_LABEL = "captured"
_STORE_TOKEN_WARNING = "WARNING: Store this token safely — it will not be shown again."
_ADMIN_KEY_NOTE = (
    "NOTE: an admin key manages keys in every namespace and runs the server-wide admin operations, "
    "whatever its --namespace; its searches and ingests stay in its own namespace."
)
_ADMIN_NO_EXPIRY_WARNING = (
    "WARNING: this admin key never expires; revoke it with `archon-search key revoke <id>` when the job is done."
)
_FUTURE_EXPIRY = "2999-01-01T00:00:00Z"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_e2e_in_process_cli_key_create_admin_streams_the_token_alone_on_stdout_and_the_metadata_on_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S2: stdout is the token and one newline; the metadata with ``admin: true`` and the note are on stderr after the token's banner."""
    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        other = client.post("/keys", json={"namespace": _NAMESPACE_OTHER}, headers=_auth(api_key))
        assert other.status_code == 201, other.text
        with cli_against_app(client, api_key, monkeypatch) as cli:
            created = cli.invoke(
                main, ["key", "create", "--namespace", _NAMESPACE_ADMIN, "--label", _ADMIN_LABEL, "--admin"]
            )
            # What `TOKEN=$(archon-search key create ...)` holds: stdout with its trailing newline stripped.
            captured = created.stdout.rstrip("\n")
            listed_with_captured = cli.invoke(main, ["key", "list", "--namespace", _NAMESPACE_OTHER], token=captured)

    assert created.exit_code == 0, created.output
    assert captured
    assert created.stdout == f"{captured}\n"
    assert captured.split() == [captured]
    assert captured not in created.stderr
    stderr_lines = created.stderr.splitlines()
    assert stderr_lines[0] == _STORE_TOKEN_WARNING
    assert "Key created:" in stderr_lines
    assert f"  namespace:  {_NAMESPACE_ADMIN}" in stderr_lines
    assert f"  label:      {_ADMIN_LABEL}" in stderr_lines
    assert "  admin:      true" in stderr_lines
    assert stderr_lines[-2:] == [_ADMIN_KEY_NOTE, _ADMIN_NO_EXPIRY_WARNING]

    # The captured token is an admin key: it lists a namespace other than its own, which a non-admin key may not.
    assert listed_with_captured.exit_code == 0, listed_with_captured.output
    assert f"id: {other.json()['id']}  namespace: {_NAMESPACE_OTHER}  admin: false  status: active" in listed_with_captured.stdout


@pytest.mark.parametrize(
    ("flags", "expected_stderr_tail"),
    [
        pytest.param(["--admin"], [_ADMIN_KEY_NOTE, _ADMIN_NO_EXPIRY_WARNING], id="admin-without-expires"),
        pytest.param(["--admin", "--expires", _FUTURE_EXPIRY], [_ADMIN_KEY_NOTE], id="admin-with-expires"),
        pytest.param([], [], id="not-admin"),
    ],
)
def test_e2e_in_process_cli_key_create_prints_the_admin_note_and_the_no_expiry_warning_after_the_token_by_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str], expected_stderr_tail: list[str]
) -> None:
    """S3: ``--admin`` prints the note and, without ``--expires``, the warning; without ``--admin`` neither; stdout is the token alone."""
    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key), cli_against_app(client, api_key, monkeypatch) as cli:
        created = cli.invoke(main, ["key", "create", "--namespace", _NAMESPACE_ADMIN, *flags])

    assert created.exit_code == 0, created.output
    token = created.stdout.rstrip("\n")
    assert token
    assert created.stdout == f"{token}\n"
    stderr_lines = created.stderr.splitlines()
    admin_texts = [line for line in stderr_lines if line.startswith(("NOTE:", "WARNING: this admin key"))]
    assert admin_texts == expected_stderr_tail
    if expected_stderr_tail:
        assert stderr_lines[-len(expected_stderr_tail) :] == expected_stderr_tail
