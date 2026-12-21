"""``key create`` and ``key list`` on module-level httpx calls: admin flag, notes, ``--json``, errors (07 FE-2)."""
from __future__ import annotations

import json
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

from archon_search.cli.key_cmd import key_cmd

_API_KEY = "a" * 64
_TOKEN = "cd" * 32
_ENV = {"ARCHON_SEARCH_API_KEY": _API_KEY}
_NOTE_FRAGMENT = "an admin key manages keys in every namespace and runs the server-wide admin operations"
_NO_EXPIRY_FRAGMENT = "this admin key never expires; revoke it with `archon-search key revoke <id>`"
_CREATED_BODY = {
    "id": "key-1",
    "token": _TOKEN,
    "namespace": "ops",
    "label": None,
    "created_at": "2026-01-01T00:00:00Z",
    "expires_at": None,
    "status": "active",
    "admin": True,
}


def _create(args: list[str], body: dict | None = None):
    response = httpx.Response(201, json=_CREATED_BODY if body is None else body)
    with patch("archon_search.cli.key_cmd.httpx.post", return_value=response) as post:
        result = CliRunner().invoke(
            key_cmd, ["create", "--namespace", "ops", *args], env=_ENV, catch_exceptions=False
        )
    return result, post


def _list(args: list[str], response: httpx.Response):
    with patch("archon_search.cli.key_cmd.httpx.get", return_value=response) as get:
        result = CliRunner().invoke(key_cmd, ["list", *args], env=_ENV, catch_exceptions=False)
    return result, get


def test_create_admin_sends_admin_true_prints_the_token_alone_on_stdout_and_the_metadata_with_admin_on_stderr():
    result, post = _create(["--admin"])

    assert result.exit_code == 0, result.stderr
    assert post.call_args.kwargs["json"] == {"namespace": "ops", "admin": True}
    assert result.stdout == f"{_TOKEN}\n"
    assert "admin:      true" in result.stderr
    assert "id:         key-1" in result.stderr
    assert _TOKEN not in result.stderr


def test_create_admin_prints_the_server_wide_note_always_and_the_no_expiry_warning_only_without_expires():
    bare, _ = _create(["--admin"])
    expiring, post = _create(["--admin", "--expires", "30d"])

    assert _NOTE_FRAGMENT in bare.stderr
    assert _NO_EXPIRY_FRAGMENT in bare.stderr
    assert bare.stderr.index(_NOTE_FRAGMENT) < bare.stderr.index(_NO_EXPIRY_FRAGMENT)
    assert bare.stdout == expiring.stdout == f"{_TOKEN}\n"
    # C7: the note and the warning come after the token (``output`` interleaves stdout and stderr in print order).
    assert bare.output.index(_TOKEN) < bare.output.index(_NOTE_FRAGMENT) < bare.output.index(_NO_EXPIRY_FRAGMENT)
    assert expiring.output.index(_TOKEN) < expiring.output.index(_NOTE_FRAGMENT)
    assert _NOTE_FRAGMENT in expiring.stderr
    assert _NO_EXPIRY_FRAGMENT not in expiring.stderr
    assert post.call_args.kwargs["json"]["expires_at"] is not None


def test_create_without_admin_prints_neither_note_nor_warning():
    result, post = _create([], {**_CREATED_BODY, "admin": False})

    assert "admin" not in post.call_args.kwargs["json"]
    assert _NOTE_FRAGMENT not in result.stderr
    assert _NO_EXPIRY_FRAGMENT not in result.stderr
    assert "admin:      false" in result.stderr
    assert result.stdout == f"{_TOKEN}\n"


def test_create_json_prints_only_the_rest_body_with_the_token_inside_and_the_banner_on_stderr():
    result, _ = _create(["--admin", "--json"])

    assert json.loads(result.stdout) == _CREATED_BODY
    assert result.stdout == json.dumps(_CREATED_BODY, indent=2, sort_keys=True) + "\n"
    assert "Store this token safely" in result.stderr
    assert _NOTE_FRAGMENT in result.stderr
    assert _TOKEN not in result.stderr
    assert result.output.index(_TOKEN) < result.output.index(_NOTE_FRAGMENT)


def test_create_prints_the_admin_line_only_from_the_servers_answer():
    omitted, _ = _create(["--admin"], {k: v for k, v in _CREATED_BODY.items() if k != "admin"})
    refused, _ = _create(["--admin"], {**_CREATED_BODY, "admin": False})

    assert omitted.exit_code == refused.exit_code == 0
    assert "admin:" not in omitted.stderr
    assert "admin:      false" in refused.stderr


@pytest.mark.parametrize(
    "body",
    [
        {k: v for k, v in _CREATED_BODY.items() if k != "token"},
        {**_CREATED_BODY, "token": ""},
        {**_CREATED_BODY, "token": 7},
        [_CREATED_BODY],
    ],
)
@pytest.mark.parametrize("flag", [[], ["--json"]])
def test_create_without_a_text_token_in_the_answer_prints_unexpected_response_exit_1(body, flag):
    result, _ = _create(flag, body)

    assert result.exit_code == 1
    assert "Error: server returned unexpected response" in result.stderr
    assert result.stdout == ""
    assert "Key created" not in result.stderr


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, text=f"upstream said {_TOKEN}"),
        httpx.Response(401, text=f"rejected {_TOKEN}"),
        httpx.Response(422, json={"token": _TOKEN}),
    ],
)
def test_create_failure_without_a_detail_prints_the_status_only_never_the_body(response):
    with patch("archon_search.cli.key_cmd.httpx.post", return_value=response):
        result = CliRunner().invoke(
            key_cmd, ["create", "--namespace", "ops"], env=_ENV, catch_exceptions=False
        )

    assert result.exit_code == 1
    assert _TOKEN not in result.output
    assert "Error: " in result.stderr
    assert result.stdout == ""


def test_create_failure_without_a_detail_names_the_status():
    response = httpx.Response(500, text=f"upstream said {_TOKEN}")
    with patch("archon_search.cli.key_cmd.httpx.post", return_value=response):
        result = CliRunner().invoke(
            key_cmd, ["create", "--namespace", "ops"], env=_ENV, catch_exceptions=False
        )

    assert "the server answered 500 without an error message" in result.stderr


@pytest.mark.parametrize(
    "body",
    [
        {"hidden_revoked_count": 0},
        {"keys": {"id": "k"}, "hidden_revoked_count": 0},
        {"keys": ["k"], "hidden_revoked_count": 0},
        {"keys": [], "hidden_revoked_count": "3"},
        {"keys": [], "hidden_revoked_count": True},
        {"keys": [], "hidden_revoked_count": None},
        ["k"],
    ],
)
@pytest.mark.parametrize("flag", [[], ["--json"]])
def test_list_with_a_malformed_answer_prints_unexpected_response_exit_1(body, flag):
    result, _ = _list(flag, httpx.Response(200, json=body))

    assert result.exit_code == 1
    assert "Error: server returned unexpected response" in result.stderr
    assert result.stdout == ""


def test_list_shows_the_admin_flag_status_expiry_the_hidden_revoked_hint_and_no_keys_found():
    body = {
        "keys": [
            {
                "id": "k-admin",
                "namespace": "default",
                "label": "ci",
                "created_at": "2026-01-01T00:00:00Z",
                "expires_at": "2026-02-01T00:00:00Z",
                "status": "active",
                "admin": True,
            },
            {
                "id": None,
                "namespace": "toml-ns",
                "label": None,
                "created_at": "2026-01-01T00:00:00Z",
                "expires_at": None,
                "status": "active",
                "admin": False,
            },
        ],
        "hidden_revoked_count": 3,
    }
    result, _ = _list([], httpx.Response(200, json=body))
    empty, _ = _list([], httpx.Response(200, json={"keys": [], "hidden_revoked_count": 0}))

    rows = result.stdout.splitlines()
    assert "id: k-admin  namespace: default  admin: true  status: active" in rows[0]
    assert "label: ci  expires_at: 2026-02-01T00:00:00Z" in rows[0]
    assert rows[1].startswith("id: null  namespace: toml-ns  admin: false")
    assert "(3 revoked key(s) hidden" in result.stdout
    assert empty.stdout == "No keys found.\n"


def test_list_json_prints_only_the_rest_body_indent_2_sorted_keys():
    body = {"keys": [{"id": "k", "status": "active", "admin": False}], "hidden_revoked_count": 1}
    result, get = _list(["--status", "all", "--namespace", "ops", "--json"], httpx.Response(200, json=body))

    assert result.stdout == json.dumps(body, indent=2, sort_keys=True) + "\n"
    assert get.call_args.kwargs["params"] == {"status": "all", "namespace": "ops"}


def test_list_cleans_control_characters_in_label_and_namespace():
    body = {
        "keys": [
            {
                "id": "k",
                "namespace": "ns\nid: forged",
                "label": "a\x1b[31mred",
                "created_at": "2026-01-01T00:00:00Z",
                "status": "active",
                "admin": False,
            }
        ],
        "hidden_revoked_count": 0,
    }
    result, _ = _list([], httpx.Response(200, json=body))

    assert len(result.stdout.splitlines()) == 1
    assert "\x1b" not in result.stdout
    assert "namespace: ns id: forged" in result.stdout


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (401, None, "the server rejected the API key"),
        (403, {"detail": "admin required"}, "Error: admin required"),
        (404, {"detail": "not found"}, "Error: not found"),
        (500, {"detail": "boom\x1b[0m"}, "Error: boom [0m"),
    ],
)
@pytest.mark.parametrize("command", ["create", "list"])
def test_create_and_list_server_errors_and_a_refused_connection_print_error_detail_exit_1(
    command, status, body, expected
):
    response = httpx.Response(status, json=body) if body is not None else httpx.Response(status)
    args = ["create", "--namespace", "ops"] if command == "create" else ["list"]
    target = "post" if command == "create" else "get"

    with patch(f"archon_search.cli.key_cmd.httpx.{target}", return_value=response):
        result = CliRunner().invoke(key_cmd, args, env=_ENV, catch_exceptions=False)

    assert result.exit_code == 1
    assert expected in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("command", ["create", "list"])
def test_a_refused_connection_prints_the_shared_message_exit_1(command):
    args = ["create", "--namespace", "ops"] if command == "create" else ["list"]
    target = "post" if command == "create" else "get"

    with (
        patch(f"archon_search.cli.key_cmd.httpx.{target}", side_effect=httpx.ConnectError("refused")),
        patch("archon_search.cli._helpers._server_connect_fail_msg", return_value="server not running"),
    ):
        result = CliRunner().invoke(key_cmd, args, env=_ENV, catch_exceptions=False)

    assert result.exit_code == 1
    assert "server not running" in result.stderr
    assert result.stdout == ""
