import "@typespec/http";
import "@typespec/openapi";

using Http;
using OpenAPI;

// Regenerate the .openapi.yaml beside this file as the header of 13_patch_collection-c2-rest-patch-collection.tsp says (this file imports no other contract).

// C3 — REST pending migrations, migrate and reindex-metadata (client <-> server): the seam of the existing CLI commands
// `collection migrate` and `collection reindex-metadata`, which do not change. No route, field or status is added.
// Deltas (BREAKING.md):
// - 404 only for a name the caller cannot see (the list's rule), no longer for a name absent from the config file.
// - A visible collection without a record: pending is empty with schema_version 0 (as its detail reports), migrate
//   applies nothing (dry run: that same pending body), reindex-metadata answers a job that ends DONE with all counts 0.
//   None of them writes a record. reindex-metadata then saves its job and ends it DONE at once: no job pointer, no
//   duplicate guard, no store call (an orphan table stays untouched).
// - reindex-metadata without a search store answers 503 before any 404 (the visibility rule needs the store).
// The routes' other refusals (409, 422, 500, 503) are unchanged and not modelled here.
// - A collection without a chunk table: the reindex-metadata job ends DONE with all counts 0 instead of FAILED.
@service(#{ title: "Archon Search REST collection upkeep (S13)" })
namespace CollectionUpkeepRestApi;

model ErrorDetail {
  detail: string;
  code?: string | null;
}

model MigrationSpec {
  name: string;
  kind: string;
  description: string;
  introduced_at: integer;
}

model MigrationPendingResponse {
  collection: string;
  pending: MigrationSpec[];
  schema_version: integer;
}

model MigrateRequest {
  backup_confirmed?: boolean = false;
  dry_run?: boolean = false;
}

model MigrateInPlaceResponse {
  migrations_applied: string[];
}

model ReindexMetadataRequest {
  dry_run?: boolean = false;
  normalize_timestamps?: boolean = true;
}

// The existing job record; only the fields this slice states anything about. A finished metadata reindex has `result`
// {processed, updated, skipped, ts_normalized, warnings}.
model JobResponse {
  job_id: string;
  status: string;
  result?: {} | null;
}

model PendingOk {
  @statusCode _: 200;
  @body body: MigrationPendingResponse;
}

model MigrateOk {
  @statusCode _: 200;
  @body body: MigrateInPlaceResponse | MigrationPendingResponse;
}

model JobAccepted {
  @statusCode _: 202;
  @body body: JobResponse;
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

@route("/collections/{name}")
interface Upkeep {
  @get
  @route("/migrations/pending")
  @operationId("get_migrations_pending_collections__name__migrations_pending_get")
  pending(@path name: string): PendingOk | Unauthorized | CollectionNotFound;

  @post
  @route("/migrate")
  @operationId("migrate_collection_collections__name__migrate_post")
  migrate(
    @path name: string,
    @body body: MigrateRequest,
  ): MigrateOk | JobAccepted | Unauthorized | CollectionNotFound;

  @post
  @route("/reindex-metadata")
  @operationId("reindex_metadata_collections__name__reindex_metadata_post")
  reindexMetadata(
    @path name: string,
    @body body: ReindexMetadataRequest,
  ): JobAccepted | Unauthorized | CollectionNotFound;
}
