// C1 — One page of a collection's documents (wire shape of every interface). REST sends it as DocumentListResponse,
// the MCP tool `list_documents` answers it unchanged, and `document list --json` prints it. The field names are the ones
// REST sends today; only the order, the marker and the values for large collections change.

namespace DocumentPageContract;

// One document: the chunks of one doc_id that the caller may see. A document with no visible chunk has no entry.
@friendlyName("DocumentInfoItem")
model DocumentEntry {
  doc_id: string;

  // The stored path. When the chunks of one doc_id disagree (possible after an import), the smallest visible one.
  source_path: string;

  // Visible chunks only.
  chunk_count: integer;

  // ISO 8601 as stored; the latest among the visible chunks, a null counting as "".
  indexed_at: string;

  // Union of the visible chunks' scope tags, sorted; empty when there are none. Always sent; the published schema has a
  // default, so it is not listed as required.
  scopes?: string[] = #[];
}

@friendlyName("DocumentListResponse")
model DocumentPage {
  // Ascending by (source_path, doc_id), compared as plain strings (code point order, case-sensitive).
  items: DocumentEntry[];

  // Opaque marker for the next page, null on the last page. Only [A-Za-z0-9._-], so a shell needs no quoting.
  next_cursor: string | null;

  // Documents visible to the caller at the time of this page, counted from the same read as `items`.
  total: integer;
}
