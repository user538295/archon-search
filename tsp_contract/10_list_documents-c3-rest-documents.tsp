import "@typespec/http";
import "./10_list_documents-c1-document-page.tsp";

using Http;

// Regenerate the .openapi.yaml beside this file with TypeSpec 1.17.0. @typespec/http resolves only from a folder with its node_modules (Documentation/Backlog/interface-parity/api-contracts/): copy this file and the c1 file it imports into a temporary folder that links that node_modules, run `tsp compile 10_list_documents-c3-rest-documents.tsp --emit @typespec/openapi3` there, and copy the yaml back.

// C3 — REST GET /collections/{name}/documents (client <-> server). The CLI's seam.
// Deltas of this slice (all recorded in BREAKING.md): order is (source_path, doc_id) instead of doc_id; next_cursor is an
// opaque token and an unrecognised one is 422; a configured folder never synced is 200 with an empty page instead of 404;
// an invalid or over-long name is 404 instead of 500; unreadable data is 503; the declared 422 schema, ErrorDetail only
// today, becomes HTTPValidationError | ErrorDetail (hand-written entry, as jobs_422_response). Both
// openapi_snapshot.json files change.
@service(#{ title: "Archon Search REST document listing (S10)" })
namespace ListDocumentsRestApi;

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

// The framework's request-validation body (list-shaped detail), used for a limit outside 1 to 200.
model HTTPValidationError {
  detail?: ValidationError[];
}

model DocumentsPageOk {
  @statusCode _: 200;
  @body body: DocumentPageContract.DocumentPage;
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

// Two body shapes: the framework list (limit) and the string detail of the service's marker text.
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

@route("/collections/{name}/documents")
interface Documents {
  @get list(
    @path name: string,
    @query @minValue(1) @maxValue(200) limit?: integer = 50,
    @query cursor?: string,
  ): DocumentsPageOk | Unauthorized | CollectionNotFound | Unprocessable | MetadataStoreUnavailable;
}
