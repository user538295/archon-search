"""FE-3 and FE-5 (interface-parity 07-KEYS, S2, S3, S5, S8, S10-S17, S19, S28-S31, S39-S42, S50, S52): ``archon-search key create``, ``key list``, ``key revoke`` and ``key rotate`` against the real app.

The real app is reached through ``cli_against_app`` (``tests/_cli_testclient_bridge.py``), so ``--json`` prints what
``POST /keys``, ``GET /keys``, ``DELETE /keys/{id}`` and ``POST /keys/rotate`` answer, with no port bound.
The revoke and rotate tests are in the FE-5 section: the prompt and ``--yes``, the not-found and traversal ids, the two
default-key refusals, the rotation body, the grace period and the env-variable conflict.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from archon_search import key_manager
from archon_search.cli._helpers import _BARE_401_MESSAGE
from archon_search.cli.main import main
from archon_search.collection_meta import CollectionMeta
from archon_search.key_manager import (
    ENV_VAR,
    KEY_STORE_UNREADABLE_DETAIL,
    get_keys_file,
)
from tests._cli_testclient_bridge import cli_against_app, simulated_terminal_stdin
from tests.integration.conftest import make_real_app

pytestmark = pytest.mark.integration

_NAMESPACE_A = "ns-a"
_NAMESPACE_B = "ns-b"
_REAL_DATETIME = datetime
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


# ---------------------------------------------------------------------------
# FE-5 (S14-S17, S19, S28-S31, S40, S42, S50, S52): ``key revoke`` and ``key rotate`` against the real app
# ---------------------------------------------------------------------------

_OK_STATUS = 200
_UNAUTHORIZED = 401
_CONFLICT = 409
_EMBEDDING_DIM = 384
_TRAVERSAL_ID = "../collections/x"
_TRAVERSAL_COLLECTION = "x"
_ROUTE_NOT_FOUND = "Not Found"
_GRACE_FLAG = "1h"
_GRACE_SECONDS = 3600
_PAST_GRACE_SECONDS = 1
_TOML_HINT = (
    "This key is managed via archon-search.toml [namespaces] — "
    "remove it from the config file and restart the server."
)
_DEFAULT_REFUSED = "the current default key cannot be revoked; run 'key rotate' to replace it"
_DEFAULT_REFUSED_ENV = (
    "the current default key cannot be revoked; it comes from ARCHON_SEARCH_API_KEY: "
    "unset that variable and restart the server, then run 'key rotate' to replace it"
)
_ROTATE_ENV_CONFLICT = (
    "Cannot rotate: ARCHON_SEARCH_API_KEY env var is set; "
    "unset it first and restart the server to use managed key rotation."
)


def _key_status(client, token: str, key_id: str) -> str | None:
    listed = client.get("/keys", params={"status": "all"}, headers=_auth(token))
    assert listed.status_code == _OK_STATUS, listed.text
    return next((record["status"] for record in listed.json()["keys"] if record["id"] == key_id), None)


def _advance_clock(monkeypatch: pytest.MonkeyPatch, seconds: int) -> None:
    """Move the key store's clock *seconds* ahead of the real one (a grace period cannot be waited out in a test)."""

    class _Later(_REAL_DATETIME):
        @classmethod
        def now(cls, tz=None):
            return _REAL_DATETIME.now(tz) + timedelta(seconds=seconds)

    monkeypatch.setattr(key_manager, "datetime", _Later)


def _setup_rotation(client, monkeypatch: pytest.MonkeyPatch, original_key: str) -> dict:
    """Rotate the default key once over REST so a record holds it; the variable is unset for that call (else ``409``).

    The rotation retires ``original_key`` (it has no record and is no longer the server's default key), so every later
    leg must use the returned token.
    """
    monkeypatch.delenv(ENV_VAR, raising=False)
    rotated = client.post("/keys/rotate", json={"grace_seconds": 0}, headers=_auth(original_key))
    assert rotated.status_code == _OK_STATUS, rotated.text
    assert client.get("/keys", headers=_auth(original_key)).status_code == _UNAUTHORIZED
    return rotated.json()


def test_cli_key_revoke_yes_revokes_prints_key_revoked_and_a_second_revoke_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S14, S42: a ``n`` at the prompt revokes nothing, a ``y`` does, ``--yes`` skips the prompt, and a repeat still succeeds."""
    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        target = _rest_create(client, api_key, _NAMESPACE_A, label="ci-runner")
        with cli_against_app(client, api_key, monkeypatch) as cli:
            with simulated_terminal_stdin():
                declined = cli.invoke(main, ["key", "revoke", target["id"]], input="n\n")
            status_after_no = _key_status(client, api_key, target["id"])
            with simulated_terminal_stdin():
                confirmed = cli.invoke(main, ["key", "revoke", target["id"]], input="y\n")
            status_after_yes = _key_status(client, api_key, target["id"])
            keys_file_after_revoke = get_keys_file().read_bytes()
            repeated = cli.invoke(main, ["key", "revoke", target["id"], "--yes"])
        keys_file_after_repeat = get_keys_file().read_bytes()
        second = _rest_create(client, api_key, _NAMESPACE_A, label="yes-runner")
        with cli_against_app(client, api_key, monkeypatch) as cli:
            by_flag = cli.invoke(main, ["key", "revoke", second["id"], "--yes"])
        status_after_flag = _key_status(client, api_key, second["id"])
        old_token_answer = client.get("/keys", headers=_auth(second["token"]))

    prompt = f'Revoke key "ci-runner" (id: {target["id"]})? This cannot be undone.'
    assert declined.exit_code == 0, declined.output
    assert prompt in declined.stdout
    assert "Aborted." in declined.stdout
    assert status_after_no == "active"

    assert confirmed.exit_code == 0, confirmed.output
    assert prompt in confirmed.stdout
    assert confirmed.stdout.endswith(f"Key {target['id']} revoked.\n")
    assert confirmed.stderr == ""
    assert status_after_yes == "revoked"

    assert repeated.exit_code == 0, repeated.output
    assert repeated.stdout == f"Key {target['id']} revoked.\n"
    assert repeated.stderr == ""
    assert keys_file_after_repeat == keys_file_after_revoke

    assert by_flag.exit_code == 0, by_flag.output
    assert by_flag.stdout == f"Key {second['id']} revoked.\n"
    assert status_after_flag == "revoked"
    assert old_token_answer.status_code == _UNAUTHORIZED


def test_cli_key_revoke_unknown_null_and_foreign_ids_print_the_not_found_text_exit_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S15, S16, S17: the unknown id, the literal ``null`` and ids a non-admin key may not touch; nothing is written."""
    unknown_id = secrets.token_hex(16)
    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        foreign = _rest_create(client, api_key, _NAMESPACE_B, label="foreign")
        admin = _rest_create(client, api_key, _NAMESPACE_A, label="admin", admin=True)
        caller = _rest_create(client, api_key, _NAMESPACE_A, label="caller")
        own = _rest_create(client, api_key, _NAMESPACE_A, label="own")
        before = get_keys_file().read_bytes()
        with cli_against_app(client, api_key, monkeypatch) as cli:
            # (id, token, expected text): the admin key reaches the store, the non-admin caller never does.
            cases = [
                (unknown_id, api_key, f"Key not found: {unknown_id!r}"),
                ("null", api_key, _TOML_HINT),
                (unknown_id, caller["token"], f"Key not found: {unknown_id!r}"),
                (foreign["id"], caller["token"], f"Key not found: {foreign['id']!r}"),
                (admin["id"], caller["token"], f"Key not found: {admin['id']!r}"),
            ]
            runs = [(text, cli.invoke(main, ["key", "revoke", key_id, "--yes"], token=token)) for key_id, token, text in cases]
            after_refusals = get_keys_file().read_bytes()
            own_revoke = cli.invoke(main, ["key", "revoke", own["id"], "--yes"], token=caller["token"])
        foreign_status = _key_status(client, api_key, foreign["id"])
        admin_status = _key_status(client, api_key, admin["id"])
        own_status = _key_status(client, api_key, own["id"])

    for text, run in runs:
        assert run.exit_code == 1, (text, run.output)
        assert run.stdout == ""
        assert run.stderr == f"Error: {text}\n"
    assert after_refusals == before
    assert foreign_status == "active"
    assert admin_status == "active"
    # Presence: the same non-admin caller does revoke a non-admin key of its own namespace.
    assert own_revoke.exit_code == 0, own_revoke.output
    assert own_revoke.stdout == f"Key {own['id']} revoked.\n"
    assert own_status == "revoked"


def test_cli_key_revoke_of_a_traversal_id_is_a_not_found_and_the_collection_is_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S50: ``../collections/x`` is sent as one encoded segment and answers a not-found; ``DELETE /collections/x`` never runs."""
    collection_dir = tmp_path / _TRAVERSAL_COLLECTION
    collection_dir.mkdir()
    with make_real_app(tmp_path, monkeypatch) as (client, config, api_key):
        store = client.app.state.search_store
        # Registered in the config too, so a request that did reach ``DELETE /collections/x`` could resolve and drop it.
        config.collections.append(str(collection_dir))
        asyncio.run(store.ensure_collection(_TRAVERSAL_COLLECTION, _EMBEDDING_DIM))
        asyncio.run(
            store.update_collection_meta(
                CollectionMeta(name=_TRAVERSAL_COLLECTION, active_embedding_model=config.embedding_model, namespace="default")
            )
        )
        names_before = {c["name"] for c in client.get("/collections", headers=_auth(api_key)).json()}
        keys_before = get_keys_file().read_bytes() if get_keys_file().exists() else b""
        with cli_against_app(client, api_key, monkeypatch) as cli:
            run = cli.invoke(main, ["key", "revoke", _TRAVERSAL_ID, "--yes"])
        names_after = {c["name"] for c in client.get("/collections", headers=_auth(api_key)).json()}
        detail = client.get(f"/collections/{_TRAVERSAL_COLLECTION}", headers=_auth(api_key))
        keys_after = get_keys_file().read_bytes() if get_keys_file().exists() else b""

    assert _TRAVERSAL_COLLECTION in names_before  # presence anchor: the collection exists to be damaged
    assert run.exit_code == 1, run.output
    assert run.stdout == ""
    # The ASGI server decodes ``%2F`` before routing, so no ``/keys/{key_id}`` route matches: the framework's own 404.
    assert run.stderr == f"Error: {_ROUTE_NOT_FOUND}\n"
    assert names_after == names_before
    assert detail.status_code == _OK_STATUS, detail.text
    assert keys_after == keys_before


@pytest.mark.parametrize("dots_id", ["..", "."])
def test_cli_key_revoke_of_a_dots_only_id_reaches_the_key_route_and_is_a_not_found(
    dots_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S50: a dots-only id is encoded as ``%2E``s, so it stays one segment of ``/keys/{key_id}`` on the real transport."""
    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        keys_before = get_keys_file().read_bytes() if get_keys_file().exists() else b""
        with cli_against_app(client, api_key, monkeypatch) as cli:
            run = cli.invoke(main, ["key", "revoke", dots_id, "--yes"])
        keys_after = get_keys_file().read_bytes() if get_keys_file().exists() else b""

    assert run.exit_code == 1, run.output
    assert run.stdout == ""
    assert run.stderr == f"Error: Key not found: '{dots_id}'\n"
    assert keys_after == keys_before


def test_cli_key_revoke_of_the_default_record_prints_the_refusal_exit_1_and_the_key_still_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S19: after a rotation the default key's record is refused with the first text; nothing is written, the key works."""
    with make_real_app(tmp_path, monkeypatch) as (client, _config, original_key):
        rotated = _setup_rotation(client, monkeypatch, original_key)
        token, record_id = rotated["token"], rotated["new_key_id"]
        before = get_keys_file().read_bytes()
        with cli_against_app(client, original_key, monkeypatch) as cli:
            refused = cli.invoke(main, ["key", "revoke", record_id, "--yes", "--api-key", token], use_env_key=False)
            still_works = cli.invoke(main, ["key", "list", "--api-key", token], use_env_key=False)
        after = get_keys_file().read_bytes()
        status = _key_status(client, token, record_id)
        rest_answer = client.get("/keys", headers=_auth(token))

    assert refused.exit_code == 1, refused.output
    assert refused.stdout == ""
    assert refused.stderr == f"Error: {_DEFAULT_REFUSED}\n"
    assert after == before
    assert status == "active"
    assert rest_answer.status_code == _OK_STATUS
    assert still_works.exit_code == 0, still_works.output
    assert f"id: {record_id}" in still_works.stdout


def test_cli_key_revoke_with_the_env_variable_set_prints_the_second_refusal_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S52: the rotated token is also ``ARCHON_SEARCH_API_KEY``; the refusal says to unset it, and nothing is written.

    Limit: the bridge runs the CLI and the server in one process, and ``CliRunner`` swaps ``os.environ`` for the call, so
    the server (``keys_service`` reads ``os.environ`` at call time) sees the CLI's environment. The CLI's and the
    server's variable cannot differ here; ``invoke(token=...)`` sets the same value ``monkeypatch.setenv`` leaves for the
    server, and the refusal text is the proof that the server saw it. A server whose variable is set while the client's
    is not is covered by the service tests, not by this one.
    """
    with make_real_app(tmp_path, monkeypatch) as (client, _config, original_key):
        rotated = _setup_rotation(client, monkeypatch, original_key)
        token, record_id = rotated["token"], rotated["new_key_id"]
        # The server-visible variable (it is what picks the second refusal text); ``invoke`` below carries the same value.
        monkeypatch.setenv(ENV_VAR, token)
        before = get_keys_file().read_bytes()
        # The setup rotation retired the bridge's token (it has no record: ``401``), so the leg carries the rotated one.
        with cli_against_app(client, original_key, monkeypatch) as cli:
            refused = cli.invoke(main, ["key", "revoke", record_id, "--yes"], token=token)
        after = get_keys_file().read_bytes()
        status = _key_status(client, token, record_id)

    assert refused.exit_code == 1, refused.output
    assert refused.stdout == ""
    assert refused.stderr == f"Error: {_DEFAULT_REFUSED_ENV}\n"
    assert after == before
    assert status == "active"


def test_cli_key_rotate_json_equals_the_rest_body_and_the_old_token_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S28, S40: ``--json`` prints the REST body alone (token inside); the old token is ``401`` and the new one works."""
    with make_real_app(tmp_path, monkeypatch) as (client, _config, original_key):
        first = _setup_rotation(client, monkeypatch, original_key)
        with cli_against_app(client, original_key, monkeypatch) as cli:
            run = cli.invoke(
                main, ["key", "rotate", "--grace", "0s", "--json", "--api-key", first["token"]], use_env_key=False
            )
        body = json.loads(run.stdout)
        old_answer = client.get("/keys", headers=_auth(first["token"]))
        new_answer = client.get("/keys", headers=_auth(body["token"]))
        rest_twin = client.post("/keys/rotate", json={"grace_seconds": 0}, headers=_auth(body["token"]))
        old_status = _key_status(client, rest_twin.json()["token"], first["new_key_id"])

    assert run.exit_code == 0, run.output
    assert run.stdout == json.dumps(body, indent=2, sort_keys=True) + "\n"
    assert "WARNING: Store this token safely" in run.stderr
    assert body["token"] not in run.stderr
    assert rest_twin.status_code == _OK_STATUS, rest_twin.text
    assert set(body) == set(rest_twin.json())
    volatile = {"new_key_id", "token", "old_key_id"}
    assert {k: v for k, v in body.items() if k not in volatile} == {
        k: v for k, v in rest_twin.json().items() if k not in volatile
    }
    assert body["status"] == "active"
    assert body["old_key_id"] == first["new_key_id"]
    assert body["old_key_status"] == "revoked"
    assert body["token"] != first["token"]
    assert old_answer.status_code == _UNAUTHORIZED
    assert new_answer.status_code == _OK_STATUS, new_answer.text
    assert old_status == "revoked"


def test_cli_key_rotate_with_grace_keeps_the_old_key_until_expiry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S29: ``--grace 1h`` leaves the old key active with ``old_key_expires_at``; it is rejected once that time has passed."""
    with make_real_app(tmp_path, monkeypatch) as (client, _config, original_key):
        first = _setup_rotation(client, monkeypatch, original_key)
        with cli_against_app(client, original_key, monkeypatch) as cli:
            before = datetime.now(UTC)
            run = cli.invoke(
                main, ["key", "rotate", "--grace", _GRACE_FLAG, "--json", "--api-key", first["token"]], use_env_key=False
            )
            after = datetime.now(UTC)
        body = json.loads(run.stdout)
        within_grace = client.get("/keys", headers=_auth(first["token"]))
        new_answer = client.get("/keys", headers=_auth(body["token"]))
        expires_at = datetime.fromisoformat(body["old_key_expires_at"])
        _advance_clock(monkeypatch, _GRACE_SECONDS + _PAST_GRACE_SECONDS)
        after_expiry = client.get("/keys", headers=_auth(first["token"]))
        new_after_expiry = client.get("/keys", headers=_auth(body["token"]))

    assert run.exit_code == 0, run.output
    assert body["old_key_id"] == first["new_key_id"]
    assert body["old_key_status"] == "active"
    assert before + timedelta(seconds=_GRACE_SECONDS) <= expires_at <= after + timedelta(seconds=_GRACE_SECONDS)
    assert within_grace.status_code == _OK_STATUS, within_grace.text
    assert new_answer.status_code == _OK_STATUS, new_answer.text
    assert after_expiry.status_code == _UNAUTHORIZED
    assert new_after_expiry.status_code == _OK_STATUS, new_after_expiry.text


def test_cli_key_rotate_with_the_env_key_set_prints_the_conflict_exit_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S31: with ``ARCHON_SEARCH_API_KEY`` left set the rotation is the ``409`` conflict and nothing is rotated."""
    with make_real_app(tmp_path, monkeypatch) as (client, _config, api_key):
        rest = client.post("/keys/rotate", json={"grace_seconds": 0}, headers=_auth(api_key))
        before = get_keys_file().read_bytes() if get_keys_file().exists() else b""
        with cli_against_app(client, api_key, monkeypatch) as cli:
            run = cli.invoke(main, ["key", "rotate"])
            run_json = cli.invoke(main, ["key", "rotate", "--json", "--grace", "0s"])
        after = get_keys_file().read_bytes() if get_keys_file().exists() else b""
        still_works = client.get("/keys", headers=_auth(api_key))

    assert rest.status_code == _CONFLICT, rest.text
    assert rest.json() == {"detail": _ROTATE_ENV_CONFLICT}
    for result in (run, run_json):
        assert result.exit_code == 1, result.output
        assert result.stdout == ""
        assert result.stderr == f"Error: {_ROTATE_ENV_CONFLICT}\n"
    assert after == before
    assert still_works.status_code == _OK_STATUS
