---
id: 09-INFO
feature: Collection info on one shared service (REST, MCP, CLI)
brief: 09_collection_info-brief.md
purpose: MCP agents, operators and REST clients get the same fields and values for one collection on every interface, from one code path.
audience: Maintainers of archon-search and the coding agents that build roadmap slice S9 without memory of this discussion.
status: done
roles: [frontend, backend, tester]
architecture: clean
---

# 09-INFO · Collection info on one shared service (REST, MCP, CLI) — Team Plan

**Story Points:** 13 — estimated 2026-12-30 with /estimate

**How to read this file**

- **Architecture approach:** Clean Architecture (default; no override skill was requested). **Layers:** Presentation · Use Cases · Interface Adapters · Entities · Frameworks & Drivers. In this repo (ADR 20): Use Cases are [services](../../../archon_search/services) plus core rules such as [router.py](../../../archon_search/router.py) and [sync.py](../../../archon_search/sync.py); Interface Adapters are [server](../../../archon_search/server); Presentation is [cli](../../../archon_search/cli).
- **Deployment:** client+server. The CLI is an HTTP client of REST (**Frontend**); REST and MCP are adapters in one server process (**Backend**).
- **Contracts** are TypeSpec `.tsp` files in [tsp_contract](../../../tsp_contract); the one HTTP seam is roadmap S8's REST contract, unchanged.
- **Role tags** (`#frontend-role`, `#backend-role`, `#tester-role`) mark each role-owned section. IDs (`S#`, `C#`) are the traceability thread; "roadmap S9" is this slice in the [roadmap](./roadmap.md), while `S#` in this file means a scenario.
- **Tasks** are not in this file — task breakdown is a separate downstream step.
- **Rule:** change a contract only by team agreement.

---

## Background

REST describes one collection with 21 fields and live counts; the CLI text shows 15 of them. MCP `get_collection_meta` and the three MCP editing tools ([mcp.py](../../../archon_search/server/mcp.py)) answer 10 fields with saved counts that drift and `embedding_model` for the model name; `get_collection_meta` also reports "not found" for a configured folder that was never synced. A second tool, `get_collections_meta`, repeats the collection list in the old shape. The detail is assembled inside a REST route ([routes_collections.py](../../../archon_search/server/routes_collections.py) `_build_collection_detail`), so MCP cannot reuse it.

---

## Goal

REST, MCP and the CLI describe one collection with the same fields and values, from one code path. There is one way to list all collections: the roadmap S8 list.

---

## Scope

### In Scope

- One shared implementation of the single-collection detail in the service layer for REST and MCP; the CLI stays an HTTP client of REST.
- MCP `get_collection_meta` returns every field of REST `GET /collections/{name}`.
- MCP `update_collection`, `set_collection_description` and `clear_collection_description` answer in that same format.
- Removal of the MCP tool `get_collections_meta`, and of the router's unusable fallback that calls it.
- CLI `collection info` gains `--json`, shows the folder path, the status, whether the collection is searchable, `last_described` and both ACL counts, sends the name safely and prints clean one-line errors.
- [BREAKING.md](../../../BREAKING.md), a new ADR that supersedes the `get_collections_meta` decision, API docs, README, tool counts, tests, parity registry and the roadmap line.

### Out of Scope

- A REST route for all-collection metadata: the roadmap S8 list already answers that question.
- The description's numeric summary (`description_embedding`) on any interface.
- What the editing tools accept and when they refuse: only their answer format changes.
- `default_ttl_seconds` on MCP `update_collection` and a CLI command to edit a collection (roadmap S13).
- `GET /status` wording (roadmap S25).
- OpenAI shim `/v1/models`: waived protocol adapter.

---

## Acceptance criteria

- REST `GET /collections/{name}`, MCP `get_collection_meta` and `collection info --json` return the same 21 fields with the same values for the same collection and caller.
- The 15 list fields of a detail equal the roadmap S8 list entry of that name.
- A configured folder that was never synced is returned in the default namespace on all three, with `searchable` false and counts 0.
- A collection of another namespace, and a configured folder seen from a non-default namespace, are "not found" on all three.
- An invalid or over-long name is "not found". Exception: a default-namespace configured folder with such a derived name is returned, as REST does.
- Unreadable collection metadata makes MCP `get_collection_meta` answer code `metadata_store_error`.
- A count that fails to load shows 0, and a successful edit still reports success.
- `update_collection` answers what `PATCH /collections/{name}` answers, and `set_collection_description` / `clear_collection_description` answer what `PUT` / `DELETE /collections/{name}/description` answer, `description_status` included.
- `get_collections_meta` is not in `tools/list`, and calling it gets MCP's unknown-tool error. The router no longer calls the server over HTTP.
- `collection info` shows the folder path, the status, whether the collection is searchable, `last_described` and both ACL counts, takes `--json`, and keeps removing terminal control characters from text the server returns.
- `collection info` never shows another collection or route for a given name, and every failure is one clean line on stderr with exit 1.
- REST `GET`, `PATCH`, `PUT` and `DELETE` description answers (bar the ACL race under Known limitations) and both OpenAPI snapshots are unchanged.

---

## What does NOT change

- The REST wire: routes, fields, status codes, texts and OpenAPI files. REST is the reference.
- Who sees what: the roadmap S8 visibility rule; no admin key is needed.
- What the four edit paths accept and refuse, with the same codes and texts; the lock and state-machine rules of `update_collection`; the set/clear write path.
- MCP `list_collections` and `collection list`.
- No store schema, metadata column, config or data-file change, and no migration. `description_embedding` stays stored and used by hybrid routing.
- `pipeline.get_collection_meta` and `pipeline.get_all_collections_meta` stay (route, explain, search and graph use them).
- Routing results: the same ranking tiers over the same seeded metadata.

---

## Known limitations / accepted trade-offs

- Every MCP read and edit reply now runs two live counts and reads the whole `acl` column, as REST does today; one collection at a time, no latency budget (brief Key Decisions, "Live counts everywhere").
- ACL race: of the three counts only `count_chunks` checks the namespace ([store.py](../../../archon_search/store.py): `count_documents` and `get_acl_stats` have no namespace guard). When `count_chunks` raises `CollectionOwnershipError` (the table was re-created by another namespace since the metadata read) the service reads neither and reports 0 for all counts and both ACL counts; this is the only value on which REST can differ from before. A re-creation after `count_chunks` succeeded, before the other two reads, is not detected: `doc_count` and the ACL counts can then come from the other namespace's table.
- MCP now shows agents every REST detail field, including `path`, `namespace`, the ACL counts, `needs_reindex` and `reindex_job_id`; any REST key already sees them.
- The description's numeric summary has no replacement.
- An MCP app built without a config (tests, embedding) reports an empty `path` and no configured folders, as `list_collections` does.
- A store read that fails *before* a write in an editing tool still answers `internal_error`: refusal behaviour is out of scope.

---

## Approach & architecture

The detail lookup and builder move into `CollectionsService` in the Use Cases layer, beside the list. REST and MCP become adapters that render its result through REST's existing `CollectionDetail` model; the CLI stays a REST client. The second "all collections" tool, its MCP schema and the router's HTTP self-call are deleted.

### Architecture

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  CLI["CLI collection info *(mod)*"]
  REST["REST detail, patch and description routes *(mod)*"]
  MCPG["MCP get_collection_meta *(mod)*"]
  MCPE["MCP update, set and clear description *(mod)*"]
  DET["Collection detail lookup and builder *(new)*"]
  SVC["CollectionsService *(mod)*"]
  SCH["schemas.py detail render *(mod)*"]
  RTR["MultiCollectionRouter *(mod)*"]
  MCPA["MCP get_collections_meta *(rm)*"]
  CDS["CollectionDetailSchema *(rm)*"]
  CMS["CollectionMetaMcpSchema *(rm)*"]
  FB["Router HTTP metadata fetch *(rm)*"]

  CLI --> REST
  REST --> DET
  REST --> SCH
  MCPG --> DET
  MCPG --> SCH
  MCPE --> DET
  MCPE --> SCH
  DET --> SVC
  SCH --> DET
  MCPG -.-> CDS
  MCPE -.-> CDS
  MCPA -.-> CMS
  RTR -.-> FB
  FB -.-> MCPA

  class DET newNode;
  class CLI,REST,MCPG,MCPE,SVC,SCH,RTR modNode;
  class MCPA,CDS,CMS,FB rmNode;
```

*Scope limited to changed nodes only: the affected area has 30 components and the 1-hop expansion exceeded the node limit.*

| Component | Change | Why |
| ----------- | -------- | ----- |
| Detail lookup and builder in [collections_service.py](../../../archon_search/services/collections_service.py) | new | The one place a single-collection detail is looked up and built |
| `CollectionsService` | modified | Gains the detail methods; `entry`, whose only caller was the REST builder, goes away |
| REST detail, `PATCH` and description routes | modified | `_build_collection_detail` is deleted; the routes only call the service and render |
| `server/schemas.py` | modified | One render of the service record into `CollectionDetail`, used by REST and MCP |
| MCP `get_collection_meta` | modified | Same visibility, fields, values and error codes as REST |
| MCP `update_collection`, set and clear description | modified | Answer the same detail; gates and writes untouched |
| CLI `collection info` | modified | `--json`, `path`, `status`, `searchable` |
| `MultiCollectionRouter` | modified | Takes its metadata from the caller only |
| MCP `get_collections_meta` | removed | The roadmap S8 list is the one way to list collections |
| `CollectionDetailSchema`, `CollectionMetaMcpSchema` | removed | MCP returns REST's model; the second schema served only the removed tool |
| Router HTTP metadata fetch | removed | Unreachable in production and it calls the removed tool |

**Layer map (and role mapping)**

| Layer | Role | Components |
| ------- | ------ | ----------- |
| Presentation | **Frontend** (CLI) | [cli/collection.py](../../../archon_search/cli/collection.py) `info`, [_helpers.py](../../../archon_search/cli/_helpers.py) (modified: `_clean` docstring only) |
| Use Cases | Backend | [collections_service.py](../../../archon_search/services/collections_service.py), [container.py](../../../archon_search/services/container.py) factory (unchanged), [router.py](../../../archon_search/router.py), [route_service.py](../../../archon_search/services/route_service.py), [explain_service.py](../../../archon_search/services/explain_service.py), [runner.py](../../../archon_search/eval/runner.py), [description_change.py](../../../archon_search/description_change.py) (unchanged) |
| Interface Adapters | Backend | [routes_collections.py](../../../archon_search/server/routes_collections.py), [mcp.py](../../../archon_search/server/mcp.py), [mcp_schemas.py](../../../archon_search/server/mcp_schemas.py), [schemas.py](../../../archon_search/server/schemas.py) |
| Entities | Backend | `CollectionMeta` in [collection_meta.py](../../../archon_search/collection_meta.py) (unchanged) |
| Frameworks & Drivers | Backend | [store.py](../../../archon_search/store.py), [progress.py](../../../archon_search/progress.py), [config.py](../../../archon_search/config.py) (all unchanged) |

**What changes**

- `CollectionsService.detail(caller, name)` resolves the configured folder, applies `lookup_visible`, and returns the detail record, or nothing when the caller cannot see the name. A metadata read failure raises `ServiceError(METADATA_STORE_ERROR)`.
- `CollectionsService.detail_of(name, row, lifecycle_overlay)` builds the same record for a caller that already authorised the row (the edit paths), with no second visibility check.
- The record carries the list entry's fields plus `reindex_job_id`, `centroid_present`, the ACL counts, `default_ttl_seconds` and `schema_version`; every count and ACL read is best-effort.
- [schemas.py](../../../archon_search/server/schemas.py) renders the record into the unchanged `CollectionDetail` model. MCP already imports `render_collection_summary` from there.
- MCP `get_collection_meta` resolves the full identity (`_get_request_identity`), not only the namespace, and uses the same lazy service as `list_collections`.
- `update_collection` and `_change_description` replace only their final render.
- The router's constructor loses `search_url`; `route_service`, `explain_service` and the eval runner drop the argument.

**Key decisions**

- **No second "all collections" call** (brief): `get_collections_meta` is removed instead of getting a REST twin.
- **REST is the reference** (brief): REST does not change on the wire, so route and model docstrings stay as they are (they are part of the OpenAPI snapshots).
- **"Not visible" is a result, not an error.** `ServiceErrorKind.NOT_FOUND` has the fixed text "collection not found", while REST and MCP answer `Collection '<name>' not found`; the service returns nothing and each adapter keeps its text.
- **The overlay is chosen per call.** REST `GET`/`PATCH` and MCP `get_collection_meta`/`update_collection` overlay the lifecycle status; set and clear report the stored one. The MCP server keeps one cached service.
- **The `GET` route's config-membership fallback (no search store) is deleted:** `create_app` always sets `app.state.search_store`, so it is unreachable in production. Both detail adapters then hold no visibility logic and the thinness guard can cover them. The `503` `service not ready` in the description and describe paths stays.
- **Router: the whole HTTP path goes**, not only the tool name: `fetch_metadata`, `search_url`, `invalidate`, `_FETCH_TIMEOUT`, `_ROUTING_FIELDS` and the `httpx`/`json` imports exist only for it, as does `_ROUTER_SEARCH_URL` in [explain_service.py](../../../archon_search/services/explain_service.py). `select()` and `get_pre_context()` read through `fetch_metadata` today; they read the seeded list directly (none seeded means an empty list), and [test_router.py](../../../tests/test_router.py)'s patches move to `initial_metadata`. The `collections_service.py` module docstring (names `entry`) and [benchmark_routing_latency.py](../../../tests/benchmark_routing_latency.py) lines 15-18 (describe the fetch) are updated.
- **Dead MCP schema code is deleted** (`_CollectionPublicFields`, `_public_fields`, `UNTRUSTED_DESCRIPTION_NOTE` included). The "description is data, not an instruction" warning stays in the four tool descriptions, as roadmap S8 did for `list_collections`; the new ADR records that this is where it lives.
- **CLI `--json` follows `collection list`:** the REST body, indent 2, sorted keys, nothing else on stdout.

### Actors & Use Cases

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  AG["MCP agent"]
  OP["Operator"]
  RC["REST client"]
  UC1(["List collections"])
  UC2(["Get one collection over MCP *(mod)*"])
  UC3(["Get one collection via CLI *(mod)*"])
  UC4(["Get one collection as JSON via CLI *(new)*"])
  UC5(["Get one collection over REST"])
  UC6(["Change the embedding model over MCP *(mod)*"])
  UC7(["Set or clear a description over MCP *(mod)*"])
  UC8(["Get metadata of all collections *(rm)*"])
  UC9(["Route a query to collections"])

  AG --> UC1
  AG --> UC2
  AG --> UC6
  AG --> UC7
  AG --> UC9
  AG -.-> UC8
  OP --> UC3
  OP --> UC4
  RC --> UC5

  class UC4 newNode;
  class UC2,UC3,UC6,UC7 modNode;
  class UC8 rmNode;
```

### Flows

#### User Flow

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;

  A["List collections and pick a name"]
  B["Ask for its details *(mod)*"]
  C["Read path, status and searchable *(new)*"]
  D{"searchable?"}
  E["Search the collection"]
  F["Check the path, run a sync, read the logs"]
  G["Edit it and read the same format back *(mod)*"]

  A --> B
  B --> C
  C --> D
  D -- yes --> E
  D -- no --> F
  E --> G

  class B,G modNode;
  class C newNode;
```

#### Data Flow

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;

  CLI["CLI collection info *(mod)*"]
  REST["REST routes *(mod)*"]
  MCP["MCP collection tools *(mod)*"]
  DET["CollectionsService detail *(new)*"]
  CFG["configured folders"]
  META["metadata rows"]
  CNT["chunk tables"]
  ST["indexing state"]

  CLI -- "GET /collections/{name}" --> REST
  REST -- "caller and name" --> DET
  MCP -- "caller and name, or edited row" --> DET
  CFG -- "name and path" --> DET
  META -- "row and visibility" --> DET
  CNT -- "live and ACL counts" --> DET
  ST -- "recorded progress" --> DET
  DET -- "one detail record" --> REST
  DET -- "one detail record" --> MCP

  class CLI,REST,MCP modNode;
  class DET newNode;
```

#### Sequence

The order matters for the editing tools: the write happens first, and building the answer cannot turn a successful write into a failure.

```mermaid
sequenceDiagram
  participant A as MCP agent
  participant T as MCP editing tool
  participant W as Existing write path
  participant S as CollectionsService
  participant ST as SearchStore

  A->>T: set_collection_description
  T->>W: apply the change
  W->>ST: write under the collection lock
  W-->>T: stored metadata row
  T->>S: detail_of(name, row, no overlay)
  S->>ST: live counts and ACL counts, best-effort
  S-->>T: detail record
  T-->>A: the CollectionDetail fields
```

### Prior decisions

| Decision | Rationale | Constraint |
| --- | --- | --- |
| [ADR 20](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md): one implementation per feature in `services/`; adapters are thin; boundaries, parity and thinness enforced by test | Per-interface implementations drifted | The builder imports no `server`, `cli` or transport framework; the allowlist only shrinks; the registry and field parity follow; accepted ADRs change only by dated amendments, so roadmap S9 appends one (tool counts included) |
| ADR 20 amendments: slice pattern and roadmap S8 collection rules | Kept from the pilot; list and detail cannot disagree | Reuse `lookup_visible` and `build_collection_record` (no second builder); MCP returns REST's model; errors only as `ServiceError`; factories in [container.py](../../../archon_search/services/container.py) |
| [ADR 07](../../ADRs/07_description_embedding_hybrid_routing.md) item 4: `description_embedding` through the two metadata tools | Keep bulk payloads small; router and diagnostics | Superseded by the new ADR: no interface exposes the vector. Hybrid routing and the stored field stay |
| [ADR 04](../../ADRs/04_multi_collection_router_with_centroid_preranking.md) item 1: the router fetches metadata via JSON-RPC `get_collections_meta` | Ranking bounds fan-out cost | The new ADR supersedes the fetch step; the ranking decision stays |
| [ADR 19](../../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md): `pending` is an in-memory overlay; MCP schemas label the description as document-derived data | Visible generation state; prompt-injection labelling | Overlay as the matching REST call; the label moves to the tool descriptions (recorded in the new ADR) |
| [ADR 09](../../ADRs/09_mcp_http_mount_and_namespace_propagation.md): MCP in the same app, namespace per request | MCP sees the same tenant as REST | Pass the request identity on every call |
| [ADR 17](../../ADRs/17_mcp_namespace_via_public_get_http_request.md): identity via public `get_http_request` | Never serve an unidentified call | No default-namespace fallback |

### Contradictions

**Code vs. docs**

| Contradiction | Code says | Doc says | Owner |
| --- | --- | --- | --- |
| Router's metadata source | Production seeds the router or never fetches; the HTTP fetch is unreachable | [ADR 04](../../ADRs/04_multi_collection_router_with_centroid_preranking.md), [100](../../Architecture/100_system_architecture_overview.md), [120](../../Architecture/120_services_and_integration_architecture.md): the router calls `get_collections_meta` over JSON-RPC | doc needs updating |
| `description_embedding` on `get_collection_meta` | Not returned | [ADR 07](../../ADRs/07_description_embedding_hybrid_routing.md): returned unconditionally | doc needs updating |
| `collection info` text | A fixed subset of the fields | [600](../../Architecture/600_api_reference_or_public_interface.md) and [UserManual 50](../../UserManual/50_ingestion_and_collections.md): one `key: value` line per field | code is the issue |
| Cleared description over MCP | `null` | [UserManual 50](../../UserManual/50_ingestion_and_collections.md): an empty `description` | code is the issue |
| `get_collection_meta` error codes | Also `schema_validation_error` and `internal_error` | [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md): only `not_found` | doc needs updating |

*Action:* each file is in Documentation update. Accepted ADRs are not edited: the new ADR supersedes the stale statements.

**Brief vs. reality**

| Contradiction | Brief assumes | Reality | Owner |
| --- | --- | --- | --- |
| CLI and invalid names | An invalid name is "not found" | `collection info` puts the raw name in the URL, so `x?y` shows collection `x`, and `a/documents` calls another route even when encoded (`%2F` is decoded before routing) | code is the issue |
| Control characters | `collection info` "keeps removing" them from server text | True for the rows; a non-200 answer prints the raw response body | code is the issue |
| "Every field" on the CLI | The caller gets the list fields plus the detail fields | The text output omits `path`, `status`, `searchable`, `last_described` and both ACL counts | code is the issue |

---

## Contracts / seams

Logical, not code. TypeSpec 1.17.0: internal, MCP and CLI seams are core-construct files (compiled with `--no-emit`); REST is a TypeSpec HTTP service with an emitted OpenAPI file.

**C1 — Collection detail**  *(wire shape of every interface)* — [09_collection_info-c1-collection-detail.tsp](../../../tsp_contract/09_collection_info-c1-collection-detail.tsp)
The roadmap S8 entry ([08 C2](../../../tsp_contract/08_list_collections-c2-collection-entry.tsp)) plus six detail fields, and their values for a collection that is not stored.

**C2 — Detail use case**  *(Interface Adapters ↔ Use Cases)* — [09_collection_info-c2-collection-detail-service.tsp](../../../tsp_contract/09_collection_info-c2-collection-detail-service.tsp)
`detail(caller, name)` answers the record or "not visible" and raises the metadata-store error; `detail_of` builds it for an already authorised row. Adapters add no membership, count or status logic.

**C3 — REST detail**  *(client ↔ server)* — [08 C5](../../../tsp_contract/08_list_collections-c5-rest-collections.tsp), [its openapi.yaml](../../../tsp_contract/08_list_collections-c5-rest-collections.openapi.yaml)
`GET /collections/{name}`: `200`, `401`, `404`, `503`. Unchanged by this slice; it is what C4 and C5 must match.

**C4 — MCP collection tools**  *(client ↔ server over MCP)* — [09_collection_info-c4-mcp-collection-tools.tsp](../../../tsp_contract/09_collection_info-c4-mcp-collection-tools.tsp)
Four tools answer C1 or a coded error; which REST call each one matches; `get_collections_meta` is gone.

**C5 — CLI `collection info`**  *(Presentation ↔ REST)* — [09_collection_info-c5-cli-collection-info.tsp](../../../tsp_contract/09_collection_info-c5-cli-collection-info.tsp)
Name encoding and refusal, `--json`, the added text rows, error lines, exit codes and streams.

---

## Data

No schema change and no migration. The detail reads these; `path`, `status`, `searchable` and all counts are derived at read time.

```mermaid
erDiagram
  meta["_archon_collection_meta"] {
    string name
    string namespace
    string reindex_job_id
    string centroid_json
    int default_ttl_seconds
    int schema_version
  }
  chunks["chunk table per collection"] {
    string doc_id
    string chunk_id
    list acl
  }
  state["indexing state file"] {
    string name
    string status
  }

  meta ||--o| chunks : "names"
  meta |o--o| state : "keyed by name"
```

**Migration notes**

- None.

**Entity model changes**

- None. The only new type is the transport-free detail record in the service.

---

## Scenarios #tester-role

"Detail" means REST `GET /collections/{name}`, MCP `get_collection_meta` and `collection info`.

| id | Scenario (Given / When / Then) |
| ---- | -------------------------------- |
| **S1** | **Given** synced, added, direct-ingest, configured-only and failed collections · **When** the caller asks for each one's detail on all three interfaces · **Then** REST, MCP and `--json` hold the same 21 fields and values |
| **S2** | **Given** any listed collection · **When** its detail is read · **Then** the 15 list fields equal its list entry |
| **S3** | **Given** a configured folder never synced, default namespace · **When** detail · **Then** it is returned with `searchable` false, counts and ACL counts 0, empty description and `not_yet_indexed` |
| **S4** | **Given** a collection of another namespace, or a configured folder seen from a non-default namespace · **When** detail · **Then** "not found"; a namespace with its own same-named collection sees only its own |
| **S5** | **Given** an unknown name · **When** detail · **Then** REST `404`, MCP `not_found`, CLI "not found" and exit 1 |
| **S6** | **Given** an invalid or over-long name that no configured folder has · **When** detail · **Then** "not found", with no store call for that name |
| **S7** | **Given** a default-namespace configured folder whose basename is over 64 characters, or whose hand-written name in `folder_names.json` or `sync_manifest.json` is invalid · **When** detail · **Then** it answers like any unstored folder |
| **S8** | **Given** a name holding `/`, `?`, `#` or only dots, or an empty name · **When** `collection info` (and, for a name holding `/`, `describe`, `set-description` or `clear-description`) · **Then** it never shows another collection or route: a name holding `/` is refused as not found and an empty name with `Error: the collection name cannot be empty.`, both before any request; the others are "not found" |
| **S9** | **Given** documents deleted, or expired and removed by the expiry sweep · **When** detail · **Then** all three show the new live counts |
| **S10** | **Given** a document, chunk or ACL count that fails (not with `CollectionOwnershipError`) · **When** detail · **Then** the answer succeeds with 0 for it; after a chunk-count failure on a row with saved `chunk_count` > 0 or `last_indexed`, the status does not turn into `not_yet_indexed` |
| **S11** | **Given** unreadable collection metadata · **When** detail · **Then** MCP code `metadata_store_error`, REST `503` as today, CLI exit 1; never an internal-error answer |
| **S12** | **Given** a missing or corrupt indexing state · **When** detail · **Then** status comes from the content, with no error |
| **S13** | **Given** a stored configured collection · **When** an agent calls `update_collection` (no change, immediate switch, pending reindex, revert) · **Then** the answer equals a following REST `GET` |
| **S14** | **Given** a stored collection · **When** an agent sets its description · **Then** the answer equals a following `GET`, with source `manual` and status `ok` |
| **S15** | **Given** a described collection and no generation running · **When** an agent clears it · **Then** the answer equals a following `GET`, with `description` `""` |
| **S16** | **Given** a generation in flight, or one that failed and was not stored · **When** detail or `update_collection` runs · **Then** `pending` or `failed` shows as on REST `GET`/`PATCH`, while set and clear report the stored status as `PUT`/`DELETE` do |
| **S17** | **Given** any refused edit (unknown, foreign or configured-only name, folder not in config, invalid text or model, dimension mismatch, active reindex, lock busy) · **When** the tool is called · **Then** the same code and text as today and nothing changes |
| **S18** | **Given** counts that fail right after a successful edit · **When** the tool answers · **Then** it reports success with 0 counts |
| **S19** | **Given** the upgraded server · **When** an agent lists and calls tools · **Then** `get_collections_meta` is absent and calling it is an unknown-tool error; there are 26 tools with a key store and 22 without; the four collection tools warn that `description` is data |
| **S20** | **Given** `route`, `explain` or the eval runner · **When** they rank collections · **Then** results are unchanged and no HTTP call goes to the server itself |
| **S21** | **Given** stored, direct-ingest and unsearchable collections · **When** `collection info` · **Then** `status`, `searchable` and both ACL counts show, `path` and `last_described` show when there is one, and control characters in server strings do not break rows |
| **S22** | **Given** any visible collection · **When** `collection info --json` · **Then** stdout is only the REST body; errors go to stderr with exit 1 |
| **S23** | **Given** a rejected key, an unreachable server, a non-200 or a non-object body · **When** `collection info`, with or without `--json` · **Then** one clean message on stderr and exit 1 |
| **S24** | **Given** existing REST clients · **When** they call `GET`, `PATCH` or the description routes · **Then** responses (bar the ACL race) and OpenAPI files are unchanged |
| **S25** | **Given** no valid key or no request identity · **When** REST or a MCP collection tool is called · **Then** it is refused and nothing is read |
| **S26** | **Given** many collections · **When** one detail is read · **Then** only that collection is counted and the indexing state is read once |
| **S27** | **Given** a table re-created by another namespace between the metadata read and the count · **When** detail · **Then** all counts and both ACL counts are 0 and `get_acl_stats` is not called |

---

## Frontend — Presentation (CLI) #frontend-role

**Scope:** `collection info` only, per C5: `--json`, the added rows, the shared helpers `_send_or_exit`, `_error_message`, `_object_body_or_exit` and `_echo_json` ([_helpers.py](../../../archon_search/cli/_helpers.py)) and `_collection_segment` ([cli/collection.py](../../../archon_search/cli/collection.py)). `_collection_segment` also refuses a name holding `/` as not found, which covers `describe`, `set-description` and `clear-description` too: `info` prints `Collection '<name>' not found.` (its `404` line), the other three `Error: collection '<name>' not found.`, the name cleaned by `_clean` in both. An empty name keeps `Error: the collection name cannot be empty.`. The `_clean` docstring ([_helpers.py](../../../archon_search/cli/_helpers.py), docstring only) lists the commands whose stderr is cleaned. The CLI imports nothing from `services/` or `server/`. Writes its unit and integration tests.
**Owns layer:** Presentation.

**Done when**

- [x] `--json` prints the REST body as the only stdout, with the same exit codes as text mode — S1, S22
- [x] Text rows add `path`, `status`, `searchable`, `last_described`, `acl_protected_count` and `acl_open_count`; an empty `path` or `last_described` is left out like other empty optional fields, and any of these six rows that a pre-S8 server does not send is left out, not printed as `None`; every value stays cleaned — S21
- [x] The name is sent as one encoded path segment; an empty name and a name holding `/` are refused before any request (tested through `cli_against_app`, not mocked `httpx`); `describe`, `set-description` and `clear-description` refuse a name holding `/` too — S8
- [x] Every failure path prints one cleaned message (`Error: <detail>` for server errors) and exits 1, with no traceback — S5, S23
- [x] Existing tests in [test_cli_collection.py](../../../tests/test_cli_collection.py) and [test_collection_list_info_210.py](../../../tests/cli/test_collection_list_info_210.py) stay green, or are updated only where the name handling, error lines or text rows change — S21
- [x] Tests expecting a `/` name to be sent are updated to expect the refusal: [test_cli_collection_describe.py](../../../tests/test_cli_collection_describe.py) (`a/b..`) and [test_cli_collection_description.py](../../../tests/test_cli_collection_description.py) (`a/b`, `docs/..`, `./.`) — S8

---

## Backend — Entities · Use Cases · Adapters · Frameworks (Python) #backend-role

**Scope:** the detail record and service methods, the render, the REST and MCP adapters, the tool and schema removal, the router clean-up, parity and guards. Writes both unit and integration tests for its tasks, starting with characterization tests of the REST and MCP behaviour that stays.
**Owns layers:** Entities, Use Cases, Interface Adapters, Frameworks & Drivers.

**Done when**

- [x] `CollectionsService` holds the only detail lookup and builder; `_build_collection_detail` and `entry` are gone — S1, S2, S3, S4, S6, S26
- [x] REST `GET /collections/{name}` only calls the service and renders; `PATCH` and the description routes build through `detail_of`; the `GET` config-membership fallback is deleted (the description and describe `503` `service not ready` paths stay); every production REST answer (bar the ACL race) and both OpenAPI snapshots are unchanged — S7, S24
- [x] The shared count reports `CollectionOwnershipError` to the detail builder, which then skips `get_acl_stats` and reports 0 — S27
- [x] MCP `get_collection_meta` calls `detail` with the request identity, renders REST's model and maps `not_found`, `metadata_store_error`, schema failure and internal error as C4 says — S1, S4, S5, S11, S25
- [x] The three editing tools answer through `detail_of` with the overlay of their REST twin, and their gates and writes are untouched — S13–S18
- [x] Counts, ACL counts and indexing state are best-effort — S9, S10, S12, S18
- [x] `get_collections_meta`, `CollectionDetailSchema`, `CollectionMetaMcpSchema` and their now-dead helpers are deleted; the four tool descriptions keep the data-not-instruction warning; the tool count in the `create_app` docstring is right — S19
- [x] The router's HTTP fetch and everything only it used are deleted, and its three construction sites updated — S20
- [x] The "S9 Collection info" row of [registry.py](../../../tests/parity/registry.py) names `CollectionsService.detail, CollectionsService.detail_of` and drops the pending REST claim and the `get_collections_meta` claim, pinned in [test_parity.py](../../../tests/parity/test_parity.py); detail field parity is added to [field_registry.py](../../../tests/parity/field_registry.py) and [field_parity.py](../../../tests/parity/field_parity.py)
- [x] [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py) covers `get_collection_info` (route) and `get_collection_meta` (MCP), banning `lookup_visible`, `get_acl_stats`, `is_valid_collection_name` and the list scope's names, allowing only the MCP tool's own-name string in `_schema_error("get_collection_meta")` (an explicit allowance, like roadmap S8's `_LIST_HELPER_ALLOWED`); [test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py) stays green with no new allowlist entry
- [x] Tests that pin changed behaviour are updated or deleted, never re-pinned. Deleted with the `GET` fallback: `test_detail_reads_null_source_and_status_without_a_store` in [test_be26_description_read_exposure.py](../../../tests/test_be26_description_read_exposure.py). MCP cleared description becomes `""`: [test_lcd_t9_manual_description_e2e.py](../../../tests/integration/test_lcd_t9_manual_description_e2e.py) line 152. Field parity: [test_field_parity.py](../../../tests/parity/test_field_parity.py).. Tool counts: [test_mcp_slice1_be3.py](../../../tests/integration/test_mcp_slice1_be3.py), [test_mcp_explain.py](../../../tests/server/test_mcp_explain.py), [test_mcp_update_collection.py](../../../tests/server/test_mcp_update_collection.py), [test_mcp_export.py](../../../tests/test_mcp_export.py), [test_readme_contract.py](../../../tests/test_readme_contract.py), [test_lcd_be32_mcp_description_tools.py](../../../tests/integration/test_lcd_be32_mcp_description_tools.py), [test_job_resume_cancel.py](../../../tests/smoke/test_job_resume_cancel.py) (smoke: not in CI, breaks silently). Removed tool or schema: [test_mcp.py](../../../tests/test_mcp.py), [test_mcp_schemas.py](../../../tests/test_mcp_schemas.py), [test_be26_description_read_exposure.py](../../../tests/test_be26_description_read_exposure.py), [test_mcp_error_responses.py](../../../tests/server/test_mcp_error_responses.py), [test_mcp_fail_closed.py](../../../tests/server/test_mcp_fail_closed.py), [test_mcp_namespace_propagation_be5.py](../../../tests/server/test_mcp_namespace_propagation_be5.py), [test_no_internal_error_leak_mcp.py](../../../tests/server/test_no_internal_error_leak_mcp.py), [test_mcp_description_tools.py](../../../tests/server/test_mcp_description_tools.py), [test_be26_mcp_description_fields.py](../../../tests/integration/test_be26_mcp_description_fields.py), [test_lcd_t5_first_description_e2e.py](../../../tests/integration/test_lcd_t5_first_description_e2e.py), [test_mcp_error_result_schema.py](../../../tests/integration/test_mcp_error_result_schema.py), [test_mcp_slice2_be7.py](../../../tests/integration/test_mcp_slice2_be7.py), [test_mcp_smoke_t1.py](../../../tests/integration/test_mcp_smoke_t1.py). Router: [test_router.py](../../../tests/test_router.py), [test_collection_meta.py](../../../tests/test_collection_meta.py), [test_routing_integration.py](../../../tests/integration/test_routing_integration.py), [test_http_multi_collection.py](../../../tests/integration/test_http_multi_collection.py), [test_route_service.py](../../../tests/services/test_route_service.py), [test_route_service_real_app.py](../../../tests/integration/test_route_service_real_app.py). Mocks of `pipeline.get_collection_meta` for these tools move to the store

---

## Tester #tester-role

**Scope:** the tester owns **e2e and manual** tests plus the project close-out. **Unit and integration** tests belong to the implementing dev.

E2e runs in-process with `make_real_app` ([conftest.py](../../../tests/integration/conftest.py)) and `cli_against_app` ([_cli_testclient_bridge.py](../../../tests/_cli_testclient_bridge.py)); [test_list_collections_e2e.py](../../../tests/integration/test_list_collections_e2e.py) already builds every kind of collection. Raw JSON-RPC helpers in [test_mcp_roundtrip_t2.py](../../../tests/integration/test_mcp_roundtrip_t2.py) serve the unknown-tool check. One new e2e file for this slice; no new smoke test.

**Allocation** — each scenario at the cheapest level that proves it

| Scenario | Cheapest level |
| ---------- | ---------------- |
| S1, S2, S3, S4, S9 | e2e |
| S13, S14, S15, S19 | e2e |
| S5, S6, S7, S8, S10, S11, S12 | integration |
| S19 (22 tools without a key store: `create_app` without one), S27 | unit |
| S16, S17, S18, S22, S23, S25 | integration |
| S24 | integration (existing route tests and OpenAPI snapshots) |
| S20, S21, S26 | unit |

**Manual** (checklist, roadmap definition of done item 8): a smoke run against a real installed server on all three interfaces, including one MCP edit by a real agent; the `collection info` rows are readable on a real terminal with a long path; the local smoke lane runs once because of the tool count; documentation sweep.

**Done when**

- [x] The e2e set passes — S1–S4, S9, S13–S15, S19
- [x] The existing `collection info` smoke assertions in [test_cli.py](../../../tests/smoke/test_cli.py) and [test_docker_cli.py](../../../tests/smoke/docker/test_docker_cli.py) stay green — no scenario
- [x] Manual checks pass, [BREAKING.md](../../../BREAKING.md) and its index row included: added and renamed MCP fields, `""` description, `+00:00` timestamps, live counts, the never-synced folder, the new error codes, the removed tool (replacement `list_collections`; the numeric summary has none), the tool count, the CLI output, the CLI error lines, the CLI name handling (`/` refused by `info`, `describe`, `set-description` and `clear-description`; an empty name newly refused by `info`), an invalid or over-long MCP name changing from `internal_error` to `not_found` (or a detail for a configured folder), and the Python API removals (`MultiCollectionRouter` `search_url`, `fetch_metadata` and `invalidate`, `CollectionsService.entry`, `CollectionDetailSchema`, `CollectionMetaMcpSchema`, `UNTRUSTED_DESCRIPTION_NOTE`)
- [x] Close-out: the tester writes the new ADR; the Documentation update list is worked through; roadmap S9 is ticked and its line rewritten in [roadmap.md](./roadmap.md); [learnings.md](../../../learnings.md) was read before the work and is updated as the root [CLAUDE.md](../../../CLAUDE.md) requires

---

## Documentation update

- [x] [09_collection_info-brief.md](./09_collection_info-brief.md) — *no change needed* (source brief)
- [x] [09_collection_info-team-plan.md](./09_collection_info-team-plan.md) — *new feature* (this file)
- [x] [roadmap.md](./roadmap.md) — *new feature* (roadmap S9 line: tool removed, no REST route; tick at close-out)
- [x] [BREAKING.md](../../../BREAKING.md) — *new feature* (the older roadmap S8 entry's "until roadmap slice S9" stays as history)
- [x] [03_breaking_changes_index.md](../../MigrationGuide/03_breaking_changes_index.md) — *new feature*
- [x] [990_documentation_index_and_contribution_guide.md](../../Architecture/990_documentation_index_and_contribution_guide.md) — *new feature* (row for the new ADR, number 21 expected; "superseded in part" on 04, 07 and 19)
- [x] [20_application_service_layer_with_enforced_boundaries_and_interface_parity.md](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) — *new feature* (roadmap S9 amendment: detail use case, MCP returns REST's model, new tool counts)
- [x] [04_multi_collection_router_with_centroid_preranking.md](../../ADRs/04_multi_collection_router_with_centroid_preranking.md) — *contradiction with code* (not edited; the new ADR supersedes item 1's fetch step)
- [x] [07_description_embedding_hybrid_routing.md](../../ADRs/07_description_embedding_hybrid_routing.md) — *contradiction with code* (not edited; the new ADR supersedes item 4)
- [x] [19_shared_llm_client_and_provider_based_collection_descriptions.md](../../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md) — *contradiction with code* (not edited; the new ADR supersedes its MCP schema label rule)
- [x] `Documentation/ADRs/21_*.md` (the new ADR) — *new feature* (tester close-out; supersedes ADR 04 item 1's fetch step, ADR 07 item 4 and ADR 19's label rule)
- [x] [100_system_architecture_overview.md](../../Architecture/100_system_architecture_overview.md) — *contradiction with code*
- [x] [120_services_and_integration_architecture.md](../../Architecture/120_services_and_integration_architecture.md) — *contradiction with code*
- [x] [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) — *contradiction with code* (`collection info`, MCP tools and count)
- [x] [50_ingestion_and_collections.md](../../UserManual/50_ingestion_and_collections.md) — *contradiction with code* (`collection info` output and `--json`, MCP edit answers)
- [x] [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md) — *contradiction with code* (tool rows, counts, error codes)
- [x] [publish_release_notes.sh](../../../scripts/publish_release_notes.sh), [publish_release_notes.py](../../../.github/scripts/publish_release_notes.py) — *no change needed* (published 26.5.0 release body: history)
- [x] [README.md](../../../README.md) — *new feature* (tool list, counts, the list-or-error tools)
- [x] [AGENTS.md](../../../AGENTS.md) — *new feature* (tool list and counts; `CollectionsService.entry`)
- [x] [CLAUDE.md](../../../CLAUDE.md) — *contradiction with code* (names `CollectionsService.entry`)
- [x] [200_testing_strategy.md](../../Architecture/200_testing_strategy.md) — *contradiction with code* (router metadata fetch)
- [x] [210_performance_and_scalability.md](../../Architecture/210_performance_and_scalability.md) — *contradiction with code* (`invalidate()`)
- [x] [530_technical_debt_refactoring_roadmap.md](../../Architecture/530_technical_debt_refactoring_roadmap.md) — *contradiction with code* (CON-2, `invalidate()`)
- [x] [80_capacity_and_performance.md](../../OperatorGuide/80_capacity_and_performance.md) — *contradiction with code* (router cache)
- [x] [55_chunk_metadata_and_enrichment.md](../../UserManual/55_chunk_metadata_and_enrichment.md) — *contradiction with code* (names `get_collections_meta`)
- [x] [01_threat_model.md](../../SecurityGuide/01_threat_model.md) — *contradiction with code* (says MCP collection schemas label `description`)
- [x] [110_component_catalog_and_layer_breakdown.md](../../Architecture/110_component_catalog_and_layer_breakdown.md) — *new feature*
- [x] [140_error_handling_strategy.md](../../Architecture/140_error_handling_strategy.md) — *new feature* (MCP `metadata_store_error` on the detail)
- [x] [520_api_design_and_contracts.md](../../Architecture/520_api_design_and_contracts.md) — *new feature*
- [x] [01_overview.md](../../DeveloperGuide/01_overview.md) — *new feature* (MCP validation schemas and count)
- [x] [06_error_handling.md](../../DeveloperGuide/06_error_handling.md) — *new feature*
- [x] [07_versioning_and_breaking_changes.md](../../DeveloperGuide/07_versioning_and_breaking_changes.md) — *new feature* (schema-validated tool count)
- [x] [tests/CLAUDE.md](../../../tests/CLAUDE.md) — *new feature* (parity and thinness coverage)
- [x] [learnings.md](../../../learnings.md) — *new feature* (read before work, update within its caps; drop the `_ROUTING_FIELDS` token from the "new column/kwarg" entry)
- [x] [03_rest_client_python.md](../../DeveloperGuide/03_rest_client_python.md) — *no change needed* (REST unchanged)
- [x] [130_data_architecture_and_persistence.md](../../Architecture/130_data_architecture_and_persistence.md) — *no change needed* (no schema change)
- [x] [CHANGELOG.md](../../../CHANGELOG.md) — *no change needed*

**Consulted (read-only)**

- [00_service_layer_foundation_brief.md](./00_service_layer_foundation_brief.md), [08_list_collections-team-plan.md](./08_list_collections-team-plan.md) — rules C1–C14 and the slice conventions
- [09_mcp_http_mount_and_namespace_propagation.md](../../ADRs/09_mcp_http_mount_and_namespace_propagation.md), [17_mcp_namespace_via_public_get_http_request.md](../../ADRs/17_mcp_namespace_via_public_get_http_request.md), [19_shared_llm_client_and_provider_based_collection_descriptions.md](../../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md) — constraints
- [20_wizard.md](../../UserManual/20_wizard.md), [40_running_the_server.md](../../UserManual/40_running_the_server.md), [140_running_with_docker.md](../../UserManual/140_running_with_docker.md) — mention `collection info` with no field list

---

## Open questions

None.

---

## References

- **Brief:** [09_collection_info-brief.md](./09_collection_info-brief.md)
- **Tasks:** [09_collection_info-tasks.md](./09_collection_info-tasks.md)
