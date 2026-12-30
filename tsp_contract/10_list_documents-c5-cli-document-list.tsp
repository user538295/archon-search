// C5 — `archon-search document list <name>` (Presentation <-> REST). An HTTP client of C3: one request per run, it
// derives nothing and never reads the marker.
import "./10_list_documents-c1-document-page.tsp";

namespace DocumentListCliContract;

model Invocation {
  // Sent as ONE encoded URL path segment. Refused before any request with exit 1: an empty name
  // (`Error: the collection name cannot be empty.`), and a name holding '/' (`Collection '<name>' not found.`, cleaned).
  name: string;

  // Click IntRange: outside 1 to 200 is a usage error, exit 2, no request.
  limit?: int32 = 50;

  // Passed through; a non-UTF-8 byte of argv is sent as `?` (as for the name), so the server answers 422.
  cursor?: string;

  // Print the REST body as JSON (indent 2, sorted keys) as the only stdout; JSON escaping leaves no raw control character.
  json?: boolean;

  api_url?: string;
  api_key?: string;
}

// Text mode, as `jobs list`: a header, a dash rule, one row per document, then the footer lines. Every server string is
// cleaned of control characters. Columns are left-aligned and separated by two spaces.
model TextOutput {
  // f"{'ID':<64}  {'CHUNKS':<6}  {'INDEXED':<19}  PATH"
  header: string;

  // "-" repeated to the length of the header.
  rule: string;

  // f"{doc_id:<64}  {chunk_count:<6}  {indexed:<19}  {source_path}": the full doc_id; indexed is indexed_at[:19] with
  // "T" replaced by a space (as `jobs list` STARTED); the path is never cut. A document with scopes gets
  // "  scopes=" plus the scopes joined by "," appended (e.g. `  scopes=a,b`); without scopes nothing is appended.
  rows: string[];

  // `Showing N of T documents.`
  count_line: string;

  // `Next page: --cursor <next_cursor>`, only when next_cursor is not null.
  next_page_hint?: string;
}

// total 0 and no items.
model EmptyOutput {
  stdout: "No documents found.";
}

model Success {
  exit_code: 0;
  stdout: TextOutput | EmptyOutput | DocumentPageContract.DocumentPage;
}

// 404 prints `Collection '<name>' not found.`; a connect failure, any other non-200 and a body of the wrong shape print
// one cleaned line. Nothing on stdout, no traceback.
model Failure {
  exit_code: 1;
  stderr: string;
}

interface DocumentCli {
  list(invocation: Invocation): Success | Failure;
}
