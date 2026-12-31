// C1 — Collection update use case (Interface Adapters <-> Use Cases): CollectionsService.update in
// archon_search/services/collections_service.py, beside `list` and `detail`. The one place of every rule of the change;
// PATCH and MCP update_collection build the command, render the outcome and catch no core exception. No wire model.
import "./09_collection_info-c1-collection-detail.tsp";

namespace CollectionUpdateServiceContract;

model AuthIdentity {
  `namespace`: string;
  admin: boolean; // Gives no extra reach here: the caller's own namespace only.
}

model CollectionUpdateCommand {
  collection: string;

  // Absent or null: keep the model.
  embedding_model?: string | null;

  // Absent: keep. null: remove the default. A number: 1 to 2147483647 (one pair of constants in constants.py).
  // The adapters convey "absent" apart from null.
  default_ttl_seconds?: integer | null;
}

// The caller does not see the collection (the adapter words `Collection '<name>' not found`).
model CollectionNotVisible {
  value: null;
}

// ServiceError(VALIDATION), one of:
//   "unsupported model '<name>'; supported: <list>" (built from the name and the model_specs registry, never str(exc))
//   "default_ttl_seconds must be between 1 and 2147483647"
//   "collection has no source folder, so a reindex has nothing to read; the embedding model cannot be changed"
//   "dimension mismatch: stored vectors have dimension <n>, but model '<name>' produces dimension <m>"
//   "collection name cannot be stored; it must be 1 to 64 letters, digits, '_' or '-', starting with a letter or digit" (a change that needs a record)
model ValidationFailure {
  code: "validation_error";
  detail: string;
}

// ServiceError(REINDEX_IN_PROGRESS), a new kind with a fixed detail and the existing `conflict` code.
model ReindexInProgress {
  code: "conflict";
  detail: "reindex in progress; wait for job to complete before changing embedding model";
}

// ServiceError(STORE_BUSY): the collection lock was not acquired in time, or an immediate model switch met a write in
// progress (rule 6). MCP sends this detail; PATCH renders STORE_BUSY_DETAIL with Retry-After instead (C2).
model StoreBusy {
  code: "store_busy";
  detail: "collection is busy with another write; retry later";
}

// ServiceError(METADATA_STORE_ERROR): the collection metadata could not be read.
model MetadataStoreError {
  code: "metadata_store_error";
  detail: "service unavailable: metadata store could not be reached";
}

// Rules, in this order. A refusal writes nothing, whatever else the command asked for.
// 1. Visibility: `lookup_visible` with `configured_collection_paths` (the list's rule). Not visible: nothing more is
//    checked or read about the collection.
// 2. Values: the expiry range, then the model name (`validate_embedding_model`, before the lock).
// 3. Under the collection lock the config folders and the row are read again (DELETE changes both under this lock):
//    a row that rule 1 saw and is gone now is not visible; without a row visibility is checked again over all namespaces.
// 4. Model. "Current model" is the effective one (`resolve_active_model`: an unpinned row means the global default).
//    Absent: no model change. Equal to current: cancels a pending switch, else no change; no other check applies.
//    Any other model, the already pending one included, is refused without a source folder (the name is not in
//    `configured_collection_paths`), then refused when a chunk table exists with another vector size. Passing both:
//    already pending = no change; stored chunks = it becomes pending with needs_reindex; no chunks = switch at once
//    (description vector, pending, needs_reindex and reindex_job_id cleared).
// 5. A change of the model state (set, switch or cancel pending) is refused while the job named by reindex_job_id may
//    still write (`may_write_collection`: PENDING, RUNNING, CANCELLING). An expiry change is not.
// 6. A switch at once is refused as STORE_BUSY while `JobStore.find_active_collection_job` or
//    `SearchStore.has_active_writer` reports a write: that write may be embedding with the old model.
// 7. One row write holds the model fields and the expiry. A reindex_job_id is stale, and cleared, only when its job is
//    missing or may no longer write (`may_write_collection`); a CANCELLING job keeps it.
//    Without a job store (the MCP app may have none) rule 5, the job half of rule 6 and the clearing are skipped.
// 8. A collection without a row (configured folder, nothing recorded) gets one only when the command sets an expiry or
//    names another model: namespace `default`, the current model, schema_version the current store version when it has no
//    chunk table and 0 when it has one (so `migrate` still offers its column migrations); rules 4 to 7 then apply to it.
//    It is written under the lock after all rows were read again, never over a row that appeared meanwhile.
// 9. The answer is the collection detail with the lifecycle overlay, also for a collection that still has no row.
interface CollectionsService {
  update(command: CollectionUpdateCommand, caller: AuthIdentity):
    | CollectionDetailContract.CollectionDetail
    | CollectionNotVisible
    | ValidationFailure
    | ReindexInProgress
    | StoreBusy
    | MetadataStoreError;
}
