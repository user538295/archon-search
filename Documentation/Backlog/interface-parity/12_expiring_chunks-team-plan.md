---
id: 12-DOCS
feature: Expiring documents on REST, MCP and CLI
brief: 12_expiring_chunks-brief.md
purpose: Operators, agents and REST clients get the same complete list of every file they may see in a collection that is overdue or expires within a chosen window, soonest first.
audience: Maintainers of archon-search and the coding agents that build roadmap slice S12 without memory of this discussion.
status: planned
roles: [frontend, backend, tester]
architecture: clean
---

# 12-DOCS · Expiring documents on REST, MCP and CLI — Team Plan

**Story Points:** 13 — estimated 2026-12-31 with /estimate

**How to read this file**

- **Architecture approach:** Clean Architecture (default; no override skill was requested). **Layers:** Presentation · Use Cases · Interface Adapters · Entities · Frameworks & Drivers. In this repo (ADR 20): Use Cases are [services](../../../archon_search/services) plus [pipeline.py](../../../archon_search/pipeline.py); Interface Adapters are [server](../../../archon_search/server); Presentation is [cli](../../../archon_search/cli); Entities are [_types.py](../../../archon_search/_types.py) and [acl.py](../../../archon_search/acl.py); Frameworks & Drivers is [store.py](../../../archon_search/store.py).
- **Deployment:** client+server. The CLI is an HTTP client of REST (**Frontend**); REST and MCP are adapters in one server process (**Backend**).
- **Contracts** are TypeSpec `.tsp` files in [tsp_contract](../../../tsp_contract); the REST seam also has an emitted OpenAPI file.
- **Role tags** (`#frontend-role`, `#backend-role`, `#tester-role`) mark each role-owned section. IDs (`S#`, `C#`) are the traceability thread; "roadmap S12" is this slice in the [roadmap](./roadmap.md), while `S#` in this file means a scenario.
- **Tasks** are not in this file — task breakdown is a separate downstream step.
- **Rule:** change a contract only by team agreement.
- **Baseline:** this plan builds on the roadmap S11 working tree (document delete), which changes several of the same files.

---

## Background

Only REST can ask which content expires: `GET /collections/{name}/expiring` in [routes_collections.py](../../../archon_search/server/routes_collections.py) calls `SearchStore.query_expiring_chunks` in [store.py](../../../archon_search/store.py) directly, with no service. It answers one row per chunk, requires a window, leaves out overdue chunks, applies no document access rules (hidden file paths leak), reads at most 10,000 chunks before sorting (so larger results are silently cut and misordered), restarts at page 1 on a bad cursor, and can answer empty when the data cannot be opened. MCP and the CLI have nothing.

---

## Goal

REST, MCP and the CLI give the same answer: every visible file of a collection that is overdue or expires within the chosen window, soonest first, with nothing missing.

---

## Scope

### In Scope

- One shared implementation in the service layer for REST and MCP; the CLI stays an HTTP client of REST.
- New MCP tool `list_expiring_documents`.
- New CLI command `archon-search document expiring <collection>`, with `--within-hours`, `--limit`, `--cursor` and `--json`.
- REST `GET /collections/{name}/expiring` moves to one row per file, includes overdue files and makes `within_hours` optional.
- Fix: files hidden from the caller by document access rules never appear.
- Fix: no silent stop at 10,000 chunks and no wrong order beyond it.
- Fix: a bad page marker is an error, not a silent return to page 1.
- [BREAKING.md](../../../BREAKING.md), user manual, API reference, [README.md](../../../README.md), parity registry and the roadmap line.

### Out of Scope

- Hiding expired content from search: its own [backlog item](../2026-12-31-010-search-returns-expired-chunks-brief.md).
- Extending or removing an expiry date: a new write feature.
- Listing single chunks: no command acts on one chunk.
- Changing how cleanup runs or its off-by-default schedule.
- A view across all collections.

---

## Acceptance criteria

- REST, MCP and `document expiring --json` return the same window, items, `next_cursor` and `total` for the same collection, caller and request.
- Each row is one file: path, document ID, earliest expiry date, expiring chunks of all chunks, and whether it is overdue.
- While the data is unchanged and no file enters the window, walking all pages yields every matching file exactly once and their number equals `total`, however many chunks match.
- Overdue files are listed whatever the window and come first; upcoming ones follow by date.
- Without a window and without a cursor, 24 hours apply on all three interfaces; a window is 1 to 8760 hours; the answer names it.
- A follow-up page keeps the window of the page that issued its marker; naming a different one is a validation error.
- The page size is 50 by default and 1 to 200; anything else is a validation error on every interface.
- Files and chunks hidden from the caller are not listed and not counted.
- Files without an expiry date never appear; a collection never migrated to expiry support answers with an empty list.
- An unknown, other-namespace or invalid collection name is "not found"; a configured folder never ingested is an empty list (default namespace).
- Unreadable collection data is an error (`metadata_store_error`), never an empty list.
- A bad page marker is an error.

---

## What does NOT change

- Cleanup: `prune_expired_chunks`, the maintenance loop, its off-by-default schedule and its batch size (`_EXPIRING_SCAN_CEILING` stays for it).
- `GET /status` `expired_chunk_count` and the line `maintenance status` prints for it.
- How expiry dates are assigned at ingest and import; no store schema, metadata column, config or data-file change, and no migration.
- The REST route path, the bounds of `within_hours` (1 to 8760) and `limit` (1 to 200), and FastAPI's list-shaped `422` for them.
- The chunk ACL rule (`is_acl_allowed`), the document list and document delete, and search results.
- Which collections a caller sees: the document list's rule; no admin reach into other namespaces.

---

## Known limitations / accepted trade-offs

- When any chunk is dated at or before the end of the window, every page reads document ID, path, expiry date and ACL of every chunk of the collection, so cost grows with chunks, not with page size; otherwise the page costs one filtered row count. The document list reads every chunk too; very large corpora are unvalidated (ADR 01).
- The CLI keeps httpx's 5-second default timeout, as `document list` does; a very large collection could exceed it and print the connection-error line.
- Pages are not a snapshot, and the clock moves between calls. Files that enter the window as it advances appear on later pages; files removed by cleanup disappear and lower `total`; a file whose earliest date moves (cleanup removed only its overdue chunks, or it was ingested again) can show twice or be missed within one walk.
- A new or newly visible file whose date lies before the marker's position is not shown on the later pages of that walk, although `total` counts it; a new walk shows it.
- An overdue file stays listed for as long as cleanup does not remove it (loop off by default, pruning disabled or collection excluded); the list does not say whether or when cleanup runs.
- The page marker does not record its collection (as the document-list `d1.` marker): a marker from another collection is accepted and the listing starts partway, without an error.
- Cleanup deletes hidden chunks too, so content a caller cannot see is deleted without appearing in that caller's list. An admin key has no wider view here.
- `expired_chunk_count` of `GET /status` counts overdue chunks, unfiltered and table-wide, so it does not reconcile with this file list.
- Search still returns expired chunks until cleanup removes them.
- A CLI newer than its server fails: an older server requires `within_hours`, so a bare `document expiring` prints FastAPI's `422` missing-field line; with `--within-hours` it prints an "unexpected response" line (the old body has no `total` and no file rows).
- A document whose chunks carry different stored paths (possible after an import) shows the smallest visible one, as the document list does.

---

## Approach & architecture

`DocumentsService` (Use Cases) gains `list_expiring` beside `list` and `delete`: it owns the window, visibility, order, marker, page and total. The store answers every matching visible file from one row count and one uncapped row read. REST and MCP become thin adapters over one render; the CLI is a new REST client command. The chunk-level read and its wire models are removed.

### Architecture

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  CLI["CLI document expiring *(new)*"]
  HELP["CLI shared helpers"]
  REST["REST expiring route *(mod)*"]
  MCP["MCP list_expiring_documents *(new)*"]
  SCH["expiring response and render *(new)*"]
  OLDSCH["ExpiringChunk schemas *(rm)*"]
  FAC["services container"]
  SVC["DocumentsService *(mod)*"]
  VIS["lookup_visible"]
  LIM["list_limits.py"]
  CONST["constants.py window bounds *(mod)*"]
  ENT["ExpiringDocumentInfo *(new)*"]
  STORE["SearchStore.list_expiring_documents *(new)*"]
  OLD["SearchStore.query_expiring_chunks *(rm)*"]
  ACL["is_acl_allowed"]

  CLI --> HELP
  CLI --> REST
  CLI --> CONST
  REST --> FAC
  REST --> SVC
  REST --> SCH
  REST --> CONST
  MCP --> FAC
  MCP --> SVC
  MCP --> SCH
  FAC --> SVC
  SVC --> LIM
  SVC --> VIS
  SVC --> STORE
  SVC --> CONST
  SVC --> ENT
  SCH --> ENT
  STORE --> ACL
  STORE --> ENT
  REST -.-> OLD
  REST -.-> OLDSCH

  class CLI,MCP,SCH,ENT,STORE newNode;
  class REST,SVC,CONST modNode;
  class OLDSCH,OLD rmNode;
```

*Scope limited to change neighbourhood: the affected area has about 26 components; changed nodes and their direct neighbours are shown.*

| Component | Change | Why |
| --- | --- | --- |
| `DocumentsService.list_expiring` in [documents_service.py](../../../archon_search/services/documents_service.py) | modified | The one place the expiring list is decided (C2) |
| CLI `document expiring` in [cli/document.py](../../../archon_search/cli/document.py) | new | The missing interface (C5) |
| REST expiring route in [routes_collections.py](../../../archon_search/server/routes_collections.py) | modified | Calls the service; `within_hours` optional; new errors (C3) |
| MCP `list_expiring_documents` in [mcp.py](../../../archon_search/server/mcp.py) | new | The missing interface (C4) |
| `ExpiringDocumentItem`, `ExpiringDocumentsResponse` and their render in [schemas.py](../../../archon_search/server/schemas.py) | new | One wire model for REST and MCP (ADR 21) |
| `ExpiringChunkItem`, `ExpiringChunksResponse` | removed | Chunk-shaped; no other user |
| `ExpiringDocumentInfo` in [_types.py](../../../archon_search/_types.py) | new | The per-file read model, beside `DocumentInfo` |
| `SearchStore.list_expiring_documents` | new | Every matching visible file from one row count and one row read, with ownership check and read errors |
| `SearchStore.query_expiring_chunks` | removed | Its only production caller is the REST route |
| [constants.py](../../../archon_search/constants.py) | modified | The one definition of the window default and bounds, importable by the CLI too |

**Layer map (and role mapping)**

| Layer | Role | Components |
| --- | --- | --- |
| Presentation | **Frontend** (CLI) | [cli/document.py](../../../archon_search/cli/document.py), [cli/_helpers.py](../../../archon_search/cli/_helpers.py) (reused; docstring of `_clean` only) |
| Use Cases | Backend | [documents_service.py](../../../archon_search/services/documents_service.py); unchanged: [list_limits.py](../../../archon_search/services/list_limits.py), [container.py](../../../archon_search/services/container.py), [collections_service.py](../../../archon_search/services/collections_service.py) `lookup_visible`, [sync.py](../../../archon_search/sync.py) `configured_collection_paths`, [service_error.py](../../../archon_search/services/service_error.py) |
| Interface Adapters | Backend | [routes_collections.py](../../../archon_search/server/routes_collections.py), [mcp.py](../../../archon_search/server/mcp.py), [schemas.py](../../../archon_search/server/schemas.py) |
| Entities | Backend | [_types.py](../../../archon_search/_types.py), [constants.py](../../../archon_search/constants.py), [acl.py](../../../archon_search/acl.py) (unchanged) |
| Frameworks & Drivers | Backend | [store.py](../../../archon_search/store.py) |

**What changes**

- `DocumentsService.list_expiring(command, caller)` runs in a fixed order: check `within_hours` when given, then `limit`, then decode the marker, then refuse a `within_hours` that differs from the marker's, then resolve visibility exactly as `list` does, then read. The window is the given one, else the marker's, else 24. It answers "not visible" as `None` and a configured folder without a metadata row as an empty page with no chunk-table read. It reads the clock once, passes `now` and the cutoff to the store, then sorts by (earliest date, document ID), cuts the page after the marker's position and counts, off the event loop. No new `ServiceErrorKind`: `VALIDATION` and `METADATA_STORE_ERROR` cover it, so no error table changes.
- `list` and `list_expiring` share, not copy: one visible-read helper (metadata lookup, "not visible", the metadata-less empty answer with no read, ownership refusal to `None`, read failure to `METADATA_STORE_ERROR`), one `_page` that takes the position key, the marker prefix and any leading marker fields (the window), and one marker codec that takes the prefix, the field check and the refusal text. The document-list marker and its text do not change.
- [store.py](../../../archon_search/store.py): `list_expiring_documents` follows `list_documents` (table from `_open_chunk_table_for_read` with `include_restricted=True`, schema and reads inside `_translate_read_errors`, no row limit, work off the event loop). The order is: ownership check, table lookup (no table is empty), `expires_at` column check (no column is empty), `count_rows` for chunks with `expires_at` at or before the cutoff (the cutoff quoted with `_sql_quote_str`; none is empty), then the read. The read takes `doc_id`, `source_path`, `expires_at` and, when present, `acl` of every chunk and keeps the files holding a visible chunk in range; the counts need every visible chunk of those files, undated and later-dated ones included. Its grouping is a sibling function of `_visible_documents`, which stays as it is: the same `is_acl_allowed` skip and the same smallest-path rule, with a test proving that the document list and the expiring list agree on which files and chunks are visible and on each path. The comment on `_EXPIRING_SCAN_CEILING` then names pruning only.
- REST: the handler becomes `list_expiring_documents` (the published `operationId` and summary change with it, C3), gives the `within_hours` `Query` the description "absent: the cursor's window, else 24" (C3), builds the command from the path, query and `caller_identity`, words not-found with `_collection_not_found`, renders a `ServiceError` through `_error_response` and declares `401`, `404`, `422` (`HTTPValidationError` or `ErrorDetail`, built as `documents_422_response` is) and `503`. `_SECONDS_PER_HOUR` goes.
- MCP: `list_expiring_documents(collection, within_hours, limit, cursor)` resolves `_get_request_identity`, uses the shared `_shared_documents_service`, answers C4 and registers with or without a key store. Base tool count 22 becomes 23, with keys 26 becomes 27.
- CLI: `document expiring` per C5, modelled on `list_cmd`; the module docstring lists it.
- Parity and guards: the S12 row of [registry.py](../../../tests/parity/registry.py) is renamed "S12 Expiring documents", names `DocumentsService.list_expiring`, claims all three surfaces and drops both waivers; request and response field parity is added. [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py) bans in the route and tool bodies `_DOCUMENT_BANNED_NAMES` plus the two store method names, `datetime`, `timedelta` and `normalize_iso_utc` (the tool's own-name string excepted).

**Key decisions**

- **One row per file** (brief): users delete and re-ingest whole files.
- **Overdue files are included** (brief): search still returns them and the next cleanup deletes them. Overdue is `expires_at < now`, the cleanup rule.
- **Window 24 hours by default, 1 to 8760** (brief); **page size 50, at most 200, with `total`** (brief, roadmap D5).
- **The window bounds live in [constants.py](../../../archon_search/constants.py), the limit bounds stay in [list_limits.py](../../../archon_search/services/list_limits.py)**: the CLI needs the window bounds and may not import `services/`; the limit bounds are the existing rule of every paged list, and `document expiring --limit` writes them (default 50, 1 to 200) as literals in the CLI, an accepted exception that follows the S10 `document list` option.
- **The service method joins `DocumentsService`**: a row is a document, and visibility, the container factories and the MCP instance are already wired there.
- **One row read, not two**: a file's counts need all its chunks, so reading the dated chunks first would need a second read filtered by an unbounded document-ID list. The preceding `count_rows` only decides whether to read at all.
- **Order is (earliest date, document ID)**: one ascending key puts overdue files first; the stored dates are fixed-width UTC, so string order is time order.
- **The marker is a position and a window**: `e1.` plus URL-safe base64 of the window, date and document ID. A walk cannot silently change its set by changing the window. It carries no path, so it stays short and puts no readable file path into URLs or access logs, and a removed file still resumes. A document-list marker or an old cursor is refused.
- **Schema names are replaced, not kept**: `ExpiringChunk*` would misname a file row, and the body is breaking anyway (roadmap principle 4).
- **`GET /status` stays chunk-based**: it reports what cleanup removes; changing it is not interface parity.

### Actors & Use Cases

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  OP["Operator"]
  AG["MCP agent"]
  RC["REST client"]
  ML["Maintenance loop"]
  UC1(["List expiring files via CLI *(new)*"])
  UC2(["List expiring files over MCP *(new)*"])
  UC3(["List expiring files over REST *(mod)*"])
  UC4(["Walk all pages with the marker *(mod)*"])
  UC5(["Delete or re-ingest a file"])
  UC6(["Clean up expired chunks"])

  OP --> UC1
  OP --> UC5
  AG --> UC2
  AG --> UC5
  RC --> UC3
  ML --> UC6
  UC1 --> UC4
  UC2 --> UC4
  UC3 --> UC4

  class UC1,UC2 newNode;
  class UC3,UC4 modNode;
```

### Flows

#### User Flow

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;

  A["Pick a collection"]
  B["Ask which files expire, window optional *(mod)*"]
  C["Read the window, total and files, overdue first *(mod)*"]
  D{"next-page marker?"}
  E["Pass marker back *(mod)*"]
  F["Re-ingest to extend, delete or accept the loss"]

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

  CLI["CLI document expiring *(new)*"]
  REST["REST route *(mod)*"]
  MCP["MCP tool *(new)*"]
  SVC["DocumentsService *(mod)*"]
  CFG["configured folders"]
  META["metadata rows"]
  STORE["SearchStore *(mod)*"]
  CH["chunk table"]

  CLI -- "GET /collections/{name}/expiring" --> REST
  REST -- "command and caller" --> SVC
  MCP -- "command and caller" --> SVC
  CFG -- "configured names" --> SVC
  META -- "row and visibility" --> SVC
  SVC -- "now and cutoff" --> STORE
  CH -- "count in range, then one read of every chunk" --> STORE
  STORE -- "matching visible files" --> SVC
  SVC -- "window, page, marker, total" --> REST
  SVC -- "window, page, marker, total" --> MCP

  class CLI,MCP newNode;
  class REST,SVC,STORE modNode;
```

#### Sequence

*Skipped: the data flow diagram already captures the whole interaction; the order of the checks is in What changes.*

### Prior decisions

| Decision | Rationale | Constraint |
| --- | --- | --- |
| [ADR 20](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md): one implementation per feature in `services/`; adapters are thin; boundaries, parity, field parity and thinness enforced by test | Per-interface implementations drifted | The service imports no transport; the CLI imports only `cli/_helpers` among CLI modules; no new allowlist edge; roadmap S12 appends a dated amendment, which ADR 20 itself allows |
| ADR 20 amendment, document list: service-owned order, marker and total; the store returns the complete visible set | One answer on every interface, no silent cap | Same shape for the expiring list, shared `list_limits.py`, no scan ceiling |
| [ADR 21](../../ADRs/21_one_collection_detail_and_one_way_to_list_collections.md): MCP renders REST's model; "not visible" is a result | Fixed `NOT_FOUND` text; shared response models | Service returns `None`; adapters word `Collection '<name>' not found` |
| [ADR 17](../../ADRs/17_mcp_namespace_via_public_get_http_request.md) and [ADR 09](../../ADRs/09_mcp_http_mount_and_namespace_propagation.md): identity per request, missing identity refused | Never serve an unidentified call | The namespace comes from the request, never a default or a tool argument |
| [ADR 01](../../ADRs/01_lancedb_as_local_vector_store.md): one LanceDB table per collection, owned by `SearchStore` | Zero deployment | The read stays a store method over the chunk table; no side index |
| [ADR 19](../../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md) item 14: only named migrations run at startup | Metadata writes need their columns | A chunk table may lack `expires_at`; answer empty, add no startup migration |

### Contradictions

**Code vs. docs**

| Contradiction | Code says | Doc says | Owner |
| --- | --- | --- | --- |
| Silent ceiling | The read stops at 10,000 chunks before sorting | [600](../../Architecture/600_api_reference_or_public_interface.md): a cursor-paginated list of the chunks expiring in the window | code is the issue |
| Cursor | A cursor without `::` silently returns page 1 | [600](../../Architecture/600_api_reference_or_public_interface.md): an opaque cursor | code is the issue |
| Hidden content | The expiring read applies no ACL | [03_authorization_and_acl.md](../../SecurityGuide/03_authorization_and_acl.md): document listings apply the chunk ACL; this route is not listed | code is the issue |

*Action:* each file is in Documentation update.

**Brief vs. reality:** none open. Every claim the brief makes about today's behaviour is confirmed in the code.

---

## Contracts / seams

Logical, not code. TypeSpec 1.17.0: internal, MCP and CLI seams are core-construct files (compiled with `--no-emit`); REST is a TypeSpec HTTP service with an emitted OpenAPI file.

**C1 — Expiring page**  *(wire shape of every interface)* — [12_expiring_chunks-c1-expiring-page.tsp](../../../tsp_contract/12_expiring_chunks-c1-expiring-page.tsp)
`within_hours`, the six fields of a file row (the date is `earliest_expires_at`), `next_cursor`, `total`, the order, and how each value is taken from a file's visible chunks.

**C2 — Use case and store read**  *(Interface Adapters ↔ Use Cases ↔ Frameworks & Drivers)* — [12_expiring_chunks-c2-documents-service-expiring.tsp](../../../tsp_contract/12_expiring_chunks-c2-documents-service-expiring.tsp)
`list_expiring(command, caller)` answers an outcome or "not visible" and raises the validation or metadata-store error; the store returns every matching visible file for a given `now` and cutoff, or raises a read or ownership error.

**C3 — REST expiring route**  *(client ↔ server)* — [12_expiring_chunks-c3-rest-expiring.tsp](../../../tsp_contract/12_expiring_chunks-c3-rest-expiring.tsp), [openapi.yaml](../../../tsp_contract/12_expiring_chunks-c3-rest-expiring.openapi.yaml)
`200`, `401`, `404`, `422` (`HTTPValidationError` or `ErrorDetail`), `503`; what C5 consumes and C4 must match.

**C4 — MCP `list_expiring_documents`**  *(client ↔ server over MCP)* — [12_expiring_chunks-c4-mcp-list-expiring-documents-tool.tsp](../../../tsp_contract/12_expiring_chunks-c4-mcp-list-expiring-documents-tool.tsp)
Arguments, the page or a coded in-band error, identity refusal.

**C5 — CLI `document expiring`**  *(Presentation ↔ REST)* — [12_expiring_chunks-c5-cli-document-expiring.tsp](../../../tsp_contract/12_expiring_chunks-c5-cli-document-expiring.tsp)
Name encoding and refusal, options, text layout, next-page line, `--json`, exit codes and streams.

---

## Data

No schema change and no migration. A file is not stored: it is the chunks of one `doc_id`, grouped per request. The row, the overdue flag and the counts are derived at read time; the marker is not persisted.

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
    string expires_at
    list acl
  }

  meta ||--o| chunks : "names"
```

**Migration notes**

- None. A table from before expiry support has no `expires_at` column and answers empty; `collection migrate` adds the column with no dates, so it stays empty until files are ingested again.

**Entity model changes**

- New derived type `ExpiringDocumentInfo` (C2). No stored entity changes.

---

## Scenarios #tester-role

"All three" means REST `GET /collections/{name}/expiring`, MCP `list_expiring_documents` and `archon-search document expiring`.

| id | Scenario (Given / When / Then) |
| --- | --- |
| **S1** | **Given** files with many chunks, some dated inside the window · **When** listed on all three · **Then** one row per file with path, document ID, earliest date, "expiring of all" chunk counts and the overdue mark |
| **S2** | **Given** one collection and caller · **When** the same request is made on all three · **Then** window, items, order, `next_cursor` and `total` are equal (`--json` for the CLI) |
| **S3** | **Given** files ingested through the real ingest with a request TTL, with a collection default TTL, and with none · **When** listed · **Then** the first two appear with their dates and the third does not |
| **S4** | **Given** overdue and upcoming files · **When** listed · **Then** overdue ones come first, all rows ascending by date |
| **S5** | **Given** files with the same earliest date · **When** walked with limit 1 · **Then** they come in document-ID order, none skipped or repeated |
| **S6** | **Given** no window · **When** asked on all three · **Then** 24 hours apply and the answer names 24 |
| **S7** | **Given** files dated in 30 minutes, in 3 days, in 2 years and one overdue · **When** the window is 1, then 8760 · **Then** 1 lists the first and the overdue one; 8760 adds the 3-day one; the 2-year one is in neither |
| **S8** | **Given** window 0 or 8761 · **When** asked · **Then** REST `422`, MCP `validation_error`, CLI usage error with exit 2 and no request |
| **S9** | **Given** more than 50 matching files · **When** no limit, 1, 200, 0 and 201 are used · **Then** 50 by default, 1 and 200 accepted, 0 and 201 refused as in S8 |
| **S10** | **Given** one file with chunks overdue, inside the window, after the window and undated · **When** listed · **Then** one row, the earliest date, marked overdue; the expiring count covers overdue and in-window chunks; the total count covers all |
| **S11** | **Given** overdue files and a window that holds no upcoming file · **When** listed · **Then** the overdue files are listed |
| **S12** | **Given** undated files beside dated ones, or only undated ones · **When** listed · **Then** undated files never appear; with only undated ones the list is empty |
| **S13** | **Given** a chunk dated exactly at the cutoff and one exactly at the current time · **When** the store is read with that clock · **Then** the first is included and the second is not overdue |
| **S14** | **Given** nothing matches · **When** asked · **Then** empty items, total 0; the CLI says no files are overdue or expiring within the named window and exits 0 |
| **S15** | **Given** more matching files than a page · **When** all pages are walked on each of all three · **Then** every file appears once, in order, and their number equals `total` |
| **S16** | **Given** more than 10,000 matching chunks, the soonest stored last · **When** listed and walked · **Then** every file is present, the soonest first, with full counts |
| **S17** | **Given** fully hidden and partly hidden files · **When** a restricted caller, an admin key included, lists · **Then** fully hidden ones are absent from items and `total`; other rows count visible chunks only and take date and path from them |
| **S18** | **Given** an unknown collection, another namespace's, or an invalid or over-long name · **When** listed by any key · **Then** REST `404`, MCP `not_found`, CLI "not found" and exit 1 |
| **S19** | **Given** a configured folder never ingested · **When** listed from the default namespace, then another · **Then** an empty list with no chunk read, then "not found" |
| **S20** | **Given** a stored collection with no chunk table or no rows · **When** listed · **Then** empty list, total 0 |
| **S21** | **Given** a table without the `expires_at` column, or without `acl` · **When** listed, and again after `collection migrate` · **Then** empty without `expires_at`, before and after; without `acl` nothing is hidden |
| **S22** | **Given** a file where only hidden chunks are dated inside the window · **When** a restricted caller lists · **Then** the file is absent |
| **S23** | **Given** unreadable collection metadata · **When** listed · **Then** REST `503`, MCP `metadata_store_error`, CLI exit 1 |
| **S24** | **Given** a chunk table that exists but cannot be opened, described or read · **When** listed · **Then** the same error as S23, never an empty list |
| **S25** | **Given** a collection re-created by another namespace between the metadata read and the ownership check · **When** listed · **Then** "not found" and none of its files |
| **S26** | **Given** cleanup removes listed files, all of whose chunks are overdue, between two page calls · **When** paging continues · **Then** the next page starts after the marker's position with the new `total`, without error or repeat |
| **S27** | **Given** between two pages a file enters the window, a shown file's earliest date moves later, or a new or newly visible file dated before the marker appears · **When** paging continues · **Then** no error; the entering file appears on a later page, the moved one may appear again, and the earlier-dated one is not shown in this walk but is counted in `total` and listed by a new walk |
| **S28** | **Given** a marker of this list whose file is gone, or one past the last file · **When** listed · **Then** the next position, or an empty page with the current `total` and no next marker |
| **S29** | **Given** an empty, garbled, non-canonical, document-list or old `<date>::<chunk_id>` marker · **When** listed · **Then** REST `422` `{"detail"}`, MCP `validation_error`, CLI one error line and exit 1; never page 1; the value is not echoed; a marker of this list from another collection is not refused (Known limitations) |
| **S30** | **Given** a next page exists and the window is not 24 · **When** the CLI's `Next page:` line is pasted back unquoted · **Then** the next page of the same window is shown; the marker holds only `A-Z a-z 0-9 . _ -` |
| **S31** | **Given** paths with control characters, line breaks, spaces or non-ASCII text · **When** the CLI prints · **Then** each file stays on one row with no terminal escape, and `--json` holds no raw control character |
| **S32** | **Given** results · **When** `document expiring`, then with `--json` · **Then** text shows the columns, `Showing N of T` with the window and a next-page line only when more exist; `--json` prints only the REST body |
| **S33** | **Given** a rejected key, an unreachable server, a non-200 or a body of the wrong shape (an older server's `200`) · **When** the command runs, with or without `--json` · **Then** one clean line on stderr, exit 1, no traceback; from an older server a run without `--within-hours` gets its `422` missing-field line |
| **S34** | **Given** a name holding `/`, `?`, `#` or only dots, or an empty name · **When** the command runs · **Then** it never reaches another collection or route: `/` and empty are refused before any request, the others are "not found" |
| **S35** | **Given** no valid key or no request identity · **When** REST or MCP is called · **Then** it is refused and nothing is read |
| **S36** | **Given** the upgraded server, with or without a key store · **When** an agent lists tools and calls without `collection` · **Then** `list_expiring_documents` is there, its description calls paths data, and the call without a collection is refused |
| **S37** | **Given** a response that fails schema validation or an unexpected failure · **When** the MCP tool runs · **Then** `schema_validation_error` or `internal_error` with no internal detail |
| **S38** | **Given** 5,001 dated documents · **When** a page is read · **Then** it answers in under 5 seconds from one row count and one row read of the chunk table |
| **S39** | **Given** overdue files in a collection that cleanup skips or with cleanup off · **When** listed · **Then** they stay listed, and listing removes nothing |
| **S40** | **Given** one file whose chunks carry different stored paths · **When** listed · **Then** one row under the smallest visible path, as in the document list |
| **S41** | **Given** a first page asked with window 72 · **When** its marker is sent on all three without a window, with 72, and with 24 · **Then** the first two continue the 72-hour list and name 72; the third is a validation error (REST `422` `{"detail"}`, MCP `validation_error`, CLI one error line and exit 1) |

---

## Frontend — Presentation (CLI) #frontend-role

**Scope:** `document expiring <collection>` in [cli/document.py](../../../archon_search/cli/document.py), per C5, modelled on `list_cmd`: `_collection_segment` with `not_found="Collection"`, envelope check before printing (`within_hours` and the two counts integers and not bools, `overdue` a bool, the three texts strings), `_echo_json`, `_error_message`, `_clean` on every server string, `_given` for the query; window bounds from [constants.py](../../../archon_search/constants.py). Add the command to the module docstring and its error path to the `_clean` docstring in [cli/_helpers.py](../../../archon_search/cli/_helpers.py). The CLI imports nothing from `services/` or `server/` and never parses the marker. Writes its unit and integration tests.
**Owns layer:** Presentation.

**Done when**

- [ ] One request per run with `limit` (default 50) and, only when given, `within_hours` and `cursor`; out-of-range options are usage errors with no request — S6, S8, S9, S41
- [ ] Columns are full document ID, earliest date cut to seconds (UTC), "N of M", the overdue mark and the uncut path — S1, S4, S32
- [ ] The count line and the empty message name the window from the response; the next-page line carries only `--cursor` — S14, S30, S32
- [ ] `--json` prints the REST body as the only stdout, with the same exit codes as text mode — S2, S32
- [ ] Every server string in text mode is cleaned; a name is one encoded path segment — S31, S34
- [ ] Every failure prints one cleaned line and exits 1, with no traceback — S18, S23, S29, S33

---

## Backend — Entities · Use Cases · Adapters · Frameworks (Python) #backend-role

**Scope:** the service method, the store read, the read model and window constants, the REST and MCP adapters, the removal of the chunk-level read and models, parity and guards. Writes both unit and integration tests for its tasks, starting with characterization tests of what stays (window and limit errors, pre-migration empty answer) and failing tests for the hidden-file leak and the 10,000-chunk cut.
**Owns layers:** Entities, Use Cases, Interface Adapters, Frameworks & Drivers.

**Done when**

- [ ] `SearchStore.list_expiring_documents` returns every matching visible file from one uncapped row read (none when no chunk is in range), with earliest date, both counts, overdue flag and smallest visible path, and a test proves it agrees with the document list on visibility — S1, S10, S11, S12, S13, S16, S17, S22, S38, S40
- [ ] No table and no `expires_at` column are empty; every other read failure raises; ownership is checked — S20, S21, S24, S25
- [ ] `DocumentsService.list_expiring` is the only place of window, order, marker, page, total and visibility; it rejects bad input before any store call and reads nothing for a never-ingested folder — S4, S5, S7, S8, S9, S14, S15, S19, S26, S27, S28, S29, S30, S41
- [ ] Failures become the existing `ServiceError` kinds; nothing is answered as an empty list on failure — S23, S24
- [ ] The REST route only builds the command, calls the service and renders; both [server](../../../tests/server/openapi_snapshot.json) and [contract](../../../tests/contract/openapi_snapshot.json) snapshots are regenerated — S6, S18, S23, S29, S35
- [ ] `list_expiring_documents` answers the page or C4's coded errors through the shared render, refuses an unresolved caller and warns that paths are data; the tool count in the `create_app` docstring ([mcp.py](../../../archon_search/server/mcp.py)) follows — S2, S35, S36, S37
- [ ] `SearchStore.query_expiring_chunks`, `ExpiringChunkItem`, `ExpiringChunksResponse` and the `_SECONDS_PER_HOUR` in [routes_collections.py](../../../archon_search/server/routes_collections.py) are gone; `_EXPIRING_SCAN_CEILING` stays for pruning, with its comment corrected — S39
- [ ] Listing writes nothing, and pruning and `/status` behave as before — S39
- [ ] Parity registry, its test, field parity ([field_registry.py](../../../tests/parity/field_registry.py), [field_parity.py](../../../tests/parity/field_parity.py)) and [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py) cover the new capability; [test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py) stays green with no new allowlist entry
- [ ] Tests that pin changed behaviour are updated or deleted in the same commit, never re-pinned: [test_e2a_be1_store_schema.py](../../../tests/test_e2a_be1_store_schema.py), [test_e2a_be4_rest_routes.py](../../../tests/test_e2a_be4_rest_routes.py), [test_e2a_t1_ingest_ttl_e2e.py](../../../tests/integration/test_e2a_t1_ingest_ttl_e2e.py), [test_e2a_be5_mcp_ingest_ttl.py](../../../tests/test_e2a_be5_mcp_ingest_ttl.py), [test_parity.py](../../../tests/parity/test_parity.py); tool counts in [test_mcp_tool_count_docs.py](../../../tests/test_mcp_tool_count_docs.py), [test_readme_contract.py](../../../tests/test_readme_contract.py), [test_mcp_export.py](../../../tests/test_mcp_export.py), [test_mcp_explain.py](../../../tests/server/test_mcp_explain.py), [test_mcp_update_collection.py](../../../tests/server/test_mcp_update_collection.py), [test_collection_info_e2e.py](../../../tests/integration/test_collection_info_e2e.py), [test_mcp_slice1_be3.py](../../../tests/integration/test_mcp_slice1_be3.py), [test_lcd_be32_mcp_description_tools.py](../../../tests/integration/test_lcd_be32_mcp_description_tools.py) and [test_job_resume_cancel.py](../../../tests/smoke/test_job_resume_cancel.py) (with the name of its count test that [test_rest.py](../../../tests/smoke/test_rest.py) asserts); the new tool joins the case lists of [test_mcp_fail_closed.py](../../../tests/server/test_mcp_fail_closed.py), [test_no_internal_error_leak_mcp.py](../../../tests/server/test_no_internal_error_leak_mcp.py) and [test_mcp_error_responses.py](../../../tests/server/test_mcp_error_responses.py)

---

## Tester #tester-role

**Scope:** the tester owns **e2e and manual** tests plus the project close-out. **Unit and integration** tests belong to the implementing dev, who also updates the existing e2e files this change breaks.

E2e runs in-process with `make_real_app` ([conftest.py](../../../tests/integration/conftest.py)) and `cli_against_app` ([_cli_testclient_bridge.py](../../../tests/_cli_testclient_bridge.py)); [test_list_documents_e2e.py](../../../tests/integration/test_list_documents_e2e.py) has the seeding, three-interface equality and page-walk helpers, and [test_e2a_t2_maintenance_prune_e2e.py](../../../tests/integration/test_e2a_t2_maintenance_prune_e2e.py) the triggered cleanup pass. Seed past and future dates directly, minutes apart from any edge: the server reads the real clock and there is no clock fake, so exact edges are proven at the store with a given clock. One new e2e file, `tests/integration/test_list_expiring_documents_e2e.py`; no new smoke test.

**Allocation** — each scenario at the cheapest level that proves it *(unit + integration are dev-written; e2e + manual are the tester's tasks)*

| Scenario | Cheapest level |
| --- | --- |
| S1, S2, S3, S4, S6, S10, S11, S12, S14, S15, S17, S18, S19, S26, S32 | e2e |
| S38 (5,001 documents under 5 seconds) | e2e |
| S38 (one row read), S19 and S12 with only undated files (no chunk-row read), all with a store spy | integration |
| S5, S7, S8, S9, S13, S20, S21, S22 | integration |
| S16 (store and service: the 10,000 cut and the order) | integration |
| S23, S24, S25, S27, S28, S29, S33, S34, S35, S39, S40, S41 | integration |
| S30 (paste-back through `cli_against_app`) | integration |
| S30 (marker character set), S31, S36, S37 | unit |

**Manual** (checklist `tests/integration/test_list_expiring_documents_manual_checklist.md`, roadmap definition of done): a smoke run against a real installed server on all three interfaces with real TTL ingest, default key and a second-namespace key; a real agent over MCP reads the tool description, follows the marker and reads an error; at 120 columns long paths wrap uncut and the columns before them stay aligned; documentation sweep.

**Done when**

- [ ] The e2e set passes — S1–S4, S6, S10–S12, S14, S15, S17–S19, S26, S32, S38
- [ ] Manual checks pass, [BREAKING.md](../../../BREAKING.md) and its index row included: one row per file, the row field `chunk_id` removed, the new row fields `expiring_chunk_count`, `chunk_count` and `overdue`, `expires_at` renamed to `earliest_expires_at`, `page_count` to `total` and `within_hours`, renamed schemas, `operationId` `get_expiring_chunks_collections__name__expiring_get` to `list_expiring_documents_collections__name__expiring_get` and summary "Get Expiring Chunks" to "List Expiring Documents", the marker carrying the window, overdue included, `within_hours` optional, hidden content left out, no 10,000 cut, new order, new marker with old cursors rejected, never-ingested folder `404` to empty list, invalid name to `404`, `503` for unreadable data, the declared `422` schema, a newer CLI against an older server (`422` missing `within_hours` without `--within-hours`, "unexpected response" with it), the new MCP tool and CLI command, and the removal of `SearchStore.query_expiring_chunks`
- [ ] Close-out: the Documentation update list is worked through; roadmap S12 is ticked in [roadmap.md](./roadmap.md); [learnings.md](../../../learnings.md) was read before the work and is updated as the root [CLAUDE.md](../../../CLAUDE.md) requires

---

## Documentation update

- [ ] [12_expiring_chunks-brief.md](./12_expiring_chunks-brief.md) — *no change needed* (source brief)
- [ ] [12_expiring_chunks-team-plan.md](./12_expiring_chunks-team-plan.md) — *new feature* (this file)
- [ ] [roadmap.md](./roadmap.md) — *new feature* (tick S12, link the brief, "Expiring documents")
- [ ] [store_cleanup_plan.md](../store_cleanup_plan.md) — *contradiction with code* (its `CollectionRef` slice and the security-doc row name `query_expiring_chunks`)
- [ ] [BREAKING.md](../../../BREAKING.md) — *new feature*
- [ ] [03_breaking_changes_index.md](../../MigrationGuide/03_breaking_changes_index.md) — *new feature*
- [ ] [20_application_service_layer_with_enforced_boundaries_and_interface_parity.md](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) — *new feature* (dated roadmap S12 amendment; no new ADR)
- [ ] [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) — *contradiction with code* (REST row, MCP tool table and count, CLI table)
- [ ] [130_ttl_and_scoping.md](../../UserManual/130_ttl_and_scoping.md) — *contradiction with code* ("Viewing upcoming expirations": files, overdue, optional window, all three interfaces, how it differs from `expired_chunk_count`)
- [ ] [03_authorization_and_acl.md](../../SecurityGuide/03_authorization_and_acl.md) — *contradiction with code* (add the expiring list to the places that apply the chunk ACL)
- [ ] [110_component_catalog_and_layer_breakdown.md](../../Architecture/110_component_catalog_and_layer_breakdown.md) — *contradiction with code* (`store.py`, route and schema rows name the removed method and models; the `documents_service.py` row and the services paragraph's S10 sentence name only the document list)
- [ ] [150_security_and_privacy_architecture.md](../../Architecture/150_security_and_privacy_architecture.md) — *contradiction with code* (the SQL boundary names `query_expiring_chunks`)
- [ ] [160_operational_readiness_monitoring_and_reliability.md](../../Architecture/160_operational_readiness_monitoring_and_reliability.md) — *contradiction with code* (the preview example: files, overdue included)
- [ ] [140_error_handling_strategy.md](../../Architecture/140_error_handling_strategy.md) — *new feature* (marker `422`, `503`)
- [ ] [120_services_and_integration_architecture.md](../../Architecture/120_services_and_integration_architecture.md) — *new feature* (tool count, mapping and CLI rows)
- [ ] [520_api_design_and_contracts.md](../../Architecture/520_api_design_and_contracts.md) — *new feature* (tool count and list)
- [ ] [200_testing_strategy.md](../../Architecture/200_testing_strategy.md) — *new feature* (service, field-parity and thinness coverage)
- [ ] [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md) — *new feature* (tool counts 27 and 23, schema-validated tool count 21 to 22 with the new tool in that render list, tool row)
- [ ] [06_error_handling.md](../../DeveloperGuide/06_error_handling.md) — *new feature* (tool lists of `not_found`, `validation_error`, `metadata_store_error`, schema failure)
- [ ] [01_overview.md](../../DeveloperGuide/01_overview.md) — *new feature* (response-validation row)
- [ ] [07_versioning_and_breaking_changes.md](../../DeveloperGuide/07_versioning_and_breaking_changes.md) — *new feature* (MCP shapes item)
- [ ] [50_ingestion_and_collections.md](../../UserManual/50_ingestion_and_collections.md) — *new feature* (`document expiring`)
- [ ] [140_running_with_docker.md](../../UserManual/140_running_with_docker.md) — *new feature* (command table)
- [ ] [README.md](../../../README.md) — *new feature* (tool count, tool line, CLI command)
- [ ] [AGENTS.md](../../../AGENTS.md) — *new feature* (service method and tool list)
- [ ] [CLAUDE.md](../../../CLAUDE.md) — *new feature* (service symbols)
- [ ] [tests/CLAUDE.md](../../../tests/CLAUDE.md) — *new feature* (parity and thinness coverage)
- [ ] [learnings.md](../../../learnings.md) — *new feature* (read before work, update within its caps)
- [ ] [40_running_the_server.md](../../UserManual/40_running_the_server.md) — *no change needed* (names the route only)
- [ ] [50_maintenance_and_jobs.md](../../OperatorGuide/50_maintenance_and_jobs.md) — *no change needed* (pruning and `/status` unchanged)
- [ ] [CHANGELOG.md](../../../CHANGELOG.md) — *no change needed*

**Consulted (read-only)**

- [00_service_layer_foundation_brief.md](./00_service_layer_foundation_brief.md), [10_list_documents-team-plan.md](./10_list_documents-team-plan.md), [11_delete_document-team-plan.md](./11_delete_document-team-plan.md) — rules and slice conventions
- [2026-12-31-010-search-returns-expired-chunks-brief.md](../2026-12-31-010-search-returns-expired-chunks-brief.md) — the excluded search behaviour
- [e2a-ttl-scoping-brief.md](../../Completed/e2a-ttl-scoping-brief.md) — why overdue chunks were left out originally
- [30_configuration.md](../../UserManual/30_configuration.md), [130_data_architecture_and_persistence.md](../../Architecture/130_data_architecture_and_persistence.md) — maintenance settings and the `expires_at` column

---

## Open questions

None. Every unknown is decided by the brief, the code or the conventions of earlier slices.

**Resolved in this revision**

- **Page marker format** (brief): `e1.` plus URL-safe base64 of the window, earliest date and document ID, checked as strictly as the document-list marker (C2). A separate prefix refuses other markers; no path keeps it short.
- **Window on follow-up pages:** the marker carries it. A follow-up without `within_hours` reuses it and a different one is a validation error, so `within_hours` has no interface-level default and the CLI's next-page line is `--cursor` only.
- **Cleanup between two pages** (brief): the marker is a position, so the next page starts after it, `total` is the current count and nothing errors; the effects of a moving clock are under Known limitations. Freezing the clock in the marker would still not freeze the data.
- **Memory and time cost** (brief): per page, one `count_rows` on the expiry predicate and, only if it matches, one uncapped read of four columns of every chunk; no index or cache. The read is the document list's profile, held to the same 5,001-document, 5-second check.
- **Response field names and `ExpiringChunk*`** (brief): `within_hours`, `items`, `next_cursor`, `total`; per item `doc_id`, `source_path`, `earliest_expires_at`, `expiring_chunk_count`, `chunk_count`, `overdue`. `chunk_count` and `total` match the document list; the date is renamed because it is now the earliest of several chunks' `expires_at`; `page_count` goes; the schemas become `ExpiringDocumentItem` and `ExpiringDocumentsResponse`.
- **`GET /status` `expired_chunk_count`** (brief): stays chunk-based. It measures cleanup work across namespaces, and changing cleanup reporting is outside this slice; the user manual says the two differ.
- **How the answer names the window:** the `within_hours` echo; no cutoff timestamp. The CLI option is `--within-hours`, the parameter's own name.
- **Whether the list says that cleanup is off:** no. The brief lists the answer's contents and keeps the schedule out of scope; `/status` reports maintenance.
- **Admin reach:** the caller's own namespace, as the document list; admin reach stays delete-only.

---

## References

- **Brief:** [12_expiring_chunks-brief.md](./12_expiring_chunks-brief.md)
- **Tasks:** [12_expiring_chunks-tasks.md](./12_expiring_chunks-tasks.md)
