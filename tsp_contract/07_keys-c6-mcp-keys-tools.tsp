// C6 — MCP create_key, list_keys, revoke_key and rotate_key (client <-> server over MCP). JSON-RPC tool calls, not REST routes, so no OpenAPI.
// Tool count does not change (27 tools, 23 without a key store); the four register only when key_store is not None. They are writes or key-store reads: not in SEARCH_TOOL_NAMES, so a client disconnect never cancels them.
// Each tool: _get_request_identity() first (fails closed), then KeysService (C1), then the shared render (C8) with .model_dump(mode="json"), inside `except ValidationError` that logs and answers the fixed text per tool with code schema_validation_error: "create_key response failed schema validation", "list_keys response failed schema validation", "revoke_key response failed schema validation" and "rotate_key response failed schema validation" (one constant per tool in server/mcp.py, the pattern of the S5 and S6 tools). Errors answer {error, code} from ServiceError (C2); there is no per-kind branch in the adapter.
// Deltas from today (all in BREAKING.md): responses are Pydantic-validated (the shapes REST already uses) instead of free dicts; every datetime is ISO 8601 (2030-01-01T00:00:00Z) instead of str(datetime) (2030-01-01 00:00:00+00:00); the invalid expires_at, invalid namespace and out-of-range grace_seconds texts are the fixed texts of C2 (no echo; the grace text "grace_seconds must be >= 0, got N" no longer quotes the value); a failed revoke or rotate answers its own curated text (REVOKE_KEY_FAILED_DETAIL, ROTATE_KEY_FAILED_DETAIL) instead of the generic internal-error text, and a blank current key answers BLANK_CURRENT_KEY_DETAIL; the default-key revoke is refused (code conflict).
namespace McpKeysToolsContract;

model CreateKeyInput {
  `namespace`: string;
  label?: string | null;
  // ISO 8601, timezone-aware. Passed raw to the service, which parses it after authorization (so a non-admin caller still gets the 403 first); an unparsable or naive value is the one validation_error text of C2. The adapter parses nothing and holds no validation text.
  expires_at?: string | null;
  admin: boolean;
}

model ListKeysInput {
  status: string;
  `namespace`?: string | null;
}

model RevokeKeyInput {
  key_id: string;
}

model RotateKeyInput {
  grace_seconds?: int32 | null;
}

// Success bodies equal REST's bodies field for field (KeyCreateResponse, KeyListResponse, KeyRevokeResponse, KeyRotateResponse of C5).
model McpErrorResponse {
  error: string;
  // forbidden, validation_error, not_found, conflict, internal_error or schema_validation_error.
  code: string;
}

interface KeysTools {
  create_key(input: CreateKeyInput): unknown | McpErrorResponse;
  list_keys(input: ListKeysInput): unknown | McpErrorResponse;
  revoke_key(input: RevokeKeyInput): unknown | McpErrorResponse;
  rotate_key(input: RotateKeyInput): unknown | McpErrorResponse;
}
