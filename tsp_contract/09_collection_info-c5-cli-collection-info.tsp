// C5 — `archon-search collection info <name>` (Presentation <-> REST). An HTTP client of C3
// (08_list_collections-c5-rest-collections.tsp): it derives nothing.
import "./09_collection_info-c1-collection-detail.tsp";

namespace CollectionInfoCliContract;

model Invocation {
  // Sent as ONE encoded URL path segment. Refused before any request with exit 1: an empty name
  // (`Error: the collection name cannot be empty.`), and a name holding '/' (`Collection '<name>' not found.`, cleaned:
  // uvicorn decodes %2F before routing, so encoding cannot keep it one segment).
  collection_name: string;

  // Print the REST body as JSON (indent 2, sorted keys) as the only stdout.
  json?: boolean;

  api_url?: string;
  api_key?: string;
}

// Text mode prints one `key: value` line per shown field, server text cleaned of control characters.
model TextRows {
  // The fields printed today, plus these six. An empty path or last_described is left out like other empty optional
  // fields, and so is the row of any of the six that a pre-S8 server does not send (never printed as None).
  path?: string;

  status?: string;
  searchable?: boolean;
  last_described?: string;
  acl_protected_count?: int32;
  acl_open_count?: int32;
}

model Success {
  exit_code: 0;
  stdout: TextRows | CollectionDetailContract.CollectionDetail;
}

// Not found, connect failure, any other non-200 and a body that is not a JSON object: one stderr message, empty stdout.
// The not-found line cleans the name; other server errors print as `Error: <detail>`, cleaned.
model Failure {
  exit_code: 1;
  stderr: string;
}

interface CollectionCli {
  info(invocation: Invocation): Success | Failure;
}
