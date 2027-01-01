import "@typespec/http";
import "@typespec/openapi";
import "./06_job_resume_and_cancel-c8-shared-job-render.tsp";

using Http;
using OpenAPI;

// Regenerate the .openapi.yaml beside this file with TypeSpec 1.17.0. @typespec/http resolves only from a folder with its node_modules (Documentation/Backlog/interface-parity/api-contracts/): copy this file and 06 c8 into a temporary folder that links that node_modules, run `tsp compile 15_ingest-c3-rest-ingest.tsp --emit @typespec/openapi3` there, and copy the yaml back.

// C3 — REST POST /ingest (client <-> server). The CLI's seam. Thin adapter over C1.submit. Deltas (all recorded in BREAKING.md): new optional glob_pattern; 422 with a string detail for both path and documents, neither, an empty list, a pattern with documents or with a file, and an invalid collection name (C1 has the rule); 400 for an unsafe pattern; X-Ingested-By: mcp is kept; a boolean chunk_ttl_seconds is refused (today it is read as 1 or 0); a boolean chunk_ttl_seconds is refused (today it is read as 1 or 0); job result file_results lists every item not added, with source_path and an error that does not repeat it.
@service(#{ title: "Archon Search REST ingest (S16)" })
namespace IngestRestApi;

model ErrorDetail {
  detail: string;
  code?: string | null;
}

model CodedError {
  code: string;
  message: string;
}

// 413: the shape POST /ingest answers today.
model CodedErrorDetail {
  detail: CodedError;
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

model IngestDocument {
  text: string;
  source_path: string;
}

model IngestRequest {
  collection: string;

  // Exactly one of path and documents.
  path?: string | null;

  documents?: IngestDocument[] | null;

  // New: narrows a folder path.
  glob_pattern?: string | null;

  // Overwritten from the X-Ingested-By header, as today.
  ingested_by?: string = "http";

  chunk_ttl_seconds?: int32 | null;
  chunk_scopes?: string[] | null;
}

// job.result of a DONE ingest job (JobResponse.result stays an untyped object).
model IngestJobResult {
  warnings: string[];
  file_results?: JobFileResult[];
}

model JobFileResult {
  doc_id: string;
  source_path: string;
  status: "error";
  code?: string | null;
  error: string;
}

model Accepted {
  @statusCode _: 202;
  @body body: SharedJobRenderContract.JobResponse;
}

// Unsafe path, document source_path or glob_pattern.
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

// Nested {code, message}: file_too_large. Flat {detail, code}: request_body_too_large, from the body-size middleware, which answers before authentication.
@error
model TooLarge {
  @statusCode _: 413;
  @body body: CodedErrorDetail | ErrorDetail;
}

// The framework list for a bad body, TTL or scopes (unchanged); the string detail of the new request rules.
@error
model Unprocessable {
  @statusCode _: 422;
  @body body: HTTPValidationError | ErrorDetail;
}

// detail "internal error": the job could not be created.
@error
model Failed {
  @statusCode _: 500;
  @body body: ErrorDetail;
}

// With Retry-After: code ingest_busy or store_busy.
@error
model Unavailable {
  @statusCode _: 503;
  @header("Retry-After") retryAfter?: integer;
  @body body: ErrorDetail;
}

@route("/ingest")
interface Ingest {
  @post
  @summary("Ingest")
  @operationId("ingest_ingest_post")
  ingest(
    @header("X-Ingested-By") ingestedBy?: string,
    @body body: IngestRequest,
  ): Accepted | BadRequest | Unauthorized | TooLarge | Unprocessable | Failed | Unavailable;
}
