"""E2e: `key revoke` confirmation prompt against a real server (Backlog 070).

Full flow: issue a labelled key via POST /keys, then drive the CLI `revoke`
command interactively (typing `y`) through the in-process bridge, which sends both the pre-flight GET /keys
label lookup and the DELETE /keys/{id} to the real app. Asserts the
human-readable label is shown in the prompt and the key ends up revoked.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests._cli_testclient_bridge import cli_against_app, simulated_terminal_stdin
from tests.integration.conftest import make_real_app

pytestmark = pytest.mark.integration


def test_e2e_revoke_prompt_shows_label_and_revokes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        from archon_search.cli.key_cmd import key_cmd

        # Step 1 — issue a labelled managed key.
        created = client.post(
            "/keys",
            json={"namespace": "default", "label": "production-webhook"},
            headers={"Authorization": f"Bearer {api_key}"},
        )
        assert created.status_code == 201, created.text
        key_id = created.json()["id"]

        # Step 2 — run the CLI revoke interactively, answering "y".
        with cli_against_app(client, api_key, monkeypatch) as cli, simulated_terminal_stdin():
            result = cli.invoke(key_cmd, ["revoke", key_id], input="y\n")

        assert result.exit_code == 0, result.output
        # The prompt showed the human-readable label and the id.
        assert "production-webhook" in result.output
        assert key_id in result.output

        # Step 3 — the key is revoked on the server.
        listed = client.get(
            "/keys",
            params={"status": "revoked"},
            headers={"Authorization": f"Bearer {api_key}"},
        )
        revoked_ids = [k["id"] for k in listed.json()["keys"]]
        assert key_id in revoked_ids, listed.text


def test_e2e_revoke_prompt_declined_keeps_key_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        from archon_search.cli.key_cmd import key_cmd

        created = client.post(
            "/keys",
            json={"namespace": "default", "label": "keep-me"},
            headers={"Authorization": f"Bearer {api_key}"},
        )
        assert created.status_code == 201, created.text
        key_id = created.json()["id"]

        with cli_against_app(client, api_key, monkeypatch) as cli, simulated_terminal_stdin():
            result = cli.invoke(key_cmd, ["revoke", key_id], input="n\n")

        assert result.exit_code == 0, result.output
        assert "Aborted." in result.output

        # The key is still active on the server.
        listed = client.get(
            "/keys",
            params={"status": "active"},
            headers={"Authorization": f"Bearer {api_key}"},
        )
        active_ids = [k["id"] for k in listed.json()["keys"]]
        assert key_id in active_ids, listed.text


def test_e2e_revoke_piped_y_without_yes_fails_and_keeps_key_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S42: a `y` piped into a non-terminal stdin does not revoke; the key stays active on the real server."""
    with make_real_app(tmp_path, monkeypatch) as (client, _cfg, api_key):
        from archon_search.cli.key_cmd import key_cmd

        created = client.post(
            "/keys",
            json={"namespace": "default", "label": "piped"},
            headers={"Authorization": f"Bearer {api_key}"},
        )
        assert created.status_code == 201, created.text
        key_id = created.json()["id"]

        with cli_against_app(client, api_key, monkeypatch) as cli:
            result = cli.invoke(key_cmd, ["revoke", key_id], input="y\n")

        assert result.exit_code == 1, result.output
        assert "--yes" in result.stderr

        listed = client.get(
            "/keys",
            params={"status": "active"},
            headers={"Authorization": f"Bearer {api_key}"},
        )
        assert key_id in [k["id"] for k in listed.json()["keys"]], listed.text
