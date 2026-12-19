// C9 — Parity registry row and field-level parity for keys (test-side seam).
// Registry (tests/parity/registry.py, row "S7 Keys"): service_method becomes the free string "KeysService.create, KeysService.list, KeysService.revoke, KeysService.rotate" (pinned by a new S7 test beside the S2-S6 pins in tests/parity/test_parity.py); the twelve existing claims stay (REST GET /keys, POST /keys, DELETE /keys/{key_id}, POST /keys/rotate; MCP list_keys, create_key, revoke_key, rotate_key; CLI key list, key create, key revoke, key rotate); the standing waiver "Key admin toggle" (the admin flag is immutable, roadmap D3) stays, but its reason text in tests/parity/registry.py is reworded: today it says "issue a new time-boxed admin key", which contradicts the decision that an admin key may have no expiry (the new wording drops "time-boxed" and says "issue a new admin key").

// Field level (tests/parity/field_registry.py, field_parity.py): four more operations after the S5/S6 jobs tables, each with a request table and a response table over a KeysFieldParitySurfaces type (service, REST, MCP, CLI). Request concepts per operation:
//   create : namespace, label, expires_at (CLI --expires, the one CLI-side name difference), admin (CLI --admin, NEW)
//   list   : status, namespace
//   revoke : key_id (service command, REST path parameter, MCP input, CLI argument)
//   rotate : grace_seconds (CLI --grace)
// Response leaves: the key fields (id, namespace, label, created_at, expires_at, status, admin) across the render, REST and MCP; token on create and rotate; hidden_revoked_count on list; the rotate old_key_* leaves. No field-level waiver. CLI-option exemptions with a reason beside each entry: --json, --api-url, --api-key, --yes (a confirmation prompt, not a command field).
namespace KeysFieldParityContract;

enum Surface {
  service,
  rest,
  mcp,
  cli,
}

model RequestFieldMapping {
  concept: string;
  service: string;
  rest: string;
  mcp: string;
  cli: string;
}

model CliExemption {
  option: string;
  reason: string;
}

model OperationTables {
  operation: "create" | "list" | "revoke" | "rotate";
  request: RequestFieldMapping[];
  exemptions: CliExemption[];
}
