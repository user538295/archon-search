// C7 — CLI `jobs list` and `jobs show`, and the removed `jobs status` (Presentation <-> REST over HTTP).
// The CLI is an HTTP client of REST (C5): it imports nothing from services/ or server/ and builds the REST query itself. Options are kebab-case; every command keeps --api-url and --api-key.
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

// Table of `jobs list` (stdout): header ID, TYPE, COLLECTION, STATUS, STARTED, ELAPSED; the ID column is 36 wide and prints the full id; every server string printed goes through the shared cleaner. Empty list: "No jobs found.".
// Footer: "Showing N of T jobs." When next_cursor is not null a line "Next page: --cursor <next_cursor>" follows, replacing the old "use --limit to see more" text (a limit cannot go past 200).
// Errors: a non-200 answer prints the server's message through the shared error formatter and exits 1; a rejected filter or cursor shows the server's allowed-values or restart-the-listing text.
model JobsListOutput {
  header: string[];
  footer: string;
  nextPageLine?: string;
}

// `jobs show` text: the existing key/value detail block. Exit 1 for FAILED, FAILED_EXPIRED, CANCELLED and for an unknown id ("Job <id> not found."), else 0.
// --wait text path unchanged: the shared poll helper prints progress, ends on a terminal status, exits 1 for any non-DONE status after printing the error, and returns silently (exit 0) after a timeout or an interrupt.
// --wait with --json: the poll helper's progress lines go to stderr so stdout holds only the final body; the final job is printed in any terminal status and the exit code is 1 for FAILED, FAILED_EXPIRED and CANCELLED, as in text mode; after a timeout or interrupt nothing is printed to stdout and the exit code stays 0 (unchanged).
model JobsShowRules {
  rules: string[];
}

// Removed with no alias: the `jobs status` command and its four-line output. The hint helper _jobs_status_hint is renamed _jobs_show_hint and every hint, helper-built or literal, says `archon-search jobs show <id>`:
//   via the helper: cli/backup_cmd.py, cli/collection.py, cli/export_cmd.py; literal strings: cli/collection.py (three), cli/ingest.py, cli/sync.py; the jobs_cmd.py module docstring.
model RemovedStatusCommand {
  replacement: "archon-search jobs show <id>";
}
