import "@typespec/http";
import "@typespec/openapi";
import "./06_job_resume_and_cancel-c8-shared-job-render.tsp";

using Http;
using OpenAPI;

// Regenerate the .openapi.yaml beside this file with TypeSpec 1.17.0. @typespec/http resolves only from a folder with its node_modules (Documentation/Backlog/interface-parity/api-contracts/): copy this file and 06 c8 into a temporary folder that links that node_modules, run `tsp compile 16_reindex-c4-rest-reindex.tsp --emit @typespec/openapi3` there, and copy the yaml back.

// C4 — REST reindex and reindex-metadata (client <-> server): the CLI's seam. Thin adapters over C1. No route, request field or success status is added. Deltas (all recorded in BREAKING.md): reindex answers 422 for "never indexed" (was 404) and for "no source folder and no pending model" (was 202 and a DONE job); 409 also while a cancelled reindex is still writing; 503 store_busy (today's busy text and Retry-After) for a model change while another write runs and for any reindex while a writing metadata refresh runs; 404 only for a name the caller cannot see; a cancel during the model switch ends the job DONE; the job carries result {unit, succeeded, failed} (C2) and is FAILED for a missing folder or any failed file; a model change rebuilds from saved text. reindex-metadata: a writing refresh answers 503 store_busy during a model change. While a model change runs, POST /ingest and DELETE of a document on that collection answer 503 store_busy, and an in-place POST migrate of any collection does too (a rewrite migrate keeps its 409); a collection whose switch could not be put back answers 503 store_busy to reads and writes.
@service(#{ title: "Archon Search REST reindex (S17, S18)" })
namespace ReindexRestApi;

model ErrorDetail {
  detail: string;
  code?: string | null;
}

model ReindexMetadataRequest {
  dry_run?: boolean = false;
  normalize_timestamps?: boolean = true;
}

model Accepted {
  @statusCode _: 202;
  @body body: SharedJobRenderContract.JobResponse;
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

// The framework's answer to a bad body, unchanged.
@error
model InvalidBody {
  @statusCode _: 422;
  @body body: HTTPValidationError;
}

@error
model Unauthorized {
  @statusCode _: 401;
  @body body: ErrorDetail;
}

// detail: "Collection '<name>' not found"
@error
model CollectionNotFound {
  @statusCode _: 404;
  @body body: ErrorDetail;
}

// detail: "reindex already in progress" or "metadata reindex already in progress for this collection"
@error
model AlreadyRunning {
  @statusCode _: 409;
  @body body: ErrorDetail;
}

// detail: one of the two "nothing to reindex: ..." texts of C1.
@error
model NothingToDo {
  @statusCode _: 422;
  @body body: ErrorDetail;
}

// detail "internal error".
@error
model Failed {
  @statusCode _: 500;
  @body body: ErrorDetail;
}

// detail "service not ready", or code store_busy with Retry-After.
@error
model Unavailable {
  @statusCode _: 503;
  @header("Retry-After") retryAfter?: integer;
  @body body: ErrorDetail;
}

@route("/collections/{name}")
interface Reindex {
  @post
  @route("/reindex")
  @operationId("reindex_collection_collections__name__reindex_post")
  reindex(
    @path name: string,
  ): Accepted | Unauthorized | CollectionNotFound | AlreadyRunning | NothingToDo | Failed | Unavailable;

  @post
  @route("/reindex-metadata")
  @operationId("reindex_metadata_collections__name__reindex_metadata_post")
  reindexMetadata(
    @path name: string,
    @body body: ReindexMetadataRequest,
  ): Accepted | Unauthorized | CollectionNotFound | AlreadyRunning | InvalidBody | Failed | Unavailable;
}
