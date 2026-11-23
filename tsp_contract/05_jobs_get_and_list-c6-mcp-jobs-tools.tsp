// C6 — MCP tools `list_jobs` and `get_job` (client <-> server over MCP/JSON-RPC at /mcp). Tool calls, not REST routes: core constructs only, no OpenAPI.
// Thin adapters in server/mcp.py (adapter-thinness test extended to both): resolve the caller first (fail closed without an authenticated identity, ADR 17; namespace read per call, never an argument), guard the missing job store (C4), build the command, call JobsService (C1), render through the shared render in server/schemas.py (C8), turn ServiceError into McpErrorResponse(error=detail, code=code) with no per-kind branch (ADR 20).
// Registered unconditionally before the `if key_store is not None` gate: 25 tools with a key store, 21 without (were 23 and 19). Read-only, so not in the disconnect-cancel set (as `route`).
// Descriptions tell agents: the namespace is the caller's key's; `kind` matches the response's `job_type`, and the response's own `kind` field is a different thing (migration, sync and metadata_reindex jobs only); to poll a started export, import or later job call get_job until status is terminal (DONE, FAILED, FAILED_EXPIRED, CANCELLED), then read `result` or `error`; `cursor` is the `next_cursor` of the previous page; the default of 50 keeps large `result` values out of the context window.
namespace McpJobsToolsContract;

model ListJobsArguments {
  // Each repeatable; omitted or empty means no filter. Case-insensitive.
  status?: string[];
  kind?: string[];
  source?: string[];
  // 1 to 200, default 50.
  limit?: int32;
  // The next_cursor of the previous page; an unknown one is rejected.
  cursor?: string;
}

model GetJobArguments {
  // The full 36-character id, as in REST's path parameter and `jobs list`.
  job_id: string;
}

// Success: REST's JobListResponse and JobResponse JSON (C5/C8), nulls kept, same field names, same order of items as GET /jobs for the same key.
model JobToolResponse {
  job_id: string;
  status: string;
  created_at: string;
  updated_at: string;
  result: string | Record<unknown> | null;
  error: string | null;
  `namespace`: string;
  progress: Record<unknown> | null;
  source: string;
  source_path: string;
  collection: string;
  retry_count: int32;
  output_path: string | null;
  archive_path: string | null;
  kind: string | null;
  migrations_applied: string[] | null;
  backup_confirmed: boolean | null;
  job_type: string;
}

model ListJobsToolResponse {
  items: JobToolResponse[];
  next_cursor: string | null;
  total: int32;
}

// Error: {error: detail, code: code}.
enum JobsToolErrorCode {
  // Bad limit, status, kind, source or cursor; detail is the C2 text.
  validation_error,
  // get_job only; unknown id and another namespace's job alike; detail "Job not found".
  not_found,
  // No job store configured (C4); detail "job store not configured".
  internal_error,
  // The render failed its Pydantic schema. As `route` does: the render is wrapped in `except ValidationError`, the exception is logged (its text embeds values) and a fixed per-tool text is answered: "list_jobs response failed schema validation" or "get_job response failed schema validation"; never echoed.
  schema_validation_error,
}

// Arguments of the wrong type are refused by the MCP framework before the tool runs and never reach McpErrorResponse.
// The tools may not import services.validators, telemetry.entry, nor routes_jobs (layer-boundary rule 2).
model McpJobsToolRules {
  rules: string[];
}
