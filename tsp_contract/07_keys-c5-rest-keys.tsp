import "@typespec/http";

using Http;

// Regenerate the .openapi.yaml beside this file with TypeSpec 1.17.0. TypeSpec resolves @typespec/http from the .tsp file's own folder, so copy this file into Documentation/Backlog/interface-parity/api-contracts/ (its package.json and node_modules hold @typespec/compiler, @typespec/http, @typespec/openapi3; tsp_contract/ has none of its own), run there: tsp compile 07_keys-c5-rest-keys.tsp --emit @typespec/openapi3 --option "@typespec/openapi3.emitter-output-dir=<tmp>" --option "@typespec/openapi3.file-type=yaml" --option "@typespec/openapi3.output-file=07_keys-c5-rest-keys.openapi.yaml", copy <tmp>/07_keys-c5-rest-keys.openapi.yaml back beside this file and delete the copy.
// C5 — REST POST /keys, GET /keys, DELETE /keys/{key_id} and POST /keys/rotate (client <-> server). The seam the CLI uses.
// The four handlers become adapters over KeysService (C1): caller_identity(request) -> build_keys_service_from_state -> service -> one _error_response table (C2) -> the shared render (C8). The success wire is the existing one (REST is the reference, roadmap D5 and D10): the Pydantic models of server/schemas.py are unchanged.
// Deltas of this slice (recorded in BREAKING.md):
//   - DELETE of the record that matches the server's current default key answers 409 {"detail": "the current default key cannot be revoked; run 'key rotate' to replace it"} (it used to answer 200 and lock every interface out); the 409 is new on this route;
//   - the error bodies of the service-raised failures are {"detail": "<text>"} from one table; the texts that exist today are kept word for word (403 admin required, admin-key grant, foreign namespace; 404 Key not found and the TOML hint; 409 ARCHON_SEARCH_API_KEY; 500 keys.json unreadable, rotation write failures);
//   - the 409 of the default-key refusal has a second fixed text when ARCHON_SEARCH_API_KEY is set (it says to unset the variable and restart, then run key rotate; key rotate answers the env conflict there);
//   - the 422 of an invalid namespace answers one fixed text (INVALID_NAMESPACE_DETAIL) instead of the message that quotes the name; the namespace is a plain str checked after authorization, not a framework-validated field;
//   - the 500 of a blank current key answers the fixed BLANK_CURRENT_KEY_DETAIL instead of str(exc); a create, revoke or rotate that fails unexpectedly answers a fixed 500 text (CREATE_KEY_FAILED_DETAIL, REVOKE_KEY_FAILED_DETAIL, ROTATE_KEY_FAILED_DETAIL) instead of the framework's bare 500;
//   - the 422 of a malformed body or query (a naive or invalid expires_at, an unknown status, an out-of-range grace_seconds) is still raised by FastAPI before the service and keeps the framework body; its echo of the rejected input is cross-cutting fix X1, not this slice;
//   - the new 409 on DELETE and the declared error statuses change GET /openapi.json, so both committed snapshots (tests/server/openapi_snapshot.json and tests/contract/openapi_snapshot.json) are regenerated with `pytest tests/server/test_openapi_snapshot.py --update-openapi-snapshot`.
// Status codes: create 201; list, revoke and rotate 200. Rotate is admin-only: the admin dependency answers 403 before the body fields are validated (FastAPI reads and parses the body first, so malformed JSON still gets the framework 422).
// Authentication: like the sibling contracts (S1 to S6), this rendering omits the 401. The handlers declare it and the API-key middleware answers it before a handler runs; a revoked key's token gets it on the very next request (C10).
@service(#{ title: "Archon Search REST keys (S7)" })
namespace KeysRestApi;

// {"detail": "<text>"}: every error the service raises (C2).
model ErrorDetail {
  detail: string;
  code?: string | null;
}

// FastAPI/Pydantic's own 422 body for input it rejects before the handler runs.
model ValidationIssue {
  loc: (string | int32)[];
  msg: string;
  type: string;
  input?: unknown;
}

model FrameworkValidationError {
  detail: ValidationIssue[];
}

model KeyCreateRequest {
  `namespace`: string;
  label?: string | null;
  // Timezone-aware ISO 8601; a naive value is a 422.
  expires_at?: utcDateTime | null;
  // Only an admin caller may set it; a non-admin caller gets 403.
  admin?: boolean = false;
}

model KeyResponse {
  // null only for a namespace token from archon-search.toml.
  id: string | null;
  `namespace`: string;
  label: string | null;
  created_at: utcDateTime;
  expires_at: utcDateTime | null;
  status: "active" | "revoked";
  admin: boolean;
}

// The only response that carries the raw token, once.
model KeyCreateResponse {
  id: string;
  token: string;
  `namespace`: string;
  label: string | null;
  created_at: utcDateTime;
  expires_at: utcDateTime | null;
  status: "active" | "revoked";
  admin: boolean;
}

model KeyListResponse {
  keys: KeyResponse[];
  // Revoked keys the default `active` filter hid, scoped to the namespace; 0 for any other status.
  hidden_revoked_count: int32;
}

model KeyRevokeResponse {
  id: string;
  status: "revoked";
}

model KeyRotateRequest {
  // 0..MAX_ROTATE_GRACE_SECONDS; absent means [auth].rotate_grace_seconds.
  grace_seconds?: int32 | null;
}

model KeyRotateResponse {
  new_key_id: string;
  token: string;
  status: "active";
  old_key_id?: string | null;
  old_key_expires_at?: utcDateTime | null;
  old_key_status?: "active" | "revoked" | null;
}

model KeyCreated {
  @statusCode _: 201;
  @body body: KeyCreateResponse;
}

// 403: a non-admin caller asked for admin: true or for another namespace (rotate: the caller is not an admin).
@error
model Forbidden {
  @statusCode _: 403;
  @body body: ErrorDetail;
}

// 404: an unknown id, the literal id "null" (a TOML token; the text says to edit archon-search.toml), or a key the caller may not touch (another namespace's key, or an admin key for a non-admin caller): one answer, so existence is not revealed.
@error
model KeyNotFound {
  @statusCode _: 404;
  @body body: ErrorDetail;
}

// 409: revoke of the current default key (new), or rotate while ARCHON_SEARCH_API_KEY is set (as today).
@error
model KeyConflict {
  @statusCode _: 409;
  @body body: ErrorDetail;
}

// 422: an invalid namespace (the one fixed service text, without the name), or input FastAPI rejected before the handler (framework body: a bad status, a naive or invalid expires_at, an out-of-range grace_seconds).
@error
model Invalid {
  @statusCode _: 422;
  @body body: ErrorDetail | FrameworkValidationError;
}

// 500: keys.json unreadable (KEY_STORE_UNREADABLE_DETAIL), rotation write failed, rotation incomplete, a blank current key, or a create, revoke or rotate that failed unexpectedly (one fixed text each; the cause is only logged).
@error
model KeyServerError {
  @statusCode _: 500;
  @body body: ErrorDetail;
}

@route("/keys")
interface Keys {
  @post create(@body body: KeyCreateRequest): KeyCreated | Forbidden | Invalid | KeyServerError;

  @get list(
    @query status?: "active" | "revoked" | "all" = "active",
    @query `namespace`?: string,
  ): KeyListResponse | Forbidden | Invalid;

  // Idempotent: a key already revoked answers 200 with no write.
  @route("/{key_id}") @delete revoke(@path key_id: string): KeyRevokeResponse | KeyNotFound | KeyConflict | KeyServerError;

  // Admin only.
  @route("/rotate") @post rotate(@body body: KeyRotateRequest): KeyRotateResponse | Forbidden | KeyConflict | Invalid | KeyServerError;
}
