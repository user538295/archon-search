// C1 — CollectionsService.list (Interface Adapters <-> Use Cases). Internal logical seam, built as
// archon_search/services/collections_service.py. REST and MCP call it; the CLI reaches it through REST.
import "./08_list_collections-c2-collection-entry.tsp";

namespace CollectionsServiceContract;

// The caller identity the other services take (services/authz.py). Only `namespace` matters: listing is not admin-gated.
model AuthIdentity {
  `namespace`: string;
  admin: boolean;
}

// The service result carries the C2 field names; adapters render it into the C2 wire shape. One function in the same
// module builds it for the list and for REST `GET /collections/{name}`, which only adds its detail fields.
model CollectionRecord is CollectionEntryContract.CollectionEntry;

// The one membership rule, a pure function in the same module: the list and the visibility check of the REST detail
// and DELETE (routes_collections.py `_visible_meta_or_404`) both call it.
interface Membership {
  visible(
    caller_namespace: string,
    stored_in_caller_namespace: boolean,
    stored_in_any_namespace: boolean,
    configured: boolean,
  ): boolean;
}

model CollectionsListOutcome {
  // Membership: every collection stored (meta row) in the caller's namespace; plus, for the default namespace only,
  // every configured folder (C4 names) that no namespace has stored. Sorted by `name`, code-point order.
  items: CollectionRecord[];
}

// The only failure: the metadata read failed. Raised as ServiceError of the existing kind METADATA_STORE_ERROR.
// Never a partial list. REST `GET /collections/{name}` answers its metadata read failure the same way. Count and
// recorded-progress failures are not errors (C3).
model MetadataStoreError {
  kind: "metadata_store_error";
}

// Collaborators, injected by the factory in services/container.py (built per request on REST, lazily on MCP): the search store,
// the config (may be absent: no configured folders, empty global model), the indexing state store (may be absent:
// no recorded progress) and the description status overlay (may be absent).
interface CollectionsService {
  // The indexing state is read once per call. Store counts are taken only for stored collections.
  list(caller: AuthIdentity): CollectionsListOutcome | MetadataStoreError;
}
