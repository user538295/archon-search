// C5 — `archon-search document delete <collection> <doc_id>` (Presentation <-> REST). An HTTP client of C3: one DELETE
// per run, no confirmation prompt, no namespace option.

namespace DocumentDeleteCliContract;

model Invocation {
  // Each is sent as ONE encoded URL path segment (dots encoded too), so no value can reach another route. Refused before
  // any request with exit 1, in the words the server uses: an empty collection
  // (`Error: the collection name cannot be empty.`), a collection holding '/' (`Error: Collection '<name>' not found`,
  // cleaned), and a doc_id that is empty or holds '/' (`Error: Document not found`, whatever the collection).
  collection: string;

  doc_id: string;

  // Print the REST body as JSON (indent 2, sorted keys) as the only stdout.
  json?: boolean;

  api_url?: string;
  api_key?: string;
}

// The request uses the lock-waiting timeout of the other lock-waiting CLI calls, not httpx's 5 s default. A delete that
// outlasts it is reported as a transport failure although the server may finish it; a repeat then answers
// `Document not found`.

// Text mode. Every echoed value is cleaned of control characters.
model TextOutput {
  // `Deleted document <doc_id> from collection '<collection>' (chunks removed: <deleted>).`
  result_line: string;

  // Always the second line.
  return_note: "The file on disk is kept: a later sync or reindex can add the document again if it is still there.";
}

// The REST body (C3).
model DocumentDeleteResponse {
  deleted: integer;
}

model Success {
  exit_code: 0;
  stdout: TextOutput | DocumentDeleteResponse;
}

// One cleaned line on stderr, nothing on stdout, no traceback:
// non-200 -> `Error: <server detail>` (with the retry hint of a 503), so both 404 texts come from the server;
// a transport failure, a rejected key, or a 200 body whose `deleted` is not an integer -> the existing helper lines.
// A missing argument or unknown option is Click's usage error, exit 2.
model Failure {
  exit_code: 1;
  stderr: string;
}

interface DocumentCli {
  delete(invocation: Invocation): Success | Failure;
}
