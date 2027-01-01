**Purpose**: Document the threat model, authentication, ACL semantics, and privacy guarantees of `archon-search`.
**Audience**: Operators and security reviewers of a local `archon-search` deployment.
**Status**: Draft
**Last reviewed**: 2026-12-21
**Next review**: 2027-03-21

# Security and Privacy Architecture

archon-search is designed as a **local, single-user service**. It does not implement multi-tenant isolation, user accounts, or any external-facing controls. The bearer-token API and namespace-scoped ACL exist to keep stray local clients (and a small number of cooperating LLM agents) from reading each other's data — not to defend against a hostile process running as the same Unix user.

See also: [100_system_architecture_overview.md](100_system_architecture_overview.md), [120_services_and_integration_architecture.md](120_services_and_integration_architecture.md), [160_operational_readiness_monitoring_and_reliability.md](160_operational_readiness_monitoring_and_reliability.md).

## Principles

1. **Local trust boundary.** The threat model assumes anything running as the same OS user is trusted; the server binds to `127.0.0.1` by default.
2. **Bearer auth on every endpoint except `/health` and `/ready`.** No anonymous access to data planes.
3. **Privacy is structural, not procedural.** The telemetry schema cannot represent a raw query — there is no field for it and no factory that accepts one.
4. **No outbound network calls for telemetry.** `export_enabled` is silently coerced to `false`; nothing leaves the host. **Exception (C4/C5)**: when `[hyde] enabled = true` and a caller sends `hyde=true`, or when `[rag_fusion] enabled = true` and a caller sends `rag_fusion=true`, the raw query is sent to the configured LLM provider — `anthropic` (default) or `openai` send it to that vendor's API over the internet; `claude_cli` sends it to Anthropic's API via a local Claude Code subprocess; `ollama` and `llama_cpp` (LLCP) send it only to a local server process and it never leaves the host. All five are explicit operator opt-ins; see the HyDE and RAG Fusion sections under Privacy. The two features are mutually exclusive per request. The same provider set, and the same local-vs-external transmission split, applies to `[graph] provider` (LLM-backed graph enrichment) — see the Graph enrichment section under Privacy — and to `[description] provider` (collection descriptions, off by default), which sends open chunk excerpts of a collection, never a query — see the Collection description generation section under Privacy.
5. **ACL is default-open for documents that declare none, and fails closed for a declaration that cannot be used.** Documents without an explicit `_acl` are visible to all namespaces. A declared ACL that is unusable (an invalid type, all-invalid names, or an `.acl` sidecar that is a symlink, oversized, non-UTF-8 or unreadable) denies instead of opening, with a warning; partially valid lists keep their valid names. Nothing crashes.
6. **Namespaces are enforced on the server, not just labels.** A collection name is owned by the namespace that created it and the store refuses any other namespace — the admin key included — with a fixed text that names no owner. The one exception is deleting a single document: an admin key deletes it (hidden documents included) in any namespace's collection, over REST, MCP or the CLI, because the service acts under the owner's namespace; a delete in another namespace writes an `info` audit line. The default key is an admin key on MCP too, so give agents a non-admin key. Operations that are not scoped to one namespace (default-key rotation, `/sync`, backup and maintenance triggers, telemetry, adding a folder to the collection list and deleting a collection whose folder is on it, over REST, MCP or the CLI) need an **admin key**; see [`../SecurityGuide/03_authorization_and_acl.md`](../SecurityGuide/03_authorization_and_acl.md).

## Threat model — scope and non-scope

In scope:
- Casual misuse by a second local client that doesn't have the API key.
- Cross-namespace data leakage when multiple cooperating clients share one server.
- Accidental persistence of user query text (privacy regression).

Out of scope:
- Hostile processes running as the same OS user (can read `.search.env`, the LanceDB files, and the logs directly).
- Multi-tenant SaaS deployment (the service is not designed for it).
- Network-level attacks against the loopback interface.
- Supply-chain integrity of dependencies.

## Authentication

### Key bootstrap (`archon_search/key_manager.py`)

`load_or_generate_key()` resolves the **default** API key from the first source that succeeds, in this priority order:

1. `ARCHON_SEARCH_API_KEY` env var — must be lowercase hex of at least `MIN_API_KEY_LENGTH` (32) characters. Any other non-empty value raises `ConfigError` (the server refuses to start; the message names the rule, never the value).
2. Key file — by default `~/.archon-search/.search.env`; `ARCHON_SEARCH_KEY_FILE` overrides the path. File must contain a line `ARCHON_SEARCH_API_KEY=<hex>` obeying the same rule. A file that exists but cannot be read, or holds an invalid key, raises `ConfigError` and is left untouched (a new key is never generated over it).
3. Auto-generation — `secrets.token_hex(32)` writes a 64-char hex key through the durable helper `_durable_io.atomic_write_bytes(..., replace=False)` (mode `0600` set at creation; the file is published with `os.link`, so a generated key never overwrites an existing file; fsync file → link → fsync parent dir; see the [durability contract](130_data_architecture_and_persistence.md#durability-contract)). Concurrent first-start writers collide on the link, and the loser adopts the key already on disk.

TOML `[namespaces]` tokens must be at least 32 printable ASCII characters without whitespace, and may not equal the default key (that would shadow it and demote it from admin). All token comparisons are on bytes; a non-ASCII or empty `Authorization` token is a `401`, never a `500`.

### Managed key store (`archon_search/key_manager.py` — D7)

D7 introduces `KeyStore`, a durable multi-key store backed by `get_data_dir() / "keys.json"`. Operators issue, revoke, and rotate keys **without restarting the server**. Key properties:

- Raw bearer tokens are **never stored** — only their SHA-256 hex digest (`token_hash`) is persisted. The raw token is printed once at creation time and never retrievable again.
- `keys.json` is written with mode `0o600` via `atomic_write_bytes`. An internal `asyncio.Lock` serialises all read-modify-write cycles.
- `active_keys()` stats `keys.json` on every call and re-parses it only when `(st_mtime_ns, st_size, st_ino)` changed (the cache is dropped on the store's own writes), so a revoke by another process is seen on the next read. `load()` hands out copies, and a transient read error is not cached as an empty store. `KeyRecord.admin` carries the admin capability: the default key is admin, TOML tokens never are, and a legacy managed record without the field is admin only when it is managed (has an `id`) and in the `default` namespace. Managed keys are checked before TOML namespace tokens in the middleware dispatch order.
- Expiry is enforced via wall-clock comparison: `expires_at > now` (strict). A key at exactly its expiry instant is considered expired.
- The first INFO log for an expired key is emitted once per key ID per process lifetime (suppressed by `_logged_expired_ids: set[str]`).
- A `keys.json` that exists but cannot be read or parsed (an `OSError`, empty, unparseable JSON, non-array JSON, or any record failing Pydantic validation) triggers an ERROR log. Reads (`load()`, `active_keys()`, `list_keys()`) treat it as an empty store, so the server starts and the default env/file key and TOML `[namespaces]` tokens still authenticate. Mutations fail closed (`KeyStore._load_for_update` raises `KeyStoreUnreadableError`): `create()`, `revoke()`, the rotation and the startup write of the TOML records refuse to write rather than overwrite the file with only their own records, which would delete every managed key. REST answers `500` and MCP `internal_error` with `KEY_STORE_UNREADABLE_DETAIL` (`KeysService` raises it as the `key_store_unreadable` kind; its `revoke` reads strictly for every caller, so the default-key guard below never takes an unreadable store for an empty one); startup logs an ERROR and leaves the file unchanged.
- TOML `[namespaces]` tokens are loaded at startup as synthetic `KeyRecord` objects (no `id`, `status="active"`, no expiry). They cannot be revoked via the CLI/API; manage them by editing `archon-search.toml` and restarting.
- **Rotation guard**: after `POST /keys/rotate`, an old default token that had a managed record is marked `status="revoked"` (or grace-expired) in `keys.json`; one that never had a record (auto-generated or installer-written) gets a grace record only when `grace_seconds > 0` (`KeyStore.record_rotation`). The middleware performs a negative check before accepting the token via the legacy `api_key` fallback: if the token hash matches a revoked or expired managed key record, the request is rejected even if the raw token still matches the legacy default key.
- **One current default key for REST and MCP**: the legacy fallback compares against `app.state.api_key`, which both the REST middleware and the mounted `/mcp` middleware read per request (`APIKeyMiddleware(api_key_state=app.state)` via `create_mcp_http_app`). A rotation through `POST /keys/rotate` or MCP `rotate_key` replaces it only after `.search.env` and `keys.json` are written, so the old default key stops authenticating on both transports at once (or when its grace window ends), record or not. `KeyStore.rotation_lock` serializes rotations within the process.
- **`ARCHON_SEARCH_API_KEY` wins unconditionally**: when the env var is set, `POST /keys/rotate` returns `409`. The env var cannot be overridden by `keys.json` state.
- **One authorization point for key management**: `KeysService` (`services/keys_service.py`) is the only caller of the key rules in `services/authz.py` (`authorize_key_create`, `authorize_key_listing_namespace`, `can_manage_key`, `caller_may_revoke`), and checks `require_admin` for a rotation, and re-raises a `ForbiddenError` as the `key_forbidden` kind with its fixed text (the admin-only routes that are not about keys reach `require_admin` through `require_admin_dependency`; `POST /keys/rotate` has that dependency too, which answers a non-admin caller before the body's fields are validated; a body that is not JSON is a `422` first, whoever the caller is). The key routes and MCP tools hold no key-store call and no authorization rule beyond that one dependency (`tests/test_adapter_thinness.py` scans them), so REST, MCP and the CLI, which calls REST, cannot drift. Authorization runs first on every operation: an unauthorised caller learns nothing about a namespace name, and a non-admin caller that revokes another namespace's key, or an admin key, gets the same `404` as for an unknown id.
- **The current default key cannot be revoked**: revoking it would lock every client out. `KeysService.revoke` refuses the active record whose `token_hash` equals the hash of the current default token (`409`, wire code `conflict`; hashes compared with `hmac.compare_digest`) inside `KeyStore.rotation_lock`, so a concurrent rotation cannot change the default key between the check and the write. The current token is `app.state.api_key` on REST and on the mounted `/mcp`, and `key_manager.peek_key()` (read-only: it never creates `.search.env` or changes its permissions) on `mcp.create_app` called without `api_key_state` (`create_mcp_http_app` seeds a live state when given none, so a mounted or HTTP-served MCP never takes this path). A revoked record is never guarded, so a repeat revoke stays idempotent; `key rotate` is the way to replace the default key. While `ARCHON_SEARCH_API_KEY` is set the refusal says to unset it and restart first, because a rotate answers `409` then.
- **A revoked key is refused on its next request**: the middleware checks managed keys on every request, so a revoke through REST, MCP or the CLI takes effect at once on REST and on `/mcp`, an MCP session opened before it included (`401`; the middleware rejects the token before the MCP library compares the session's credential). No restart is needed.

### File permissions

- The key file (`.search.env`) is created with mode `0600` (owner read/write only) at creation time by `atomic_write_bytes` — there is no chmod-after-rename window on the write path.
- `keys.json` is also written with mode `0600` on every `atomic_write_bytes` call.
- On subsequent reads, if the mode has drifted, `_chmod_600` attempts to retighten it. Failure is logged as a warning, not fatal.
- On Windows, the read-path chmod step is skipped (`key_manager.py`, `_chmod_600`).

### Bearer enforcement (`archon_search/server/middleware_auth.py`)

- Every request except `/health` and `/ready` requires `Authorization: Bearer <token>`; `/docs`, `/redoc` and `/openapi.json` are exempt only when `[server].docs_enabled = true` (default `false`: the first two do not exist and `/openapi.json` needs a token). A request body over `[server].max_request_body_mb` is refused with `413` before authentication.
- **Admin scope.** `AuthIdentity.admin` (set by the middleware, enforced by the policy in `services/authz.py` for REST and MCP alike) gates admin-only routes with `403` (and, through `CollectionRegistryService`, `add_collection` and a delete of a folder on the collection list; a name the caller cannot see stays "not found"); see [`600_api_reference_or_public_interface.md`](600_api_reference_or_public_interface.md#authentication). The flag is read from the record of the authenticated key whatever its namespace, so a managed key created with `--admin` for namespace `NS` is an admin key for key management in every namespace and for every admin-only operation, while its searches and ingests stay in `NS` (a single-document delete is the exception: it reaches every namespace); TOML namespace tokens are never admin. A configured folder's name with nothing stored under it cannot be taken by a non-`default` namespace, admin or not: the store refuses an ingest or import that would create it (`collection name is not available to this namespace`). An admin key has no expiry unless one is set (the CLI warns), so give it `--expires` or revoke it when the job is done.
- **D7 dispatch order (with early-exit on managed-key match):**
  1. Managed keys (`key_store.active_keys()`) — token hash computed once per request via `sha256(token).hexdigest()`, compared with `hmac.compare_digest` against each record's `token_hash`. Exits loop on first match (constant-time per comparison; both operands are 64-char hex strings). If a match is found and `request.state.namespace` is set, processing continues.
  2. TOML `[namespaces]` loop — no early `break` (preserving the pre-D7 timing-safe design).
  3. Default `api_key` legacy fallback — before accepting, performs a negative check: if the token hash matches a revoked or expired managed key record, the request is rejected with `401` even if the raw token matches `self._api_key`.
- On all paths, a successful match stamps `request.state.namespace`; the rest of the app uses that to scope reads and writes.
- Failure → `401` with `WWW-Authenticate: Bearer`, empty body.

### Unauthenticated endpoints

`GET /health` and `GET /ready` are both reachable without auth. `/health` returns only `{"status": "running"}` (no version, no MCP bind address — `GET /status` has those, authenticated). `/docs`, `/openapi.json`, and `/redoc` are reachable without auth only when the operator sets `[server].docs_enabled = true`; they expose schema only, not data.

**Threat-model rationale for unauthenticated `/ready`**: `/ready` is a readiness probe — it answers whether the service's storage layer is connected, the startup model warm-up (run on every start) and the background model validation have finished (or warm-up failed), and the lifespan's startup collection sync has finished. It returns `{ready: bool, checks: {storage: "ok"|"fail", models: "pending"|"ok"|"warn"|"fail", sync: "pending"|"ok"|"warn"|"fail"}}` (`checks.models` reports model warm-up and the D6 background model-validation state; `checks.sync` reports the startup-sync state; only `"pending"` in either gates `ready` — `"warn"`/`"fail"` in both are purely informational) and nothing more: no document counts, no collection names, no version string, no user data. An attacker who can reach the loopback socket already has more sensitive information (the process is running, port is open) than `/ready` reveals. Supervisor tooling (e.g. a load-balancer health check, an install script waiting for warm-up) needs this signal without holding the API key. Withholding it would force the API key into infrastructure-level probing scripts, which is a worse security posture than exposing a no-data probe. `/health` (liveness) and `/ready` (readiness) are intentionally separate endpoints with different shapes — `/health` returns `{status, version}` and is never `503`; `/ready` returns `{ready, checks}` and returns HTTP 503 when the storage layer is unavailable, while the startup model warm-up or the background model validation is still running, or while the lifespan's startup collection sync is still in progress.

## Authorization (ACL — `archon_search/acl.py`)

ACL is **per-chunk**, stored as a nullable `list<utf8>` column on every chunk table (added by `store.py::migrate_acl`).

### Semantics (`is_acl_allowed`)

| Stored `acl` value | Meaning | Result |
|--------------------|---------|--------|
| `None` (NULL) | open — no restriction | every namespace passes |
| `[]` (empty list) | `deny-all` sentinel | no namespace passes |
| `["a", "b"]` | allow-list | only namespaces `a`, `b` pass; comparison is case-sensitive |

Empty namespace (`""`) always fails closed against a protected chunk.

### Source resolution (`resolve_acl`)

For each document, the effective ACL is:

1. Front-matter `_acl` key if present (highest precedence).
2. Sidecar file `<doc>.acl` if present.
3. Otherwise → `None` (open).

If both exist, front-matter wins and a warning is logged.

**S293 — step 2 does not run for an inline-ingested document.** `resolve_acl(..., allow_sidecar=False)` skips the sidecar entirely when the caller is `ingest_documents`, so an inline document resolves to its front-matter `_acl` or to `None` (collection default). The `source_path` there is untrusted client input naming no file the client placed on the host: probing `<source_path>.acl` would let a caller apply an arbitrary server file's contents as the document's ACL, and reveal whether any given server path exists.

`resolve_acl()` returns a named `AclResolutionResult` dataclass (`acl`, `source`, `sidecar_path`, `warnings`). The `source` field is a three-way enum: `"frontmatter"` | `"sidecar"` | `None` (no rule configured). `pipeline.py` synthesizes `"collection_default"` when `resolve_acl` returns `source=None` — this distinguishes "intentionally open by default" from "pre-G15 chunk with unknown provenance" (`source=null`).

**Maintenance retries never widen access.** A failed path ingest the maintenance loop retries re-applies the original request's `chunk_scopes` and `ingested_by` (with its `chunk_ttl_seconds`, `glob_pattern` and submitted path), which `POST /ingest` persists on the job as `ingest_options` in the jobs file (`make_retry_dispatcher`, `archon_search/server/routes_jobs.py`); a `FAILED` ingest job without stored options is moved to `FAILED_EXPIRED`, never retried with request defaults that would drop its scopes (`archon_search/jobs/maintenance_loop.py`).

### ACL provenance columns (g15)

Three nullable per-chunk columns capture ACL provenance at ingest time so the information is available without re-reading the source file at query time:

| Column | Type | Meaning |
|--------|------|---------|
| `acl_source` | `utf8 \| null` | `"frontmatter"`, `"sidecar"`, `"collection_default"`, or `null` (pre-G15 chunk) |
| `acl_sidecar_path` | `utf8 \| null` | Path to the `.acl` sidecar relative to `collection_root`; basename-only for REST/MCP ingests; `null` when source is not `"sidecar"` |
| `acl_warning` | `list<utf8> \| null` | Structured warnings from all fail-open branches (see below) |

Added via `migrate_acl_provenance` — an idempotent `IN_PLACE add_columns` migration applied automatically at server startup (same pattern as `migrate_acl`). No `STORE_SCHEMA_VERSION` bump (chunk-table-only change). Pre-G15 chunks read `null` for all three; no backfill.

### `acl_gate` — per-result ACL audit object (g15)

`POST /search` and `POST /search-with-context` accept `acl_context: bool = false`, as do the MCP tools `search` and `search_with_context` and the CLI `--acl-context` flag. When `false`, the `acl_gate` key is still serialized on every result (every hit's `result` for the search-with-context surfaces), as `null` (OpenAPI lists it as optional only because it defaults to `null`). When `acl_context` is `true`, every result carries an `acl_gate: AclGateSchema` object; the neighbour chunks of `search_with_context` (`context_before` / `context_after`) never carry one:

| Field | Type | Meaning |
|-------|------|---------|
| `allowed_principals` | `list[str] \| null` | Namespaces on the allow-list (`null` = open to all) |
| `source` | `"frontmatter" \| "sidecar" \| "collection_default" \| null` | Where the ACL rule came from (`null` for pre-G15 chunks) |
| `sidecar_path` | `str \| null` | Relative path to the `.acl` sidecar (when `source="sidecar"`) |
| `warnings` | `list[str]` | Non-empty for any fail-open case; always a list, never `null` on the wire |

`POST /explain` and the MCP `explain` tool always populate `acl_gate` on every `ExplainResult` (no flag required). `ExplainNearMiss` does not carry `acl_gate` — near-misses are ranking rejects, not ACL rejects.

**Security note**: `allowed_principals` exposes the full allow-list to any authenticated caller with `acl_context=true`. This intentionally leaks cross-tenant principal names in multi-tenant deployments. Accepted trade-off; no privilege gate exists in the current auth model.

### Robustness (fail closed with warning)

`parse_acl_value` and `read_acl_sidecar` **fail closed**: a declaration that exists but cannot be used denies (`acl == []`), because leaking restricted content is not recoverable while denying is (fix the value, reindex). All such branches surface as structured `warnings` (returned, not only logged) in `AclResolutionResult.warnings` and stored in the `acl_warning` column: an invalid `_acl` type, an `_acl` whose names are all invalid, ACL sidecars larger than `_ACL_SIDECAR_MAX_BYTES = 65536`, symlinked sidecars, non-UTF-8 or unreadable sidecars, and `deny-all` mixed with only invalid entries; a front-matter `_acl` that shadows a sidecar also warns (the front-matter value is used). A partially valid list narrows to its valid names. Only a document that declares nothing is open (`None`). Graph routes, MCP graph tools, `GET /collections/{name}/documents` and MCP `list_documents` filter ACL-hidden chunks like search does. The reserved word `deny-all` cannot be used as a namespace identifier (`is_acl_namespace_valid`).

```mermaid
flowchart TD
    A[Request token] --> B{Bearer match?}
    B -- no --> C[401]
    B -- yes --> D[resolve namespace]
    D --> E[Search returns candidate chunks]
    E --> F{chunk.acl}
    F -- None --> G[allow]
    F -- "[]" --> H[deny]
    F -- "list" --> I{namespace in acl?}
    I -- yes --> G
    I -- no --> H
```

The filter is applied in the pipeline after retrieval; see `acl.py::apply_acl_filter`.

## Ingest input safety (A5a)

The ingest entry points — REST `POST /collections/` and `POST /ingest`, MCP `add_collection`, `ingest_file`, `ingest_directory` and `ingest_documents` (each document's `source_path`) — validate the caller-supplied path, in `CollectionRegistryService` or `IngestService`, through `validate_ingest_path` (`archon_search/_path_safety.py`) before any filesystem read. It rejects empty / whitespace-only input, NUL bytes, non-absolute paths (after `expanduser()`), and any path whose `Path.parts` contains a `..` traversal segment. HTTP rejections are `HTTPException(400, detail="path is unsafe: <reason>")`; MCP rejections are `McpErrorResponse(code="path_unsafe", error=<the same text>)`. Authentication fires first — an unauthenticated unsafe-path request gets 401, not 400.

**Read scope (SecReview #3, 2026-10-25).** After the syntactic check, `validate_ingest_source(path, policy, admin=...)` applies `IngestPathPolicy` (`_path_safety.py`, built by `ingest_path_policy.py`), which compares by device and inode so symlinks and letter case cannot bypass it, and neither can a hard link to a server state file or a system file (a hard link to a credential-named file such as `.env` is caught only when a credential-named link to it is in the same directory: `check_secrets` lists that directory for a regular file with `st_nlink > 1`, skips the listing when `probe_content` is off and denies when the listing fails; a link from a different directory is not detected):

- **Always denied, for every key:** the data directory, the database, backup and telemetry directories, the key file, `keys.json`, `.secrets.env`, the config file, the job store file (`archon-search-jobs.json`), the sync-suppression sentinel and the log file (listed one by one in `deny_files` so a hard link to one of them is matched by inode), `/proc`, `/sys`, `/dev`, and credential material — `.ssh`/`.aws`/`.gnupg`/`.kube`/`.docker`/`.azure`/`.oci`/`.config/gcloud`/`.config/gh`/`.mozilla` anywhere in the path, `id_*`, `*_rsa*`, `.env` and `.env.*`, `*.pem`, `*.p12`, `*.pfx`, `*.keystore`, `*.jks`, `.netrc`, `.npmrc`, `.pypirc`, `.git-credentials`, `.pgpass`, `.search.env`, `.secrets.env`, `keys.json`, `/etc/passwd`, `shadow`, `gshadow`, `sudoers`, `/etc/ssl/private`, `/root`, `/var/root`, browser profiles and macOS Keychains. A `*.key` file is denied only when it starts with a PEM header (or cannot be read), so Keynote decks pass. The pipeline applies this secret deny to every ingest, including operator-trusted `[collections]` paths, which skip only `allowed_roots`.
- **`[ingest].allowed_roots`** scopes client-supplied paths when the list is non-empty (`outside_allowed_roots`).
- **A symlink to a file as the ingest `path`** (its last component; a symlink to a directory is accepted) is refused with `symlink_path`, after the policy check on the resolved target so a link to a denied or out-of-roots file keeps `denied_location` / `outside_allowed_roots`. A symlinked parent directory is accepted. `archon-search ingest --path` resolves the path client-side before sending it, except that a final symlink to a file (or a dangling link) is sent as the link, with only its parents resolved, so it is refused too; `collection add` sends the path as typed and is refused for a symlink to a file. This is a hygiene control, not a boundary: a client can resolve the link itself, and the deny list and `allowed_roots` already police the target.
- **Non-admin keys** may supply a path only when `allowed_roots` is non-empty (`allowed_roots_required`, fixed wire text). Admin keys, inline `documents` and single-key deployments are unaffected; the server logs one startup WARNING when non-admin keys exist and the list is empty.
- **Reads:** `parse()` opens only regular files (no symlinks, FIFOs or devices); plain-text and HTML go through `O_NOFOLLOW` plus `fstat`. Directory ingest enumerates under `[ingest].max_discovered_files` (off the event loop), skips hidden directories (except denied credential or server-state ones, opened only to count their files), `node_modules`, `__pycache__`, `venv` and `site-packages`, and logs one INFO line with the count skipped in denied locations. The CLI ingest surface proxies to the server, so the same policy applies.

**Limits on MCP ingest (roadmap S16).** The three MCP ingest tools obey the limits of REST `POST /ingest`: they take one slot of `[ingest].max_concurrent_tasks` (`ingest_busy`), apply `[ingest].max_file_mb` to a single file and to each document, and the request-body limit covers the `/mcp` mount. A call holds its slot until the ingest ends and cannot be cancelled by the client (a disconnect, a session end and `notifications/cancelled` are ignored once it started), so long folder loads can keep REST and `add_collection` at `ingest_busy`; set `[ingest].parse_timeout_seconds` so a wedged parse cannot hold a slot until a restart.

**Prepared text can replace an indexed file.** `documents` (REST, `ingest_documents`, `ingest --documents`) needs no file: a `source_path` equal to that of an indexed file replaces the file's content, and the new chunks carry no `.acl` sidecar rule (their ACL comes from front matter or the collection default). Any key that can ingest into the collection can do this, agents included.

## SQL boundary defense-in-depth (A5b)

The modules that build LanceDB (DataFusion) `where` / `delete` / `count_rows` predicates include `store.py` (from `name`, `namespace`, `doc_id`, constructed `chunk_id`), `file_memory_store.py` (from `collection`, `doc_id`) and `graph_store.py` (from `collection`, `namespace`, `doc_id`, `entity_id`, `entity_name`). The **primary** security boundary remains the upstream regex gates, which make injection unreachable today: `_COLLECTION_RE` (name), `_DOC_ID_RE` (doc_id) and `_CHUNK_ID_RE` (`[a-f0-9]{64}-[0-9]{6}`, matched in full by `is_valid_chunk_id`, which `validate_chunk_record` applies per chunk at the top of `ingest_chunks`) live in `store.py`; `_validate_namespace` / `_NAMESPACE_RE` (namespace) live in `constants.py`, shared with every other module that validates a namespace.

As defense-in-depth, the rule is that **every value interpolated into a predicate passes through `_sql_quote_str`** (`store_filters.py`) — never through bare f-string interpolation. Two composition styles satisfy that rule, and both are in use:

1. The `_where_eq` / `_where_in` helpers, which call `_sql_quote_str` internally. The pair lives in `store_filters.py` and is shared by `store.py` and `file_memory_store.py`; `graph_store.py` keeps its own copy (a near-duplicate, differing only in the `_where_in` parameter type and the docstrings) — deliberate, but it means a change to the quoting contract has to be made in both places.
2. Direct `+` concatenation of already-quoted `_sql_quote_str(...)` fragments, where a predicate needs an operator or a compound shape the helpers do not express. In `store.py`: the TTL predicates in `list_expiring_documents`, `prune_expired_chunks`, `count_expired_chunks`, and the empty-language predicate in `count_untagged_language_chunks`. In `graph_store.py`: the `source_node_id IN (…) OR target_node_id IN (…)` edge predicates in `get_neighbours` and `get_edges_for_nodes` (both concatenating two `_where_in` results), and the `lower(entity_name) IN (…)` predicate in `find_nodes_by_name` (concatenating a `", ".join(_sql_quote_str(…))` item list).

An f-string is also still used to wrap an *already-composed, already-quoted* fragment in `store.py`'s `migrate_per_collection_model` (`f"({ns_predicate} OR namespace IS NULL)"`) — the f-string interpolates a safe fragment, not a caller-supplied value.

The rule reaches beyond `where` / `delete` / `count_rows`: `table.add_columns({"col": …})` dict values are **raw SQL expressions evaluated per row**, unlike `table.update(updates=…)`, which binds literals. `migrate_namespace` therefore passes its backfill value through `_sql_quote_str` (`add_columns({"namespace": _sql_quote_str(DEFAULT_NAMESPACE)})`), and the CI guard below has a dedicated `add_columns` pattern for it.

Be precise about the strength of that quoting. `_sql_quote_str` wraps the value in single quotes and **doubles internal single quotes only** (`O'Reilly` → `'O''Reilly'`); it escapes no backslash, no NUL, nothing else. That is correct — and sufficient — for the DataFusion SQL dialect LanceDB parses, where doubling *is* the whole of string-literal escaping and there is no C-style backslash escape to neutralise (verified empirically against LanceDB 0.36.0: a trailing backslash inside a quoted literal parses as a literal backslash, matching zero rows rather than escaping the closing quote). It is therefore dialect-specific, not a general-purpose SQL escaper: do not lift it into a backend with `E'…'`-style escapes. LIKE operands are a separate problem handled by a separate helper (`escape_like`, same module, which escapes `%` / `_` / `\` and requires the query to pair it with `ESCAPE '\'`).

A CI guard (`tests/test_no_fstring_sql.py`) scans the store modules of its `_GUARDED_FILES` list (`store.py`, `graph_store.py` and `file_memory_store.py` among them) as text and fails the build on a direct f-string predicate. Its seven patterns cover the positional form (`.where(f"…"` / `.delete(f"…"` / `.count_rows(f"…"`), the keyword forms (`where=f"…"` as passed to `table.update()`, and `filter=f"…"` — LanceDB's spelling of the `count_rows` predicate kwarg), the two raw-SQL dict forms (`updates_sql={"col": f"…"}` and `.add_columns({"col": f"…"})`), and every f-string prefix spelling Python accepts (`f` / `F` / `rf` / `fr` / `RF` / …).

`store_filters.py` is deliberately **not** guarded and must not be re-added to the list: it is a pure builder with no LanceDB call site, so every pattern is structurally unable to fire on it and listing it would claim coverage that does not exist, and its one predicate f-string (`_where_list_has_or_null`) is a `return f"…"` factory textually indistinguishable from the sanctioned `_where_eq` / `_where_in` factories. It is covered instead by unit tests of `_sql_quote_str` / `build_where`.

The guard is a **regex text scan, not a taint analysis**. Its accepted blind spots are: an f-string bound to a local and passed indirectly (`pred = f"…"` … `.where(pred)`); predicates assembled with `+` / `%` / `.format()`; and implicit string concatenation (`.where("a = 1 " f"AND b='{y}'")`, where the plain literal sits between the paren and the f-string). It therefore raises the cost of re-introducing SQL injection when a regex gate is relaxed; it does not make it impossible. The guard's module docstring is the authoritative statement of its guarded-file list, pattern count, and blind spots — keep the two in sync.

The two-style enumeration above is a maintained contract: any change that adds, renames, or relocates a predicate call site in either module must update it (see `Documentation/Backlog/store_cleanup_plan.md` → Documentation checklist).

## Ingest concurrency — synchronous store-busy signalling (A5c)

While any write (a reindex included) holds a collection's per-collection lock, `POST /ingest`, `POST /collections`, `DELETE /collections/{name}`, `POST /collections/{name}/reindex`, `POST /collections/{name}/reindex-metadata` and `POST /graph/{collection}/rebuild-communities` pre-acquire that lock before they answer (`POST /collections` and `DELETE` inside `CollectionRegistryService`, `POST /ingest` inside `IngestService`, the last three inside `services/collection_job.py::create_collection_job`, which creates their job and writes its meta pointer under the lock; all wait through `services/collection_lock.py`) and, on a 30s acquisition timeout, return HTTP 503 with `Retry-After: 30` synchronously (rather than a 202 followed by a failed job). Ingest into a different collection is unaffected. The MCP ingest tools surface the same condition as `McpErrorResponse(code="store_busy")` — also when they cannot take the lock to register as a writer of the collection (`SearchStore.collection_writer`, under the lock, before they start). All of them answer the body `{"detail": "collection is busy with another write; retry after Retry-After seconds", "code": "store_busy"}` (`_ingest_lock.py`). `DELETE /collections/{name}` also returns a 503 `store_busy` while a job from any namespace may still write the collection (an ingest, reindex, import, migration, community rebuild, or a metadata reindex that is not a dry run — `COLLECTION_WRITING_JOB_STATUSES`, checked by `JobStore.find_active_collection_job` in `jobs/store.py`; a job kind classified neither there nor in `NEVER_BLOCKING_JOB_KINDS` blocks while not terminal), a config-only collection included, and — after that job check — while an MCP ingest call or a collection sync (startup, `POST /sync`, filesystem watcher), which create no job, is registered as a writer of it (`SearchStore.has_active_writer`; detail "an MCP ingest or a collection sync is in progress on this collection; retry after it completes", `COLLECTION_WRITER_IN_PROGRESS_DETAIL`, which names no job id); the job detail names the job id only when the job belongs to the caller's namespace (`COLLECTION_JOB_IN_PROGRESS_DETAIL` otherwise), so one namespace never learns another's job ids. An import's `force_overwrite` drop applies the same lock and job check inside its job (`routes_export._ensure_collection_absent`), failing the job `force_overwrite refused: …` instead of answering a `503`, with the same namespace rule for the job id.

The same `lock_for(name)` also guards the check-then-act inside the store: `drop_collection` and `rename_collection` hold it across the `list_tables` existence/conflict check **and** the `drop_table`/`rename_table` call, so a concurrent drop/rename/ingest cannot interleave at the awaits; `ingest_chunks` holds it across its write plus the collection-meta update. Because `asyncio.Lock` is **not** reentrant, a route that already pre-acquired the lock must say so — `drop_collection`, `ingest_chunks` and `update_collection_meta` take a private `_locked_by_caller: bool = False` for exactly that: `DELETE /collections/{name}` passes `_locked_by_caller=True` to `drop_collection`, `create_collection_job` to `update_collection_meta` when it writes a new job's meta pointer under the lock, and `POST /collections/` when it writes its stub row under it. The read-modify-writes of a meta row (`PATCH /collections/{name}`, `SearchStore.apply_in_place_migrations` for `POST /collections/{name}/migrate`, MCP `update_collection`) run inside `SearchStore.locked_collection_meta(name, namespace)`: it acquires the lock (`StoreBusyError` after `INGEST_LOCK_TIMEOUT_S`), yields the row read under it — `None` when a concurrent `DELETE` dropped the collection, so a stale row is never upserted back (`update_collection_meta` upserts) — and, once the lock is released, discards the entry of a collection whose row is gone; they write with `_locked_by_caller=True` (`update_collection_meta` raises `CollectionLockNotHeldError`, a `RuntimeError`, when the flag is set but `lock_for(meta.name)` is not held — it cannot tell who holds it — and `create_collection_job` lets that programming error propagate instead of treating it as a failed write; `drop_collection` and `ingest_chunks` trust the flag unchecked). `drop_collection` forgets the collection's lock entry only after releasing the lock (also when the table was missing); with `_locked_by_caller=True` it keeps the entry (so `lock_for(name)` still returns the held lock) and `DELETE` calls `SearchStore.discard_lock(name)` after releasing it, once the table is gone (or, for a config-only collection, its config entry removed: that `DELETE` created the entry) — `discard_lock` never forgets a lock that is held **or still has a queued waiter** (right after `release()` the woken waiter has not re-acquired yet, so forgetting the entry then would let a later `lock_for` hand out a second lock). `rename_collection` has no pre-holding caller and always acquires internally.

## Privacy

### No raw query text in telemetry — structural guarantee

`archon_search/telemetry/entry.py::TelemetryEntry`:

- `model_config = ConfigDict(extra="forbid", frozen=True)` — no extra fields can be added at runtime.
- The documented schema field set (`DOCUMENTED_SCHEMA_FIELDS`) is a frozenset of 19 fields: `query_id`, `timestamp`, `endpoint`, `latency_ms`, `status`, `collection`, `result_count`, `result_doc_ids`, `truncated`, `collections`, `decomposer_invoked`, `fanout_count`, `excluded_count`, `error_kind`, `filter_flags`, `correlation_id`, `rag_fusion_applied`, `rag_fusion_queries_used`, `doc_ids_hashed`. There is no `query` field.
- The five factories (`from_search_tool_result`, `from_search_multi_result`, `from_route_response`, `from_explain_result`, `from_error`) are keyword-only and **none of them accepts a `query` parameter**. There is no path by which a query string can be assigned to a telemetry entry without a code change to the model itself.

This is reinforced by `CLAUDE.md`'s "Structural invariant" note and is the privacy contract for v1.

**C2 — language filter telemetry**: `FilterFlags.language_filter_used: bool` records only whether a language filter was set, never the actual language code value. This preserves the no-raw-value invariant: a boolean `true`/`false` reveals that a language filter was applied, not which language. The actual code (`"fr"`, `"de"`, etc.) is never stored in telemetry.

### `/explain` endpoint — no query echo, same privacy posture as `/search` (A4)

`POST /explain` and the `explain` MCP tool preserve all existing privacy guarantees:

- **No query in response**: the response body (`ExplainResponse`) has no `query` field. This matches the `SearchResponse` / `RouteResponse` pattern; callers already have the query.
- **No query in telemetry**: `TelemetryEntry.from_explain_result` records only `collection` (empty for a fan-out), `result_count`, `latency_ms`, the correlation id and the RAG Fusion flags (`rag_fusion_applied`, `rag_fusion_queries_used`) — no query text and no `result_doc_ids` (scalar count only, to avoid any path-hash leakage on the explain surface).
- **`source_path` exposure**: `source_path` appears on every `results[]` and `near_misses[]` item. This is the same exposure as `/search` today; it is not new surface introduced by A4. The accepted risk is documented in the `doc_id` leakage note above.
- **`routing.candidates` scoped to caller's namespace**: when `collection` is omitted, the routing block lists every collection in the caller's namespace (the same ACL boundary that gates results). Collections outside the caller's namespace cannot appear in `routing.candidates`. The confidence-threshold gate is bypassed by `rank_with_scores`, but the namespace gate is not.
- **Error message sanitisation**: pipeline-stage failures (`ExplainStageError`) surface as `{"detail": "<stage> error: <ExceptionType>"}` — the original exception message (which may contain the query, e.g. from an FTS error) is logged server-side only and never forwarded to the client.

### Page-break marker collision risk — accepted

**C3b** introduces the internal marker string `<!-- archon-search:pagebreak:v1 -->` to identify page boundaries during PDF/image ingest. If a PDF's text body contains this exact literal string, it will be misinterpreted as a page break and the surrounding content will carry incorrect `_page_start` metadata. The marker is namespaced (`archon-search:`) and versioned (`:v1`) to make accidental collisions highly improbable in practice. This risk is accepted: the marker never leaves the ingest pipeline (it is excised before chunking, never stored in `ChunkRecord.text`, never returned by the API, and never indexed by FTS), so the blast radius of a collision is limited to a metadata field on the affected chunk.

### `doc_id` leakage risk — mitigated by HMAC hashing mode (D8)

`doc_id` is `sha256(resolved_source_path)`. The hash is one-way, but `result_doc_ids` is logged in telemetry. The hash itself doesn't reveal the path; however:

- `source_path` is stored *in clear* in the LanceDB chunk table (`store.py::_schema` field `source_path`).
- Anyone with read access to `~/.archon-search/search/` can join `result_doc_ids` (from telemetry) back to a source path. On a single-user host that is by definition the operator.

**D8 mitigation — HMAC hashing mode.** Operators who share or export telemetry logs separately from the data directory can set `[telemetry] hash_doc_ids = true`. This applies a second-stage HMAC-SHA256 transform to every `result_doc_ids` value before it is written to JSONL, severing the mapping from log values to LanceDB source paths. All JSONL entries include a `doc_ids_hashed: bool` field so log consumers can distinguish pre- and post-hashing segments.

- **Salt lifecycle.** A 32-byte salt is generated and written to `get_data_dir() / ".telemetry-salt"` (mode 0600) on first start with `hash_doc_ids = true`. On subsequent starts the salt is reloaded, keeping hashed values stable across restarts. If the salt file is unreadable at startup, an ERROR is logged and hashing falls back to disabled for that session — the server never crashes.
- **`hash_doc_ids_enabled` in `GET /status`.** The `telemetry` sub-object reports `hash_doc_ids_enabled: true` only when both the config flag is on **and** a valid salt was loaded at startup (so the S5 fallback is observable).

**Threat-model scope (salt co-location).** The salt at `get_data_dir() / ".telemetry-salt"` sits alongside LanceDB, which stores the raw `source_path` in plaintext. HMAC hashing protects telemetry logs **shared or exported separately** from the data directory (the stated threat). It does **not** protect against an attacker with read access to the whole `~/.archon-search/` directory — they hold both the salt and the plaintext paths. This scope is stated in [`Documentation/SecurityGuide/04_telemetry_privacy.md`](../SecurityGuide/04_telemetry_privacy.md) and in the D8 plan.

Note: the data directory and every directory the server creates below it are made `0700` and its files `0600`, whatever the umask, through `_durable_io.ensure_private_dir` / `PRIVATE_DIR_MODE` / `PRIVATE_FILE_MODE` (see [130](130_data_architecture_and_persistence.md), "Modes"); an existing directory inside the data directory that is looser is tightened, one outside it (a shared `/srv`, `/var/log`) is never chmodded. Windows has no `os.geteuid`, so the tightening of existing directories is a no-op there.

### HyDE external LLM transmission (C4, extended by G10/LLCP) — explicit opt-in exception

**C4 introduces the first point in archon-search v1 where user data can leave the host by design. C5 introduces a second (see the RAG Fusion section below).**

When `[hyde] enabled = true` in config *and* a request includes `hyde=true`, the user's raw query is sent to the LLM configured by `[hyde] provider` to generate a hypothetical answer passage: the whole query to a cloud provider (the former 2000-character cut is gone; `[server].max_request_body_mb` bounds it), the part that fits the model's context window to `ollama` and `llama_cpp` (`llm_client.fit`; see [210](210_performance_and_scalability.md#sizing-a-model-prompt-to-the-window)). This is a deliberate operator opt-in, not a default behaviour. **Whether the query leaves the host depends on the provider:**

| `provider` | Query text goes to | Leaves the host? |
|---|---|---|
| `anthropic` (default) | Anthropic's API, over HTTPS | Yes |
| `openai` | OpenAI's API, over HTTPS | Yes |
| `claude_cli` | Anthropic's API, via a local `claude` subprocess using the operator's Claude Code login | Yes |
| `ollama` | A local Ollama server (`[hyde] ollama_base_url`) | No |
| `llama_cpp` (LLCP) | A local llama-server (`[hyde] llama_cpp_base_url`) | No |

**Gating requirements** — HyDE transmission occurs only when all three conditions are true simultaneously:
1. The operator has installed the provider's package: `archon-search[hyde]` for `anthropic`, `archon-search[openai-provider]` for `openai`, `archon-search[ollama]` for `ollama` (`_check_provider_deps` in `archon_search/server/app.py` refuses to start for HyDE/RAG Fusion when it is missing; the same extra is needed when `[graph]` or `[description]` uses `ollama`: graph logs one startup WARNING and runs without LLM enrichment, description generation fails with the install hint in the log). `claude_cli` and `llama_cpp` need no SDK.
2. The operator has set `[hyde] enabled = true` in `~/.archon-search/archon-search.toml`.
3. The caller includes `hyde=true` in the request body.

**Invariants preserved despite the external call, for every provider:**
- The hypothesis text returned by the provider is consumed only by the local embedder. It is **never logged, stored in LanceDB, or returned to the caller**.
- Log messages in `archon_search/hyde.py` use `_query_fingerprint(query)` (SHA-256 truncated to 16 hex chars) — the raw query is never passed to any logging call. A CI guard (`tests/test_no_query_log_in_hyde.py`) enforces this structurally.
- `TelemetryEntry` factories receive no query text — the HyDE path does not weaken the telemetry structural invariant.
- Fallback is silent and transparent: a timeout, API error, missing key, model-not-loaded, rate limit, or a model window with no room for the query causes `hyde_applied: false` in the response, not an error. Availability is never degraded by the external dependency.

**Operator visibility:** when `enabled = true`, the server logs an INFO message at startup naming the provider and model. This makes the data-transmission fact visible in server logs without the operator needing to read config.

**Air-gapped / data-residency deployments** should set `provider = "ollama"` or `provider = "llama_cpp"` — query text then never leaves the host, at the cost of running a local model server.

See `Documentation/ADRs/C4-hyde-external-llm-dependency.md` and `Documentation/ADRs/C6-local-llm-provider.md` for the full decision records.

### RAG Fusion external LLM transmission (C5, extended by G10/LLCP) — explicit opt-in exception

**C5 introduces a second point where user data can leave the host by design**, following the same opt-in pattern as HyDE (C4).

When `[rag_fusion] enabled = true` in config *and* a request includes `rag_fusion=true`, the user's raw query is sent to the LLM configured by `[rag_fusion] provider` to generate semantic query variants: the whole query to a cloud provider, the part that fits the model's context window to `ollama` and `llama_cpp` (the same sizing as HyDE). This is a deliberate operator opt-in, not default behaviour. The same provider-dependent transmission table as HyDE above applies (`anthropic`/`openai`/`claude_cli` leave the host; `ollama`/`llama_cpp` do not).

**Gating requirements** — RAG Fusion transmission occurs only when all three conditions are true simultaneously:

1. The operator has installed the provider's package (`archon-search[rag_fusion]` for `anthropic`, `archon-search[openai-provider]` for `openai`, `archon-search[ollama]` for `ollama`; startup refuses when it is missing) — `claude_cli` and `llama_cpp` need none.
2. The operator has set `[rag_fusion] enabled = true` in `~/.archon-search/archon-search.toml`.
3. The caller includes `rag_fusion=true` in the request body.

**Invariants preserved despite the external call:**

- LLM-generated query variants are consumed only by the local embedder. They are **never logged, stored in LanceDB, or returned to the caller**.
- Log messages in `archon_search/rag_fusion.py` use `_query_fingerprint(query)` (from `archon_search/_privacy.py`) — the raw query is never passed to any logging call. A CI guard (`tests/test_no_query_log_in_rag_fusion.py`) enforces this structurally.
- `TelemetryEntry` factories receive no query text — the RAG Fusion path does not weaken the telemetry structural invariant.
- Fallback is announced, not an error: timeout, API error, missing key, model-not-loaded, or rate limit causes `rag_fusion_applied: false` and a fixed `expansion_warning` (`"RAG Fusion timed out"` or `"RAG Fusion expansion failed"`; no query, prompt or provider text) in the response. Availability is never degraded.

**Shared API key operational risk:** when both HyDE and RAG Fusion are configured with `provider = "anthropic"` (the default for both), they share `ANTHROPIC_API_KEY`. Each maintains independent per-process token-bucket rate limiters (`[hyde].max_requests_per_minute` and `[rag_fusion].max_requests_per_minute`; **not enforced** for `ollama`/`claude_cli`/`llama_cpp` — local/free, no account-level cap to protect). In steady state, the combined peak rate from a single process can approach `hyde_rpm + rag_fusion_rpm` API calls per minute. In multi-worker deployments this is multiplied by the worker count. Operators must ensure the combined rate does not exceed their Anthropic account rate limit. See `Documentation/ADRs/C5-rag-fusion-external-llm-dependency.md` for the full decision record.

**HyDE and RAG Fusion are mutually exclusive**: when `rag_fusion=true` is present, HyDE is skipped regardless of the `hyde` flag value. This prevents compounding privacy risk (both calls for a single request) and avoids multiplying LLM cost.

### Graph enrichment external LLM transmission (LLCP) — explicit opt-in exception, third transmission surface

`[graph] provider` (a discrete field, distinct from `[hyde]`/`[rag_fusion] provider`) gates LLM-backed graph enrichment: community summarisation, performed on the shared LLM client composed from `[graph]` (`app.state.graph_client`) and injected into `CommunityBuilder`. Typed relationship edges are produced locally by the graph engine and never leave the host. Unlike HyDE/RAG Fusion, `[graph] provider` defaults to `None` and IS the enable gate itself — there is no separate `[graph].enrichment_enabled` — so enrichment is off by default even when `[graph] enabled = true` (which only turns on entity extraction, PPR, and communities).

When set, each community's representative-chunk text and the entity names within that community are sent to the configured provider for summarisation (same five-provider set as HyDE/RAG Fusion, `claude_cli` included: the prompt goes to the `claude` subprocess on standard input). The same local-vs-external split applies: `anthropic`/`openai`/`claude_cli` leave the host; `ollama`/`llama_cpp` do not.

**Invariants preserved:**
- The graph client (`archon_search/llm_client/`) never receives raw user query text — only community chunk text and entity names already persisted in the graph.
- Community texts and LLM prompts are never logged — the no-raw-query telemetry guarantee extends to enrichment.
- Client contract is raise-on-failure: `CommunityBuilder` catches every failure and substitutes `None`, with one WARNING per process; a failed summary call never fails a community rebuild.
- `extraction_rate_limit_rpm` is honoured by the `anthropic` and `claude_cli` clients (account quotas); `openai`, `ollama` and `llama_cpp` are not throttled.

See `Documentation/ADRs/C6-local-llm-provider.md` for the full decision record and `Documentation/OperatorGuide/60_graph_operations.md` for operator-facing configuration.

### Collection description generation — explicit opt-in exception, fourth transmission surface

`[description] enabled = true` (off by default; a startup INFO names the opt-in when an `ANTHROPIC_API_KEY` is set and the section is absent) makes the server send **excerpts of document text** to the model behind the shared LLM client composed from `[description]` (`app.state.description_client`) so it can write a short description of a collection. Unlike HyDE and RAG Fusion this is not per request: it fires on ingest into a collection whose description is empty or has grown stale, on `POST /collections/{name}/describe` and on the startup backfill (`backfill_on_startup`). The startup reachability probe is separate and content-free: it runs on every start with descriptions enabled, whatever the backfill and the sync did, and sends no prompt and no document text (`GET /api/tags` for `ollama`, `GET /props` for `llama_cpp`; no request for the cloud providers and `claude_cli`). Per generation, up to `[description].max_sample_chunks` (default 100) chunk excerpts are sent, spaced evenly over the collection's chunks and shrunk to fit a local provider's context window; a retry (an empty or over-long answer) sends them again. Same five-provider split as the other features: `anthropic`, `openai` and `claude_cli` send the excerpts off the machine; `ollama` and `llama_cpp` keep them local only while their server runs on this host, and a startup INFO names the destination whenever the text leaves the machine. The install wizard states this before it asks.

**Restricted chunks.** Only *open* chunks (`acl` null; a chunk with an empty ACL list is restricted) are ever sampled (`SearchStore.list_chunk_ids` / `read_excerpts`, `include_restricted=False` by default). `[description] include_restricted_chunks = true` adds chunks that carry an ACL, but only for `ollama` and `llama_cpp` (`constants.RESTRICTED_CHUNK_PROVIDERS`); for any other provider the switch is ignored with a startup WARNING and restricted chunks stay out. With the switch on, startup logs a WARNING that restricted text may then appear in a description every reader of the collection can see, and a second one when the local server is not on a loopback host. A collection whose chunks are all restricted yields `noUnrestrictedChunks` and no provider call.

**Invariants preserved:**
- The description client never receives a query: only chunk excerpts. Prompts, excerpts and answers are never logged (`DescriptionFailed.detail` and every WARNING carry none; `tests/test_no_query_log_in_llm_client.py` scans every `llm_client` module for query logging).
- A generated description is **untrusted data derived from document text**. It reaches REST clients, MCP agents (the collection schemas label it as data, not instruction) and, when the router prompt is built, the router prompt with whitespace collapsed and `<`/`>` escaped (`router._render_description`).
- Failure never degrades availability: a failed generation keeps the old description and records `description_status = failed` (see [140_error_handling_strategy.md](140_error_handling_strategy.md)).
- No API key is written to the TOML; `claude_cli` runs the `claude` program on the operator's own login with an allowlisted environment, every tool disabled and the prompt on standard input only.

See `Documentation/ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md` for the full decision record.

### No external transmission (baseline — non-HyDE traffic)

`config.py` (`_apply_toml`, the `[telemetry]` branch): `[telemetry].export_enabled = true` is logged as a warning and forced to `false`. There is no corresponding code path in `telemetry/` to send entries anywhere — the writer's only sink is `~/.archon-search/search-logs/<date>.jsonl`. Removing this guarantee requires both a config-loader change *and* a new transport implementation; neither is shipped in v1.

**Third-party library telemetry.** Official `onnxruntime` wheels (still pulled in by `gliner` and `magika`, and used as the RapidOCR backend in `parser.py`; the embedder and reranker no longer use ONNX Runtime) run Microsoft's 1DS telemetry uploader by default on macOS and Linux, sending to `mobile.events.data.microsoft.com` (onnxruntime `docs/Privacy.md`). `archon_search/__init__.py` sets `ORT_DISABLE_TELEMETRY=1` via `os.environ.setdefault` before any onnxruntime import, the only runtime switch that stops the uploader from being created (`disable_telemetry_events()` runs too late to suppress the initialization event). Besides the egress, the uploader crashed processes at exit with SIGABRT (`recursive_mutex lock failed`) when an upload response raced `PosixTelemetry::Shutdown`. An operator-set value (e.g. `ORT_DISABLE_TELEMETRY=0`) is preserved. Guarded by `tests/test_onnxruntime_telemetry_disabled.py`.

### Retention

`telemetry/pruner.py::Pruner` deletes `*.jsonl` files older than `[telemetry].retention_days` (default 30) on a 24-hour interval. Today's file is never deleted. There is no per-entry redaction — older entries are deleted by file age only.

## Operational notes

- The server binds to `127.0.0.1` by default (`[server].host`). Binding to `0.0.0.0` is not recommended and the threat model does not cover it. **C9 exception**: inside a container (`ARCHON_SEARCH_CONTAINER=1`, set by the Docker image) `archon-search serve` flips the host default to `0.0.0.0` so the mapped port is reachable; a native `serve` stays on `127.0.0.1`. The shipped compose files publish ports as `127.0.0.1:<port>:8765`, so exposing them beyond the host needs an explicit override or a reverse proxy. CORS is off: no `Access-Control-*` header is sent unless `[server].cors_origins` lists an explicit origin. The data directory and its subdirectories are `0700` and the files in them `0600` (state files, telemetry, logs, archives, LanceDB directories), via `_durable_io.ensure_private_dir` / `PRIVATE_FILE_MODE`; an existing directory is tightened only inside the data dir. The query fingerprint in logs is a keyed HMAC-SHA256 (the telemetry salt when `hash_doc_ids` is on, otherwise a random per-process key), not a bare hash. The GLiNER checkpoint is a pinned, allow-listed 7-file download loaded offline, and model weights load with `use_safetensors=True` (a pickle-only checkpoint is refused). Operators running `serve` outside a container on a non-loopback host assume responsibility for upstream isolation (reverse proxy, firewall). See [`UserManual/140_running_with_docker.md`](../UserManual/140_running_with_docker.md).
- The key file, the LanceDB directory, and the telemetry logs all live under `~/.archon-search/` by default. `ARCHON_SEARCH_DATA_DIR` relocates the entire tree to a single root (used by the Docker image to put everything under `/data`). The relocation is structural: `paths.get_data_dir()` is read lazily by every path accessor (`key_manager.get_key_file()`, `jobs.get_jobs_file()`, `paths.get_fasttext_models_dir()`, `cli/ingest.py` history default, and `config.load_config()` for `db_path` / `log_file` / `telemetry.log_dir`) on every call — no module-level capture. The operator should ensure the chosen root is not on a shared filesystem with looser permissions; the same trust-boundary expectation applies regardless of location.
- `ARCHON_SEARCH_KEY_FILE` still takes precedence over `ARCHON_SEARCH_DATA_DIR` for the key file path specifically. The key file's separate-security-lifecycle override is preserved by design.
- **D7**: Rotating the API key no longer requires a server restart. `archon-search key rotate` (or `POST /keys/rotate`) generates a new default key, writes it atomically to `.search.env`, and revokes (or grace-expires) the old key in `keys.json` — all without restarting. The old key is rejected on the next request if `grace_seconds = 0` (the default). Set `[auth] rotate_grace_seconds` in `archon-search.toml` (or pass `grace_seconds` in the request body) to allow in-flight requests to drain before the old key expires. **Note**: `POST /keys/rotate` returns `409` when `ARCHON_SEARCH_API_KEY` is set in the environment — the env var always wins and rotation would be a no-op from the operator's perspective.
- **Container logging (C9)**: when `ARCHON_SEARCH_CONTAINER=1` is set (baked into the Docker image), `logging_setup.configure_logging()` attaches a `StreamHandler(sys.stderr)` to the `archon_search` logger so `docker logs` captures application output even with an empty `log_file`. The structured-log invariants (no raw queries, HyDE/RAG Fusion query fingerprints) apply identically across file and stderr handlers — the handler is a transport switch, not a content filter. Both handlers also redact credentials (URL userinfo, query strings, `hf_…` and bearer tokens, `key=value` secrets) from the message, traceback and stack of every `archon_search` record (`archon_search/log_redaction.py`, applied by `logging_setup._RedactingFormatter` / `_RedactingJsonFormatter`), so a credential in `HF_ENDPOINT` embedded in a hub error does not reach the log. Not covered: uvicorn's own loggers (access-log query parameters have their own filter) and code that never calls `configure_logging`, such as the install wizard, which prints through Python's last-resort handler.
