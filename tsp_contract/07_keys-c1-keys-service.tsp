// C1 — KeysService: commands, outcomes and the four operations (Interface Adapters <-> Use Cases).
// New in archon_search/services/: keys_command.py (frozen slotted commands, normalisers) and keys_service.py (KeysService.create, list, revoke, rotate). The service imports no fastapi, fastmcp, click, httpx or uvicorn and nothing from server/ or cli/ (ADR 20; tests/test_layer_import_boundary.py), so it never touches the wire models of server/schemas.py: it returns the domain outcomes below and each adapter renders them (C8).
// Every method is async (KeyStore is async), takes (command, identity: AuthIdentity) and raises ServiceError (C2) for every failure. Authorization is applied once, here, through services/authz.py (roadmap D8): the adapters only pass the caller identity.
// Order of checks, unchanged from the two adapters today (an unauthorised caller never learns whether a namespace is valid):
//   create : authorize_key_create (admin grant, foreign namespace) -> namespace validity -> expires_at parse and timezone check -> KeyStore.create (KeyStoreUnreadableError -> key_store_unreadable; any other Exception -> key_operation_failed with CREATE_KEY_FAILED_DETAIL, logged with its traceback).
//   list   : status validity -> authorize_key_listing_namespace -> can_manage_key filter + namespace scope -> hidden_revoked_count (status active only, namespace-scoped).
//   revoke : literal id "null" (TOML hint) -> caller_may_revoke (a foreign namespace's key or an admin key is "not found") -> default-key guard (C3) -> KeyStore.revoke (idempotent; KeyError is "not found"; KeyStoreUnreadableError -> key_store_unreadable; any other Exception -> key_operation_failed with REVOKE_KEY_FAILED_DETAIL).
//   rotate : require_admin -> ARCHON_SEARCH_API_KEY conflict -> grace validation (an argument is validated here; the configured [auth].rotate_grace_seconds is already bounded by config load) -> rotate_and_persist_default_key (lock, .search.env first, then keys.json, then publish) with key_file = resolve_rotation_key_file(), called by the service inside its rotate try (the builders of C4 take no key file; an unusable ARCHON_SEARCH_KEY_FILE raises KeyFileWriteError, which maps to ROTATE_WRITE_FAILED_DETAIL); its exceptions map per C2, any other Exception -> key_operation_failed with ROTATE_KEY_FAILED_DETAIL.
// The service writes one audit log line for a rotation (new key id, old key id, grace seconds; never a token); it records no telemetry (ADR 05, nothing keys-related to record).
namespace KeysServiceContract;

// The caller, resolved by the adapter (REST: caller_identity(request); MCP: _get_request_identity()). Never taken from an argument.
model AuthIdentity {
  `namespace`: string;
  admin: boolean;
}

// ---- Commands (one per operation; the adapter converts transport input, the normaliser validates) ----

model KeysCreateCommand {
  `namespace`: string;
  label?: string | null;
  // Timezone-aware, or absent (never expires). A past value stays accepted (KeyStore.create checks only the timezone). REST passes the datetime it already validated (AwareDatetime); MCP passes its ISO string raw and the SERVICE parses it after authorization and namespace validation (an unparsable or naive value is the one fixed validation text), so the adapter holds no validation text and a non-admin caller still gets the 403 first.
  expires_at?: utcDateTime | string | null;
  admin: boolean;
}

model KeysListCommand {
  // active (default), revoked or all.
  status: "active" | "revoked" | "all";
  `namespace`?: string | null;
}

model KeysRevokeCommand {
  key_id: string;
}

model KeysRotateCommand {
  // 0..MAX_ROTATE_GRACE_SECONDS; absent means [auth].rotate_grace_seconds.
  grace_seconds?: int32 | null;
}

// ---- Outcomes (domain results; no token hash ever leaves the service) ----

model KeyView {
  // null only for a TOML namespace token (a synthetic record).
  id: string | null;
  `namespace`: string;
  label: string | null;
  created_at: utcDateTime;
  expires_at: utcDateTime | null;
  status: "active" | "revoked";
  admin: boolean;
}

// The raw token appears here once and nowhere else but the rotate outcome.
model KeysCreateOutcome {
  key: KeyView;
  token: string;
}

model KeysListOutcome {
  keys: KeyView[];
  // Revoked keys the active filter hid, scoped to the namespace; 0 for any other status.
  hidden_revoked_count: int32;
}

model KeysRevokeOutcome {
  id: string;
}

model KeysRotateOutcome {
  new_key_id: string;
  token: string;
  // The old default key's record when one exists or was synthesised for a grace period.
  old_key_id?: string | null;
  old_key_expires_at?: utcDateTime | null;
  old_key_status?: "active" | "revoked" | null;
}

interface KeysService {
  create(command: KeysCreateCommand, identity: AuthIdentity): KeysCreateOutcome;
  list(command: KeysListCommand, identity: AuthIdentity): KeysListOutcome;
  // Idempotent: a key already revoked succeeds without a write. Revoking the key itself is allowed, except the current default key (C3).
  revoke(command: KeysRevokeCommand, identity: AuthIdentity): KeysRevokeOutcome;
  // Admin only.
  rotate(command: KeysRotateCommand, identity: AuthIdentity): KeysRotateOutcome;
}
