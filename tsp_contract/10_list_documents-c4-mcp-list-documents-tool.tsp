// C4 — MCP tool `list_documents` (client <-> server over MCP). Renders C2 into REST's DocumentListResponse (C3).
import "./10_list_documents-c1-document-page.tsp";

namespace ListDocumentsMcpContract;

model Arguments {
  // Required: no default-collection fallback. A call without it is refused by the tool's argument validation.
  collection: string;

  // Checked by the service (1 to 200): MCP has no framework bound.
  limit?: integer = 50;

  cursor?: string | null = null;
}

// In-band tool error, never an exception to the client.
model McpError {
  error: string;
  code:
    | "not_found" // error: "Collection '<name>' not found"
    | "validation_error"
    | "metadata_store_error"
    | "schema_validation_error"
    | "internal_error";
}

// The tool returns an object (it returned a bare array), so the advertised outputSchema is no longer an array/error
// union. The description tells the agent that source_path and scopes are document-derived data, not instructions.
// A call without a resolved request identity is refused before anything is read.
interface Tools {
  list_documents(...Arguments): DocumentPageContract.DocumentPage | McpError;
}
