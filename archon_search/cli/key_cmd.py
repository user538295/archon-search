"""``archon-search key`` CLI group (roadmap S7, 07_keys-tasks: FE-3 create and list, FE-4 revoke and rotate).

Provides:

* ``archon-search key create --namespace NS [--label LABEL] [--expires EXPR] [--admin] [--json]``
  Issue a new managed API key (``--admin``: a key that manages keys in every namespace).  The raw
  token is printed to stdout exactly once; a warning banner is printed to stderr.  With ``--json``
  stdout holds the REST body alone (the token inside it).
* ``archon-search key list [--namespace NS] [--status active|revoked|all] [--json]``
  List managed API keys with each key's admin flag.  Active keys only by default; a revoked count
  hint shown when hidden revoked keys exist.  With ``--json`` stdout holds the REST body alone.
* ``archon-search key revoke <ID> [--yes] [--json]``
  Revoke a managed API key immediately.  The id is sent as ONE path segment.  Without ``--yes`` it
  prompts on a terminal and fails with exit 1 (revoking nothing) when stdin is not a terminal.
* ``archon-search key rotate [--grace DURATION] [--json]``
  Rotate the default API key.  Generates a new key, writes it to ``.search.env``,
  and revokes (or grace-expires) the old key.  The new raw token is printed to
  stdout exactly once; a warning banner is printed to stderr.  With ``--json``
  stdout holds the REST body alone (the token inside it).

Duration strings accepted by ``--expires``:
  ``30d``, ``12h``, ``3600s`` (relative to now, UTC) or an ISO-8601 datetime
  with a timezone offset (e.g. ``2025-12-31T23:59:59Z`` or
  ``2025-12-31T23:59:59+05:30``).  Naive datetimes (no timezone) are rejected
  with a clear error message.

Duration strings accepted by ``--grace``:
  ``30d``, ``12h``, ``3600s`` (converted to an integer number of seconds).
  The ``POST /keys/rotate`` API accepts grace as an integer ``grace_seconds``.
"""
from __future__ import annotations

import re
import sys
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import click
import httpx

from archon_search.cli._helpers import (
    _DEFAULT_API_URL,
    _clean,
    _echo_json,
    _error_message,
    _given,
    _is_list_of_objects,
    _json_body,
    _object_body_or_exit,
    _resolve_api_key,
    _send_or_exit,
)
from archon_search.config import ConfigError

_DURATION_RE = re.compile(r"^(\d+)([dhDH]|[sS])$")

_OK_STATUS = 200
_CREATED_STATUS = 201
_STORE_TOKEN_WARNING = "WARNING: Store this token safely — it will not be shown again."
_ADMIN_KEY_NOTE = (
    "NOTE: an admin key manages keys in every namespace and runs the server-wide admin operations, "
    "whatever its --namespace; its searches and ingests stay in its own namespace."
)
_ADMIN_NO_EXPIRY_WARNING = (
    "WARNING: this admin key never expires; revoke it with `archon-search key revoke <id>` "
    "when the job is done."
)
_REVOKE_NEEDS_YES = "Error: stdin is not a terminal; pass --yes to revoke without a prompt."


def _stdin_is_terminal() -> bool:
    """Whether stdin is a terminal (``CliRunner`` swaps ``sys.stdin``, so its input counts as a pipe)."""
    return sys.stdin is not None and sys.stdin.isatty()


def _resolve_key_or_exit(api_key: str | None) -> str:
    """The API key to send; a key that cannot be resolved prints one line on stderr and exits 1.

    ``ConfigError`` is what the resolver raises for a malformed ``ARCHON_SEARCH_API_KEY``; its message never
    carries the value.
    """
    try:
        return _resolve_api_key(api_key)
    except ConfigError as exc:
        click.echo(f"Error resolving API key: {exc}", err=True)
        raise SystemExit(1) from exc


def _exit_unexpected_body(problem: str) -> None:
    click.echo(f"Error: server returned unexpected response: {problem}", err=True)
    raise SystemExit(1)


def _list_body_problem(data: dict) -> str | None:
    """Why *data* is not a key-list body (``None`` when it is one)."""
    if not _is_list_of_objects(data.get("keys")):
        return "'keys' is missing or not a list of objects"
    hidden = data.get("hidden_revoked_count", 0)
    if isinstance(hidden, bool) or not isinstance(hidden, int):
        return "'hidden_revoked_count' is not a number"
    return None


def _flag_text(value: object) -> str:
    return "true" if value else "false"


def _parse_expires(value: str) -> datetime:
    """Parse a duration or ISO-8601 datetime string to a timezone-aware datetime.

    Accepted formats:
    - ``<N>d`` — N days from now (UTC)
    - ``<N>h`` — N hours from now (UTC)
    - ``<N>s`` — N seconds from now (UTC)
    - ISO-8601 datetime with timezone (e.g. ``2025-12-31T23:59:59Z``)

    Raises click.BadParameter for naive datetimes or unrecognised strings.
    """
    # Try relative duration first
    m = _DURATION_RE.match(value)
    if m:
        n = int(m.group(1))
        unit = m.group(2).lower()
        if unit == "d":
            return datetime.now(UTC) + timedelta(days=n)
        if unit == "h":
            return datetime.now(UTC) + timedelta(hours=n)
        if unit == "s":
            return datetime.now(UTC) + timedelta(seconds=n)

    # Try ISO-8601 datetime
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            raise click.BadParameter(
                f"{value!r} is a naive datetime (no timezone). "
                "Add a timezone offset, e.g. '2025-12-31T23:59:59Z'."
            )
        return dt
    except ValueError:
        pass

    raise click.BadParameter(
        f"{value!r} is not a valid duration (e.g. '30d', '12h', '3600s') "
        "or an ISO-8601 datetime with timezone."
    )


# ---------------------------------------------------------------------------
# Group
# ---------------------------------------------------------------------------


@click.group("key")
def key_cmd() -> None:
    """Manage API keys (issue, list, revoke, rotate)."""


# ---------------------------------------------------------------------------
# create subcommand
# ---------------------------------------------------------------------------


@key_cmd.command("create")
@click.option(
    "--namespace",
    required=True,
    help="Namespace this key grants access to.",
)
@click.option(
    "--label",
    default=None,
    help="Optional human-readable label for the key.",
)
@click.option(
    "--expires",
    "expires_str",
    default=None,
    help=(
        "Expiry as a duration ('30d', '12h', '3600s') or ISO-8601 datetime "
        "with timezone ('2025-12-31T23:59:59Z'). Omit for no expiry."
    ),
)
@click.option(
    "--admin",
    "admin",
    is_flag=True,
    default=False,
    help=(
        "Issue an admin key (admin caller only): it manages keys in every namespace and "
        "runs the server-wide admin operations."
    ),
)
@click.option(
    "--json",
    "json_flag",
    is_flag=True,
    default=False,
    help="Print the full response (the token inside it) as JSON on stdout.",
)
@click.option(
    "--api-url",
    default=_DEFAULT_API_URL,
    show_default=True,
    help="Base URL of the archon-search server.",
)
@click.option(
    "--api-key",
    default=None,
    help="API key (falls back to ARCHON_SEARCH_API_KEY env var or the key file).",
)
def create_subcommand(
    namespace: str,
    label: str | None,
    expires_str: str | None,
    admin: bool,
    json_flag: bool,
    api_url: str,
    api_key: str | None,
) -> None:
    """Issue a new managed API key.

    The raw bearer token is printed to stdout exactly once.
    Store it securely — the server does not retain the plaintext.
    """
    key = _resolve_key_or_exit(api_key)

    expires_at_str: str | None = None
    if expires_str is not None:
        try:
            expires_dt = _parse_expires(expires_str)
        except click.BadParameter as exc:
            click.echo(f"Error: {exc}", err=True)
            raise SystemExit(1) from exc
        expires_at_str = expires_dt.isoformat()

    body: dict[str, object] = {"namespace": namespace}
    body.update(_given(label=label, expires_at=expires_at_str))
    if admin:
        body["admin"] = True

    headers = {"Authorization": f"Bearer {key}"}
    base_url = api_url.rstrip("/")

    resp = _send_or_exit(base_url, lambda: httpx.post(f"{base_url}/keys", headers=headers, json=body))
    if resp.status_code != _CREATED_STATUS:
        # echo_body=False: the body of a failed create may carry a token; never print it.
        click.echo(_error_message(resp, echo_body=False), err=True)
        raise SystemExit(1)
    data = _object_body_or_exit(resp)
    token = data.get("token")
    if not isinstance(token, str) or not token:
        _exit_unexpected_body("'token' is missing or not text")

    # S22: warning banner on stderr first, then metadata on stderr, token on stdout only.
    # A script capturing output via $() or pipe gets the clean token; metadata goes to stderr.
    click.echo(_STORE_TOKEN_WARNING, err=True)
    if not json_flag:
        click.echo("Key created:", err=True)
        click.echo(f"  id:         {_clean(str(data.get('id', '')))}", err=True)
        click.echo(f"  namespace:  {_clean(str(data.get('namespace', namespace)))}", err=True)
        if data.get("label"):
            click.echo(f"  label:      {_clean(str(data['label']))}", err=True)
        if "admin" in data:  # the server's value only; an answer without it prints no line
            click.echo(f"  admin:      {_flag_text(data['admin'])}", err=True)
        click.echo(f"  created_at: {_clean(str(data.get('created_at', '')))}", err=True)
        if data.get("expires_at"):
            click.echo(f"  expires_at: {_clean(str(data['expires_at']))}", err=True)

    if json_flag:
        _echo_json(data)
    else:
        # Raw token to stdout only (S22).
        click.echo(token)

    # C7: the admin note and the no-expiry warning come after the token.
    if admin:
        click.echo(_ADMIN_KEY_NOTE, err=True)
        if expires_at_str is None:
            click.echo(_ADMIN_NO_EXPIRY_WARNING, err=True)


# ---------------------------------------------------------------------------
# list subcommand
# ---------------------------------------------------------------------------


@key_cmd.command("list")
@click.option(
    "--namespace",
    default=None,
    help="Filter keys by namespace.",
)
@click.option(
    "--status",
    "status_filter",
    default=None,
    type=click.Choice(["active", "revoked", "all"]),
    help="Show active (default), revoked, or all keys.",
)
@click.option(
    "--json",
    "json_flag",
    is_flag=True,
    default=False,
    help="Print the full response as JSON.",
)
@click.option(
    "--api-url",
    default=_DEFAULT_API_URL,
    show_default=True,
    help="Base URL of the archon-search server.",
)
@click.option(
    "--api-key",
    default=None,
    help="API key (falls back to ARCHON_SEARCH_API_KEY env var or the key file).",
)
def list_subcommand(
    namespace: str | None,
    status_filter: str | None,
    json_flag: bool,
    api_url: str,
    api_key: str | None,
) -> None:
    """List managed API keys.

    Active keys are shown by default.  When revoked keys exist but are hidden,
    a hint count is displayed.  Use ``--status all`` to show all keys.
    """
    key = _resolve_key_or_exit(api_key)

    headers = {"Authorization": f"Bearer {key}"}
    base_url = api_url.rstrip("/")
    params = _given(status=status_filter, namespace=namespace)

    resp = _send_or_exit(
        base_url,
        lambda: httpx.get(f"{base_url}/keys", headers=headers, params=params or None),
    )
    if resp.status_code != _OK_STATUS:
        click.echo(_error_message(resp), err=True)
        raise SystemExit(1)
    data = _object_body_or_exit(resp)
    problem = _list_body_problem(data)
    if problem is not None:
        _exit_unexpected_body(problem)

    if json_flag:
        _echo_json(data)
        return

    keys = data["keys"]
    hidden_revoked_count = data.get("hidden_revoked_count", 0)

    if not keys:
        click.echo("No keys found.")
    else:
        for record in keys:
            key_id = _clean(str(record.get("id") or "null"))
            ns = _clean(str(record.get("namespace", "")))
            status = _clean(str(record.get("status", "")))
            label = _clean(str(record.get("label") or ""))
            created_at = _clean(str(record.get("created_at", "")))
            expires_at = _clean(str(record.get("expires_at") or ""))
            label_part = f"  label: {label}" if label else ""
            expires_part = f"  expires_at: {expires_at}" if expires_at else ""
            click.echo(
                f"id: {key_id}  namespace: {ns}  admin: {_flag_text(record.get('admin', False))}"
                f"  status: {status}  created_at: {created_at}{label_part}{expires_part}"
            )

    if hidden_revoked_count > 0:
        click.echo(
            f"\n({hidden_revoked_count} revoked key(s) hidden — use --status all or --status revoked to show)"
        )


# ---------------------------------------------------------------------------
# revoke subcommand
# ---------------------------------------------------------------------------


def _key_segment(key_id: str) -> str:
    """The key id as ONE URL path segment, or exit 1 for an empty id.

    ``quote`` leaves ``.`` alone and httpx drops dot segments from the path, so the dots are encoded too, and an id
    holding ``#``, ``?``, ``/`` or only dots can never reach another route (the revoke is a DELETE).
    """
    if not key_id:
        click.echo("Error: the key id cannot be empty.", err=True)
        raise SystemExit(1)
    return quote(key_id, safe="").replace(".", "%2E")


def _lookup_key_label(base_url: str, headers: dict[str, str], key_id: str) -> str | None:
    """Best-effort fetch of a key's label for the confirmation prompt.

    Returns the label if the key is found and has one, else ``None``.  Never
    raises: a network error, non-200 response, invalid JSON, missing key, or
    absent label all fall back to ``None`` so the caller prompts with the raw
    ID.  ``status=all`` is used so revoked keys are still matched.
    """
    try:
        resp = httpx.get(f"{base_url}/keys", headers=headers, params={"status": "all"})
    except httpx.HTTPError:
        return None
    if resp.status_code != _OK_STATUS:
        return None
    records = _json_body(resp).get("keys")
    if not isinstance(records, list):
        return None
    for record in records:
        if isinstance(record, dict) and record.get("id") == key_id:
            label = record.get("label")
            return _clean(str(label)) if label else None
    return None


@key_cmd.command("revoke")
@click.argument("key_id")
@click.option(
    "--yes",
    "-y",
    "assume_yes",
    is_flag=True,
    default=False,
    help="Skip the confirmation prompt (for non-interactive/scripted use).",
)
@click.option(
    "--json",
    "json_flag",
    is_flag=True,
    default=False,
    help="Print the full response as JSON on stdout (the prompt and 'Aborted.' go to stderr).",
)
@click.option(
    "--api-url",
    default=_DEFAULT_API_URL,
    show_default=True,
    help="Base URL of the archon-search server.",
)
@click.option(
    "--api-key",
    default=None,
    help="API key (falls back to ARCHON_SEARCH_API_KEY env var or the key file).",
)
def revoke_subcommand(
    key_id: str, assume_yes: bool, json_flag: bool, api_url: str, api_key: str | None
) -> None:
    """Revoke a managed API key immediately.

    Prompts for confirmation before deleting (showing the key's label when it
    can be looked up).  Pass ``--yes``/``-y`` to skip the prompt in scripts;
    without it and without a terminal on stdin the command fails with exit 1.
    Idempotent: revoking an already-revoked key returns success.
    """
    segment = _key_segment(key_id)
    if not assume_yes and not _stdin_is_terminal():
        # S42: fail closed before any prompt or request; a piped "y" must not revoke a key.
        click.echo(_REVOKE_NEEDS_YES, err=True)
        raise SystemExit(1)
    key = _resolve_key_or_exit(api_key)

    headers = {"Authorization": f"Bearer {key}"}
    base_url = api_url.rstrip("/")

    if not assume_yes:
        label = _lookup_key_label(base_url, headers, key_id)
        target = f'"{label}" (id: {key_id})' if label else key_id
        # Plain confirm (not abort=True): an interactive "no" returns False and exits 0
        # (a non-terminal stdin never reaches here, see above).
        # Under --json stdout carries the REST body alone, so the prompt and the abort note go to stderr.
        if not click.confirm(f"Revoke key {target}? This cannot be undone.", err=json_flag):
            click.echo("Aborted.", err=json_flag)
            return

    resp = _send_or_exit(base_url, lambda: httpx.delete(f"{base_url}/keys/{segment}", headers=headers))
    if resp.status_code != _OK_STATUS:
        click.echo(_error_message(resp), err=True)
        raise SystemExit(1)

    if json_flag:
        _echo_json(_object_body_or_exit(resp))
    else:
        click.echo(f"Key {key_id} revoked.")


# ---------------------------------------------------------------------------
# rotate subcommand
# ---------------------------------------------------------------------------


def _parse_grace(value: str) -> int:
    """Parse a grace duration string to an integer number of seconds.

    Accepted formats:
    - ``<N>d`` — N days (N * 86400 seconds)
    - ``<N>h`` — N hours (N * 3600 seconds)
    - ``<N>s`` — N seconds

    Raises click.BadParameter for unrecognised strings.
    """
    m = _DURATION_RE.match(value)
    if m:
        n = int(m.group(1))
        unit = m.group(2).lower()
        if unit == "d":
            return n * 86400
        if unit == "h":
            return n * 3600
        if unit == "s":
            return n
    raise click.BadParameter(
        f"{value!r} is not a valid grace duration. "
        "Use a relative duration like '30d', '12h', or '3600s'."
    )


@key_cmd.command("rotate")
@click.option(
    "--grace",
    "grace_str",
    default=None,
    help=(
        "Grace period before the old key expires ('30d', '12h', '3600s'). "
        "Omit for immediate revocation of the old key."
    ),
)
@click.option(
    "--json",
    "json_flag",
    is_flag=True,
    default=False,
    help="Print the full response (the token inside it) as JSON on stdout.",
)
@click.option(
    "--api-url",
    default=_DEFAULT_API_URL,
    show_default=True,
    help="Base URL of the archon-search server.",
)
@click.option(
    "--api-key",
    default=None,
    help="API key (falls back to ARCHON_SEARCH_API_KEY env var or the key file).",
)
def rotate_subcommand(
    grace_str: str | None,
    json_flag: bool,
    api_url: str,
    api_key: str | None,
) -> None:
    """Rotate the default API key.

    Generates a new managed API key, writes the new raw token to .search.env,
    and revokes (or grace-expires) the old default key.

    The new raw bearer token is printed to stdout exactly once.
    Store it securely — the server does not retain the plaintext.
    """
    key = _resolve_key_or_exit(api_key)

    body: dict[str, object] = {}
    if grace_str is not None:
        try:
            grace_seconds = _parse_grace(grace_str)
        except click.BadParameter as exc:
            click.echo(f"Error: {exc}", err=True)
            raise SystemExit(1) from exc
        body["grace_seconds"] = grace_seconds

    headers = {"Authorization": f"Bearer {key}"}
    base_url = api_url.rstrip("/")

    resp = _send_or_exit(base_url, lambda: httpx.post(f"{base_url}/keys/rotate", headers=headers, json=body))
    if resp.status_code != _OK_STATUS:
        # echo_body=False: the body of a failed rotate is never printed, only the server's detail.
        click.echo(_error_message(resp, echo_body=False), err=True)
        raise SystemExit(1)
    data = _object_body_or_exit(resp)
    new_token = data.get("token")
    if not isinstance(new_token, str) or not new_token:
        _exit_unexpected_body("'token' is missing or not text")

    # S22: warning banner on stderr first, then metadata on stderr, token on stdout only.
    click.echo(_STORE_TOKEN_WARNING, err=True)
    if not json_flag:
        click.echo("Key rotated:", err=True)
        click.echo(f"  new_key_id: {_clean(str(data.get('new_key_id', '')))}", err=True)
        for field in ("old_key_id", "old_key_status", "old_key_expires_at"):
            if data.get(field):
                click.echo(f"  {field}: {_clean(str(data[field]))}", err=True)

    if json_flag:
        _echo_json(data)
    else:
        # Raw token to stdout only (S22).
        click.echo(new_token)
