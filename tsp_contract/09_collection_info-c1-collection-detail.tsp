// C1 — The one collection detail. REST `GET /collections/{name}` (and the PATCH and PUT/DELETE description answers),
// MCP `get_collection_meta` and the three MCP editing tools, and `collection info --json` carry exactly these fields
// with the same values. This is today's REST CollectionDetail in archon_search/server/schemas.py: REST does not change.
// The model has the same fields as CollectionDetail in 08 C5 (the REST seam, this slice's C3). Imported by C2, C4 and C5.
import "./08_list_collections-c2-collection-entry.tsp";

namespace CollectionDetailContract;

// The 15 list-entry fields (S8 C2) plus the six detail fields.
model CollectionDetail extends CollectionEntryContract.CollectionEntry {
  // null for a collection that is not stored.
  reindex_job_id: string | null;

  // false for a collection that is not stored.
  centroid_present: boolean;

  // Both 0 for a collection that is not stored and for a read that failed.
  acl_protected_count: int32;

  acl_open_count: int32;

  // null for a collection that is not stored.
  default_ttl_seconds: int32 | null;

  // 0 for a collection that is not stored.
  schema_version: int32;
}
