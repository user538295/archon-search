// C5 — MCP tools add_collection and delete_collection (client <-> server over MCP), both new. Thin adapters over C1,
// registered for every key; not search tools, so a client disconnect never cancels them.
import "./06_job_resume_and_cancel-c8-shared-job-render.tsp";

namespace CollectionAddDeleteMcpContract;

model AddArguments {
  path: string;
  embedding_model?: string | null = null;
}

model DeleteArguments {
  collection: string;
}

model DeleteResponse {
  name: string;
  deleted: boolean;
}

// In-band tool error, never an exception to the client. Texts are C1's.
model AddError {
  error: string;
  code:
    | "forbidden"
    | "ingest_busy"
    | "validation_error"
    | "path_unsafe"
    | "conflict"
    | "config_persist_failed"
    | "store_busy"
    | "schema_validation_error"
    | "internal_error";
}

model DeleteError {
  error: string;
  code:
    | "not_found"
    | "conflict"
    | "forbidden"
    | "store_busy"
    | "config_persist_failed"
    | "collection_drop_failed"
    | "metadata_store_error"
    | "schema_validation_error"
    | "internal_error";
}

// add_collection: annotations readOnlyHint, destructiveHint, idempotentHint, openWorldHint all false. Answers the job at
// once, as POST /collections/; the description says to follow it with get_job, that an admin key is needed, that `path`
// is a folder on the server, and that this differs from ingest_directory, which waits. Its chunks are recorded
// ingested_by "http", as the other MCP ingest tools, until roadmap S16 (D6) switches them all to "mcp".
// delete_collection: annotations destructiveHint true, the other three false. The description says it removes the
// collection from the index and from the server's folder list, keeps the files on disk, and that a listed folder needs
// an admin key. No confirmation argument.
// Both resolve the caller per call and refuse a call with no identity (ADR 17). They build C1 from the app.state handle
// create_mcp_http_app already receives (api_key_state, renamed app_state); an MCP app built without the server's state
// answers internal_error.
interface Tools {
  add_collection(...AddArguments): SharedJobRenderContract.JobResponse | AddError;
  delete_collection(...DeleteArguments): DeleteResponse | DeleteError;
}
