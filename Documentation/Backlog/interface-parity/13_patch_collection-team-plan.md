---
id: 13-PATCH
feature: Change a collection's settings on REST, MCP and CLI
brief: 13_patch_collection-brief.md
purpose: Operators, agents and REST clients change a collection's search model or default expiry under one set of rules, on every visible collection, and no accepted change is impossible to finish.
audience: Maintainers of archon-search and the coding agents that build roadmap slice S13 without memory of this discussion.
status: planned
roles: [frontend, backend, tester]
architecture: clean
---

# 13-PATCH · Change a collection's settings on REST, MCP and CLI — Team Plan

**Story Points:** 13 — estimated 2026-12-31 with /estimate

**How to read this file**

- **Architecture approach:** Clean Architecture (default; no override skill was requested). **Layers:** Presentation · Use Cases · Interface Adapters · Entities · Frameworks & Drivers. In this repo (ADR 20): Use Cases are [services](../../../archon_search/services); Interface Adapters are [server](../../../archon_search/server); Presentation is [cli](../../../archon_search/cli); Entities are [collection_meta.py](../../../archon_search/collection_meta.py); Frameworks & Drivers are [store.py](../../../archon_search/store.py) and the job store.
- **Deployment:** client+server. The CLI is an HTTP client of REST (**Frontend**); REST and MCP are adapters in one server process (**Backend**).
- **Contracts** are TypeSpec `.tsp` files in [tsp_contract](../../../tsp_contract); the two REST seams also have an emitted OpenAPI file.
- **Role tags** (`#frontend-role`, `#backend-role`, `#tester-role`) mark each role-owned section. IDs (`S#`, `C#`) are the traceability thread; "roadmap S13" is this slice in the [roadmap](./roadmap.md), while `S#` in this file means a scenario.
- **Tasks** are not in this file — task breakdown is a separate downstream step.
- **Rule:** change a contract only by team agreement.

---

## Background

Changing a collection's model or default expiry is written twice, with no service: `patch_collection` in [routes_collections.py](../../../archon_search/server/routes_collections.py) and `update_collection` in [mcp.py](../../../archon_search/server/mcp.py). Only MCP refuses a model with another vector size, only REST sets the expiry, and the CLI has neither. Both, and the pending-migrations, migrate and reindex-metadata routes, answer "not found" for a collection that the list shows but that is not in the config file or has no stored record. A model change on a collection without a source folder is accepted and then stays pending for ever, because its reindex reads nothing.

---

## Goal

REST, MCP and the CLI apply the same rules to the same change. A collection the caller can see is never reported as missing by these operations, and no accepted change is impossible to finish.

---

## Scope

### In Scope

- One `update` use case in the service layer for REST and MCP; the CLI stays an HTTP client of REST.
- MCP `update_collection` gains `default_ttl_seconds`; `embedding_model` becomes optional.
- New CLI command `archon-search collection update <name> [--model <model>] [--default-ttl <seconds> | --no-default-ttl]`.
- Every interface refuses a model whose vector size differs from the stored vectors.
- Patch, pending migrations, migrate and reindex-metadata work on every collection the caller can see (roadmap D12), the existing CLI commands `collection migrate` and `collection reindex-metadata` included.
- Folder sync embeds with the model of the record as it stands during its write, so a switch is honoured by the files that follow.
- [BREAKING.md](../../../BREAKING.md), user documentation, parity registry and the roadmap line.

### Out of Scope

- MCP tools for migrate and reindex-metadata (roadmap S18, S19).
- Reindex that rebuilds a collection at a new vector size.
- Changing the description: it has its own commands and tools.
- Changing the expiry of content that is already stored.
- Admin-only rules: any key changes collections in its own namespace.

---

## Acceptance criteria

- The same request gives the same result and the same collection detail on REST, MCP and `collection update --json`.
- A request is applied whole or not at all, in one row write.
- Omitted keeps the value; `null` (CLI: `--no-default-ttl`) removes the default expiry; the range is 1 to 2147483647 everywhere.
- A model with another vector size is refused on all three, also after all documents were deleted.
- A collection without a source folder accepts an expiry and refuses another model with that reason.
- Setting the current model again is allowed on every visible collection and cancels a pending switch, a stuck one included, except while a reindex runs or is cancelling.
- While a reindex runs, an expiry change is accepted and a change of the model state is a conflict.
- Patch, pending migrations, migrate and reindex-metadata answer "not found" only for a name the caller cannot see.
- A configured folder with nothing indexed accepts an expiry (its first files get it), switches model at once, and has nothing to migrate or reindex.
- When the model change needs a reindex, the CLI names `collection reindex <name>`.

---

## What does NOT change

- The REST request and success shapes (a boolean expiry aside), the 404 and 409 texts and the lock-timeout 503 body of `PATCH`; MCP's parameter name `collection_name` and its existing error codes.
- The model state machine for allowed changes: same model or same pending model is no change, the current model cancels a pending switch, stored chunks make the new model pending, no chunks switch it at once and drop the description vector.
- A body or call with neither setting is accepted and changes nothing.
- Visibility and namespaces: the list's rule; no admin reach into another namespace.
- The store schema: no new column, no migration.
- `collection reindex`, the reindex task, the description routes, and how ingest and sync apply the default expiry.

---

## Known limitations / accepted trade-offs

- `collection reindex` and the description and describe routes still answer "not found" for a configured folder with no record; D12 does not list them, and such a folder has nothing to re-read.
- A default expiry saved on a configured folder creates its record: the folder then shows as `searchable` with no documents, and its name is taken by the default namespace.
- A collection whose chunk table predates the expiry columns accepts a default that ingest drops until `collection migrate` is run (today's behaviour, described in [130_ttl_and_scoping.md](../../UserManual/130_ttl_and_scoping.md)); this slice makes that command work for every visible collection.
- "Has a source folder" means "is named in the config file", as the reindex route decides it; the folder on disk is not checked.
- An MCP ingest picks its embedder just before it registers as a writer; a switch landing between the two is not detected.
- A default changed while a folder ingest or reindex runs does not reach that run.
- An invisible name sent with an out-of-range or boolean expiry is refused for the value on REST (`422`) and the CLI (usage error) and answered "not found" on MCP; neither answer reveals anything about the collection.
- `migrate` applies its column migrations to every collection in the store, so a key that can now reach a collection outside the config file changes other namespaces' tables too (additive and repeatable; today only config-named collections reach it). Admin-only rules are out of the brief's scope.

---

## Approach & architecture

`CollectionsService` (Use Cases) gains `update` beside `list` and `detail` and becomes the only home of the change rules; REST and MCP translate. The three upkeep routes stay where they are (roadmap S18 and S19 move them) and only swap their two "not found" gates for the list's visibility rule.

### Architecture

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  CLIU["CLI collection update *(new)*"]
  CLIR["CLI detail renderer *(mod)*"]
  REST["REST patch_collection *(mod)*"]
  UPK["REST pending, migrate, reindex-metadata *(mod)*"]
  MCP["MCP update_collection *(mod)*"]
  FAC["services container *(mod)*"]
  SVC["CollectionsService *(mod)*"]
  ERR["ServiceErrorKind *(mod)*"]
  VIS["lookup_visible"]
  CFG["configured_collection_paths"]
  MOD["validate_embedding_model"]
  JOBS["JobStore"]
  STORE["SearchStore *(mod)*"]
  SYNC["SearchCollectionSync *(mod)*"]
  CONST["constants.py expiry bounds *(mod)*"]

  CLIU --> CLIR
  CLIU --> REST
  REST --> FAC
  MCP --> FAC
  FAC --> SVC
  SVC --> VIS
  SVC --> CFG
  SVC --> MOD
  SVC --> JOBS
  SVC --> STORE
  SVC --> ERR
  SVC --> CONST
  UPK --> VIS
  UPK --> STORE
  UPK --> JOBS
  SYNC --> STORE

  class CLIU newNode;
  class CLIR modNode;
  class REST modNode;
  class UPK modNode;
  class MCP modNode;
  class FAC modNode;
  class SVC modNode;
  class ERR modNode;
  class STORE modNode;
  class SYNC modNode;
  class CONST modNode;
```

*Scope limited to change neighbourhood: the changed components and what they call directly; the ingest routes and reindex, which only read the settings, are left out.*

| Component | Change | Why |
| --- | --- | --- |
| CLI `collection update` | new | The missing CLI surface |
| CLI detail renderer | modified | The field lines of `collection info` are extracted so both commands print them |
| `CollectionsService` | modified | Gains `update`, the one place of the rules |
| services container | modified | The service needs the job store |
| `ServiceErrorKind` | modified | New conflict kind for a running reindex, with a row in every REST error table |
| `patch_collection`, `update_collection` | modified | Thin adapters; MCP gains the expiry |
| pending, migrate, reindex-metadata routes | modified | List visibility; nothing-to-do answers without a record |
| `SearchStore` | modified | `reindex_metadata` answers zero counts when there is no chunk table |
| folder sync | modified | Picks its embedder from the record read inside its write |
| `constants.py` | modified | The expiry bounds move out of the server package, so the service can use them |

**Layer map (and role mapping)**

| Layer | Role | Components |
| --- | --- | --- |
| Presentation | **Frontend** | [cli/collection.py](../../../archon_search/cli/collection.py) |
| Use Cases | Backend | [collections_service.py](../../../archon_search/services/collections_service.py), [service_error.py](../../../archon_search/services/service_error.py), [container.py](../../../archon_search/services/container.py), [model_validation.py](../../../archon_search/model_validation.py), [sync.py](../../../archon_search/sync.py) (changed) |
| Interface Adapters | Backend | [routes_collections.py](../../../archon_search/server/routes_collections.py), [mcp.py](../../../archon_search/server/mcp.py), [schemas.py](../../../archon_search/server/schemas.py) |
| Entities | Backend | [collection_meta.py](../../../archon_search/collection_meta.py) (unchanged) |
| Frameworks & Drivers | Backend | [store.py](../../../archon_search/store.py), [jobs/store.py](../../../archon_search/jobs/store.py) |

**What changes**

- Order of an update (C1): visibility, values, row read under the lock, source folder, vector size, running reindex, write in progress, one write.
- "Current model" is the effective one, so naming the global default on an unpinned collection is no change (today it becomes a pending switch).
- Another model is refused without a source folder or at another vector size even when it is already pending, so a stuck switch is never accepted again.
- Re-setting the current model during a reindex is accepted when nothing is pending; a cancel is refused, because the running reindex promotes its target whatever the row says. A `CANCELLING` job counts as running.
- A switch that would happen at once is refused as busy while an ingest writes the collection, the signals `DELETE /collections/{name}` already uses.
- A configured folder without a record gets one only for an expiry or a real model change.
- Upkeep routes: without a record, pending is empty, migrate applies nothing and reindex-metadata saves a job already DONE with zero counts, without calling the store; no metadata row is written.
- Folder sync (startup, resume, update, watcher) reads the record after it registers as a writer and embeds with that model, or skips the write and reports the sync error when the model cannot be loaded (no fallback to the global one); today a folder without a chunk table is embedded with the global model whatever its record says, which after a switch at once would leave wrong vectors.

**Key decisions (from the brief)**

- Refuse another vector size at once; this reverses the REST behaviour of commit `5f760c60` (roadmap D13).
- No source folder: expiry accepted, model change refused with that reason.
- A visible collection never answers "not found"; an invisible name still does.
- One CLI command; MCP follows REST for omitted and `null`.

### Actors & Use Cases

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  OP["Operator"]
  AG["Agent"]
  RC["REST client"]
  UC1(["Change search model *(mod)*"])
  UC2(["Set or remove default expiry *(mod)*"])
  UC3(["Check and run migrations *(mod)*"])
  UC4(["Refresh chunk metadata *(mod)*"])
  UC5(["Reindex a collection"])

  OP --> UC1
  OP --> UC2
  OP --> UC3
  OP --> UC4
  OP --> UC5
  AG --> UC1
  AG --> UC2
  RC --> UC1
  RC --> UC2
  RC --> UC3
  RC --> UC4

  class UC1 modNode;
  class UC2 modNode;
  class UC3 modNode;
  class UC4 modNode;
```

### Flows

#### User Flow

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  A["collection update name, model and/or expiry *(new)*"]
  B{"Visible?"}
  NF["Not found"]
  C{"Another model asked?"}
  D{"Source folder and same vector size? *(mod)*"}
  RF["Refused with the reason, nothing saved *(mod)*"]
  E{"Model state changes during a reindex or write?"}
  BS["Conflict or busy, nothing saved *(mod)*"]
  F["All applied, detail shown"]
  G{"Model pending?"}
  H["Run collection reindex name"]

  A --> B
  B -- no --> NF
  B -- yes --> C
  C -- no --> E
  C -- yes --> D
  D -- no --> RF
  D -- yes --> E
  E -- yes --> BS
  E -- no --> F
  F --> G
  G -- yes --> H

  class A newNode;
  class D modNode;
  class RF modNode;
  class BS modNode;
```

#### Data Flow

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  CLI["CLI collection update *(new)*"]
  REST["REST PATCH *(mod)*"]
  MCP["MCP update_collection *(mod)*"]
  SVC["CollectionsService.update *(new)*"]
  CONF["Config folders"]
  CHUNKS["Chunk table"]
  JOBS["Job store"]
  META["Collection metadata row"]

  CLI -- "PATCH" --> REST
  REST -- "command" --> SVC
  MCP -- "command" --> SVC
  CONF -- "source folder" --> SVC
  CHUNKS -- "vector size, chunk count" --> SVC
  JOBS -- "running reindex or write" --> SVC
  SVC -- "one write, may create the row" --> META

  class CLI newNode;
  class REST modNode;
  class MCP modNode;
  class SVC newNode;
```

#### Sequence

*Skipped: the data flow shows every exchange; the order of the checks is in the user flow and C1.*

### Prior decisions

| Decision | Rationale | Constraint |
| --- | --- | --- |
| [ADR 20](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md): one implementation per feature in `services/`; thin adapters; boundaries, parity, field parity and thinness enforced by test | Per-interface implementations drifted | The service imports no transport; no new allowlist edge; roadmap S13 appends a dated entry to its Amendments section, as ADR 20 prescribes, recording D12 (with the reach of `migrate`) and D13 |
| ADR 20 amendments: `ServiceError` is a closed set with one REST table per route module; "not visible" is a result; visibility is `lookup_visible`; services are built by the container | One error translation, one membership rule | The service returns `None` for invisible; no second visibility rule; the new kind gets a row in every table |
| [ADR 21](../../ADRs/21_one_collection_detail_and_one_way_to_list_collections.md): one collection detail for PATCH and `update_collection` | MCP and REST described a collection differently | Answer `detail_of` or `detail` with the lifecycle overlay; no new response shape |
| [ADR 18](../../ADRs/18_pytorch_runtime_replaces_fastembed.md): supported models are specs with a dimension | Models are verified one by one | The size check compares the spec dimension with the stored one; no model is loaded |
| [ADR 17](../../ADRs/17_mcp_namespace_via_public_get_http_request.md) and [ADR 09](../../ADRs/09_mcp_http_mount_and_namespace_propagation.md): identity per request, missing identity refused | Never serve an unidentified call | The namespace comes from the request |
| [ADR 01](../../ADRs/01_lancedb_as_local_vector_store.md): one table per collection, one process | Zero deployment | The in-process collection lock serialises record creation against a first ingest |
| [ADR 19](../../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md): `default_ttl_seconds` is added at startup; description routes stay 404 without a record | Metadata writes need their columns | No migration; D12 is not extended to description routes |

### Contradictions

**Code vs. docs**

| Contradiction | Code says | Doc says | Owner |
| --- | --- | --- | --- |
| Vector size | REST accepts another size; MCP refuses it | [BREAKING.md](../../../BREAKING.md) and [600](../../Architecture/600_api_reference_or_public_interface.md): PATCH refuses it, and MCP has the same state machine | code is the issue (D13) |
| Pending switch | A reindex without a source folder ends DONE and never promotes the model | [50_ingestion_and_collections.md](../../UserManual/50_ingestion_and_collections.md): after reindex the model is active | code is the issue |
| Visibility | PATCH, pending, migrate and reindex-metadata 404 a collection that `GET` shows | [600](../../Architecture/600_api_reference_or_public_interface.md): configured unstored folders are visible; 404 is for unknown or other namespaces | code is the issue (D12) |
| MCP expiry | `update_collection` has no expiry argument | [130_ttl_and_scoping.md](../../UserManual/130_ttl_and_scoping.md): the same TTL parameters are available on MCP | code is the issue |

*Action:* each file is in Documentation update.

**Brief vs. reality:** none. Every claim the brief makes about today's behaviour is confirmed in the code.

---

## Contracts / seams

Logical, not code. TypeSpec 1.17.0: internal, MCP and CLI seams are core-construct files (compiled with `--no-emit`); the REST seams are TypeSpec HTTP services with emitted OpenAPI files.

**C1 — Update use case**  *(Interface Adapters ↔ Use Cases)* — [13_patch_collection-c1-collections-service-update.tsp](../../../tsp_contract/13_patch_collection-c1-collections-service-update.tsp)
`CollectionsService.update(command, caller)`: the ordered rules, the outcomes (detail, not visible, validation, reindex in progress, busy, metadata store) and when a record is created.

**C2 — REST PATCH**  *(client ↔ server)* — [13_patch_collection-c2-rest-patch-collection.tsp](../../../tsp_contract/13_patch_collection-c2-rest-patch-collection.tsp), [openapi.yaml](../../../tsp_contract/13_patch_collection-c2-rest-patch-collection.openapi.yaml)
Same shapes as today, changed refusals; what C5 consumes and C4 must match.

**C3 — REST pending, migrate, reindex-metadata**  *(client ↔ server)* — [13_patch_collection-c3-rest-collection-upkeep.tsp](../../../tsp_contract/13_patch_collection-c3-rest-collection-upkeep.tsp), [openapi.yaml](../../../tsp_contract/13_patch_collection-c3-rest-collection-upkeep.openapi.yaml)
List visibility and the nothing-to-do answers, so the two existing CLI commands need no change.

**C4 — MCP `update_collection`**  *(client ↔ server over MCP)* — [13_patch_collection-c4-mcp-update-collection-tool.tsp](../../../tsp_contract/13_patch_collection-c4-mcp-update-collection-tool.tsp)
Optional model, expiry with omitted distinct from `null`, detail or coded in-band error.

**C5 — CLI `collection update`**  *(Presentation ↔ REST)* — [13_patch_collection-c5-cli-collection-update.tsp](../../../tsp_contract/13_patch_collection-c5-cli-collection-update.tsp)
Options, usage errors, output, reindex hint, `--json`, exit codes.

---

## Data

No schema change and no migration. The one new write is a metadata row for a configured folder that has none.

```mermaid
erDiagram
  meta["_archon_collection_meta"] {
    string name
    string namespace
    string active_embedding_model
    string pending_embedding_model
    boolean needs_reindex
    string reindex_job_id
    int default_ttl_seconds
    int schema_version
  }
  chunks["chunk table per collection"] {
    vector vector
    string expires_at
  }
  meta ||--o| chunks : "named after"
```

**Migration notes**

- None. `schema_version` of a created row is the current store version without a chunk table and 0 with one, so pending chunk-column migrations stay visible.

**Entity model changes**

- None. A record, a chunk table, both or neither may exist for a visible name; the vector size is read from the table, not from the record.

---

## Scenarios #tester-role

"All three" means REST `PATCH /collections/{name}`, MCP `update_collection` and `archon-search collection update`. "Upkeep" means pending migrations, migrate and reindex-metadata over REST and the two CLI commands.

| id | Scenario (Given / When / Then) |
| --- | --- |
| **S1** | **Given** an indexed folder collection · **When** a same-size model and an expiry are set on each of all three · **Then** the model is pending, the expiry saved, the three details equal, and the CLI names `collection reindex <name>` |
| **S2** | **Given** that pending switch · **When** the reindex runs · **Then** the new model is active and nothing is pending |
| **S3** | **Given** a stored collection with no chunks · **When** a same-size model is set · **Then** it is active at once and no reindex is named |
| **S4** | **Given** a collection with a default expiry · **When** a call omits it, then removes it (`null`, `--no-default-ttl`), on all three · **Then** omitted keeps it and removal clears it |
| **S5** | **Given** stored files · **When** the default expiry changes · **Then** old content keeps its dates, new content gets the new one, and a later reindex applies the current default |
| **S6** | **Given** any collection · **When** the expiry is 1 or 2147483647, then 0 or 2147483648 · **Then** the first are accepted; the others are refused (REST `422`, MCP `validation_error`, CLI exit 2) and nothing is saved |
| **S7** | **Given** stored vectors · **When** a model of another size, or an unknown model, comes with a valid expiry · **Then** all three refuse it and nothing is saved |
| **S8** | **Given** a collection whose documents were all deleted · **When** a model of another size is set · **Then** it is refused |
| **S9** | **Given** a collection from a single-file ingest, with content or emptied · **When** another model, then an expiry, is set · **Then** the model is refused naming the missing source folder and the expiry is saved |
| **S10** | **Given** a visible collection, unpinned ones included · **When** its current model is set · **Then** nothing changes; with a pending switch, also a stuck one, it is cancelled |
| **S11** | **Given** a stuck pending switch (no source folder or other size) · **When** that pending model is asked again · **Then** it is refused with the reason |
| **S12** | **Given** a running or cancelling reindex · **When** the expiry changes, then the model or a cancel is asked · **Then** the expiry is saved, the others are a conflict; the current model with nothing pending, or the pending one again, is accepted unchanged |
| **S13** | **Given** a visible collection not named in the config file · **When** patch and upkeep are used · **Then** all work, none answers "not found" |
| **S14** | **Given** an unknown, invalid or other-namespace name · **When** patch and upkeep are used with any key, admin included · **Then** "not found", nothing written, and nothing about the collection revealed |
| **S15** | **Given** a configured folder with nothing indexed · **When** an expiry is set and files are then ingested · **Then** a record exists at once and the first files carry the expiry |
| **S16** | **Given** such a folder · **When** another model is set and files are then synced; separately, the current model or an expiry removal · **Then** the model is active at once and the files are embedded with it, or the folder is skipped with an error when it cannot be loaded; the other calls save no record |
| **S17** | **Given** such a folder · **When** upkeep is used · **Then** pending is empty, migrate applies nothing, the reindex-metadata job ends DONE with zero counts and there is still no record; with a record but no chunk table that job also ends DONE with zero counts |
| **S18** | **Given** an ingest writing a collection that has no chunks yet · **When** another model is set · **Then** `store_busy`, nothing saved |
| **S19** | **Given** a concurrent delete, a lock not freed in time, or unreadable metadata · **When** a change is sent · **Then** not found without re-creating the row, `store_busy`, or `metadata_store_error` |
| **S20** | **Given** the CLI · **When** no option, or `--default-ttl` with `--no-default-ttl`, is given · **Then** usage error, exit 2, no request |
| **S21** | **Given** any visible collection · **When** REST or MCP sends neither setting · **Then** the unchanged detail is answered and no record is created |
| **S22** | **Given** a real agent and a real terminal · **When** the tool description, a refusal and the CLI output are read · **Then** each says what to do, and the output stays readable at 80 and 120 columns |

---

## Frontend — Presentation (CLI) #frontend-role

**Scope:** `collection update` in [cli/collection.py](../../../archon_search/cli/collection.py) with the helpers of [cli/_helpers.py](../../../archon_search/cli/_helpers.py), and the extraction of the `info` field lines. Can be built in parallel against C2. Writes its own unit and integration tests.
**Owns layer:** Presentation.

**Done when**

- [ ] The command sends only what was asked, with `null` for `--no-default-ttl`, waits out the server's lock timeout and imports no service or server module — S1, S4
- [ ] Usage errors exit 2 before any request — S6, S20
- [ ] The detail prints with the same lines as `collection info`, or as JSON alone with `--json` — S1
- [ ] The reindex line appears only when `--model` was given and a model is pending — S1, S3
- [ ] Refusals, "not found" and server failures print one clean line, exit 1 — S7, S9, S14, S19
- [ ] The module docstring's subcommand list names `update`

---

## Backend — Entities · Use Cases · Adapters · Frameworks (Python) #backend-role

**Scope:** the service method and error kind, the container wiring, the REST and MCP adapters, the three upkeep routes, the store guard, parity and guards. Writes both unit and integration tests, starting with characterization tests of the state machine that stays.
**Owns layers:** Entities, Use Cases, Interface Adapters, Frameworks & Drivers.

**Done when**

- [ ] `CollectionsService.update` is the only place of the C1 rules and writes the row once; `build_collections_service` gives it the job store — S1, S3, S7, S8, S9, S10, S11, S12, S16, S18, S19, S21
- [ ] A record for a configured folder is created under the collection lock after config and rows were re-read, and only when C1 rule 8 says so — S15, S16, S19
- [ ] Every folder-sync write in [sync.py](../../../archon_search/sync.py) picks its embedder from the record read after writer registration, and writes nothing when that model cannot be loaded — S16
- [ ] The service's job store is optional (the MCP app may have none); without it the job checks of C1 are skipped — S12, S18
- [ ] The new conflict kind has a row in every REST error table; the expiry bounds live once in [constants.py](../../../archon_search/constants.py), replacing the copies in [schemas.py](../../../archon_search/server/schemas.py), [routes_jobs.py](../../../archon_search/server/routes_jobs.py) and `_INT32_MAX` in [mcp.py](../../../archon_search/server/mcp.py) — S6, S12
- [ ] `patch_collection` only builds the command, calls the service and renders; its 404, 409 and lock-timeout bodies are unchanged (for `STORE_BUSY` it sends `STORE_BUSY_DETAIL`, not the service text), and `PatchCollectionBody` refuses a boolean expiry — S1, S6, S14, S19
- [ ] `update_collection` takes the optional model and expiry of C4, keeps omitted apart from `null`, refuses booleans, and its description is updated — S4, S6, S21
- [ ] Pending, migrate and reindex-metadata use `_visible_meta_or_404`, answer C3's nothing-to-do values without a record (reindex-metadata cannot use `create_collection_job`, which 404s without a row: it saves its own job, DONE with zero counts, with no pointer and no store call), answer 503 before 404 without a search store, and `SearchStore.reindex_metadata` returns zero counts without a chunk table — S13, S14, S17
- [ ] Parity registry row "S13 Patch collection" names `CollectionsService.update` and `collection update` with no waiver ([registry.py](../../../tests/parity/registry.py)); field parity ([field_registry.py](../../../tests/parity/field_registry.py)) (the CLI side of `default_ttl_seconds` maps to both `--default-ttl` and `--no-default-ttl`) and [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py) cover the capability, the latter banning in both patch bodies the detail names plus `locked_collection_meta`, `update_collection_meta`, `count_chunks`, `get_stored_vector_dimension`, `validate_embedding_model`, `configured_collection_paths` and `job_store` (`_SERVICE_HELPER_ALLOWED` lets `_shared_collections_service` pass `job_store` to the factory); the `str(exc)` allowlist in [test_no_wire_str_exc.py](../../../tests/test_no_wire_str_exc.py) loses its three entries for the two adapters and gains none, because the service builds the unsupported-model text from the registry; [test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py) stays green with no new allowlist entry
- [ ] Both [server](../../../tests/server/openapi_snapshot.json) and [contract](../../../tests/contract/openapi_snapshot.json) snapshots are regenerated
- [ ] Tests that pin changed behaviour are updated or deleted in the same commit, never re-pinned: [test_routes_collections.py](../../../tests/test_routes_collections.py) (different-size pending switch, config-file and no-record 404s, the no-search-store 404 of reindex-metadata), [test_s327_patch_embedding_model_registry.py](../../../tests/test_s327_patch_embedding_model_registry.py), [test_http_per_collection_model.py](../../../tests/integration/test_http_per_collection_model.py), [test_mcp_update_collection.py](../../../tests/server/test_mcp_update_collection.py), [test_mcp_collection_edits.py](../../../tests/integration/test_mcp_collection_edits.py), [test_e2a_be4_rest_routes.py](../../../tests/test_e2a_be4_rest_routes.py), and every test that patches `validate_embedding_model` on the route or MCP module ([test_collection_meta_rmw_race.py](../../../tests/test_collection_meta_rmw_race.py) among them)

---

## Tester #tester-role

**Scope:** the tester owns **e2e and manual** tests plus the project close-out. **Unit and integration** tests belong to the implementing dev.

E2e runs in-process with `make_real_app` ([conftest.py](../../../tests/integration/conftest.py)) and `cli_against_app` ([_cli_testclient_bridge.py](../../../tests/_cli_testclient_bridge.py)). Stored vector sizes are real under the stubbed models, so size refusals are fully automatable. Seed what the new rules can no longer create (a stuck switch) with a direct metadata write, and hold a reindex running by replacing `_reindex_task` on `routes_collections`, the technique [test_jobs_resume_cancel_real_app.py](../../../tests/integration/test_jobs_resume_cancel_real_app.py) uses on other tasks. One new e2e file, `tests/integration/test_patch_collection_e2e.py`; no new smoke test.

**Allocation** — each scenario at the cheapest level that proves it *(unit + integration are dev-written; e2e + manual are the tester's tasks)*

| Scenario | Cheapest level |
| --- | --- |
| S1, S2, S4, S5, S7, S9, S13, S14, S15, S17 | e2e |
| S3, S6, S8, S10, S11, S12, S16, S18, S19, S21 | integration |
| S20 | unit |
| S22 | manual |

**Manual** (checklist `tests/integration/test_patch_collection_manual_checklist.md`, roadmap definition of done): a smoke run against a real installed server on all three interfaces with the default key and a second-namespace key; one real model switch to another model of the same size, followed by reindex and a search; a real agent over MCP sets an expiry, removes it with `null` and reads a refusal; CLI output at 80 and 120 columns; documentation sweep (S22).

**Done when**

- [ ] The e2e set passes — S1, S2, S4, S5, S7, S9, S13, S14, S15, S17
- [ ] Manual checks pass — S22
- [ ] [BREAKING.md](../../../BREAKING.md) and its index row list: another vector size refused on REST; model change refused without a source folder; 404 only for invisible names on patch and upkeep, and with it `migrate`'s store-wide reach; a `true` expiry refused on REST (saved as 1 before); reindex-metadata answers `service not ready` before 404; a call with neither setting accepted on MCP; sync embeds with the record's model also without a chunk table, and skips the folder instead of falling back to the global model; 409 only for a change of the model state, `CANCELLING` included; current model compared as effective; a stuck pending model refused when asked again; `store_busy` for a switch at once during a write; `503` instead of `500` for unreadable metadata; MCP optional `embedding_model`, new `default_ttl_seconds`, new `store_busy` text and `metadata_store_error`; reindex-metadata without a chunk table DONE instead of FAILED
- [ ] Close-out: the Documentation update list is worked through; roadmap S13 is ticked in [roadmap.md](./roadmap.md); [learnings.md](../../../learnings.md) was read before the work and is updated as the root [CLAUDE.md](../../../CLAUDE.md) requires

---

## Documentation update

- [ ] [13_patch_collection-brief.md](./13_patch_collection-brief.md) — *new feature* (lists the changed behaviour, roadmap definition of done)
- [ ] [13_patch_collection-team-plan.md](./13_patch_collection-team-plan.md) — *new feature* (this file)
- [ ] [roadmap.md](./roadmap.md) — *new feature* (tick S13)
- [ ] [BREAKING.md](../../../BREAKING.md) — *contradiction with code* (new entry; the older vector-size statement becomes true again)
- [ ] [03_breaking_changes_index.md](../../MigrationGuide/03_breaking_changes_index.md) — *new feature*
- [ ] [20_application_service_layer_with_enforced_boundaries_and_interface_parity.md](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) — *new feature* (dated roadmap S13 amendment with D12 and D13; no new ADR)
- [ ] [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) — *contradiction with code* (PATCH, upkeep rows, MCP tool, CLI table and lock-wait command list)
- [ ] [50_ingestion_and_collections.md](../../UserManual/50_ingestion_and_collections.md) — *contradiction with code* (`collection update`, refusals, state rules, upkeep on any visible collection)
- [ ] [130_ttl_and_scoping.md](../../UserManual/130_ttl_and_scoping.md) — *contradiction with code* (expiry over CLI and MCP)
- [ ] [110_component_catalog_and_layer_breakdown.md](../../Architecture/110_component_catalog_and_layer_breakdown.md) — *new feature*
- [ ] [120_services_and_integration_architecture.md](../../Architecture/120_services_and_integration_architecture.md) — *new feature* (`update_collection` row)
- [ ] [140_error_handling_strategy.md](../../Architecture/140_error_handling_strategy.md) — *new feature* (busy, conflict, refusals)
- [ ] [200_testing_strategy.md](../../Architecture/200_testing_strategy.md) — *new feature* (field-parity and thinness coverage)
- [ ] [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md) — *new feature* (tool signature and codes)
- [ ] [06_error_handling.md](../../DeveloperGuide/06_error_handling.md) — *new feature*
- [ ] [40_running_the_server.md](../../UserManual/40_running_the_server.md) — *new feature* (CLI proxy list)
- [ ] [140_running_with_docker.md](../../UserManual/140_running_with_docker.md) — *new feature* (command table)
- [ ] [README.md](../../../README.md) — *new feature* (tool line, CLI command)
- [ ] [AGENTS.md](../../../AGENTS.md) — *new feature* (service method)
- [ ] [CLAUDE.md](../../../CLAUDE.md) — *contradiction with code* (service symbols; the authorization invariant names admin delete as the only cross-namespace action, but `migrate`'s additive column migrations already run over every namespace's tables today and this slice lets more collections reach them)
- [ ] [tests/CLAUDE.md](../../../tests/CLAUDE.md) — *new feature* (parity and thinness coverage)
- [ ] [learnings.md](../../../learnings.md) — *new feature* (read before work, update within its caps)
- [ ] [130_data_architecture_and_persistence.md](../../Architecture/130_data_architecture_and_persistence.md) — *no change needed* (field descriptions stay true)

**Consulted (read-only)**

- [00_service_layer_foundation_brief.md](./00_service_layer_foundation_brief.md), [11_delete_document-team-plan.md](./11_delete_document-team-plan.md), [12_expiring_chunks-team-plan.md](./12_expiring_chunks-team-plan.md) — rules and slice conventions
- [2026-12-31-020-reread-loses-scopes-and-expiry-brief.md](../2026-12-31-020-reread-loses-scopes-and-expiry-brief.md) — the excluded reindex behaviour

---

## Open questions

None. Every unknown is decided by the brief, the code or the conventions of earlier slices.

**Resolved in this revision**

- **Refusal without a source folder** (brief): `ServiceErrorKind.VALIDATION`, REST `422`, MCP `validation_error`, like the unknown-model and vector-size refusals; `409` stays for the passing state of a running reindex.
- **MCP omitted versus `null`** (brief): a `default_factory` sentinel; checked on the installed FastMCP, the input schema then shows no default and the tool sees omitted, `null` and a number apart.
- **Record for a configured folder** (brief): the fields `POST /collections/` writes, except `schema_version` 0 when a chunk table already exists, under the collection lock after a re-read; a first ingest keeps a row that exists, and a switch at once is refused while a write runs.
- **Nothing to do** (brief): reindex-metadata keeps its `202` job, which ends DONE with zero counts; migrate answers `migrations_applied: []`; pending answers `schema_version` 0, as the detail does. No CLI change.
- **Cancel during a reindex:** refused. The brief allows both "current model again" and "model change is a conflict"; the reindex task promotes its captured target, so an accepted cancel would be undone.
- **Neither setting:** REST keeps today's accepted no-change and MCP, which today requires a model, now does the same ("MCP follows REST"); only the CLI calls it a usage error, as the brief says.

---

## References

- **Brief:** [13_patch_collection-brief.md](./13_patch_collection-brief.md)
- **Tasks:** [13_patch_collection-tasks.md](./13_patch_collection-tasks.md)
