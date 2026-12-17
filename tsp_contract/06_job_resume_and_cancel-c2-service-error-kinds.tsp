// C2 — ServiceErrorKind additions and the wire table for resume and cancel (Use Cases, read by every adapter's error table).
// Five new kinds join the closed set (21 -> 26). Existing kinds reused: job_not_found (code not_found, 404, "Job not found"). ServiceErrorKind.INTERNAL is NOT reusable: its fixed text is "search failed".
// ServiceError rules (unchanged): a fixed-detail kind refuses a caller text, a non-fixed kind requires one; the text is never built from an exception (the cause rides on __cause__).
// Every adapter match on ServiceErrorKind is exhaustive with assert_never: routes_jobs._error_response gains five real rows; routes_search, routes_search_with_context, routes_explain and routes_route each gain five unreachable rows; MCP has no per-kind branch (error=detail, code=code). The closed-set pin tests and the kind-count statements follow (docs list).
// No kind has a telemetry entry (jobs record none).
namespace JobsResumeCancelErrorContract;

enum ErrorKind {
  // existing
  job_not_found,
  // new
  job_not_resumable,
  job_not_failed,
  job_source_not_found,
  job_not_cancellable,
  job_store_write_failed,
}

// One row per kind: the MCP code, the REST status, who supplies the text, and the text. Texts are fixed wire text kept in services/ (moved out of routes_jobs.py where they were module constants).
model ErrorRow {
  kind: ErrorKind;
  mcp_code: string;
  rest_status: int32;
  // "fixed": the text belongs to the kind. "caller": the service passes it (a constant for job_not_cancellable, built from the status for job_not_failed).
  text_source: "fixed" | "caller";
  text: string;
}

// One row per kind, as comments (kind, MCP code, REST status, text source, text):
// job_not_found            not_found                  404  fixed   "Job not found"
// job_not_resumable        job_not_resumable          409  fixed   "only export, import, and migration jobs support resume"
// job_not_failed           job_not_failed             409  caller  "job is <STATUS>; only a FAILED job can be resumed"   (<STATUS> is the current status value, e.g. QUEUED)
// job_source_not_found     source_not_found           422  fixed   "source archive not found; cannot resume"   (imports only, Q16)
// job_not_cancellable      job_not_cancellable        409  caller  "a sync cannot be cancelled", "a description job cannot be cancelled" (the two texts REST answers today) or "a running migration cannot be cancelled; it cannot stop safely" (a migration job RUNNING or CANCELLING, owner decision Q15), "a running community rebuild cannot be cancelled; it cannot stop safely" or "a running metadata reindex cannot be cancelled; it cannot stop safely" (a community_rebuild or metadata_reindex job not finished, owner decision Q31); no new kind, the closed set stays 26
// job_store_write_failed   internal_error             500  fixed   "internal error"   (the cause is logged by the service, never answered)
// REST body for every row: {"detail": "<text>"}. The resume routes' old {"error": ..., "reason" | "current_status"} bodies are gone (BREAKING.md).
