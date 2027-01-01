---
id: 16-REINDEX
feature: Reindex and reindex metadata on REST, MCP and CLI
brief: 16_reindex-brief.md
purpose: Agents, CLI operators and REST clients rebuild a collection's search data or refresh its file details, follow the job and can trust its result.
audience: Maintainers of archon-search and the coding agents that build roadmap slices S17 and S18 without memory of this discussion.
status: planned
roles: [frontend, backend, tester]
architecture: clean
---

# 16-REINDEX · Reindex and reindex metadata — Team Plan

**Story Points:** 40 — estimated 2027-01-01 with /estimate

**How to read this file**

- **Architecture approach:** Clean Architecture (default; no override skill was requested). **Layers:** Presentation · Use Cases · Interface Adapters · Entities · Frameworks & Drivers. In this repo (ADR 20): Use Cases are [services](../../../archon_search/services) plus the core modules such as [pipeline.py](../../../archon_search/pipeline.py); Interface Adapters are [server](../../../archon_search/server); Presentation is [cli](../../../archon_search/cli); Entities are [_types.py](../../../archon_search/_types.py) and [types.py](../../../archon_search/types.py); Frameworks & Drivers are [store.py](../../../archon_search/store.py), the [job store](../../../archon_search/jobs/store.py) and the composition root [app.py](../../../archon_search/server/app.py).
- **Deployment:** client+server. The CLI is an HTTP client of REST (**Frontend**); REST and MCP are adapters in one server process (**Backend**).
- **Contracts** are TypeSpec `.tsp` files in [tsp_contract](../../../tsp_contract); the REST seam also has an emitted OpenAPI file.
- **Role tags** (`#frontend-role`, `#backend-role`, `#tester-role`) mark each role-owned section. IDs (`S#`, `C#`, `Q#`) are the traceability thread; "roadmap S17" and "roadmap S18" are the two slices in the [roadmap](./roadmap.md), while a bare `S#` in this file means a scenario.
- **Delivery order:** roadmap S18 (file details) ships first and has no prerequisite; roadmap S17 (reindex) ships after [Re-reading a file keeps its tags and expiry date](../2026-12-31-020-reread-loses-scopes-and-expiry-brief.md), which is not built yet.
- **Slices:** scenarios S21 and S38–S42, and the file-details parts of S18, S19 and S44–S48, are roadmap S18 and ship alone; in C1, C2, C4, C5 and C6 the file-details operation is its share. Everything else is roadmap S17. A "Done when" line marked **[S18]** belongs to the first slice. Roadmap S18 includes every move it needs: the job status helpers, create-under-lock and the `start_task` port method.
- **Roadmap S16:** its [plan](./15_ingest-team-plan.md) moves the job status helpers to `services/job_status.py`, adds `services/collection_lock.py` and widens `CollectionRuntime`. This plan uses the same places. If S16 lands first, roadmap S18 reuses them; if S18 lands first, it creates them there and S16 finds them done.
- **Tasks** are not in this file — task breakdown is a separate downstream step.
- **Rule:** change a contract only by team agreement.

---

## Background

Reindex and the file-details refresh exist on REST and the CLI only, and both live in the route modules ([routes_collections.py](../../../archon_search/server/routes_collections.py), [routes_jobs.py](../../../archon_search/server/routes_jobs.py)) with no service. Reindex ignores per-file results, treats a missing folder as an empty one, and answers a finished job when there was nothing to do. With a pending model change it writes new-model vectors file by file into the live table while the old model is still the active one, then switches even when files failed or documents have no file.

---

## Goal

An agent starts either operation, follows the job to its end and can trust the result. REST, MCP and the CLI behave the same way, and a collection's search data is never left on a mix of two models.

---

## Scope

### In Scope

- Roadmap S17: a new MCP reindex tool and one shared implementation for REST, MCP and the CLI.
- Roadmap S18: a new MCP tool to refresh file details, with `dry_run` and `normalize_timestamps` as REST has them, and one shared implementation.
- Model change rebuilt from saved text, all or nothing, on all three interfaces.
- Honest job results: counts, and failed when the source folder is missing or any file fails.
- Refusal, on all three interfaces, of a reindex that has nothing to work from.
- `--json` on `collection reindex` and `collection reindex-metadata`.
- User documentation and [BREAKING.md](../../../BREAKING.md).

### Out of Scope

- Keeping tags and expiry dates on a re-read: its own item, [2026-12-31-020](../2026-12-31-020-reread-loses-scopes-and-expiry-brief.md), which ships before roadmap S17.
- Removing documents whose files were deleted: folder sync does that.
- A model change on a collection with no source folder: roadmap D13 stays.
- A model with another vector size: still refused (D13).
- MCP tool for migrate: roadmap S19.
- Progress while a reindex runs.

---

## Acceptance criteria

- Reindex and the file-details refresh can be started on REST, MCP and CLI, and each answers a job that the existing job tools follow.
- The same request is accepted or refused the same way on all three, for the same reason.
- A refusal happens before anything changes.
- A "done" reindex job means all of the work happened; every reindex job that its server finished shows how many files or documents succeeded and failed (one cut off by a restart shows none, unless its model switch had landed).
- With a model change pending, the model switches only when every document was rebuilt; after any failure, cancel or restart before the switch, the old search data and the old model are still in use and the change is still pending.
- Search answers from the old data while a model change rebuilds, and no search ever pairs one model's query vector with another model's stored vectors.
- Nothing added or deleted in a collection is lost because a rebuild was running.
- Any key can reindex the collections it can see; a collection of another namespace answers "not found".

---

## What does NOT change

- The two REST routes, the `ReindexMetadataRequest` body, the `202` answer and the job record's fields.
- The job tools (`get_job`, `list_jobs`, `cancel_job`), `/jobs` and `jobs` commands, and which jobs can be cancelled: reindex yes, metadata reindex no.
- The chunk table schema, the metadata table schema and the job store format: no migration.
- The result keys of a metadata reindex (`processed`, `updated`, `skipped`, `ts_normalized`, `warnings`, counted in chunks) and what it rewrites; tags and expiry dates are not touched.
- The D13 refusals of a model change, and how a model change is set or cancelled.
- Which files a re-read selects: the folder ingest rules.
- Search results of collections that are not switching model.
- No admin key is needed, as on REST today.

---

## Known limitations / accepted trade-offs

- Roadmap S17 waits on [2026-12-31-020](../2026-12-31-020-reread-loses-scopes-and-expiry-brief.md); until it ships, agents have no reindex tool.
- A model change loads both models and holds the new vectors in memory as packed float32 (about 150 MB per 100,000 chunks at 384 dimensions) plus one batch of text; the switch adds a table version, so disk use grows until maintenance prunes old versions. There is no size limit check.
- A model switch drops the collection's description routing vector, as today; for a collection on a non-default model it is not rebuilt.
- Readers of a collection wait while its switch is written: under a second at 100,000 chunks (merge measured at 0.4 s), longer for larger ones. Full-text search right after it scans until the index is refreshed.
- A job reports counts only; the failed files and their reasons are in the server log.
- A folder that holds one file over `max_file_mb`, or one that cannot be parsed, fails every reindex of it.
- A re-read keeps the old chunks of a file that now yields no text, and a file that fails part way through writing can be left partly rewritten (today's ingest behaviour).
- A file edited during a re-read, after it was read, is picked up only by the next change or sync, as today.
- A failed write of the indexing state after a switch makes the next sync re-read the folder once.
- A metadata preview reports `updated` 0, as today; a second preview waits for the first and can answer `store_busy`.
- A collection whose folder left the config is rebuilt when asked, but the next sync still drops it, as today.
- A retry job that neither starts nor can be written as failed stays `PENDING` and blocks a model change of its collection until a restart.

---

## Approach & architecture

A new use case class, `ReindexService`, becomes the only home of both operations: refusals, job creation, job execution and counts. REST and MCP become thin adapters, and the server only lends it a tracked task through one new method of the existing `CollectionRuntime` port. A model change stops re-reading files: it embeds the saved chunk text and swaps the vectors of the live table in one commit, protected by a restore point in the store.

### Architecture

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  CLI["CLI reindex commands *(mod)*"]
  REST["REST reindex routes *(mod)*"]
  MCPR["MCP reindex_collection and reindex_metadata *(new)*"]
  MCPI["MCP ingest tools *(mod)*"]
  EXP["export task *(mod)*"]
  OLD["route-module reindex tasks *(rm)*"]
  SVC["ReindexService *(new)*"]
  RT["CollectionRuntime and its server side *(mod)*"]
  JOBS["JobStore *(mod)*"]
  IDX["IndexingStateStore"]
  SRCH["SearchService and ExplainService *(mod)*"]
  PIPE["SearchPipeline *(mod)*"]
  LIFE["job status helpers *(mod)*"]
  STORE["SearchStore *(mod)*"]
  APP["server app startup *(mod)*"]

  CLI --> REST
  REST --> SVC
  MCPR --> SVC
  REST -.-> OLD
  SVC --> RT
  SVC --> PIPE
  SVC --> STORE
  SVC --> LIFE
  SVC --> IDX
  SVC --> JOBS
  LIFE --> JOBS
  PIPE --> STORE
  SRCH --> STORE
  MCPI --> STORE
  EXP --> STORE
  APP --> STORE
  APP --> RT
  APP --> JOBS

  class CLI modNode;
  class REST modNode;
  class MCPR newNode;
  class MCPI modNode;
  class EXP modNode;
  class OLD rmNode;
  class SVC newNode;
  class RT modNode;
  class JOBS modNode;
  class SRCH modNode;
  class PIPE modNode;
  class LIFE modNode;
  class STORE modNode;
  class APP modNode;
```

_Scope limited to the change neighbourhood: `DescriptionWriter` and other small parts are left out to stay within 15 nodes._

| Component | Change | Why |
|-----------|--------|-----|
| `ReindexService` | new | One implementation of both operations |
| MCP `reindex_collection`, `reindex_metadata` | new | Agents can start both |
| REST reindex routes | modified | Thin adapters |
| CLI reindex commands | modified | `--json`, counts, server's refusal text |
| `_reindex_task`, `_reindex_metadata_task` | removed | Move into the service |
| `SearchStore` and a switch module it owns | modified | Rebuild mark, vector switch, restore point, settle and quarantine, consistent read |
| `SearchPipeline` | modified | The folder ingest can isolate a failing file and stop between files |
| `SearchService`, `ExplainService` | modified | Read through the consistent-read helper |
| Export task | modified | Archive vectors and model name agree |
| MCP ingest tools | modified | Resolve the model only after registering as a writer |
| `CollectionRuntime`, `ServerCollectionRuntime` | modified | One method more: start a tracked task |
| `JobStore` | modified | Reports which jobs its load marked interrupted |
| `IndexingStateStore` | unchanged code | The service writes the new model into it |
| `DescriptionWriter` | modified | No vector of an old model after a switch |
| Job status helpers, create-under-lock | modified | Move out of `server/` into [services](../../../archon_search/services) |
| Server app startup | modified | Settles an interrupted switch; wires the port |

**Layer map (and role mapping)**

| Layer | Role | Components |
|-------|------|-----------|
| Presentation | **Frontend** (CLI) | `collection reindex`, `collection reindex-metadata`, [_helpers.py](../../../archon_search/cli/_helpers.py) |
| Use Cases | Backend | `ReindexService`, `CollectionRuntime`, job status helpers, services container, `SearchService`, `ExplainService`, `SearchPipeline`, `DescriptionWriter` |
| Interface Adapters | Backend | REST routes, MCP tools, export task, `ServerCollectionRuntime` |
| Entities | Backend | `ReindexJob`, `MetadataReindexJob` (shapes unchanged) |
| Frameworks & Drivers | Backend | `SearchStore` (with its `ReindexResult`), `JobStore`, `EmbedderCache`, app startup |

**What changes**

- The routes' checks and job creation, and the two task bodies, move into `ReindexService`; create-under-lock becomes one transport-free function in the service layer, also used by the community rebuild, and `server/_collection_job.py` goes.
- A model change no longer calls the folder ingest: it reads chunk text, embeds it with the target model and switches the vectors, the model and the centroid together.
- A re-read counts every selected file, keeps going after a failure, stops between files on cancel and fails on a missing or unreadable folder.
- Writes to a collection that is rebuilding are refused by the store; `POST /ingest`, which answers before it writes, also asks the store at admission.
- Search, explain and export read through one store helper that never spans a switch.

**Key decisions**

From the brief: rebuild from saved text, all or nothing; a "done" job means all of the work happened; a reindex with nothing to do is refused; any key may reindex its own collections; roadmap S18 ships before S17.

Made in this plan:

- **Switch in place, with a restore point** (recorded in a new ADR; ADR 20 gets only its dated slice amendments). Table rename is not supported by LanceDB OSS (`rename_collection` in [store.py](../../../archon_search/store.py) raises there), so a staging table cannot be swapped in. One `merge_insert` on `chunk_id` that carries only the vectors replaces them all in one new table version and keeps text, tags, expiry and ACL; a version tag plus `restore` brings the old version back, and the tag survives pruning. The full-text index covers no row after the merge, so the switch refreshes it. Probed on the installed LanceDB 0.41.0 with 100,000 chunks of 384 dimensions: merge 0.4 s, refresh 0.6 s.
- **One rule after any failed or interrupted switch.** The tag carries the job id, and the promoting row write clears `reindex_job_id`. If the row still points to that job, the old version is restored; otherwise the switch landed and the new one stays. The live failure path and startup use the same rule, so a failure after the row landed never puts old vectors under the new model, and a stale tag restores nothing.
- **A switch that cannot be put back quarantines only that collection**: its reads and writes answer `store_busy`, metadata edits included (an edit would clear the pointer the restore needs), and every other collection is served. The restore is retried at the next start only: the maintenance pass is off by default.
- **Startup stays fast.** Settling runs directly after the store connects, before the startup migrations (a restore must not drop columns they just added). It only looks at rows with a reindex pointer and does metadata commits; the reconciliation after it reads the job list and the row's stored count, and finishes before the startup sync and the watcher. Neither scans a table, so the rule that the lifespan never awaits slow work holds.
- **The switch is the point of no return.** A cancel before it ends the job cancelled on the old model; a cancel or shutdown during it is too late and the job ends done. A crash after it leaves the job to startup, which writes it done. The job state matches the model in use.
- **Searches never mix models.** A switch is two commits (vectors, then row), so without a guard a search in between ranks an old-model query against new vectors. One store helper waits out the switch and reruns a read that crossed it. Reading the tagged old version instead was rejected: the switch is under a second, and waiting is simpler. A multi-collection call nests the helper once per collection; routed explain wraps only the collections it chose.
- **A model change refuses to start beside another writer**, and MCP ingest resolves its model only after it registers as a writer; otherwise an ingest that had already picked the old model could write old vectors after the switch. A `PENDING` ingest job counts as such a writer: it is a maintenance retry waiting for the lock, which `find_active_collection_job` ignores.
- **Writes during a rebuild are refused with `store_busy`**, the brief's recommendation; ingest and document delete, which a running reindex does not refuse today, now do. The check is a mark in the store, so they fail at once instead of waiting for a lock; `POST /ingest` asks the same mark at admission. Import needs no new check: it already refuses an existing collection, and an overwrite import is refused while a job writes. The failed-ingest retry leaves a rebuilding collection for a later pass.
- **One sync after every model-change job** picks up what the watcher skipped (`release_watch` with sync), never during shutdown, where the next start's sync covers it.
- **A configured folder that is missing fails the job, a folder removed from the config does not.** The brief asks for the first (a missing source folder fails and changes nothing) and D13 leaves the second a collection without a source folder that still has a pending change, which is something to work from; the rebuild needs no file.
- **Counts:** `{unit, succeeded, failed}` on the job, files for a re-read, documents for a model change. No new job field, because an older server would reset its whole job store on an unknown one.
- **The sync is told about the switch**: before the job is done, the service sets the indexing state's model, otherwise [sync.py](../../../archon_search/sync.py) would re-read the whole folder at the next sync. Startup repeats it for a crashed job.
- **The service embeds directly** with the embedder from the cache; the pipeline gets no new method, only per-file isolation and a stop check on its folder ingest.
- **No new error kind.** Refusals are `VALIDATION` (as D13's "no source folder"), `COLLECTION_CONFLICT` (today's duplicate texts, `409`), `STORE_BUSY` (rendered by `_write_error_response`, which keeps REST's busy text) and `JOB_STORE_WRITE_FAILED` (`internal error`); an unseen name is `not_found`.
- **MCP names:** `reindex_collection` and `reindex_metadata`, argument `collection`.

### Actors & Use Cases

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  AG["Agent over MCP"]
  OP["CLI operator"]
  API["REST client"]
  UC1(["Start a reindex over MCP *(new)*"])
  UC2(["Refresh file details over MCP *(new)*"])
  UC3(["Reindex a collection *(mod)*"])
  UC4(["Switch embedding model all or nothing *(mod)*"])
  UC5(["Trust the job result and counts *(mod)*"])
  UC6(["Get JSON output *(new)*"])
  UC7(["Follow or cancel the job *(mod)*"])
  UC8(["Search during a rebuild *(mod)*"])
  UC9(["Refresh file details from CLI or REST *(mod)*"])

  AG --> UC1
  AG --> UC2
  AG --> UC4
  AG --> UC5
  AG --> UC7
  AG --> UC8
  OP --> UC9
  API --> UC9
  OP --> UC3
  OP --> UC4
  OP --> UC5
  OP --> UC6
  OP --> UC7
  API --> UC3
  API --> UC4
  API --> UC5
  API --> UC7

  class UC1 newNode;
  class UC2 newNode;
  class UC3 modNode;
  class UC4 modNode;
  class UC5 modNode;
  class UC6 newNode;
  class UC7 modNode;
  class UC8 modNode;
  class UC9 modNode;
```

### Flows

#### User Flow

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;

  A["Ask to reindex a collection *(mod)*"]
  B{"Can the server do it? *(mod)*"}
  C["Refused with the reason, nothing changed *(mod)*"]
  D["Job answered"]
  E{"Model change pending?"}
  F["Every document rebuilt from saved text *(new)*"]
  G["Source folder read again *(mod)*"]
  H{"All succeeded? *(new)*"}
  I["Done with counts *(mod)*"]
  J["Failed with counts; a model change keeps the old model *(mod)*"]
  K["Cancel *(mod)*"]

  A --> B
  B -- no --> C
  B -- yes --> D
  D --> E
  E -- yes --> F
  E -- no --> G
  F --> H
  G --> H
  H -- yes --> I
  H -- no --> J
  D --> K

  class A modNode;
  class B modNode;
  class C modNode;
  class F newNode;
  class G modNode;
  class H newNode;
  class I modNode;
  class J modNode;
  class K modNode;
```

#### Data Flow

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;

  AD["REST and MCP adapters *(mod)*"]
  SVC["ReindexService *(new)*"]
  EMB["EmbedderCache"]
  TXT["chunk table *(mod)*"]
  TAG["restore point *(new)*"]
  ROW["collection row *(mod)*"]
  JOB["jobs file *(mod)*"]
  IDX["indexing state *(mod)*"]

  AD -- "command" --> SVC
  SVC -- "job" --> JOB
  SVC -- "reindex job id" --> ROW
  TXT -- "saved text" --> SVC
  SVC -- "text" --> EMB
  EMB -- "new vectors" --> SVC
  SVC -- "switch: vectors, promotion" --> ST["SearchStore *(mod)*"]
  ST -- "tag current version" --> TAG
  ST -- "vectors, one commit" --> TXT
  ST -- "active model, centroid, pointer cleared" --> ROW
  SVC -- "counts" --> JOB
  SVC -- "indexed model" --> IDX
  TAG -. "restore after failure or crash" .-> TXT

  class AD modNode;
  class SVC newNode;
  class ST modNode;
  class TXT modNode;
  class TAG newNode;
  class ROW modNode;
  class JOB modNode;
  class IDX modNode;
```

#### Sequence

A model change, where order decides what survives a failure:

```mermaid
sequenceDiagram
  participant C as Caller
  participant S as ReindexService
  participant St as SearchStore
  participant E as Embedder
  participant R as CollectionRuntime

  C->>S: reindex(collection)
  S->>St: lock, check no other writer
  S->>S: create job, record its id
  S->>St: mark rebuilding, unlock
  S->>R: start the job task
  S-->>C: job PENDING
  S->>St: read saved chunk texts
  S->>E: embed with the target model
  E-->>S: new vectors
  Note over S: last cancel check
  S->>St: switch(vectors, promotion)
  St->>St: tag, replace vectors, write row
  alt a step failed and the row still points to this job
    St->>St: restore the tagged version
  end
  St->>St: remove tag, refresh full text
  St-->>S: new model or old model
  S->>St: clear mark
  S->>S: job DONE or FAILED with counts
  S->>R: sync the watched folder once
```

### Prior decisions

| Decision | Rationale | Constraint |
|----------|-----------|------------|
| [ADR 20](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md): one service per feature, thin adapters, transport-free services | Per-interface implementations drifted | The service imports nothing from `server/`; server effects through a port; visibility in the service; parity registry rows flipped; one port; usual dated amendments (the switch design goes into a new ADR) |
| [ADR 21](../../ADRs/21_one_collection_detail_and_one_way_to_list_collections.md): one collection detail | Interfaces reported different fields | Reindex outcomes must leave `needs_reindex`, `reindex_job_id` and the pending model truthful |
| [ADR 01](../../ADRs/01_lancedb_as_local_vector_store.md): LanceDB tables owned by `SearchStore`, single process | Embedded, zero deployment | The switch is built in `SearchStore`, with no external transaction service |
| [ADR 08](../../ADRs/08_per_collection_embedder_lru_cache.md) and [ADR 11](../../ADRs/11_embedder_cache_bounded_waiter_timeout.md): embedders from one cache with a bounded wait | Bounded memory, no hang | The rebuild takes the target embedder from the cache; not ready fails the job and keeps the old model |
| [ADR 18](../../ADRs/18_pytorch_runtime_replaces_fastembed.md): models are registry specs with fixed dimension | Stored vectors stay comparable | The rebuild embeds with the target spec's own truncation and batching |
| [ADR 04](../../ADRs/04_multi_collection_router_with_centroid_preranking.md): routing by a centroid tagged with its model | Bounded query cost | The new centroid is written in the same row write as the new model |
| [ADR 07](../../ADRs/07_description_embedding_hybrid_routing.md): optional description routing vector | Helps diffuse collections | A description vector of the old model must not survive the switch |
| [ADR 19](../../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md): every document change is finalized in the pipeline | Descriptions stay current | A re-read finishes through that routine; manual descriptions are never overwritten |
| [ADR 09](../../ADRs/09_mcp_http_mount_and_namespace_propagation.md) and [ADR 17](../../ADRs/17_mcp_namespace_via_public_get_http_request.md): MCP in the REST app, identity from the request | One auth path, fail closed | Both new tools resolve the caller; another namespace answers "not found" |

### Contradictions

| Kind | What | Owner |
|------|------|-------|
| brief vs. reality | The brief recommends refusing writes "as other writes during a long operation are refused today"; today a running reindex does refuse import, collection delete and a model change, and the folder sync skips the collection, but ingest (REST, MCP) and document delete are not refused | open question — answered by this plan (refused, as the brief recommends) |
| code vs. docs | [50_ingestion_and_collections.md](../../UserManual/50_ingestion_and_collections.md), [160_troubleshooting.md](../../UserManual/160_troubleshooting.md) and [05_data_migration.md](../../MigrationGuide/05_data_migration.md) say reindex drops the table and clears the indexing state; it only ingests the folder again | doc needs updating |
| code vs. docs | [160_operational_readiness_monitoring_and_reliability.md](../../Architecture/160_operational_readiness_monitoring_and_reliability.md) documents an MCP `reindex` tool and progress through the indexing state; neither exists | doc needs updating |
| code vs. docs | [80_capacity_and_performance.md](../../OperatorGuide/80_capacity_and_performance.md), [210_performance_and_scalability.md](../../Architecture/210_performance_and_scalability.md) and [220_accessibility_and_internationalization.md](../../Architecture/220_accessibility_and_internationalization.md) say reindex forces a centroid recompute and full-text rebuild or reports progress; it does not | doc needs updating |

---

## Contracts / seams

Logical, not code. TypeSpec 1.17.0: internal, MCP and CLI seams are core-construct files (compiled with `--no-emit`); the REST seam is a TypeSpec HTTP service with an emitted OpenAPI file.

**C1 — Reindex use cases**  *(Interface Adapters ↔ Use Cases)* — [16_reindex-c1-reindex-service.tsp](../../../tsp_contract/16_reindex-c1-reindex-service.tsp)
`reindex` and `reindex_metadata`: commands, the job answered, every refusal in check order with its code and text, and the startup reconciliation.

**C2 — Job execution and server port**  *(Use Cases ↔ Interface Adapters and Frameworks & Drivers)* — [16_reindex-c2-reindex-job-runtime.tsp](../../../tsp_contract/16_reindex-c2-reindex-job-runtime.tsp)
The re-read and rebuild modes, cancel, shutdown and failure rules, the job result's counts and fixed error texts, the `start_task` method of `CollectionRuntime`.

**C3 — Model switch in the store**  *(Use Cases ↔ Frameworks & Drivers)* — [16_reindex-c3-model-switch-store.tsp](../../../tsp_contract/16_reindex-c3-model-switch-store.tsp)
The rebuild mark and admission check, the switch with its restore point, the settle rule and quarantine, the consistent read, the description guard, tag cleanup at pruning.

**C4 — REST reindex and reindex-metadata**  *(client ↔ server)* — [16_reindex-c4-rest-reindex.tsp](../../../tsp_contract/16_reindex-c4-rest-reindex.tsp), [openapi.yaml](../../../tsp_contract/16_reindex-c4-rest-reindex.openapi.yaml)
Both routes' answers and refusals; what C6 consumes and C5 matches in behaviour.

**C5 — MCP reindex tools**  *(client ↔ server over MCP)* — [16_reindex-c5-mcp-reindex-tools.tsp](../../../tsp_contract/16_reindex-c5-mcp-reindex-tools.tsp)
Arguments, job answer, error codes, annotations.

**C6 — CLI reindex commands**  *(Presentation ↔ REST)* — [16_reindex-c6-cli-reindex.tsp](../../../tsp_contract/16_reindex-c6-cli-reindex.tsp)
Options, output and exit codes.

---

## Data

```mermaid
erDiagram
  collection_row["collection row"] {
    string name
    string namespace
    string active_embedding_model
    string pending_embedding_model
    string reindex_job_id
    list centroid
  }
  chunk_table["chunk table (mod)"] {
    string chunk_id
    string text
    list vector
    string expires_at
    list scopes
  }
  restore_point["restore point (new)"] {
    string tag
    int table_version
  }
  reindex_job["ReindexJob (mod)"] {
    string job_id
    string status
    string target_embedding_model
    dict result
    string error
  }
  collection_row ||--o| chunk_table : "describes"
  chunk_table ||--o| restore_point : "has (new)"
  collection_row ||--o| reindex_job : "points to"
```

**Migration notes**

- No schema migration and no new job store field. An upgraded server works on existing tables: every chunk already holds its text.
- A model switch writes only vectors and the collection row. Graph tables are keyed by chunk and document ids, which do not change.
- A new server-startup step settles a switch that a crash interrupted.

**Entity model changes**

- The chunk table carries one version tag, named after the job, while a switch runs.
- `ReindexJob.result` is filled with `unit`, `succeeded` and `failed`.

---

## Scenarios #tester-role

Behavioural only. "Refused" always means: the stated reason, and no job, no data change and no model change. "Reindex" without an interface means REST, MCP and CLI: all three at e2e, one of them is enough for a scenario proved below e2e.

| id | Scenario (Given / When / Then) |
|----|--------------------------------|
| **S1** | **Given** an indexed collection with a source folder and no pending model · **When** an agent calls `reindex_collection` · **Then** it gets a job at once, follows it with `get_job`, and it ends done with the number of files succeeded and none failed |
| **S2** | **Given** the same collection · **When** reindex is started over REST or CLI · **Then** the same files are read the same way and the job reads the same; `--wait` prints the counts |
| **S3** | **Given** a pending model change · **When** reindex runs · **Then** every document is rebuilt with the new model, the model is switched, nothing stays pending, the job is done with document counts, and search uses the new model |
| **S4** | **Given** a pending model change and documents with no file in the folder (inline text, an outside file, a deleted file) · **When** reindex runs · **Then** they are rebuilt too |
| **S5** | **Given** stored tags, expiry dates, access rules and graph data, and files edited since · **When** a model change rebuild runs · **Then** all of them are unchanged and the edits are not picked up |
| **S6** | **Given** a model change rebuild in progress · **When** search, search with context, multi-collection search or explain is called, also on another collection · **Then** it is answered while the rebuild runs, for this collection from the old data and the old model |
| **S7** | **Given** a search that is under way while the switch happens · **When** it completes · **Then** its query vector and the stored vectors are of the same model |
| **S8** | **Given** a finished model switch · **When** a query is routed · **Then** the new centroid and its model are used and no description vector of the old model |
| **S9** | **Given** a finished model switch in a synced folder · **When** the next sync or watcher event runs · **Then** the folder is not re-read for the model change; an edited file is still picked up |
| **S10** | **Given** a pending model change on a collection with no chunks · **When** reindex runs · **Then** the model switches and the job is done with zero counts |
| **S11** | **Given** a pending model change on a collection whose folder is no longer in the config file · **When** reindex is asked for · **Then** it is accepted and rebuilds from saved text |
| **S12** | **Given** an existing, empty source folder and no pending change · **When** reindex runs · **Then** the job is done with zero counts |
| **S13** | **Given** a configured source folder that is missing or cannot be listed · **When** reindex runs, with or without a pending change · **Then** the job fails with that reason and nothing changes |
| **S14** | **Given** a folder where some files cannot be parsed, are too large, or fail while embedding or writing · **When** it is reindexed without a model change · **Then** the other files are rebuilt and the job fails with both counts |
| **S15** | **Given** a folder over `max_discovered_files` · **When** it is reindexed · **Then** the job fails with that reason and nothing changes |
| **S16** | **Given** a collection with no source folder and no pending change · **When** reindex is asked for · **Then** refused: nothing to reindex |
| **S17** | **Given** a listed folder that was never indexed · **When** reindex is asked for · **Then** refused with that reason, not "not found" and not an empty success |
| **S18** | **Given** a collection of another namespace, or an unknown name · **When** either operation is asked for · **Then** "not found" |
| **S19** | **Given** a non-admin key · **When** it reindexes or refreshes a collection it can see · **Then** accepted |
| **S20** | **Given** a reindex that is pending, running or still stopping after a cancel · **When** another is started · **Then** refused: already in progress |
| **S21** | **Given** a running file-details refresh · **When** another is started · **Then** refused; a preview is handled as today |
| **S22** | **Given** another write running on the collection (ingest on any interface, sync, import, migration, metadata reindex) or its lock not free · **When** a model change reindex is asked for · **Then** refused with `store_busy` |
| **S23** | **Given** a model change rebuild in progress · **When** content is ingested over REST, CLI or MCP, a document is deleted, or an in-place migration of any collection is asked for · **Then** it answers `store_busy` at once, with no job, nothing written or removed, and the same call succeeds once the job shows finished; an import or a rewrite migration is refused as today |
| **S24** | **Given** a model change rebuild in progress · **When** files of a watched folder change, or maintenance cleanup or ingest retry passes · **Then** the folder is synced once the job ends, without waiting for another change, and cleanup and retry run on a later pass without using up a retry |
| **S25** | **Given** a model change rebuild in progress · **When** the description or default expiry is edited, also exactly while the switch happens · **Then** it is saved and survives the switch, no description vector of the old model remains, and another model change is refused |
| **S26** | **Given** an export that overlaps a model switch · **When** the archive is finished · **Then** its vectors are all of the model it names |
| **S27** | **Given** a model change rebuild before the switch · **When** the job is cancelled · **Then** it ends cancelled, the old data and model stay, the change stays pending, writes work again and reindex can be run again |
| **S28** | **Given** a cancel that arrives while the switch is being written · **When** the job ends · **Then** it is done and the new model is in use |
| **S29** | **Given** a running re-read of a folder · **When** it is cancelled · **Then** it stops before the next file and ends cancelled with the counts so far; files already read stay |
| **S30** | **Given** a reindex job not yet started · **When** it is cancelled · **Then** it ends cancelled with nothing run and writes are not blocked |
| **S31** | **Given** a model change rebuild · **When** the model cannot be loaded, embedding fails or the disk is full · **Then** the job fails, the old data and model stay and the change stays pending |
| **S32** | **Given** the vectors were replaced · **When** writing the new model name fails · **Then** the old vectors are put back and the job fails; when the failure comes after the name was written, the new vectors stay and the job is done |
| **S33** | **Given** a model change rebuild · **When** the server is stopped · **Then** before the switch the job ends cancelled; during it the server waits for the switch and the job ends done; data and model agree either way |
| **S34** | **Given** a model change rebuild · **When** the server is killed before the switch · **Then** after the start the job is failed, the old data and model are in use and the change is pending |
| **S35** | **Given** the server is killed between replacing the vectors and writing the new model · **When** it starts again · **Then** the old vectors are back before any request is served, and vector and full-text search work |
| **S36** | **Given** the server is killed after the switch was written and before the job was recorded · **When** it starts · **Then** the new model is in use, the job is done and the next sync does not re-read the folder |
| **S37** | **Given** a switch that cannot be put back, in a running server or at start · **When** the collection is read or written · **Then** it answers `store_busy` and the log names it; other collections and routed search work, the restore is tried again at the next start, and the collection can still be deleted and added again |
| **S38** | **Given** a collection with content · **When** an agent calls `reindex_metadata` with `dry_run` · **Then** the job reports what was examined and nothing is written |
| **S39** | **Given** the same collection · **When** it is refreshed on any interface, with or without `normalize_timestamps` · **Then** the same fields change as over REST today and tags and expiry dates are untouched |
| **S40** | **Given** a visible folder with nothing stored · **When** its details are refreshed · **Then** the job is done with zero counts |
| **S41** | **Given** stored content whose file no longer exists · **When** details are refreshed · **Then** the job is done with warnings for it, as today |
| **S42** | **Given** a running file-details refresh · **When** it is cancelled · **Then** the cancel is refused, as today |
| **S43** | **Given** a model change rebuild in progress · **When** a file-details refresh that writes is asked for · **Then** refused with `store_busy` |
| **S44** | **Given** `--json` on either command · **When** it runs without and with `--wait`, on success, refusal and a failed job · **Then** it prints the ticket or the finished job, errors go to stderr and only success exits 0 |
| **S45** | **Given** a refusal or a failed or cancelled job · **When** the CLI runs `--wait` without `--json` · **Then** it prints the server's reason and, for a reindex job, the counts, and exits 1 |
| **S46** | **Given** today's REST clients · **When** they call either route with a valid request · **Then** the path, body and `202` job shape are unchanged |
| **S47** | **Given** an MCP client that disconnects right after calling either tool · **When** the server continues · **Then** the job is created and runs |
| **S48** | **Given** the job or its pointer cannot be written, or its task cannot be started or is cancelled before it runs · **When** a reindex is asked for · **Then** no running job, no blocked writes, and a new reindex is accepted |
| **S49** | **Given** a writing file-details refresh running on the collection · **When** a reindex is asked for · **Then** refused with `store_busy` |
| **S50** | **Given** stored rows that share a chunk id · **When** a model change rebuild runs · **Then** it switches, and those rows carry the new model's vector |

---

## Frontend — Presentation (CLI) #frontend-role

**Scope:** `collection reindex` and `collection reindex-metadata` in [collection.py](../../../archon_search/cli/collection.py): `--json`, counts for finished reindex jobs, the server's own text for refusals, and moving both commands' hand-written request handling to the shared helpers of [_helpers.py](../../../archon_search/cli/_helpers.py). Writes unit and integration tests for its tasks. Contract C6.
**Owns layer:** Presentation.

**Done when**

- [ ] **[S18]** `--json` prints the ticket or the finished job on `reindex-metadata` — S44
- [ ] `--json` does the same on `reindex` — S44
- [ ] A finished reindex job prints its counts, also when failed or cancelled — S2, S45
- [ ] **[S18]** On `reindex-metadata`, refusals print the server's reason with the name safely encoded, and exit codes tell success from failure — S18, S44, S45
- [ ] The same holds on `reindex` — S16, S17, S22, S44, S45

---

## Backend — Entities · Use Cases · Adapters · Frameworks (Python) #backend-role

**Scope:** `ReindexService` with its commands and refusals; the `start_task` port method; thin REST routes and the two MCP tools; the store's rebuild mark, switch, settle, quarantine and consistent read; the admission check on ingest; per-file isolation in the folder ingest; the description-writer guard; the new ADR; parity registry, field-parity tables and adapter-thinness scan. Writes unit and integration tests for its tasks. Contracts C1–C5.
**Owns layers:** Entities, Use Cases, Interface Adapters, Frameworks & Drivers.

**Known blast radius**

- Allowlist entries in [test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py) towards `routes_jobs`: roadmap S18 removes those of `_collection_job.py`, `routes_graph.py` and `routes_sync.py` if S16 has not already; `routes_collections.py` keeps its entry until roadmap S17 removes the reindex task import.
- `SERVICE_NOT_READY_DETAIL` moves to the HTTP helper module [_ingest_lock.py](../../../archon_search/server/_ingest_lock.py) and `MetaJobPointer` moves with create-under-lock; both routes that import them follow.
- Roadmap S18 tests: [test_no_internal_error_leak_jobs.py](../../../tests/test_no_internal_error_leak_jobs.py) and [test_be20_whole_row_writers.py](../../../tests/integration/test_be20_whole_row_writers.py) (both import the refresh task; roadmap S17 edits them again), [test_csp120_be4_reindex_metadata_route.py](../../../tests/integration/test_csp120_be4_reindex_metadata_route.py), [test_be2_rebuild_route.py](../../../tests/integration/test_be2_rebuild_route.py), [test_jobs_resume_cancel_real_app.py](../../../tests/integration/test_jobs_resume_cancel_real_app.py), [test_rest_patch_collection.py](../../../tests/integration/test_rest_patch_collection.py), [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py).
- Roadmap S17 tests: [test_http_per_collection_model.py](../../../tests/integration/test_http_per_collection_model.py) (patches the folder ingest for a model change).
- Tests that patch reindex symbols in the route modules move to the service, and log assertions on the `routes_jobs` logger follow the moved helper: [test_be3_community_rebuild_task.py](../../../tests/test_be3_community_rebuild_task.py), [test_csp120_be3_sync_route.py](../../../tests/server/test_csp120_be3_sync_route.py), [test_c1_bug_repros.py](../../../tests/test_c1_bug_repros.py), [test_routes_jobs.py](../../../tests/test_routes_jobs.py), [test_routes_collections.py](../../../tests/test_routes_collections.py).
- [test_s22_single_file_ingest_reindexable.py](../../../tests/integration/test_s22_single_file_ingest_reindexable.py) and [test_s22_reindex_preserves_collection.py](../../../tests/integration/test_s22_reindex_preserves_collection.py) expect a done job for a collection with no source folder; it is now refused.
- The crash tests need a deterministic failure point between the vector commit and the row write.
- The server's refusal text replaces the CLI's own, and the completion line gains counts: [test_patch_collection_e2e.py](../../../tests/integration/test_patch_collection_e2e.py) (roadmap S18) and the smoke [test_cli.py](../../../tests/smoke/test_cli.py) (roadmap S17) assert the old lines.
- Search, search with context and explain list `store_busy` as unreachable today; a quarantined collection reaches it.
- The default test models return zero vectors: a test that must tell old from new model needs model-dependent stub vectors.
- MCP tool count grows by one per slice (29 → 30 → 31, 25 → 26 → 27 without a key store; one more each if roadmap S16 lands first): [test_readme_contract.py](../../../tests/test_readme_contract.py), [test_mcp_slice1_be3.py](../../../tests/integration/test_mcp_slice1_be3.py), [test_collection_info_e2e.py](../../../tests/integration/test_collection_info_e2e.py), [test_mcp_tool_count_docs.py](../../../tests/test_mcp_tool_count_docs.py), [test_mcp_export.py](../../../tests/test_mcp_export.py), [test_mcp_explain.py](../../../tests/server/test_mcp_explain.py), [test_mcp_update_collection.py](../../../tests/server/test_mcp_update_collection.py), the `create_app` docstring in [mcp.py](../../../archon_search/server/mcp.py) and the smoke [test_job_resume_cancel.py](../../../tests/smoke/test_job_resume_cancel.py) (not run by CI).
- Both snapshots, [openapi_snapshot.json](../../../tests/contract/openapi_snapshot.json) and the server's [openapi_snapshot.json](../../../tests/server/openapi_snapshot.json), the root [openapi.json](../../../openapi.json) and the [parity registry](../../../tests/parity/registry.py) rows for both slices.
- The `update_collection` tool description in [mcp.py](../../../archon_search/server/mcp.py) points agents to the CLI for reindex; it must name the new tool.
- Roadmap S16 edits the same route module, MCP module and runtime port; whichever lands second adapts.

**Done when**

- [ ] **[S18]** The refresh has one implementation, its parity row names the service method with no waiver, and it behaves as over REST today — S18, S19, S21, S38–S42, S46–S48
- [ ] REST routes and MCP tools hold no reindex rule of their own; the reindex parity row names its service method and has no waiver — S1, S2, S46, S47
- [ ] Refusals and visibility are the same on REST and MCP and change nothing — S16–S20, S48, S49
- [ ] A re-read counts every file, fails honestly and stops on cancel — S12–S15, S29, S30
- [ ] A model change rebuilds from saved text and switches only when all of it succeeded — S3–S5, S8, S10, S11, S27, S28, S31, S32, S50
- [ ] A failure or restart at any point leaves data, model and job state in agreement, or the collection quarantined — S33–S37
- [ ] Readers never mix models and the sync does not redo the switch — S6, S7, S9, S26
- [ ] Nothing is lost to writes around a rebuild — S22–S25, S43

---

## Tester #tester-role

**Scope:** the tester owns **e2e and manual** tests plus the project close-out. **Unit and integration** tests belong to the implementing dev: integration exercises a component or one interface with its neighbours faked or forced, e2e goes through the public interfaces of the whole app. E2e runs the real app in process in [tests/integration](../../../tests/integration) (real store and pipeline, stubbed models with model-dependent vectors where two models are compared), with the CLI bridge for real commands and a child process that exits at a chosen point for the crash cases; one pass on a real server with real models is added to [tests/smoke](../../../tests/smoke), which CI does not run. Manual results go into a checklist file beside the integration tests. Manual extras: a real switch between two real models of one vector size with disk and memory measured; a real agent judging tool descriptions, refusals and results; CLI output at 80 and 120 columns; upgrade over an existing data directory.

**Done when**

- [ ] **[S18]** The file-details e2e scenarios and the smoke pass are recorded, and the close-out (docs list, roadmap tick) is done
- [ ] The reindex e2e scenarios, the smoke pass and the manual checklist are recorded, and the close-out is done

**Allocation** — each scenario at the cheapest level that proves it *(unit + integration are dev-written; e2e + manual are the tester's tasks)*

| Scenario | Cheapest level |
|----------|----------------|
| S1 | e2e (plus smoke) |
| S2 | e2e (plus smoke) |
| S3 | e2e (plus manual with real models) |
| S4 | integration |
| S5 | integration |
| S6 | e2e |
| S7 | integration |
| S8 | integration |
| S9 | integration |
| S10 | integration |
| S11 | integration (seeded state) |
| S12 | integration |
| S13 | e2e |
| S14 | e2e |
| S15 | integration |
| S16 | e2e |
| S17 | e2e |
| S18 | e2e |
| S19 | e2e |
| S20 | e2e |
| S21 | integration |
| S22 | integration |
| S23 | e2e |
| S24 | integration |
| S25 | integration |
| S26 | integration |
| S27 | e2e |
| S28 | integration |
| S29 | e2e |
| S30 | integration |
| S31 | integration |
| S32 | integration |
| S33 | integration |
| S34 | integration |
| S35 | e2e (child process crash) |
| S36 | integration |
| S37 | integration |
| S38 | e2e |
| S39 | e2e (plus smoke) |
| S40 | integration |
| S41 | integration |
| S42 | integration |
| S43 | integration |
| S44 | e2e |
| S45 | unit |
| S46 | integration (characterization) |
| S47 | integration |
| S48 | integration |
| S49 | integration |
| S50 | integration |

---

## Documentation update

- [x] [16_reindex-brief.md](./16_reindex-brief.md) — open questions closed, restart edge case made exact (done with the task breakdown)
- [ ] [200_testing_strategy.md](../../Architecture/200_testing_strategy.md) — *new feature* (the smoke file in the smoke list)
- [ ] [tests/CLAUDE.md](../../../tests/CLAUDE.md) — *new feature* (same)
- [ ] [16_reindex-team-plan.md](./16_reindex-team-plan.md) — *new feature* (this file)
- [ ] [roadmap.md](./roadmap.md) — *new feature* (tick S17 and S18)
- [ ] [BREAKING.md](../../../BREAKING.md) — *new feature* (two new MCP tools; a model change rebuilds from saved text, so edited files are not picked up; never indexed answers `422` instead of `404` and nothing to reindex `422` instead of an empty success; `409` also while a cancelled reindex still writes; failed where done was; job result; cancel stops a re-read, and a cancel during the switch ends done; `store_busy` for a model change beside another write, for a reindex beside a writing refresh, and, during a model change, for ingest, document delete, a writing refresh and in-place migration of any collection; `store_busy` for a quarantined collection)
- [ ] New ADR for the model switch (number 22) — *new feature* (restore point, settle rule, quarantine)
- [ ] [990_documentation_index_and_contribution_guide.md](../../Architecture/990_documentation_index_and_contribution_guide.md) — *new feature* (list ADR 22)
- [ ] [CLAUDE.md](../../../CLAUDE.md) — *contradiction with code* (the list of service classes)
- [ ] [90_export_import.md](../../UserManual/90_export_import.md) — *contradiction with code* (reindex does not re-read files with a pending model)
- [ ] [40_backup_restore_disaster_recovery.md](../../OperatorGuide/40_backup_restore_disaster_recovery.md) — *contradiction with code* (same)
- [ ] [10_deployment_topologies.md](../../OperatorGuide/10_deployment_topologies.md) — *contradiction with code* (a shutdown during a switch ends the job done)
- [ ] [140_running_with_docker.md](../../UserManual/140_running_with_docker.md) — *contradiction with code* (same)
- [ ] [100_system_architecture_overview.md](../../Architecture/100_system_architecture_overview.md) — *contradiction with code* (names the old task modules)
- [ ] [03_breaking_changes_index.md](../../MigrationGuide/03_breaking_changes_index.md) — *new feature*
- [ ] [20_application_service_layer_with_enforced_boundaries_and_interface_parity.md](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) — *new feature* (the usual dated amendments for roadmap S18 and S17)
- [ ] [README.md](../../../README.md) — *contradiction with code* (MCP tool list and count)
- [ ] [AGENTS.md](../../../AGENTS.md) — *contradiction with code* (tool list and count)
- [ ] [50_ingestion_and_collections.md](../../UserManual/50_ingestion_and_collections.md) — *contradiction with code* (what reindex does, refusals, counts, writes during a model change, `--json`, MCP tools)
- [ ] [55_chunk_metadata_and_enrichment.md](../../UserManual/55_chunk_metadata_and_enrichment.md) — *new feature* (MCP tool, `--json`)
- [ ] [150_security_and_privacy_architecture.md](../../Architecture/150_security_and_privacy_architecture.md) — *contradiction with code* (names the deleted job-creation module)
- [ ] [100_jobs_and_async_operations.md](../../UserManual/100_jobs_and_async_operations.md) — *contradiction with code* (what done means, counts, cancel, `--wait` list)
- [ ] [160_troubleshooting.md](../../UserManual/160_troubleshooting.md) — *contradiction with code* (stuck reindex, what reindex clears)
- [ ] [05_data_migration.md](../../MigrationGuide/05_data_migration.md) — *contradiction with code* (manual reindex procedure)
- [ ] [80_capacity_and_performance.md](../../OperatorGuide/80_capacity_and_performance.md) — *contradiction with code* (recompute claim; memory and disk of a model change)
- [ ] [90_incident_runbook.md](../../OperatorGuide/90_incident_runbook.md) — *contradiction with code* (a running reindex now stops on cancel; a quarantined collection)
- [ ] [50_maintenance_and_jobs.md](../../OperatorGuide/50_maintenance_and_jobs.md) — *new feature* (cleanup skips a rebuilding collection)
- [ ] [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md) — *contradiction with code* (two tools, count)
- [ ] [06_error_handling.md](../../DeveloperGuide/06_error_handling.md) — *contradiction with code* (new refusals and codes)
- [ ] [110_component_catalog_and_layer_breakdown.md](../../Architecture/110_component_catalog_and_layer_breakdown.md) — *new feature* (reindex service)
- [ ] [120_services_and_integration_architecture.md](../../Architecture/120_services_and_integration_architecture.md) — *contradiction with code* (tool count)
- [ ] [130_data_architecture_and_persistence.md](../../Architecture/130_data_architecture_and_persistence.md) — *contradiction with code* (reindex semantics, restore point, a route name)
- [ ] [140_error_handling_strategy.md](../../Architecture/140_error_handling_strategy.md) — *contradiction with code* (where the checks live, new refusals)
- [ ] [160_operational_readiness_monitoring_and_reliability.md](../../Architecture/160_operational_readiness_monitoring_and_reliability.md) — *contradiction with code* (tool name, progress source, recompute)
- [ ] [210_performance_and_scalability.md](../../Architecture/210_performance_and_scalability.md) — *contradiction with code* (recompute claim)
- [ ] [220_accessibility_and_internationalization.md](../../Architecture/220_accessibility_and_internationalization.md) — *contradiction with code* (progress claim)
- [ ] [520_api_design_and_contracts.md](../../Architecture/520_api_design_and_contracts.md) — *contradiction with code* (tools and count)
- [ ] [530_technical_debt_refactoring_roadmap.md](../../Architecture/530_technical_debt_refactoring_roadmap.md) — *contradiction with code* (the missing MCP reindex mirror is closed)
- [ ] [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) — *contradiction with code* (route, tool and CLI rows)
- [ ] [30_configuration.md](../../UserManual/30_configuration.md) — *no change needed* (no new setting)

**Consulted (read-only)**

- [40_running_the_server.md](../../UserManual/40_running_the_server.md) — CLI commands proxy the server
- [04_rest_client_typescript.md](../../DeveloperGuide/04_rest_client_typescript.md) — reindex call example

---

## Open questions

None.

**Resolved in this revision**

- **Writes during a model change** (brief, was Q1): refused with `store_busy`, as the brief recommends; nothing is lost. Ingest and document delete newly refuse (BREAKING).
- **Safe swap after a crash** (brief): vectors replaced in one commit on the live table behind a tagged restore point; a switch whose model was never written is put back, live or at startup (C3).
- **Cancel during the final swap** (brief): the switch is the point of no return; the job ends done on the new model (S28).
- **Missing folder during a model change** (found while planning): the job fails, as the brief's edge case says, although the rebuild itself reads no file; a folder no longer in the config does not stop the rebuild (S11, S13).
- **Count unit** (brief: "files or documents"): files for a re-read, documents for a model change; the metadata reindex keeps its chunk counts.
- **A second preview** (found while planning): "the same operation" means a job that writes; previews stay as REST handles them today.
- **Tool names** (found while planning): `reindex_collection` and `reindex_metadata`.

---

## References

- **Brief:** [16_reindex-brief.md](./16_reindex-brief.md)
- **Tasks:** [16_reindex-tasks.md](./16_reindex-tasks.md)
