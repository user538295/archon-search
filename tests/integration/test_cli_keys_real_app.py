"""FE-3 (interface-parity 07-KEYS, S2, S3, S5, S8, S10-S13, S39-S41): ``archon-search key create`` and ``key list`` against the real app.

The real app is reached through ``cli_against_app`` (``tests/_cli_testclient_bridge.py``), so ``--json`` prints what
``POST /keys`` and ``GET /keys`` answer, with no port bound.
"""

from __future__ import annotations

import json
import secrets
from pathlib import Path

import pytest

from archon_search.cli._helpers import _BARE_401_MESSAGE
from archon_search.cli.main import main
from archon_search.key_manager import KEY_STORE_UNREADABLE_DETAIL, get_keys_file
from tests._cli_testclient_bridge import cli_against_app
from tests.integration.conftest import make_real_app

pytestmark = pytest.mark.integration

_NAMESPACE_A = "ns-a"
_NAMESPACE_B = "ns-b"
_CORRUPT_KEYS_JSON = b'[{"id": "k1", "token_hash": "abc", "namespace": "default", "created_at": "garbled"'


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _rest_create(client, token: str, namespace: str, **extra: object) -> dict:
    response = client.post("/keys", json={"namespace": namespace, **extra}, headers=_auth(token))
    assert response.status_code == 201, response.text
    return response.json()


def _stored_key_ids(client, token: str) -> set[str]:
    response = client.get("/keys", params={"status": "all"}, headers=_auth(token))
    assert response.status_code == 200, response.text
    return {record["id"] for record in response.json()["keys"]}


def test_cli_key_create_admin_makes_an_admin_key_that_list_shows_with_admin_true(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S2, S3, S10: stdout is the token alone; stderr carries the metadata, the server-wide note and the no-expiry warning."""
    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        other_namespace_key = _rest_create(client, api_key, _NAMESPACE_B)
        with cli_against_app(client, api_key, monkeypatch) as cli:
            created = cli.invoke(main, ["key", "create", "--namespace", _NAMESPACE_A, "--label", "ci", "--admin"])
            token = created.stdout.strip()
            listed = cli.invoke(main, ["key", "list", "--namespace", _NAMESPACE_A])
            listed_as_admin = cli.invoke(main, ["key", "list", "--status", "all"], token=token)
        by_token = client.get("/keys", headers=_auth(token))
        record = next(r for r in client.get("/keys", headers=_auth(api_key)).json()["keys"] if r["label"] == "ci")

    assert created.exit_code == 0, created.output
    assert created.stdout == f"{token}\n"
    assert token
    assert "Key created:" in created.stderr
    assert f"id:         {record['id']}" in created.stderr
    assert "admin:      true" in created.stderr
    assert "NOTE: an admin key manages keys in every namespace" in created.stderr
    assert "WARNING: this admin key never expires; revoke it with `archon-search key revoke <id>`" in created.stderr
    assert record["admin"] is True
    assert record["namespace"] == _NAMESPACE_A

    assert listed.exit_code == 0, listed.output
    assert listed.stderr == ""
    row = next(line for line in listed.stdout.splitlines() if f"id: {record['id']}" in line)
    assert row.startswith(f"id: {record['id']}  namespace: {_NAMESPACE_A}  admin: true  status: active  created_at: ")
    assert row.endswith("  label: ci")

    # The new token is an admin key: it reaches the other namespace's key, which a non-admin key would not see.
    assert by_token.status_code == 200, by_token.text
    assert other_namespace_key["id"] in {r["id"] for r in by_token.json()["keys"]}
    assert listed_as_admin.exit_code == 0, listed_as_admin.output
    assert f"id: {other_namespace_key['id']}  namespace: {_NAMESPACE_B}  admin: false  status: active" in listed_as_admin.stdout


def test_cli_key_create_and_list_json_equal_the_rest_bodies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S39, S40: ``--json`` prints the REST body alone on stdout (indent 2, sorted keys); create's body carries the token."""
    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        revoked = _rest_create(client, api_key, _NAMESPACE_A, label="old")
        assert client.delete(f"/keys/{revoked['id']}", headers=_auth(api_key)).status_code == 200
        rest_twin = _rest_create(client, api_key, _NAMESPACE_A, label="twin", expires_at="2031-02-03T04:05:06Z")
        with cli_against_app(client, api_key, monkeypatch) as cli:
            created = cli.invoke(
                main,
                ["key", "create", "--namespace", _NAMESPACE_A, "--label", "twin", "--expires", "2031-02-03T04:05:06Z", "--json"],
            )
            listings = {
                args: (cli.invoke(main, ["key", "list", *args, "--json"]), client.get("/keys", params=params, headers=_auth(api_key)))
                for args, params in (
                    ((), {}),
                    (("--status", "all"), {"status": "all"}),
                    (("--status", "revoked", "--namespace", _NAMESPACE_A), {"status": "revoked", "namespace": _NAMESPACE_A}),
                    (("--namespace", _NAMESPACE_B), {"namespace": _NAMESPACE_B}),
                )
            }
        body = json.loads(created.stdout)
        by_cli_token = client.get("/keys", headers=_auth(body["token"]))

    assert created.exit_code == 0, created.output
    assert created.stdout == json.dumps(body, indent=2, sort_keys=True) + "\n"
    assert "WARNING: Store this token safely" in created.stderr
    assert set(body) == set(rest_twin)
    volatile = {"id", "token", "created_at"}
    assert {k: v for k, v in body.items() if k not in volatile} == {k: v for k, v in rest_twin.items() if k not in volatile}
    assert body["token"] != rest_twin["token"]
    assert by_cli_token.status_code == 200, by_cli_token.text

    hidden = {args: rest.json()["hidden_revoked_count"] for args, (_run, rest) in listings.items()}
    assert hidden[()] == 1
    assert hidden[("--status", "all")] == 0
    for args, (run, rest) in listings.items():
        assert rest.status_code == 200, rest.text
        assert run.exit_code == 0, (args, run.output)
        assert run.stderr == ""
        assert run.stdout == json.dumps(rest.json(), indent=2, sort_keys=True) + "\n", args
    assert listings[("--namespace", _NAMESPACE_B)][1].json() == {"keys": [], "hidden_revoked_count": 0}


def test_cli_key_list_text_names_the_hidden_revoked_count_after_a_revoke_and_drops_it_with_status_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S10: plain ``key list`` hides revoked keys and says how many; ``--status all`` shows them and the hint goes."""
    hint = "(1 revoked key(s) hidden — use --status all or --status revoked to show)"
    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        kept = _rest_create(client, api_key, _NAMESPACE_A, label="kept")
        revoked = _rest_create(client, api_key, _NAMESPACE_A, label="old")
        with cli_against_app(client, api_key, monkeypatch) as cli:
            before = cli.invoke(main, ["key", "list", "--namespace", _NAMESPACE_A])
            assert client.delete(f"/keys/{revoked['id']}", headers=_auth(api_key)).status_code == 200
            after = cli.invoke(main, ["key", "list", "--namespace", _NAMESPACE_A])
            everything = cli.invoke(main, ["key", "list", "--namespace", _NAMESPACE_A, "--status", "all"])

    assert before.exit_code == 0, before.output
    assert f"id: {revoked['id']}  namespace: {_NAMESPACE_A}  admin: false  status: active" in before.stdout
    assert "revoked key(s) hidden" not in before.stdout
    assert after.exit_code == 0, after.output
    assert f"id: {kept['id']}  namespace: {_NAMESPACE_A}" in after.stdout
    assert revoked["id"] not in after.stdout
    assert after.stdout.endswith(f"\n{hint}\n")
    assert after.stderr == ""
    assert everything.exit_code == 0, everything.output
    assert f"id: {revoked['id']}  namespace: {_NAMESPACE_A}  admin: false  status: revoked" in everything.stdout
    assert "revoked key(s) hidden" not in everything.stdout


def test_cli_key_create_admin_with_a_non_admin_token_prints_the_403_detail_exit_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S5: a non-admin key may not issue an admin key; the CLI prints the server's detail and nothing is created."""
    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        non_admin = _rest_create(client, api_key, _NAMESPACE_A)["token"]
        before = _stored_key_ids(client, api_key)
        rest = client.post("/keys", json={"namespace": _NAMESPACE_A, "admin": True}, headers=_auth(non_admin))
        with cli_against_app(client, api_key, monkeypatch) as cli:
            run = cli.invoke(main, ["key", "create", "--namespace", _NAMESPACE_A, "--admin"], token=non_admin)
        after = _stored_key_ids(client, api_key)

    assert rest.status_code == 403, rest.text
    assert run.exit_code == 1
    assert run.stdout == ""
    assert run.stderr == f"Error: {rest.json()['detail']}\n"
    assert after == before


def test_cli_key_create_naive_expires_is_rejected_locally_and_an_unknown_list_status_by_the_choice_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S8, S11: a naive ``--expires`` exits 1 before any request; ``--status`` outside the choice list exits 2 with the choices."""
    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        before = _stored_key_ids(client, api_key)
        with cli_against_app(client, api_key, monkeypatch) as cli:
            naive = cli.invoke(main, ["key", "create", "--namespace", _NAMESPACE_A, "--expires", "2030-01-01T00:00:00"])
            unparsable = cli.invoke(main, ["key", "create", "--namespace", _NAMESPACE_A, "--expires", "tomorrow"])
            bad_status = cli.invoke(main, ["key", "list", "--status", "bogus"])
        after = _stored_key_ids(client, api_key)

    assert naive.exit_code == 1
    assert naive.stdout == ""
    assert naive.stderr.startswith("Error: '2030-01-01T00:00:00' is a naive datetime (no timezone).")
    assert unparsable.exit_code == 1
    assert unparsable.stdout == ""
    assert unparsable.stderr.startswith("Error: 'tomorrow' is not a valid duration")
    assert bad_status.exit_code == 2
    assert bad_status.stdout == ""
    assert "Invalid value for '--status'" in bad_status.stderr
    assert "'active', 'revoked', 'all'" in bad_status.stderr
    assert after == before


def test_cli_key_list_non_admin_other_namespace_is_403_and_an_unreadable_store_prints_no_keys_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S12, S13: a non-admin lists its own namespace only; an unreadable ``keys.json`` lists as empty while create fails closed."""
    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        own = _rest_create(client, api_key, _NAMESPACE_A, label="own")
        non_admin = own["token"]
        foreign = _rest_create(client, api_key, _NAMESPACE_B, label="foreign")
        rest_forbidden = client.get("/keys", params={"namespace": _NAMESPACE_B}, headers=_auth(non_admin))
        with cli_against_app(client, api_key, monkeypatch) as cli:
            forbidden = cli.invoke(main, ["key", "list", "--namespace", _NAMESPACE_B], token=non_admin)
            scoped = cli.invoke(main, ["key", "list"], token=non_admin)

            get_keys_file().write_bytes(_CORRUPT_KEYS_JSON)
            empty = cli.invoke(main, ["key", "list"])
            empty_json = cli.invoke(main, ["key", "list", "--json"])
            refused = cli.invoke(main, ["key", "create", "--namespace", _NAMESPACE_A])
        stored_after = get_keys_file().read_bytes()

    assert rest_forbidden.status_code == 403, rest_forbidden.text
    assert forbidden.exit_code == 1
    assert forbidden.stdout == ""
    assert forbidden.stderr == f"Error: {rest_forbidden.json()['detail']}\n"

    assert scoped.exit_code == 0, scoped.output
    assert f"id: {own['id']}  namespace: {_NAMESPACE_A}  admin: false" in scoped.stdout
    assert foreign["id"] not in scoped.stdout

    assert empty.exit_code == 0, empty.output
    assert empty.stdout == "No keys found.\n"
    assert empty.stderr == ""
    assert json.loads(empty_json.stdout) == {"keys": [], "hidden_revoked_count": 0}
    assert refused.exit_code == 1
    assert refused.stdout == ""
    assert refused.stderr == f"Error: {KEY_STORE_UNREADABLE_DETAIL}\n"
    assert stored_after == _CORRUPT_KEYS_JSON


def test_cli_key_create_with_a_wrong_token_prints_error_detail_exit_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S41: the middleware's bare ``401`` has no body; create and list both print the one-line key hint and exit 1."""
    wrong = secrets.token_hex(32)
    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        before = _stored_key_ids(client, api_key)
        with cli_against_app(client, wrong, monkeypatch) as cli:
            create = cli.invoke(main, ["key", "create", "--namespace", _NAMESPACE_A, "--admin"])
            listing = cli.invoke(main, ["key", "list"])
        after = _stored_key_ids(client, api_key)

    for run in (create, listing):
        assert run.exit_code == 1, run.output
        assert run.stdout == ""
        assert run.stderr == f"Error: {_BARE_401_MESSAGE}\n"
    assert after == before
