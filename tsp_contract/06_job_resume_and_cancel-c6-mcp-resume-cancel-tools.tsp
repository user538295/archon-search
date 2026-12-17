// C6 — MCP tools `resume_job` and `cancel_job` (client <-> server over MCP/JSON-RPC at /mcp). Tool calls, not REST routes: core constructs only, no OpenAPI.
// Thin adapters in server/mcp.py (adapter-thinness test extended to both bodies): resolve the caller first (fail closed without an authenticated identity, ADR 17; the namespace is read per call, never an argument), guard the missing job store (C4), build the command, call JobsService (C1), render through render_job_outcome (C8), turn ServiceError into McpErrorResponse(error=detail, code=code) with no per-kind branch (ADR 20).
// Registered unconditionally before the `if key_store is not None` gate: 27 tools with a key store, 23 without (were 25 and 21). They are WRITES: not in SEARCH_TOOL_NAMES, so a client disconnect never cancels them.
// Annotations (first in the repo; no tool sets any today): resume_job is a write, not read-only, not destructive; cancel_job is a write and destructive (it stops work; the import's written batches stay). Both are closed-world (they touch only this server). Pinned by a test.
// Descriptions: the namespace is the caller's key's; resume_job restarts a FAILED export, import or migration job and returns the job as QUEUED, then poll get_job; cancel_job stops an active job (PENDING, RUNNING become CANCELLING and settle to CANCELLED when the task stops; a QUEUED job becomes CANCELLED at once; a finished job is returned unchanged); cancel_job warns that cancelling an import leaves the batches written so far in place and that a CANCELLED job cannot be resumed; a RUNNING or CANCELLING migration cannot be cancelled because it cannot stop safely (plan Q15, answered with the conflict); sync, description, community-rebuild and metadata-reindex jobs that are not finished cannot be cancelled either (plan Q31, answered with the conflict); resume_job on an export restarts it from the beginning (plan Q16), on an import it continues after the lines already consumed.
namespace McpResumeCancelToolsContract;

model ResumeJobArguments {
  // The full 36-character id, as in REST's path parameter and `jobs list`.
  job_id: string;
}

model CancelJobArguments {
  job_id: string;
}

// Success: REST's JobResponse JSON (C5/C8), nulls kept, same field names. MCP has no status code: whether a cancel settled or is still stopping is read from `status` (CANCELLED or CANCELLING).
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

// Error: {error: detail, code: code}.
enum ResumeCancelToolErrorCode {
  // Unknown id and another namespace's job alike; "Job not found".
  not_found,
  // resume_job only; C2 text.
  job_not_resumable,
  // resume_job only; the text names the current status.
  job_not_failed,
  // resume_job only, imports only (the archive is gone); the job stays FAILED.
  source_not_found,
  // cancel_job only; the sync, description, running-migration, running-community-rebuild or running-metadata-reindex text.
  job_not_cancellable,
  // Persist failure ("internal error") or no job store configured ("job store not configured").
  internal_error,
  // The render failed its Pydantic schema: the render is wrapped in `except ValidationError`, the error is logged and a fixed per-tool text is answered: "resume_job response failed schema validation" or "cancel_job response failed schema validation"; never echoed.
  schema_validation_error,
}

enum ToolAnnotationHint {
  readOnlyHint_false,
  destructiveHint_false_for_resume,
  destructiveHint_true_for_cancel,
  idempotentHint_true_for_cancel,
  openWorldHint_false,
}

// Arguments of the wrong type are refused by the MCP framework before the tool runs and never reach McpErrorResponse.
// The tools may not import services.validators, telemetry.entry, nor routes_jobs (layer-boundary rule 2).
model McpResumeCancelToolRules {
  rules: string[];
}
