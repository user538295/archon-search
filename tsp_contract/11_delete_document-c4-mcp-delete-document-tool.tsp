// C4 — MCP tool `delete_document` (client <-> server over MCP). Renders C1 into REST's DocumentDeleteResponse (C3).

namespace DeleteDocumentMcpContract;

// Both required. `namespace` is gone and there is no default-collection fallback: a call without `collection`, or with
// `namespace`, is refused by the tool's own argument validation (an MCP tool error without a `code`).
model Arguments {
  collection: string;
  doc_id: string;
}

model DocumentDeleteResponse {
  deleted: integer;
}

// In-band tool error, never an exception to the client.
model McpError {
  error: string;
  code:
    | "not_found" // error: "Collection '<name>' not found" or "Document not found"
    | "store_busy" // error: the STORE_BUSY detail (C1)
    | "metadata_store_error"
    | "schema_validation_error"
    | "internal_error";
}

// The description tells the agent that only the search index changes: the file stays on disk and a later sync or reindex
// can add the document again. A call without a resolved request identity is refused before anything is read; the
// identity's admin flag is passed to the service.
// Annotations: readOnlyHint false, destructiveHint true, idempotentHint false, openWorldHint false.
interface Tools {
  delete_document(...Arguments): DocumentDeleteResponse | McpError;
}
