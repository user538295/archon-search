# Feature Brief: Keys (create, list, revoke, rotate) on one shared service (REST, MCP, CLI)

**Story Points:** 8 — estimated 2026-12-19 with /estimate

Slice S7 of the [interface parity roadmap](./roadmap.md). It follows the rules C1-C14 of [Brief 00](./00_service_layer_foundation_brief.md) and the pattern of slices S1-S6 (latest: [S6 brief](./06_job_resume_and_cancel-brief.md)). The roadmap line reads "S7 Keys (create, list, revoke, rotate): converge; CLI `key create --admin`; pin that a revoked key is rejected on the next request". All four operations already exist on REST, MCP and the CLI, so this is a convergence slice with two additions: the CLI can create admin keys, and the "revoked key is rejected" rule is locked in by tests on every interface.

## Problem

The key operations are written twice: once in `server/routes_keys.py` and once in `server/mcp.py` (the `create_key`, `list_keys`, `revoke_key` and `rotate_key` tools). Only the authorization policy is shared (`services/authz.py`). The two copies already disagree: MCP returns dates as `str(datetime)` (`2030-01-01 00:00:00+00:00`) where REST returns ISO 8601, and MCP responses are not schema-validated. The CLI cannot create an admin key and `key list` does not show which keys are admin, so an operator following D3 ("to elevate, issue a new admin key; to de-elevate, revoke it") has to call REST by hand. The rule "a revoked key stops working on the next request" is tested only against REST routes, never against `/mcp`, an open MCP session, or the CLI on a real server.

## Goal

An operator, an agent and an API client create, list, revoke and rotate keys with the same rules and the same wire shapes, from one `KeysService` code path. `archon-search key create --admin` issues an admin key and `key list` shows it. After a revoke from any interface, the revoked token gets `401` on the very next request on REST and on `/mcp`, including from an MCP session opened before the revoke.

## Users & Context

- Operators who need an admin key for a short job or for an MCP agent that runs admin tools (S15, S22-S24, S27 depend on this) and want to remove it afterwards with one command.
- Agents (MCP) that manage keys of their own namespace.
- API clients (REST): same routes; only the wire details listed in Key Decisions change.

## Core Flow

1. An admin runs `archon-search key create --namespace NS --admin [--expires 7d] [--label L]`. The raw token goes to stdout once, the metadata (now including `admin: true`) to stderr. With `--admin` and no `--expires`, a warning on stderr says the admin key never expires and can be revoked with `key revoke <id>`.
2. `key list` (and `list_keys`, `GET /keys`) shows each key with its admin flag, status and expiry. Active keys by default, with the count of hidden revoked keys.
3. An admin revokes the key (`key revoke <id>`, `revoke_key`, `DELETE /keys/{id}`). Revoking again succeeds with no change. An unknown id, or an id the caller may not touch, answers "not found".
4. The next request that carries the revoked token gets `401`, on REST and on `/mcp`, with no restart. A call already running when the key is revoked finishes.
5. An admin rotates the default key (`key rotate`, `rotate_key`, `POST /keys/rotate`). The old default key is rejected on the next request, or after the grace period when one is set.
6. A non-admin key still creates, lists and revokes only non-admin keys of its own namespace, and can never create an admin key.

## In Scope

- `KeysService` with `create`, `list`, `revoke` and `rotate`, each with its own command and outcome types, reusing `ServiceError`, the shared wire text and the policy in `services/authz.py`. The rotate use case (`rotate_and_persist_default_key`, the rotation lock, the `ARCHON_SEARCH_API_KEY` conflict) is called from the service, not from two adapters.
- `POST /keys`, `GET /keys`, `DELETE /keys/{key_id}`, `POST /keys/rotate` and the four MCP tools rewritten as adapters.
- MCP key tools return Pydantic-validated responses (the `KeyCreateResponse`, `KeyListResponse`, `KeyRevokeResponse`, `KeyRotateResponse` shapes REST already uses). Tool count stays the same.
- CLI: `key create --admin` and the no-expiry warning; `key list` shows the admin flag; the CLI moves onto the shared CLI helpers and the `--json` convention where it does not use them yet.
- Revoked-key tests, one matrix: revoke through REST, through the MCP tool and through the CLI; then call REST and `/mcp` with the old token, and call `/mcp` from a session opened before the revoke. One CLI smoke on a real server (revoke, then a REST call returns `401`).
- Parity registry row (service methods set, field-level mapping of the key fields across REST, MCP and CLI), adapter-thinness test extended to keys, characterization tests for the REST behaviour that stays, docs and `BREAKING.md`.

## Out of Scope

- An in-place admin toggle: the admin flag stays immutable (D3, standing waiver).
- A required expiry on admin keys: decided against, see Key Decisions.
- Rotating a key other than the default key (a "replace key X, keep its namespace" operation): new feature, not parity.
- Managing `[namespaces]` TOML tokens through the API: they stay file-managed (`id: null`, hint text kept).
- Cancelling a call already running when its key is revoked: the rule is "next request".
- Provisioning the dedicated MCP key of D3: it is an ordinary `key create`; only the docs name it.
- The `422` body that echoes rejected input (cross-cutting fix X1, its own slice). The service must not add a new echo: the MCP `invalid expires_at: <parser text>` message is replaced by a fixed text.

## Key Decisions

- **Admin keys may have no expiry** (decided): `--admin` without `--expires` is allowed, with a CLI warning. A required expiry would break REST and MCP callers that create admin keys today, and the default key is already a permanent admin key. An admin key is removed by revoking it.
- **REST is the reference** (D5, D10): on a conflict between REST and MCP the REST value wins. MCP dates become ISO 8601 and MCP responses become schema-validated. This is a visible change for MCP clients and goes into `BREAKING.md`.
- **The revoke pin covers every interface** (decided): revoke through each of the three, reject on both REST and `/mcp`, plus an already-open MCP session and a real-server smoke.
- **A past `expires_at` stays accepted** (decided): `KeyStore.create` checks only the timezone, and that does not change in this slice.
- **The current default key cannot be revoked, on any interface** (decided, option C): `revoke` of the record that matches the server's current default key is refused with one fixed message that points to `key rotate`. Verified in code: revoking it would lock out REST, `/mcp` and the CLI alike (`middleware_auth.authenticate_token`, step 3), and the way back is local file edits plus a restart. No parity exception is needed, because all three interfaces behave the same.
- **Revocation is next-request**: the middleware reads the key store on each request (`KeyStore` re-checks `keys.json` by file signature), so no cache or push is added.
- **One authorization point**: the service calls `services/authz.py`; adapters pass the caller identity (D8).

## Edge Cases & Constraints

- Revoke an already-revoked key: success, no write.
- Revoke the literal id `null` (TOML synthetic key): "not found" with the existing hint to edit `archon-search.toml`.
- A non-admin asks to revoke another namespace's key or an admin key: "not found", so the key's existence is not revealed.
- A non-admin asks for `admin: true`, or a foreign namespace, on create: `403` with the existing fixed texts.
- A key revokes itself: allowed, and its next request is `401`. The one exception is the current default key (see Key Decisions): the revoke is refused and the key keeps working. The original default key has no record or id, so a revoke by id never reaches it; only the record a rotation creates can be named.
- `ARCHON_SEARCH_API_KEY` set and rotate called: conflict, as today, on all three interfaces.
- `keys.json` unreadable: fixed sanitized text (`KEY_STORE_UNREADABLE_DETAIL`), never `str(exc)`.
- Invalid `status` on list, out-of-range `grace_seconds` on rotate, naive `expires_at` on create: one validation outcome with the same text on REST (`422`), MCP and CLI.
- An MCP session opened with a key that is later revoked: its next MCP request is `401`; the session binding to the credential is unchanged.

## Open Questions

- How the service recognizes "the current default key's record": compare the stored hash with the hash of `app.state.api_key` (the rotation use case already reads that token), and what the refusal is called in the shared error tables (a `forbidden` or a `conflict`).
- Whether the service owns the CLI warning text (shared with REST and MCP as a response note) or the CLI prints it alone.
- How the real-server smoke gets an open MCP session cheaply (the existing MCP smoke harness in `tests/integration/test_mcp_smoke_t1.py`).

## Future Iterations

- Rotate any managed key, not only the default one.
- An optional server setting that requires an expiry on admin keys.
- A CLI-only way to revoke the default key (the owner first chose this, then chose to refuse it everywhere); add it only if operators ask.
- Cancel in-flight calls and open MCP streams when their key is revoked.
- Update a key's label or expiry in place.

## Recommendation

Build it now: it is the last prerequisite for the admin-operation slices (S15, S22-S24, S27), and the duplication is small enough to remove in one pass. The hardest part is proving the revoke rule on `/mcp` with an open session without a flaky test. Do not compromise on a single service path for rotate (its lock and conflict guard) or on keeping error texts fixed.

---

## References

- **Team plan:** [07_keys-team-plan.md](./07_keys-team-plan.md)
