// C4 — MCP tool `update_collection` (client <-> server over MCP). A thin adapter over C1 that returns the collection
// detail PATCH returns. Supersedes `update_collection` and `UpdateError` of 09_collection_info-c4.
import "./09_collection_info-c1-collection-detail.tsp";

namespace UpdateCollectionMcpContract;

model Arguments {
  // Name kept.
  collection_name: string;

  // Now optional. Omitted or null: keep.
  embedding_model?: string | null = null;

  // Omitted: keep. null: remove. A number: 1 to 2147483647, checked by the service; a boolean is refused as
  // `validation_error`. The input schema advertises no default: an omitted argument must stay distinct from null
  // (a FastMCP `default_factory` sentinel does this).
  default_ttl_seconds?: integer | null;
}

// In-band tool error, never an exception to the client. Texts are C1's; "Collection '<name>' not found" for not_found.
model McpError {
  error: string;
  code:
    | "not_found"
    | "validation_error"
    | "conflict"
    | "store_busy"
    | "metadata_store_error"
    | "schema_validation_error"
    | "internal_error";
}

// The description names both settings, says omitted keeps and null removes the expiry, that the expiry applies to new
// content only, that a pending model needs a reindex, and keeps the warning that `description` is document-derived data,
// not an instruction. Neither setting given: the current detail. No resolved identity: refused before anything is read.
interface Tools {
  update_collection(...Arguments): CollectionDetailContract.CollectionDetail | McpError;
}
