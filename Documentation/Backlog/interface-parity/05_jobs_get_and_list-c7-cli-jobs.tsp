// C7 — CLI `jobs list` and `jobs show`, and the removed `jobs status` (Presentation <-> REST over HTTP).
// The CLI is an HTTP client of REST (C5): the module imports no other cli/ module except cli/_helpers (ADR 20 rule 3) and nothing from services/ or server/ (rule 4), otherwise only constants, click, httpx and the standard library; it builds the REST query itself. Options are kebab-case; every command keeps --api-url and --api-key.
namespace CliJobsContract;

model JobsListOptions {
  // Repeatable; each is sent as a repeated REST query parameter. The CLI checks no value; the server's validation message is printed.
  status: string[];
  kind: string[];
  source: string[];
  // Click IntRange 1 to 200, default 50 (unchanged).
  limit: int32;
  // Sent only when given.
  cursor?: string;
  // Machine-readable output: the REST body re-serialised with indent 2 and sorted keys (the repo's --json format); exit codes as in text mode.
  json: boolean;
  api_url: string;
  api_key?: string;
}

model JobsShowOptions {
  // Positional. The full 36-character id; `jobs list` now prints ids that this accepts.
  job_id: string;
  wait: boolean;
  // Seconds, only with --wait; behaviour unchanged.
  timeout: int32;
  // The REST body of the job, in the same format as `jobs list --json`.
  json: boolean;
  api_url: string;
  api_key?: string;
}

// Table of `jobs list` (stdout): header ID, TYPE, COLLECTION, STATUS, STARTED, ELAPSED; the ID column is 36 wide and prints the full id; every server string printed goes through the shared cleaner. Text mode, empty list (total 0): "No jobs found." and nothing else. Text mode, an empty page with total above 0 (a cursor naming the last job, S42): the header and the rule, no rows, the footer "Showing 0 of T jobs.", no next-page line (next_cursor is null), never "No jobs found.". With --json an empty list prints the REST body (items [], next_cursor null, total 0) and no table text: --json wins over "No jobs found." (S5, S25).
// Both 422 body shapes print as one message through the shared _error_message: the framework's list-shaped detail (limit) and the string detail (filter or cursor).
// Footer: "Showing N of T jobs." When next_cursor is not null a line "Next page: --cursor <next_cursor>" follows, replacing the old "use --limit to see more" text (a limit cannot go past 200).
// Errors: a non-200 answer prints the server's message through the shared error formatter and exits 1; a rejected filter or cursor shows the server's allowed-values or restart-the-listing text.
model JobsListOutput {
  header: string[];
  footer: string;
  nextPageLine?: string;
}

// `jobs show` text: the existing key/value detail block. Exit 1 for FAILED, FAILED_EXPIRED, CANCELLED and for an unknown id ("Job <id> not found."), else 0.
// --wait text path unchanged (keeps _poll_job): the shared poll helper prints progress to stdout, ends on a terminal status, exits 1 for any non-DONE status after printing the error and before the body, and returns {} with exit 0 after a timeout (hint on stderr) or an interrupt ("Polling stopped — job continues on server" on stdout).
// --wait with --json: show_cmd calls _poll_job_to_end (not _poll_job) with the helper's one new opt-in parameter, a keyword-only `echo: Callable[[str], None] | None = None`, resolved inside each call (click.echo when None, so a later patch of click.echo is still seen; a default of click.echo would bind at definition). It covers exactly two output sites: the progress line (_helpers.py line 345) and the interrupt line (line 353). The timeout hint (lines 312-315) and every error line (connect failure, "Error polling job", a non-200 answer, a missing status) are hard-coded err=True and already go to stderr, so echo does not touch them. show_cmd passes `functools.partial(click.echo, err=True)`, so stdout holds only the final body or nothing. A callable, not a boolean flag: a bool would make the shared helper branch on an output mode and know about --json, while an injected sink keeps it mode-free and lets a test pass a recorder. _poll_job (the text wrapper) does not take it, and export_cmd.py keeps its own private _poll_job (out of scope). show_cmd prints the final job in any terminal status and applies its own exit logic: 1 for FAILED, FAILED_EXPIRED and CANCELLED, as in text mode; after a timeout or interrupt nothing is printed to stdout and the exit code stays 0 (unchanged, brief Out of Scope). The default (None, which resolves to click.echo) leaves every other caller (collection.py _settle) unchanged, pinned by a regression test on _settle; a test also asserts that `--wait --json` stdout holds only the final body.
// Accepted difference between the two --wait modes: on a FAILED, FAILED_EXPIRED or CANCELLED end, text mode (_poll_job) prints `Job <status>: <error>` on stderr, exits 1 and prints no body, while --json prints the final body on stdout and exits 1. The brief fixes the exit codes and forbids changing text-mode wait behaviour, so the text mode is not changed to print the body.
// Unexpected-body handling stops at the non-wait paths: they read the answer through _json_payload / _json_body and end with one stderr message and exit 1. The --wait paths (text and --json) keep _poll_job_to_end's own handling, which reads resp.json() (_helpers.py line 334) and calls job.get("status") unguarded (line 335) and job.get("progress") (line 339), so a 200 with a non-JSON or non-object body is not covered there; the helper's default is not changed.
// An unknown id on the --wait path prints the helper's shared text "Error polling job: server returned 404: <body, cleaned>" and exits 1, not "Job <id> not found." (accepted exception: the helper is shared).
// S36's no-echo rule covers status, kind, source and cursor only: "Job <id> not found." echoes the id the user typed, locally.
model JobsShowRules {
  rules: string[];
}

// Removed with no alias: the `jobs status` command and its four-line output. The hint helper _jobs_status_hint is renamed _jobs_show_hint, the backup_cmd.py constant _JOBS_STATUS_HINT is renamed _JOBS_SHOW_HINT, and every hint, helper-built or literal, says `archon-search jobs show <id>`:
//   via the helper: cli/backup_cmd.py (the constant), cli/collection.py (collection describe, line 525), cli/export_cmd.py (export and import timeouts); literal strings: cli/collection.py (collection list with an empty collection, collection add, collection reindex-metadata), cli/ingest.py, cli/sync.py; the jobs_cmd.py module docstring and status_cmd registration; the helper's own docstring and text in cli/_helpers.py. collection reindex prints no hint.
model RemovedStatusCommand {
  replacement: "archon-search jobs show <id>";
}
