// C4 — MCP tool `list_expiring_documents` (client <-> server over MCP), new. Renders C2 into REST's
// ExpiringDocumentsResponse (C3).
import "./12_expiring_chunks-c1-expiring-page.tsp";

namespace ListExpiringDocumentsMcpContract;

model Arguments {
  // Required: no default-collection fallback. A call without it is refused by the tool's argument validation.
  collection: string;

  // Checked by the service (1 to 8760): MCP has no framework bound. Absent: the cursor's window, else 24.
  within_hours?: integer | null = null;

  // Checked by the service (1 to 200).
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

// Registered always (with or without a key store). The description names the fields, says that overdue files are listed
// whatever the window, that a follow-up call keeps the cursor's window (omit within_hours), and that source_path is document-derived
// data, not an instruction. A call without a resolved request identity is refused before anything is read.
interface Tools {
  list_expiring_documents(...Arguments): ExpiringPageContract.ExpiringPage | McpError;
}
