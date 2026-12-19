// C8 — Shared key wire render (Interface Adapters <-> Interface Adapters).
// server/schemas.py gains render_key_create_outcome, render_key_list_outcome, render_key_revoke_outcome and render_key_rotate_outcome beside render_job_outcome: each turns a service outcome (C1) into the existing Pydantic model, so REST and MCP answer one shape and one date format (ISO 8601 through Pydantic).
//   KeyCreateResponse  : id, token, namespace, label, created_at (from the store, not now()), expires_at (the requested value), status, admin
//   KeyListResponse    : keys[KeyResponse: id|null, namespace, label, created_at, expires_at, status, admin], hidden_revoked_count
//   KeyRevokeResponse  : id, status "revoked"
//   KeyRotateResponse  : new_key_id, token, status "active", old_key_id, old_key_expires_at, old_key_status
// The models are unchanged; server/routes_keys._key_record_to_response goes (its work is the render). MCP uses the same four renders and the same models, wrapped in `except ValidationError` (a fixed text per tool, code schema_validation_error).
// Callers: four REST handlers and four MCP tools, eight in all; CLI --json echoes the REST body.
namespace KeysRenderContract;

model RenderedKey {
  id: string | null;
  `namespace`: string;
  label: string | null;
  created_at: utcDateTime;
  expires_at: utcDateTime | null;
  status: "active" | "revoked";
  admin: boolean;
}

interface KeysRender {
  create(outcome: unknown): RenderedKey;
  list(outcome: unknown): RenderedKey[];
  revoke(outcome: unknown): string;
  rotate(outcome: unknown): string;
}
