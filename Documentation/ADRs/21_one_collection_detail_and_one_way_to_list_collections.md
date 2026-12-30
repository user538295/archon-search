# 21. One Collection Detail for Every Interface, and One Way to List Collections

**Status**: Accepted
**Date**: 2026-12-30
**Deciders**: archon-search maintainers
**Supersedes**: partially supersedes the following statements of earlier ADRs, which are not edited (ADRs are never edited after acceptance); the index rows in `Architecture/990_documentation_index_and_contribution_guide.md` point here:

- [ADR 04 — Multi-Collection Router with Centroid Pre-Ranking](04_multi_collection_router_with_centroid_preranking.md), Decision item 1: the router fetches collection metadata with a JSON-RPC `tools/call` to `get_collections_meta` and caches it on success. The router now takes its metadata from its caller only. The ranking, the confidence gate and the tiers of ADR 04 stand.
- [ADR 07 — Description-Embedding Hybrid Routing](07_description_embedding_hybrid_routing.md), Decision item 4: `get_collections_meta` returns `description_embedding` on request and `get_collection_meta` returns it always. No interface returns the vector. Hybrid routing and the stored field stand.
- [ADR 19 — One Shared LLM Client](19_shared_llm_client_and_provider_based_collection_descriptions.md), the rule that the MCP collection schemas label `description` as document-derived data: the label now lives in the MCP tool descriptions.

## Context

REST described one collection with 21 fields and live counts, assembled inside a REST route. MCP `get_collection_meta` and the three MCP editing tools answered 10 fields with saved counts that drift and `embedding_model` for the model name, and `get_collection_meta` answered "not found" for a configured folder that was never synced. A second MCP tool, `get_collections_meta`, repeated the collection list in the old shape, and its only in-tree caller was a router fallback that no production path reached and that could not authenticate. Roadmap slice S9 of the interface-parity work (`Documentation/Backlog/interface-parity/09_collection_info-team-plan.md`) converges the detail.

## Decision

1. **One detail use case.** `CollectionsService.detail(caller, name)` resolves the configured folder, applies the list's visibility rule (`lookup_visible`) and returns a transport-free `CollectionDetailRecord`, or `None` when the caller cannot see the name; a metadata read failure is `ServiceError(METADATA_STORE_ERROR)`. `detail_of(name, row, lifecycle_overlay=...)` builds the same record for an edit path that already authorised the row. Counts, ACL counts and the indexing state are best-effort.
2. **REST is the reference and does not change on the wire.** `render_collection_detail` (`server/schemas.py`) renders the record into the unchanged `CollectionDetail` model. REST `GET`, `PATCH` and the description routes, and MCP `get_collection_meta`, `update_collection`, `set_collection_description` and `clear_collection_description`, answer that model. The CLI stays an HTTP client of REST.
3. **"Not visible" is a result, not an error.** `ServiceErrorKind.NOT_FOUND` has a fixed text, while REST and MCP answer `Collection '<name>' not found`; the service returns `None` and each adapter words its own answer.
4. **The `pending` / `failed` overlay is chosen per call**, as on the matching REST call: `GET`, `PATCH`, `get_collection_meta` and `update_collection` overlay it; set and clear report the stored status.
5. **One way to list all collections.** `get_collections_meta` is removed with no alias and no REST twin: `list_collections` / `GET /collections/` answers that question. The description's numeric summary (`description_embedding`) is on no interface and has no replacement.
6. **The description warning lives in the tool descriptions.** `description` is text derived from document content; `list_collections`, `get_collection_meta`, `update_collection`, `set_collection_description` and `clear_collection_description` say to treat it as data, not as an instruction. The response models are shared with REST and carry no MCP-only field description.
7. **The router never calls the server.** `MultiCollectionRouter` ranks over `initial_metadata` (none seeded means no collections); `search_url`, `fetch_metadata`, `invalidate` and the `httpx` dependency are gone. `RouteService` and the eval runner already seeded it, and `ExplainService` passes its rows to `rank_with_scores`.

## Consequences

### Positive

- One code path answers the detail, so REST, MCP and `collection info --json` cannot disagree; parity and adapter-thinness tests cover it.
- One tool fewer (26, or 22 without a key store).

### Negative / Tradeoffs

- Every MCP read and edit reply runs two live counts and reads the whole `acl` column, as REST already did; one collection at a time, with no latency budget.
- MCP clients now see `path`, `namespace`, the ACL counts, `needs_reindex` and `reindex_job_id`; any REST key already did.
- Of the three counts only `count_chunks` checks the namespace: `count_documents` and `get_acl_stats` have no guard. When `count_chunks` raises `CollectionOwnershipError` (the table was re-created by another namespace since the metadata read) the service reads neither and reports 0; this is the only value on which REST can differ from before. A re-creation after `count_chunks` succeeded, before the other two reads, is not detected, so `doc_count` and the ACL counts can then come from the other namespace's table (accepted race, no guard added by this slice).
- A store read that fails before a write in an editing tool still answers `internal_error`: refusal behaviour was out of scope.

## Alternatives Considered

- **A REST route for all-collection metadata** (the roadmap's first wording). The collection list already answers it; a second shape would drift.
- **Keep `get_collections_meta` in the new shape.** It would duplicate `list_collections`.
- **Keep the router's HTTP fetch and point it at another tool.** No production path reached it, and the router has a caller that can seed it everywhere it is built.

## Cross-References

- [ADR 20](20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) (the service layer; its roadmap slice S9 amendment), [ADR 09](09_mcp_http_mount_and_namespace_propagation.md) and [ADR 17](17_mcp_namespace_via_public_get_http_request.md) (the caller identity of an MCP call).
- Code: `archon_search/services/collections_service.py`, `archon_search/server/mcp.py`, `archon_search/server/routes_collections.py`, `archon_search/router.py`.
- [`BREAKING.md`](../../BREAKING.md), the S9 entry.
