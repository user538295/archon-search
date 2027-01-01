// C2 — Reindex job execution (Use Cases <-> Interface Adapters and Frameworks & Drivers). The job bodies move from the route modules into ReindexService.
namespace ReindexJobContract;

// One method added to the existing CollectionRuntime port (ADR 20: one port). The work and its end callback are not expressible here. The callback runs once when the task ends, also when it was cancelled before it ran; if starting raises, the work never runs and the job is failed.
interface CollectionRuntime {
  start_task(job_id: string): void;
}

alias CountUnit = "files" | "documents";

// job.result of a reindex job its server finished; one interrupted by a restart keeps none, except a landed switch that startup reconciliation writes DONE (C1). JobResponse is unchanged.
model ReindexJobResult {
  unit: CountUnit;
  succeeded: int32;
  failed: int32;
}

// job.error, fixed texts as today where one exists; never str(exc) of an unexpected failure.
alias ReindexJobError =
  | "source folder not found or not readable"
  | "reindex failed for some files; see the server log for details"
  | "reindex failed; see the server log for details"
  | "service unavailable: embedding model still loading"
  | "the directory holds more than {limit} files (`[ingest].max_discovered_files`); ingest a subdirectory or raise the limit in `archon-search.toml`"
  | "process_restart"
  | "never started; the server restarted before it ran";

// Re-read (no pending model), in the current model; counts are files.
//  - A configured folder that is missing or cannot be listed fails the job before anything changes. An empty folder is DONE with zero counts.
//  - Every file the folder ingest selects is read again; one file's failure is counted and never stops the others; any failed file makes the job FAILED.
//  - A cancel stops before the next file; files already read stay.
//  - Once any file was rewritten, the usual batch finalization (full-text refresh, collection finalize) runs, also on cancel or failure.
model ReReadOutcome {
  status: "DONE" | "FAILED" | "CANCELLED";
  result: ReindexJobResult;
  error?: ReindexJobError;
}

// Rebuild (pending model); reads no file; counts are documents; all or nothing.
//  - A configured folder missing on disk fails the job; a collection with no configured folder is rebuilt.
//  - Saved chunk text is embedded with the target model; the stored data is not touched before the switch (C3).
//  - Cancel or failure before the switch: old data, old model, change pending.
//  - A started switch runs to its end, also across a server shutdown. Landed: DONE, also after a late cancel; the indexing state's model is set first (a failure only logs). Not landed: FAILED.
//  - DONE {documents, n, 0}; FAILED {documents, 0, n}; cancelled or failed before the count is known {documents, 0, 0}.
model RebuildOutcome {
  status: "DONE" | "FAILED" | "CANCELLED";
  result: ReindexJobResult;
  error?: ReindexJobError;
}

// Only a model change sets the rebuild mark; a re-read never does. In both modes reindex_job_id, and for a model change the mark, are cleared before the terminal status is written (the pointer stays while quarantined). A task cancelled during the switch absorbs the cancel and awaits the switch before it ends. A shutdown before the switch ends the job CANCELLED. After a model-change job ends, except by shutdown, the watched folder is synced once (release_watch with sync).
