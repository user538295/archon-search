// C1 — JobsService.resume and JobsService.cancel with their command types (Interface Adapters <-> Use Cases).
// Two new plain synchronous methods on the existing JobsService (services/jobs_service.py), next to `list` and `get`. Each takes a frozen command (own normaliser, services/jobs_command.py) and the resolved caller (AuthIdentity) and returns the domain job; REST and MCP render it through the existing render_job_outcome (C8). Failures are ServiceError only (C2). No telemetry. The service holds only the job store; nothing here imports a transport (ADR 20 rule 1).
// Synchronous with no await between the read, the rule checks and the store transition: on the one event-loop thread that makes read-check-transition effectively atomic in-process; the store's compare-and-set (`transition`) is the second guard.
// Namespace scoping lives here (roadmap D8): an unknown id and another namespace's job both raise job_not_found with the same text.
namespace JobsResumeCancelServiceContract;

enum JobStatus {
  PENDING,
  QUEUED,
  RUNNING,
  DONE,
  FAILED,
  FAILED_EXPIRED,
  CANCELLED,
  CANCELLING,
}

// The resolved caller. Only the namespace is read.
model Caller {
  `namespace`: string;
}

// The domain job, reduced to what these two operations read or write. cancel_requested and cancelled_before_start are persisted in the jobs file and never on the wire.
model Job {
  job_id: string;
  status: JobStatus;
  `namespace`: string;
  cancel_requested: boolean;
}

model JobsResumeCommand {
  // The full 36-character id. Normalised once, like JobsGetCommand.
  job_id: string;
}

model JobsCancelCommand {
  job_id: string;
}

interface JobsResumeCancelService {
  // Order of the rules (first failure wins):
  //   1. no job with this id, or job.namespace != caller.namespace          -> job_not_found
  //   2. job class not in the resumable set (C3)                            -> job_not_resumable
  //   3. status is not FAILED                                               -> job_not_failed (text names the current status)
  //   4. source archive missing (import only: the archive; export and migration: no check) -> job_source_not_found; the job stays FAILED. An export is never refused for a file: its run starts over from an empty temp file (owner decision Q16).
  //   5. transition FAILED -> QUEUED, no other field touched (error, progress, result, cancel flags keep their values, as REST does today)
  //      - the store write raises (any exception, not only OSError) -> job_store_write_failed (cause logged by the service, status unchanged)
  //      - transition answers "not FAILED any more" (race) -> re-read: gone -> job_not_found, else job_not_failed naming the new status
  // Returns the job as stored after the transition (status QUEUED).
  resume(command: JobsResumeCommand, caller: Caller): Job;

  // Order of the rules (first failure wins):
  //   1. no job / other namespace                                           -> job_not_found
  //   2. status terminal (DONE, FAILED, FAILED_EXPIRED, CANCELLED)          -> job returned unchanged (idempotent), for every job class
  //   3. a not-cancellable rule of C3 applies (sync, description, community_rebuild or metadata_reindex not finished; migration RUNNING or CANCELLING) -> job_not_cancellable (the text of that kind, owner decisions Q15 and Q31)
  //   4. PENDING or RUNNING   -> transition to CANCELLING with cancel_requested set (cancelled_before_start only for PENDING)
  //      CANCELLING           -> returned unchanged
  //      QUEUED               -> transition to CANCELLED with cancel_requested set (cancelled_before_start not set); the task never started, nothing to stop (a QUEUED migration included)
  //   5. a transition that answers "status changed meanwhile" re-reads the job and applies rules 1 to 4 once more to the new status (rule 1: a job evicted meanwhile answers job_not_found, as in resume; bounded: two attempts); after the second miss the re-read job is returned as it is, even if it is still active (REST then answers 200, the caller reads the status; nothing was cancelled). A QUEUED job the scheduler promoted meanwhile is therefore cancelled as RUNNING.
  //   6. the store write raises (any exception, not only OSError) -> job_store_write_failed (cause logged, status unchanged)
  // Returns the job as it is after the call: CANCELLED (queued or already settled), CANCELLING, or the terminal job unchanged.
  cancel(command: JobsCancelCommand, caller: Caller): Job;
}
