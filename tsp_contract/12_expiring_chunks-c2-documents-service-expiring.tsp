// C2 — Expiring-files use case (Interface Adapters <-> Use Cases), DocumentsService.list_expiring in
// archon_search/services/documents_service.py, and the one store read behind it (Use Cases <-> Frameworks & Drivers),
// SearchStore.list_expiring_documents, which replaces SearchStore.query_expiring_chunks. The service is the only place
// the window is checked and applied and the list is ordered, paged and counted. Neither layer returns a wire model:
// adapters render DocumentsExpiringOutcome into C1.

namespace DocumentsExpiringContract;

model AuthIdentity {
  `namespace`: string;
  admin: boolean;
}

model DocumentsExpiringCommand {
  collection: string;

  // Default and bounds are one definition in archon_search/constants.py (24; 1 to 8760). Only the service applies the
  // default; the REST query parameter and the CLI option use the bounds only; the MCP signature uses neither. Absent:
  // the cursor's window, else 24. With a cursor, a value that differs from the cursor's window is refused.
  within_hours?: int32;

  // Default, bounds and the out-of-range text come from archon_search/services/list_limits.py (1 to 200).
  limit: int32 = 50;

  // next_cursor of the previous page; absent for page 1. The token is `e1.` followed by unpadded URL-safe base64 of the
  // JSON array [within_hours, earliest_expires_at, doc_id]: the window applied and the previous page's last item,
  // written as the document-list marker writes its pair. It is a position, not a reference: that file may be gone. It
  // carries no path and no clock, and it is not signed: an edited token that passes the check is just another one.
  // Accepted only if all hold: the whole token matches `e1\.[A-Za-z0-9_-]+`; it decodes to a JSON array of exactly an
  // integer (not a boolean) from 1 to 8760 and two strings; encoding it again gives the input exactly. A document-list
  // marker (`d1.`), an old `<expires_at>::<chunk_id>` cursor and an empty string are refused.
  cursor?: string;
}

// ServiceError(VALIDATION). Rules run in a fixed order before any store call: within_hours range, limit, cursor, then
// within_hours against the cursor's window. The rejected value is never echoed.
model ValidationFailed {
  code: "validation_error";
  detail:
    | "within_hours must be between 1 and 8760"
    | "limit must be between 1 and 200"
    | "cursor is not an expiring-list marker; restart the listing without a cursor"
    | "within_hours differs from the window of the cursor; omit it or restart the listing without a cursor";
}

// ServiceError(METADATA_STORE_ERROR): the collection metadata or the chunk table could not be read. Never an empty page.
model MetadataStoreError {
  code: "metadata_store_error";
  detail: "service unavailable: metadata store could not be reached";
}

// New dataclass in archon_search/_types.py, beside DocumentInfo; derived per request, never stored. The fields are those
// of C1's entry.
model ExpiringDocumentInfo {
  doc_id: string;
  source_path: string;
  earliest_expires_at: string;
  expiring_chunk_count: integer;
  chunk_count: integer;
  overdue: boolean;
}

model DocumentsExpiringOutcome {
  within_hours: int32;
  items: ExpiringDocumentInfo[];
  next_cursor: string | null;
  total: integer;
}

interface DocumentsService {
  // Visibility is the document list's: `lookup_visible` with `configured_collection_paths`, in the caller's namespace
  // only (an admin key included). null = the caller cannot see the name; each adapter words
  // `Collection '<name>' not found`. Visible without a metadata row (a configured folder never synced): an empty page
  // with NO chunk-table read. A store refusal because another namespace owns the name by now is also null.
  // The service reads the clock once per request: now, and cutoff = now + within_hours, both normalize_iso_utc.
  // Raises ValidationFailed, MetadataStoreError.
  list_expiring(command: DocumentsExpiringCommand, caller: AuthIdentity): DocumentsExpiringOutcome | null;
}

// SearchStore raises these; only the service catches them.
model StoreReadError {
  collection: string;
}

model CollectionOwnershipError {
  collection: string;
  `namespace`: string;
}

interface SearchStore {
  // Every file of `collection` with at least one chunk visible to `namespace` and dated at or before `cutoff`, in no
  // particular order. In this order: ownership check (CollectionOwnershipError), table lookup, `expires_at` column check, `count_rows` on `expires_at <= cutoff`
  // (the cutoff quoted with `_sql_quote_str`; no matching chunk answers empty), then ONE read of the chunk table with no
  // row cap. The chunk ACL applies per chunk, to the counts,
  // the earliest date and the path alike. `overdue` is `expires_at < now`; a chunk dated exactly `cutoff` matches.
  // A table absent from the table list, and a table without the `expires_at` column (never migrated), give an empty
  // result; a table without the `acl` column has no hidden chunk. A table that is there but cannot be opened, described
  // or read raises StoreReadError.
  list_expiring_documents(
    collection: string,
    `namespace`: string,
    now: string,
    cutoff: string,
  ): ExpiringDocumentInfo[];
}
