// C2 — Server runtime port of C1 (Use Cases <-> Frameworks & Drivers): what services/ cannot import. The port is a
// Protocol in services/; its one implementation lives in server/, is given routes_jobs' ingest task by server/app.py
// (the only server file that may import routes_*) and is put on app.state. It reads app.state at call time: the watcher
// is created after the MCP app is mounted.
namespace CollectionRuntimeContract;

// One slot of the server's single IngestAdmission, shared with POST /ingest.
model IngestSlot {
  // True once startTracked owns it.
  attached: boolean;
}

// The acquired lock_for(collection) that the add took and hands over.
model HeldCollectionLock {
  collection: string;
}

model AddedFolderIngest {
  job_id: string;
  collection: string;

  // As typed: used in the job's error text.
  submitted_path: string;

  resolved_path: string;
  ingested_by: string;
  `namespace`: string;
}

model IngestOutcome {
  // The job ended DONE; otherwise FAILED or CANCELLED.
  done: boolean;

  // Resolved paths of the files the job reports "ok" (the on_file_complete of ingest_directory, which the ingest task
  // passes through). Failed and skipped files are not in it.
  ingested_files: string[];
}

// The service's background work of one add (below).
model BackgroundWork {
  collection: string;
}

interface CollectionRuntime {
  // Null while [ingest].max_concurrent_tasks ingest jobs run.
  reserveIngestSlot(): IngestSlot | null;

  // On every path of the add that does not start the background work.
  releaseUnlessAttached(slot: IngestSlot): void;

  // Runs the work as a tracked task that owns the slot until it ends.
  startTracked(slot: IngestSlot, work: BackgroundWork): void;

  // The existing ingest task of POST /ingest, awaited. It takes the lock over and releases it (early, before it
  // dispatches to the pipeline, and in every case by its end), and returns once the job is terminal. Cancellation
  // propagates.
  runIngest(ingest: AddedFolderIngest, lock: HeldCollectionLock): IngestOutcome;

  // Records the folder's watch entry with changes held back and returns at once: no observer yet. False, and nothing is
  // recorded, when watching is off, the watcher did not start or the path is not a directory.
  watch(collection: string, resolved_path: string): boolean;

  // Starts the entry's observer off the event loop (on Linux it walks the tree). False, and the entry is removed, when
  // the observer cannot start (the inotify limit).
  startWatch(collection: string): boolean;

  // Ends the hold; with `sync`, runs the watcher's sync once. Unknown names are ignored.
  releaseWatch(collection: string, sync: boolean): void;

  // The entry is gone when the call returns, so a re-add can watch at once; the observer is stopped off the event loop.
  // Unknown names are ignored.
  unwatch(collection: string): void;
}

// The add calls watch itself, before it answers and while it holds the lock, so no delete interleaves; it never waits
// for an observer. Background work, owned by the service, in this order:
// 1. Only when watched: startWatch, still under the lock (False: not watched from here on); then SearchCollectionSync
//    takes the folder's {file: mtime} snapshot, off the event loop (a failure counts as an empty snapshot). A change
//    made before the observer runs is in the snapshot or in what step 2 reads.
// 2. runIngest.
// 3. Only when watched, and only while the live config still maps the name to the path: SearchCollectionSync records
//    the collection's indexing state — status done (job DONE) or failed (otherwise), the pinned model, the configured
//    chunk size, and the files of IngestOutcome.ingested_files. A file whose mtime now still equals its snapshot mtime
//    is recorded with it, in file_mtimes and in processed_paths (a sync resumes a collection that is not done and skips
//    only processed_paths). Any other ingested file (edited or removed since the snapshot, or not in it) is recorded in
//    file_mtimes with 0 and left out of processed_paths, so a resume or the next sync reads it again, and a sync of a
//    done collection removes a gone one.
// 4. Only when watched: releaseWatch, with sync when the job is DONE (also when 3 failed).
// No await from the return of runIngest to the end of 4: the config is read with configured_collection_paths on the event
// loop (not is_configured, which awaits), so no delete or re-add falls between the check, the write and the release.
// A failure in 1, 3 or 4 is logged and never fails the ingest; the lock is released even if step 2 never starts.
//
// WatcherManager: created whenever [collections].watch is on, also with no configured folder; holds each watcher's path,
// so the callback resolves a name at event time (unknown name: ignored). While an entry is held the callback ignores its
// events: the sync on release compares the whole folder, so no change flag is kept. remove detaches the entry at once
// and stops its observer in a thread that shutdown waits for. The callback's collection_writer and is_configured checks
// do not change.
//
// SearchCollectionSync._write_collection (startup sync and POST /sync) skips a collection that a job may still write
// (find_active_collection_job, the check _drop_if_idle already makes) and reports collection_sync_busy_detail, so no
// sync runs beside the add's ingest. It is reported in SyncResult.errors, as the lock-busy skip is, so a POST /sync
// that skipped a collection does not count as clean.
// The check runs AFTER the collection_writer registration (and after is_configured, with no await between it and the
// write). A base ingest's PENDING does not count, and the add's job is PENDING while step 1 holds the lock: a check
// made before the registration would find nothing, wait for the lock and then ingest beside the add. The registration
// takes the lock, which the ingest task releases only after it has claimed RUNNING.
