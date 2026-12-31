---
id: 14-ADDDEL
feature: Delete and add a collection on REST, MCP and CLI
brief: 14_delete_add_collection-brief.md
purpose: Operators, agents and REST clients add and delete collections by one set of rules; a delete leaves nothing in the index, an added folder is kept up to date at once, and only an admin changes the server's folder list.
audience: Maintainers of archon-search and the coding agents that build roadmap slices S14 and S15 without memory of this discussion.
status: planned
roles: [frontend, backend, tester]
architecture: clean
---

# 14-ADDDEL · Delete and add a collection on REST, MCP and CLI — Team Plan

**Story Points:** 20 — estimated 2026-12-31 with /estimate

**How to read this file**

- **Architecture approach:** Clean Architecture (default; no override skill was requested). **Layers:** Presentation · Use Cases · Interface Adapters · Entities · Frameworks & Drivers. In this repo (ADR 20): Use Cases are [services](../../../archon_search/services) plus the core modules such as [sync.py](../../../archon_search/sync.py); Interface Adapters are [server](../../../archon_search/server); Presentation is [cli](../../../archon_search/cli); Entities are [collection_meta.py](../../../archon_search/collection_meta.py); Frameworks & Drivers are [store.py](../../../archon_search/store.py), [graph_store.py](../../../archon_search/graph_store.py), [watcher.py](../../../archon_search/watcher.py), the job store and the composition root [app.py](../../../archon_search/server/app.py).
- **Deployment:** client+server. The CLI is an HTTP client of REST (**Frontend**); REST and MCP are adapters in one server process (**Backend**).
- **Contracts** are TypeSpec `.tsp` files in [tsp_contract](../../../tsp_contract); the REST seam also has an emitted OpenAPI file.
- **Role tags** (`#frontend-role`, `#backend-role`, `#tester-role`) mark each role-owned section. IDs (`S#`, `C#`) are the traceability thread; "roadmap S14" and "roadmap S15" are these slices in the [roadmap](./roadmap.md), while `S#` in this file means a scenario.
- **Tasks** are not in this file — task breakdown is a separate downstream step.
- **Rule:** change a contract only by team agreement.

---

## Background

Adding and deleting a collection live only in `add_collection` and `remove_collection` of [routes_collections.py](../../../archon_search/server/routes_collections.py); MCP has neither. A delete removes the chunk table and the metadata row but leaves the graph tables, and any key can delete a folder that only an admin can add. The folder watcher takes its folders at startup only, so an added folder waits for a restart, and a server started with no folder has no watcher at all.

---

## Goal

REST, MCP and the CLI add and delete collections by the same rules. A delete leaves nothing of the collection in the index, an added folder is kept up to date at once, and only an admin changes the server's list of folders.

---

## Scope

### In Scope

- One implementation of add and of delete in the service layer for REST and MCP; the CLI stays an HTTP client of REST.
- New MCP tools `add_collection` (admin key) and `delete_collection` (marked destructive).
- Deleting a collection whose folder is in the config file's collection list needs an admin key (roadmap D14).
- Ingest on REST and MCP, and import, refuse a non-`default` key a new collection under the name of a listed or pinned folder.
- Delete removes the collection's graph data, as do a sync drop and a `force_overwrite` import; graph tables left under a name are removed when a folder is added under it without a chunk table, and when its chunk table is first created.
- A newly added folder is watched without a restart and a deleted one stops being watched; a sync skips a collection a job is writing.
- CLI: `collection add --model`, `--json` on `collection add` and `collection remove`, names with special characters in `collection remove`, the server's reason on every refusal.
- [BREAKING.md](../../../BREAKING.md), user documentation, parity registry and the roadmap lines.

### Out of Scope

- Deleting source files from disk.
- An admin deleting another namespace's collection (roadmap D11 covers single documents only).
- Choosing the collection name on add.
- A confirmation step on MCP.
- Ingest on MCP and CLI beyond adding a folder (roadmap S16).
- Restoring a deleted collection.

---

## Acceptance criteria

- The same request gives the same outcome and the same error text on REST, MCP and CLI; transport-only wording (`Retry-After`) differs.
- Add answers a job ticket at once, followed with `get_job`, `jobs show` or `GET /jobs/{id}`; every refusal happens before anything changes.
- A new folder is watched without a restart, when watching is on, also on a server that started with no folder; changes made from the answer on, while it is first indexed too, end up in the index.
- A delete removes the collection, its graph data and its entry in the folder list, keeps the files on disk and confirms the deletion.
- A new collection starts with no graph data.
- A key of a non-`default` namespace cannot create a collection by ingest or import under the name of a listed or pinned folder; `default` keys, admin adds, syncs and the watcher work as before.
- A name the caller cannot see answers "not found" before any admin refusal.
- A non-admin key cannot delete a visible collection whose folder is in the collection list, also with nothing indexed yet; a pinned-only folder is refused for every key.
- A delete that fails part way says so, and the same delete again finishes it.
- Watching turned off: add and delete work and nothing is watched.

---

## What does NOT change

- The REST request and success shapes of both routes, the status codes and texts of add's existing refusals (its lock-timeout body changes), and the pinned-only, job-in-progress and writer-in-progress texts of delete.
- The name an added folder gets, the path safety rules, the ingest cap, the job record, and that add accepts whatever path kind it accepts today.
- Admin-only add; the route keeps its admin dependency.
- Files on disk, the store schema, the job schema and the export archive: no migration.
- The `[collections].watch` switch and the watcher's debounce and crash-loop guard.
- `CollectionsService` list and detail, and reindex.
- `POST /ingest`, the MCP ingest tools and import, except for the name of a listed or pinned folder that a non-`default` key asks for while nothing is stored under it.
- Export, reads and drops, and their ownership checks.
- `POST /sync`, except that a drop removes graph data too and a sync skips a collection a job is writing; an import's `force_overwrite` drop removes graph data too.

---

## Known limitations / accepted trade-offs

- A path that is a single file or does not exist yet, or a folder whose observer cannot start, is not watched until a restart, which treats it as today; only a directory can be watched at run time.
- While the startup sync is suppressed after a crash, the watcher skips every change, new folders included.
- A first indexing that ends `FAILED` or cancelled is retried by the next file change, sync or restart, not at once.
- A delete that fails after the graph data went leaves the collection searchable without graph data until the delete is repeated or the content is ingested again.
- A delete that fails at the metadata row has already taken the folder off the list, so the repeat needs no admin key.
- A non-default namespace's collection that carries a listed folder's name is that folder's collection (the sync writes the folder into it), so deleting it needs an admin key of that namespace. Such a collection comes from that namespace's admin add, from a claim made before the folder was configured, or from an earlier release; those are not undone.
- A non-default namespace cannot fill a configured folder's name that has nothing stored, not even with its admin key or from its own backup after the index was lost. To restore it, remove the folder from the config file and restart, import, then add it back to the config file and restart; `POST /collections/` cannot list it again, as the name is then taken.
- A refused `POST /ingest` or import is accepted as a job that ends `FAILED`, as for another namespace's collection today.
- A `force_overwrite` import of a non-default namespace's configured-folder collection that stops between the drop and its first write leaves an empty collection that the namespace still owns; a new `force_overwrite` import fills it.
- MCP `ingest_file` and `ingest_directory` without `collection` still target the folder that was first in the list at startup and re-create it after a delete, as they do after a REST delete today.
- A graph removal that fails during a sync drop, a `force_overwrite` import, an add or the first creation of a chunk table is logged and the operation goes on; the leftover goes with a delete of the name, or when its chunk table is next created.
- Graph data an earlier release left under a name that has a collection again today stays with it until that collection is deleted.
- Graph tables with no collection behind them stay on disk until the name is used again.
- A file removed during a first indexing that ends `FAILED` or cancelled keeps its chunks, as after any resumed sync today.
- A graph write already running when a delete cancels its background task may still commit; that table goes when the name's chunk table is next created.
- A startup sync or `POST /sync` that skipped a collection a job was writing reports it in `errors`, so it does not clear the suppressed state after a crash; repeat the sync when the job has ended.
- Files the first indexing skipped or failed are retried by every later sync or change event, as for any synced folder.
- Roadmap S13 edits the same route module, parity registry and ADR; merge S13 first. Its `CollectionsService.update` and this slice's service are independent.

---

## Approach & architecture

A new use case class, `CollectionRegistryService`, takes add and delete out of the REST routes and becomes their only home; REST and MCP build it from the same application state and only translate. What needs the server process (the ingest task, its slots, the watcher) reaches it through one port implemented in the server package. Graph data leaves with the collection at every drop, and old graph tables of a name go before its chunk table is first created, through one store operation. The reserved folder names are checked by the store wherever a collection can be created, so every ingest and import path gets them.

### Architecture

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  CLIA["CLI collection add and remove *(mod)*"]
  REST["REST add and remove routes *(mod)*"]
  MCPT["MCP add_collection and delete_collection *(new)*"]
  FAC["services container *(mod)*"]
  SVC["CollectionRegistryService *(new)*"]
  ERR["ServiceErrorKind *(mod)*"]
  RT["CollectionRuntime *(new)*"]
  JOBS["routes_jobs ingest task *(mod)*"]
  MAINT["MaintenanceLoop *(mod)*"]
  IMPORT["import overwrite *(mod)*"]
  WM["WatcherManager *(mod)*"]
  SYNC["SearchCollectionSync *(mod)*"]
  STORE["SearchStore *(mod)*"]
  GRAPH["graph table naming *(mod)*"]
  APP["server app lifespan *(mod)*"]

  CLIA --> REST
  REST --> FAC
  MCPT --> FAC
  FAC --> SVC
  SVC --> ERR
  SVC --> STORE
  SVC --> SYNC
  SVC --> RT
  RT --> JOBS
  RT --> WM
  APP --> RT
  APP --> WM
  WM --> SYNC
  SYNC --> STORE
  IMPORT --> STORE
  STORE --> MAINT
  APP --> MAINT
  APP --> STORE
  STORE --> GRAPH

  class CLIA modNode;
  class REST modNode;
  class MCPT newNode;
  class FAC modNode;
  class SVC newNode;
  class ERR modNode;
  class RT newNode;
  class JOBS modNode;
  class MAINT modNode;
  class IMPORT modNode;
  class WM modNode;
  class SYNC modNode;
  class STORE modNode;
  class GRAPH modNode;
  class APP modNode;
```

_Scope limited to the changed components: the unchanged ones they call (visibility, admin rule, job store, config file, CLI helpers) are left out._

| Component | Change | Why |
| --- | --- | --- |
| `CollectionRegistryService` | new | The one place of the add and delete rules, the admin rule included |
| `CollectionRuntime` | new | Server-side port implementation: ingest slot, ingest task, tracked task, watch and unwatch |
| routes_jobs ingest task | modified | Reports the files it ingested to the add's background work; checks ownership before the row it writes for a missing path |
| `MaintenanceLoop` | modified | Stops the background graph tasks of a collection whose graph data is being removed; never retries an ownership refusal |
| import overwrite | modified | A `force_overwrite` drop removes graph data too, and keeps the ownership of a configured folder's name |
| `add_collection`, `delete_collection` tools | new | The missing MCP surface |
| REST add and remove routes | modified | Become thin adapters; delete gains 403 |
| CLI `collection add` and `remove` | modified | `--model`, `--json`, encoded name, server's reason |
| services container | modified | Builds the new service from application state for REST and MCP |
| `ServiceErrorKind` | modified | New kinds, each with a row in every REST error table |
| `WatcherManager` | modified | Run-time remove, held changes, path lookup |
| `SearchCollectionSync` | modified | Snapshots a folder and records its indexing state after an add; skips a collection a job is writing; a drop removes graph data |
| `SearchStore` | modified | Drops a collection's graph tables, on request and before it first creates the chunk table; its creation check refuses a configured folder's new name to non-default namespaces |
| graph table naming | modified | Exact-name matching of a collection's tables |
| server app lifespan | modified | Watcher whenever watching is on, live paths, wires the port and the graph-work hook, gives the store the reserved names |

**Layer map (and role mapping)**

| Layer | Role | Components |
| --- | --- | --- |
| Presentation | **Frontend** | [cli/collection.py](../../../archon_search/cli/collection.py), [cli/_helpers.py](../../../archon_search/cli/_helpers.py) |
| Use Cases | Backend | `CollectionRegistryService` (new, in [services](../../../archon_search/services)), [collections_service.py](../../../archon_search/services/collections_service.py), [authz.py](../../../archon_search/services/authz.py), [service_error.py](../../../archon_search/services/service_error.py), [container.py](../../../archon_search/services/container.py), [sync.py](../../../archon_search/sync.py) |
| Interface Adapters | Backend | [routes_collections.py](../../../archon_search/server/routes_collections.py), [routes_jobs.py](../../../archon_search/server/routes_jobs.py), [routes_export.py](../../../archon_search/server/routes_export.py), [mcp.py](../../../archon_search/server/mcp.py), [_ingest_admission.py](../../../archon_search/server/_ingest_admission.py), [_ingest_lock.py](../../../archon_search/server/_ingest_lock.py) |
| Entities | Backend | [collection_meta.py](../../../archon_search/collection_meta.py) (unchanged) |
| Frameworks & Drivers | Backend | [store.py](../../../archon_search/store.py), [graph_store.py](../../../archon_search/graph_store.py), [watcher.py](../../../archon_search/watcher.py), [maintenance_loop.py](../../../archon_search/jobs/maintenance_loop.py), [app.py](../../../archon_search/server/app.py) |

**What changes**

- Add and delete move to the service in the order of C1. The invariants of today's add stay: the slot is reserved before any validation, no await lies between reading the configured names and recording the new one, and the lock the add takes is handed to the ingest task.
- Delete gains the admin rule after visibility and pinned-only, and re-applies all three under the collection lock.
- Delete removes graph tables before the chunk table, inside the region that restores the folder list on failure, so the same delete finishes a partial one. The metadata row stays last as the retry anchor.
- Delete attempts the table drop also for a name without a metadata row, so a configured folder's leftover table goes too.
- A sync drop and a `force_overwrite` import remove graph tables with the chunk table. The one place a chunk table is created (`ensure_collection`, reached by add, ingest, sync and import) drops the name's graph tables before it creates a missing one, and an add does the same under its lock when the name has no chunk table, so an empty or failed first indexing shows no old graph (C3).
- Removing graph data first stops the name's community rebuild, synonym and PageRank tasks, which have no job or writer and would re-create the tables.
- An add records the folder's watch entry with changes held before it answers; its background work starts the observer, snapshots file times, ingests, records the folder's indexing state and releases the watcher (C2). Without that record a watched folder is never updated on a server that never synced, and the first change re-ingests every file.
- The watcher manager exists whenever watching is on; its callback asks it for the current path of a name instead of a startup snapshot. It starts an observer off the event loop and removes an entry at once.
- A new collection under a configured folder's name is refused to every non-`default` namespace, admin key or not, by a creation check of the store: the ownership rule of today plus the reserved names. Only paths that can create a collection use it; reads, drops, export, `collection_writer`, the lock helper and graph removal keep today's `assert_collection_access`, so export keeps answering `404` and hidden folder names stay hidden.
  - **Not yet stored:** no metadata row of the name in any namespace; an empty chunk table changes nothing, and one with rows but no row is already refused. A stored name follows today's rule, so its owner keeps writing.
  - **Reserved names:** the keys of `configured_collection_paths` (pinned and listed folders, saved folder names included), the rule delete uses, held by the store as a set. The server sets it at startup, before it serves, and add and delete set it again with every change of the config lists, rollbacks included. The check reads no file. The set is empty in CLI and eval, which write as `default` only.
  - **Refusal:** `CollectionOwnershipError`, so no new error kind or text: `collection name is not available to this namespace`, the answer for another namespace's collection. A `POST /ingest` or import job ends `FAILED` with it and the MCP ingest tools answer `collection_unavailable`.
  - **Creating paths:** `ensure_collection` and `ingest_chunks`; the early check of the pipeline's `ingest_file`, `ingest_directory` and `ingest_documents`, so nothing is parsed, embedded or graph-extracted (`POST /ingest`, the MCP ingest tools, job retries); the early check of an import; and the two bare metadata rows written outside those calls, each checked under the lock it is written under:
    - `_dispatch_ingest`, for a `path` that does not exist: the check stands outside the `try` that only logs a failed row write, so the job fails with the refusal and not with "path not found".
    - `_ensure_meta_row`, for an empty import with a description: today it follows only a lock-free check.
  - **Not covered on purpose:** an admin's add (it writes its own row, and it is what lists the folder; none of its calls use the creation check) and the syncs and watcher, which write as the recorded owner or `default`.
  - **Import overwrite:** between its drop and its first write the name would be unstored, so for a reserved name a non-default owner's `force_overwrite` drop replaces the row, under the same lock, with a bare ownership row carrying the archive manifest's `active_embedding_model` (as `_do_claim_collection` writes it), since the next write does not claim an existing row and would keep the old model.
  - **No retry:** `MaintenanceLoop` never retries a job that failed with this text (any ownership refusal), so an old retry cannot claim the name after the folder leaves the list.
- The startup sync and `POST /sync` skip a collection that a job may still write, so none runs beside an add's ingest. They check after they have registered as writer: the add's job is still `PENDING` while the add holds the lock.

**Key decisions**

- **Reserved names in the store's creation check,** not in the REST and MCP adapters: every ingest and import write passes the store, so one rule covers them (ADR 20). Not in the shared access check, which reads and drops use too.
- **A service of its own**, not more methods on `CollectionsService`: add and delete need the job store, config file, path policy and server runtime that list and detail never touch.
- **One port instead of moving the ingest task:** `services/` may not import `server/` and no server file but [app.py](../../../archon_search/server/app.py) may import `routes_*`, so the app hands `_ingest_task` and task tracking to the port implementation. Moving the task code out of [routes_jobs.py](../../../archon_search/server/routes_jobs.py) is left to roadmap S16.
- **One way to hand MCP live state:** `create_mcp_http_app` already receives `app.state` (as `api_key_state`, renamed `app_state`); the tools build the service from it with the container's builder, so REST and MCP share the ingest slots, the live config path and the watcher created after the MCP mount.
- **Graph removal through the search store's connection,** because `app.state.graph_store` is absent when graph is off or failed to connect while old tables may still be there.
- **Every namespace's graph tables of the name go,** matched by exact name: the chunk table is shared by name, so no other graph data of it can still be valid.
- **A failed graph removal fails the delete.** The [CLAUDE.md](../../../CLAUDE.md) invariant "auxiliary writes never fail their primary operation" covers by-products of an operation (post-ingest extraction, mention cleanup on a document delete, the synonym callback). Removing a collection's graph data is part of what a collection delete promises, so here it is the primary operation: the delete says it failed and the same delete finishes it. At the sync and import drops and before a chunk table is first created it is a by-product and the invariant applies.
- **Clean when a chunk table is missing, at add and at its first creation, not at startup:** `ensure_collection` is the only creator of chunk tables, so one hook covers every way a collection gets content; the add runs the same step because its collection is visible before any content. A missing chunk table, seen under the collection lock, proves the name's graph tables are old.
- **Entry before the answer, observer after, index changes after the first ingest:** the answer never waits for a walk of the folder tree; the first ingest reads what changed before the observer ran. A sync running beside that ingest could overwrite newer content, so changes are held and one sync runs when the job ends `DONE`; it compares the whole folder, so no change flag is kept.
- **The indexing record is written only when the folder is watched,** so a server with watching off behaves as today. It names only the files the job reports as ingested, as a sync does, so failed and skipped files are retried; a file edited or removed since the snapshot is recorded as out of date, so it is read again or removed.
- **MCP follows REST:** same texts, path refusals included (not the MCP ingest wording); `ingested_by` is `http`, as the MCP ingest tools, until roadmap S16 switches all of them to `mcp` (D6); refusals without a REST code use `conflict`, `validation_error` and `path_unsafe`.

### Actors & Use Cases

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  AD["Admin key holder"]
  OP["Operator"]
  AG["Agent"]
  RC["REST client"]
  UC1(["Add a folder collection *(mod)*"])
  UC2(["Delete a collection *(mod)*"])
  UC3(["Follow the add job"])
  UC4(["Keep an added folder up to date *(new)*"])
  UC5(["List and inspect collections"])

  AD --> UC1
  AD --> UC2
  OP --> UC2
  OP --> UC3
  OP --> UC5
  AG --> UC1
  AG --> UC2
  AG --> UC3
  RC --> UC1
  RC --> UC2
  UC1 --> UC4

  class UC1 modNode;
  class UC2 modNode;
  class UC4 newNode;
```

### Flows

#### User Flow

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  A["Add a folder"]
  B{"Admin, free slot, valid request?"}
  R["Refused, nothing changed"]
  J["Folder watched, job ticket"]
  W["Folder kept up to date *(new)*"]
  D["Delete a collection"]
  V{"Visible?"}
  NF["Not found"]
  P{"Pinned only, or listed and not admin? *(mod)*"}
  RF["Refused, nothing changed *(mod)*"]
  Y{"Being written?"}
  BS["Busy, retry later"]
  G["Index, graph data and list entry removed *(mod)*"]

  A --> B
  B -- no --> R
  B -- yes --> J
  J --> W
  D --> V
  V -- no --> NF
  V -- yes --> P
  P -- yes --> RF
  P -- no --> Y
  Y -- yes --> BS
  Y -- no --> G

  class W newNode;
  class P modNode;
  class RF modNode;
  class G modNode;
```

#### Data Flow

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  REST["REST routes *(mod)*"]
  MCP["MCP tools *(new)*"]
  SVC["CollectionRegistryService *(new)*"]
  CONF["Config folder lists"]
  META["Metadata row"]
  CHUNK["Chunk table"]
  GRAPH["Graph tables"]
  STATE["Indexing state"]
  JOBS["Job store"]
  CREATE["Ingest and import: first chunk table *(mod)*"]

  CONF -- "refuse a new configured name to non-default keys *(new)*" --> CREATE
  CREATE -- "drop old tables *(new)*" --> GRAPH
  CREATE -- "create" --> CHUNK
  REST -- "command" --> SVC
  MCP -- "command" --> SVC
  SVC -- "add or remove folder" --> CONF
  SVC -- "write stub or delete row" --> META
  SVC -- "drop on delete" --> CHUNK
  SVC -- "drop on delete, or on add with no chunk table *(new)*" --> GRAPH
  SVC -- "record after first ingest *(new)*" --> STATE
  SVC -- "create job, check writers" --> JOBS

  class REST modNode;
  class MCP newNode;
  class SVC newNode;
  class CREATE modNode;
```

#### Sequence

The add and its hand-over to the watcher.

```mermaid
sequenceDiagram
  participant C as Caller
  participant S as CollectionRegistryService
  participant R as CollectionRuntime
  participant W as WatcherManager
  participant Y as SearchCollectionSync

  C->>S: add
  S->>R: reserve slot
  Note over S: under the name's lock: old graph tables dropped if no chunk table
  S->>R: watch, changes held
  R->>W: record entry
  S->>R: start background work
  S-->>C: job ticket
  S->>R: start observer
  R->>W: start off the event loop
  S->>Y: snapshot folder
  S->>R: run ingest
  W-->>W: change ignored while held
  R-->>S: outcome, ingested files
  S->>Y: record indexing state
  S->>R: release, sync once if DONE
  R->>W: release
  W->>Y: sync changed files
```

### Prior decisions

| Decision | Rationale | Constraint |
| --- | --- | --- |
| [ADR 20](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md): one implementation per feature in `services/`, the single authorization point; boundaries, parity, field parity and thinness enforced by test | Per-interface implementations drifted | The service imports no transport; MCP imports no `routes_*`; no new allowlist edge; this slice appends dated entries to its Amendments section (admin rule, runtime port, run-time watching, graph removal); no new ADR |
| ADR 20 amendments: `ServiceError` is a closed set with one REST table per route module; services are built by the container; write tools carry annotations and are not search tools | One error translation, one build path | Each new kind gets a row in every table; the builder lives in the container; both tools stay out of the cancel-on-disconnect list |
| [ADR 21](../../ADRs/21_one_collection_detail_and_one_way_to_list_collections.md): "not visible" is a result, visibility is one rule | One membership rule | Delete returns nothing for an invisible name, checked before the admin rule |
| [ADR 19](../../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md): a disconnect cancels read-only tools only | A write must not stop half way | Add and delete run to the end |
| [ADR 09](../../ADRs/09_mcp_http_mount_and_namespace_propagation.md) and [ADR 17](../../ADRs/17_mcp_namespace_via_public_get_http_request.md): MCP is mounted with the server's own objects; identity per request, missing identity refused | One state, never serve an unidentified call | The tools build the service from the `app.state` handle passed at mount; namespace and admin flag come from the request |
| [ADR 06](../../ADRs/06_durable_state_writes_via_fsync.md): durable writes through one helper | A rename alone is not durable | Config, name, manifest and state writes keep their helpers |
| [ADR 01](../../ADRs/01_lancedb_as_local_vector_store.md): one table per collection, one process | Zero deployment | The in-process collection lock serialises delete and add against writers |

### Contradictions

**Code vs. docs**

| Contradiction | Code says | Doc says | Owner |
| --- | --- | --- | --- |
| Watcher switch | One global `[collections].watch` | [120_services_and_integration_architecture.md](../../Architecture/120_services_and_integration_architecture.md): a watcher for every collection with `watch = true` | doc needs updating |
| Changes without restart | The watched set is fixed at startup | [40_running_the_server.md](../../UserManual/40_running_the_server.md): the watcher and sync pick up on-disk changes without a restart | code is the issue (this slice fixes it for added folders) |
| Add request fields | `embedding_model` is accepted | [04_rest_client_typescript.md](../../DeveloperGuide/04_rest_client_typescript.md): only `path` | doc needs updating |
| REST-only surface | Add and delete have no MCP tool | [520_api_design_and_contracts.md](../../Architecture/520_api_design_and_contracts.md): the REST-only list omits them | doc needs updating |
| Pinned-only rule | Only the server enforces it; the CLI prints a fixed text for any 409 | [50_ingestion_and_collections.md](../../UserManual/50_ingestion_and_collections.md): enforced in the CLI too | doc needs updating |

*Action:* each file is in Documentation update.

**Brief vs. reality:** none. Every claim the brief makes about today's behaviour is confirmed in the code. One gap it does not mention: watching a folder alone does not keep it up to date (see What changes).

---

## Contracts / seams

Logical, not code. TypeSpec 1.17.0: internal, MCP and CLI seams are core-construct files (compiled with `--no-emit`); the REST seam is a TypeSpec HTTP service with an emitted OpenAPI file.

**C1 — Add and delete use cases**  *(Interface Adapters ↔ Use Cases)* — [14_delete_add_collection-c1-collection-registry-service.tsp](../../../tsp_contract/14_delete_add_collection-c1-collection-registry-service.tsp)
`add(command, caller)` and `delete(command, caller)`: the ordered rules, the outcomes and the error kinds with their codes and texts.

**C2 — Server runtime port**  *(Use Cases ↔ Frameworks & Drivers)* — [14_delete_add_collection-c2-ingest-and-watch-runtime.tsp](../../../tsp_contract/14_delete_add_collection-c2-ingest-and-watch-runtime.tsp)
Ingest slot, awaited ingest task with its outcome, watch entry with held changes, observer start, release and unwatch; the order of an add's background work, the indexing record and the sync's skip.

**C3 — Graph removal**  *(Use Cases ↔ Frameworks & Drivers)* — [14_delete_add_collection-c3-collection-graph-removal.tsp](../../../tsp_contract/14_delete_add_collection-c3-collection-graph-removal.tsp)
Which tables of a collection are dropped, by exact name, with graph on or off; the background tasks stopped first; the drop when a name has no chunk table, at add and before the table is first created.

**C4 — REST add and delete**  *(client ↔ server)* — [14_delete_add_collection-c4-rest-add-delete-collection.tsp](../../../tsp_contract/14_delete_add_collection-c4-rest-add-delete-collection.tsp), [openapi.yaml](../../../tsp_contract/14_delete_add_collection-c4-rest-add-delete-collection.openapi.yaml)
Same shapes as today, changed refusals; what C6 consumes and C5 must match.

**C5 — MCP `add_collection`, `delete_collection`**  *(client ↔ server over MCP)* — [14_delete_add_collection-c5-mcp-add-delete-tools.tsp](../../../tsp_contract/14_delete_add_collection-c5-mcp-add-delete-tools.tsp)
Arguments, annotations, job ticket or confirmation, or a coded in-band error.

**C6 — CLI `collection add`, `remove`**  *(Presentation ↔ REST)* — [14_delete_add_collection-c6-cli-collection-add-remove.tsp](../../../tsp_contract/14_delete_add_collection-c6-cli-collection-add-remove.tsp)
Options, name encoding, output, `--json`, exit codes.

---

## Data

No schema change and no migration. What changes is what a delete and an add remove or write.

```mermaid
erDiagram
  folders["config folder lists"] {
    string collections
    string pinned_collections
  }
  names["folder name record and sync manifest"] {
    string name
    string path
  }
  meta["_archon_collection_meta"] {
    string name
    string namespace
    string active_embedding_model
  }
  chunks["chunk table per collection"] {
    string source_path
  }
  graph["graph tables per namespace and collection (mod)"] {
    string nodes
    string edges
    string communities
    string mentions
  }
  state["indexing state entry (mod)"] {
    string status
    float file_mtimes
    string indexed_embedding_model
    int indexed_chunk_size
  }

  folders ||--|| names : "named by"
  folders ||--o| meta : "stored as"
  meta ||--o| chunks : "named after"
  meta ||--o| graph : "removed with (new)"
  folders ||--o| state : "recorded after add (new)"
```

**Migration notes**

- No schema migration and no startup step. Graph tables an earlier release left without a collection go when a folder is added under the name or its chunk table is first created; those left under a name that still has a collection go with its delete.

**Entity model changes**

- None.

---

## Scenarios #tester-role

"All three" means REST (`POST /collections/`, `DELETE /collections/{name}`), MCP (`add_collection`, `delete_collection`) and the CLI (`collection add`, `collection remove`). "Listed" means the folder is in the config's collection list.

| id | Scenario (Given / When / Then) |
| --- | --- |
| **S1** | **Given** an admin key and a folder on the server · **When** it is added on all three, with and without a model · **Then** a job ticket comes at once, the job ends `DONE`, and the collection is listed in the key's namespace with that model and is searchable |
| **S2** | **Given** the CLI · **When** `add` runs with `--json`, `--wait`, or both · **Then** stdout is the job as REST answers it (finished with `--wait`), progress goes to stderr, and a job that does not end `DONE` exits 1 |
| **S3** | **Given** a non-admin key · **When** it adds on all three · **Then** refused as admin only, nothing changed |
| **S4** | **Given** a relative path, an unsafe path, a listed path, a taken or invalid name, or an unsupported model · **When** it is added on all three · **Then** the same refusal text on each, and config, names and collections are unchanged |
| **S5** | **Given** the server at its ingest maximum, `POST /ingest` jobs counted · **When** an add arrives on REST or MCP · **Then** refused as `ingest_busy`, nothing changed, and the slot count is right afterwards |
| **S6** | **Given** the new name's lock is not freed in time · **When** an add runs · **Then** `store_busy` with the text of the other write routes, everything rolled back |
| **S7** | **Given** the same folder added by REST and MCP at once · **When** both run · **Then** one job, one refusal, one list entry |
| **S8** | **Given** indexing fails after the answer · **When** the job ends · **Then** it is `FAILED`, the folder stays listed, and a sync or a later file change indexes it |
| **S9** | **Given** watching is on, on a server that started with folders and on one that started with none · **When** a folder is added and a file is then added, changed and removed · **Then** the folder shows as watched once its observer has started, and the index follows, without re-ingesting unchanged files |
| **S10** | **Given** files added, changed and removed while the first indexing runs · **When** it ends `DONE` · **Then** the index matches the folder, and no watcher sync ran beside the add's ingest |
| **S11** | **Given** a folder added with watching on · **When** the server restarts · **Then** unchanged files are not ingested again |
| **S12** | **Given** watching is off · **When** folders are added and deleted · **Then** both work, nothing is watched, and status reads as today |
| **S13** | **Given** a listed folder, a folder in both lists, an own collection made by ingest, and a listed folder with nothing indexed · **When** an entitled key deletes each on all three · **Then** it is confirmed, gone from list, info, documents, search and the config lists, and the files stay on disk |
| **S14** | **Given** a non-admin key and a visible listed folder, with or without indexed content, or an own collection with a listed folder's name · **When** it deletes on all three · **Then** the admin-only refusal, nothing changed |
| **S15** | **Given** a non-admin key and its own unlisted collection · **When** it deletes on all three · **Then** it succeeds |
| **S16** | **Given** an unknown or other-namespace name, listed or not · **When** any key deletes it · **Then** "not found", never an admin refusal, nothing changed |
| **S17** | **Given** a pinned-only folder · **When** an admin or non-admin key deletes it · **Then** the pinned-only refusal |
| **S18** | **Given** a job or a job-less writer on the collection · **When** it is deleted on all three · **Then** `store_busy` with today's text (job id only for the own namespace), nothing changed; after the write ends the delete works |
| **S19** | **Given** a failure saving the config, removing graph data, dropping the table or deleting the metadata row · **When** a delete runs, then runs again · **Then** the first answers the failure with its code and the second finishes it |
| **S20** | **Given** graph data, with graph on, off, or failed to connect · **When** the collection is deleted · **Then** its graph tables are gone and those of other collections, similar names included, are untouched |
| **S21** | **Given** graph tables left with no collection behind them · **When** that name gets a collection again by add (also of an empty folder, or with a first indexing that fails), ingest, sync or import, also by two first ingests at once · **Then** the new collection's graph data is only its own, and the graph tables of other collections are untouched |
| **S22** | **Given** a watched folder · **When** it is deleted, and later a folder of the same name is added · **Then** the first is no longer watched and nothing is re-created from its changes; the new one is watched at its own path |
| **S23** | **Given** names with `#`, `?`, `%`, spaces or dots, an empty name and one with `/` · **When** `collection remove` runs · **Then** the request reaches that collection or nothing, never another route; empty and `/` send no request |
| **S24** | **Given** each refusal (400, 403, 404, 409, 422, 500, 503) · **When** the CLI receives it · **Then** one line with the server's reason and `Retry-After`, exit 1 |
| **S25** | **Given** an MCP client · **When** it lists tools, calls without identity, or disconnects mid-call · **Then** both tools show with their annotations, the unidentified call is refused, and a started add or delete completes |
| **S26** | **Given** unreadable metadata · **When** a delete arrives · **Then** `metadata_store_error`, nothing changed |
| **S27** | **Given** an installed server, a real agent and a real terminal · **When** an admin and a non-admin add, watch, follow and delete on all three · **Then** the behaviour holds, the tool texts and refusals say what to do, and CLI output is readable at 80 and 120 columns |
| **S28** | **Given** a data directory written by the previous release, with graph data of a deleted collection · **When** the new release starts and a folder of that name with files is added · **Then** the server starts without a migration step and the collection has no old graph data |
| **S29** | **Given** an add whose first indexing runs or is still being prepared (job `PENDING`, lock held) · **When** `POST /sync` is called · **Then** the sync reports that collection as busy, does not ingest it, and the add's indexing record stands |
| **S30** | **Given** a community rebuild, synonym or PageRank task running for a collection, with a further run pending · **When** it is deleted and the folder added again · **Then** the task is stopped, no further run starts, and the new collection has no old communities |
| **S31** | **Given** a listed folder · **When** its delete and an add of the same folder arrive at once · **Then** the add is refused (already listed, or name still registered) or runs after the delete; no half state is left, and an added folder is watched and indexed |
| **S32** | **Given** a server stopped in the middle of a delete, after the graph data or after the chunk table went · **When** it restarts and the delete is repeated where the collection is still there · **Then** the server starts and nothing of the collection is left |
| **S33** | **Given** the stub row or the job cannot be written · **When** an add runs on REST or MCP · **Then** it answers the failure, config, name record and metadata are unchanged, nothing is watched, and the lock and slot are free |
| **S34** | **Given** a listed folder with a chunk table holding rows and no metadata row · **When** an admin of the `default` namespace, or of another one, deletes it · **Then** for `default` the table and the list entry are gone; the other gets "not found" and nothing changes |
| **S35** | **Given** a collection with graph data · **When** a sync drops it or an import overwrites it with `force_overwrite` · **Then** its graph data is gone, and a failed graph removal is logged without failing the sync or import |
| **S36** | **Given** some files fail or are skipped during first indexing, also when the job ends `FAILED` · **When** a later sync or change runs · **Then** the ingested files were recorded and are not ingested again, and the others, and any edited after it was ingested, are tried again |
| **S37** | **Given** a folder whose observer is slow to start or cannot start (inotify limit) · **When** it is added · **Then** the ticket comes without waiting for the observer, the server keeps answering other requests and the add succeeds, unwatched when the observer failed |
| **S38** | **Given** graph on and a collection with graph data · **When** it is deleted and the folder added again in the same running server · **Then** the first indexing writes the graph data without error, and the graph holds only the new data |
| **S39** | **Given** a listed or pinned folder (from startup or added since) whose name has nothing stored, with or without a saved name or an empty chunk table · **When** a non-`default` key, admin or not, uses that name in `POST /ingest` (file, directory, `documents`, missing path), MCP `ingest_file` or `ingest_directory` (also without `collection`) or an import (also an empty one with a description), also two at once or with the sync · **Then** `collection name is not available to this namespace` (job `FAILED`, MCP `collection_unavailable`), no metadata row, chunk table or graph data is made, the job is never retried, and the next sync stores the name in `default` |
| **S40** | **Given** the same configured folders · **When** a `default` admin or non-admin key ingests under the name, a non-`default` key ingests into its own stored collection of that name or a new unconfigured name, its admin adds a folder (also while its own ingest or graph cleanup runs before its row exists), a sync or the watcher runs, or a non-`default` key exports an unstored folder's name · **Then** each succeeds as before, and the export answers `404`; after a delete delists a folder its name is free again |
| **S41** | **Given** a non-`default` namespace's stored collection with a configured folder's name, its model differing from the archive's · **When** its key imports over it with `force_overwrite` · **Then** the import ends `DONE`, the collection stays in that namespace and its `active_embedding_model` is the archive's |

---

## Frontend — Presentation (CLI) #frontend-role

**Scope:** `collection add` and `collection remove` in [cli/collection.py](../../../archon_search/cli/collection.py) on the helpers of [cli/_helpers.py](../../../archon_search/cli/_helpers.py) (`_send_or_exit`, `_error_message`, `_object_body_or_exit`, `_echo_json`, `_collection_segment`, `_given`, `_poll_job_to_end`). Can be built in parallel against C4. Writes its own unit and integration tests.
**Owns layer:** Presentation.

**Done when**

- [ ] `add` sends the path as typed, `embedding_model` only with `--model`, and keeps `X-Ingested-By: cli`, the two text lines, the `--wait` success line and the lock-wait timeout — S1, S4
- [ ] `--json` on `add` and `remove` prints the REST body alone; with `--wait` it prints the finished job and keeps progress on stderr — S2, S13
- [ ] `remove` sends the name as one encoded segment and refuses an empty or `/` name without a request — S23
- [ ] Every refusal and transport failure prints one cleaned line with the server's reason and exits 1, replacing the fixed pinned-only, write-in-progress and not-found texts — S14, S16, S17, S18, S24
- [ ] The help texts of both commands name the admin-key rule
- [ ] Tests that pin the old texts are updated, never re-pinned: [test_remove_collection_fe8.py](../../../tests/cli/test_remove_collection_fe8.py), [test_config_cmd.py](../../../tests/cli/test_config_cmd.py), [test_cli_collection.py](../../../tests/test_cli_collection.py)

---

## Backend — Entities · Use Cases · Adapters · Frameworks (Python) #backend-role

**Scope:** the new service and error kinds, the runtime port and its implementation, the watcher changes, the indexing record, graph removal, the REST and MCP adapters, app wiring, parity and guards. Writes both unit and integration tests, starting with characterization tests of the add and delete behaviour that stays.
**Owns layers:** Entities, Use Cases, Interface Adapters, Frameworks & Drivers.

**Done when**

- [ ] `CollectionRegistryService` is the only home of the C1 rules; the add and delete routes only build a command, call it and render; helpers, constants and busy texts move with it and nothing is left behind — S1, S4, S6, S7, S13, S17, S18
- [ ] The admin rule is checked in the service for both add and delete, after visibility and pinned-only for delete, and again under the collection lock — S3, S14, S15, S16
- [ ] `SearchStore` holds the reserved names, set by [app.py](../../../archon_search/server/app.py) at startup and by `CollectionRegistryService` with every config change; its creation check is used by the creating paths only, the missing-path row and `_ensure_meta_row` included — S39, S40
- [ ] `_ensure_collection_absent` in [routes_export.py](../../../archon_search/server/routes_export.py) takes the manifest's model and leaves a bare ownership row when a non-`default` owner overwrites a reserved name — S41
- [ ] `_unretriable_reason` in [maintenance_loop.py](../../../archon_search/jobs/maintenance_loop.py) refuses a retry of a job that failed with the ownership refusal — S39
- [ ] The ingest-busy and lock-busy answers keep REST's `Retry-After` form (`ingest_busy_503`, `store_busy_503`) and MCP gets the service text; add's lock timeout no longer has its own body — S5, S6
- [ ] A delete removes graph tables, chunk table, metadata row, list entry, recorded progress, name and watcher in the C1 order, and each failure leaves a state the same delete finishes; a failed add leaves nothing; an unreadable metadata read is `503` — S13, S19, S26, S31, S32, S33, S34
- [ ] An integration test with graph on deletes a collection, adds the folder again in the same server and checks the graph write, because `GraphStore` writes through its own Lance session while the drop goes through `SearchStore`'s — S38
- [ ] `SearchStore.drop_collection_graph` and `drop_orphan_graph` follow C3; the first is used by delete, the sync drop and the `force_overwrite` import, the second by the add and by `ensure_collection` before it creates a missing chunk table; `MaintenanceLoop` gains `stop_graph_work`, set as the store's hook — S20, S21, S28, S30, S35
- [ ] The eval code lane in [runner.py](../../../archon_search/eval/runner.py) pre-creates graph tables before its first ingest, which `ensure_collection` now drops; it creates the chunk table first
- [ ] An add's background work follows C2: the ingest task takes an optional per-file callback, only its ingested files are recorded, and a failure in the watch or record steps never fails the ingest or keeps the lock — S8, S9, S10, S11, S36
- [ ] `SearchCollectionSync` skips a collection a job may still write — S29
- [ ] `WatcherManager` gains remove, held changes, release and path lookup, and starts a run-time observer off the event loop; [app.py](../../../archon_search/server/app.py) creates it whenever watching is on and resolves paths at event time; nothing is watched or recorded with watching off — S9, S12, S22, S37
- [ ] [app.py](../../../archon_search/server/app.py) puts the runtime port on `app.state`; `create_mcp_http_app` renames `api_key_state` to `app_state` and the tools build the service from it; `add_collection` and `delete_collection` follow C5, and the tool-count docstring says so — S1, S25
- [ ] Every new error kind has a row in every REST error table, and `DELETE /collections/{name}` declares `403` — S14, S19
- [ ] Parity registry rows "S14 Delete collection" and "S15 Add collection (admin)" name the service methods and both tools with no waiver ([registry.py](../../../tests/parity/registry.py)); [field_registry.py](../../../tests/parity/field_registry.py) and [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py) cover both routes and both tools
- [ ] Both [server](../../../tests/server/openapi_snapshot.json) and [contract](../../../tests/contract/openapi_snapshot.json) snapshots and [openapi.json](../../../openapi.json) are regenerated
- [ ] Tests that pin changed behaviour or moved patch points are updated or deleted in the same commit: [test_routes_collections.py](../../../tests/test_routes_collections.py) (busy text, `save_config` and `create_task` patches, the no-search-store branches, which are removed with their tests), [test_collection_meta_rmw_race.py](../../../tests/test_collection_meta_rmw_race.py) and [test_be26_description_read_exposure.py](../../../tests/test_be26_description_read_exposure.py) (model-check patch), [test_mcp_export.py](../../../tests/test_mcp_export.py) and [test_readme_contract.py](../../../tests/test_readme_contract.py) (tool counts), [test_key_rotation_transports_e2e.py](../../../tests/integration/test_key_rotation_transports_e2e.py) and [test_mcp_keys_tools.py](../../../tests/server/test_mcp_keys_tools.py) (`app_state` rename)

---

## Tester #tester-role

**Scope:** the tester owns **e2e and manual** tests plus the project close-out. **Unit and integration** tests belong to the implementing dev.

Integration and e2e tests run in-process with `make_real_app` ([conftest.py](../../../tests/integration/conftest.py), `mcp_enabled`, `namespaces`, `graph_enabled`), the helpers of [_collection_helpers.py](../../../tests/integration/_collection_helpers.py) (`persisting` so that the config is written) and `cli_against_app` ([_cli_testclient_bridge.py](../../../tests/_cli_testclient_bridge.py)). Real filesystem events run in-process and each costs more than the 5 s debounce, so poll and keep watcher cases few. Watched state is visible in `GET /status` `readiness.watcher.watching`; assert unwatching there, because a deleted folder's changes are ignored even if its watcher lived on. Hold a writer with `SearchStore.collection_writer` for busy cases, inject failures with `monkeypatch`, and seed leftover graph tables through `GraphStore` before the server starts. One new e2e file, `tests/integration/test_add_delete_collection_e2e.py`, for the critical add, watch and delete paths.

**Allocation** — each scenario at the cheapest level that proves it *(unit + integration are dev-written; e2e + manual are the tester's tasks)*

| Scenario | Cheapest level |
| --- | --- |
| S1, S9, S10, S13 | e2e |
| S2, S3, S4, S5, S6, S7, S8, S11, S12, S14, S15, S16, S17, S18, S19, S20, S21, S22, S23, S24, S25, S26, S29, S30, S31, S32, S33, S34, S35, S36, S37, S38, S39, S40, S41 | integration |
| S27, S28 | manual |

**Manual** (checklist `tests/integration/test_add_delete_collection_manual_checklist.md`, roadmap definition of done): a smoke run against a real installed server on all three interfaces with the default key and a second-namespace key, watching on; a real agent over MCP adds a folder, follows the job with `get_job`, reads a refusal and deletes; CLI output at 80 and 120 columns; an upgrade from the previous release over the same data directory; documentation sweep (S27, S28).

**Done when**

- [ ] The e2e set passes — S1, S9, S10, S13
- [ ] The existing CLI smoke tests in [test_cli.py](../../../tests/smoke/test_cli.py) still pass, and the manual checks pass — S27, S28
- [ ] [BREAKING.md](../../../BREAKING.md) and its index row list: `403` for a non-admin delete of a listed folder; graph data removed by delete, sync drop and `force_overwrite` import, and a name's old graph tables dropped when a folder is added under it without a chunk table or its chunk table is first created; startup sync and `POST /sync` skipping a collection a job is writing and reporting it in `errors`; added folders watched without a restart, with `readiness.watcher.running` true on a watching server with no folder, and status `done` instead of `indexed`, or `failed` after a failed first indexing, for a folder added while watching; `POST /collections/` lock-timeout body; `503` instead of `500` for unreadable metadata on delete; ingest (REST and MCP, MCP without `collection` included) and import refusing a non-`default` key a new collection under a listed or pinned folder's name; maintenance no longer retrying a job refused for ownership; a configured folder's leftover table dropped by delete; CLI refusal texts and name encoding; two new MCP tools, with `add_collection` recording `ingested_by` `http` until roadmap S16
- [ ] Close-out: the Documentation update list is worked through; roadmap S14 and S15 are ticked in [roadmap.md](./roadmap.md); [learnings.md](../../../learnings.md) was read before the work and is updated as the root [CLAUDE.md](../../../CLAUDE.md) requires

---

## Documentation update

- [ ] [14_delete_add_collection-brief.md](./14_delete_add_collection-brief.md) — *new feature* (lists the changed behaviour, roadmap definition of done)
- [ ] [14_delete_add_collection-team-plan.md](./14_delete_add_collection-team-plan.md) — *new feature* (this file)
- [ ] [roadmap.md](./roadmap.md) — *new feature* (tick S14 and S15; note on S16 that `add_collection` switches `ingested_by` to `mcp` with the ingest tools)
- [ ] [BREAKING.md](../../../BREAKING.md) — *contradiction with code* (new entry; the older statement that delete is not admin only stops being true)
- [ ] [03_breaking_changes_index.md](../../MigrationGuide/03_breaking_changes_index.md) — *new feature*
- [ ] [20_application_service_layer_with_enforced_boundaries_and_interface_parity.md](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) — *new feature* (dated S14 and S15 amendments)
- [ ] [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) — *contradiction with code* (route rows, MCP tools and count, CLI table, busy text)
- [ ] [520_api_design_and_contracts.md](../../Architecture/520_api_design_and_contracts.md) — *contradiction with code* (mirrored pairs, tool count, busy text)
- [ ] [120_services_and_integration_architecture.md](../../Architecture/120_services_and_integration_architecture.md) — *contradiction with code* (watcher switch, run-time watching, route and tool tables)
- [ ] [110_component_catalog_and_layer_breakdown.md](../../Architecture/110_component_catalog_and_layer_breakdown.md) — *new feature*
- [ ] [130_data_architecture_and_persistence.md](../../Architecture/130_data_architecture_and_persistence.md) — *new feature* (graph tables removed with the collection, and when a name without a chunk table is added or gets one)
- [ ] [160_operational_readiness_monitoring_and_reliability.md](../../Architecture/160_operational_readiness_monitoring_and_reliability.md) — *contradiction with code* (`watcher.running` true on a watching server with no folder)
- [ ] [530_technical_debt_refactoring_roadmap.md](../../Architecture/530_technical_debt_refactoring_roadmap.md) — *contradiction with code* (the resolved CON-12 entry says the watcher entry outlives a delete)
- [ ] [140_error_handling_strategy.md](../../Architecture/140_error_handling_strategy.md) — *contradiction with code* (add's busy body, delete `403`)
- [ ] [150_security_and_privacy_architecture.md](../../Architecture/150_security_and_privacy_architecture.md) — *contradiction with code* (admin scope includes deleting a listed folder)
- [ ] [200_testing_strategy.md](../../Architecture/200_testing_strategy.md) — *new feature* (field-parity and thinness coverage)
- [ ] [01_threat_model.md](../../SecurityGuide/01_threat_model.md) — *new feature* (admin scope)
- [ ] [02_authentication_and_keys.md](../../SecurityGuide/02_authentication_and_keys.md) — *contradiction with code* (admin-only list)
- [ ] [03_authorization_and_acl.md](../../SecurityGuide/03_authorization_and_acl.md) — *new feature* (delete rule; configured folder names reserved from non-`default` keys)
- [ ] [40_backup_restore_disaster_recovery.md](../../OperatorGuide/40_backup_restore_disaster_recovery.md) — *new feature* (a non-`default` import cannot create a configured folder's name)
- [ ] [03_rest_client_python.md](../../DeveloperGuide/03_rest_client_python.md) — *contradiction with code* (add takes `embedding_model` and needs an admin key)
- [ ] [04_rest_client_typescript.md](../../DeveloperGuide/04_rest_client_typescript.md) — *contradiction with code* (`embedding_model`)
- [ ] [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md) — *new feature* (two tools, job ticket versus synchronous ingest, count, reserved folder names on ingest)
- [ ] [06_error_handling.md](../../DeveloperGuide/06_error_handling.md) — *contradiction with code* (`403`, codes, busy text)
- [ ] [50_ingestion_and_collections.md](../../UserManual/50_ingestion_and_collections.md) — *contradiction with code* (both commands, watching, graph removal, pinned-only wording, reserved folder names on ingest)
- [ ] [40_running_the_server.md](../../UserManual/40_running_the_server.md) — *contradiction with code* (added folders watched without a restart)
- [ ] [100_jobs_and_async_operations.md](../../UserManual/100_jobs_and_async_operations.md) — *new feature* (MCP add job, delete busy)
- [ ] [140_running_with_docker.md](../../UserManual/140_running_with_docker.md) — *new feature* (command table)
- [ ] [160_troubleshooting.md](../../UserManual/160_troubleshooting.md) — *contradiction with code* (admin-only list)
- [ ] [90_incident_runbook.md](../../OperatorGuide/90_incident_runbook.md) — *contradiction with code* (add's busy text; orphan graph tables: a delete, a folder add or a name's first content also removes the name's old tables)
- [ ] [60_graph_operations.md](../../OperatorGuide/60_graph_operations.md) — *contradiction with code* (orphan tables are no longer only removed by hand; a delete, a folder add without a chunk table and a name's first content drop the name's graph tables in every namespace)
- [ ] [quick_start.md](../../quick_start.md) — *new feature* (`--model`, `--json`)
- [ ] [README.md](../../../README.md) — *contradiction with code* (tool list and counts, admin-only list, CLI)
- [ ] [AGENTS.md](../../../AGENTS.md) — *new feature* (new service symbols)
- [ ] [CLAUDE.md](../../../CLAUDE.md) — *contradiction with code* (service symbols; qualify "auxiliary writes never fail their primary operation": a collection delete fails when its graph data cannot be removed)
- [ ] [tests/CLAUDE.md](../../../tests/CLAUDE.md) — *new feature* (parity and thinness coverage)
- [ ] [learnings.md](../../../learnings.md) — *new feature* (read before work, update within its caps)
- [ ] [30_configuration.md](../../UserManual/30_configuration.md) — *no change needed* (the `[collections]` and ingest-cap descriptions stay true)
- [ ] [50_maintenance_and_jobs.md](../../OperatorGuide/50_maintenance_and_jobs.md) — *new feature* (an ownership refusal is never retried; delete still cancels ingest retries)

**Consulted (read-only)**

- [00_service_layer_foundation_brief.md](./00_service_layer_foundation_brief.md), [11_delete_document-team-plan.md](./11_delete_document-team-plan.md), [13_patch_collection-team-plan.md](./13_patch_collection-team-plan.md) — rules and slice conventions
- [product_guide.md](../../product_guide.md), [archon-search.toml.example](../../../archon-search.toml.example) — watcher and `[collections]` description

---

## Open questions

None.

**Resolved in this revision**

- **Q1, the name-claim hole** (owner, 2026-12-31): fixed in this slice. Ingest on REST and MCP refuses a non-`default` key a new collection under a configured folder's name; import, the other way to create one, is refused the same way.
- **How the watcher takes new and removed folders** (brief): the manager exists whenever watching is on, holds each path, and gains remove and held changes; an add records the watch entry before it answers, while it holds the collection lock, and starts the observer in its background work, a delete removes the entry under the same lock, and the indexing record written after the first ingest gives the watcher its baseline.
- **Where graph removal sits in the delete** (brief): after the folder list is saved and before the chunk table drop, with the same rollback; the metadata row stays last. A repeat therefore always finds either the list entry or the row. Both graph removal and table drop are idempotent.
- **How add moves out of the routes** (brief): into `CollectionRegistryService`; the ingest task and the cap stay where they are and are reached through the C2 port, so `POST /ingest`, REST add and MCP add share one cap.
- **"A new collection starts with no graph data":** every drop removes the graph data, and an add of a name without a chunk table, like the one place a chunk table is first created, removes what is still there under the name, earlier releases' leftovers included.
- **Which namespaces' graph tables go:** all of them for the exact name, because the chunk table is shared by name; tables of releases without namespaces included.
- **Busy text on add:** `STORE_BUSY_DETAIL` with code `store_busy`, the lock-timeout answer of every other write route.
- **Listed folder for the admin rule:** the name's configured folder is in `[collections].collections`, the same name-to-folder rule delete already uses to edit the list; a folder in both lists counts as listed.
- **Pinned-only against the admin rule:** pinned-only is answered first, for every key, as the brief says.
- **MCP texts and attribution:** REST's texts, `http` as `ingested_by`, codes as in C1.
- **CLI `--json` with `--wait`:** the finished job, the same shape as the ticket.

---

## References

- **Brief:** [14_delete_add_collection-brief.md](./14_delete_add_collection-brief.md)
- **Tasks:** [14_delete_add_collection-tasks.md](./14_delete_add_collection-tasks.md)
