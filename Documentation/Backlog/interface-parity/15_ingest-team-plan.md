---
id: 15-INGEST
feature: Ingest on REST, MCP and CLI
brief: 15_ingest-brief.md
purpose: Agents, CLI operators and REST clients load server files or prepared text into a collection by one set of rules, with the same choices, and see every item that was not added.
audience: Maintainers of archon-search and the coding agents that build roadmap slice S16 without memory of this discussion.
status: planned
roles: [frontend, backend, tester]
architecture: clean
---

# 15-INGEST · Ingest on REST, MCP and CLI — Team Plan

**Story Points:** 40 — estimated 2027-01-01 with /estimate

**How to read this file**

- **Architecture approach:** Clean Architecture (default; no override skill was requested). **Layers:** Presentation · Use Cases · Interface Adapters · Entities · Frameworks & Drivers. In this repo (ADR 20): Use Cases are [services](../../../archon_search/services) plus the core modules such as [pipeline.py](../../../archon_search/pipeline.py); Interface Adapters are [server](../../../archon_search/server); Presentation is [cli](../../../archon_search/cli); Entities are [_types.py](../../../archon_search/_types.py) and [types.py](../../../archon_search/types.py); Frameworks & Drivers are [store.py](../../../archon_search/store.py), the [job store](../../../archon_search/jobs/store.py) and the composition root [app.py](../../../archon_search/server/app.py).
- **Deployment:** client+server. The CLI is an HTTP client of REST (**Frontend**); REST and MCP are adapters in one server process (**Backend**).
- **Contracts** are TypeSpec `.tsp` files in [tsp_contract](../../../tsp_contract); the REST seam also has an emitted OpenAPI file.
- **Role tags** (`#frontend-role`, `#backend-role`, `#tester-role`) mark each role-owned section. IDs (`S#`, `C#`) are the traceability thread; "roadmap S16" is this slice in the [roadmap](./roadmap.md), while `S#` in this file means a scenario.
- **Tasks** are not in this file — task breakdown is a separate downstream step.
- **Rule:** change a contract only by team agreement.

---

## Background

Every ingest rule lives in an adapter today. `POST /ingest` checks and dispatches inside [routes_jobs.py](../../../archon_search/server/routes_jobs.py); the MCP tools in [mcp.py](../../../archon_search/server/mcp.py) call the pipeline directly, with no parallel-ingest limit, their own refusal texts, a default collection and `ingested_by` `"http"`. Prepared text can be sent over REST only, the folder pattern exists on MCP only, and a job lists a skipped item only when it has an error code, without its path or reason. There is no ingest service in [services](../../../archon_search/services).

---

## Goal

REST, MCP and the CLI load content by the same rules and offer the same choices. Every loaded record says which interface loaded it, and every file or document that was not added is shown with the reason.

---

## Scope

### In Scope

- One ingest implementation in the service layer, used by REST, MCP and the CLI (through REST).
- One write of a document at a time in the pipeline, so overlapping loads of one `source_path` cannot duplicate it.
- New MCP tool `ingest_documents`; `ingest_file` and `ingest_directory` stay.
- CLI `ingest`: `--documents`, `--glob-pattern`, `--ttl`, `--scope`, and a `--wait` that tells a partial load from a full one.
- `glob_pattern` on REST.
- MCP ingest obeys `[ingest].max_concurrent_tasks`, requires a collection name and records `ingested_by` `"mcp"`, as does `add_collection`.
- Job results list every item not added, with its path and reason.
- [BREAKING.md](../../../BREAKING.md), user documentation, the parity registry with both pending S16 waivers removed, and the roadmap line.

### Out of Scope

- Uploading raw files (PDF, DOCX) from the caller's machine.
- MCP ingest answering with a job ticket (roadmap D1).
- Rewriting old records that say `"http"`.
- Moving `add_collection` or `reindex` rules beyond what the shared ingest code needs (roadmap S17 covers reindex).
- Automatic retry of a prepared-text ingest.

---

## Acceptance criteria

- The same request is accepted or refused the same way on REST, MCP and CLI, with the same text; each interface keeps its own error code style and transport wording (`Retry-After`). For the collection, expiry and tag checks "same text" means the message without the `Value error,` prefix of REST's `422` list; where REST lists several, MCP answers the first. Two exceptions: a missing path (REST accepts it and the job fails, S21), and a path of the wrong kind for `ingest_file` or `ingest_directory` (only those tools name a kind).
- A refusal happens before anything changes.
- REST and CLI answer a job ticket; MCP waits and answers one result per file or document.
- Every file or document that was selected and not added appears with its path and the reason: in the results of a successful MCP call, in the result of a DONE job, and in the CLI output of `--wait`. A blank file found inside a folder has nothing to add and does not count.
- With `--wait`, a finished job that did not add everything exits 3.
- Prepared text can be loaded over REST, MCP and CLI; a folder pattern, an expiry and access tags can be given on all three.
- MCP refuses a call without a collection name and answers `ingest_busy` at the parallel-ingest limit.
- New records from MCP ingest and `add_collection` say `"mcp"`.
- A retried folder ingest uses the pattern of the original request; jobs saved by an older server stay retryable.
- Loads of one `source_path` that run at the same time leave one copy of the document.

---

## What does NOT change

- The `POST /ingest` answer shape, the job record's fields (only its result list is extended), and the status codes and texts of its existing refusals (unsafe path, file too large, TTL and scopes, busy).
- Which files a folder ingest selects: hidden files and folders, binary files, `.acl` files, symlinks, pruned folders and credential files are left out as today.
- The path safety rules, the request size limit (`[server].max_request_body_mb`, which already covers the `/mcp` mount), `[ingest].max_file_mb` and `[ingest].max_discovered_files`.
- The two concurrency models: REST takes the collection lock and runs a job; MCP registers as a collection writer, so a delete answers `store_busy` while it runs.
- A `source_path` loaded again replaces that document; the later of two equal `source_path` values in one list wins.
- `sync`, the folder watcher, reindex, import and `eval`, which call the pipeline directly.
- `add_collection` and `POST /collections/` rules, except that MCP records `"mcp"` and their job result uses the new item list.
- Maintenance retries run outside the parallel-ingest limit, as today.
- The chunk table schema and the job store format: no migration.

---

## Known limitations / accepted trade-offs

- Files a folder ingest never selects (see above) are not reported as "not added"; credential files are still counted in the server log.
- A pattern that matches nothing, or an empty folder, succeeds with nothing added.
- An item with no text to index is listed as not added, and what its `source_path` held before stays.
- A folder file emptied since it was last loaded keeps its old chunks, and nothing reports it.
- A missing path over REST still leaves a failed job and an empty collection row, as today.
- The job's item list is not capped: a folder of `max_discovered_files` (100000) files can put that many entries into the jobs file, which is rewritten on every job update and served by `GET /jobs`. Today the list is uncapped too, one short entry per coded failure; entries now also carry path and reason (the reason never repeats the path).
- Prepared text whose `source_path` is that of an indexed file replaces the file's content, without its `.acl` rule. REST allows this today; agents can now do it too.
- An MCP ingest holds one of the parallel-ingest slots (4 by default) for the whole call, so long MCP folder loads can make REST and `add_collection` answer `ingest_busy`. With `parse_timeout_seconds` at its default `0`, a wedged parse holds its slot until restart; the user documentation recommends setting it.
- A started MCP ingest cannot be cancelled: it creates no job, and a disconnect, session end or `notifications/cancelled` no longer stops it.
- `ingest_documents` reports no progress; `ingest_directory` keeps reporting it.
- The CLI still resolves `--path` on the caller's machine before sending it (a symlinked file is sent as the link).
- A stored collection whose name has `__` or a trailing `_` keeps loading; only new ones are refused.
- The per-document write lock covers ingests only: a document delete or an archive import that overlaps a load of the same document behaves as today.
- A newer CLI talking to an older server: the server ignores `glob_pattern` and loads the whole folder.
- After a downgrade, `"mcp"` records read as `"cli"` (reads and archive import), and a saved job with a folder pattern is never retried. Both go into [BREAKING.md](../../../BREAKING.md).
- `collection add --wait` does not list skipped files; `jobs show` does.
- A job that failed or was cancelled part way lists no items; documents already written stay.

---

## Approach & architecture

A new use case class, `IngestService`, becomes the only home of the ingest rules and of the step that calls the pipeline. It has two entry points (roadmap D1): `submit` answers a job for REST, `ingest` waits for MCP; both check the same things in the same order, and the job task runs the same execution step. The collection lock rule and the ingest job task move with it, below `server/`. What needs the server process (slots, task tracking) is reached through the existing `CollectionRuntime` port, widened from "first ingest of an added folder" to any ingest job.

### Architecture

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  CLI["CLI ingest *(mod)*"]
  REST["REST POST /ingest *(mod)*"]
  MCPT["MCP ingest_file and ingest_directory *(mod)*"]
  MCPD["MCP ingest_documents *(new)*"]
  MCPA["MCP add_collection *(mod)*"]
  SVC["IngestService *(new)*"]
  ERR["ServiceErrorKind *(mod)*"]
  PATH["path safety *(mod)*"]
  RT["CollectionRuntime and its server side *(mod)*"]
  TASK["services ingest job task *(new)*"]
  STAT["job status and warm-up helpers *(new)*"]
  RETRY["routes_jobs retry dispatcher *(mod)*"]
  PIPE["SearchPipeline *(mod)*"]
  ENT["IngestResult, IngestedBy, IngestOptions *(mod)*"]
  JOBS["JobStore *(mod)*"]
  LOCK["collection lock rule *(new)*"]
  MAINT["maintenance retry selection *(mod)*"]
  FAC["services container *(mod)*"]
  APP["server app composition *(mod)*"]

  CLI --> REST
  REST --> SVC
  MCPT --> SVC
  MCPD --> SVC
  REST --> FAC
  MCPT --> FAC
  MCPD --> FAC
  FAC --> SVC
  SVC --> ERR
  SVC --> PATH
  SVC --> RT
  SVC --> PIPE
  SVC --> LOCK
  REST --> LOCK
  MAINT --> JOBS
  SVC --> JOBS
  TASK --> SVC
  TASK --> JOBS
  TASK --> STAT
  RETRY --> RT
  RT --> TASK
  PIPE --> ENT
  JOBS --> ENT
  MCPA --> ENT
  APP --> RT
  APP --> MCPT

  class CLI modNode;
  class REST modNode;
  class MCPT modNode;
  class MCPD newNode;
  class MCPA modNode;
  class SVC newNode;
  class ERR modNode;
  class PATH modNode;
  class RT modNode;
  class TASK newNode;
  class STAT newNode;
  class RETRY modNode;
  class PIPE modNode;
  class ENT modNode;
  class JOBS modNode;
  class LOCK newNode;
  class MAINT modNode;
  class FAC modNode;
  class APP modNode;
```

_Scope limited to changed nodes only: 1-hop expansion exceeded the node limit._

| Component | Change | Why |
|-----------|--------|-----|
| `IngestService` | new | The one implementation of ingest rules and execution |
| MCP `ingest_documents` | new | Prepared text for agents |
| MCP `ingest_file`, `ingest_directory` | modified | Thin adapters: required collection, slot, REST refusals, `"mcp"` |
| MCP `add_collection` | modified | Records `"mcp"` |
| REST `POST /ingest` | modified | Thin adapter; `glob_pattern` |
| CLI `ingest` | modified | New options, partial-load exit, shared helpers |
| `CollectionRuntime`, `ServerCollectionRuntime` | modified | Runs any ingest job, not only an added folder's |
| Ingest job task (`services/ingest_job.py`) | new, moved from the route module | One function for both wrappers; executes through the service; writes the item list |
| Job status helpers and model warm-up (`services/job_status.py`, `services/job_warmup.py`) | new, moved from `server/` | The moved task needs them; the other job tasks import them from there |
| Retry dispatcher (`routes_jobs.py`) | modified | Replays the pattern; runs through the port |
| `SearchPipeline` | modified | Every result names its source and, on error, its reason without the path; one write of a document at a time |
| Collection lock rule (`services/collection_lock.py`) | new | One bounded lock wait, ownership check optional: wrapped by `server/_ingest_lock.py`, used by `IngestService` and `CollectionRegistryService` |
| Maintenance retry selection | modified | The retry key includes the pattern |
| `IngestResult`, `IngestedBy`, `IngestOptions` | modified | `source_path`, `"mcp"`, `glob_pattern` |
| `JobStore` | modified | Loads `glob_pattern`, omits it when empty |
| Path safety | modified | Glob refusal text shared by all interfaces |
| `ServiceErrorKind` | modified | Ingest refusals shared by REST and MCP |
| Services container, app composition | modified | Builds the service; drops the MCP default collection |

**Layer map (and role mapping)**

| Layer | Role | Components |
|-------|------|-----------|
| Presentation | **Frontend** (CLI) | `ingest` command, `cli/_helpers.py` |
| Use Cases | Backend | `IngestService`, ingest job task, job status and warm-up helpers, collection lock rule, `CollectionRuntime`, services container, `ServiceErrorKind`, `SearchPipeline`, path safety |
| Interface Adapters | Backend | REST route and lock wrapper, MCP tools, retry dispatcher, `ServerCollectionRuntime`, response schemas |
| Entities | Backend | `IngestResult`, `IngestedBy`, `IngestOptions`, constants |
| Frameworks & Drivers | Backend | `JobStore`, maintenance retry selection, app composition |

**What changes**

- The checks and `_dispatch_ingest` move out of the route module into `IngestService`; the inline size check in the route and the TTL, scope and path-message copies in the MCP ingest tools are deleted.
- The ingest task (claim, execute, final status) moves out of the route module and calls the service's execution step; REST, `add_collection` and the maintenance retry use it.
- The pipeline sets `source_path` on every result, gives the two failures that have no text today (collection busy while writing) a fixed reason, and drops the path from the parse and file-size reasons.
- The pipeline holds a lock per collection and document from the delete of the old chunks to the last write of the new ones.
- The job result lists every item whose status is not `ok`, not only those with a code; the service gives an item that produced no chunks the status `error`, a blank folder file excepted (it reads a zero-chunk folder file to tell).
- `default_collection` leaves the MCP app and `first_listed_collection_name`, its only source, is deleted.

**Key decisions**

From the brief: prepared text on MCP and CLI with no waiver; folder pattern everywhere; MCP requires a collection name and stays waiting; REST behaviour is the reference.

Made in this plan:

- **Check order**, REST's extended: collection, expiry and tag checks, request shape and name, path safety, pattern safety, path kind, size, slot, then lock (REST) or writer registration (MCP). REST's field validators run first, so the service follows them.
- **The ingest task moves to `services/`**, as ADR 20's S15 amendment assigns to this slice, with the status helpers and warm-up it needs. The reindex task stays in the route module (roadmap S17), and so does task tracking, a process concern.
- **One port, widened.** The service reaches slots and the job task through `CollectionRuntime`, not through a second port.
- **MCP refuses a wrong kind of path** (`ingest_file` takes a file, `ingest_directory` a folder). Today a folder tool on a file answers an empty list; dispatching by kind, as REST does, would change a tool's answer shape.
- **MCP oversized single file is an error** (`file_too_large`), as REST refuses it, no longer an error result.
- **Missing path:** REST accepts it, then the job fails and leaves an empty collection row. MCP refuses it with the same text (`path_not_found`) and creates nothing, because the brief wants a refusal before anything changes.
- **Refusal texts:** MCP answers REST's path, TTL and scope texts and keeps its codes (`path_unsafe`, `invalid_parameter`). Pattern refusals read `glob_pattern is unsafe: <reason>`, in the style of the path text.
- **Invalid collection name is refused** on all three; `POST /ingest` answers `500` for it today. A new name with `__` or a trailing `_` is refused too (the repo's naming invariant, which graph table names rely on); stored ones keep loading.
- **New request rules answer `422` with a string detail**, not a model validator: FastAPI's validator answer echoes the whole body, document text included.
- **CLI exit code 3** for "done, but not everything added": 2 is already click's usage error and FAILED in `export --wait` and `import --wait`; a failed job stays `1`.
- **Nothing with content is silently empty:** an item that produced no chunks counts as not added. A blank file found inside a folder does not: it has no content to skip, and counting it would make almost every code folder (empty `__init__.py`) exit 3. Blank prepared text and a directly named blank file are what the caller asked to load, so they stay listed.
- **`**/*` counts as no pattern**, from the moment the command is built: it selects the same files, so one retry chain covers both, and the MCP folder tool's default never turns a wrong kind of path into a pattern refusal.
- **The item list is complete, never capped** (the brief: every item not added); it is kept smaller by not repeating the path in `error`.
- **Cancellation:** MCP ingest is shielded on every protocol era. On the session protocol too, the library cancels the tool when the client ends the session or it idles out, so shielding only sessionless requests would not keep the brief's promise.
- **Stored options:** `glob_pattern` is left out of the row when there is none, so older servers keep reading those rows.
- **One write per document** (owner): the pipeline deletes and then adds under separate locks, so overlapping loads duplicated chunks. The lock is in the pipeline, which covers every ingest caller; uncancellable MCP ingests and agent retries make overlaps likelier.

### Actors & Use Cases

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  AG["Agent over MCP"]
  OP["CLI operator"]
  API["REST client"]
  UC1(["Ingest a server file or folder *(mod)*"])
  UC2(["Ingest prepared text over MCP and CLI *(new)*"])
  UC3(["Narrow a folder by pattern on REST and CLI *(new)*"])
  UC4(["Set expiry and access tags from the CLI *(new)*"])
  UC5(["See what was not added *(mod)*"])
  UC6(["Follow an ingest job"])

  AG --> UC1
  AG --> UC2
  AG --> UC5
  OP --> UC1
  OP --> UC2
  OP --> UC3
  OP --> UC4
  OP --> UC5
  OP --> UC6
  API --> UC1
  API --> UC3
  API --> UC5
  API --> UC6

  class UC1 modNode;
  class UC2 newNode;
  class UC3 newNode;
  class UC4 newNode;
  class UC5 modNode;
```

### Flows

#### User Flow

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;

  A["Name the collection *(mod)*"]
  B{"Server path or prepared text? *(mod)*"}
  C["File or folder, optional pattern *(mod)*"]
  D["Documents with source_path *(new)*"]
  E["Optional expiry and access tags *(mod)*"]
  F{"Request accepted? *(mod)*"}
  G["Refused with the reason, nothing changed"]
  H["REST and CLI: follow the job. MCP: wait"]
  I["See every item not added and why *(new)*"]

  A --> B
  B -- path --> C
  B -- text --> D
  C --> E
  D --> E
  E --> F
  F -- no --> G
  F -- yes --> H
  H --> I

  class A modNode;
  class B modNode;
  class C modNode;
  class D newNode;
  class E modNode;
  class F modNode;
  class I newNode;
```

#### Data Flow

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;

  CLI["CLI ingest *(mod)*"]
  REST["POST /ingest *(mod)*"]
  MCP["MCP ingest tools *(mod)*"]
  SVC["IngestService *(new)*"]
  TASK["ingest job task *(mod)*"]
  PIPE["SearchPipeline *(mod)*"]
  CH["chunk tables"]
  JF["jobs file *(mod)*"]

  CLI -- "path or documents, pattern, expiry, tags" --> REST
  REST -- "command" --> SVC
  MCP -- "command, ingested_by mcp" --> SVC
  SVC -- "job and stored options with pattern" --> JF
  SVC -- "checked ingest" --> TASK
  TASK -- "run" --> SVC
  SVC -- "files or documents" --> PIPE
  PIPE -- "chunks with ingested_by" --> CH
  TASK -- "items not added" --> JF
  JF -. "retry replays stored options" .-> TASK

  class CLI modNode;
  class REST modNode;
  class MCP modNode;
  class SVC newNode;
  class TASK modNode;
  class PIPE modNode;
  class JF modNode;
```

#### Sequence

The waiting MCP call, where slot and writer ownership matter:

```mermaid
sequenceDiagram
  participant A as Agent
  participant T as MCP tool
  participant S as IngestService
  participant R as CollectionRuntime
  participant St as SearchStore
  participant P as SearchPipeline

  A->>T: ingest call with a collection
  Note over T,S: the call runs in a task that cancellation does not stop
  T->>S: ingest(command, caller)
  S->>S: check request, paths, size
  S->>R: reserve ingest slot
  S->>St: register collection writer
  S->>P: run with the collection's embedder
  P-->>S: one result per file or document
  S->>St: writer registration ends
  S->>R: release slot
  S-->>T: results or a refusal
  T-->>A: results or a coded error
```

### Prior decisions

| Decision | Rationale | Constraint |
|----------|-----------|------------|
| [ADR 20](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md): one service per feature, thin adapters, transport-free services | Per-interface implementations drifted | Ingest rules live in a service that imports nothing from `server/`; server effects through a port; progress is a plain callback; every new error kind gets a row in each REST error table; dated amendment |
| [ADR 09](../../ADRs/09_mcp_http_mount_and_namespace_propagation.md): MCP mounted in the REST app | Per-request auth and namespaces | `ingest_documents` resolves the identity per call; one slot counter for both interfaces |
| [ADR 17](../../ADRs/17_mcp_namespace_via_public_get_http_request.md): MCP identity from the HTTP request | A context fault must not serve the default namespace | The new tool fails closed |
| [ADR 19](../../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md): every document change is finalized in the pipeline | Descriptions stay current | The service calls the pipeline's ingest methods, which finalize; it never awaits generation |
| [ADR 06](../../ADRs/06_durable_state_writes_via_fsync.md): state files written atomically | A crash must not truncate state | `glob_pattern` uses the existing job store write |
| [ADR 08](../../ADRs/08_per_collection_embedder_lru_cache.md) and [ADR 11](../../ADRs/11_embedder_cache_bounded_waiter_timeout.md): embedders from one cache with a bounded wait | Bounded memory, no hang | The service resolves the embedder from the cache; not ready is a retryable refusal |

### Contradictions

| Kind | What | Owner |
|------|------|-------|
| brief vs. reality | The brief says a disconnected MCP ingest runs to the end "as today"; a sessionless request is cancelled on disconnect and the ingest tools are not shielded | open question — answered by this plan (shield every MCP ingest) |
| brief vs. brief | A missing path must be answered "as REST does", and a refusal must change nothing; REST creates a failed job and an empty collection row | open question — answered by this plan (same text, nothing created) |
| code vs. docs | [CLAUDE.md](../../../CLAUDE.md) bans `__` and a trailing `_` in collection names; [store.py](../../../archon_search/store.py) allows both | answered by this plan (ingest refuses new ones) |
| brief vs. reality | The brief says a stored row with a missing key loses its options; a missing key with a default loads, only an unknown key drops them | open question — answered by this plan (defaulted field) |
| code vs. docs | [50_ingestion_and_collections.md](../../UserManual/50_ingestion_and_collections.md) and [160_troubleshooting.md](../../UserManual/160_troubleshooting.md) show a positional `ingest <path>`; the CLI takes `--path` | doc needs updating |
| code vs. docs | [160_troubleshooting.md](../../UserManual/160_troubleshooting.md) says the CLI prints sidecar warnings; it prints none | doc needs updating |
| code vs. docs | [03_rest_client_python.md](../../DeveloperGuide/03_rest_client_python.md) sends `source_path: "memory://note-1"` (refused), expects a custom `X-Ingested-By` to be recorded (becomes `http`) and calls the target an already registered collection (not required) | doc needs updating |
| code vs. docs | [04_rest_client_typescript.md](../../DeveloperGuide/04_rest_client_typescript.md) gives the missing-header default as `archon-search-cli`; it is `http` | doc needs updating |

---

## Contracts / seams

Logical, not code. TypeSpec 1.17.0: internal, MCP and CLI seams are core-construct files (compiled with `--no-emit`); the REST seam is a TypeSpec HTTP service with an emitted OpenAPI file.

**C1 — Ingest use case**  *(Interface Adapters ↔ Use Cases)* — [15_ingest-c1-ingest-service.tsp](../../../tsp_contract/15_ingest-c1-ingest-service.tsp)
`submit`, `ingest` and the shared execution step: the command, the per-item result, the callbacks, every refusal in check order with its code and text.

**C2 — Ingest job and server port**  *(Use Cases ↔ Interface Adapters and Frameworks & Drivers)* — [15_ingest-c2-ingest-job-runtime.tsp](../../../tsp_contract/15_ingest-c2-ingest-job-runtime.tsp)
The widened `CollectionRuntime`, the ingest job task, the job result's item list, the stored retry options with their compatibility rule and the retry key.

**C3 — REST `POST /ingest`**  *(client ↔ server)* — [15_ingest-c3-rest-ingest.tsp](../../../tsp_contract/15_ingest-c3-rest-ingest.tsp), [openapi.yaml](../../../tsp_contract/15_ingest-c3-rest-ingest.openapi.yaml)
Request with `glob_pattern`, ticket, refusals and the job result shape; what C5 consumes and C4 matches in behaviour.

**C4 — MCP ingest tools**  *(client ↔ server over MCP)* — [15_ingest-c4-mcp-ingest-tools.tsp](../../../tsp_contract/15_ingest-c4-mcp-ingest-tools.tsp)
Arguments, per-item results, error codes, the cancellation rule.

**C5 — CLI `ingest`**  *(Presentation ↔ REST)* — [15_ingest-c5-cli-ingest.tsp](../../../tsp_contract/15_ingest-c5-cli-ingest.tsp)
Options, what is checked on the client, output and exit codes.

---

## Data

```mermaid
erDiagram
  ingest_job["IngestJob"] {
    string job_id
    string status
    string collection
    string namespace
    dict result
    string error
  }
  ingest_options["IngestOptions (mod)"] {
    string submitted_path
    string ingested_by
    int chunk_ttl_seconds
    list chunk_scopes
    string glob_pattern
  }
  file_result["job result item (mod)"] {
    string doc_id
    string source_path
    string status
    string code
    string error
  }
  chunk["chunk row"] {
    string doc_id
    string source_path
    string ingested_by
    string expires_at
    list scopes
  }
  ingest_job ||--o| ingest_options : "replayed by retry"
  ingest_job ||--o{ file_result : "lists not added"
  ingest_job ||--o{ chunk : "writes"
```

**Migration notes**

- None. `ingested_by` is a free text column and `"mcp"` fits; old `"http"` rows stay.
- The jobs file gains an optional key; rows written before this release load unchanged.

**Entity model changes**

- `IngestedBy` and `INGESTED_BY_VALUES` gain `"mcp"` together. The REST header parser then keeps `X-Ingested-By: mcp`, as it keeps `watcher` and `reindex`; the value is a label and nothing filters on it.
- `IngestOptions` gains a defaulted `glob_pattern`.
- `IngestResult` gains `source_path`.

---

## Scenarios #tester-role

Behavioural only. "Refused" always means: the stated reason, and no file read into the index, no job, no collection change and no slot held. "Same text" is meant as in the acceptance criteria.

| id | Scenario (Given / When / Then) |
|----|--------------------------------|
| **S1** | **Given** a collection name and a list of documents · **When** an agent calls `ingest_documents` · **Then** it waits and gets one result per document, in list order, each with its `source_path`; the records say `mcp` |
| **S2** | **Given** a JSON file of documents on the caller's machine · **When** the operator runs `ingest --documents` with `--collection` · **Then** a job ticket comes back, the documents are stored as a REST `documents` request stores them, and the records say `cli` |
| **S3** | **Given** a server file or folder · **When** it is ingested over REST, CLI or MCP · **Then** the same files end up in the named collection; REST and CLI answer a ticket, MCP waits with one result per file |
| **S4** | **Given** a document already loaded · **When** the same `source_path` is loaded again on any interface · **Then** the document is replaced, not duplicated |
| **S5** | **Given** two items with the same `source_path` in one list · **When** it is ingested · **Then** the later one is stored |
| **S6** | **Given** a folder with several file types · **When** a pattern such as `*.md` is given on REST, CLI or MCP · **Then** only matching files are loaded |
| **S7** | **Given** an empty folder or a pattern that matches nothing · **When** it is ingested · **Then** it succeeds with nothing added |
| **S8** | **Given** a path that is a single file · **When** a pattern is given with it on REST or CLI · **Then** refused before a job is created |
| **S9** | **Given** prepared text · **When** a pattern is given with it · **Then** refused |
| **S10** | **Given** a pattern that is empty, absolute, contains `..` or is too recursive · **When** it is sent on any interface · **Then** refused with the same text |
| **S11** | **Given** an expiry and access tags · **When** they are given on CLI or MCP, for files and for prepared text · **Then** the records carry them, as over REST |
| **S12** | **Given** an expiry or tag list outside the limits · **When** it is sent on REST, MCP or CLI · **Then** refused with the same text; the CLI exits 1 |
| **S13** | **Given** a REST request with both `path` and `documents`, neither, or an empty list, an MCP call with an empty list, or a CLI run with a `[]` documents file or with neither `--path` nor `--documents` · **When** it is sent · **Then** refused with the same text |
| **S14** | **Given** `--documents` with `--path`, or without `--collection` · **When** the command runs · **Then** a usage error, and no request is sent |
| **S15** | **Given** a documents file that is missing, unreadable, not JSON or not a list of objects · **When** the command runs · **Then** one error line and exit 1, and no request is sent |
| **S16** | **Given** a list with an empty or blank document, a folder with a non-blank file that yields no text, or a directly named blank file · **When** it is ingested · **Then** any other items are loaded and that one is listed as not added with its reason |
| **S17** | **Given** a document whose `source_path` is relative or contains `..` · **When** the list is sent on any interface · **Then** the whole request is refused with the same text |
| **S18** | **Given** an MCP call without a collection name · **When** it is made · **Then** refused, and nothing is written to any default collection |
| **S19** | **Given** an empty or invalid collection name, or a not yet stored one with `__` or a trailing `_` · **When** it is sent on any interface · **Then** refused with the same text, not a server error; a stored name with either still loads |
| **S20** | **Given** a path that is denied, outside the allowed roots or a file symlink · **When** it is sent on any interface, with an admin or non-admin key · **Then** refused with the same text, by the same rule |
| **S21** | **Given** a path that does not exist, with or without a pattern · **When** it is ingested · **Then** the REST job fails and the collection appears with no documents, as today; MCP refuses with the same text and creates nothing |
| **S22** | **Given** a folder · **When** it is passed to `ingest_file`, or a file to `ingest_directory` · **Then** refused |
| **S23** | **Given** a single file or one document over `max_file_mb` · **When** it is sent on any interface · **Then** the whole request is refused with the same message |
| **S24** | **Given** a folder with one file over `max_file_mb` · **When** it is ingested · **Then** the others are loaded and the large one is listed with its path and reason |
| **S25** | **Given** a file that cannot be parsed, or whose write meets a busy collection · **When** the ingest runs · **Then** it is listed with its path and reason on MCP and in the job result, and the job is not a silent success |
| **S26** | **Given** a CLI `--wait` on a job that did not add everything · **When** it ends · **Then** every missing item and its reason is printed and the exit code is 3 |
| **S27** | **Given** a CLI `--wait` on a job that added everything, one that failed or was cancelled, or a wait stopped with Ctrl-C · **When** it ends · **Then** exit 0 with the completion line, exit 1 with the job's error, or for Ctrl-C exit 0 without the completion line |
| **S28** | **Given** a folder over `max_discovered_files` · **When** it is ingested · **Then** nothing is loaded and the REST job or MCP error says why |
| **S29** | **Given** a request larger than `max_request_body_mb` · **When** it is sent over REST or MCP · **Then** it is refused before it is read |
| **S30** | **Given** the parallel-ingest limit is reached · **When** an MCP ingest is called · **Then** it answers `ingest_busy` and nothing changes |
| **S31** | **Given** a running MCP ingest holding the last slot · **When** REST ingest or `add_collection` is called · **Then** it answers `ingest_busy` |
| **S32** | **Given** a client-started ingest that succeeds, fails, is refused after reserving a slot, or finds the embedder not ready · **When** it ends · **Then** the slot is free again; MCP names a retryable error for the embedder |
| **S33** | **Given** a running MCP ingest, session or sessionless protocol · **When** the client disconnects or ends its session, folder progress included · **Then** the ingest completes, then frees its slot |
| **S34** | **Given** a running MCP ingest on the session protocol · **When** the client cancels the call explicitly · **Then** the ingest still completes, then frees its slot |
| **S35** | **Given** a running MCP ingest of any of the three kinds · **When** the collection is deleted · **Then** the delete answers `store_busy` |
| **S36** | **Given** a collection another namespace owns · **When** it is ingested into · **Then** MCP answers `collection_unavailable` and the REST job fails, as today; nothing of the owner's changes |
| **S37** | **Given** an MCP folder ingest · **When** it runs · **Then** progress is still reported per file; a progress send that fails or stalls ends progress, not the ingest |
| **S38** | **Given** `add_collection` over MCP · **When** its first ingest ends · **Then** the records say `mcp`; REST and CLI adds record what they did before |
| **S39** | **Given** a REST caller sending `X-Ingested-By: mcp`, no header, or an unknown value · **When** it ingests · **Then** `mcp` is kept, the others record `http` |
| **S40** | **Given** a failed folder ingest that used a pattern · **When** maintenance retries it · **Then** the retry uses the same pattern |
| **S41** | **Given** a jobs file written by the previous release · **When** the new server retries its jobs · **Then** they run with their stored options; a new job without a pattern stores no pattern key |
| **S42** | **Given** a failed prepared-text ingest · **When** maintenance runs · **Then** it is not retried, as today |
| **S43** | **Given** a valid request of today's REST clients · **When** sent to the new server · **Then** the ticket, status codes and texts are unchanged |
| **S44** | **Given** a server that cannot read the caller's files (container without a mount) · **When** an operator or agent sends prepared text from CLI or MCP · **Then** it is loaded and searchable |
| **S45** | **Given** a failed `*.pdf` ingest of a folder and a later successful `*.md` ingest of it · **When** maintenance runs · **Then** the `*.pdf` one is still retried; a later success without a pattern settles it |
| **S46** | **Given** an ingest job from REST, `add_collection` or a retry · **When** it is cancelled before or during its run, or fails · **Then** its status, error text and lock release are as today |
| **S47** | **Given** a folder with an empty or whitespace-only file · **When** it is ingested · **Then** that file is not listed as not added and `--wait` does not exit 3; MCP answers it `ok` with 0 chunks |
| **S48** | **Given** one `source_path` · **When** two loads of it run at the same time, on any interface · **Then** one copy of the document is stored |

---

## Frontend — Presentation (CLI) #frontend-role

**Scope:** `archon-search ingest` in [ingest.py](../../../archon_search/cli/ingest.py): the new options, reading the documents file, reporting items not added, and moving its error handling to the shared helpers of [_helpers.py](../../../archon_search/cli/_helpers.py), as `collection add` does. Writes unit and integration tests for its tasks. Contract C5.
**Owns layer:** Presentation.

**Done when**

- [ ] `--documents` sends the file's documents and stores them as REST does — S2, S4, S44
- [ ] `--glob-pattern`, `--ttl` and `--scope` reach the server — S6, S11
- [ ] Option conflicts and a bad documents file stop before any request; an empty or missing input answers REST's text — S13, S14, S15
- [ ] A server refusal prints the server's own text — S8, S9, S10, S12, S20, S23
- [ ] `--wait` tells full, partial (exit 3) and failed apart — S26, S27

---

## Backend — Entities · Use Cases · Adapters · Frameworks (Python) #backend-role

**Scope:** `IngestService` with its command, results and refusals; the widened `CollectionRuntime`; the move of the ingest task, status helpers and warm-up into `services/`; thin REST and MCP adapters and the new tool; the pipeline's per-item path and reason; `"mcp"`; the stored pattern and retry key; the collection lock rule; removal of the MCP default collection; parity registry, field-parity tables and adapter-thinness scan. Writes unit and integration tests for its tasks. Contracts C1–C4.
**Owns layers:** Entities, Use Cases, Interface Adapters, Frameworks & Drivers.

**Known blast radius**

- `IngestRequest` and the ingest task have four users: the route, `add_collection`'s first ingest in [app.py](../../../archon_search/server/app.py), the retry dispatcher and the tests' `ingest_pipeline` hook, which reads the request's fields and now gets the resolved ingest.
- The job status helpers are also imported by [routes_collections.py](../../../archon_search/server/routes_collections.py), [routes_graph.py](../../../archon_search/server/routes_graph.py), [routes_sync.py](../../../archon_search/server/routes_sync.py) and [_collection_job.py](../../../archon_search/server/_collection_job.py), and the warm-up by [routes_export.py](../../../archon_search/server/routes_export.py).
- [test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py): `JOB_SUPERSEDED_DETAIL` moves to `services/job_status.py` with the status helpers, so the allowlist entries of `_collection_job.py`, `routes_graph.py` and `routes_sync.py` go stale and are deleted; `routes_collections.py` keeps its entry (reindex task).
- Tests that name the moved functions: [test_routes_jobs.py](../../../tests/test_routes_jobs.py), [test_routes_collections.py](../../../tests/test_routes_collections.py), [test_no_internal_error_leak_jobs.py](../../../tests/test_no_internal_error_leak_jobs.py), [test_no_wire_str_exc.py](../../../tests/test_no_wire_str_exc.py), [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py), [test_ingest_too_many_files.py](../../../tests/server/test_ingest_too_many_files.py), [test_collection_runtime.py](../../../tests/server/test_collection_runtime.py), [test_be20_whole_row_writers.py](../../../tests/integration/test_be20_whole_row_writers.py) and the tests that patch the warm-up.
- The MCP ingest tools' path and pattern sentences are pinned in [test_mcp_error_responses.py](../../../tests/server/test_mcp_error_responses.py).
- New error kinds need a row in every exhaustive REST error table.
- The MCP ingest tools now need the server runtime for the slot, as `add_collection` does; tests that build the MCP app without server state, or pass `default_collection`, change.
- Pins to update: the `IngestedBy` count in [test_types_ingested_by.py](../../../tests/test_types_ingested_by.py), the MCP tool count (29 → 30, 25 → 26 without a key store) in [test_readme_contract.py](../../../tests/test_readme_contract.py), [test_mcp_slice1_be3.py](../../../tests/integration/test_mcp_slice1_be3.py), [test_collection_info_e2e.py](../../../tests/integration/test_collection_info_e2e.py) and the smoke [test_job_resume_cancel.py](../../../tests/smoke/test_job_resume_cancel.py) (not run by CI), `"http"` expectations for MCP, and [openapi_snapshot.json](../../../tests/contract/openapi_snapshot.json).
- More 25-tool pins: [test_mcp_export.py](../../../tests/test_mcp_export.py), [test_mcp_explain.py](../../../tests/server/test_mcp_explain.py), [test_mcp_update_collection.py](../../../tests/server/test_mcp_update_collection.py). [test_sync.py](../../../tests/test_sync.py) imports the deleted `first_listed_collection_name`.
- The path leaves two per-item reasons: [test_pipeline_ingest.py](../../../tests/pipeline/test_pipeline_ingest.py), [test_pipeline_size_guard_be3.py](../../../tests/pipeline/test_pipeline_size_guard_be3.py), [test_no_internal_error_leak_mcp.py](../../../tests/server/test_no_internal_error_leak_mcp.py) and [test_sanitized_wire_text_docs.py](../../../tests/test_sanitized_wire_text_docs.py).

**Done when**

- [ ] REST, MCP tools and the job task hold no ingest rule of their own; the parity row names the service methods, claims `ingest_documents` and has no waiver — S3, S43
- [ ] The ingest task lives in `services/`, no ingest-task code is left in `routes_jobs.py`, and job behaviour is unchanged — S46
- [ ] Every refusal is the same on REST and MCP and changes nothing — S8–S10, S12, S13, S17–S20, S22, S23
- [ ] REST takes `glob_pattern`, and MCP's three tools carry expiry and tags — S6, S11
- [ ] MCP waits, returns per-item results, reports folder progress and loads prepared text the server has no file for — S1, S3, S37, S44
- [ ] Every item not added carries path and reason in results and job, and blank folder files are not among them — S16, S24, S25, S28, S47
- [ ] One slot counter covers every client-started ingest and never leaks — S30–S32
- [ ] Disconnect, cancel, delete and namespace behaviour hold — S33–S36
- [ ] `"mcp"` is recorded and the header rule holds — S38, S39
- [ ] Retries keep the pattern, are settled per pattern, and old jobs stay retryable — S40–S42, S45
- [ ] Replacing a document, an empty folder, a missing path and the request size limit behave as stated through the service — S4, S5, S7, S21, S29
- [ ] Overlapping loads of one document store one copy — S48

---

## Tester #tester-role

**Scope:** the tester owns **e2e and manual** tests plus the project close-out. **Unit and integration** tests belong to the implementing dev. E2e runs the real app in process in [tests/integration](../../../tests/integration) (real store and pipeline, stubbed models), with the CLI bridge for real commands and the real socket server for disconnects; one pass on a real server with real models is added to [tests/smoke](../../../tests/smoke), which CI does not run. Manual results go into a checklist file beside the integration tests, as earlier slices did. Manual extras: a real agent judging tool descriptions, refusals and results; CLI output at 80 and 120 columns; upgrade over an existing data directory.

**Allocation** — each scenario at the cheapest level that proves it *(unit + integration are dev-written; e2e + manual are the tester's tasks)*

| Scenario | Cheapest level |
|----------|----------------|
| S1 | e2e (plus smoke) |
| S2 | e2e (plus smoke) |
| S3 | e2e (plus smoke) |
| S4 | integration |
| S5 | integration |
| S6 | e2e |
| S7 | integration |
| S8 | integration |
| S9 | integration |
| S10 | e2e |
| S11 | e2e |
| S12 | integration |
| S13 | integration |
| S14 | unit |
| S15 | unit |
| S16 | integration |
| S17 | integration |
| S18 | e2e |
| S19 | integration |
| S20 | e2e |
| S21 | integration |
| S22 | integration |
| S23 | e2e |
| S24 | e2e |
| S25 | integration |
| S26 | e2e |
| S27 | unit |
| S28 | integration |
| S29 | integration |
| S30 | e2e |
| S31 | integration |
| S32 | integration |
| S33 | e2e (real socket) |
| S34 | integration |
| S35 | integration |
| S36 | integration |
| S37 | integration |
| S38 | e2e |
| S39 | integration |
| S40 | integration |
| S41 | integration (seeded jobs file); manual upgrade |
| S42 | integration |
| S43 | integration (characterization) |
| S44 | integration (`source_path` naming no server file); manual container pass |
| S45 | integration |
| S46 | integration (characterization) |
| S47 | integration |
| S48 | integration |

---

## Documentation update

- [ ] [15_ingest-brief.md](./15_ingest-brief.md) — *no change needed* (source brief)
- [ ] [15_ingest-team-plan.md](./15_ingest-team-plan.md) — *new feature* (this file)
- [ ] [roadmap.md](./roadmap.md) — *new feature* (tick S16)
- [ ] [BREAKING.md](../../../BREAKING.md) — *contradiction with code* (new entry: MCP required collection, `ingest_busy`, `"mcp"`, REST's refusal texts in place of MCP's path, TTL and scope texts; MCP pattern refusals now `glob_pattern is unsafe: <code>` (`glob_empty`, `glob_too_long`, `nul_byte`, `glob_absolute`, `contains_dotdot`, `glob_too_recursive`); MCP `store_busy` now `collection is busy with another write; retry later`; error answers instead of results or an empty list, wrong path kind, no cancel; prepared text, directly named files and non-blank folder files without chunks count as not added; per-item reasons without the path; REST new refusals, new names with `__` included, and `glob_pattern`; job item list; CLI exit 3 and symlinked files refused; a newer CLI with an older server loads the whole folder; downgrade notes; the older "records `http` until S16" and default-collection statements stop being true)
- [ ] [03_breaking_changes_index.md](../../MigrationGuide/03_breaking_changes_index.md) — *new feature*
- [ ] [20_application_service_layer_with_enforced_boundaries_and_interface_parity.md](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) — *new feature* (dated S16 amendment: the ingest task now lives in `services/`, closing the S15 note; the reindex task stays until S17)
- [ ] [README.md](../../../README.md) — *contradiction with code* (MCP tool list and count)
- [ ] [AGENTS.md](../../../AGENTS.md) — *contradiction with code* (tool count)
- [ ] [archon-search.toml.example](../../../archon-search.toml.example) — *contradiction with code* (the cap covers MCP ingest)
- [ ] [50_ingestion_and_collections.md](../../UserManual/50_ingestion_and_collections.md) — *contradiction with code* (CLI options and exit codes, MCP tools, prepared text, pattern, size and concurrency text, positional form, older-server note)
- [ ] [30_configuration.md](../../UserManual/30_configuration.md) — *contradiction with code* (`max_concurrent_tasks` scope)
- [ ] [55_chunk_metadata_and_enrichment.md](../../UserManual/55_chunk_metadata_and_enrichment.md) — *contradiction with code* (`ingested_by` values)
- [ ] [100_jobs_and_async_operations.md](../../UserManual/100_jobs_and_async_operations.md) — *new feature* (item list, MCP limit)
- [ ] [130_ttl_and_scoping.md](../../UserManual/130_ttl_and_scoping.md) — *new feature* (CLI options, `ingest_documents`)
- [ ] [160_troubleshooting.md](../../UserManual/160_troubleshooting.md) — *contradiction with code* (positional form, warnings claim, MCP `ingest_busy`)
- [ ] [01_overview.md](../../DeveloperGuide/01_overview.md) — *contradiction with code* (the interfaces now mirror each other for ingest)
- [ ] [03_rest_client_python.md](../../DeveloperGuide/03_rest_client_python.md) — *contradiction with code* (inline example, header, registration)
- [ ] [04_rest_client_typescript.md](../../DeveloperGuide/04_rest_client_typescript.md) — *contradiction with code* (header default, `documents`, `glob_pattern`)
- [ ] [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md) — *contradiction with code* (new tool, required collection, count)
- [ ] [06_error_handling.md](../../DeveloperGuide/06_error_handling.md) — *contradiction with code* (codes of the ingest tools, new `422` and `400` texts)
- [ ] [110_component_catalog_and_layer_breakdown.md](../../Architecture/110_component_catalog_and_layer_breakdown.md) — *new feature* (ingest service, ingest task, job status and warm-up helpers, lock rule; reworded parse and size reasons; drop `first_listed_collection_name` and the MCP default collection)
- [ ] [120_services_and_integration_architecture.md](../../Architecture/120_services_and_integration_architecture.md) — *contradiction with code* (MCP tool table: the ingest tools, `ingest_documents`, slot, cancellation, `add_collection` records `"mcp"`; ingest task location)
- [ ] [CLAUDE.md](../../../CLAUDE.md) — *contradiction with code* (`services/` classes, where the collection name rule is enforced)
- [ ] [130_data_architecture_and_persistence.md](../../Architecture/130_data_architecture_and_persistence.md) — *contradiction with code* (`ingested_by` values, stored options, ingest task names, per-document write lock)
- [ ] [140_error_handling_strategy.md](../../Architecture/140_error_handling_strategy.md) — *contradiction with code* (where the checks live, MCP slot and size answers, ingest task names)
- [ ] [530_technical_debt_refactoring_roadmap.md](../../Architecture/530_technical_debt_refactoring_roadmap.md) — *contradiction with code* (names the old ingest task functions)
- [ ] [150_security_and_privacy_architecture.md](../../Architecture/150_security_and_privacy_architecture.md) — *contradiction with code* (ingest entry points, MCP limits, prepared text can replace an indexed file)
- [ ] [520_api_design_and_contracts.md](../../Architecture/520_api_design_and_contracts.md) — *contradiction with code* (MCP-only tools, count)
- [ ] [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) — *contradiction with code* (route, tool and CLI rows)
- [ ] [160_operational_readiness_monitoring_and_reliability.md](../../Architecture/160_operational_readiness_monitoring_and_reliability.md) — *no change needed* (stage timings stay in the MCP adapter)
- [ ] [200_testing_strategy.md](../../Architecture/200_testing_strategy.md) — *new feature* (ingest smoke file)
- [ ] [CLAUDE.md](../../../tests/CLAUDE.md) — *new feature* (ingest smoke file in the smoke list)
- [ ] [03_authorization_and_acl.md](../../SecurityGuide/03_authorization_and_acl.md) — *no change needed* (path policy unchanged)
- [ ] [05_network_exposure_and_tls.md](../../SecurityGuide/05_network_exposure_and_tls.md) — *contradiction with code* (the cap covers MCP ingest)
- [ ] [06_hardening_checklist.md](../../SecurityGuide/06_hardening_checklist.md) — *contradiction with code* (the cap covers MCP ingest)
- [ ] [50_maintenance_and_jobs.md](../../OperatorGuide/50_maintenance_and_jobs.md) — *new feature* (retry replays the pattern)
- [ ] [80_capacity_and_performance.md](../../OperatorGuide/80_capacity_and_performance.md) — *contradiction with code* (the cap covers MCP ingest)
- [ ] [90_incident_runbook.md](../../OperatorGuide/90_incident_runbook.md) — *contradiction with code* (the cap covers MCP ingest)

**Consulted (read-only)**

- [09_mcp_http_mount_and_namespace_propagation.md](../../ADRs/09_mcp_http_mount_and_namespace_propagation.md) — MCP mount and identity
- [40_running_the_server.md](../../UserManual/40_running_the_server.md) — route list, still accurate

---

## Open questions

None.

**Resolved in this revision**

- **Overlapping loads of one `source_path`** (review, decided by the owner): fixed in this slice with a per-document write lock in the pipeline (S48).
- **Old job rows and `glob_pattern`** (brief): a defaulted field loads old rows; only an unknown key drops options. The key is omitted when empty, so a downgrade keeps those rows retryable; a row with a pattern is then never retried, which is safer than retrying the whole folder.
- **`X-Ingested-By: mcp` from REST** (brief): kept. The header parser accepts every valid value, `watcher` and `reindex` included, and nothing filters on it.
- **Where the size check and the limit live** (brief): in `IngestService`; the slot is reached through `CollectionRuntime`, and the pipeline keeps its per-file check for folder files.
- **Downgrade relabels `mcp`** (brief): yes, an older server reads it as `cli` and stores what it imports that way; released code cannot be changed, so [BREAKING.md](../../../BREAKING.md) says it.
- **Disconnect** (brief, checked): "runs to the end, as today" is not true today for a sessionless request or an ended session; this slice shields every MCP ingest.
- **What "not added" covers** (found while planning): every file or document the request selected, blank folder files excepted (see Key decisions). Files the folder rules never select are not part of the request.

---

## References

- **Brief:** [15_ingest-brief.md](./15_ingest-brief.md)
- **Tasks:** [15_ingest-tasks.md](./15_ingest-tasks.md)
