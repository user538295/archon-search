// C6 — CLI `collection reindex` and `collection reindex-metadata` (Presentation <-> REST C4). Both use the shared helpers of cli/_helpers.py (_collection_segment, _send_or_exit, _error_message, _object_body_or_exit, _poll_job_to_end, _echo_json), so a refusal (404, 409, 422, 503) prints the server's own text.
// Slice S18 ships reindex-metadata's part; slice S17 ships reindex's.
namespace ReindexCliContract;

model ReindexOptions {
  name: string;
  wait: boolean;

  // New. --json, as on `collection add`: without --wait the job ticket as REST answered it; with --wait the finished job, progress and errors on stderr. The JSON is printed before a non-zero exit, and the ticket is still printed when polling fails.
  json: boolean;

  api_url: string;
  api_key?: string;
}

model ReindexMetadataOptions {
  ...ReindexOptions;
  dry_run: boolean;
  normalize_timestamps: boolean = true;
}

// Exit 0: without --wait, the submitted lines as today. With --wait on a DONE reindex job, the completion line with the counts, e.g. "Reindex complete for 'docs': 12 files succeeded, 0 failed." (documents for a model change). reindex-metadata prints its counts and warnings as today.
model Success {
  exit_code: 0;
}

// Exit 1: a server refusal or an unreachable server; with --wait, a job that ended FAILED or CANCELLED, which prints status and error and, when result is present, the same counts. An older server's job without result prints no counts.
model Failure {
  exit_code: 1;
  message: string;
}
