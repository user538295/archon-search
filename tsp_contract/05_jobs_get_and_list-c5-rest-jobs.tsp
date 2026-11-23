import "@typespec/http";

using Http;

// Regenerate the .openapi.yaml beside this file with TypeSpec 1.17.0. TypeSpec resolves @typespec/http from the .tsp file's own folder, so copy this file into Documentation/Backlog/interface-parity/api-contracts/ (its package.json and node_modules hold @typespec/compiler, @typespec/http, @typespec/openapi3; tsp_contract/ has none of its own), run there: tsp compile 05_jobs_get_and_list-c5-rest-jobs.tsp --emit @typespec/openapi3 --option "@typespec/openapi3.emitter-output-dir=<tmp>" --option "@typespec/openapi3.file-type=yaml" --option "@typespec/openapi3.output-file=05_jobs_get_and_list-c5-rest-jobs.openapi.yaml", copy <tmp>/05_jobs_get_and_list-c5-rest-jobs.openapi.yaml back beside this file and delete the copy.
// C5 — REST GET /jobs and GET /jobs/{job_id} (client <-> server). The seam the CLI uses.
// Both handlers become adapters over JobsService (C1). The wire shapes of the 200 answers (JobResponse, JobListResponse) do not change.
// Deltas of this slice (all recorded in BREAKING.md): GET /jobs answers 422 {"detail": "<text>"} for an unknown status, kind or source and for a cursor that matches no job (it used to answer an empty list, or restart at page 1); kind accepts community_rebuild and metadata_reindex; GET /jobs declares the new 422 body in OpenAPI, so both openapi_snapshot.json files change. GET /jobs/{job_id} is unchanged on the wire (404 {"detail": "Job not found"} for an unknown id and another namespace's job alike).
// The framework's own 422 for a limit outside 1 to 200 stays (the Query bounds stay on the handler); the service checks the range too, for MCP.
// Authentication: like the sibling contracts (01_search-c5 and the S2-S4 c5 files declare no 401), this rendering omits the auth response. The real handlers do declare `401: ErrorDetail` (routes_jobs.py) and the OpenAPI snapshots list it (/jobs: 200, 401, 422; /jobs/{job_id}: 200, 401, 404 and the framework's default 422), answered by the API-key middleware before a handler runs, and the 401 stays unchanged by this slice.
@service(#{ title: "Archon Search REST jobs read (S5)" })
namespace JobsRestApi;

// Free-form text for a rejected-filter 422 and the 404 detail; the allowed-values texts are fixed in C2.
model ErrorDetail {
  detail: string;
  code?: string | null;
}

// Component names are FastAPI's own (ValidationError, HTTPValidationError), as the snapshots publish them.
model ValidationError {
  loc: (string | integer)[];
  msg: string;
  type: string;
}

// The framework's request-validation body (list-shaped detail), used for a limit outside 1 to 200.
model HTTPValidationError {
  detail?: ValidationError[];
}

model JobResponse {
  job_id: string;
  // PENDING, QUEUED, RUNNING, DONE, FAILED, FAILED_EXPIRED, CANCELLED or CANCELLING.
  status: string;
  created_at: string;
  updated_at: string;
  result?: string | Record<unknown> | null;
  error?: string | null;
  `namespace`: string;
  progress?: Record<unknown> | null;
  // user, backup or maintenance.
  source?: string = "user";
  source_path?: string = "";
  collection?: string = "";
  retry_count?: integer = 0;
  output_path?: string | null;
  archive_path?: string | null;
  // The per-class kind enum value: set for migration, sync and metadata_reindex jobs only. NOT the job_type the `kind` filter matches.
  kind?: string | null;
  migrations_applied?: string[] | null;
  backup_confirmed?: boolean | null;
  // What the `kind` filter matches: ingest, reindex, delete, export, import, migration, community_rebuild, sync, metadata_reindex or description.
  job_type?: string = "ingest";
}

model JobListResponse {
  items: JobResponse[];
  // The job_id of the last item of this page when more remain, else null.
  next_cursor: string | null;
  total: integer;
}

model JobsPage {
  @statusCode _: 200;
  @body body: JobListResponse;
}

model JobOk {
  @statusCode _: 200;
  @body body: JobResponse;
}

@error
model JobNotFound {
  @statusCode _: 404;
  @body body: ErrorDetail;
}

// Two body shapes: the framework list (limit outside 1 to 200) and the string detail the service's validation texts use (unknown status, kind, source or cursor).
@error
model Unprocessable {
  @statusCode _: 422;
  @body body: HTTPValidationError | ErrorDetail;
}

@route("/jobs")
interface Jobs {
  // status, kind and source repeat (?status=DONE&status=FAILED); matching is case-insensitive. Newest first; total counts before paging.
  @get list(
    @query(#{ explode: true }) status?: string[],
    @query(#{ explode: true }) kind?: string[],
    @query(#{ explode: true }) source?: string[],
    @query @minValue(1) @maxValue(200) limit?: integer = 50,
    @query cursor?: string,
  ): JobsPage | Unprocessable;

  @route("/{job_id}") @get get(@path job_id: string): JobOk | JobNotFound;
}
