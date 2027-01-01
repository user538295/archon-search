// C4 — MCP ingest_file, ingest_directory, ingest_documents (client <-> server over MCP). Thin adapters over C1.ingest; each waits for the ingest to end and creates no job (roadmap D1). ingest_documents is new. collection is required on all three: a call without it is refused by the tool's argument schema and writes nothing. The default_collection parameter of create_app and create_mcp_http_app is removed.
//
// Cancellation: on every protocol era the three tools run C1.ingest through _run_to_completion, and the slot and writer registration belong to that task. A disconnect, a session DELETE or idle timeout, and notifications/cancelled therefore do not stop a started ingest; only server shutdown does. An MCP ingest creates no job, so nothing else can stop it.
//
// add_collection is unchanged except that it records ingested_by "mcp".
namespace IngestMcpToolsContract;

model IngestDocument {
  text: string;
  source_path: string;
}

// IngestResultSchema (extra=forbid). source_path is new.
model IngestResult {
  doc_id: string;
  source_path: string;
  chunks_created: int32;
  status: "ok" | "error";
  code?: "file_too_large" | "parse_error" | "invalid_document" | "path_denied" | null;
  error?: string | null;
  warnings: string[];
}

// error is C1's detail (for the field checks, REST's message without "Value error, "; for store_busy and ingest_busy, the service text ending "retry later", not REST's Retry-After wording), code its code: validation_error, invalid_parameter, path_unsafe, file_too_large, path_not_found, ingest_busy, store_busy, collection_unavailable, embedder_not_ready; internal_error and schema_validation_error as today. A request body over [server].max_request_body_mb is answered with HTTP 413 before it reaches a tool.
model McpError {
  error: string;
  code: string;
}

interface IngestTools {
  // chunk_ttl_seconds, all three tools: FastMCP reads `true` as the integer 1, so each tool keeps a boolean intact up to the service check (a wrap validator; the advertised schema stays an integer), and it is refused with C1's boolean text as invalid_parameter.
  // The path must name a file. Change: a file over max_file_mb (file_too_large) and a missing path (path_not_found) are errors, no longer results.
  ingest_file(
    path: string,
    collection: string,
    chunk_ttl_seconds?: int32,
    chunk_scopes?: string[],
  ): IngestResult | McpError;

  // The path must name a folder; a missing one is path_not_found, no longer an empty list. Reports progress (done, total), as today.
  ingest_directory(
    path: string,
    collection: string,
    glob_pattern?: string = "**/*",
    chunk_ttl_seconds?: int32,
    chunk_scopes?: string[],
  ): IngestResult[] | McpError;

  // New. Annotations: readOnlyHint false, destructiveHint true (it replaces a stored document), idempotentHint false (a repeat moves the expiry), openWorldHint false. One result per document, in list order; a source_path already in the collection is replaced.
  ingest_documents(
    documents: IngestDocument[],
    collection: string,
    chunk_ttl_seconds?: int32,
    chunk_scopes?: string[],
  ): IngestResult[] | McpError;
}
