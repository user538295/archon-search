// C2 — ServiceErrorKind additions, the keys wire table and the one validation outcome (Use Cases, read by every adapter's error table).
// Reuses the S5/S6 vocabulary instead of redefining it: ServiceError over the closed ServiceErrorKind set, a fixed-detail kind refusing a caller text and a caller-text kind requiring one, the cause riding on __cause__ and never in the text, an exhaustive assert_never table per REST adapter (05_jobs_get_and_list-c2-service-error-and-validation.tsp, 06_job_resume_and_cancel-c2-service-error-kinds.tsp).
// Five new kinds join the closed set (26 -> 31; services/service_error.py holds 26 members today). Reused: VALIDATION (422, code validation_error, caller text) for every input failure below. ServiceErrorKind.INTERNAL is NOT reusable (its fixed text is "search failed"); NOT_FOUND is NOT reusable (its fixed text is "collection not found").
// services/authz.ForbiddenError is folded into the new key_forbidden kind: the service catches it at the one authorization point and re-raises ServiceError(key_forbidden, <the authz constant>); the three authz texts stay where they are.
// No kind has a telemetry entry (keys record none). MCP has no per-kind branch (error = detail, code = code).
// DETAIL/CODE pairs (CLAUDE.md): every *_DETAIL constant below pairs with the wire code of its kind, which is the kind's entry in the _CODES table of service_error.py: FORBIDDEN_CODE ("forbidden", services/authz.py), NOT_FOUND_CODE, VALIDATION_ERROR_CODE and INTERNAL_ERROR_CODE exist already, and one new CONFLICT_CODE ("conflict", the literal mcp.py uses today) joins them in service_error.py. No per-DETAIL code constant is added.
namespace KeysErrorContract;

enum ErrorKind {
  // new
  key_forbidden,
  key_not_found,
  key_conflict,
  key_store_unreadable,
  key_operation_failed,
  // reused
  validation,
}

// kind                  MCP code          REST  text source  text
// key_forbidden         forbidden         403   caller       one of the three authz constants: ADMIN_REQUIRED_DETAIL, ADMIN_KEY_GRANT_DETAIL, FOREIGN_NAMESPACE_DETAIL
// key_not_found         not_found         404   caller       "Key not found: '<id>'" (the caller's own id, as today; built by key_not_found_detail(key_id)) or the TOML hint for the literal id "null" (TOML_KEY_HINT_DETAIL); both in services/keys_service.py, moved out of routes_keys.py (the private _TOML_KEY_HINT and the f-string) and mcp.py (the literals)
// key_conflict          conflict          409   caller       the ARCHON_SEARCH_API_KEY rotate conflict (existing text, shared: ENV_KEY_ROTATE_CONFLICT_DETAIL), or one of the two default-key revoke refusals (new, owner decision, brief Key Decisions: DEFAULT_KEY_REVOKE_REFUSED_DETAIL, and DEFAULT_KEY_REVOKE_REFUSED_ENV_DETAIL for a server whose default key comes from ARCHON_SEARCH_API_KEY, C3); all four constants in services/keys_service.py
// key_store_unreadable  internal_error    500   fixed        KEY_STORE_UNREADABLE_DETAIL (key_manager.py, exists)
// key_operation_failed  internal_error    500   caller       one fixed text per failing exception, listed in OperationFailureText below; never str(exc)
// validation            validation_error  422   caller       the fixed texts below
// REST body for every row: {"detail": "<text>"}. The REST 422 of a malformed body or query (a bad status, a naive or invalid expires_at, an out-of-range grace_seconds) is raised by FastAPI/Pydantic before the service and keeps the framework body (cross-cutting fix X1 owns that body, not this slice); the same input reaching the service from MCP gets the fixed text.
model ErrorRow {
  kind: ErrorKind;
  mcp_code: string;
  rest_status: int32;
  text_source: "fixed" | "caller";
  text: string;
}

// The validation outcome: one kind, one fixed text per rule, never built from an exception or echoing the rejected input (the MCP "invalid expires_at: <parser text>" message is gone). Every constant below is new and lives in services/keys_command.py, beside the normaliser that raises it (the service calls the normalisers in the order of C1).
//   status        : INVALID_STATUS_DETAIL      "status must be 'active', 'revoked', or 'all'"                       (list)
//   expires_at    : INVALID_EXPIRES_AT_DETAIL  "expires_at must be a timezone-aware ISO 8601 datetime"              (create; one text for an unparsable and for a naive value)
//   grace_seconds : INVALID_GRACE_DETAIL       "grace_seconds must be between 0 and <MAX_ROTATE_GRACE_SECONDS>"     (rotate argument; built from the constant, not from the exception; replaces the MCP text "grace_seconds must be >= 0, got N" that quotes the value)
//   namespace     : INVALID_NAMESPACE_DETAIL, one fixed text for every _validate_namespace rule (constants.py; the normaliser catches its ValueError and discards the message), without the name: "namespace must start with a letter or digit, use only letters, digits, '_' and '-', be at most 64 characters, not end with '_', not contain '__' and not be 'deny-all'" (today's messages quote the caller's name; on REST this text replaces them, a documented delta)
// A grace value from [auth].rotate_grace_seconds needs no rule: config load (config.py) raises ConfigError outside [0, MAX_ROTATE_GRACE_SECONDS] and there is no environment override, so a running server never holds an out-of-range one. KeyRotationInputError is therefore not mapped: the service validates the argument itself before the use case runs.
model ValidationRule {
  field: "status" | "expires_at" | "grace_seconds" | "namespace";
  text: string;
}

// The key_operation_failed texts, one DETAIL constant per failing exception (CLAUDE.md: one sanitized constant per exception, never str(exc)). The code half is the kind's shared wire code internal_error. "Any other Exception" is caught once, at the service boundary, and logged with its traceback; the MCP tools' catch-alls move into the service and the adapters hold none.
//   KeyFileWriteError              ROTATE_WRITE_FAILED_DETAIL       key_manager.py (exists)    "Failed to write .search.env — rotation aborted; keys.json unchanged."
//   RotationIncompleteError        ROTATE_KEYS_JSON_FAILED_DETAIL   key_manager.py (exists)    "Rotation incomplete: .search.env holds the new key but keys.json was not updated; see the server log for details"
//   BlankCurrentKeyError           BLANK_CURRENT_KEY_DETAIL         key_manager.py (new, beside the exception; replaces str(exc))   "the server's current default key is blank; see the server log for details"
//   any other Exception, create    CREATE_KEY_FAILED_DETAIL         services/keys_service.py (moved from server/mcp.py)   "key creation failed; see the server log for details"
//   any other Exception, revoke    REVOKE_KEY_FAILED_DETAIL         services/keys_service.py (new; MCP answered the generic INTERNAL_ERROR_DETAIL)   "key revocation failed; see the server log for details"
//   any other Exception, rotate    ROTATE_KEY_FAILED_DETAIL         services/keys_service.py (new; MCP answered the generic INTERNAL_ERROR_DETAIL)   "key rotation failed; see the server log for details"
model OperationFailureText {
  source: "KeyFileWriteError" | "RotationIncompleteError" | "BlankCurrentKeyError" | "create" | "revoke" | "rotate";
  constant: string;
  text: string;
}
