// C5 — MCP reindex_collection and reindex_metadata (client <-> server over MCP). Both new. Thin adapters over C1, on the pattern of add_collection: identity from _get_request_identity, service built from app_state per call, run to the end across a client disconnect, answer render_job_outcome(job). Both are write tools: explicit annotations, not in SEARCH_TOOL_NAMES. Without server state they answer internal_error. No admin key needed.
// Slice S18 ships reindex_metadata; slice S17 ships reindex_collection.
namespace ReindexMcpToolsContract;

// The REST job body (JobResponse, 18 keys); follow it with get_job, list_jobs and, for reindex_collection only, cancel_job.
model Job {
  job_id: string;
  job_type: string;
  status: string;
  collection: string;
  result?: Record<unknown> | null;
  error?: string | null;
}

// error is C1's detail, code its code: not_found ("Collection '<name>' not found"), validation_error, conflict, store_busy; internal_error and schema_validation_error as on other tools.
model McpError {
  error: string;
  code: string;
}

interface ReindexTools {
  // Annotations: readOnlyHint false, destructiveHint true, idempotentHint false, openWorldHint false. The description says: with a pending model change every document is rebuilt from its saved text and the model switches only if all succeed; otherwise the source folder is read again; the job can be cancelled.
  reindex_collection(collection: string): Job | McpError;

  // Annotations: readOnlyHint false, destructiveHint false, idempotentHint true, openWorldHint false. dry_run previews without writing; normalize_timestamps rewrites stored dates into one fixed format. The job cannot be cancelled.
  reindex_metadata(
    collection: string,
    dry_run?: boolean = false,
    normalize_timestamps?: boolean = true,
  ): Job | McpError;
}
