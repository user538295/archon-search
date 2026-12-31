import "@typespec/http";
import "@typespec/openapi";
import "./12_expiring_chunks-c1-expiring-page.tsp";

using Http;
using OpenAPI;

// Regenerate the .openapi.yaml beside this file with TypeSpec 1.17.0. @typespec/http resolves only from a folder with its node_modules (Documentation/Backlog/interface-parity/api-contracts/): copy this file and the c1 file it imports into a temporary folder that links that node_modules, run `tsp compile 12_expiring_chunks-c3-rest-expiring.tsp --emit @typespec/openapi3` there, and copy the yaml back.

// C3 — REST GET /collections/{name}/expiring (client <-> server). The CLI's seam.
// Deltas of this slice (all recorded in BREAKING.md): one row per file instead of per chunk (ExpiringDocumentItem /
// ExpiringDocumentsResponse replace the ExpiringChunk* schemas; `page_count` goes, `total` and `within_hours` arrive);
// overdue files are included; within_hours is optional, and without it the cursor's window applies, else 24; chunks
// hidden by document access rules are left out; no 10,000-chunk ceiling; the row date is `earliest_expires_at`, not
// `expires_at`; order is (earliest_expires_at, doc_id); next_cursor is a new opaque token that carries the window;
// anything else, an old cursor included, is 422, as is a within_hours that differs from the token's; a configured folder
// never synced is 200 with an empty page instead of 404; an invalid or over-long name is 404; unreadable data is 503;
// the declared 422 schema becomes HTTPValidationError | ErrorDetail; operationId
// get_expiring_chunks_collections__name__expiring_get becomes list_expiring_documents_collections__name__expiring_get and
// summary "Get Expiring Chunks" becomes "List Expiring Documents". Both openapi_snapshot.json files change.
@service(#{ title: "Archon Search REST expiring files (S12)" })
namespace ExpiringDocumentsRestApi;

model ErrorDetail {
  detail: string;
  code?: string | null;
}

// Component names are FastAPI's own, as the snapshots publish them.
model ValidationError {
  loc: (string | integer)[];
  msg: string;
  type: string;
  input?: unknown;
  ctx?: {};
}

// The framework's request-validation body (list-shaped detail), used for within_hours or limit out of bounds.
model HTTPValidationError {
  detail?: ValidationError[];
}

model ExpiringPageOk {
  @statusCode _: 200;
  @body body: ExpiringPageContract.ExpiringPage;
}

// Answered by the API-key middleware before the handler runs; unchanged.
@error
model Unauthorized {
  @statusCode _: 401;
  @body body: ErrorDetail;
}

// detail: "Collection '<name>' not found" (unknown, another namespace's, or an invalid name).
@error
model CollectionNotFound {
  @statusCode _: 404;
  @body body: ErrorDetail;
}

// Two body shapes: the framework list (within_hours, limit bounds) and the string detail of the service's marker and
// window-mismatch texts.
@error
model Unprocessable {
  @statusCode _: 422;
  @body body: HTTPValidationError | ErrorDetail;
}

// {"detail": "service unavailable: metadata store could not be reached", "code": "metadata_store_error"}
@error
model MetadataStoreUnavailable {
  @statusCode _: 503;
  @body body: ErrorDetail;
}

@route("/collections/{name}/expiring")
interface Expiring {
  @get
  @summary("List Expiring Documents")
  @operationId("list_expiring_documents_collections__name__expiring_get")
  list(
    @path name: string,
    // The FastAPI Query carries the same description.
    @doc("absent: the cursor's window, else 24")
    @query @minValue(1) @maxValue(8760) within_hours?: integer,
    @query @minValue(1) @maxValue(200) limit?: integer = 50,
    @query cursor?: string,
  ): ExpiringPageOk | Unauthorized | CollectionNotFound | Unprocessable | MetadataStoreUnavailable;
}
