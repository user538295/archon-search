// C2 — Ingest job (Use Cases <-> Interface Adapters and Frameworks): the CollectionRuntime port of services/collection_runtime.py, widened from "first ingest of an added folder" to any ingest job, the ingest job task, its job result, and the options a maintenance retry replays. The task moves from server/routes_jobs.py to services/ingest_job.py (ADR 20, S15 amendment), so ServerCollectionRuntime calls it directly and app.py no longer injects it; task tracking is still injected.
import "./15_ingest-c1-ingest-service.tsp";

namespace IngestJobRuntimeContract;

// Replaces AddedFolderIngest. Used by IngestService.submit and by CollectionRegistryService.add.
model JobIngest {
  job_id: string;
  `namespace`: string;
  ingest: IngestServiceContract.ResolvedIngest;

  // add_collection: true, as today. POST /ingest: false, so a job whose task is cancelled before its first step stays PENDING, loads as "never started" and, with ingest options, is retried, as today.
  cancel_if_unstarted: boolean;
}

model IngestSlot {
  attached: boolean;
}

// Awaiting it runs the ingest task; release_unstarted, for an ingest that never ran, releases the lock, when one was handed over, and with cancel_if_unstarted cancels the job.
model PendingIngest {
  job_id: string;
}

// The held asyncio.Lock of the collection.
model CollectionLock {}

// The coroutine a tracked task runs (add_collection's watch and record wrapper around the ingest).
model BackgroundWork {}

// Unchanged: what add_collection's background work reads.
model IngestOutcome {
  done: boolean;

  // Resolved paths of the folder files the pipeline finished "ok": the files read, which add_collection records as indexed. Zero-chunk ones are included, also those the job lists as not added.
  ingested_files: string[];
}

interface CollectionRuntime {
  reserveIngestSlot(): IngestSlot | void;

  // The held lock is handed over, as today. null: no lock was taken (the namespace may not write the collection); the job then fails on the store's own ownership check, as today.
  runIngest(ingest: JobIngest, lock: CollectionLock | null): PendingIngest;

  // Unchanged: work runs as a tracked task that owns the slot and calls release_unstarted when it ends before the ingest started.
  startTracked(slot: IngestSlot, work: BackgroundWork, ingest: PendingIngest): void;
}

// IngestService.run, or the server's ingest_pipeline test hook or no-op stub, which the runtime picks as _ingest_task does today.
model IngestExecutor {
  // True for run: the pipeline locks per write, so the task releases the handed lock first. False: the lock is held to the end.
  locksPerWrite: boolean;
}

// services/ingest_job.py: one function for _default_ingest_task and _default_ingest_task_with_lock, with their behaviour unchanged: claim PENDING -> RUNNING, execute, model warm-up (services/job_warmup.py, shared with import), then DONE, FAILED or CANCELLED; a handed lock is released in every case. The status helpers it shares with the reindex, sync, graph and collection route tasks move to services/job_status.py. The maintenance retry dispatcher stays in routes_jobs.py, takes the lock and runs its job through CollectionRuntime.runIngest.
interface IngestJobTask {
  runIngestJob(ingest: JobIngest, lock: CollectionLock | null, execute: IngestExecutor): void;
}

// One entry per file or document that was NOT added; never capped. Change: today only results with a code are listed, and without path or reason.
model JobFileResult {
  doc_id: string;

  // New.
  source_path: string;

  status: "error";
  code?: IngestServiceContract.ItemCode | null;

  // New.
  error: string;
}

// IngestJob.result of a DONE ingest job, served by GET /jobs/{id}, get_job and jobs show.
model IngestJobResult {
  warnings: string[];

  // Absent when everything was added.
  file_results?: JobFileResult[];
}

// IngestOptions in the jobs file (path ingests only; inline documents store none and are never retried).
model StoredIngestOptions {
  submitted_path: string;
  ingested_by: string;
  chunk_ttl_seconds?: int32 | null;
  chunk_scopes?: string[] | null;

  // New, defaulted: rows saved before this release load unchanged. The key is left out of the row when there is no pattern ("**/*" included, C1), so an older server still reads such a row; a row with a pattern loses its options on an older server, which then never retries it instead of retrying the whole folder.
  glob_pattern?: string;
}

// Maintenance retry selection (jobs/maintenance_loop.py): the retry key gains the stored pattern, so a success with one pattern does not settle a failure with another. Jobs are grouped by the exact key: origin, attempts used and the failed jobs a chain end expires never cross keys (ending the chain without a pattern expires no pattern's jobs). Only "latest", which decides what is superseded, also counts the jobs without a pattern of the same path, so a newer one settles every pattern.
model RetryKey {
  `namespace`: string;
  collection: string;
  source_path: string;
  glob_pattern?: string;
}
