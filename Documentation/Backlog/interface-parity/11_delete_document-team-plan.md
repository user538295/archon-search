---
id: 11-DOCS
feature: Delete a document on one shared service (REST, MCP, CLI)
brief: 11_delete_document-brief.md
purpose: Operators, agents and the server administrator remove one document from a collection over REST, MCP or the CLI, with the same rules, answers and errors.
audience: Maintainers of archon-search and the coding agents that build roadmap slice S11 without memory of this discussion.
status: planned
roles: [frontend, backend, tester]
architecture: clean
---

# 11-DOCS · Delete a document on one shared service (REST, MCP, CLI) — Team Plan

**Story Points:** 8 — estimated 2026-12-30 with /estimate

**How to read this file**

- **Architecture approach:** Clean Architecture (default; no override skill was requested). **Layers:** Presentation · Use Cases · Interface Adapters · Entities · Frameworks & Drivers. In this repo (ADR 20): Use Cases are [services](../../../archon_search/services) plus [pipeline.py](../../../archon_search/pipeline.py); Interface Adapters are [server](../../../archon_search/server); Presentation is [cli](../../../archon_search/cli); Entities are [_types.py](../../../archon_search/_types.py) and [acl.py](../../../archon_search/acl.py); Frameworks & Drivers is [store.py](../../../archon_search/store.py).
- **Deployment:** client+server. The CLI is an HTTP client of REST (**Frontend**); REST and MCP are adapters in one server process (**Backend**).
- **Contracts** are TypeSpec `.tsp` files in [tsp_contract](../../../tsp_contract); the REST seam also has an emitted OpenAPI file.
- **Role tags** (`#frontend-role`, `#backend-role`, `#tester-role`) mark each role-owned section. IDs (`S#`, `C#`, `Q#`) are the traceability thread; "roadmap S11" is this slice in the [roadmap](./roadmap.md), while `S#` in this file means a scenario.
- **Tasks** are not in this file — task breakdown is a separate downstream step.
- **Rule:** change a contract only by team agreement.
- Q1 is decided (option A, see "Resolved in this revision"); C1 rule 1 and S13 depend on it.

---

## Background

Only the MCP tool `delete_document` ([mcp.py](../../../archon_search/server/mcp.py)) removes one document; REST and the CLI can only remove the whole collection. The tool calls `SearchPipeline.delete_document` directly, falls back to a default collection, answers an unknown collection or a malformed ID with `internal_error` and an unknown document with success `{"deleted": 0}`, and deletes documents the list hides from the caller.

---

## Goal

REST, MCP and the CLI remove one document with the same rules, answers and errors, from one code path. A wrong ID or collection is reported as "not found". An admin key can delete any document in any namespace.

---

## Scope

### In Scope

- One shared delete in the service layer for REST and MCP; the CLI stays an HTTP client of REST.
- New REST route `DELETE /collections/{name}/documents/{doc_id}` and CLI command `archon-search document delete <collection> <doc_id>` with `--json`.
- MCP `delete_document` moves to the same rules: `collection` required, `namespace` argument gone, "not found" instead of "internal error" and "0 deleted"; its `store_busy` text changes.
- An admin key deletes any document in any collection of any namespace, hidden documents included.
- [BREAKING.md](../../../BREAKING.md), API and user docs, [README.md](../../../README.md), parity registry, the roadmap line and a roadmap decision for the admin reach.

### Out of Scope

- Deleting the file on disk.
- Remembering deletions so that sync never adds them again.
- Deleting by file path, or several documents at once.
- Showing hidden documents in the admin's list: roadmap S10 stays as it is.
- A confirmation prompt in the CLI.
- Admin reach into other namespaces for other actions (search, ingest, list, `collection remove`).

---

## Acceptance criteria

- REST, MCP and `document delete` remove all chunks of the document and answer how many; it is then gone from the list and from search, and other documents are intact.
- An unknown collection, an invalid name, and another namespace's collection for a normal key answer `Collection '<name>' not found`.
- An unknown, already deleted, malformed or (for a normal key) fully hidden document answers `Document not found`, and no chunks or counts change. Repeating a delete is therefore an error.
- A normal key can delete a partly hidden document; all its chunks go.
- An admin key deletes any document, hidden ones included, in any namespace's collection; counts, graph entries and the description follow-up use the owner's namespace.
- MCP `delete_document` requires `collection` and has no `namespace` argument.
- No interface takes a namespace; the server finds the owner from the collection name.
- A held collection lock answers "busy" (`store_busy`), with one text on every interface, and nothing is removed.
- `document delete` prints the result and says that a later sync or reindex can add the document again; `--json` prints only the REST body; there is no prompt.
- Delete neither waits for a running reindex, ingest or import job to finish nor refuses because of one; like every write it waits for the collection lock and can answer `store_busy`.

---

## What does NOT change

- The file on disk; no store schema, metadata column, config or data-file change, and no migration.
- The MCP tool name `delete_document`, the tool count, and the `{"deleted": int}` success body.
- Ownership for non-admin keys: the store still refuses a namespace that does not own the collection.
- Admin keys in every other action: search, ingest, list, `collection info`, `collection remove`, export and import stay in the key's own namespace.
- The document list ([documents_service.py](../../../archon_search/services/documents_service.py) `DocumentsService.list`) and the chunk ACL rule (`is_acl_allowed`).
- The other delete paths: ingest replace, sync and watcher (`delete_by_source_path`), maintenance sweeps.
- The other tools that take an optional `collection`.

---

## Known limitations / accepted trade-offs

- Delete removes from the search index; it is not a secure erase. LanceDB keeps older table versions until maintenance prunes them, shared graph nodes and community summaries may keep traces until a rebuild or graph clean-up, and existing exports and backups keep their copies. A generated collection description, and its embedding, can still reflect the deleted text until it is regenerated (the document count moves by 20 % or more, or `collection describe` rewrites it).
- The file stays on disk and returns when a synced file changes, on a folder reindex or full re-index, or at the next sync when it was added by hand to a synced folder. A document sent as text cannot be restored from disk.
- A reindex, ingest or import running on the same collection may add the document back. A document over 512 chunks that is being saved at that moment can be left partly indexed; deleting it again fixes it.
- The default key is always an admin key, on MCP too, so a REST, MCP or CLI caller with it always has the admin reach: an agent holding it, prompt-injected or not, can delete hidden and other namespaces' documents. Give agents a non-admin key (roadmap D3). "Not found" for hidden documents applies to non-admin keys only.
- A normal key's `deleted` counts hidden chunks too, so it can exceed the list's `chunk_count`: accepted, since all chunks go.
- The admin's list still shows only its own view; for another namespace's or a hidden document the admin needs the ID from elsewhere.
- The audit line for a delete in another namespace is written only when the delete returns; one that fails after removing the chunks leaves only the error log.
- If full-text index maintenance fails after the chunks are removed, the caller gets an error although the document is gone (LanceDB 0.41 never returns deleted rows from full-text search, index updated or not); graph clean-up and the description follow-up are skipped. A repeat answers "Document not found" and retries the clean-up; the follow-up runs at the next change to the collection.
- On a very large collection the work after the lock wait can outlast the CLI's request timeout: the CLI reports a transport failure, the server may still finish, and a repeat then answers "Document not found".
- A table with rows but no metadata row (orphan) is not deletable: it answers as the list does (collection not found, or document not found for a configured folder).
- A missing `collection` or an extra `namespace` over MCP is refused by FastMCP's argument validation, without a `code`.
- Under a legacy name held by two namespaces the chunk table is shared: one delete removes the chunks for both, and only the chosen owner's counts and graph entries are updated (Q1).

---

## Approach & architecture

`DocumentsService` (Use Cases) gains `delete` beside `list`: it decides visibility, picks the owner namespace, checks the ID and calls the existing `SearchPipeline.delete_document` under that owner. REST and MCP are thin adapters; the CLI is a REST client command. For the hidden-document rule the service decides whom to check for (`visible_to`) and the store applies the chunk ACL rule under the collection lock.

### Architecture

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  CLI["CLI document delete *(new)*"]
  HELP["CLI shared helpers *(mod)*"]
  REST["REST delete route *(new)*"]
  MCP["MCP delete_document *(mod)*"]
  SCH["DocumentDeleteResponse *(new)*"]
  DIS["DeleteDocumentSchema *(rm)*"]
  FAC["services container *(mod)*"]
  SVC["DocumentsService *(mod)*"]
  TXT["service_error.py kind and wire text *(mod)*"]
  LOCK["_ingest_lock.py *(mod)*"]
  VIS["lookup_visible"]
  PIPE["SearchPipeline.delete_document *(mod)*"]
  STORE["SearchStore *(mod)*"]
  GRAPH["GraphStore"]

  CLI --> HELP
  CLI --> REST
  REST --> FAC
  REST --> SVC
  REST --> SCH
  REST --> TXT
  MCP --> FAC
  MCP --> SVC
  MCP --> SCH
  MCP --> TXT
  FAC --> SVC
  SVC --> TXT
  REST --> LOCK
  LOCK --> TXT
  SVC --> VIS
  SVC --> STORE
  SVC --> PIPE
  VIS --> STORE
  PIPE --> STORE
  PIPE --> GRAPH
  MCP -.-> PIPE
  MCP -.-> DIS

  class CLI,REST,SCH newNode;
  class HELP,MCP,FAC,SVC,TXT,LOCK,PIPE,STORE modNode;
  class DIS rmNode;
```

| Component | Change | Why |
| --- | --- | --- |
| `DocumentsService.delete` in [documents_service.py](../../../archon_search/services/documents_service.py) | modified | The one place a caller's delete is decided (C1) |
| CLI `document delete` in [cli/document.py](../../../archon_search/cli/document.py) | new | The missing interface |
| REST delete route in [routes_collections.py](../../../archon_search/server/routes_collections.py) | new | The missing interface; the CLI's seam (C3) |
| MCP `delete_document` in [mcp.py](../../../archon_search/server/mcp.py) | modified | Calls the service with the full identity; required `collection`; coded errors (C4) |
| `DocumentDeleteResponse` in [schemas.py](../../../archon_search/server/schemas.py) | new | One success model for REST and MCP (ADR 21) |
| `DeleteDocumentSchema` in [mcp_schemas.py](../../../archon_search/server/mcp_schemas.py) | removed | Replaced by the REST model |
| [container.py](../../../archon_search/services/container.py) | modified | The documents service also takes the pipeline |
| [service_error.py](../../../archon_search/services/service_error.py) | modified | `Document not found` text; new `STORE_BUSY` kind with its own detail; `STORE_BUSY_CODE` moves here |
| [_ingest_lock.py](../../../archon_search/server/_ingest_lock.py) | modified | Imports `STORE_BUSY_CODE` from `service_error.py`; its busy detail and wire answers stay |
| `SearchPipeline.delete_document` | modified | Passes the viewer namespace through; a hidden refusal skips graph clean-up and finalize; no metadata-row precheck |
| [store.py](../../../archon_search/store.py) | modified | Public owner lookup and document-ID check; hidden-document refusal under the lock (C2) |

**Layer map (and role mapping)**

| Layer | Role | Components |
| --- | --- | --- |
| Presentation | **Frontend** (CLI) | [cli/document.py](../../../archon_search/cli/document.py), [cli/_helpers.py](../../../archon_search/cli/_helpers.py) (one shared path-segment helper) |
| Use Cases | Backend | [documents_service.py](../../../archon_search/services/documents_service.py), [container.py](../../../archon_search/services/container.py), [service_error.py](../../../archon_search/services/service_error.py), [authz.py](../../../archon_search/services/authz.py) `AuthIdentity` (unchanged), [collections_service.py](../../../archon_search/services/collections_service.py) `lookup_visible` (unchanged), [pipeline.py](../../../archon_search/pipeline.py) |
| Interface Adapters | Backend | [routes_collections.py](../../../archon_search/server/routes_collections.py), [mcp.py](../../../archon_search/server/mcp.py), [schemas.py](../../../archon_search/server/schemas.py), [mcp_schemas.py](../../../archon_search/server/mcp_schemas.py), [_ingest_lock.py](../../../archon_search/server/_ingest_lock.py) |
| Entities | Backend | [acl.py](../../../archon_search/acl.py) `is_acl_allowed` (unchanged) |
| Frameworks & Drivers | Backend | [store.py](../../../archon_search/store.py), [graph_store.py](../../../archon_search/graph_store.py) (unchanged) |

**What changes**

- `DocumentsService.delete(command, caller)` follows the four rules of C1 in order: collection and owner, document ID, never-synced folder, delete. `None` means "collection not visible"; `deleted == 0` means "no such document". A failed metadata, ownership or ACL read is `METADATA_STORE_ERROR` (as in `list`) and the store's `StoreBusyError` is `STORE_BUSY`, so no adapter catches a core exception. When the owner's namespace is not the caller's and chunks were removed, the service logs one `info` audit line (caller namespace, owner namespace, collection, `doc_id`, count), like the keys service's audit lines.
- `STORE_BUSY` joins `ServiceErrorKind` (code `store_busy`, not recorded in telemetry) with its own transport-neutral detail, `collection is busy with another write; retry later`, used by delete only: MCP has no `Retry-After` header, and `STORE_BUSY_DETAIL` with every other route's answer stays as it is. `STORE_BUSY_CODE` moves from `server/_ingest_lock.py` to `service_error.py`; `_ingest_lock.py` imports it for its response, and the tests that imported it from there ([test_routes_collections.py](../../../tests/test_routes_collections.py), [test_collection_meta_rmw_race.py](../../../tests/test_collection_meta_rmw_race.py), [test_con7_sync_vs_delete.py](../../../tests/integration/test_con7_sync_vs_delete.py), [test_con12_jobless_writers_vs_delete.py](../../../tests/integration/test_con12_jobless_writers_vs_delete.py)) import it from `service_error.py`. The collection routes' `_error_response` answers the kind with `store_busy_503(error.detail)`, and the other exhaustive error tables list it as unreachable.
- The documents service takes the pipeline as a required keyword-only argument, `DocumentsService(search_store, config, *, pipeline)`; the store stays its own argument, so `list` is untouched: `build_documents_service`, `build_documents_service_from_state` (from `state.pipeline`) and the MCP factory's `_shared_documents_service` change together.
- [store.py](../../../archon_search/store.py): a public `collection_owners(name)` over the existing `_owner_namespaces` (two columns, not every collection's full row); a public `is_valid_doc_id` (full match of `_DOC_ID_RE`) that the service and the store's own checks share; `delete_document` takes an optional `visible_to` and raises a hidden-document error before removing anything.
- [pipeline.py](../../../archon_search/pipeline.py): `delete_document` passes `visible_to` and drops its metadata-row precheck (the store's ownership check stays, so a collection removed meanwhile answers 0 instead of raising). A hidden refusal propagates before graph clean-up and finalize, so a normal key cannot strip a hidden document's graph entries. Graph clean-up still runs when nothing was found, as today.
- REST: the route builds the command from the two path values and `caller_identity`, words `Collection '<name>' not found` with `_collection_not_found` and `404` `Document not found`, renders a `ServiceError` through `_error_response`, and declares `401`, `404`, `503`. No admin dependency.
- MCP: resolves `_get_request_identity` (today only the namespace is read), takes `collection` and `doc_id`, uses the shared service, answers per C4, and no longer reads `default_collection` or `pipeline`. It gets the annotations `readOnlyHint: false`, `destructiveHint: true`, `idempotentHint: false`, `openWorldHint: false`, and its description says that the file stays on disk and can return.
- CLI: `document delete` per C5. [_helpers.py](../../../archon_search/cli/_helpers.py) gets `_path_segment`, which takes the two refusal lines as parameters. `_collection_segment` calls it and keeps its texts; `document delete` calls `_path_segment` directly for both values, so its not-found lines carry no trailing period (C5). The module docstring and the `_clean` and lock-waiting-timeout comments list the new command.
- Parity and guards: the "S11 Delete document" row in [registry.py](../../../tests/parity/registry.py) names `DocumentsService.delete` and claims all three surfaces (the then unused `_REASON_1` is deleted); request and response field parity is added. [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py) bans in the route and the tool body `_DOCUMENT_BANNED_NAMES` plus `delete_document` (the tool's own-name string excepted), `pipeline`, `collection_owners` and `is_valid_doc_id`; only the factory `_shared_documents_service` may name `store` and `pipeline`.

**Key decisions**

- **Index only, and say it can return** (brief).
- **A missing document is "not found"**, and a malformed ID is the same answer (brief): a mistake must not look like success. The texts are `Collection '<name>' not found` and `Document not found`, both `404` / `not_found`.
- **One busy text for delete** (Brief 00 C5 and C8): REST, MCP and CLI answer the `STORE_BUSY` detail, so MCP `delete_document`'s text changes; other writes are unchanged.
- **A normal key gets "not found" for a fully hidden document** (brief): the list's view.
- **Admin reach is delete only** (brief): the service passes the owner's namespace to the existing ownership check, so the store gains no bypass flag.
- **Visibility is the list's rule** (`lookup_visible`); the admin branch is the only addition and lives in the service (roadmap D8).
- **Hidden check under the lock, not a second read**: no window between check and delete, and no whole-collection scan.
- **The success body stays `{"deleted": n}`**: today's MCP shape, enough for the brief's "how many chunks".
- **No confirmation prompt, no wait for jobs** (brief).

### Actors & Use Cases

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  OP["Operator"]
  RC["REST client"]
  AG["MCP agent"]
  AD["Server administrator"]
  UC1(["Delete a document via CLI *(new)*"])
  UC2(["Delete a document over REST *(new)*"])
  UC3(["Delete a document over MCP *(mod)*"])
  UC4(["Delete any namespace's document *(new)*"])
  UC5(["List documents"])

  OP --> UC1
  OP --> UC5
  RC --> UC2
  AG --> UC3
  AG --> UC5
  AD --> UC4

  class UC1,UC2,UC4 newNode;
  class UC3 modNode;
```

### Flows

#### User Flow

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;

  A["List the collection's documents"]
  B["Take the document ID"]
  C["Delete it *(new)*"]
  D{"Visible to this key?"}
  E["Read the removed chunk count *(new)*"]
  F["Collection or document not found *(mod)*"]
  G["CLI: told it can return by sync or reindex *(new)*"]

  A --> B
  B --> C
  C --> D
  D -- yes --> E
  D -- no --> F
  E --> G

  class C,E,G newNode;
  class F modNode;
```

#### Data Flow

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;

  CLI["CLI document delete *(new)*"]
  REST["REST route *(new)*"]
  MCP["MCP tool *(mod)*"]
  SVC["DocumentsService *(mod)*"]
  META["metadata rows"]
  CH["chunk table"]
  GR["graph tables"]

  CLI -- "DELETE /collections/{name}/documents/{doc_id}" --> REST
  REST -- "command and caller" --> SVC
  MCP -- "command and caller" --> SVC
  META -- "visibility and owner" --> SVC
  SVC -- "delete chunks of doc_id" --> CH
  SVC -- "subtract counts, owner row" --> META
  SVC -- "remove doc entries, owner tables" --> GR

  class CLI,REST newNode;
  class MCP,SVC modNode;
```

#### Sequence

```mermaid
sequenceDiagram
  participant A as REST or MCP adapter
  participant S as DocumentsService
  participant V as collections_service
  participant T as SearchStore
  participant P as SearchPipeline
  participant G as GraphStore

  A->>S: delete(command, caller)
  S->>V: lookup_visible
  V-->>S: visible, own row
  S->>T: collection_owners, for an admin without an own row
  T-->>S: namespaces holding a row
  S->>P: delete_document(owner, visible_to)
  P->>T: delete_document under the collection lock
  T-->>P: chunk count, or hidden refusal
  P->>G: clean the document's graph rows (not on a refusal)
  P->>P: finalize_after_removal when chunks were removed
  P-->>S: chunk count
  S-->>A: outcome or not visible
```

### Prior decisions

| Decision | Rationale | Constraint |
| --- | --- | --- |
| [ADR 20](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md): one implementation per feature in `services/`; adapters are thin; boundaries, parity and thinness enforced by test | Per-interface implementations drifted | The service imports no transport; the CLI imports only `cli/_helpers` among CLI modules; no new allowlist edge; roadmap S11 appends a dated amendment, which ADR 20 itself allows |
| [ADR 21](../../ADRs/21_one_collection_detail_and_one_way_to_list_collections.md): MCP renders REST's model; "not visible" is a result | Fixed `NOT_FOUND` text; shared response models | Service returns `None`; adapters word `Collection '<name>' not found` |
| [ADR 19](../../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md): every removal goes through `finalize_after_removal` | Counts and descriptions follow every change | Delete through `SearchPipeline`, never the store alone, with the owner's namespace |
| [ADR 17](../../ADRs/17_mcp_namespace_via_public_get_http_request.md) and [ADR 09](../../ADRs/09_mcp_http_mount_and_namespace_propagation.md): identity per request, missing identity refused | Never serve an unidentified call | The identity (namespace and admin) comes from the request, never from a tool argument |
| [ADR 01](../../ADRs/01_lancedb_as_local_vector_store.md): one LanceDB table per collection name, owned by `SearchStore` | Zero deployment | Namespace is an ownership attribute; writes take the collection lock |

Roadmap decisions that are not ADRs: D3 keeps an admin's searches and ingests in its own namespace and D8 puts authorization inside the service. This slice adds D11: an admin key may delete a document in any namespace.

### Contradictions

**Code vs. docs**

| Contradiction | Code says | Doc says | Owner |
| --- | --- | --- | --- |
| Tool errors | An unknown collection or malformed ID answers `internal_error` | [600](../../Architecture/600_api_reference_or_public_interface.md): the errors are `forbidden` and `store_busy` | doc needs updating |
| REST document routes | `GET /collections/{name}/documents` exists | [600](../../Architecture/600_api_reference_or_public_interface.md) and [01_overview.md](../../DeveloperGuide/01_overview.md): per-document operations are MCP's, REST is job-oriented | doc needs updating |

**Brief vs. reality**

The code or the brief's own decisions answer each; the owner decided the first (Q1).

| Contradiction | Brief assumes | Reality | Owner |
| --- | --- | --- | --- |
| One name, two namespaces | Open whether old data can hold it | It can: metadata rows are keyed by name and namespace, and until commit `e4228a73` (2026-08-08) an ingest from a second namespace wrote its own row | decided (Q1) |
| "The delete itself already works" | The existing delete can be reused as it is | `SearchPipeline.delete_document` raises for a never-synced folder (no row), and the store has no ACL check | code is the issue (C1, C2) |

---

## Contracts / seams

Logical, not code. TypeSpec 1.17.0: internal, MCP and CLI seams are core-construct files (compiled with `--no-emit`); REST is a TypeSpec HTTP service with an emitted OpenAPI file.

**C1 — Delete use case**  *(Interface Adapters ↔ Use Cases)* — [11_delete_document-c1-documents-service-delete.tsp](../../../tsp_contract/11_delete_document-c1-documents-service-delete.tsp)
`delete(command, caller)` answers the removed-chunk count (0 = no such document) or "not visible", or raises `METADATA_STORE_ERROR` or `STORE_BUSY`, with the rule order for collection, owner, ID and hidden documents.

**C2 — Delete and owner lookup**  *(Use Cases ↔ Frameworks & Drivers)* — [11_delete_document-c2-delete-store.tsp](../../../tsp_contract/11_delete_document-c2-delete-store.tsp)
The owner namespace keys everything; `visible_to` refuses a fully hidden document under the lock, without graph clean-up.

**C3 — REST delete route**  *(client ↔ server)* — [11_delete_document-c3-rest-delete-document.tsp](../../../tsp_contract/11_delete_document-c3-rest-delete-document.tsp), [openapi.yaml](../../../tsp_contract/11_delete_document-c3-rest-delete-document.openapi.yaml)
`200` with `deleted`, `401`, `404` (collection or document), plain-text `500`, `503` (`store_busy` or `metadata_store_error`); `422` is FastAPI's unused default.

**C4 — MCP `delete_document`**  *(client ↔ server over MCP)* — [11_delete_document-c4-mcp-delete-document-tool.tsp](../../../tsp_contract/11_delete_document-c4-mcp-delete-document-tool.tsp)
Two required arguments, the same success body, coded in-band errors.

**C5 — CLI `document delete`**  *(Presentation ↔ REST)* — [11_delete_document-c5-cli-document-delete.tsp](../../../tsp_contract/11_delete_document-c5-cli-document-delete.tsp)
Segment encoding and local refusals, request timeout, text lines, `--json`, exit codes and streams.

---

## Data

No schema change and no migration. A document is the chunk rows sharing one `doc_id`; ownership is the metadata row's namespace.

```mermaid
erDiagram
  meta["_archon_collection_meta"] {
    string name
    string namespace
    int doc_count
    int chunk_count
  }
  chunks["chunk table per collection name"] {
    string doc_id
    string chunk_id
    list acl
  }
  graph_rows["graph tables per namespace and collection"] {
    string doc_id
    string source_doc_id
  }

  meta }o--o| chunks : "names"
  meta ||--o{ graph_rows : "keys"
```

**Migration notes**

- None. Legacy names with two metadata rows are not rewritten (Q1).

**Entity model changes**

- None stored. The service adds its command and outcome types.

---

## Scenarios #tester-role

"All three" means REST `DELETE /collections/{name}/documents/{doc_id}`, MCP `delete_document` and `archon-search document delete`. A "normal key" is a non-admin key.

| id | Scenario (Given / When / Then) |
| --- | --- |
| **S1** | **Given** a collection with several documents · **When** one is deleted on each of all three · **Then** each answers its chunk count, the document is gone from the list and from search, the others are intact and the counts drop |
| **S2** | **Given** a successful CLI delete · **When** run in text mode and with `--json` · **Then** text shows the result line and the "can add it again" note with no prompt; `--json` prints only `{"deleted": n}` |
| **S3** | **Given** a collection with one document · **When** it is deleted · **Then** the collection still exists and lists empty with total 0 |
| **S4** | **Given** an unknown collection, an invalid name or another namespace's collection, and a normal key · **When** deleting on all three · **Then** `Collection '<name>' not found` (`404`, `not_found`, exit 1; the CLI line is `Error: Collection '<name>' not found`, a name holding `/` included) and nothing is removed |
| **S5** | **Given** an unknown or already deleted document ID · **When** deleting on all three · **Then** `Document not found`, never "0 deleted" or "internal error" |
| **S6** | **Given** a malformed ID (short, uppercase, non-hex, trailing newline) · **When** deleted · **Then** `Document not found` with no delete call to the store; with an unknown collection as well, the collection answer wins (the CLI's local refusal of S26 excepted) |
| **S7** | **Given** a document fully hidden from a normal key · **When** that key deletes it by ID · **Then** `Document not found`, and its chunks and counts are untouched |
| **S8** | **Given** a partly hidden document · **When** a normal key deletes it · **Then** all its chunks go, hidden ones included, and the count covers them |
| **S9** | **Given** a document hidden from the admin, in its own namespace or another · **When** an admin deletes it · **Then** it is removed |
| **S10** | **Given** another namespace's collection · **When** an admin key deletes a document on all three · **Then** it is removed; the owner's list and counts are updated and nothing is created under the admin's namespace |
| **S11** | **Given** the same admin and foreign collection · **When** it lists, searches, ingests or removes the collection · **Then** it behaves as before this slice |
| **S12** | **Given** a configured folder never synced, with or without a leftover table · **When** a delete is asked by the default namespace or an admin · **Then** `Document not found`; from a normal key of another namespace, `Collection '<name>' not found`; a leftover table not in the config is "collection not found" |
| **S13** | **Given** a legacy name with metadata rows in two namespaces · **When** an admin deletes · **Then** its own row is used if it has one, else `default`'s, else the first namespace in sort order; the chunks are gone for both |
| **S14** | **Given** the same legacy name · **When** a normal key of either owning namespace deletes · **Then** it works as today, under its own row |
| **S15** | **Given** an MCP call without `collection`, or with `namespace` · **When** it runs · **Then** it is refused by argument validation and nothing is deleted |
| **S16** | **Given** no valid key or no request identity · **When** REST or MCP is called · **Then** it is refused and nothing is read |
| **S17** | **Given** another write holding the collection past the lock timeout · **When** deleting · **Then** REST `503` `store_busy` with `Retry-After`, MCP `store_busy`, CLI one line with the retry hint and exit 1; nothing is removed |
| **S18** | **Given** unreadable collection metadata, or a failed ownership or ACL read under the lock · **When** deleting · **Then** REST `503`, MCP `metadata_store_error`, CLI exit 1; nothing is removed |
| **S19** | **Given** a collection re-created by another namespace, or removed, between the service's lookup and the delete · **When** the delete runs · **Then** "collection not found" if re-created, `Document not found` if only removed, and no other namespace's data is touched |
| **S20** | **Given** a queued or running reindex, ingest or import job on the collection and a free collection lock · **When** deleting · **Then** the delete neither waits for the job to finish nor refuses |
| **S21** | **Given** graph clean-up that fails · **When** deleting · **Then** the delete succeeds; a repeat answers `Document not found` and retries the clean-up |
| **S22** | **Given** full-text index maintenance that fails after the chunks are removed · **When** deleting · **Then** the caller gets an error, search (full-text and vector) and the list no longer return the document, and a repeat answers `Document not found` and runs the graph clean-up |
| **S23** | **Given** a partly indexed document (some of its batches stored) · **When** deleted · **Then** all stored chunks go |
| **S24** | **Given** a deleted document whose file is still in the folder · **When** the folder is reindexed · **Then** the document is listed again; the file was never touched |
| **S25** | **Given** a synced folder · **When** the next sync runs · **Then** an unchanged synced file stays deleted, while a changed file or a hand-added one comes back |
| **S26** | **Given** a CLI `doc_id` or collection that is empty, holds `/`, `?`, `#` or is only dots · **When** `document delete` runs · **Then** no other route or document is touched. Refused before any request: an empty collection (the empty-name line), a collection holding `/` (`Error: Collection '<name>' not found`), an empty `doc_id` or one holding `/` (`Error: Document not found`, whatever the collection). The rest is sent encoded and the server answers "not found" |
| **S27** | **Given** a rejected key, an unreachable server, an unexpected status or a wrong-shape body · **When** `document delete`, with or without `--json` · **Then** one clean line on stderr, exit 1, no traceback |
| **S28** | **Given** an unexpected failure or a response that fails validation · **When** the MCP tool runs · **Then** `internal_error` or `schema_validation_error` with no internal detail |
| **S29** | **Given** the upgraded server and CLI · **When** tools and commands are listed · **Then** `delete_document` requires `collection` and `doc_id` and has no `namespace`, the tool count is unchanged and `document --help` shows `delete` |
| **S30** | **Given** ingest replace, sync, watcher and maintenance removals · **When** they run · **Then** they behave as before |
| **S31** | **Given** graph entries and a description lifecycle · **When** an admin deletes in another namespace's collection, and a normal key deletes a fully hidden document · **Then** the first cleans the graph and finalizes under the owner's namespace and writes the audit line; the second does neither and writes none |

---

## Frontend — Presentation (CLI) #frontend-role

**Scope:** `document delete <collection> <doc_id>` in [cli/document.py](../../../archon_search/cli/document.py), per C5, modelled on its `list` command and the helpers in [_helpers.py](../../../archon_search/cli/_helpers.py): the shared path-segment helper, `_resolve_api_key`, `_send_or_exit`, `_error_message`, `_object_body_or_exit`, `_echo_json`, `_clean`. Unlike `list`, it passes the lock-waiting timeout and prints the server's `detail` for a `404`, since there are two causes. Do not copy the older error handling of `collection remove`. Writes its own tests.
**Owns layer:** Presentation.

**Done when**

- [ ] One `DELETE` request is sent, with no prompt and no namespace option; success prints the result line and the return note — S1, S2
- [ ] `--json` prints the REST body as the only stdout, with the same exit codes — S2
- [ ] Both `404` texts and the busy answer come from the server, cleaned — S4, S5, S17
- [ ] `doc_id` and the collection are each one encoded segment through one helper; empty and `/` values are refused before any request — S26
- [ ] Every failure prints one cleaned line and exits 1 with no traceback — S18, S27
- [ ] `document --help` shows `delete` — S29
- [ ] [test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py) stays green with no new allowlist entry

---

## Backend — Entities · Use Cases · Adapters · Frameworks (Python) #backend-role

**Scope:** the service method, the store and pipeline additions, the REST route, the MCP tool, the removed schema, parity, guards and snapshots. Writes both unit and integration tests for its tasks, starting with characterization tests of the behaviour that stays (ownership refusal for normal keys, graph and count upkeep, no phantom search hits).
**Owns layers:** Entities, Use Cases, Interface Adapters, Frameworks & Drivers.

**Done when**

- [ ] `DocumentsService.delete` alone decides visibility, owner, ID check and `visible_to`, in C1's order; the store applies the ACL rule under the lock — S4–S6, S9, S10, S12–S14
- [ ] Ownership refusal for a normal key is unchanged, and no other action gains admin reach — S4, S11
- [ ] A fully hidden document is refused under the lock with no graph clean-up or finalize; a partly hidden one is removed whole — S7, S8, S31
- [ ] Every namespace-keyed step (metadata row, graph tables, finalize) gets the owner's namespace — S10, S31
- [ ] A running job, failed clean-up or index maintenance, a partly indexed document and a later sync behave as their scenarios say — S20–S23, S25
- [ ] Busy, metadata failure and a vanished collection are answered as C1, C3 and C4 say — S17–S19
- [ ] The REST route only builds the command, calls the service and words the answer; both [server](../../../tests/server/openapi_snapshot.json) and [contract](../../../tests/contract/openapi_snapshot.json) snapshots are regenerated — S1, S16
- [ ] MCP `delete_document` requires `collection`, passes the full identity and answers per C4; `DeleteDocumentSchema` is gone — S15, S28, S29
- [ ] Other removal paths pass their tests unchanged — S30
- [ ] The parity row and field parity are filled ([registry.py](../../../tests/parity/registry.py), [field_registry.py](../../../tests/parity/field_registry.py), [field_parity.py](../../../tests/parity/field_parity.py)) and [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py) covers the route and the tool with the banned names above, its clean fixtures following the new factory arguments
- [ ] Tests that pin changed behaviour are updated or deleted in the same commit, never re-pinned: [test_mcp.py](../../../tests/test_mcp.py), [test_mcp_schemas.py](../../../tests/test_mcp_schemas.py), [test_mcp_namespace_propagation_be5.py](../../../tests/server/test_mcp_namespace_propagation_be5.py), [test_mcp_error_responses.py](../../../tests/server/test_mcp_error_responses.py), [test_mcp_fail_closed.py](../../../tests/server/test_mcp_fail_closed.py), [test_no_internal_error_leak_mcp.py](../../../tests/server/test_no_internal_error_leak_mcp.py), [test_mcp_cancel_on_disconnect.py](../../../tests/server/test_mcp_cancel_on_disconnect.py), [test_mcp_slice1_be3.py](../../../tests/integration/test_mcp_slice1_be3.py), [test_mcp_slice2_be7.py](../../../tests/integration/test_mcp_slice2_be7.py), [test_secfix_cross_namespace_write.py](../../../tests/integration/test_secfix_cross_namespace_write.py) (its foreign-namespace case uses a non-admin key and stays "like a missing collection"), [test_pipeline_search.py](../../../tests/pipeline/test_pipeline_search.py) and [test_description_request_every_path.py](../../../tests/pipeline/test_description_request_every_path.py) (pin the removed metadata-row precheck), [test_service_error.py](../../../tests/services/test_service_error.py) (the closed kind set and its count), the `_ERROR_TABLE` of each route adapter test in [tests/server](../../../tests/server) (one `STORE_BUSY` row each), [test_no_wire_str_exc.py](../../../tests/test_no_wire_str_exc.py) (delete the stale `delete_document` `StoreBusyError` allowlist entry), [test_documents_service.py](../../../tests/services/test_documents_service.py) (passes the new `pipeline` argument), [test_e2d_be4_pipeline_delete_mentions.py](../../../tests/test_e2d_be4_pipeline_delete_mentions.py) (expects `ValueError` and no graph hook from the removed precheck)

---

## Tester #tester-role

**Scope:** the tester owns **e2e and manual** tests plus the project close-out. **Unit and integration** tests belong to the implementing dev, who also updates the existing tests this change breaks.

E2e runs in-process with `make_real_app` ([conftest.py](../../../tests/integration/conftest.py)) and `cli_against_app` ([_cli_testclient_bridge.py](../../../tests/_cli_testclient_bridge.py)); [test_list_documents_e2e.py](../../../tests/integration/test_list_documents_e2e.py) shows seeding under any namespace with `acl`, and [test_secfix_cross_namespace_write.py](../../../tests/integration/test_secfix_cross_namespace_write.py) the two-namespace setup. Delete mutates, so each interface gets its own document. One new e2e file, `tests/integration/test_delete_document_e2e.py`; no new smoke test.

**Allocation** — each scenario at the cheapest level that proves it *(unit + integration are dev-written; e2e + manual are the tester's tasks)*

| Scenario | Cheapest level |
| --- | --- |
| S1, S2, S3, S4, S5, S7, S8, S9, S10, S24 | e2e |
| S6, S11, S12, S13, S14, S15, S16, S17, S18, S31 | integration |
| S19, S20, S21, S22, S23, S25, S26, S27, S28, S30 | integration |
| S29 | unit |

For S11, [test_secfix_cross_namespace_write.py](../../../tests/integration/test_secfix_cross_namespace_write.py) already pins admin ingest and archive access; add one REST check for list, search and `collection remove`. S31 needs a recording description lifecycle and a graph store, which `make_real_app` does not give by default.

**Manual** (checklist `tests/integration/test_delete_document_manual_checklist.md`, roadmap definition of done item 8): a smoke run against a real installed server on all three interfaces with the default key and a non-admin key in a second namespace (S1, S4, S10); a real agent over MCP reads the new description and errors; documentation sweep.

**Done when**

- [ ] The e2e set passes — S1–S5, S7–S10, S24
- [ ] The default test suite, `uvx ruff@0.17.3 check .` and the 85% coverage gate pass (roadmap definition of done item 7)
- [ ] Manual checks pass, [BREAKING.md](../../../BREAKING.md) and its index row included: required `collection` with no default fallback, `namespace` argument removed (no more `forbidden`), unknown collection and malformed ID from `internal_error` to `not_found`, unknown document from `{"deleted": 0}` to `not_found`, fully hidden documents no longer deletable by a non-admin, admin keys (MCP included) reaching other namespaces, the `store_busy` text of MCP `delete_document` becoming `collection is busy with another write; retry later`, `DeleteDocumentSchema` removed, the new REST route and CLI command
- [ ] Close-out: the Documentation update list is worked through; roadmap S11 is ticked and D11 added in [roadmap.md](./roadmap.md); [learnings.md](../../../learnings.md) was read before the work and is updated as the root [CLAUDE.md](../../../CLAUDE.md) requires

---

## Documentation update

- [ ] [11_delete_document-brief.md](./11_delete_document-brief.md) — *no change needed* (source brief)
- [ ] [11_delete_document-team-plan.md](./11_delete_document-team-plan.md) — *new feature* (this file)
- [ ] [roadmap.md](./roadmap.md) — *new feature* (tick roadmap S11; decision D11 extending D3)
- [ ] [BREAKING.md](../../../BREAKING.md) — *new feature*
- [ ] [03_breaking_changes_index.md](../../MigrationGuide/03_breaking_changes_index.md) — *new feature*
- [ ] [20_application_service_layer_with_enforced_boundaries_and_interface_parity.md](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) — *new feature* (dated roadmap S11 amendment, admin reach included; no new ADR)
- [ ] [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) — *contradiction with code* (tool row and errors; the "MCP does documents, REST does jobs" sentence; new REST route and CLI command)
- [ ] [01_overview.md](../../DeveloperGuide/01_overview.md) — *contradiction with code* (per-document operations are not MCP-only, about line 16; the response-validation row, about line 26)
- [ ] [520_api_design_and_contracts.md](../../Architecture/520_api_design_and_contracts.md) — *new feature* (`delete_document` leaves the MCP-only list)
- [ ] [120_services_and_integration_architecture.md](../../Architecture/120_services_and_integration_architecture.md) — *new feature* (tool mapping row becomes `DocumentsService.delete`; `document delete` in the CLI client paragraph)
- [ ] [130_data_architecture_and_persistence.md](../../Architecture/130_data_architecture_and_persistence.md) — *new feature* (the delete path: FTS maintenance and finalize caller)
- [ ] [110_component_catalog_and_layer_breakdown.md](../../Architecture/110_component_catalog_and_layer_breakdown.md) — *new feature* (documents service, routes, `mcp_schemas.py`, `store.py`, `cli/document.py` rows)
- [ ] [140_error_handling_strategy.md](../../Architecture/140_error_handling_strategy.md) — *new feature* (document delete errors)
- [ ] [150_security_and_privacy_architecture.md](../../Architecture/150_security_and_privacy_architecture.md) — *new feature* ("the admin key included" gets the delete exception)
- [ ] [200_testing_strategy.md](../../Architecture/200_testing_strategy.md) — *new feature* (parity and thinness coverage)
- [ ] [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md) — *new feature* (tool row, validation sentence, default-collection list, the "`delete_document` is MCP-only" sentence)
- [ ] [06_error_handling.md](../../DeveloperGuide/06_error_handling.md) — *new feature* (MCP: `forbidden` loses `delete_document`; `not_found`, `metadata_store_error`, `store_busy`. REST table: the new DELETE route's `404` and `503` rows)
- [ ] [07_versioning_and_breaking_changes.md](../../DeveloperGuide/07_versioning_and_breaking_changes.md) — *new feature* (MCP schema list)
- [ ] [01_threat_model.md](../../SecurityGuide/01_threat_model.md) — *new feature* (admin reach over REST, MCP or CLI, a prompt-injected agent included; cross-namespace delete is no longer refused for admin)
- [ ] [02_authentication_and_keys.md](../../SecurityGuide/02_authentication_and_keys.md) — *new feature* (what an admin key can do)
- [ ] [03_authorization_and_acl.md](../../SecurityGuide/03_authorization_and_acl.md) — *new feature* ("refused for every key, admin included" gets the delete exception; hidden documents on delete)
- [ ] [70_key_management_and_rotation.md](../../OperatorGuide/70_key_management_and_rotation.md) — *new feature* (admin capability list)
- [ ] [40_running_the_server.md](../../UserManual/40_running_the_server.md) — *new feature* (route table; CLI commands that need the server)
- [ ] [50_ingestion_and_collections.md](../../UserManual/50_ingestion_and_collections.md) — *new feature* (`document delete`, that a deleted document can return, and the description triggers that name MCP `delete_document` only)
- [ ] [90_export_import.md](../../UserManual/90_export_import.md) — *new feature* (removal is no longer MCP-only)
- [ ] [140_running_with_docker.md](../../UserManual/140_running_with_docker.md) — *new feature* (command table)
- [ ] [README.md](../../../README.md) — *new feature* (tool line, CLI command)
- [ ] [AGENTS.md](../../../AGENTS.md) — *new feature* (services and CLI module list)
- [ ] [CLAUDE.md](../../../CLAUDE.md) — *new feature* (service symbols; the "Authorization is enforced" invariant records that an admin delete crosses namespaces by acting under the owner's)
- [ ] [tests/CLAUDE.md](../../../tests/CLAUDE.md) — *new feature* (parity and thinness coverage)
- [ ] [learnings.md](../../../learnings.md) — *new feature* (read before work, update within its caps)
- [ ] [CHANGELOG.md](../../../CHANGELOG.md) — *no change needed*

**Consulted (read-only)**

- [00_service_layer_foundation_brief.md](./00_service_layer_foundation_brief.md), [10_list_documents-brief.md](./10_list_documents-brief.md), [10_list_documents-team-plan.md](./10_list_documents-team-plan.md) — rules and slice conventions
- [sync.py](../../../archon_search/sync.py) — when a deleted file is added again

---

## Open questions

None.

**Resolved in this revision**

- **Q1, one name under two namespaces** (owner decision 2026-12-30): an admin delete acts on the admin's own row if it has one, else `default`'s, else the first namespace in sort order. The chunks go for both; the other row's counts and graph entries stay stale. Rejected: updating every owner (lasting code for data from before 2026-08-08 only) and refusing until a row is removed (breaks "an admin deletes any document").
- **Counts and follow-up use the owner's namespace** (brief): the service passes the owner to store, graph and finalize.

---

## References

- **Brief:** [11_delete_document-brief.md](./11_delete_document-brief.md)
- **Tasks:** [11_delete_document-tasks.md](./11_delete_document-tasks.md)
