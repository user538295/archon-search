import "@typespec/http";
import "@typespec/openapi";
import "./09_collection_info-c1-collection-detail.tsp";

using Http;
using OpenAPI;

// Regenerate the .openapi.yaml beside this file with TypeSpec 1.17.0. @typespec/http resolves only from a folder with its node_modules (Documentation/Backlog/interface-parity/api-contracts/): copy this file and the files it imports (09 c1, 08 c2, 08 c3) into a temporary folder that links that node_modules, run `tsp compile 13_patch_collection-c2-rest-patch-collection.tsp --emit @typespec/openapi3` there, and copy the yaml back.

// C2 — REST PATCH /collections/{name} (client <-> server). The CLI's seam. A thin adapter over C1.
// Request and success shapes, the 404 and 409 texts and the lock-timeout 503 body do not change: for STORE_BUSY the route
// sends STORE_BUSY_DETAIL itself, not the service's detail. Deltas (all recorded in BREAKING.md): 422 for a JSON boolean
// expiry (today `true` is saved as 1; `false` is already refused); 404 only for a name the caller cannot see; 422 for another vector size and for a model change without a
// source folder; 409 only when the request would change the model state; 503 store_busy also for a switch at once during a
// write; 503 metadata_store_error instead of 500 when the metadata cannot be read.
@service(#{ title: "Archon Search REST collection update (S13)" })
namespace CollectionUpdateRestApi;

model ErrorDetail {
  detail: string;
  code?: string | null;
}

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

// A key that is absent is kept. `embedding_model: null` is absent. `default_ttl_seconds: null` removes the default.
// A body with neither is accepted and changes nothing.
model PatchCollectionBody {
  // Empty is refused. Both limits are checked by the body's validators, so the published schema does not change.
  embedding_model?: string | null;

  // 1 to 2147483647; a boolean is refused.
  default_ttl_seconds?: integer | null;
}

model Updated {
  @statusCode _: 200;
  @body body: CollectionDetailContract.CollectionDetail;
}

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

// detail: "reindex in progress; wait for job to complete before changing embedding model"
@error
model ReindexInProgress {
  @statusCode _: 409;
  @body body: ErrorDetail;
}

// The framework list for body validation (empty model, expiry out of range); the string detail of C1's ValidationFailure.
@error
model Unprocessable {
  @statusCode _: 422;
  @body body: HTTPValidationError | ErrorDetail;
}

// code "store_busy" (with Retry-After; detail "collection is busy with another write; retry after Retry-After seconds")
// or code "metadata_store_error".
@error
model Unavailable {
  @statusCode _: 503;
  @header("Retry-After") retryAfter?: integer;
  @body body: ErrorDetail;
}

@route("/collections/{name}")
interface Collections {
  @patch(#{ implicitOptionality: false })
  @summary("Patch Collection")
  @operationId("patch_collection_collections__name__patch")
  update(
    @path name: string,
    @body body: PatchCollectionBody,
  ): Updated | Unauthorized | CollectionNotFound | ReindexInProgress | Unprocessable | Unavailable;
}
