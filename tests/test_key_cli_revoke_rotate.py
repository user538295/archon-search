"""``key revoke`` and ``key rotate`` on module-level httpx calls: prompt, ``--json``, one-segment id, errors (07 FE-4)."""
from __future__ import annotations

import json
from contextlib import nullcontext
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

from archon_search.cli.key_cmd import key_cmd
from tests._cli_testclient_bridge import simulated_terminal_stdin

_API_KEY = "a" * 64
_TOKEN = "ef" * 32
_ENV = {"ARCHON_SEARCH_API_KEY": _API_KEY}
_KEY_ID = "key-1"
_REVOKED_BODY = {"id": _KEY_ID, "status": "revoked"}
_ROTATED_BODY = {
    "new_key_id": "key-new",
    "token": _TOKEN,
    "status": "active",
    "old_key_id": "key-old",
    "old_key_status": "active",
    "old_key_expires_at": "2026-06-23T12:01:00+00:00",
}
_PATCH_DELETE = "archon_search.cli.key_cmd.httpx.delete"
_PATCH_GET = "archon_search.cli.key_cmd.httpx.get"
_PATCH_POST = "archon_search.cli.key_cmd.httpx.post"


def _revoke(
    args: list[str], *, response: httpx.Response | None = None, input: str | None = None, terminal: bool = True
):
    """Run ``key revoke``; ``terminal`` simulates a terminal on stdin (``CliRunner`` input is otherwise a pipe)."""
    answer = httpx.Response(200, json=_REVOKED_BODY) if response is None else response
    with (
        patch(_PATCH_DELETE, return_value=answer) as delete,
        patch(_PATCH_GET, return_value=httpx.Response(200, json={"keys": [], "hidden_revoked_count": 0})) as get,
        simulated_terminal_stdin() if terminal else nullcontext(),
    ):
        result = CliRunner().invoke(key_cmd, ["revoke", *args], env=_ENV, input=input, catch_exceptions=False)
    return result, delete, get


def _rotate(args: list[str], response: httpx.Response | None = None):
    answer = httpx.Response(200, json=_ROTATED_BODY) if response is None else response
    with patch(_PATCH_POST, return_value=answer) as post:
        result = CliRunner().invoke(key_cmd, ["rotate", *args], env=_ENV, catch_exceptions=False)
    return result, post


def test_revoke_prompts_and_prints_key_revoked_after_yes_and_aborts_on_no_with_exit_0():
    accepted, delete, _ = _revoke([_KEY_ID], input="y\n")
    declined, declined_delete, _ = _revoke([_KEY_ID], input="n\n")

    assert accepted.exit_code == 0
    assert f"Revoke key {_KEY_ID}? This cannot be undone." in accepted.stdout
    assert accepted.stdout.endswith(f"Key {_KEY_ID} revoked.\n")
    assert delete.call_args.args == (f"http://localhost:8765/keys/{_KEY_ID}",)
    assert delete.call_args.kwargs["headers"] == {"Authorization": f"Bearer {_API_KEY}"}
    assert declined.exit_code == 0
    assert declined.stdout.endswith("Aborted.\n")
    assert declined_delete.call_count == 0


@pytest.mark.parametrize("piped", ["", "y\n"], ids=["empty-stdin", "piped-y"])
def test_revoke_with_piped_stdin_and_without_yes_fails_exit_1_with_a_yes_hint_and_revokes_nothing(piped):
    result, delete, get = _revoke([_KEY_ID], input=piped, terminal=False)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == "Error: stdin is not a terminal; pass --yes to revoke without a prompt.\n"
    assert delete.call_count == 0
    assert get.call_count == 0


def test_revoke_json_prints_the_body_only_and_the_prompt_and_aborted_go_to_stderr():
    accepted, _, _ = _revoke([_KEY_ID, "--json"], input="y\n")
    declined, delete, _ = _revoke([_KEY_ID, "--json"], input="n\n")
    skipped, _, get = _revoke([_KEY_ID, "--json", "--yes"])

    assert accepted.stdout == json.dumps(_REVOKED_BODY, indent=2, sort_keys=True) + "\n"
    assert f"Revoke key {_KEY_ID}?" in accepted.stderr
    assert "revoked." not in accepted.stdout
    assert declined.stdout == ""
    assert declined.stderr.endswith("Aborted.\n")
    assert delete.call_count == 0
    assert skipped.stdout == accepted.stdout
    assert skipped.stderr == ""
    assert get.call_count == 0


@pytest.mark.parametrize(
    ("key_id", "segment"),
    [
        ("../collections/x", "%2E%2E%2Fcollections%2Fx"),
        ("a/b", "a%2Fb"),
        ("a?b#c", "a%3Fb%23c"),
        ("..", "%2E%2E"),
        (".", "%2E"),
        ("k.1", "k%2E1"),
    ],
)
def test_revoke_key_id_is_one_percent_encoded_segment_for_slash_question_hash_and_dots_only_ids(key_id, segment):
    result, delete, _ = _revoke([key_id, "--yes"])

    assert result.exit_code == 0, result.stderr
    assert delete.call_args.args == (f"http://localhost:8765/keys/{segment}",)
    assert result.stdout == f"Key {key_id} revoked.\n"


def test_revoke_empty_id_exits_1_with_a_message():
    result, delete, get = _revoke([""], input="y\n")

    assert result.exit_code == 1
    assert result.stderr == "Error: the key id cannot be empty.\n"
    assert result.stdout == ""
    assert delete.call_count == 0
    assert get.call_count == 0


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (409, {"detail": "The current default key cannot be revoked; run `key rotate`."}, "Error: The current default key"),
        (404, {"detail": "Key not found: 'k'"}, "Error: Key not found: 'k'"),
        (403, {"detail": "admin required"}, "Error: admin required"),
        (401, None, "the server rejected the API key"),
    ],
)
@pytest.mark.parametrize("command", ["revoke", "rotate"])
def test_revoke_and_rotate_server_errors_print_error_detail_exit_1(command, status, body, expected):
    response = httpx.Response(status, json=body) if body is not None else httpx.Response(status)

    if command == "revoke":
        result, _, _ = _revoke([_KEY_ID, "--yes"], response=response)
    else:
        result, _ = _rotate([], response)

    assert result.exit_code == 1
    assert expected in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("command", ["revoke", "rotate"])
def test_revoke_and_rotate_refused_connection_prints_the_shared_message_exit_1(command):
    target = _PATCH_DELETE if command == "revoke" else _PATCH_POST
    args = ["revoke", _KEY_ID, "--yes"] if command == "revoke" else ["rotate"]

    with (
        patch(target, side_effect=httpx.ConnectError("refused")),
        patch("archon_search.cli._helpers._server_connect_fail_msg", return_value="server not running"),
    ):
        result = CliRunner().invoke(key_cmd, args, env=_ENV, catch_exceptions=False)

    assert result.exit_code == 1
    assert "server not running" in result.stderr
    assert result.stdout == ""


def test_rotate_json_prints_the_body_only_and_the_grace_option_is_parsed():
    result, post = _rotate(["--json", "--grace", "2h"])

    assert result.exit_code == 0, result.stderr
    assert result.stdout == json.dumps(_ROTATED_BODY, indent=2, sort_keys=True) + "\n"
    assert json.loads(result.stdout)["token"] == _TOKEN
    assert "Store this token safely" in result.stderr
    assert _TOKEN not in result.stderr
    assert "Key rotated" not in result.stderr
    assert post.call_args.kwargs["json"] == {"grace_seconds": 2 * 3600}
    assert post.call_args.args == ("http://localhost:8765/keys/rotate",)


def test_rotate_prints_the_token_alone_on_stdout_and_the_metadata_on_stderr():
    result, _ = _rotate([])

    assert result.stdout == f"{_TOKEN}\n"
    assert "new_key_id: key-new" in result.stderr
    assert "old_key_id: key-old" in result.stderr
    assert "old_key_status: active" in result.stderr
    assert "old_key_expires_at: 2026-06-23T12:01:00+00:00" in result.stderr
    assert _TOKEN not in result.stderr


@pytest.mark.parametrize(
    "body",
    [
        {k: v for k, v in _ROTATED_BODY.items() if k != "token"},
        {**_ROTATED_BODY, "token": ""},
        {**_ROTATED_BODY, "token": 7},
        [_ROTATED_BODY],
    ],
)
@pytest.mark.parametrize("flag", [[], ["--json"]])
def test_rotate_without_a_text_token_in_the_answer_prints_unexpected_response_exit_1(body, flag):
    result, _ = _rotate(flag, httpx.Response(200, json=body))

    assert result.exit_code == 1
    assert "Error: server returned unexpected response" in result.stderr
    assert result.stdout == ""
    assert "Key rotated" not in result.stderr


def test_rotate_cleans_control_characters_in_the_metadata():
    body = {**_ROTATED_BODY, "new_key_id": "k\nforged: yes", "old_key_id": "o\x1b[31m"}
    result, _ = _rotate([], httpx.Response(200, json=body))

    assert "new_key_id: k forged: yes" in result.stderr
    assert "\x1b" not in result.stderr
