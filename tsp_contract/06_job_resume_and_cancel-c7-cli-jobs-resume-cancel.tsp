// C7 — CLI `jobs resume` and `jobs cancel` (Presentation <-> REST over HTTP).
// The CLI is an HTTP client of REST (C5): cli/jobs_cmd.py imports no other cli/ module except cli/_helpers (ADR 20 rule 3) and nothing from services/ or server/ (rule 4). `jobs resume` sends POST /jobs/{id}/resume, `jobs cancel` sends DELETE /jobs/{id}; both accept 200 and 202 as success (S5's one-status constant is not enough). No confirmation prompt, no --yes. Options are kebab-case; both keep --api-url and --api-key.
namespace CliJobsResumeCancelContract;

model JobsResumeOptions {
  // Positional. The full 36-character id.
  job_id: string;
  // Poll GET /jobs/{id} until a terminal status, with the `jobs show --wait` loop (_poll_job_to_end); default off.
  wait: boolean;
  // Seconds, only with --wait; default 600, minimum 1.
  timeout: int32;
  // The REST body of the job re-serialised with indent 2 and sorted keys; with --wait the progress lines go to stderr and stdout holds only the final body.
  json: boolean;
  api_url: string;
  api_key?: string;
}

model JobsCancelOptions {
  job_id: string;
  wait: boolean;
  timeout: int32;
  json: boolean;
  api_url: string;
  api_key?: string;
}

// Exit codes. 1 is the repo's "unsuccessful" code for jobs commands; Click usage errors exit 2.
enum ExitCode {
  ok: 0,
  failure: 1,
  usage: 2,
}

// jobs resume without --wait: success (202) prints the job (text detail, or the body with --json) and exits 0 whatever the body says (the job is QUEUED). Errors: 404 "Job <id> not found." on stderr, exit 1; 409, 422 (import only) and 500 print the server's `detail` (via _error_message), exit 1; stopped server, missing key and 401 as the sibling commands, exit 1; an unexpected body (not JSON, not an object, no text status) is one stderr message, exit 1.
// jobs resume --wait: after the 202, polls to a terminal status; prints the final job (text detail or the body); exit 0 for DONE, exit 1 for FAILED, FAILED_EXPIRED and CANCELLED (as `jobs show`); a timeout prints "Timed out after <N>s. Job <id> continues on server." on stderr and Ctrl-C prints "Polling stopped — job continues on server" through the helper's echo (stdout in text mode, stderr with --json); both exit 0.
// jobs cancel without --wait: 200 or 202 prints the job and exits 0. A 200 whose status is DONE, FAILED or FAILED_EXPIRED prints the line "Job <id> already <STATUS>." and then the job detail (text mode); a 200 or 202 with status CANCELLED or CANCELLING prints the job detail alone; the exit code is 0 in every case, including a finished job. Errors as for resume (409: a sync job, a description job, a running or cancelling migration, or an unfinished community rebuild or metadata reindex cannot be cancelled; the CLI prints the server text and exits 1).
// jobs cancel --wait: after a 202 (or a 200 CANCELLED that needs no wait) polls to a terminal status; every terminal status it reaches exits 0 (CANCELLED: the cancel landed; DONE, FAILED, FAILED_EXPIRED: the job ended first, as the idempotent 200); a timeout or Ctrl-C exits 0 after the same two messages as jobs resume --wait. jobs cancel cannot reuse _exit_for_failure_status, which counts CANCELLED as a failure.
// Every server-derived string printed is run through _clean (control characters stripped).
model ExitRules {
  rules: string[];
}
