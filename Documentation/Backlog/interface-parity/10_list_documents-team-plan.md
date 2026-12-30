---
id: 10-DOCS
feature: List documents on one shared service (REST, MCP, CLI)
brief: 10_list_documents-brief.md
purpose: MCP agents, operators and REST clients list every document they may see in a collection, with the same fields, order, pages and errors on every interface.
audience: Maintainers of archon-search and the coding agents that build roadmap slice S10 without memory of this discussion.
status: planned
roles: [frontend, backend, tester]
architecture: clean
---

# 10-DOCS · List documents on one shared service (REST, MCP, CLI) — Team Plan

**Story Points:** 20 — estimated 2026-12-30 with /estimate

**How to read this file**

- **Architecture approach:** Clean Architecture (default; no override skill was requested). **Layers:** Presentation · Use Cases · Interface Adapters · Entities · Frameworks & Drivers. In this repo (ADR 20): Use Cases are [services](../../../archon_search/services) plus [pipeline.py](../../../archon_search/pipeline.py); Interface Adapters are [server](../../../archon_search/server); Presentation is [cli](../../../archon_search/cli); Entities are [_types.py](../../../archon_search/_types.py) and [acl.py](../../../archon_search/acl.py); Frameworks & Drivers is [store.py](../../../archon_search/store.py).
- **Deployment:** client+server. The CLI is an HTTP client of REST (**Frontend**); REST and MCP are adapters in one server process (**Backend**).
- **Contracts** are TypeSpec `.tsp` files in [tsp_contract](../../../tsp_contract); the REST seam also has an emitted OpenAPI file.
- **Role tags** (`#frontend-role`, `#backend-role`, `#tester-role`) mark each role-owned section. IDs (`S#`, `C#`) are the traceability thread; "roadmap S10" is this slice in the [roadmap](./roadmap.md), while `S#` in this file means a scenario.
- **Tasks** are not in this file — task breakdown is a separate downstream step.
- **Rule:** change a contract only by team agreement.

---

## Background

The document list drops documents. [store.py](../../../archon_search/store.py) `SearchStore.list_documents` reads only the first `limit * 50` chunk rows, so with 500 documents of 10 chunks and the default page size the total says 500 and paging reaches 250; chunk counts, scopes and the next-page marker are wrong with it. It orders by document ID (a hash) and uses that ID as the marker. The REST route and the MCP tool each call `SearchPipeline.list_documents` directly, with no service. MCP returns a bare list with no next-page marker and no total, defaults to 100 items and silently clamps the limit to 0–1000, falls back to a default collection and answers an empty list for a collection that does not exist. The CLI has no command.

---

## Goal

REST, MCP and the CLI list every document the caller may see, with the same fields, order, page rules and errors, from one code path. Walking all pages yields exactly `total` documents.

---

## Scope

### In Scope

- One shared implementation of the document list in the service layer for REST and MCP; the CLI stays an HTTP client of REST.
- Every visible document is listed, with a correct chunk count, whatever the collection size.
- Order by file path on every interface.
- MCP `list_documents` answers like REST: items, next-page marker and total.
- MCP follows REST's page size: 50 by default, 1 to 200, anything else is a validation error.
- MCP requires the collection name; an unknown collection is "not found".
- New CLI command `archon-search document list <name>` with `--limit`, `--cursor` and `--json`, behaving like `jobs list` (count line, next-page hint, empty message).
- [BREAKING.md](../../../BREAKING.md), API and user docs, [README.md](../../../README.md), parity registry and the roadmap line.

### Out of Scope

- Deleting documents from REST or CLI: roadmap S11.
- Filtering or searching the list by path or scope.
- A choice of sort order: one order keeps the next-page marker simple.
- Fetching all pages in one CLI call: `jobs list` does not do it either.

---

## Acceptance criteria

- Walking all pages yields every document with at least one visible chunk exactly once, and their number equals `total`, however many chunks the documents have.
- REST, MCP and `document list --json` return the same items (`doc_id`, `source_path`, `chunk_count`, `indexed_at`, `scopes`), in the same order, with the same `next_cursor` and `total`, for the same collection, caller and request.
- Items are ordered by stored file path, with the document ID as tie-break.
- The page size is 50 by default and 1 to 200; anything else is a validation error on every interface.
- An unknown collection, another namespace's collection and an invalid or over-long name are "not found". Exception: a default-namespace configured folder with such a derived name lists as empty.
- A configured folder that was never synced lists as empty (total 0) in the default namespace and is "not found" from any other.
- Documents and chunks hidden from the caller are not listed and not counted.
- The next-page marker is one opaque token that pastes into a shell without quoting; an unrecognised one, a marker issued before this change included, is a validation error.
- Unreadable collection data is an error (`metadata_store_error`), never an empty list.
- `archon-search document list <name>` takes `--limit`, `--cursor` and `--json`, shows a count line, a next-page hint and an empty message, and removes terminal control characters from paths and scopes.
- The existing 5,001-document, 5-second page check keeps passing.

---

## What does NOT change

- The REST success body: field names and types of `DocumentListResponse` and `DocumentInfoItem`, the route, the `limit` bounds and FastAPI's list-shaped `422` for them (the route's declared `422` schema does change, see What changes).
- The chunk ACL rule (`is_acl_allowed`, one rule for search and listing) and support for tables without `acl` or `scopes` columns.
- Which collections a caller sees: the roadmap S8 visibility rule; no admin key is needed.
- A marker whose document was deleted resumes after its position.
- Expired but not yet swept chunks are listed and counted, as today.
- No store schema, metadata column, config or data-file change, and no migration.
- MCP `delete_document` and its default-collection fallback (roadmap S11); the other tools that take an optional `collection`.
- The MCP tool name `list_documents`, its parameter name `collection` and the tool count.

---

## Known limitations / accepted trade-offs

- Every page reads the whole collection: path, indexing time, scopes and ACL of every chunk. Counting the total already reads every chunk today, but the columns are wider now, and the cost grows with chunks, not with page size.
- Pages are not a snapshot: documents added or removed between two calls can be missed or counted differently.
- `total` counts documents visible to the caller; the `doc_count` of `collection info` is not ACL-filtered, so the two can differ for a restricted caller.
- The CLI keeps httpx's 5-second default timeout, as `jobs list` does; a very large collection could exceed it and print the connection-error line.
- A collection re-created by another namespace after the store's ownership check and before its scan is not detected (the same kind of window roadmap S9 accepts for counts).
- The marker carries a file path, so it grows with the path. Ingest sets no path length cap (inline `documents[].source_path`), so an extreme path can exceed a URL limit of the server or a proxy.
- A limit out of range reads differently on REST (FastAPI's list body) and MCP (the service text), as for jobs. A missing `collection` or a non-integer `limit` over MCP is refused by FastMCP's own argument validation, without a `validation_error` code.
- A document whose chunks carry different stored paths (possible after an import) shows the smallest one.

---

## Approach & architecture

A new transport-free `DocumentsService` in the Use Cases layer owns the list: visibility, order, marker, page and total. The store returns every visible document from one scan and stops paging. REST and MCP become adapters that render the service result through REST's existing `DocumentListResponse`; the CLI is a new REST client command.

### Architecture

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  MAIN["CLI main group *(mod)*"]
  CLI["CLI document list *(new)*"]
  COLL["CLI collection commands *(mod)*"]
  HELP["CLI shared helpers *(mod)*"]
  REST["REST documents route *(mod)*"]
  MCP["MCP list_documents *(mod)*"]
  SCH["schemas.py list render *(mod)*"]
  FAC["services container *(mod)*"]
  JOBS["jobs_command.py *(mod)*"]
  LIM["list_limits.py *(new)*"]
  SVC["DocumentsService *(new)*"]
  VIS["lookup_visible"]
  STORE["SearchStore.list_documents *(mod)*"]
  PIPE["SearchPipeline.list_documents *(rm)*"]
  CNT["SearchStore.count_visible_documents *(rm)*"]
  DIS["DocumentInfoSchema *(rm)*"]

  MAIN --> CLI
  CLI --> HELP
  COLL --> HELP
  CLI --> REST
  REST --> FAC
  REST --> SVC
  REST --> SCH
  MCP --> FAC
  MCP --> SVC
  MCP --> SCH
  FAC --> SVC
  SVC --> LIM
  JOBS --> LIM
  MCP --> LIM
  SVC --> VIS
  SVC --> STORE
  REST -.-> PIPE
  MCP -.-> PIPE
  PIPE -.-> STORE
  STORE -.-> CNT
  MCP -.-> DIS

  class CLI,SVC,LIM newNode;
  class MAIN,COLL,HELP,REST,MCP,SCH,FAC,STORE,JOBS modNode;
  class PIPE,CNT,DIS rmNode;
```

*Scope limited to change neighbourhood: the affected area has about 30 components; only changed nodes and `lookup_visible` are shown.*

| Component | Change | Why |
| --- | --- | --- |
| `DocumentsService` in `archon_search/services/documents_service.py` | new | The one place documents are listed; roadmap S11's delete joins it |
| CLI `document` group with `list`, in `archon_search/cli/document.py` | new | The missing interface |
| [cli/main.py](../../../archon_search/cli/main.py) | modified | Registers the `document` group |
| [cli/_helpers.py](../../../archon_search/cli/_helpers.py), [cli/collection.py](../../../archon_search/cli/collection.py) | modified | `_collection_segment` moves to the helpers: a CLI module may import no other CLI module |
| REST documents route | modified | Calls the service; gains `422` for a bad marker and `503` |
| MCP `list_documents` | modified | Object answer, required `collection`, service limits and errors |
| `server/schemas.py` | modified | One render of the service outcome into `DocumentListResponse`, used by REST and MCP; the route's `422` entry; the `total` docstring |
| `archon_search/services/list_limits.py` | new | The neutral home of the page-size default, minimum, maximum, out-of-range text and range check, for jobs and documents |
| [services/jobs_command.py](../../../archon_search/services/jobs_command.py) | modified | Its limit constants, text and range check move to `list_limits.py`; every importer follows |
| [services/container.py](../../../archon_search/services/container.py) | modified | `build_documents_service` and `build_documents_service_from_state` |
| `SearchStore.list_documents` | modified | One uncapped scan returning every visible document; ownership check and read errors |
| `SearchPipeline.list_documents` | removed | Its only callers were the two adapters |
| `SearchStore.count_visible_documents` | removed | The total comes from the same scan; `_chunk_acl_rows` stays for `get_chunk_visibility` |
| `DocumentInfoSchema` | removed | MCP returns REST's model |

**Layer map (and role mapping)**

| Layer | Role | Components |
| --- | --- | --- |
| Presentation | **Frontend** (CLI) | `cli/document.py` (new), [_helpers.py](../../../archon_search/cli/_helpers.py), [collection.py](../../../archon_search/cli/collection.py), [main.py](../../../archon_search/cli/main.py) |
| Use Cases | Backend | `services/documents_service.py` (new), `services/list_limits.py` (new), [jobs_command.py](../../../archon_search/services/jobs_command.py), [collections_service.py](../../../archon_search/services/collections_service.py) `lookup_visible` (unchanged), [sync.py](../../../archon_search/sync.py) `configured_collection_paths` (unchanged), [container.py](../../../archon_search/services/container.py), [pipeline.py](../../../archon_search/pipeline.py) (method removed) |
| Interface Adapters | Backend | [routes_collections.py](../../../archon_search/server/routes_collections.py), [mcp.py](../../../archon_search/server/mcp.py), [mcp_schemas.py](../../../archon_search/server/mcp_schemas.py), [schemas.py](../../../archon_search/server/schemas.py) |
| Entities | Backend | `DocumentInfo` in [_types.py](../../../archon_search/_types.py), [acl.py](../../../archon_search/acl.py) (no behaviour change; only the `ChunkVisibility` docstring in `acl.py`) |
| Frameworks & Drivers | Backend | [store.py](../../../archon_search/store.py) |

**What changes**

- `DocumentsService.list(command, caller)` runs in a fixed order: check `limit`, decode the marker, resolve visibility with `lookup_visible` over `configured_collection_paths`, then read. It answers "not visible" as `None`, a visible collection without a metadata row as an empty page with no chunk-table read (`SearchStore.list_documents` is not called), and otherwise sorts, cuts the page after the marker's position and counts; the service alone owns the order (the store returns documents unsorted), and it runs the sort and the page cut off the event loop through `asyncio.to_thread`. It returns a declared `DocumentsListOutcome` holding `DocumentInfo` items, not a wire model.
- [store.py](../../../archon_search/store.py): `list_documents(collection, namespace)` returns `DocumentInfo` items. It opens the table through `_open_chunk_table_for_read` with `include_restricted=True` (it applies the chunk ACL itself) and reads the schema for the `acl` and `scopes` columns, both inside `_translate_read_errors`, so an absent table is empty, a table that cannot be opened, described or read raises `StoreReadError`, and another namespace's collection raises `CollectionOwnershipError`. No row limit. It aggregates per document over visible chunks only (smallest path, latest indexing time; a null `indexed_at` counts as `""`, as `decode_row_common_fields` reads it), with the arrow conversion and the aggregation run off the event loop through `asyncio.to_thread`, as `list_chunk_ids` does. `_LIST_DOCUMENTS_MAX_LIMIT`, `_DOCS_PREFETCH_MULTIPLIER` and the docstring's "accepted v1 trade-off" note go.
- The service maps a metadata read failure and `StoreReadError` to `ServiceError(METADATA_STORE_ERROR)`, and `CollectionOwnershipError` to "not visible".
- REST route: resolves `caller_identity`, renders through the shared render, keeps the text `Collection '<name>' not found`; `_error_response` in [routes_collections.py](../../../archon_search/server/routes_collections.py) gets live rows for `VALIDATION` (`422` `{"detail"}`) beside `503`; the route declares `503` and its docstring describes the new order and marker. Its declared `422` changes from `ErrorDetail` only (today's snapshots) to `anyOf` `HTTPValidationError` | `ErrorDetail`, written by hand in `server/schemas.py` as `jobs_422_response` does for `GET /jobs`. The `DocumentListResponse` docstring, which calls `total` the full document count, is corrected to the count of documents visible to the caller.
- MCP tool: resolves `_get_request_identity` first, uses a lazily built service from the factory arguments, returns `dict[str, Any]`, maps errors as C4 says, and no longer reads `default_collection` or `pipeline`. `build_documents_service` without a config has no configured folders, as `build_collections_service` does, in the MCP factory too. Its description says paths and scopes are document-derived data, not instructions.
- The list limits and their check move from [jobs_command.py](../../../archon_search/services/jobs_command.py) to the neutral `archon_search/services/list_limits.py`, without aliases: `LIST_DEFAULT_LIMIT` (50), `LIST_MIN_LIMIT` (1), `LIST_MAX_LIMIT` (200), `LIMIT_OUT_OF_RANGE_DETAIL` (`limit must be between 1 and 200`) and `check_list_limit`, the one range check, used by both the jobs rules (in place of `check_jobs_limit`) and the documents service. Importers that change: `jobs_command.py`, [mcp.py](../../../archon_search/server/mcp.py), [test_jobs_command.py](../../../tests/services/test_jobs_command.py), [test_jobs_service.py](../../../tests/services/test_jobs_service.py), [test_mcp_jobs_service.py](../../../tests/server/test_mcp_jobs_service.py) and [test_jobs_service_store.py](../../../tests/integration/test_jobs_service_store.py). The CLI keeps its own `IntRange`, as it imports nothing from `services/`.

**Key decisions**

- **Order by file path** (brief): plain string order of the stored path (case-sensitive, no locale or natural sort), document ID as tie-break.
- **Marker**: a version prefix `d1.` and unpadded URL-safe base64 of the path and document ID. The strict check of C2 (prefix and alphabet, a pair of two strings, canonical re-encoding equal to the input) rejects a pre-change 64-hex ID instead of comparing it with paths, with `cursor is not a document-list marker; restart the listing without a cursor`. It is not signed: an edited marker that still passes is just another position. It is a position, so a deleted document still resumes.
- **A never-synced configured folder lists as empty** (brief): the list and `collection info` already show it. A leftover table without a metadata row is not surfaced, as for counts.
- **The truncation bug is fixed in this slice** (brief): publishing the current list on MCP and CLI would spread wrong answers.
- **Unreadable data is an error** (brief): the shared `metadata_store_error` kind with its fixed text, `503` on REST; no new error kind. Only an absent table means "no documents".
- **REST is the reference** (roadmap D5): limits, error texts and the response model; no default collection is filled in.
- **"Not visible" is a result, not an error** (ADR 21): `ServiceErrorKind.NOT_FOUND` has the fixed text "collection not found".
- **A new service, not a `CollectionsService` method**: one service class per feature group (Brief 00 C2), and the CLI group is `document`.
- **CLI command is `document list`** (brief): roadmap S11 adds `document delete` beside it.

### Actors & Use Cases

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  AG["MCP agent"]
  OP["Operator"]
  RC["REST client"]
  UC1(["List documents over MCP *(mod)*"])
  UC2(["List documents via CLI *(new)*"])
  UC3(["List documents over REST *(mod)*"])
  UC4(["Walk all pages with the marker *(mod)*"])
  UC5(["Delete a document over MCP"])

  AG --> UC1
  AG --> UC5
  OP --> UC2
  RC --> UC3
  UC1 --> UC4
  UC2 --> UC4
  UC3 --> UC4

  class UC2 newNode;
  class UC1,UC3,UC4 modNode;
```

### Flows

#### User Flow

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;

  A["Pick a collection"]
  B["Ask for its documents *(mod)*"]
  C["Read a page ordered by path, with the total *(mod)*"]
  D{"next-page marker?"}
  E["Pass the marker back *(mod)*"]
  F["Find the file or its document ID"]

  A --> B
  B --> C
  C --> D
  D -- yes --> E
  E --> C
  D -- no --> F

  class B,C,E modNode;
```

#### Data Flow

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;

  CLI["CLI document list *(new)*"]
  REST["REST route *(mod)*"]
  MCP["MCP tool *(mod)*"]
  SVC["DocumentsService *(new)*"]
  CFG["configured folders"]
  META["metadata rows"]
  STORE["SearchStore *(mod)*"]
  CH["chunk table"]

  CLI -- "GET /collections/{name}/documents" --> REST
  REST -- "command and caller" --> SVC
  MCP -- "command and caller" --> SVC
  CFG -- "configured names" --> SVC
  META -- "row and visibility" --> SVC
  CH -- "one scan of every chunk" --> STORE
  STORE -- "all visible documents" --> SVC
  SVC -- "page, marker, total" --> REST
  SVC -- "page, marker, total" --> MCP

  class CLI,SVC newNode;
  class REST,MCP,STORE modNode;
```

#### Sequence

*Skipped: the data flow diagram already captures the whole interaction; the order of the checks is in What changes.*

### Prior decisions

| Decision | Rationale | Constraint |
| --- | --- | --- |
| [ADR 20](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md): one implementation per feature in `services/`; adapters are thin; boundaries, parity and thinness enforced by test | Per-interface implementations drifted | The service imports no `server`, `cli` or transport framework; the CLI imports only `cli/_helpers` among CLI modules; no `str(exc)` on the wire; the allowlist only shrinks; roadmap S10 appends a dated amendment to ADR 20. This is an explicit exception to the root `CLAUDE.md` rule "never edit an accepted one": ADR 20 itself says "later changes are recorded as dated entries in an Amendments section of this ADR, as ADR 19 does, not by editing the text above" (Negative / Tradeoffs) |
| ADR 20 amendments, errors and container: `ServiceError`, one `_error_response` table per REST module, factories per request (REST) and lazy (MCP) | One error vocabulary; state swapped on `app.state` is seen | Use the existing `validation` and `metadata_store_error` kinds; add container factories |
| ADR 20 amendment, jobs list: command with rules in a fixed order, `items`/`next_cursor`/`total`, shared render for MCP, no echo of a rejected value | One shape for REST, MCP and CLI `--json` | Same command, outcome and render shape for documents |
| ADR 20 amendment, collections: `lookup_visible` and `configured_collection_paths` each have one home | List and detail must not disagree | No visibility or namespace logic of its own |
| [ADR 21](../../ADRs/21_one_collection_detail_and_one_way_to_list_collections.md): MCP renders REST's model; "not visible" is a result; document-derived text is labelled as data in tool descriptions | Fixed `NOT_FOUND` text; response models are shared with REST | Service returns `None`; adapters word the text; the tool description carries the warning |
| [ADR 09](../../ADRs/09_mcp_http_mount_and_namespace_propagation.md): MCP in the same app, caller resolved per request | MCP sees the same tenant as REST | Pass the request identity on every call |
| [ADR 17](../../ADRs/17_mcp_namespace_via_public_get_http_request.md): identity via public `get_http_request`, missing identity refused | Never serve an unidentified call | No default-namespace fallback; refuse before the service |
| [ADR 01](../../ADRs/01_lancedb_as_local_vector_store.md): one LanceDB table per collection, owned by `SearchStore` | Zero deployment | Aggregation stays in the store over the chunk table; no document table or index |

### Contradictions

**Code vs. docs**

| Contradiction | Code says | Doc says | Owner |
| --- | --- | --- | --- |
| Truncated list | Pages cover only the first `limit * 50` chunk rows | [600](../../Architecture/600_api_reference_or_public_interface.md): cursor-paginated list of the collection's documents | code is the issue |
| `total` | Counts documents visible to the caller | [600](../../Architecture/600_api_reference_or_public_interface.md): the full document count; [110](../../Architecture/110_component_catalog_and_layer_breakdown.md): from `count_documents`, namespace filtering only in the pipeline | doc needs updating |
| REST route | `GET /collections/{name}/documents` exists | [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md): `list_documents` is MCP-only, "REST has no per-document routes" | doc needs updating |
| Known-limitation reference | The `list_documents` docstring calls the window an accepted trade-off documented under known limitations | No Architecture or user document describes it | code is the issue |

*Action:* each file is in Documentation update; the docstring goes with the method.

**Brief vs. reality**

The brief's own decisions or the code already answer each.

| Contradiction | Brief assumes | Reality | Owner |
| --- | --- | --- | --- |
| Invalid names over REST | An invalid or over-long name is "not found" | The documents route passes it to `get_collection_meta`, which raises an unhandled `ValueError` (`500`); `lookup_visible` fixes it | code is the issue (the brief's rule applies) |
| "Today the list answers empty" for unreadable data | Every read failure reads as empty | Only a failed open or schema read does; a failed row query already errors | code is the issue (all become `metadata_store_error`) |

---

## Contracts / seams

Logical, not code. TypeSpec 1.17.0: internal, MCP and CLI seams are core-construct files (compiled with `--no-emit`); REST is a TypeSpec HTTP service with an emitted OpenAPI file.

**C1 — Document page**  *(wire shape of every interface)* — [10_list_documents-c1-document-page.tsp](../../../tsp_contract/10_list_documents-c1-document-page.tsp)
The five item fields, `next_cursor` and `total`; the order, and how path, time, counts and scopes are taken from a document's visible chunks.

**C2 — List use case and store read**  *(Interface Adapters ↔ Use Cases ↔ Frameworks & Drivers)* — [10_list_documents-c2-documents-service.tsp](../../../tsp_contract/10_list_documents-c2-documents-service.tsp)
`list(command, caller)` answers a `DocumentsListOutcome` or "not visible" and raises the validation or metadata-store error; the store returns every visible `DocumentInfo` or raises a read or ownership error.

**C3 — REST documents route**  *(client ↔ server)* — [10_list_documents-c3-rest-documents.tsp](../../../tsp_contract/10_list_documents-c3-rest-documents.tsp), [openapi.yaml](../../../tsp_contract/10_list_documents-c3-rest-documents.openapi.yaml)
`200`, `401`, `404`, `422` (`HTTPValidationError` or `ErrorDetail`), `503`; what C5 consumes and what C4 must match.

**C4 — MCP `list_documents`**  *(client ↔ server over MCP)* — [10_list_documents-c4-mcp-list-documents-tool.tsp](../../../tsp_contract/10_list_documents-c4-mcp-list-documents-tool.tsp)
Arguments, the page or a coded in-band error, identity refusal.

**C5 — CLI `document list`**  *(Presentation ↔ REST)* — [10_list_documents-c5-cli-document-list.tsp](../../../tsp_contract/10_list_documents-c5-cli-document-list.tsp)
Name encoding and refusal, options, text layout, `--json`, exit codes and streams.

---

## Data

No schema change and no migration. A document is not stored: it is the chunks of one `doc_id`, grouped per request. The marker is not persisted, so old markers are rejected rather than migrated.

```mermaid
erDiagram
  meta["_archon_collection_meta"] {
    string name
    string namespace
  }
  chunks["chunk table per collection"] {
    string doc_id
    string chunk_id
    string source_path
    string indexed_at
    list scopes
    list acl
  }

  meta ||--o| chunks : "names"
```

**Migration notes**

- None.

**Entity model changes**

- None. `DocumentInfo` keeps its five fields; the service adds only its command and outcome types.

---

## Scenarios #tester-role

"All three" means REST `GET /collections/{name}/documents`, MCP `list_documents` and `archon-search document list`.

| id | Scenario (Given / When / Then) |
| --- | --- |
| **S1** | **Given** a collection whose documents have many chunks, far more than 50 per page slot · **When** all pages are walked on each of all three · **Then** every document appears exactly once with its full chunk count, and their number equals `total` |
| **S2** | **Given** one collection and caller · **When** the same page is asked on all three · **Then** items, the five fields, order, `next_cursor` and `total` are equal (`--json` for the CLI) |
| **S3** | **Given** files ingested through the real ingest · **When** listed · **Then** each shows its document ID, path, chunk count, indexing time and scopes |
| **S4** | **Given** documents whose ID order differs from their path order · **When** pages are walked · **Then** they come in stored-path order |
| **S5** | **Given** more than 50 documents · **When** no limit, limit 1 and limit 200 are used · **Then** 50 by default, and 1 and 200 are accepted |
| **S6** | **Given** limit 0 or 201 · **When** listed · **Then** REST `422`, MCP `validation_error`, CLI usage error with exit 2 and no request |
| **S7** | **Given** an MCP call without `collection` · **When** it runs · **Then** it is refused and no default collection is listed |
| **S8** | **Given** an unknown collection or another namespace's · **When** listed · **Then** REST `404`, MCP `not_found`, CLI "not found" and exit 1 |
| **S9** | **Given** an invalid or over-long name that no configured folder has · **When** listed · **Then** "not found" (not `500`), with no store read for that name |
| **S10** | **Given** a default-namespace configured folder, never synced, whose derived name is invalid or over 64 characters · **When** listed · **Then** an empty page |
| **S11** | **Given** a configured folder never synced, default namespace, with or without a leftover table of its name · **When** listed · **Then** empty page, total 0, no chunk read; the CLI prints `No documents found.` and exits 0 |
| **S12** | **Given** the same folder seen from another namespace · **When** listed · **Then** "not found" |
| **S13** | **Given** a stored collection with no chunk table or no rows · **When** listed · **Then** empty page, total 0 |
| **S14** | **Given** documents fully hidden and partly hidden from the caller by chunk ACL · **When** all pages are walked · **Then** fully hidden ones are absent from items and total, and counts and scopes of the others cover visible chunks only |
| **S15** | **Given** a marker whose document was deleted · **When** the next page is asked · **Then** it starts after that position, without an error |
| **S16** | **Given** documents added or removed between two page calls · **When** paging continues · **Then** the later page reflects the new state and its `total`, without an error |
| **S17** | **Given** two documents with the same stored path · **When** walked with limit 1 · **Then** both are listed once, neither skipped nor repeated |
| **S18** | **Given** paths with spaces, quotes, non-ASCII text or great length · **When** a next page exists · **Then** the marker is one token of `A-Z a-z 0-9 . _ -`, and the value on the CLI's `Next page:` line pasted back unquoted returns the next page |
| **S19** | **Given** a marker the check of C2 refuses (empty, garbage, a wrong prefix or character, not a pair of two strings, a non-canonical encoding, a lone surrogate, deeply nested, or a pre-change 64-hex document ID) · **When** listed · **Then** REST `422` `{"detail"}`, MCP `validation_error`, CLI one error line and exit 1; the value is not echoed |
| **S20** | **Given** a marker past the last document while documents remain · **When** listed · **Then** an empty page, the current `total`, no next marker; the CLI shows `Showing 0 of T documents.` |
| **S21** | **Given** control characters or line breaks in a path or scope · **When** the CLI prints text · **Then** each document stays on one row with no terminal escape; `--json` output holds no raw control character |
| **S22** | **Given** a listable collection · **When** `document list`, then with `--json` · **Then** text shows rows, `Showing N of T documents.` and a `Next page: --cursor` line only when more exist; `--json` prints only the REST body |
| **S23** | **Given** a rejected key, an unreachable server, a non-200 or a body of the wrong shape · **When** `document list`, with or without `--json` · **Then** one clean line on stderr, exit 1, no traceback |
| **S24** | **Given** a name holding `/`, `?`, `#` or only dots, or an empty name · **When** `document list` · **Then** it never shows another collection or route: `/` and empty are refused before any request, the others are "not found" |
| **S25** | **Given** unreadable collection metadata · **When** listed · **Then** REST `503`, MCP `metadata_store_error`, CLI exit 1 |
| **S26** | **Given** a chunk table that exists but cannot be opened, described or read · **When** listed · **Then** the same error as S25, never an empty list |
| **S27** | **Given** a collection re-created by another namespace between the service's metadata read and the store's ownership check · **When** listed · **Then** "not found" and none of its documents |
| **S28** | **Given** no valid key or no request identity · **When** REST or MCP is called · **Then** it is refused and nothing is read |
| **S29** | **Given** the upgraded server · **When** an agent lists tools · **Then** `list_documents` advertises an object result, its description calls paths and scopes data, and the tool count is unchanged |
| **S30** | **Given** 5,001 documents · **When** a page is read · **Then** it answers in under 5 seconds from one scan of the chunk table |
| **S31** | **Given** a table from before the `scopes` or `acl` columns · **When** listed · **Then** all documents show, with empty `scopes` where the column is missing |
| **S32** | **Given** one document whose chunks carry different stored paths · **When** walked · **Then** it appears once, under the smallest path, at the same position on every call |
| **S33** | **Given** an existing REST client · **When** it reads a page · **Then** the body has the same field names and types, and both OpenAPI snapshots differ only in the documented `503`, the `422` entry (schema now `HTTPValidationError` or `ErrorDetail`, with its own description), the route description and the `DocumentListResponse` description |
| **S34** | **Given** a response that fails schema validation or an unexpected failure · **When** the MCP tool runs · **Then** `schema_validation_error` or `internal_error` with no internal detail |
| **S35** | **Given** chunks past their expiry that no sweep has removed yet · **When** listed · **Then** their documents are listed and the chunks are counted |

---

## Frontend — Presentation (CLI) #frontend-role

**Scope:** the new `document` group with `list <name>` in `archon_search/cli/document.py`, per C5, modelled on [jobs_cmd.py](../../../archon_search/cli/jobs_cmd.py) `list_cmd`: options, envelope check before printing (`doc_id`, `source_path` and `indexed_at` strings, `scopes` a list of strings, `chunk_count` an integer and not a bool), `_echo_json`, `_error_message`, `_clean` on every server string, `_given` for the query. Move `_collection_segment` from [collection.py](../../../archon_search/cli/collection.py) to [_helpers.py](../../../archon_search/cli/_helpers.py) and call it with `not_found="Collection"`; register the group in [main.py](../../../archon_search/cli/main.py); add the command's error path to the `_clean` docstring. The CLI imports nothing from `services/` or `server/` and never parses the marker. Writes its unit and integration tests.
**Owns layer:** Presentation.

**Done when**

- [ ] `document list <name>` sends one request with `limit` (default 50, `IntRange(1, 200)`) and the given `cursor`, and prints the rows, count line and next-page hint — S5, S6, S18, S22
- [ ] Columns are full document ID, chunk count, indexing time cut to seconds, and the path never cut, followed by the scopes when there are any — S3, S22
- [ ] `total` 0 with no items prints `No documents found.`; an empty page with `total` above 0 prints the header and `Showing 0 of T documents.` — S11, S20
- [ ] `--json` prints the REST body as the only stdout, with the same exit codes as text mode — S2, S22
- [ ] Every server string in text mode is cleaned of control characters — S21
- [ ] The name is one encoded path segment; empty and `/` names are refused before any request; `404` prints `Collection '<name>' not found.`; `collection info` and the description commands behave as before after the helper move — S8, S24
- [ ] Every failure prints one cleaned line and exits 1, with no traceback — S19, S23, S25
- [ ] [test_main.py](../../../tests/cli/test_main.py) lists the new group; [test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py) stays green with no new allowlist entry

---

## Backend — Entities · Use Cases · Adapters · Frameworks (Python) #backend-role

**Scope:** the service, the store read, the render, the REST and MCP adapters, the dead-code removal, parity and guards. Writes both unit and integration tests for its tasks, starting with characterization tests of the behaviour that stays (ACL filtering, deleted-marker resume, REST limit errors), and a failing many-chunk walk that shows the truncation.
**Owns layers:** Entities, Use Cases, Interface Adapters, Frameworks & Drivers.

**Done when**

- [ ] `SearchStore.list_documents` returns every visible document from one uncapped read, with counts, scopes, smallest path and latest time over visible chunks — S1, S14, S30, S31, S32
- [ ] An absent table is empty; any other read failure raises; ownership is checked — S13, S26, S27
- [ ] A store spy shows one chunk-table scan per page and no chunk-table read for a never-synced folder; expired but unswept chunks are listed and counted — S11, S30, S35
- [ ] The marker round trip runs in integration through `cli_against_app`; its character set is unit-tested — S18
- [ ] `DocumentsService.list` is the only place of ordering, marker, page, total and visibility, and its limit check is the only server-side range check behind MCP (REST keeps its `Query(ge=1, le=200)` bounds) — S4, S5, S6, S9–S12, S15–S20
- [ ] Failures become the existing `ServiceError` kinds; nothing is ever answered as an empty page on failure — S25, S26, S27
- [ ] The REST route only builds the command, calls the service and renders; it declares `503`; `_error_response` answers the marker error `422`; both [server](../../../tests/server/openapi_snapshot.json) and [contract](../../../tests/contract/openapi_snapshot.json) snapshots are regenerated — S8, S19, S25, S28, S33
- [ ] MCP `list_documents` requires `collection`, answers the page or C4's coded errors through the shared render, refuses an unresolved caller and warns that paths and scopes are data — S2, S7, S28, S29, S34
- [ ] `SearchPipeline.list_documents`, `SearchStore.count_visible_documents`, `DocumentInfoSchema` and the two window constants are gone
- [ ] The `get_chunk_visibility` and `ChunkVisibility` ([acl.py](../../../archon_search/acl.py)) docstrings are fixed (both name the document list; only graph callers use them), and so is the `count_documents` docstring, which compares itself with `list_documents`
- [ ] The limits and `check_list_limit` live only in `services/list_limits.py`; jobs and documents both use them, no `JOBS_*_LIMIT` name or `check_jobs_limit` remains, and the jobs tests pass with the new imports — S5, S6
- [ ] The "S10 List documents" row of [registry.py](../../../tests/parity/registry.py) names `DocumentsService.list`, claims `document list` and drops its pending waiver, pinned in [test_parity.py](../../../tests/parity/test_parity.py); request and response field parity is added to [field_registry.py](../../../tests/parity/field_registry.py) and [field_parity.py](../../../tests/parity/field_parity.py)
- [ ] [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py) covers `list_collection_documents` and MCP `list_documents`, banning store reads, metadata reads, visibility, name validation and default-namespace or default-collection names (the tool's own-name string allowed, as for roadmap S9)
- [ ] Tests that pin changed behaviour are updated or deleted in the same commit, never re-pinned. Old store signature, ID order or ID marker: [test_store.py](../../../tests/test_store.py), [test_store_acl.py](../../../tests/test_store_acl.py) (its visibility and pre-ACL tests list a default-owned collection as `team-a` or `team-b`, which the ownership check now refuses: seed the rows under the caller's namespace, not only call the new signature), [test_e2a_be1_store_schema.py](../../../tests/test_e2a_be1_store_schema.py), [test_pipeline_ingest.py](../../../tests/pipeline/test_pipeline_ingest.py), [test_pipeline_search.py](../../../tests/pipeline/test_pipeline_search.py), [test_pipeline_ingest_limits.py](../../../tests/pipeline/test_pipeline_ingest_limits.py), [test_e0c_t2_list_documents_e2e.py](../../../tests/integration/test_e0c_t2_list_documents_e2e.py), [test_e0c_be6_list_documents_endpoint.py](../../../tests/integration/test_e0c_be6_list_documents_endpoint.py), [test_acl_hidden_documents_and_graph.py](../../../tests/integration/test_acl_hidden_documents_and_graph.py) (`test_documents_list_pagination_is_stable_over_hidden_documents` expects document-ID order). MCP list shape, mocks or default collection: [test_acl_hidden_documents_and_graph.py](../../../tests/integration/test_acl_hidden_documents_and_graph.py), [test_mcp.py](../../../tests/test_mcp.py), [test_mcp_schemas.py](../../../tests/test_mcp_schemas.py), [test_e2a_be12_mcp_scope_filter.py](../../../tests/test_e2a_be12_mcp_scope_filter.py), [test_mcp_error_responses.py](../../../tests/server/test_mcp_error_responses.py), [test_mcp_fail_closed.py](../../../tests/server/test_mcp_fail_closed.py), [test_mcp_namespace_propagation_be5.py](../../../tests/server/test_mcp_namespace_propagation_be5.py), [test_no_internal_error_leak_mcp.py](../../../tests/server/test_no_internal_error_leak_mcp.py), [test_mcp_namespace_propagation_be5.py](../../../tests/integration/test_mcp_namespace_propagation_be5.py) (another namespace is now `not_found`), [test_mcp_error_result_schema.py](../../../tests/integration/test_mcp_error_result_schema.py) (`_LIST_TOOLS`), [test_mcp_smoke_t1.py](../../../tests/integration/test_mcp_smoke_t1.py)

---

## Tester #tester-role

**Scope:** the tester owns **e2e and manual** tests plus the project close-out. **Unit and integration** tests belong to the implementing dev, who also updates the existing e2e files this change breaks.

E2e runs in-process with `make_real_app` ([conftest.py](../../../tests/integration/conftest.py)) and `cli_against_app` ([_cli_testclient_bridge.py](../../../tests/_cli_testclient_bridge.py)); [test_list_collections_e2e.py](../../../tests/integration/test_list_collections_e2e.py) shows the three-interface equality pattern, and [test_e0c_t2_list_documents_e2e.py](../../../tests/integration/test_e0c_t2_list_documents_e2e.py) the direct chunk injection that makes many chunks per document cheap (a few documents with dozens of chunks and a small `limit` reproduce the truncation). One new e2e file, `tests/integration/test_list_documents_e2e.py`; no new smoke test. Many chunks per document are needed in both integration and e2e to see the truncation; the one-chunk 5,001-document check stays as the speed check.

**Allocation** — each scenario at the cheapest level that proves it *(unit + integration are dev-written; e2e + manual are the tester's tasks)*

| Scenario | Cheapest level |
| --- | --- |
| S1, S2, S3, S4, S8, S11, S12, S14, S22 | e2e |
| S30 | e2e (the existing 5,001-document check) |
| S5, S6, S7, S9, S10, S13, S15, S16, S17, S19, S20 | integration |
| S23, S24, S25, S26, S27, S28, S31, S32, S33, S34, S35 | integration |
| S11 (no chunk-table read), S30 (one scan), both with a store spy | integration |
| S18 (marker round trip through `cli_against_app`) | integration |
| S18 (marker character set), S21, S29 | unit |

**Manual** (checklist `tests/integration/test_list_documents_manual_checklist.md`, roadmap definition of done item 8): a smoke run against a real installed server on all three interfaces; a real agent over MCP reads the new shape and follows `next_cursor`; at 120 columns long paths wrap uncut and the columns before them stay aligned on a real terminal; documentation sweep.

**Done when**

- [ ] The e2e set passes — S1–S4, S8, S11, S12, S14, S22, S30
- [ ] Manual checks pass, [BREAKING.md](../../../BREAKING.md) and its index row included: path order, new marker format with old markers rejected, never-synced folder `404` to empty page, invalid name `500` to `404`, the declared `422` schema (`HTTPValidationError` or `ErrorDetail`), `503` for unreadable data, MCP array to object, default 100 to 50, the silent 0–1000 limit clamp to a 1–200 validation error, an empty `cursor` from page 1 to a validation error, required `collection`, `not_found` for unknown collections, the new CLI command, and the Python API removals (`SearchPipeline.list_documents`, `SearchStore.count_visible_documents`, the `SearchStore.list_documents` signature, `DocumentInfoSchema`, `JOBS_DEFAULT_LIMIT`, `JOBS_MIN_LIMIT`, `JOBS_MAX_LIMIT`, `check_jobs_limit` and the move of `LIMIT_OUT_OF_RANGE_DETAIL` from `services/jobs_command.py` to `services/list_limits.py`)
- [ ] Close-out: the Documentation update list is worked through; roadmap S10 is ticked in [roadmap.md](./roadmap.md); [learnings.md](../../../learnings.md) was read before the work and is updated as the root [CLAUDE.md](../../../CLAUDE.md) requires

---

## Documentation update

- [ ] [10_list_documents-brief.md](./10_list_documents-brief.md) — *no change needed* (source brief)
- [ ] [10_list_documents-team-plan.md](./10_list_documents-team-plan.md) — *new feature* (this file)
- [ ] [roadmap.md](./roadmap.md) — *new feature* (tick roadmap S10)
- [ ] [BREAKING.md](../../../BREAKING.md) — *new feature* (the earlier `outputSchema` union entry no longer covers `list_documents`)
- [ ] [03_breaking_changes_index.md](../../MigrationGuide/03_breaking_changes_index.md) — *new feature* (also NR-65, which names `list_documents` in the `outputSchema` union)
- [ ] [20_application_service_layer_with_enforced_boundaries_and_interface_parity.md](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) — *new feature* (dated roadmap S10 amendment, the exception ADR 20 itself allows, see Prior decisions; no new ADR)
- [ ] [200_testing_strategy.md](../../Architecture/200_testing_strategy.md) — *new feature* (service tests, field-parity tables and thinness tool bodies, about lines 58-60)
- [ ] [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) — *contradiction with code* (REST row: order, marker, `total`; the MCP `outputSchema` union sentence that names `list_documents`, about line 543; the MCP `list_documents` row; CLI command)
- [ ] [110_component_catalog_and_layer_breakdown.md](../../Architecture/110_component_catalog_and_layer_breakdown.md) — *contradiction with code* (`store.py` row: `doc_id` cursor, `count_documents` total, pipeline filtering; `mcp.py` row: additive `cursor`; `mcp_schemas.py` row: `DocumentInfoSchema`; `routes_collections.py` row: delegates to `pipeline.list_documents`; `schemas.py` and `cli/_helpers.py` rows; the `jobs_command.py` row, about line 143: `JOBS_DEFAULT_LIMIT` and the limit home; new rows for `documents_service.py`, `list_limits.py` and the missing `cli/document.py`)
- [ ] [01_overview.md](../../DeveloperGuide/01_overview.md) — *contradiction with code* (the response-validation row, about line 26: `list_documents` validates through `DocumentListResponse`, not an `mcp_schemas` model, and joins the models without `extra='forbid'`)
- [ ] [07_versioning_and_breaking_changes.md](../../DeveloperGuide/07_versioning_and_breaking_changes.md) — *contradiction with code* (the MCP shapes item, about line 15: the same two changes)
- [ ] [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md) — *contradiction with code* (the `mcp_schemas` validation sentence about line 16, `outputSchema` union, tool row, "REST has no per-document routes", default collection)
- [ ] [120_services_and_integration_architecture.md](../../Architecture/120_services_and_integration_architecture.md) — *new feature* (the mapping row `SearchPipeline.list_documents` becomes `DocumentsService.list`; `document list` joins the CLI read commands, about lines 153-159)
- [ ] [520_api_design_and_contracts.md](../../Architecture/520_api_design_and_contracts.md) — *new feature*
- [ ] [140_error_handling_strategy.md](../../Architecture/140_error_handling_strategy.md) — *new feature* (marker `422`, documents `503`; the jobs row, about line 80, names `jobs_command.py` as the home of the limit text)
- [ ] [06_error_handling.md](../../DeveloperGuide/06_error_handling.md) — *new feature* (`not_found`, `metadata_store_error` and `validation_error` tool lists; the last, about line 115, gains `list_documents`)
- [ ] [50_ingestion_and_collections.md](../../UserManual/50_ingestion_and_collections.md) — *new feature* (`document list`)
- [ ] [140_running_with_docker.md](../../UserManual/140_running_with_docker.md) — *new feature* (command table)
- [ ] [README.md](../../../README.md) — *new feature* (tool line, CLI command, the list-or-error tools)
- [ ] [AGENTS.md](../../../AGENTS.md) — *new feature* (services list)
- [ ] [CLAUDE.md](../../../CLAUDE.md) — *new feature* (service symbols)
- [ ] [tests/CLAUDE.md](../../../tests/CLAUDE.md) — *new feature* (parity and thinness coverage)
- [ ] [learnings.md](../../../learnings.md) — *new feature* (read before work, update within its caps)
- [ ] [03_authorization_and_acl.md](../../SecurityGuide/03_authorization_and_acl.md) — *no change needed* (hidden-chunk rule unchanged)
- [ ] [40_running_the_server.md](../../UserManual/40_running_the_server.md) — *no change needed* (names the route only)
- [ ] [90_export_import.md](../../UserManual/90_export_import.md) — *no change needed* (says the list shows `doc_id` and `source_path`)
- [ ] [CHANGELOG.md](../../../CHANGELOG.md) — *no change needed*

**Consulted (read-only)**

- [00_service_layer_foundation_brief.md](./00_service_layer_foundation_brief.md), [09_collection_info-brief.md](./09_collection_info-brief.md), [09_collection_info-team-plan.md](./09_collection_info-team-plan.md) — rules and slice conventions
- [e2a-ttl-scoping-team-plan.md](../../Completed/e2a-ttl-scoping-team-plan.md), [e0c-api-surface-fixes-team-plan.md](../../Completed/e0c-api-surface-fixes-team-plan.md) — history of the list, its window and its marker
- [100_jobs_and_async_operations.md](../../UserManual/100_jobs_and_async_operations.md) — the `jobs list` behaviour the CLI mirrors

---

## Open questions

None.

**Resolved in this revision**

- **Marker content** (brief): `d1.` plus URL-safe base64 of path and document ID, checked as C2 says. No maximum length (see Known limitations).
- **One scan or two** (brief): one, for page and total.

---

## References

- **Brief:** [10_list_documents-brief.md](./10_list_documents-brief.md)
- **Tasks:** [10_list_documents-tasks.md](./10_list_documents-tasks.md)
