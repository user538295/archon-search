import "@typespec/http";
import "./08_list_collections-c2-collection-entry.tsp";

using Http;

// Regenerate the .openapi.yaml beside this file with TypeSpec 1.17.0. @typespec/http resolves only from a folder with its node_modules (Documentation/Backlog/interface-parity/api-contracts/): copy this file and the c2 and c3 files it imports into a temporary folder that links that node_modules, run `tsp compile 08_list_collections-c5-rest-collections.tsp --emit @typespec/openapi3` there, and copy the yaml back.

// C5 — REST GET /collections/, GET /collections/{name} and POST /collections/ (client <-> server). The CLI's seam.
// POST lists only what this slice touches: its body, job answer and admin-only rule are unchanged.
// Part of both OpenAPI snapshots (tests/contract/openapi_snapshot.json, tests/server/openapi_snapshot.json) and of
// the root openapi.json. PATCH and the PUT/DELETE description routes answer the same CollectionDetail.
@service(#{ title: "Archon Search REST collection listing (S8)" })
namespace ListCollectionsRestApi;

model CollectionDetail extends CollectionEntryContract.CollectionEntry {
  reindex_job_id: string | null;
  centroid_present: boolean;

  // Both 0 for a collection that is not stored.
  acl_protected_count: int32;

  acl_open_count: int32;
  default_ttl_seconds: int32 | null;
  schema_version: int32;
}

@error
model Unauthorized {
  @statusCode status: 401;
  detail: string;
}

@error
model CollectionNotFound {
  @statusCode status: 404;
  detail: string;
}

// New on the list and the detail: today a metadata read failure is an unhandled 500.
@error
model MetadataStoreUnavailable {
  @statusCode status: 503;
  detail: "service unavailable: metadata store could not be reached";
  code: "metadata_store_error";
}

model AddCollectionRequest {
  path: string;
  embedding_model?: string | null;
}

model AddCollectionAccepted {
  @statusCode status: 202;
  job_id: string;

  // The name the added folder gets and keeps (C4), not always its folder name.
  collection: string;
}

@error
model CollectionConflict {
  @statusCode status: 409;
  detail:
    | "collection already registered"
    | "collection name already registered"
    | "the folder's collection name is not valid or is longer than 64 characters";
}

@route("/collections/")
interface Collections {
  @doc("Names the folder by C4; no other folder changes its name. 409: the path is registered; the derived name is stored; or it is not valid or over 64 characters. All refused before the config file is written. Other error answers are unchanged and not listed.")
  @post
  add(@body body: AddCollectionRequest): AddCollectionAccepted | Unauthorized | CollectionConflict;
  @doc("Every stored collection of the caller's namespace plus, for the default namespace, every configured folder no namespace has stored; sorted by name. No paging, no filters.")
  @get
  list(): CollectionEntryContract.CollectionEntry[] | Unauthorized | MetadataStoreUnavailable;
}

@route("/collections/{name}")
interface Collection {
  @doc("Same field values as the list entry of this name; a configured, unstored collection has searchable false, counts 0 and null timestamps. A name that is invalid or over 64 characters counts as not stored (404 unless configured).")
  @get
  read(@path name: string): CollectionDetail | Unauthorized | CollectionNotFound | MetadataStoreUnavailable;
}
