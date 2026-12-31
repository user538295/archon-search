// C5 — `archon-search collection update <name>` (Presentation <-> REST), new. An HTTP client of C2: one request per run.
import "./09_collection_info-c1-collection-detail.tsp";

namespace CollectionUpdateCliContract;

model Invocation {
  // Sent as ONE encoded URL path segment (`_collection_segment`, as `collection info`).
  name: string;

  // --model. Sent as `embedding_model` only when given.
  `model`?: string;

  // --default-ttl. Click IntRange 1 to 2147483647. Sent as `default_ttl_seconds` only when given.
  default_ttl?: int32;

  // --no-default-ttl. Sends `default_ttl_seconds: null`.
  no_default_ttl?: boolean;

  // Print the REST body as JSON (indent 2, sorted keys) as the only stdout.
  json?: boolean;

  api_url?: string;
  api_key?: string;
}

// Exit 2, no request: none of --model, --default-ttl, --no-default-ttl; both --default-ttl and --no-default-ttl; a TTL
// outside the range.
model UsageError {
  exit_code: 2;
  stderr: string;
}

// Text mode: the field lines of `collection info` (one renderer), then, only when --model was given and the body's
// `pending_embedding_model` is set:
// `Run 'archon-search collection reindex <name>' to apply the new model.` (name cleaned and shell-quoted)
model Success {
  exit_code: 0;
  stdout: string | CollectionDetailContract.CollectionDetail;
}

// 404 prints `Collection '<name>' not found.`; a connect failure and any other non-200 print one cleaned line with the
// server's text (and Retry-After). Nothing on stdout, no traceback. The request waits out the server's lock timeout.
model Failure {
  exit_code: 1;
  stderr: string;
}

interface CollectionCli {
  update(invocation: Invocation): Success | UsageError | Failure;
}
