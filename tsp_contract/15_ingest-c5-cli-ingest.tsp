// C5 — CLI `archon-search ingest` (Presentation <-> REST C3). Sends X-Ingested-By: cli. Uses the shared helpers of cli/_helpers.py (_send_or_exit, _error_message, _object_body_or_exit, _given), so a refusal prints the server's own text.
namespace IngestCliContract;

model Options {
  // Exactly one of --path and --documents. --path is resolved on the caller's machine, as today, except that a final symlink to a file is kept (only its parents are resolved), so the server's symlink refusal applies.
  path?: string;

  // New: a local JSON file holding a list of {text, source_path}; sent as the request's documents.
  documents?: string;

  // Derived from --path when omitted; required with --documents.
  collection?: string;

  // New. --glob-pattern; sent as glob_pattern.
  glob_pattern?: string;

  // New. --ttl SECONDS; sent as chunk_ttl_seconds. The server checks the range (same text as REST, exit 1).
  ttl?: int32;

  // New. --scope TAG, repeatable; sent as chunk_scopes.
  scope?: string[];

  wait: boolean;
  api_url: string;
  api_key?: string;
}

// Exit 2, click usage error, no request sent: --path with --documents ("give either path or documents, not both"); --documents without --collection.
model UsageError {
  exit_code: 2;
  message: string;
}

// Exit 1, one "Error: ..." line, no request sent: neither --path nor --documents ("Error: give path or documents"); the documents file cannot be read, is not JSON or is not a list of objects. Also exit 1: the server refused (an empty list is sent, so the server's text is printed) or could not be reached; with --wait, the job ended FAILED or CANCELLED.
model Failure {
  exit_code: 1;
  message: string;
}

// Exit 0: the ticket lines without --wait; with --wait, "Ingest complete for '<collection>'." when the job is DONE and its result has no file_results. A wait stopped with Ctrl-C ends as today: the "job continues on server" line, exit 0, no completion line and never exit 3.
model Success {
  exit_code: 0;
}

// Exit 3 (--wait only; 2 already means a usage error, and FAILED in export and import): the job is DONE and result.file_results is not empty. A header naming the collection and the count, then one line per entry "<source_path>: <error>" (doc_id and code for an entry without them, from an older server), control characters removed, on stderr.
model NotEverythingAdded {
  exit_code: 3;
  not_added: string[];
}

interface IngestCommand {
  ingest(options: Options): Success | NotEverythingAdded | Failure | UsageError;
}
