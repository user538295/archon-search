// C1 — Collection add and delete use cases (Interface Adapters <-> Use Cases): CollectionRegistryService, new, in
// archon_search/services/collection_registry_service.py. The one place of every rule of both; POST /collections/,
// DELETE /collections/{name} and the MCP tools add_collection and delete_collection build a command, render the outcome
// and catch no core exception. No wire model. Built by container.build_collection_registry_service_from_state(state),
// read afresh on every call, by REST and by MCP alike.
import "./06_job_resume_and_cancel-c8-shared-job-render.tsp";

namespace CollectionRegistryServiceContract;

model AuthIdentity {
  `namespace`: string;
  admin: boolean;
}

model CollectionAddCommand {
  // As the caller typed it.
  path: string;

  // Absent or null: the server's default model.
  embedding_model?: string | null;

  // REST: the parsed X-Ingested-By header. MCP: "http", as ingest_file and ingest_directory.
  ingested_by: "cli" | "http" | "watcher" | "reindex";
}

model CollectionDeleteCommand {
  collection: string;
}

// The added collection's ingest job (the domain IngestJob; adapters render it with render_job_outcome).
model AddAccepted {
  job: SharedJobRenderContract.JobResponse;
}

model Deleted {
  name: string;
  deleted: true;
}

// The caller does not see the collection (the adapter words `Collection '<name>' not found`).
model CollectionNotVisible {
  value: null;
}

// Failures are ServiceError kinds. The new kinds are marked (new); each gets a row in every REST error table.
model AdminRequired {
  // (new) kind ADMIN_REQUIRED.
  code: "forbidden";

  detail: "this operation requires an admin API key";
}

model ModelRefused {
  // VALIDATION. "unsupported model '<name>'; supported: <list>", built from the name and the registry, never str(exc).
  code: "validation_error";

  detail: string;
}

model PathRefused {
  // (new) PATH_UNSAFE. detail is _path_safety.unsafe_path_detail(reason): REST's text, also on MCP.
  code: "path_unsafe";

  detail: string;
}

model Conflict {
  // (new) COLLECTION_CONFLICT, caller text, one of:
  //   "collection already registered"
  //   "collection name already registered"
  //   "the folder's collection name is not valid or is longer than 64 characters"
  //   "Collection '<name>' is pinned-only; remove it from 'pinned_collections' in config before deleting."
  code: "conflict";

  detail: string;
}

model IngestBusy {
  // (new) INGEST_BUSY, fixed text for interfaces without a Retry-After header; REST renders ingest_busy_503().
  code: "ingest_busy";

  detail: "too many ingest jobs are running; retry later";
}

model LockBusy {
  // STORE_BUSY (existing): the collection lock was not acquired in time. REST renders STORE_BUSY_DETAIL with Retry-After.
  code: "store_busy";

  detail: "collection is busy with another write; retry later";
}

model InUse {
  // (new) COLLECTION_IN_USE: a job or a job-less writer may still write. Caller text, one of the three of
  // server/_ingest_lock.py (job id only when the job is in the caller's namespace), which move to services/.
  code: "store_busy";

  detail: string;
}

model ConfigPersistFailed {
  // (new) CONFIG_PERSIST_FAILED.
  code: "config_persist_failed";

  detail: "could not save the collection change to the config file; see the server log for details";
}

model DropFailed {
  // (new) COLLECTION_DROP_FAILED.
  code: "collection_drop_failed";

  detail: "could not remove the collection from the store; see the server log for details";
}

model AddFailed {
  // (new) ADD_FAILED: the name read, the stub row or the job could not be written.
  code: "internal_error";

  detail: "internal error";
}

model MetadataStoreError {
  // METADATA_STORE_ERROR (existing): delete could not read the metadata.
  code: "metadata_store_error";

  detail: "service unavailable: metadata store could not be reached";
}

// add, in this order. Every refusal or failure leaves config, name record and metadata as they were.
// 1. require_admin(caller).
// 2. An ingest slot is reserved (C2), before any validation; released on every path that does not start the task.
// 3. The pinned model (given, else default) is validated.
// 4. validate_ingest_source(path, policy, admin=caller.admin).
// 5. The resolved path is in neither config list; checked again after the metadata read. No await from the second
//    check to the name record, so concurrent adds (REST and MCP alike) see each other.
// 6. Name from added_collection_name over the stored names of all namespaces.
// 7. Recorded progress of the name cleared; path appended to [collections].collections and saved; name recorded.
// 8. lock_for(name) acquired.
// 9. Under the lock: stored names read again; drop_orphan_graph(name) (C3: graph tables go only when the name has no
//    chunk table; a failure is logged and the add goes on); stub row in the caller's namespace written; job created.
//    So a folder whose first indexing stores nothing shows no old graph data.
// 10. Still under the lock: the folder's watch entry is recorded with changes held (C2); its observer is started by the
//    background work, so the answer never waits for it. A folder that cannot be watched does not fail the add.
// 11. The background work of C2 is started with the lock and the slot; the job is returned.
//
// delete, in this order. A refusal changes nothing.
// 1. Visibility: lookup_visible with configured_collection_paths. Not visible: nothing more is checked.
// 2. The name's configured folder is pinned only: Conflict, for every key.
// 3. The name's configured folder is in [collections].collections and the caller is not admin: AdminRequired.
// 4. lock_for(name) acquired (not locked_collection: an invalid configured name stays deletable).
// 5. Under the lock: the configured paths and the row are read again and rules 1 to 3 applied to them.
// 6. find_active_collection_job (any namespace) or has_active_writer: InUse.
// 7. The folder is removed from both config lists and saved (failure restores the lists).
// 8. For a name the store can hold: graph data removed (C3), then the chunk table dropped (absent is fine), with or
//    without a metadata row (a caller without a row is `default` here: rule 1 hides the name from every other
//    namespace). A failure restores and saves the config lists: DropFailed.
// 9. Base ingest retries of the name cancelled (best effort); the metadata row, when there is one, deleted (failure:
//    DropFailed; the row stays, so the same delete finishes it).
// 10. Recorded progress cleared. On every exit that leaves the folder removed, while the lock is still held: folder name
//     and manifest entry forgotten (as today) and the folder unwatched (C2). Then the lock is released and its entry
//     discarded.
interface CollectionRegistryService {
  add(command: CollectionAddCommand, caller: AuthIdentity):
    | AddAccepted
    | AdminRequired
    | IngestBusy
    | ModelRefused
    | PathRefused
    | Conflict
    | ConfigPersistFailed
    | LockBusy
    | AddFailed;

  delete(command: CollectionDeleteCommand, caller: AuthIdentity):
    | Deleted
    | CollectionNotVisible
    | Conflict
    | AdminRequired
    | LockBusy
    | InUse
    | ConfigPersistFailed
    | DropFailed
    | MetadataStoreError;
}
