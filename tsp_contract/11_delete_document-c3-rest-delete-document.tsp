import "@typespec/http";

using Http;

// Regenerate the .openapi.yaml beside this file with TypeSpec 1.17.0. @typespec/http resolves only from a folder with its node_modules (Documentation/Backlog/interface-parity/api-contracts/): copy this file into a temporary folder that links that node_modules, run `tsp compile 11_delete_document-c3-rest-delete-document.tsp --emit @typespec/openapi3` there, and copy the yaml back.

// C3 — REST DELETE /collections/{name}/documents/{doc_id} (client <-> server). The CLI's seam. New route; renders C1.
// Open to every key (no admin dependency); what an admin key may reach is decided by the service.
// The route declares 401, 404 and 503 in `responses=`; as for explain, the regenerated snapshots carry neither the
// Retry-After header nor the 500.
@service(#{ title: "Archon Search REST document delete (S11)" })
namespace DeleteDocumentRestApi;

model DocumentDeleteResponse {
  // Chunks removed, never 0: a delete that removes nothing is a 404.
  deleted: integer;
}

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

model HTTPValidationError {
  detail?: ValidationError[];
}

model DocumentDeleted {
  @statusCode _: 200;
  @body body: DocumentDeleteResponse;
}

// Answered by the API-key middleware before the handler runs: no body, only the header (the route's `responses=` entry
// and the snapshots still name ErrorDetail, as for the other routes).
@error
model Unauthorized {
  @statusCode _: 401;
  @header("WWW-Authenticate") wwwAuthenticate: "Bearer";
}

// detail: "Collection '<name>' not found" or "Document not found"; no `code`. A `doc_id` holding an encoded '/' matches
// no route and gets the framework's {"detail": "Not Found"}.
@error
model NotFound {
  @statusCode _: 404;
  @body body: ErrorDetail;
}

// FastAPI's default entry for path parameters; this route never answers it (every string is a valid path value).
@error
model Unprocessable {
  @statusCode _: 422;
  @body body: HTTPValidationError;
}

// Any unexpected failure: Starlette's plain-text body `Internal Server Error`, no JSON.
@error
model InternalServerError {
  @statusCode _: 500;
  @header("Content-Type") contentType: "text/plain";
  @body body: string;
}

// code "store_busy" (with a Retry-After header) or "metadata_store_error".
@error
model Unavailable {
  @statusCode _: 503;
  @header("Retry-After") retryAfter?: integer;
  @body body: ErrorDetail;
}

@route("/collections/{name}/documents/{doc_id}")
interface Documents {
  @delete deleteDocument(
    @path name: string,
    @path doc_id: string,
  ): DocumentDeleted | Unauthorized | NotFound | Unprocessable | InternalServerError | Unavailable;
}
