// C2 — Collection detail use case (Interface Adapters <-> Use Cases), in
// archon_search/services/collections_service.py. The only place a detail is looked up and built; adapters only render
// it and map its outcomes. The service returns a transport-free record with the C1 fields.
import "./09_collection_info-c1-collection-detail.tsp";

namespace CollectionDetailServiceContract;

model AuthIdentity {
  `namespace`: string;
  admin: boolean;
}

// The stored metadata row of the caller's namespace (CollectionMeta), already authorised by the caller of detail_of.
model CollectionMetaRow {
  name: string;
  `namespace`: string;
}

// ServiceError(METADATA_STORE_ERROR), raised: the metadata could not be read.
model MetadataStoreError {
  code: "metadata_store_error";
  detail: "service unavailable: metadata store could not be reached";
}

interface CollectionsService {
  // Visibility is the list's rule (S8). null = the caller cannot see the name; each adapter keeps its own "not found"
  // text, so the REST wire does not change. A name that cannot be stored is never sent to the store.
  // Raises MetadataStoreError.
  detail(caller: AuthIdentity, name: string): CollectionDetailContract.CollectionDetail | null;

  // For an edit that already authorised the row (PATCH, PUT/DELETE description, the MCP editing tools). No second
  // visibility check. Never fails on a count, ACL or indexing-state read.
  // lifecycle_overlay false reports the stored description_status (the set and clear answers).
  // ACL race (detail too): when counting raised CollectionOwnershipError, both ACL counts are 0 and get_acl_stats is
  // not called. The shared count swallows that error with no signal today, so it must also report it to the builder.
  detail_of(
    name: string,
    row: CollectionMetaRow,
    lifecycle_overlay: boolean,
  ): CollectionDetailContract.CollectionDetail;
}
