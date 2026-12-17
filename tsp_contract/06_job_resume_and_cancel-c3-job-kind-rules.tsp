// C3 — Resumable and cancellable job kinds (Entities <-> Use Cases).
// The two rules live in jobs/model.py beside JOB_CLASS_KINDS and KIND_FILTER_CLASSES, so one place says which job classes support resume and which refuse cancel; today both are isinstance chains inside the REST handlers. The service reads them; no adapter keeps its own copy.
// Guard test (a failing test, never an import-time error): every class in the kind table is classified for both rules, the two sets contain only classes of the table, and a new job class that is in neither the resumable set nor the test's explicit "not resumable" list fails it, and one that is under no not-cancellable rule and not in the test's explicit "cancellable" list fails it too (so a new unstoppable class is never silently cancellable).
namespace JobKindRulesContract;

enum JobClass {
  migration,
  `export`,
  `import`,
  reindex,
  delete,
  community_rebuild,
  sync,
  metadata_reindex,
  description,
  ingest,
}

// Only these can restart (an import continues after the lines it consumed; an export and a migration start over). Everything else answers job_not_resumable (409), as REST does today.
enum ResumableJobClass {
  `export`,
  `import`,
  migration,
}

// Nothing can interrupt these while they run. Terminal ones still answer the idempotent 200 (the terminal check runs first).
enum NotCancellableJobClass {
  sync,
  description,
  migration,
  community_rebuild,
  metadata_reindex,
}

// When the rule applies. sync, description, community_rebuild and metadata_reindex (owner decision Q31: their tasks never read CANCELLING; both are created RUNNING by their route and never QUEUED or PENDING on a live store, so they have no cancellable state): any status that is not terminal. migration (owner decision Q15): RUNNING or CANCELLING, because _migration_task never reads CANCELLING and cannot stop safely; a QUEUED migration (resumed, never started) stays cancellable and goes straight to CANCELLED.
enum RefusedWhile {
  not_terminal,
  running_or_cancelling,
}

model NotCancellableRule {
  class: NotCancellableJobClass;
  refused_while: RefusedWhile;
  // The caller text of job_not_cancellable.
  text: string;
}

// sync        not_terminal            "a sync cannot be cancelled"
// description not_terminal            "a description job cannot be cancelled"
// migration   running_or_cancelling   "a running migration cannot be cancelled; it cannot stop safely"
// community_rebuild  not_terminal     "a running community rebuild cannot be cancelled; it cannot stop safely"
// metadata_reindex   not_terminal     "a running metadata reindex cannot be cancelled; it cannot stop safely"

// What resume checks on disk for a FAILED job of a resumable class.
enum SourceCheck {
  // No check (owner decision Q16): an export always starts over from an empty temp file, so its progress is informational and a missing temp file never blocks a resume.
  export_none,
  // The archive file must exist.
  import_archive,
  // No file check (the task re-reads the pending migration spec).
  none,
}

// The cancel action per current status, for a job whose class is cancellable (C1 has the full order).
enum CancelAction {
  settle_to_cancelled,
  move_to_cancelling,
  return_unchanged,
  conflict,
}

model CancelRule {
  status: string;
  action: CancelAction;
}

// PENDING, RUNNING -> move_to_cancelling (not for a migration, see NotCancellableRule); QUEUED -> settle_to_cancelled; CANCELLING -> return_unchanged; DONE, FAILED, FAILED_EXPIRED, CANCELLED -> return_unchanged; non-terminal sync or description -> conflict.
