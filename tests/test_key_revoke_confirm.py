"""Tests for the `key revoke` confirmation prompt (Backlog 070).

Behavior under test:
- `key revoke <id>` prompts before deleting; the prompt shows the key's label
  (fetched via a best-effort GET /keys) when available.
- Declining (`n`) or pressing Enter cancels with exit code 0 and no DELETE.
- Accepting (`y`) sends DELETE /keys/{id}.
- `--yes` / `-y` skips both the prompt AND the pre-flight label lookup.
- Label lookup is best-effort: a missing key, missing label, non-200, or
  network error falls back to prompting with the raw ID (revoke still proceeds).
- Stdin that is not a terminal, without `--yes`, fails with exit 1 and revokes nothing, even when a `y` is piped (S42).
- The prompt tests simulate a terminal on stdin; `CliRunner` input is otherwise a pipe.

The command calls the module-level ``httpx.get`` / ``httpx.delete`` of ``archon_search.cli.key_cmd``; the tests patch those.
"""
from __future__ import annotations

from contextlib import nullcontext
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

from tests._cli_testclient_bridge import simulated_terminal_stdin

_API_KEY = "b" * 64
_KEY_ID = "abc-def-123"


def _list_response(keys: list[dict]) -> httpx.Response:
    return httpx.Response(200, json={"keys": keys, "hidden_revoked_count": 0})


def _delete_response() -> httpx.Response:
    return httpx.Response(200, json={"id": _KEY_ID, "status": "revoked"})


def _run(args, *, get=None, delete=None, get_side_effect=None, input=None, terminal=True):
    """Invoke the key CLI with the module-level httpx calls patched. Returns (result, get_mock, delete_mock).

    ``terminal`` simulates a terminal on stdin; ``False`` leaves ``CliRunner``'s piped stdin.
    """
    from archon_search.cli.key_cmd import key_cmd

    with (
        patch(
            "archon_search.cli.key_cmd.httpx.get",
            return_value=get,
            side_effect=get_side_effect,
        ) as get_mock,
        patch("archon_search.cli.key_cmd.httpx.delete", return_value=delete) as delete_mock,
        simulated_terminal_stdin() if terminal else nullcontext(),
    ):
        result = CliRunner().invoke(
            key_cmd,
            args,
            env={"ARCHON_SEARCH_API_KEY": _API_KEY},
            input=input,
        )
    return result, get_mock, delete_mock


# ---------------------------------------------------------------------------
# Prompt fires; label displayed
# ---------------------------------------------------------------------------


def test_revoke_prompts_with_label_and_accepts():
    """`y` at the prompt sends DELETE; the prompt shows the label and id."""
    result, _get, delete = _run(
        ["revoke", _KEY_ID],
        get=_list_response([{"id": _KEY_ID, "label": "production-webhook"}]),
        delete=_delete_response(),
        input="y\n",
    )
    assert result.exit_code == 0, result.output
    assert delete.call_count == 1
    assert "production-webhook" in result.stdout
    assert _KEY_ID in result.stdout
    assert f"Key {_KEY_ID} revoked." in result.stdout


def test_revoke_decline_aborts_cleanly_no_delete():
    """`n` at the prompt cancels: exit 0, no DELETE sent."""
    result, _get, delete = _run(
        ["revoke", _KEY_ID],
        get=_list_response([{"id": _KEY_ID, "label": "production-webhook"}]),
        delete=_delete_response(),
        input="n\n",
    )
    assert result.exit_code == 0, result.output
    assert delete.call_count == 0
    assert "Aborted." in result.stdout


def test_revoke_enter_defaults_to_no():
    """Pressing Enter (empty) accepts the default No: exit 0, no DELETE."""
    result, _get, delete = _run(
        ["revoke", _KEY_ID],
        get=_list_response([{"id": _KEY_ID, "label": "production-webhook"}]),
        delete=_delete_response(),
        input="\n",
    )
    assert result.exit_code == 0, result.output
    assert delete.call_count == 0


# ---------------------------------------------------------------------------
# --yes / -y skips prompt AND lookup
# ---------------------------------------------------------------------------


def test_revoke_yes_flag_skips_prompt_and_lookup():
    """`--yes` sends DELETE without prompting and without the label lookup."""
    result, get, delete = _run(
        ["revoke", _KEY_ID, "--yes"],
        delete=_delete_response(),
    )
    assert result.exit_code == 0, result.output
    assert get.call_count == 0, "lookup must be skipped with --yes"
    assert delete.call_count == 1


def test_revoke_short_y_flag_skips_prompt():
    """`-y` behaves like `--yes`."""
    result, get, delete = _run(
        ["revoke", _KEY_ID, "-y"],
        delete=_delete_response(),
    )
    assert result.exit_code == 0, result.output
    assert get.call_count == 0
    assert delete.call_count == 1


# ---------------------------------------------------------------------------
# Fallbacks: prompt with raw id when label unavailable
# ---------------------------------------------------------------------------


def test_revoke_fallback_when_key_has_no_label():
    """A key with label=None prompts with the raw id (no quoted label)."""
    result, _get, delete = _run(
        ["revoke", _KEY_ID],
        get=_list_response([{"id": _KEY_ID, "label": None}]),
        delete=_delete_response(),
        input="y\n",
    )
    assert result.exit_code == 0, result.output
    assert delete.call_count == 1
    assert '"' not in result.output.split("\n")[0], result.output
    assert result.stderr == ""


def test_revoke_fallback_when_key_not_in_list():
    """An id absent from GET /keys prompts with the raw id; revoke still proceeds."""
    result, _get, delete = _run(
        ["revoke", _KEY_ID],
        get=_list_response([{"id": "other-id", "label": "something"}]),
        delete=_delete_response(),
        input="y\n",
    )
    assert result.exit_code == 0, result.output
    assert delete.call_count == 1
    assert "something" not in result.output


def test_revoke_fallback_when_lookup_returns_non_200():
    """A non-200 from the lookup falls back to the raw-id prompt, silently."""
    result, _get, delete = _run(
        ["revoke", _KEY_ID],
        get=httpx.Response(500, text="boom"),
        delete=_delete_response(),
        input="y\n",
    )
    assert result.exit_code == 0, result.output
    assert delete.call_count == 1
    assert "boom" not in result.output
    assert result.stderr == ""


def test_revoke_fallback_when_lookup_raises():
    """A network error during lookup falls back to the raw-id prompt, silently."""
    result, _get, delete = _run(
        ["revoke", _KEY_ID],
        get_side_effect=httpx.ConnectError("down"),
        delete=_delete_response(),
        input="y\n",
    )
    assert result.exit_code == 0, result.output
    assert delete.call_count == 1
    assert result.stderr == ""


def test_revoke_lookup_requests_all_statuses():
    """The label lookup passes status=all so revoked keys are still found."""
    result, get, _delete = _run(
        ["revoke", _KEY_ID],
        get=_list_response([{"id": _KEY_ID, "label": "x"}]),
        delete=_delete_response(),
        input="y\n",
    )
    assert result.exit_code == 0, result.output
    params = get.call_args.kwargs.get("params") or {}
    assert params.get("status") == "all", f"expected status=all, got {params}"


# ---------------------------------------------------------------------------
# CI safety (S42): stdin that is not a terminal, without --yes, revokes nothing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("piped", ["", "y\n"], ids=["empty-stdin", "piped-y"])
def test_revoke_piped_stdin_without_yes_fails_exit_1_before_any_request(piped):
    """A pipe (even one carrying `y`) without --yes fails before the prompt, the lookup and the DELETE."""
    result, get, delete = _run(
        ["revoke", _KEY_ID],
        get=_list_response([{"id": _KEY_ID, "label": "x"}]),
        delete=_delete_response(),
        input=piped,
        terminal=False,
    )
    assert result.exit_code == 1
    assert "--yes" in result.stderr
    assert "Revoke key" not in result.output
    assert get.call_count == 0
    assert delete.call_count == 0


def test_revoke_piped_stdin_with_yes_flag_still_revokes():
    result, _get, delete = _run(["revoke", _KEY_ID, "--yes"], delete=_delete_response(), terminal=False)
    assert result.exit_code == 0, result.output
    assert delete.call_count == 1
