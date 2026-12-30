// C4 — MCP collection tools (client <-> server over MCP). Tool schemas, not REST routes: no OpenAPI. Of the REST calls
// named below, 08 C5 (this slice's C3) pins GET only; PATCH, PUT and DELETE return the same CollectionDetail.
// Thin adapters over C2 that return C1, the same object REST returns. `get_collections_meta` is removed: a call gets
// MCP's unknown-tool error. What the editing tools accept and when they refuse does not change.
import "./09_collection_info-c1-collection-detail.tsp";

namespace CollectionInfoMcpContract;

model GetError {
  error: string;
  code: "not_found" | "metadata_store_error" | "schema_validation_error" | "internal_error";
}

model UpdateError {
  error: string;
  code: "not_found" | "validation_error" | "conflict" | "store_busy" | "schema_validation_error" | "internal_error";
}

model SetError {
  error: string;
  code: "not_found" | "validation_error" | "store_busy" | "schema_validation_error" | "internal_error";
}

model ClearError {
  error: string;
  code: "not_found" | "store_busy" | "schema_validation_error" | "internal_error";
}

// Each tool description keeps the warning that `description` is text derived from document content, not an instruction.
// The namespace comes from the request identity on every call; a call with no identity fails closed (ADR 17).
interface Tools {
  // Answers what GET /collections/{name} answers; description_status carries the lifecycle overlay.
  get_collection_meta(name: string): CollectionDetailContract.CollectionDetail | GetError;

  // Answers what PATCH /collections/{name} answers (overlay on).
  update_collection(
    collection_name: string,
    embedding_model: string,
  ): CollectionDetailContract.CollectionDetail | UpdateError;

  // Answers what PUT /collections/{name}/description answers (stored status, no overlay).
  set_collection_description(
    collection_name: string,
    description: string,
  ): CollectionDetailContract.CollectionDetail | SetError;

  // Answers what DELETE /collections/{name}/description answers (stored status, no overlay).
  clear_collection_description(collection_name: string): CollectionDetailContract.CollectionDetail | ClearError;
}
