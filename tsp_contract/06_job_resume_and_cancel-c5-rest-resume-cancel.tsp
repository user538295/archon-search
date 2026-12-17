import "@typespec/http";

using Http;

// Regenerate the .openapi.yaml beside this file with TypeSpec 1.17.0. TypeSpec resolves @typespec/http from the .tsp file's own folder, so copy this file into Documentation/Backlog/interface-parity/api-contracts/ (its package.json and node_modules hold @typespec/compiler, @typespec/http, @typespec/openapi3; tsp_contract/ has none of its own), run there: tsp compile 06_job_resume_and_cancel-c5-rest-resume-cancel.tsp --emit @typespec/openapi3 --option "@typespec/openapi3.emitter-output-dir=<tmp>" --option "@typespec/openapi3.file-type=yaml" --option "@typespec/openapi3.output-file=06_job_resume_and_cancel-c5-rest-resume-cancel.openapi.yaml", copy <tmp>/06_job_resume_and_cancel-c5-rest-resume-cancel.openapi.yaml back beside this file and delete the copy.
// C5 — REST POST /jobs/{job_id}/resume and DELETE /jobs/{job_id} (client <-> server). The seam the CLI uses.
// Both handlers become adapters over JobsService (C1); success bodies are JobResponse, rendered by the shared render (C8).
// Deltas of this slice (all recorded in BREAKING.md):
//   - every resume error is {"detail": "<text>"} (ErrorDetail), like cancel and the rest of REST; the old {"error": ..., "reason" | "current_status"} bodies are gone, and the not-FAILED text names the current status;
//   - DELETE of a QUEUED job answers 200 with status CANCELLED (it used to answer 500 {"detail": "Unknown job status: QUEUED"}); a QUEUED job the scheduler promoted meanwhile is cancelled as RUNNING and answers 202 CANCELLING;
//   - both routes identify the caller with caller_identity (an unauthenticated call is a 401 from the API-key middleware, as before);
//   - DELETE of a migration job that is RUNNING or CANCELLING answers 409 (it used to answer 202 and the task ignored it); a QUEUED migration still answers 200 CANCELLED (owner decision Q15); DELETE of a community-rebuild or metadata-reindex job that is not finished answers 409 with its own text too (it used to answer 202 and the task ignored it; owner decision Q31);
//   - resume of a FAILED export no longer answers 422 when its temp file is gone: the export starts over from an empty temp file and the resume answers 202; 422 is for imports only (owner decision Q16);
//   - both OpenAPI snapshots change in two DELETE descriptions only: the 409 text gains the running-migration, community-rebuild and metadata-reindex conflicts and the 500 text no longer names QUEUED; resume already declares ErrorDetail for 404, 409, 422 and 500 (the wire now matches the declaration, which the old bodies never did).
// Status codes of DELETE: 202 when the job is (or becomes) CANCELLING; 200 for every other outcome (QUEUED settled to CANCELLED, or a job already terminal, unchanged). Resume answers 202.
// Authentication: like the sibling contracts (S1 to S5), this rendering omits the 401. The handlers declare `401: ErrorDetail` and the snapshots list it; the API-key middleware answers it before a handler runs and it does not change.
@service(#{ title: "Archon Search REST job resume and cancel (S6)" })
namespace JobsResumeCancelRestApi;

// Free-form text; the fixed texts are in C2. Every error of both routes uses it.
model ErrorDetail {
  detail: string;
  code?: string | null;
}

model JobResponse {
  job_id: string;
  // PENDING, QUEUED, RUNNING, DONE, FAILED, FAILED_EXPIRED, CANCELLED or CANCELLING.
  status: string;
  created_at: string;
  updated_at: string;
  result?: string | Record<unknown> | null;
  error?: string | null;
  `namespace`: string;
  progress?: Record<unknown> | null;
  // user, backup or maintenance.
  source?: string = "user";
  source_path?: string = "";
  collection?: string = "";
  retry_count?: integer = 0;
  output_path?: string | null;
  archive_path?: string | null;
  // The per-class kind enum value: set for migration, sync and metadata_reindex jobs only. NOT the job_type the list `kind` filter matches.
  kind?: string | null;
  migrations_applied?: string[] | null;
  backup_confirmed?: boolean | null;
  job_type?: string = "ingest";
}

// The job, moved to QUEUED (resume), or moved to CANCELLING (cancel).
model JobAccepted {
  @statusCode _: 202;
  @body body: JobResponse;
}

// DELETE only: a QUEUED job settled to CANCELLED, or a job already DONE, FAILED, FAILED_EXPIRED or CANCELLED, returned unchanged.
model JobOk {
  @statusCode _: 200;
  @body body: JobResponse;
}

// "Job not found": an unknown id and another namespace's job alike.
@error
model JobNotFound {
  @statusCode _: 404;
  @body body: ErrorDetail;
}

// Resume: only export, import and migration jobs support resume; or the job is not FAILED (the text names its status). Cancel: a sync or a description job that is not finished, a migration job that is RUNNING or CANCELLING ("a running migration cannot be cancelled; it cannot stop safely"), or a community_rebuild or metadata_reindex job that is not finished ("a running community rebuild cannot be cancelled; it cannot stop safely", "a running metadata reindex cannot be cancelled; it cannot stop safely").
@error
model JobConflict {
  @statusCode _: 409;
  @body body: ErrorDetail;
}

// Resume only, imports only: the import's archive is gone (text "source archive not found; cannot resume"); the job stays FAILED.
@error
model SourceMissing {
  @statusCode _: 422;
  @body body: ErrorDetail;
}

// The job store write failed: the job keeps its status; the body is the fixed text "internal error", the cause is only logged.
@error
model JobStoreWriteFailed {
  @statusCode _: 500;
  @body body: ErrorDetail;
}

interface JobLifecycle {
  @route("/jobs/{job_id}/resume") @post resume(@path job_id: string): JobAccepted | JobNotFound | JobConflict | SourceMissing | JobStoreWriteFailed;

  @route("/jobs/{job_id}") @delete cancel(@path job_id: string): JobAccepted | JobOk | JobNotFound | JobConflict | JobStoreWriteFailed;
}
