// C1 — Document delete use case (Interface Adapters <-> Use Cases): DocumentsService.delete in
// archon_search/services/documents_service.py, beside `list`. The service alone decides visibility, the owner, the
// document-ID check and whom the hidden-document rule checks for (the store applies it, C2); adapters build the command,
// word the outcome and render errors, and catch no core exception. It returns no wire model.

namespace DocumentDeleteServiceContract;

model AuthIdentity {
  `namespace`: string;
  admin: boolean;
}

model DocumentDeleteCommand {
  collection: string;
  doc_id: string;
}

// deleted = chunks removed. 0 means "no such document": unknown, already deleted, malformed ID, fully hidden from a
// non-admin, or a configured folder that was never synced. A stored document has at least one chunk, so 0 is unambiguous.
model DocumentDeleteOutcome {
  deleted: integer;
}

// The caller does not see the collection (the adapter words `Collection '<name>' not found`).
model CollectionNotVisible {
  value: null;
}

// ServiceError(METADATA_STORE_ERROR): the collection metadata, the ownership row or the ACL column could not be read
// (the store's StoreReadError included, as in `list`). Nothing was removed.
model MetadataStoreError {
  code: "metadata_store_error";
  detail: "service unavailable: metadata store could not be reached";
}

// ServiceError(STORE_BUSY): the store's StoreBusyError, translated. Nothing was removed.
model StoreBusy {
  code: "store_busy";
  detail: "collection is busy with another write; retry later";
}

// Rules, in this order:
// 1. Collection. `lookup_visible` with `configured_collection_paths` (the list's rule). A row in the caller's namespace
//    makes that namespace the owner (a normal key's co-owned legacy name included).
//    Without one, an admin looks up every namespace holding a row for the name (storable names only): `default` if it
//    is one of them, else the first in sort order (Q1). No row anywhere: a configured folder is visible to an admin and
//    to the default namespace; anything else is not visible.
// 2. Document ID: the store's `is_valid_doc_id` (C2), else 0.
// 3. No row anywhere (configured folder never synced): 0, no chunk-table read.
// 4. Delete through the pipeline under the OWNER's namespace; `visible_to` is the caller's namespace for a non-admin and
//    absent for an admin (C2). A hidden-document refusal is 0. An ownership refusal (the name was re-created by another
//    namespace meanwhile) is "not visible"; a collection only removed meanwhile answers 0.
// When the owner is not the caller's namespace and deleted > 0, one info audit line: caller namespace, owner namespace,
// collection, doc_id, deleted.
// Any other failure propagates: REST 500, MCP internal_error.
interface DocumentsService {
  delete(command: DocumentDeleteCommand, caller: AuthIdentity):
    | DocumentDeleteOutcome
    | CollectionNotVisible
    | MetadataStoreError
    | StoreBusy;
}
