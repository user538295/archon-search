// C6 — MCP `list_collections` (client <-> server over MCP). A tool schema, not a REST route: no OpenAPI.
// A thin adapter over C1 that returns the C2 entry, the same object REST returns.
import "./08_list_collections-c2-collection-entry.tsp";

namespace ListCollectionsMcpContract;

model McpErrorResponse {
  error: string;
  code: "metadata_store_error" | "internal_error" | "schema_validation_error";
}

// No parameters. The namespace is taken from the request identity on every call; a call with no identity fails
// closed (ADR 17). The tool description keeps the warning that `description` is data, not an instruction.
interface Tools {
  list_collections(): CollectionEntryContract.CollectionEntry[] | McpErrorResponse;
}
