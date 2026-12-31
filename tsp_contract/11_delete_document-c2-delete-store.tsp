// C2 — Delete and owner lookup (Use Cases <-> Frameworks & Drivers): SearchPipeline.delete_document and SearchStore.
// Callers that pass no `visible_to` (ingest replace, sync, maintenance) behave exactly as before.

namespace DocumentDeleteStoreContract;

model DeleteRequest {
  collection: string;
  doc_id: string;

  // The collection's OWNER namespace: keys the ownership check, the metadata row, the graph tables and the finalize.
  `namespace`: string;

  // When given: a document that has chunks, none of which passes `is_acl_allowed` for this namespace, is refused and
  // nothing is removed. Checked under the collection lock, before the delete. A table without an `acl` column hides
  // nothing.
  visible_to?: string;
}

// Raised instead of returning 0, so the pipeline runs no graph cleanup and no finalize for a document it must not touch.
model DocumentHidden {
  refusal: "hidden";
}

// StoreReadError: the ownership or ACL read under the lock failed. Nothing was removed.
model ReadFailed {
  refusal: "read_failed";
}

model OwnershipRefused {
  refusal: "ownership";
}

model StoreBusy {
  refusal: "busy";
}

interface SearchStore {
  // Every namespace holding a metadata row for `name`; empty for none. Reads only the name and namespace columns.
  collectionOwners(name: string): string[];

  // Module function: the whole string is 64 lowercase hex characters (full match, so no trailing newline). The store's
  // own document-ID checks use it too.
  isValidDocId(doc_id: string): boolean;

  // Removes every chunk of the document, hidden ones included; returns the count (0: no table or no such document).
  deleteDocument(request: DeleteRequest): integer | DocumentHidden | OwnershipRefused | ReadFailed | StoreBusy;
}

interface SearchPipeline {
  // Passes the request to the store, with no metadata-row precheck of its own: the store's ownership check is the only
  // one, so a collection removed meanwhile answers 0. Graph cleanup runs after every store answer, 0 included (as today, so a repeat
  // delete retries a failed cleanup); finalize_after_removal only when chunks were removed; neither runs on a refusal.
  deleteDocument(request: DeleteRequest): integer | DocumentHidden | OwnershipRefused | ReadFailed | StoreBusy;
}
