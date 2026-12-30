// C2 — Document list use case (Interface Adapters <-> Use Cases), new archon_search/services/documents_service.py, and
// the one store read behind it (Use Cases <-> Frameworks & Drivers), SearchStore.list_documents. The service is the only
// place the list is ordered, paged and counted; adapters only build the command, render the outcome and map errors.
// Neither layer returns a wire model: adapters render DocumentsListOutcome into C1.

namespace DocumentsServiceContract;

model AuthIdentity {
  `namespace`: string;
  admin: boolean;
}

model DocumentsListCommand {
  collection: string;

  // Default, bounds and the out-of-range text come from archon_search/services/list_limits.py (1 to 200).
  limit: int32 = 50;

  // next_cursor of the previous page; absent for page 1. The token is `d1.` followed by unpadded URL-safe base64 of the
  // JSON pair [source_path, doc_id] of the previous page's last item, the JSON written as UTF-8 with ensure_ascii=False
  // and compact separators (`,` and `:`). It is a position, not a reference: that document may be gone. It is not
  // signed: an edited token that passes the check is just another position.
  // Accepted only if all hold: the whole token matches `d1\.[A-Za-z0-9_-]+`; it decodes to a JSON array of exactly two
  // strings; encoding that pair again gives the input exactly. Any decode or encode error (a lone surrogate, deep
  // nesting) is a refusal, as are an empty string and a pre-change 64-hex doc_id.
  cursor?: string;
}

// ServiceError(VALIDATION). Rules run in a fixed order before any store call: limit, then cursor. The rejected value is
// never echoed.
model ValidationFailed {
  code: "validation_error";
  detail:
    | "limit must be between 1 and 200"
    | "cursor is not a document-list marker; restart the listing without a cursor";
}

// ServiceError(METADATA_STORE_ERROR): the collection metadata or the chunk table could not be read. Never an empty page.
model MetadataStoreError {
  code: "metadata_store_error";
  detail: "service unavailable: metadata store could not be reached";
}

// The stored-document dataclass of archon_search/_types.py (unchanged).
model DocumentInfo {
  doc_id: string;
  source_path: string;
  chunk_count: integer;
  indexed_at: string;
  scopes: string[];
}

model DocumentsListOutcome {
  items: DocumentInfo[];
  next_cursor: string | null;
  total: integer;
}

interface DocumentsService {
  // Visibility is `lookup_visible` with `configured_collection_paths` (the collection list's rule).
  // null = the caller cannot see the name; each adapter words `Collection '<name>' not found`.
  // Visible without a metadata row (a configured folder never synced): an empty page with NO chunk-table read
  // (SearchStore.list_documents is not called; lookup_visible still reads metadata).
  // A store refusal because another namespace owns the name by now is also null.
  // Raises ValidationFailed, MetadataStoreError.
  list(command: DocumentsListCommand, caller: AuthIdentity): DocumentsListOutcome | null;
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
  // Every document of `collection` visible to `namespace` (chunk ACL, per chunk), in no particular order, from ONE read
  // of the chunk table with no row cap. A table absent from the table list gives an empty result; a table that is there
  // but cannot be opened, described or read raises StoreReadError. Ownership is checked first
  // (CollectionOwnershipError). Tables without the `acl` or `scopes` column stay supported.
  // The table comes from _open_chunk_table_for_read(include_restricted=True) and its schema is read inside
  // _translate_read_errors; arrow conversion and aggregation run off the event loop (asyncio.to_thread).
  list_documents(collection: string, `namespace`: string): DocumentInfo[];
}
