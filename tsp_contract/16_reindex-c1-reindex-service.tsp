// C1 — Reindex use cases (Interface Adapters <-> Use Cases): ReindexService, new, in services/. The one place of every reindex and metadata-refresh rule; REST routes and MCP tools only build a command, render the job and map refusals. No admin rule: any key may act on the collections it can see. Slice S18 ships reindexMetadata; slice S17 adds reindex. "Service not ready" stays an adapter check.
namespace ReindexServiceContract;

model AuthIdentity {
  `namespace`: string;
  admin: boolean;
}

model ReindexCommand {
  collection: string;
}

model MetadataReindexCommand {
  collection: string;
  dry_run: boolean;
  normalize_timestamps: boolean;
}

// The stored job; adapters render it. DONE or FAILED on submit: only the refresh of a visible folder with nothing stored, as today.
model JobRecord {
  job_id: string;
  job_type: "reindex" | "metadata_reindex";
  status: "PENDING" | "RUNNING" | "DONE" | "FAILED";
}

// Visibility is lookup_visible (D12); a null result is worded "Collection '<name>' not found" (not_found) by each adapter.
alias NotVisible = null;

// Refusals, checked after visibility, in this order. Nothing is written, no job exists and no collection is marked after one, except NotRecorded. No error kind is added: VALIDATION, COLLECTION_CONFLICT (with the text below), STORE_BUSY and JOB_STORE_WRITE_FAILED.

// Reindex only: a configured folder with no meta row.
model NeverIndexed {
  code: "validation_error";
  detail: "nothing to reindex: this folder has never been indexed";
}

// Reindex only: a meta row, no configured source folder and no pending model. A configured folder missing on disk is accepted and the job fails (C2).
model NothingToReindex {
  code: "validation_error";
  detail: "nothing to reindex: the collection has no source folder and no pending model change";
}

// A job of the same operation may still write. Reindex: PENDING, RUNNING or CANCELLING. Metadata refresh: as today (RUNNING or CANCELLING; previews are not deduplicated and are refused while a writing refresh runs).
model AlreadyRunning {
  code: "conflict";
  detail: "reindex already in progress" | "metadata reindex already in progress for this collection";
}

// The collection lock was not free in time; the collection is quarantined (C3); a reindex while a writing metadata refresh is active; a model-change reindex while another writer holds the collection; a writing metadata refresh while a model change holds it. REST keeps today's busy text and Retry-After.
model Busy {
  code: "store_busy";
  detail: "collection is busy with another write; retry later";
}

// The job could not be written; for a reindex also: its pointer could not be written or its task could not be started, and then the job is FAILED with pointer and mark cleared before this answers. A metadata refresh keeps today's best-effort pointer write.
model NotRecorded {
  code: "internal_error";
  detail: "internal error";
}

alias ReindexRefusal = NeverIndexed | NothingToReindex | AlreadyRunning | Busy | NotRecorded;
alias MetadataRefusal = AlreadyRunning | Busy | NotRecorded;

interface ReindexService {
  // Answers a PENDING job; a pending model on the row makes it a model change.
  reindex(command: ReindexCommand, caller: AuthIdentity): JobRecord | NotVisible | ReindexRefusal;

  // Behaviour as today's route; the job cannot be cancelled.
  reindexMetadata(command: MetadataReindexCommand, caller: AuthIdentity): JobRecord | NotVisible | MetadataRefusal;

  // Server startup, after C3 settling and before the startup sync and the watcher: a reindex job that this start found interrupted, whose target model is now in use with nothing pending, gets the indexing state's model set and is written DONE with the row's document count. Needs JobStore to report which jobs its load marked interrupted.
  reconcileInterrupted(): void;
}
