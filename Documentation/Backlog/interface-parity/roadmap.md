**Purpose**: Ordered, trackable roadmap for making every application feature available through REST, MCP and CLI on one shared implementation  
**Audience**: Maintainers and contributors working on the interface-parity slices  
**Status**: Draft  
**Last reviewed**: 2026-12-21  
**Next review**: 2027-01-21

# Interface parity roadmap

This file is the single place to see what is done and what is next. Tick a slice (`[x]`) in the same commit that lands it.

## Principles

1. A feature has exactly one implementation, in the application-service layer (`archon_search/services/`). REST, MCP and the OpenAI shim are adapters that convert transport to command and result to transport. The CLI is an HTTP client of REST.
2. The interface does not decide the feature set. A feature available on one interface is available on all of them, unless this roadmap records a waiver with a reason.
3. Dependencies point inward: services never import `server/` or `cli/`; MCP never imports route modules; route modules do not import each other.
4. Clean cutover: when a slice lands, every caller of that feature uses the service and the old code is deleted. No shims, no compatibility aliases. Every behavior change goes into `BREAKING.md`.
5. Each slice is a vertical slice: service + REST + MCP + CLI + tests + docs, shippable on its own.

The contract every slice follows is [Brief 00](./00_service_layer_foundation_brief.md). Briefs for later slices are written when the previous slice has merged, because the pilot (S1) may change the pattern.

## Waivers (agreed 2026-10-30)

- **CLI `start`, `serve`, `stop`, `install`, `uninstall`, `wizard`, `config`, and the local service-manager part of `status`**: local OS and config operations; they act on the machine, not on the running server.
- **`GET /health`, `GET /ready`, `GET /openapi.json`, `/docs`, `/docs/oauth2-redirect`, `/redoc`**: probes and HTTP documentation surfaces. `/docs`, `/docs/oauth2-redirect` and `/redoc` exist only when `[server].docs_enabled` is true.
- **`/mcp` mount**: the MCP transport endpoint itself, not a feature. It exists only when `[mcp].enabled` is true and is mounted during app startup.
- **OpenAI-compatible `/v1/chat/completions` and `/v1/models`**: protocol adapter. They exist only when `[openai_shim].enabled` is true. It still calls the same services (S1).
- **Graph HTML viewer and view-token on MCP (S32)**: HTTP-specific browser credential. The CLI gets `graph view`.
- **Key admin toggle**: not built. The `admin` flag is immutable (see D3).
- **Rewrite a collection's description on MCP (`collection describe` on REST and CLI)** (agreed 2026-11-01): permanent waiver, agents keep the manual set and clear tools. A rewrite calls the language model, which costs money with a cloud provider and nothing with a local one, and no per-key limit exists (ADR 19, which lists a describe MCP tool as out of scope). See D9.

## Decisions log

- **D1** (2026-10-30): MCP ingest stays inline; REST ingest stays an async job. The service has one core and adapters pick the entry point.
- **D2** (2026-10-30): `delete_document` and `search_with_context` (MCP only today) get REST and CLI versions.
- **D3** (2026-10-30): Admin operations are exposed on MCP. MCP uses its own dedicated API key, non-admin by default. The `admin` flag is immutable after creation. To elevate, issue a new admin key (`key create --admin`) and give it an expiry (`--expires`); the server also accepts an admin key without one, and the CLI warns when one is issued without it, so revoking it when the job is done is the operator's call. An admin key is server-wide whatever its namespace: it manages keys in every namespace and runs the admin-only operations, while its searches and ingests stay in its own namespace. To de-elevate, revoke that key. There is no in-place toggle (OWASP Session Management Cheat Sheet, "Renew the Session ID After Any Privilege Level Change"; MCP Security Best Practices, "Scope Minimization").
- **D4** (2026-10-30): Graph view and view-token: MCP waived, CLI `graph view` added.
- **D5** (2026-10-30): Where defaults or limits conflict between interfaces, the REST bounded values win (for example list limit 1-200, default 50).
- **D6** (2026-10-30): `ingest`'s `ingested_by` is supplied by the adapter (MCP becomes `"mcp"`, not `"http"`). Before S16, check that nothing keys on the old value.
- **D7** (2026-10-30): One brief per slice, written just-in-time. Brief 00 is the contract; later briefs reference it.
- **D8** (2026-10-30): Authorization is enforced once, inside the service. Adapters pass the caller identity.
- **D9** (2026-11-01): Agents (MCP) get no tool to rewrite a collection's description; they can only set or clear one by hand. The description feature's own plan chose this (ADR 19 lists a describe MCP tool as out of scope). The parity registry carries a permanent waiver for it.
- **D10** (2026-11-09): S3 widened from "CLI new" to full convergence of explain onto one `ExplainService`. REST behaviour is the reference, except the owner-decided `404` for an invalid collection name and the telemetry statuses (explain plan Q4, Q8); MCP keeps its specific error codes and its never-echo-the-query rule. The REST 422 query echo is fixed for every route in its own slice (X1), not in S3.
- **D11** (2026-12-31): Extends D3. An admin key may delete a document in any namespace's collection, hidden documents included, over REST, MCP or CLI; the delete runs under the owner's namespace. The reach is delete only: search, ingest, list, `collection info`, `collection remove`, export and import stay in the key's own namespace.
- **D12** (2026-12-31): A collection the caller can see never answers "not found" only because no folder in the config file has its name (for example one created by a single-file ingest). S13 applies this to patch, pending migrations, migrate and reindex-metadata; S18 and S19 add their MCP tools on top of that rule. A name the caller cannot see still answers "not found".
- **D13** (2026-12-31): A change to an embedding model with another vector size is refused at once on REST, MCP and CLI, because reindex cannot rebuild a collection at a new size. A model change on a collection with no source folder is refused with that reason; its `default_ttl_seconds` can be set.

- **D14** (2026-12-31): Deleting a collection whose folder is in the config file needs an admin key on REST, MCP and CLI, as adding one does. Any key still deletes its own other collections. MCP add answers with a job, unlike MCP ingest (D1).

## Slices

Legend: **converge** = the feature already exists on all three interfaces and moves onto the service; **new** = a missing interface gets the feature. Unticked means not started or in progress; add `(in progress)` to the line while a slice is open.

### Phase 0 — Foundation

- [x] **S0 Service-layer foundation**: contract, module moves, boundary test, parity registry, CLI helper consolidation. [Brief](./00_service_layer_foundation_brief.md), [Plan](./00_service_layer_foundation-team-plan.md), [Tasks](./00_service_layer_foundation-tasks.md)

### Phase A — Retrieval

- [x] **S1 Search (pilot)**: CLI new; MCP gains `acl_context` and `top_k`; REST, MCP and the OpenAI shim move onto the service. [Brief](./01_search_brief.md), [Plan](./01_search-team-plan.md), [Tasks](./01_search-tasks.md)
- [x] **S2 Search with context**: REST new; CLI new; MCP converges (required collection, bounded wait, 30-second budget). [Brief](./02_search_with_context-brief.md), [Plan](./02_search_with_context-team-plan.md), [Tasks](./02_search_with_context-tasks.md)
- [x] **S3 Explain**: CLI new; REST and MCP converge onto one `ExplainService` (MCP follows REST, keeps its specific error codes). [Brief](./03_explain-brief.md), [Plan](./03_explain-team-plan.md), [Tasks](./03_explain-tasks.md)
- [x] **S4 Route**: MCP new; CLI new; REST converges onto one `RouteService` (REST wire unchanged). [Brief](./04_route-brief.md), [Plan](./04_route-team-plan.md), [Tasks](./04_route-tasks.md)

### Phase B — Jobs and keys

- [x] **S5 Jobs get and list**: MCP new (`list_jobs`, `get_job`); CLI converges onto `jobs show` (`jobs status` removed); REST `GET /jobs` and `GET /jobs/{id}` move onto one `JobsService`. [Brief](./05_jobs_get_and_list-brief.md), [Plan](./05_jobs_get_and_list-team-plan.md), [Tasks](./05_jobs_get_and_list-tasks.md)
- [x] **S6 Job resume and cancel**: MCP new (`resume_job`, `cancel_job`); CLI new (`jobs resume`, `jobs cancel`); REST `POST /jobs/{id}/resume` and `DELETE /jobs/{id}` move onto one `JobsService`. [Brief](./06_job_resume_and_cancel-brief.md), [Plan](./06_job_resume_and_cancel-team-plan.md), [Tasks](./06_job_resume_and_cancel-tasks.md)
- [x] **S7 Keys (create, list, revoke, rotate)**: converge; CLI `key create --admin`; pin that a revoked key is rejected on the next request. [Brief](./07_keys-brief.md), [Plan](./07_keys-team-plan.md), [Tasks](./07_keys-tasks.md)

S5 comes before every slice that returns a job (S16-S24): MCP clients need a way to poll. S7 comes before the admin-operation slices (S15, S22-S24, S27): MCP admin access depends on the dedicated MCP key (D3).

### Phase C — Collections

- [x] **S8 List collections**: converge. REST also listed the folders named in the config file that were never ingested (the "config-path collections") and MCP listed stored collections only; both now answer from one `CollectionsService`, and `collection list` gains `--json` and status. [Brief](./08_list_collections-brief.md), [Plan](./08_list_collections-team-plan.md), [Tasks](./08_list_collections-tasks.md)
- [x] **S9 Collection info**: converge. REST, MCP and `collection info --json` answer the same detail from one `CollectionsService`; the MCP tool `get_collections_meta` is removed, with no REST route for all-collection metadata (the S8 list answers that). [Brief](./09_collection_info-brief.md), [Plan](./09_collection_info-team-plan.md), [Tasks](./09_collection_info-tasks.md)
- [x] **S10 List documents**: converge (cursor, total, 404); CLI new. REST, MCP and `document list` answer every visible document, ordered by path, from one `DocumentsService`. [Brief](./10_list_documents-brief.md), [Plan](./10_list_documents-team-plan.md), [Tasks](./10_list_documents-tasks.md)
- [x] **S11 Delete document**: REST new; CLI new. REST `DELETE /collections/{name}/documents/{doc_id}`, MCP `delete_document` and `document delete` remove one document from one `DocumentsService`; an admin key deletes in any namespace (D11). [Brief](./11_delete_document-brief.md), [Plan](./11_delete_document-team-plan.md), [Tasks](./11_delete_document-tasks.md)
- [x] **S12 Expiring documents**: MCP new; CLI new. REST, MCP `list_expiring_documents` and `document expiring` list every visible file that is overdue or expires within the window, soonest first, from one `DocumentsService`. [Brief](./12_expiring_chunks-brief.md), [Plan](./12_expiring_chunks-team-plan.md), [Tasks](./12_expiring_chunks-tasks.md)
- [x] **S13 Patch collection**: MCP gains `default_ttl_seconds`; CLI new (`collection update`). REST and MCP refuse a model with another vector size (D13). Patch, pending migrations, migrate and reindex-metadata stop answering "not found" for a visible collection that is not in the config file (D12). [Brief](./13_patch_collection-brief.md), [Plan](./13_patch_collection-team-plan.md), [Tasks](./13_patch_collection-tasks.md)
- [x] **S14 Delete collection**: MCP new (`delete_collection`). REST, MCP and `collection remove` delete through one `CollectionRegistryService`, graph data included; a folder in the config file needs an admin key to delete (D14). [Brief](./14_delete_add_collection-brief.md), [Plan](./14_delete_add_collection-team-plan.md), [Tasks](./14_delete_add_collection-tasks.md)
- [x] **S15 Add collection (admin)**: MCP new (`add_collection`). REST, MCP and `collection add` add through the same service, and an added folder is watched without a restart. [Brief](./14_delete_add_collection-brief.md), [Plan](./14_delete_add_collection-team-plan.md), [Tasks](./14_delete_add_collection-tasks.md)

### Phase D — Ingest and collection lifecycle

- [x] **S16 Ingest**: converge (D1, D6). REST, MCP and `ingest` load server files and prepared text through one `IngestService` by the same rules; MCP gains `ingest_documents` and requires a collection, the CLI gains `--documents`, `--glob-pattern`, `--ttl` and `--scope`, REST gains `glob_pattern`, every item not added is listed, and the MCP ingest tools and `add_collection` record `ingested_by` `"mcp"`. [Brief](./15_ingest-brief.md), [Plan](./15_ingest-team-plan.md), [Tasks](./15_ingest-tasks.md)
- [x] **S17 Reindex**: MCP new. Reindex runs on `ReindexService` for REST, the MCP tool `reindex_collection` and `collection reindex`, which gains `--json` and counts; a model change rebuilds from saved text, all or nothing ([ADR 22](../../ADRs/22_model_switch_in_place_with_a_restore_point.md)). [Brief](./16_reindex-brief.md), [Plan](./16_reindex-team-plan.md), [Tasks](./16_reindex-tasks.md)
- [x] **S18 Reindex metadata**: MCP new. The file-details refresh runs on `ReindexService` for REST, the MCP tool `reindex_metadata` and `collection reindex-metadata`, which gains `--json` and prints the server's refusal texts. [Brief](./16_reindex-brief.md), [Plan](./16_reindex-team-plan.md), [Tasks](./16_reindex-tasks.md)
- [ ] **S19 Migrate (with pending)**: MCP new.
- [ ] **S20 Export**: converge.
- [ ] **S21 Import**: converge.

### Phase E — Operations

- [ ] **S22 Sync (admin)**: MCP new.
- [ ] **S23 Backup trigger (admin)**: MCP new.
- [ ] **S24 Maintenance trigger (admin)**: MCP new.
- [ ] **S25 Status**: MCP new; CLI keeps its local part (waived). The CLI `backup status` and `maintenance status` subcommands, which render the backup and maintenance sections of `GET /status` plus on-disk state, are claimed in this slice's registry row.
- [ ] **S26 Indexing-state**: decide whether it folds into Status; then MCP new and CLI new.
- [ ] **S27 Telemetry stats and entries (admin)**: MCP new; CLI new.

### Phase F — Graph

- [ ] **S28 Graph single collection**: converge (MCP lacks `format`; salience param naming differs); CLI new.
- [ ] **S29 Graph cross-collection**: converge; CLI new.
- [ ] **S30 Graph impact**: converge; CLI new.
- [ ] **S31 Graph rebuild communities**: MCP new.
- [ ] **S32 Graph view and view-token**: CLI `graph view`; MCP waived (D4).

### Cross-cutting fixes

- [ ] **X1 Validation errors never echo the query**: REST's default 422 handler returns the rejected value in `input`, which for model-level errors is the whole request body including the query (verified for `POST /explain`; every other route shares the handler, so check each route that has a model-level validator). One handler for every route; a `BREAKING.md` entry for the 422 body shape. Plan after S3.

### Close-out

- [ ] **S33 Close-out**: remove remaining parity waivers, make the parity test strict, refresh all affected docs, resolve ARCH-01 in the quality audit.

## Definition of done for every slice

1. Characterization tests pin the current REST and MCP behavior that is kept; behavior that is intentionally changed is listed in the slice brief.
2. The service implements the feature once; REST, MCP and (where applicable) the OpenAI shim only convert.
3. A CLI command exists, using the shared CLI helpers and the `--json` convention.
4. Duplicated constants, defaults and wire text are removed; each lives in one place.
5. The parity registry lists the feature as covered on every interface, or carries a written waiver.
6. The boundary allowlist loses the entries the slice resolved.
7. Docs and `BREAKING.md` are updated; the default test suite, `uvx ruff@0.17.3 check .` and the 85% coverage gate pass.
8. A smoke run exercises the feature through the real server on every interface it touches.
