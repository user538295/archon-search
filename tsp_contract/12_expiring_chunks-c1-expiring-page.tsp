// C1 — One page of a collection's expiring files (wire shape of every interface). REST sends it as
// ExpiringDocumentsResponse, the MCP tool `list_expiring_documents` answers it unchanged, and `document expiring --json`
// prints it. It replaces the chunk rows of ExpiringChunkItem / ExpiringChunksResponse (and `page_count`).

namespace ExpiringPageContract;

// One file: the chunks of one doc_id that the caller may see. An entry exists only when at least one visible chunk is
// dated at or before the end of the window (overdue chunks included).
@friendlyName("ExpiringDocumentItem")
model ExpiringDocumentEntry {
  doc_id: string;

  // The stored path, by the document list's rule: the smallest over all visible chunks of the doc_id.
  source_path: string;

  // The earliest expires_at among the visible chunks, as stored: fixed-width UTC `YYYY-MM-DDTHH:MM:SS.ffffffZ`.
  earliest_expires_at: string;

  // Visible chunks dated at or before the end of the window, overdue ones included. At least 1.
  expiring_chunk_count: integer;

  // All visible chunks, undated ones and ones dated after the window included.
  chunk_count: integer;

  // True when `earliest_expires_at` is earlier than the time of this request (the cleanup rule `expires_at < now`).
  overdue: boolean;
}

@friendlyName("ExpiringDocumentsResponse")
model ExpiringPage {
  // The window that was applied, in hours: the requested one, else the cursor's, else 24.
  within_hours: integer;

  // Ascending by (earliest_expires_at, doc_id), compared as plain strings: overdue files come first, then upcoming ones by date.
  items: ExpiringDocumentEntry[];

  // Opaque marker for the next page, null on the last page. Only [A-Za-z0-9._-], so a shell needs no quoting.
  next_cursor: string | null;

  // Matching files visible to the caller at the time of this page, counted from the same read as `items`.
  total: integer;
}
