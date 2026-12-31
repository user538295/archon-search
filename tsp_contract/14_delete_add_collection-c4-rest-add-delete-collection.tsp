import "@typespec/http";
import "@typespec/openapi";
import "./06_job_resume_and_cancel-c8-shared-job-render.tsp";

using Http;
using OpenAPI;

// Regenerate the .openapi.yaml beside this file with TypeSpec 1.17.0. @typespec/http resolves only from a folder with its node_modules (Documentation/Backlog/interface-parity/api-contracts/): copy this file and 06 c8 into a temporary folder that links that node_modules, run `tsp compile 14_delete_add_collection-c4-rest-add-delete-collection.tsp --emit @typespec/openapi3` there, and copy the yaml back.

// C4 — REST POST /collections/ and DELETE /collections/{name} (client <-> server). The CLI's seam. Thin adapters over C1.
// Request and success shapes do not change. Deltas (all recorded in BREAKING.md): DELETE answers 403 for a folder of the
// config's collection list to a non-admin key, 503 metadata_store_error (instead of 500) when the metadata cannot be
// read, and 500 collection_drop_failed also when graph data cannot be removed; POST answers a lock timeout with
// STORE_BUSY_DETAIL and code store_busy.
@service(#{ title: "Archon Search REST collection add and delete (S14, S15)" })
namespace CollectionAddDeleteRestApi;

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

model AddCollectionRequest {
  // Sent as typed; the server refuses a path that is not absolute after "~" expansion.
  path: string;

  embedding_model?: string | null;
}

model DeleteResponse {
  name: string;
  deleted: boolean;
}

model Accepted {
  @statusCode _: 202;
  @body body: SharedJobRenderContract.JobResponse;
}

model Deleted {
  @statusCode _: 200;
  @body body: DeleteResponse;
}

// The framework list for an invalid path parameter.
@error
model InvalidPathParameter {
  @statusCode _: 422;
  @body body: HTTPValidationError;
}

// The path is unsafe.
@error
model BadRequest {
  @statusCode _: 400;
  @body body: ErrorDetail;
}

@error
model Unauthorized {
  @statusCode _: 401;
  @body body: ErrorDetail;
}

// detail: "this operation requires an admin API key"
@error
model Forbidden {
  @statusCode _: 403;
  @body body: ErrorDetail;
}

// detail: "Collection '<name>' not found"
@error
model CollectionNotFound {
  @statusCode _: 404;
  @body body: ErrorDetail;
}

// POST: already registered, name taken, or name invalid. DELETE: pinned-only.
@error
model Conflict {
  @statusCode _: 409;
  @body body: ErrorDetail;
}

// The framework list for a bad body; the string detail of an unsupported model.
@error
model Unprocessable {
  @statusCode _: 422;
  @body body: HTTPValidationError | ErrorDetail;
}

// code config_persist_failed, collection_drop_failed (DELETE), or detail "internal error" (POST).
@error
model Failed {
  @statusCode _: 500;
  @body body: ErrorDetail;
}

// With Retry-After: code ingest_busy (POST) or store_busy (lock timeout on both; job or writer on DELETE).
// Without it: code metadata_store_error (DELETE).
@error
model Unavailable {
  @statusCode _: 503;
  @header("Retry-After") retryAfter?: integer;
  @body body: ErrorDetail;
}

@route("/collections")
interface Collections {
  // Admin key (route dependency kept, and the service checks too).
  @post
  @route("/")
  @summary("Add Collection")
  @operationId("add_collection_collections__post")
  add(
    @header("X-Ingested-By") ingestedBy?: string,
    @body body: AddCollectionRequest,
  ): Accepted | BadRequest | Unauthorized | Forbidden | Conflict | Unprocessable | Failed | Unavailable;

  // Any key; a folder of the config's collection list needs an admin key.
  @delete
  @route("/{name}")
  @summary("Remove Collection")
  @operationId("remove_collection_collections__name__delete")
  remove(
    @path name: string,
  ): Deleted | Unauthorized | Forbidden | CollectionNotFound | Conflict | InvalidPathParameter | Failed | Unavailable;
}
