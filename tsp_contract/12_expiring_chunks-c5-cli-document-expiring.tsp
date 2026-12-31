// C5 — `archon-search document expiring <collection>` (Presentation <-> REST), new. An HTTP client of C3: one request per
// run, it derives nothing and never reads the marker.
import "./12_expiring_chunks-c1-expiring-page.tsp";

namespace DocumentExpiringCliContract;

model Invocation {
  // Sent as ONE encoded URL path segment. Refused before any request with exit 1: an empty name
  // (`Error: the collection name cannot be empty.`), and a name holding '/' (`Collection '<name>' not found.`, cleaned).
  collection: string;

  // --within-hours. Click IntRange: outside 1 to 8760 is a usage error, exit 2, no request. No option default: sent only
  // when given, so the server applies the cursor's window, else 24.
  within_hours?: int32;

  // Click IntRange: outside 1 to 200 is a usage error, exit 2, no request.
  limit?: int32 = 50;

  // Passed through; a non-UTF-8 byte of argv is sent as `?` (as for `document list`), so the server answers 422.
  cursor?: string;

  // Print the REST body as JSON (indent 2, sorted keys) as the only stdout.
  json?: boolean;

  api_url?: string;
  api_key?: string;
}

// Text mode, as `document list`: a header, a dash rule, one row per file, then the footer lines. Every server string is
// cleaned of control characters. Columns are left-aligned and separated by two spaces. H is the body's `within_hours`.
model TextOutput {
  // f"{'ID':<64}  {'EXPIRES (UTC)':<19}  {'EXPIRING':<14}  {'STATUS':<7}  PATH"
  header: string;

  // "-" repeated to the length of the header.
  rule: string;

  // The full doc_id; earliest_expires_at[:19] with "T" replaced by a space; "<expiring_chunk_count> of <chunk_count>";
  // "overdue" or blank; the path, never cut.
  rows: string[];

  // `Showing N of T files overdue or expiring within <H>h.`
  count_line: string;

  // `Next page: --cursor <next_cursor>`, only when next_cursor is not null. The cursor carries the window, so the pasted
  // line walks the same list.
  next_page_hint?: string;
}

// total 0 and no items.
model EmptyOutput {
  // `No files are overdue or expiring within <H>h.`
  stdout: string;
}

model Success {
  exit_code: 0;
  stdout: TextOutput | EmptyOutput | ExpiringPageContract.ExpiringPage;
}

// 404 prints `Collection '<name>' not found.`; a connect failure, any other non-200 and a body of the wrong shape print
// one cleaned line. Nothing on stdout, no traceback.
model Failure {
  exit_code: 1;
  stderr: string;
}

interface DocumentCli {
  expiring(invocation: Invocation): Success | Failure;
}
