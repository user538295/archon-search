---
id: 05-JOBS
feature: Jobs get and list on one shared service across REST, MCP and CLI
brief: 05_jobs_get_and_list-brief.md
purpose: API clients, MCP agents and operators see the same jobs, filtered, ordered and paged the same way from one JobsService, agents can finally poll a job they started, and the CLI has one command to check one job.
audience: Maintainers of archon-search (and the coding agents that implement this slice without memory of this discussion); the fifth consumer of the service layer built in roadmap S0 and proven in roadmap S1 to S4.
status: planned    # draft (open questions remain) → planned → in-progress → done
roles: [frontend, backend, tester]
architecture: clean
---

# 05-JOBS · Jobs get and list on one shared service across REST, MCP and CLI — Team Plan

**Story Points:** 8 — estimated 2026-11-10 with /estimate

**How to read this file**

- **Architecture approach:** Clean Architecture — the default; no override skill was requested. **Layers:** Presentation · Use Cases · Interface Adapters · Entities · Frameworks & Drivers.
- **Deployment boundary and role mapping:** client+server. The CLI is an HTTP-only client of the REST server (ADR 20 rule 4: `jobs_cmd.py` and the hint helper import nothing from `services/` or `server/`); REST and MCP are server-side adapters in one FastAPI process. There is no browser frontend, so the **Frontend** role is the **CLI** (Presentation); every other layer, the two server adapters included, is **Backend**. Same mapping as [04_route-team-plan.md](./04_route-team-plan.md) and [03_explain-team-plan.md](./03_explain-team-plan.md). The repo has no layer folders: `archon_search/cli/` is Presentation, `archon_search/services/` Use Cases, `archon_search/server/` Interface Adapters, the job model and types ([types.py](../../../archon_search/types.py), [model.py](../../../archon_search/jobs/model.py)) Entities, and the job store ([store.py](../../../archon_search/jobs/store.py)) with its JSON file Frameworks & Drivers.
- The **Frontend, Backend, and Tester** sections are the **depth view** — each role's scope, grouped by layer.
- **Contracts** are logical and authored as linked `.tsp` files (TypeSpec 1.17.0). Internal seams, the MCP tool seam, the CLI seam and the parity check are core-construct `.tsp` files beside this plan, each compiled with `--no-emit`; the one HTTP seam, REST `GET /jobs` and `GET /jobs/{job_id}`, is a TypeSpec HTTP service in [api-contracts/](./api-contracts) with an emitted `.openapi.yaml` (the existing `api-contracts/` project is reused). Placement follows the siblings: drafted beside the plan (and in `api-contracts/`), moved to `tsp_contract/` at close-out as the root [CLAUDE.md](../../../CLAUDE.md) prescribes, after which every link in this file is re-pointed.
- **Role tags** (`#frontend-role`, `#backend-role`, `#tester-role`) mark each role-owned section — filter a tag (e.g. in Obsidian) to see one role's whole scope.
- IDs (`S#` scenarios, `C#` contracts, `Q#` questions) are the traceability thread. Vocabulary kept apart on purpose: "roadmap S5" is this slice in the [roadmap](./roadmap.md), "roadmap D#" its decisions, "brief C1–C14" the rules of [Brief 00](./00_service_layer_foundation_brief.md); plan IDs `S#`, `C#`, `Q#` are never those. The brief's seven Open Questions are plan Q1–Q7; Q8 onward are unknowns the investigation found. The IDs stay stable: a withdrawn item keeps its ID and says so, and new IDs are appended.
- **Tasks** are not in this file — task breakdown is a separate downstream step that consumes this plan.
- **Rule:** change a contract only by team agreement.

---

## Background

Reading jobs works on two interfaces today and not on the third. REST has `GET /jobs` and `GET /jobs/{job_id}`; the CLI has `jobs list`, `jobs show` and `jobs status`; MCP has no job tool, so an agent that starts `export_collection` or `import_collection` cannot learn whether the job ended. All of the filter, sort, cursor and namespace logic lives in two handlers in [routes_jobs.py](../../../archon_search/server/routes_jobs.py) (`list_jobs`, `get_job`), against the in-memory job store ([store.py](../../../archon_search/jobs/store.py)). That handler code has three silent defects: the kind-to-class table `_KIND_TYPE_MAP` has eight entries while jobs have ten types, so `community_rebuild` and `metadata_reindex` cannot be filtered; an unknown `status`, `kind` or `source` yields an empty list; and a `cursor` that matches no job restarts at page 1. The CLI has two overlapping single-job commands (`jobs show` and `jobs status`), and `jobs list` prints 8-character ids that `jobs show` cannot take.

Slices S1–S4 built the application layer: services in [services/](../../../archon_search/services), the closed error set in [service_error.py](../../../archon_search/services/service_error.py), the builders in [container.py](../../../archon_search/services/container.py) and the shared wire schemas in [schemas.py](../../../archon_search/server/schemas.py) (`JobResponse` and `JobListResponse` are already there). Jobs is the fifth consumer, and the first whose service reads a store rather than a pipeline.

---

## Goal

An agent, an operator and an API client see the same jobs, filtered, ordered and paged the same way, from one `JobsService` code path. `GET /jobs`, the new MCP tools `list_jobs` and `get_job`, and `archon-search jobs list` / `jobs show` return the same job fields. The CLI has one way to check one job. The parity registry reports S5 as covered on all three interfaces, with no pending waiver and no `jobs status` claim.

---

## Scope

### In Scope

- `JobsService` with `get` and `list`, its own command and outcome types, reusing `ServiceError` and the shared wire text. Namespace scoping lives in the service (roadmap D8). No telemetry (no job call logs today).
- `GET /jobs` and `GET /jobs/{job_id}` rewritten as adapters. Job kinds, status values, sources and the kind-to-class map move into one home next to the job model, and the filter map is derived from the same table as `_job_type` (Q4).
- Fixes in the shared list logic, for every interface: `kind` accepts `community_rebuild` and `metadata_reindex`; an unknown `status`, `kind` or `source` is a validation error; an unknown `cursor` is a validation error instead of restarting at page 1.
- New MCP tools `list_jobs` and `get_job` (25 tools after this slice, 21 without a key store). They register whether or not other features are configured and read the namespace from the caller's key.
- CLI: `jobs status` deleted, `jobs show` is the single-job command. `jobs list` gains `--kind`, `--source`, `--cursor`, `--json` and prints full job ids. `jobs show` gains `--json`.
- Every hint that says `archon-search jobs status <id>` now says `archon-search jobs show <id>`: the helper `_jobs_status_hint` (renamed) and its callers, plus the literal strings the helper does not build (Q19), the docs and the tests that quote it.
- One new `ServiceErrorKind` for "job not found" (Q2), and the allowed-values and restart-the-listing texts for the validation rules (Q1).
- Parity registry row (service method set; MCP claims `list_jobs` and `get_job`; the S5 pending waiver and the `jobs status` claim removed), field-level parity mapping, adapter-thinness test extended to jobs, characterization tests for the REST behaviour that stays, both OpenAPI snapshots regenerated, docs (the list under *Documentation update*), the 25-tool count in the tests that pin it, a [BREAKING.md](../../../BREAKING.md) entry with its index row, a smoke run through the real server on all three interfaces.

### Out of Scope

- Resume and cancel: roadmap S6. The `kind` filter and the job body stay as they are for them.
- A blocking "wait for the job" call on MCP or REST: agents poll `get_job`; the CLI's `--wait` stays a CLI loop over `GET /jobs/{id}`.
- Renaming the REST `kind` filter or the response field `job_type`: REST names win (roadmap D5). Tool descriptions say `kind` matches the response's `job_type` and that the response's own `kind` field is a different thing.
- Cross-namespace listing, a `--namespace` flag and any admin view of other callers' jobs.
- Trimming job bodies on MCP (hiding `result`, paths): same fields as REST for the same key.
- Changing `--wait` timeout and interrupt behaviour of `jobs show`, and the exit codes of other commands that wait.
- Job retention or pruning, and the 422 echo of the request body (roadmap X1).
- Deriving the persistence chains in `jobs/store.py` (`_load`, the save loop) from the new table: they are pinned to it by a guard test instead (Q23).
- The `POST /jobs/{job_id}/resume` and `DELETE /jobs/{job_id}` handlers, which read the store themselves (S6).

---

## Acceptance criteria

- The same job id returns the same body from `GET /jobs/{id}`, the MCP `get_job` tool and `archon-search jobs show --json`; the same filters return the same ids in the same order from `GET /jobs`, `list_jobs` and `jobs list --json` (S1, S2).
- A job in another namespace is "not found" on all three (S7). `community_rebuild` and `metadata_reindex` can be filtered (S8). A bad `status`, `kind`, `source` or `cursor` is rejected on all three with a message that says what is wrong, never as an empty list or a restart (S10, S11).
- `archon-search jobs status` no longer exists; every hint printed by `ingest`, `sync`, `collection`, `backup` and `export` says `jobs show`; `jobs list` prints ids that `jobs show` accepts (S24, S28, S29).
- The MCP tool count is 25, and 21 without a key store, everywhere it is stated (S17, S33); [BREAKING.md](../../../BREAKING.md) records the new tools, the removed command and the REST changes (S34); the parity registry marks S5 covered on all three with no pending waiver (S31); the default suite, `uvx ruff@0.17.3 check .` and the 85% coverage gate pass.
- Rejecting a request never echoes the rejected value, in a response or a log (S36); jobs calls enqueue no telemetry (S35).

---

## What does NOT change

- The REST success wire: `JobResponse` and `JobListResponse` (field names, order, defaults), the handlers' function names `list_jobs` and `get_job` (they derive the published `operationId`s), `GET /jobs/{job_id}`'s `404` `Job not found` for an unknown id and for another namespace's job, the framework's `422` for a `limit` outside 1–200, the `401` for an unauthenticated call.
- Ordering and paging semantics: newest first by `created_at`, `total` counted before paging, `next_cursor` the id of the last item when more remain, default limit 50, maximum 200 (roadmap D5).
- Exact-class kind matching: `kind=ingest` matches only plain ingest jobs.
- `result` as a string or an object and `progress` as an object or null; the CLI sanitises every server string it prints.
- The `--wait` and `--timeout` behaviour of `jobs show` in text mode, `_poll_job` and `_poll_job_to_end`, and the exit codes of every other command that waits.
- The job store: no field, file format or migration (see *Data*); its load-time crash recovery and its writers.
- `POST /jobs/{job_id}/resume`, `DELETE /jobs/{job_id}` and every handler that creates a job.
- `cli/status.py`'s pointer at `jobs list`.

---

## Known limitations / accepted trade-offs

- **A cursor whose job is gone cannot be resumed.** After a restart that dropped the job, or when the current filters exclude it, the caller gets the restart-the-listing error and loses its place (S11). Accepted: rejecting is safer than silently serving page 1 again; time-based cursors are a Future Iteration of the brief.
- **Ties in `created_at` keep the store's insertion order.** The sort is stable and the cursor is the last id of the page, so a job created between two pages (it sorts first) never shifts the later pages (S14); no tiebreak key is added, as REST has none today (Q20).
- **Three REST behaviours change and go into [BREAKING.md](../../../BREAKING.md):** a bad `status`, `kind`, `source` or `cursor` answers `422` instead of an empty or restarted list; two kinds become filterable; `GET /jobs` declares the new `422` body in OpenAPI, so both snapshots change (Q18).
- **`jobs status` scripts break.** The command and its four-line output are gone with no alias; `jobs show` replaces it and the entry names the replacement.
- **`--wait` with `--json` prints nothing on stdout after a timeout or an interrupt, and exits 0,** exactly as text mode returns silently there; changing it is out of scope (Q14, S27).
- **A 200-item MCP list with large `result` values can be big for an agent's context window.** The default of 50 applies on MCP too and the tool description says so.
- **Job bodies carry server paths** (`source_path`, `output_path`, `archive_path`): the caller's own key already receives them over REST and in `export_collection`; no new exposure.
- **Cross-namespace behaviour has no end-to-end proof.** The smoke server has one static key and so one namespace; it is proven at the integration level (Q21, S7).
- **The three persistence chains in `jobs/store.py` stay hand-written** and are held to the new table by a guard test only (Q23).

---

## Approach & architecture

Clean Architecture, applied to a repo with no layer folders: `archon_search/services/` is the **Use Cases** home. A new `JobsService` class runs the brief's flow once and raises `ServiceError` for every failure; it reads the job store through two methods and holds no pipeline or configuration. REST and MCP shrink to turning transport input into a command and the outcome into a response through one shared render; the CLI stays an HTTP client of REST and renders the REST body. The job vocabulary (kinds, statuses, sources, the class-to-kind table) moves next to the job model so the filter map and `_job_type` come from one table.

### Architecture

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  CLIJOBS["cli/jobs_cmd.py *(mod)*"]
  STATUSCMD["cli jobs status command *(rm)*"]
  HELPERS["cli/_helpers.py _jobs_status_hint, renamed *(mod)*"]
  HINTS["hint callers: backup_cmd, collection, ingest, sync, export_cmd *(mod)*"]
  ROUTES["server/routes_jobs.py *(mod)*"]
  KINDMAP["routes_jobs.py _KIND_TYPE_MAP *(rm)*"]
  MCP["server/mcp.py *(mod)*"]
  TOOLS["MCP tools list_jobs and get_job *(new)*"]
  SCHEMAS["server/schemas.py *(mod)*"]
  SVC["services/jobs_service.py JobsService *(new)*"]
  CMD["Jobs command and outcome types *(new)*"]
  CONT["services/container.py *(mod)*"]
  ERR["services/service_error.py *(mod)*"]
  TABLES["other REST error tables: routes_search, routes_search_with_context, routes_explain, routes_route *(mod)*"]
  MODEL["jobs/model.py vocabulary and kind table *(mod)*"]

  CLIJOBS --> ROUTES
  CLIJOBS -.-> STATUSCMD
  HINTS --> HELPERS
  ROUTES --> SVC
  ROUTES --> CONT
  ROUTES --> SCHEMAS
  ROUTES -.-> KINDMAP
  MCP --> TOOLS
  TOOLS --> SVC
  MCP --> CONT
  MCP --> SCHEMAS
  CONT --> SVC
  SVC --> CMD
  SVC --> ERR
  SVC --> MODEL
  TABLES --> ERR

  class TOOLS newNode;
  class SVC newNode;
  class CMD newNode;
  class CLIJOBS modNode;
  class HELPERS modNode;
  class HINTS modNode;
  class ROUTES modNode;
  class MCP modNode;
  class SCHEMAS modNode;
  class CONT modNode;
  class ERR modNode;
  class TABLES modNode;
  class MODEL modNode;
  class STATUSCMD rmNode;
  class KINDMAP rmNode;
```

_Scope limited to changed nodes only: the full component set has 33 nodes and the one-hop expansion also exceeds 15. Unchanged neighbours (`cli/main.py`, `server/app.py`, `services/authz.py`, `types.py`, `jobs/store.py` and its JSON file, the parity registries and the OpenAPI snapshots) are in the layer map and the companion table below; the five hint callers and the four other REST error tables are drawn as one node each. The structured-output inventory lists the renamed helper twice (the old name `exists`, the new name `planned`); it is one component, drawn once as modified. Its two dependency edges from `ingest.py` and `sync.py` to `jobs_cmd.py` are dropped: those commands print a literal string and import nothing from it._

| Component | Change | Why |
|-----------|--------|-----|
| `JobsService` (`services/jobs_service.py`) | new | The one code path: limit and filter validation, namespace scoping, sort, total, cursor lookup, paging, and the single-job read with its not-found answer |
| Jobs command and outcome types (`services/jobs_command.py`, `services/jobs_service.py`) | new | Transport-free list and get commands (normalised once, case-insensitive) and the list and single-job outcomes; the outcome carries domain jobs, not wire models (Q11) |
| MCP tools `list_jobs` and `get_job` | new | Adapters over the service; descriptions explain `kind` versus `job_type` and polling; guarded against a missing job store |
| [routes_jobs.py](../../../archon_search/server/routes_jobs.py) | modified | `list_jobs` and `get_job` rewritten as adapters with their own exhaustive error table (`VALIDATION`→422, the new kind→404); function names kept; `GET /jobs` declares the new 422 body; resume, delete and ingest untouched |
| `_KIND_TYPE_MAP` | removed | Its eight entries were a second hand-written copy of `_job_type`; the filter map is derived from the shared table |
| [mcp.py](../../../archon_search/server/mcp.py) | modified | Registers the two tools before the key-store gate; lazy service build over the existing `job_store` argument; docstring counts 19→21 base tools |
| [schemas.py](../../../archon_search/server/schemas.py) | modified | Gains the render functions from outcome to `JobResponse` and `JobListResponse` (C8); the models stay |
| [service_error.py](../../../archon_search/services/service_error.py) | modified | One new kind (21 total) with code `not_found` and fixed text `Job not found` (C2) |
| Four other REST error tables ([routes_search.py](../../../archon_search/server/routes_search.py), [routes_search_with_context.py](../../../archon_search/server/routes_search_with_context.py), [routes_explain.py](../../../archon_search/server/routes_explain.py), [routes_route.py](../../../archon_search/server/routes_route.py)) | modified | Each is closed with `assert_never`, so each gains one unreachable row for the new kind |
| [container.py](../../../archon_search/services/container.py) | modified | `build_jobs_service` and `build_jobs_service_from_state` beside the route and explain builders (C4) |
| [model.py](../../../archon_search/jobs/model.py) | modified | Hosts the vocabulary and the one class-to-kind table; `_job_type` derives from it (C3) |
| [jobs_cmd.py](../../../archon_search/cli/jobs_cmd.py) | modified | `jobs list` gains `--kind`, `--source`, `--cursor`, `--json`, full ids and a next-page line; `jobs show` gains `--json` |
| `jobs status` (`status_cmd`) | removed | Duplicate of `jobs show`; clean cutover, no alias |
| [_helpers.py](../../../archon_search/cli/_helpers.py) `_jobs_status_hint` | modified | Renamed so its name matches its text (`jobs show`) |
| Hint callers ([backup_cmd.py](../../../archon_search/cli/backup_cmd.py), [collection.py](../../../archon_search/cli/collection.py), [ingest.py](../../../archon_search/cli/ingest.py), [sync.py](../../../archon_search/cli/sync.py), [export_cmd.py](../../../archon_search/cli/export_cmd.py)) | modified | The renamed helper, and the literal hint strings the helper does not build (Q19) |
| [registry.py](../../../tests/parity/registry.py), [field_registry.py](../../../tests/parity/field_registry.py) | modified | S5 row claims all three interfaces; `JOBS_*` field mapping (C9) |

**Layer map (and role mapping)**

| Layer | Role | Components |
|-------|------|-----------|
| Presentation | **Frontend** | [jobs_cmd.py](../../../archon_search/cli/jobs_cmd.py) (`list_cmd`, `show_cmd`, `status_cmd` removed), [_helpers.py](../../../archon_search/cli/_helpers.py), the five hint callers, [main.py](../../../archon_search/cli/main.py) (unchanged) |
| Use Cases | Backend | `JobsService`, its command and outcome types, [container.py](../../../archon_search/services/container.py), [service_error.py](../../../archon_search/services/service_error.py), [authz.py](../../../archon_search/services/authz.py) (unchanged) |
| Interface Adapters | Backend | [routes_jobs.py](../../../archon_search/server/routes_jobs.py), [mcp.py](../../../archon_search/server/mcp.py) and the two tools, [schemas.py](../../../archon_search/server/schemas.py), [app.py](../../../archon_search/server/app.py) (unchanged) |
| Entities | Backend | [types.py](../../../archon_search/types.py) (`JobStatus`, `JobKind`, `IngestJob` and nine subclasses; unchanged except a public sources set, Q4), [model.py](../../../archon_search/jobs/model.py) |
| Frameworks & Drivers | Backend | [store.py](../../../archon_search/jobs/store.py) `JobStore` and the jobs JSON file (unchanged), the parity registries and the OpenAPI snapshots |

**What changes**

- A `JobsService` appears in `services/`; the filter, sort, cursor and namespace logic leaves `routes_jobs.py` and exists once.
- The job vocabulary (ten job types, eight statuses, three sources) lives in `jobs/model.py` with one class-to-kind table; `_job_type` and the filter map are derived from it, and a guard test fails when a job class is missing.
- `GET /jobs` and `GET /jobs/{job_id}` become adapters; a bad filter or cursor answers `422` with a text that names the allowed values or says to restart the listing; the job-not-found answer is unchanged on the wire.
- MCP gains `list_jobs` and `get_job`; the tool count becomes 25 and 21.
- The CLI loses `jobs status`; `jobs list` and `jobs show` gain the options and output above; every hint says `jobs show`.
- The parity registry, the field-level mapping and the adapter-thinness test cover jobs.

**Key decisions (from the brief)**

- **Build a `JobsService`, not adapter-local store calls** (principle 1 and the Definition of Done; S6 and S16–S24 need it).
- **Fix the three list defects in the service for all interfaces,** at the cost of a REST behaviour change recorded in [BREAKING.md](../../../BREAKING.md) (the same call roadmap D10 made for explain).
- **Delete `jobs status`; `jobs show` is the one command** (roadmap principle 4: clean cutover, no shims).
- **MCP and CLI expose all of REST's list query** (field-level parity).
- **Limits follow REST** (roadmap D5): 1–200, default 50, newest first, `total` before paging.
- **`--json` prints the REST body** in the repo's `--json` format; exit codes stay as in text mode.

### Actors & Use Cases

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  AGENT["MCP agent"]
  OPER["Operator, CLI user"]
  CLIENT["REST API client"]
  UCGETMCP(["Get one job via MCP get_job *(new)*"])
  UCLISTMCP(["List jobs via MCP list_jobs *(new)*"])
  UCREJECT(["Reject bad status, kind, source or cursor *(new)*"])
  UCSHOWCLI(["Show one job via CLI jobs show *(mod)*"])
  UCLISTCLI(["List jobs via CLI jobs list *(mod)*"])
  UCSTATUSCLI(["Check one job via CLI jobs status *(rm)*"])
  UCGETREST(["Get one job via REST"])
  UCLISTREST(["List jobs via REST *(mod)*"])
  UCSTART(["Start export or import job via MCP"])
  UCRESUME(["Resume or cancel job"])

  AGENT --> UCSTART
  AGENT --> UCGETMCP
  AGENT --> UCLISTMCP
  OPER --> UCSHOWCLI
  OPER --> UCLISTCLI
  OPER --> UCSTATUSCLI
  CLIENT --> UCGETREST
  CLIENT --> UCLISTREST
  CLIENT --> UCRESUME
  UCLISTMCP --> UCREJECT
  UCLISTCLI --> UCREJECT
  UCLISTREST --> UCREJECT

  class UCGETMCP newNode;
  class UCLISTMCP newNode;
  class UCREJECT newNode;
  class UCSHOWCLI modNode;
  class UCLISTCLI modNode;
  class UCLISTREST modNode;
  class UCSTATUSCLI rmNode;
```

_The job store is a driver, not a person: it appears in the layer map, not here. "Get one job via REST" is unchanged on the wire (its logic moves behind the service); "Resume or cancel job" is context only (roadmap S6)._

### Flows

#### User Flow

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  START["Start a job: export, import, ingest, sync, reindex"]
  HINT["Hint says: archon-search jobs show id *(mod)*"]
  OLD["Check with jobs status id *(rm)*"]
  SHOW["Read the job: jobs show, get_job or GET /jobs/id"]
  TERMINAL{"Status terminal?"}
  POLL["Poll again, or jobs show --wait"]
  READ["Read result or error"]
  LIST["List jobs with filters: status, kind, source, limit *(mod)*"]
  BAD["Bad value or cursor: rejected with a message *(new)*"]
  PAGE["Table with full ids and a next-page line *(mod)*"]
  MORE{"More pages?"}
  CURSOR["Repeat with --cursor or next_cursor *(new)*"]

  START --> HINT
  HINT --> SHOW
  OLD -.-> SHOW
  SHOW --> TERMINAL
  TERMINAL -- no --> POLL
  POLL --> SHOW
  TERMINAL -- yes --> READ
  LIST --> BAD
  LIST --> PAGE
  PAGE --> MORE
  MORE -- yes --> CURSOR
  CURSOR --> LIST
  PAGE -- "copy a full id" --> SHOW

  class HINT modNode;
  class LIST modNode;
  class PAGE modNode;
  class BAD newNode;
  class CURSOR newNode;
  class OLD rmNode;
```

#### Data Flow

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;

  CLI["CLI jobs list and jobs show"]
  ROUTES["routes_jobs.py *(mod)*"]
  TOOLS["MCP tools list_jobs and get_job *(new)*"]
  SVC["JobsService *(new)*"]
  STORE["JobStore"]
  SCHEMAS["schemas.py render *(mod)*"]

  CLI -- "HTTP GET /jobs and GET /jobs/id, query params" --> ROUTES
  ROUTES -- "list or get command and caller" --> SVC
  TOOLS -- "list or get command and caller" --> SVC
  SVC -- "read all jobs, or one by id" --> STORE
  SVC -- "outcome with domain jobs" --> SCHEMAS
  SCHEMAS -- "JobResponse and JobListResponse" --> ROUTES
  SCHEMAS -- "same bodies as JSON" --> TOOLS

  class ROUTES modNode;
  class SCHEMAS modNode;
  class TOOLS newNode;
  class SVC newNode;
```

#### Sequence

```mermaid
sequenceDiagram
  participant AG as MCP agent
  participant TL as MCP tool list_jobs
  participant SV as JobsService
  participant ST as JobStore
  participant RD as schemas.py render

  AG->>TL: list_jobs with status, kind, source, limit, cursor
  TL->>TL: resolve caller identity, guard missing job store
  TL->>SV: list command and caller
  SV->>SV: check limit, status, kind, source in fixed order
  SV->>ST: read all jobs
  ST-->>SV: copy of the job list
  SV->>SV: keep own namespace, filter, sort newest first, count total
  SV->>SV: find cursor in the filtered list, take one page
  alt a rule or the cursor fails
    SV-->>TL: ServiceError validation with allowed values or restart text
    TL-->>AG: error and code validation_error
  else all pass
    SV-->>TL: items, next_cursor, total
    TL->>RD: render outcome
    RD-->>TL: JobListResponse as JSON
    TL-->>AG: same body as GET /jobs
  end
```

### Prior decisions

| Decision | Rationale | Constraint |
|----------|-----------|------------|
| [ADR 20](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md): `archon_search/services/` owns each feature once; REST and MCP are adapters, the CLI is an HTTP client of REST; boundaries are enforced by tests | One implementation per feature (roadmap principle 1); stop REST, MCP and CLI drifting; make dependency direction checked | `JobsService` imports no `server`, `cli`, `fastapi`, `starlette`, `fastmcp`, `click`, `httpx`, `uvicorn` in any scope and takes no request or `HTTPException` object; no `server/` file imports a `routes_*` module or `server.mcp` (MCP reaches the jobs render in `schemas.py`, not `routes_jobs`); the CLI jobs module and hint helper import only `cli/_helpers`; the ratcheting allowlist only shrinks, and the S5 registry row must claim REST, MCP and CLI |
| ADR 20 Amendments (S1–S4): `ServiceError` over a closed `ServiceErrorKind` set, command plus normaliser per service, builders in `container.py` (REST per request from `app.state`, MCP lazily), a per-adapter error table closed with `assert_never`, schemas and render in `schemas.py`, field-level parity | Record how S1–S4 applied the pattern | S5 repeats the shape (`JobsService`, its command and outcome, builders, REST error table, render functions, `JOBS_*` parity tables), adds one kind (so every exhaustive table gains a row) and appends its own dated Amendment |
| [ADR 09](../../ADRs/09_mcp_http_mount_and_namespace_propagation.md) (partly superseded by [ADR 17](../../ADRs/17_mcp_namespace_via_public_get_http_request.md)): MCP mounted at `/mcp`, namespace resolved per call | Namespace is the isolation boundary | `list_jobs` and `get_job` read the namespace per invocation and pass it to the service as an identity; jobs carry a `namespace` field, so scoping is by that field in the service |
| [ADR 17](../../ADRs/17_mcp_namespace_via_public_get_http_request.md): `_get_request_namespace()` uses the public `get_http_request()`; a missing identity fails closed with `ToolError` | Avoid private FastMCP API; never serve the default namespace silently | The new tools resolve the caller through `_get_request_identity()`; `get_http_request` stays a module attribute of [mcp.py](../../../archon_search/server/mcp.py) (tests patch it) |
| [ADR 06](../../ADRs/06_durable_state_writes_via_fsync.md): durable writes use fsync helpers; route-driven store `OSError` is caught narrowly and answers `500` `{"detail": "internal error"}` | Crash-safe state | S5 only reads the store; the read handlers have no `OSError` path today, so nothing is added; the resume and delete handlers keep theirs |

### Contradictions

**Code vs. docs**

- [110_component_catalog_and_layer_breakdown.md](../../Architecture/110_component_catalog_and_layer_breakdown.md) line 171 lists `routes_jobs.py` as `POST /ingest`, `GET /jobs/{id}`, `DELETE /jobs/{id}` (no `GET /jobs`, no resume) and line 204 says the `jobs` group has only `status <job_id>`; the code has `list`, `show` and `status` ([jobs_cmd.py](../../../archon_search/cli/jobs_cmd.py)) and the list and resume routes. The code is correct. Owner: **doc needs updating**.
- [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) line 627, the CLI table's `jobs` row, names only `status <job_id>`; `list` and `show` exist. Owner: **doc needs updating**.
- [100_jobs_and_async_operations.md](../../UserManual/100_jobs_and_async_operations.md) shows `jobs show 3f2a9c1e` and `jobs status 3f2a9c1e` with an 8-character id (lines 94–106, 180); `GET /jobs/{id}` looks the id up exactly, so a prefix answers `404`. The brief fixes the list to print full ids, so the code is not the issue. Owner: **doc needs updating**.
- [520_api_design_and_contracts.md](../../Architecture/520_api_design_and_contracts.md) line 46 and line 98 call `/jobs/*` REST-only, and line 44 lists `GET /jobs/{job_id}` but not `GET /jobs`; [530_technical_debt_refactoring_roadmap.md](../../Architecture/530_technical_debt_refactoring_roadmap.md) API-3 (line 28) says the `GET /jobs` list has no MCP mirror. Both are true today and become false at cutover. Owner: **doc needs updating** (new feature).

**Brief vs. reality** (each is resolved in this revision; the owner is `open question` as the skill requires, pointing at the answer)

- _Checked and accurate:_ the 23 → 25 and 19 → 21 counts ([AGENTS.md](../../../AGENTS.md) line 82, [README.md](../../../README.md) line 214, [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md) lines 15 and 109, [test_readme_contract.py](../../../tests/test_readme_contract.py) lines 37 and 42, [test_mcp_slice1_be3.py](../../../tests/integration/test_mcp_slice1_be3.py) lines 5, 101–115 and 128–153 all state 23 or 19 today); the eight-entry `_KIND_TYPE_MAP` against ten job types; the three silent defects; the S5 pending waiver and the `jobs status` claim in [registry.py](../../../tests/parity/registry.py); `job_store` already reaches MCP `create_app` and is the object REST reads.
- The brief's "Counts that change" list names six places; the count also appears in [120_services_and_integration_architecture.md](../../Architecture/120_services_and_integration_architecture.md) line 76, [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) line 543 and the docstring of `create_app` in [mcp.py](../../../archon_search/server/mcp.py) (line 467, "19 RAG tools"), and the test-name strings `test_mcp_tool_list_returns_23_tools` and `..._19_tools_without_key_store` and their docstrings must be renamed. [test_mcp_tool_count_docs.py](../../../tests/test_mcp_tool_count_docs.py) derives counts from code and fails on stale docs. Owner: open question → Q33.
- The brief's hint-rename list names the helper and five callers; three of the five (`ingest`, `sync` and part of `collection`) print literal strings, not the helper's text, so renaming the helper alone leaves `jobs status` in [ingest.py](../../../archon_search/cli/ingest.py), [sync.py](../../../archon_search/cli/sync.py) and three places in [collection.py](../../../archon_search/cli/collection.py). Owner: open question → Q19.
- The brief says `jobs show` "exits the same" as `jobs status`. Without `--wait` it does (1 for FAILED, FAILED_EXPIRED, CANCELLED and an unknown id). With `--wait` the shared `_poll_job` ([_helpers.py](../../../archon_search/cli/_helpers.py) lines 359–376) exits 1 for any non-DONE end and returns silently, exit 0, after a timeout or an interrupt. Owner: open question → Q14.
- The brief's Core Flow says a bad cursor "is rejected"; the code also treats a cursor whose job exists but is excluded by the current filters, or belongs to another namespace, as unknown. All three are one case by design. Owner: open question → Q9.
- The brief says unknown kinds are an empty list; the code drops an unknown kind from a mixed list (`kind=ingest&kind=foo` filters by ingest only) and returns an empty list only when every kind is unknown. Both become `422`. Owner: open question → Q1.

**Findings vs. code** (trusted the code)

- The contracts findings say the `jobs show --wait` branch exits 0 after printing even for FAILED or CANCELLED; the code exits 1 inside `_poll_job` (see above), consistent with `test_show_wait_failed_exits_1` named by the scenarios findings. The frontend findings had it right.
- The contracts and scenarios findings say `job_to_dict` has 19 keys; [model.py](../../../archon_search/jobs/model.py) returns 18, the same 18 fields as `JobResponse` ([schemas.py](../../../archon_search/server/schemas.py)).
- The scenarios findings name the caller type `Identity`; the code type is `AuthIdentity`, built by `caller_identity` in [authz.py](../../../archon_search/server/authz.py) (`401` without an authenticated identity).
- The docs findings say [530_technical_debt_refactoring_roadmap.md](../../Architecture/530_technical_debt_refactoring_roadmap.md) quotes `jobs status`; it does not, but its API-3 row says the list has no MCP mirror, so it still needs an edit.
- The scenarios and backend findings say jobs have three parallel kind chains; there are four: `_KIND_TYPE_MAP`, `_job_type`, and the load chain and the save loop in [store.py](../../../archon_search/jobs/store.py) (Q23).

---

## Contracts / seams

Boundaries where roles must agree. **Logical, not code.** Changing one requires team agreement. **Tooling used: TypeSpec 1.17.0.** The internal seams (C1–C4, C8), the MCP tool seam (C6: JSON-RPC tool calls, not REST routes, so no OpenAPI), the CLI seam (C7) and the parity check (C9) are core-construct `.tsp` files beside this plan, each compiled clean with `tsp compile <file> --no-emit`. The one HTTP seam, REST `GET /jobs` and `GET /jobs/{job_id}` (C5), is a TypeSpec HTTP service in [api-contracts/](./api-contracts) with an emitted `.openapi.yaml` (compiled clean with the `@typespec/openapi3` emitter). C5 documents the existing wire plus the one delta; the OpenAPI snapshots, not the emitted YAML, are the byte-level check.

**C1 — Jobs command, outcome and service**  *(Interface Adapters ↔ Use Cases)* — [05_jobs_get_and_list-c1-jobs-service.tsp](./05_jobs_get_and_list-c1-jobs-service.tsp)
Two operations: list takes a command (repeatable `status`, `kind`, `source`, `limit`, optional `cursor`) and a resolved caller; get takes a job id and the caller. The outcome of list is `items`, `next_cursor` and `total`; the outcome of get is the job. The flow runs in a fixed order (limit, status, kind, source, namespace and filters, sort newest first, total, cursor, page), kind matching is by exact class, and failures are `ServiceError` only. No telemetry.

**C2 — ServiceError kind and the jobs validation rules**  *(Use Cases, read by every adapter's error table)* — [05_jobs_get_and_list-c2-service-error-and-validation.tsp](./05_jobs_get_and_list-c2-service-error-and-validation.tsp)
`VALIDATION` is reused; one new kind for "job not found" (code `not_found`, fixed text `Job not found`). The five validation rules, their order and fixed texts (allowed values named, nothing echoed), and the adapter mapping: REST `422` and `404`, MCP `validation_error` and `not_found`. The new kind adds an unreachable row to each of the four exhaustive tables of the other routes and to the closed-set pin tests.

**C3 — Job vocabulary and kind table**  *(Entities ↔ Use Cases and adapters)* — [05_jobs_get_and_list-c3-job-vocabulary.tsp](./05_jobs_get_and_list-c3-job-vocabulary.tsp)
Ten job types, eight statuses, three sources, and one class-to-kind table in `jobs/model.py` from which `_job_type` and the filter map derive; the guard rules (every job class present, `_job_type` agrees, the store's persistence chains agree). The response `kind` is a different field from the `job_type` the filter matches.

**C4 — Service construction and the job store**  *(Interface Adapters ↔ Use Cases wiring)* — [05_jobs_get_and_list-c4-service-construction.tsp](./05_jobs_get_and_list-c4-service-construction.tsp)
Builders in `container.py` (REST per request from `app.state.job_store`, MCP lazily from `create_app`'s `job_store`, the same object); the service holds only the store; the missing-store answer on MCP and the rule that the tools register regardless.

**C5 — REST `GET /jobs` and `GET /jobs/{job_id}`**  *(client ↔ server; the seam the CLI uses)* — [05_jobs_get_and_list-c5-rest-jobs.tsp](./api-contracts/05_jobs_get_and_list-c5-rest-jobs.tsp), [05_jobs_get_and_list-c5-rest-jobs.openapi.yaml](./api-contracts/05_jobs_get_and_list-c5-rest-jobs.openapi.yaml)
The existing `JobResponse` and `JobListResponse` models and query parameters; list answers `200`, `401`, `422` (the framework list for a bad `limit`, or `{"detail": text}` for a rejected filter or cursor); get answers `200`, `401`, `404` `{"detail": "Job not found"}`. The delta from today is the string-detail `422` on list, the two filterable kinds and the new OpenAPI declaration.

**C6 — MCP `list_jobs` and `get_job` tools**  *(client ↔ server over MCP)* — [05_jobs_get_and_list-c6-mcp-jobs-tools.tsp](./05_jobs_get_and_list-c6-mcp-jobs-tools.tsp)
Arguments mirror REST's query and path; responses equal REST's bodies; errors as `{error, code}` with `validation_error`, `not_found`, `internal_error` (no job store) and the framework-uniform `schema_validation_error`; registered before the key-store gate; read-only, so not in the disconnect-cancel set.

**C7 — CLI `jobs list`, `jobs show` and the removed `jobs status`**  *(Presentation ↔ REST over HTTP)* — [05_jobs_get_and_list-c7-cli-jobs.tsp](./05_jobs_get_and_list-c7-cli-jobs.tsp)
The options of both commands, the full-id table with its next-page line, `--json`, exit codes, the `--wait` with `--json` rule, and the cutover list for `jobs status` and every hint.

**C8 — Shared jobs wire render**  *(Interface Adapters ↔ Interface Adapters)* — [05_jobs_get_and_list-c8-shared-jobs-schemas.tsp](./05_jobs_get_and_list-c8-shared-jobs-schemas.tsp)
One render per outcome in `schemas.py` that REST and MCP both call; the service outcome carries domain jobs and only the render knows the wire shape.

**C9 — Field-level parity for jobs**  *(test-side)* — [05_jobs_get_and_list-c9-field-parity.tsp](./05_jobs_get_and_list-c9-field-parity.tsp)
The registry row and `JOBS_*` mapping tables: six request concepts across the service command, REST, MCP and the CLI; the response leaves across the outcome, REST and MCP; no waiver.

---

## Data

_Skipped: this slice changes no table, field, relationship or migration, and the project has no relational schema for jobs. Jobs live in one JSON file, `archon-search-jobs.json` ([model.py](../../../archon_search/jobs/model.py) `get_jobs_file`), kept by `JobStore` ([store.py](../../../archon_search/jobs/store.py)); `JobStore.get` and `JobStore.list` are the only calls this slice adds, both reads. `IngestJob`, its nine subclasses, `JobStatus` and `JobKind` ([types.py](../../../archon_search/types.py)) keep their fields; the only entity-side change is exposing the existing private sources set (`_VALID_INGEST_SOURCES`) as a public constant (Q4). No persisted row changes, so the store's back-compat `setdefault` loading is untouched and no migration tooling is involved._

---

## Scenarios #tester-role

Behavioural only — step-level detail is produced by the tasks below. Covers happy, unhappy, edge and non-functional paths for the service, REST, MCP, CLI and the release. "Every interface" means REST, MCP and the CLI (through REST).

| id | Scenario (Given / When / Then) |
|----|--------------------------------|
| **S1** | **Given** a job in the caller's namespace (an export or a reindex) · **When** it is read through `GET /jobs/{id}`, the MCP `get_job` tool and `archon-search jobs show --json` on one running server · **Then** all three return the same body, field for field |
| **S2** | **Given** jobs of several kinds, statuses and sources · **When** the same filters are listed through `GET /jobs`, `list_jobs` and `jobs list --json` · **Then** all three return the same ids in the same order with the same `total` |
| **S3** | **Given** jobs in the caller's namespace · **When** they are listed · **Then** the answer has `items`, `next_cursor` and `total`, newest `created_at` first, and `total` counts the filtered jobs before paging |
| **S4** | **Given** more jobs than one page · **When** a caller pages with `limit` and the returned `next_cursor` until it is null · **Then** every job appears exactly once, in order, the default page is 50, and `limit` 1 and 200 are accepted |
| **S5** | **Given** a namespace with no job, or filters that match none · **When** jobs are listed · **Then** `items` is `[]`, `next_cursor` is null, `total` is 0, and the CLI prints `No jobs found.` |
| **S6** | **Given** jobs in two namespaces · **When** a caller of one lists · **Then** only that namespace's jobs appear, and the other's never count toward `total` or `next_cursor` |
| **S7** | **Given** an unknown id, or the id of another namespace's job · **When** it is read on any interface · **Then** the answer is identical for both cases: REST `404` `Job not found`, MCP `not_found` with `Job not found`, CLI `Job <id> not found.` on stderr and exit 1 |
| **S8** | **Given** jobs of all ten types · **When** listed with each `kind` value, `community_rebuild` and `metadata_reindex` included · **Then** each returns exactly the jobs of that type, and `kind=ingest` returns only plain ingest jobs, not reindex, delete, export, import or sync jobs |
| **S9** | **Given** jobs in many statuses and sources · **When** `status`, `kind` and `source` are given in any letter case, repeated, and combined · **Then** values of one filter are OR-ed, filters are AND-ed, `QUEUED`, `CANCELLING` and `maintenance` are accepted, and the letter case changes nothing |
| **S10** | **Given** an unknown or blank `status`, `kind` or `source` (alone, or beside a valid value) · **When** it is listed on any interface · **Then** it is rejected, not answered with an empty list: REST `422` `{"detail": text}`, MCP `validation_error`, CLI the server's message and exit 1; the text names the allowed values |
| **S11** | **Given** a `cursor` that matches no job of the filtered list (unknown, a job gone after a restart, another namespace's job, a job the current filters exclude, an empty string) · **When** it is listed · **Then** it is rejected with the restart-the-listing text on every interface and page 1 is never served |
| **S12** | **Given** a `limit` of 0, 201 or a negative number · **When** it is listed · **Then** REST answers the framework's `422` list, MCP answers `validation_error` with `limit must be between 1 and 200`, and the CLI refuses it as a usage error (exit 2) before any request |
| **S13** | **Given** several bad inputs at once · **When** it is listed · **Then** the first failing rule in the fixed order (limit, status, kind, source, cursor) is the one reported |
| **S14** | **Given** a caller between two pages · **When** a new job is created · **Then** the next page is unchanged (the new job sorts first) and no job is skipped or repeated |
| **S15** | **Given** an MCP app built without a job store · **When** `list_jobs` or `get_job` is called · **Then** the answer is `job store not configured` with `internal_error`, as `export_collection` answers, and both tools are registered |
| **S16** | **Given** an MCP call with no authenticated identity · **When** either tool runs · **Then** it is refused before anything else and never served as the default namespace; the namespace is read per call |
| **S17** | **Given** the MCP app · **When** its tools are listed · **Then** `list_jobs` and `get_job` are present with their arguments, the count is 25 with a key store and 21 without, they register before the key-store gate, and the descriptions say `kind` matches the response's `job_type` (not its own `kind` field) and how to poll |
| **S18** | **Given** a client that disconnects mid-call · **When** either tool is running · **Then** it is not cancelled: neither tool is on the disconnect-cancel list, and the pinned list is unchanged |
| **S19** | **Given** jobs whose `result` is a string or an object and whose `progress` is an object or null · **When** read on any interface · **Then** the values and types are preserved, paths included, and MCP trims nothing |
| **S20** | **Given** the rewritten routes · **When** REST is exercised and the OpenAPI document is generated · **Then** `200`, `401` and `404` bodies, the handler names and the `operationId`s are as before, and both OpenAPI snapshots differ only by the new `GET /jobs` `422` declaration |
| **S21** | **Given** the adapters · **When** the thinness and layer-boundary tests scan them · **Then** the two REST handlers and the two MCP tools hold no filter, sort, cursor or namespace logic, `services/` imports no transport, and no `server/` file imports a route module for the jobs render |
| **S22** | **Given** the new error kind · **When** the closed-set tests and every REST error table are checked · **Then** each exhaustive table has a row for it, the kind has code `not_found` and the fixed text, and it records no telemetry |
| **S23** | **Given** every job class in `types.py` · **When** the guard test runs · **Then** each class has exactly one entry in the kind table, `_job_type` and the filter map agree with it, the store's load and save chains recognise the same strings, and a new class missing from the table fails the test |
| **S24** | **Given** jobs listed with `jobs list` · **When** the table prints · **Then** it shows the full 36-character id (the header and rule widened), TYPE, COLLECTION, STATUS, STARTED and ELAPSED, ends with `Showing N of T jobs.`, adds the next-page line with the `--cursor` value when more remain, strips control characters from server strings, and an id copied from it works in `jobs show` |
| **S25** | **Given** `jobs list` with `--kind`, `--source` (repeatable), `--cursor` and `--json` · **When** it runs · **Then** the options reach REST as query parameters, `--json` prints the REST body (indent 2, sorted keys) and nothing else on stdout, and exit codes match text mode |
| **S26** | **Given** `jobs show` for a DONE, a FAILED, a FAILED_EXPIRED, a CANCELLED and an unknown job · **When** it runs in text mode and with `--json` · **Then** the detail (or the REST body) prints and the exit code is 1 for FAILED, FAILED_EXPIRED, CANCELLED and the unknown id, 0 otherwise, in both modes |
| **S27** | **Given** `jobs show --wait` · **When** the job ends, times out, or the caller interrupts · **Then** text mode behaves as today (progress, exit 1 for a non-DONE end, silent exit 0 after a timeout or an interrupt); with `--json` the progress lines go to stderr, stdout holds only the final body, the exit code is 1 for FAILED, FAILED_EXPIRED and CANCELLED, and a timeout or an interrupt prints nothing on stdout and exits 0 |
| **S28** | **Given** the CLI · **When** `archon-search jobs status <id>` is run · **Then** it fails as an unknown command (exit 2), no alias exists, and the parity registry has no claim for it |
| **S29** | **Given** `ingest`, `sync`, `collection add`, `collection reindex`, `collection reindex-metadata`, `collection list` (empty), `backup` and `export` or `import` with `--wait` timing out · **When** their hints print · **Then** every one says `archon-search jobs show <id>` and the CLI source holds no `jobs status` text |
| **S30** | **Given** a stopped server, a missing key, a `401` or a rejected filter · **When** `jobs list` or `jobs show` runs · **Then** one stderr message (the server's detail where it sent one, cleaned of control characters) and exit 1 |
| **S31** | **Given** the parity registry and the field-level tables · **When** the parity tests run · **Then** the S5 row claims REST (both routes), MCP (both tools) and CLI (`jobs list`, `jobs show`) with no waiver and no `jobs status`, and the `JOBS_*` field tables pass |
| **S32** | **Given** the thinness test extended to jobs · **When** the synthetic trees lack a `list_jobs` or `get_job` function · **Then** the scan raises `LookupError`, and the violation twins (forbidden import in a tool body, helper violation) are caught |
| **S33** | **Given** the repository after the change · **When** counts are checked · **Then** every statement of the tool count says 25 and 21 without a key store: docstring, [README.md](../../../README.md), [AGENTS.md](../../../AGENTS.md), the guides and the tests that pin it |
| **S34** | **Given** the release notes · **When** [BREAKING.md](../../../BREAKING.md), its index row and the docs are read against the stale-claim greps · **Then** they record the two new tools, the removed command and the three REST changes, and no page still says `jobs status`, 8-character ids or 23 tools |
| **S35** | **Given** telemetry enabled · **When** any jobs call succeeds or is rejected on any interface · **Then** nothing is enqueued and nothing is logged as an error |
| **S36** | **Given** a request holding a sentinel string in `status`, `kind`, `source` or `cursor` · **When** it is rejected · **Then** the sentinel is in no response body, MCP error or log line, on any interface |
| **S37** | **Given** a real server · **When** a job is started and then read through REST, MCP and the CLI until it ends · **Then** the three agree on every poll's status and on the final `result` or `error` |
| **S38** | **Given** a job store reloaded after a restart · **When** the surviving jobs are listed and a cursor taken before the restart names a job that is gone · **Then** the survivors read the same on every interface and the stale cursor is rejected |
| **S39** | **Given** a namespace with more than 200 jobs and a large `result` on some · **When** an agent lists with the default and with `limit` 200 · **Then** the default returns 50, 200 is accepted, and `total` tells the agent how much it did not read |
| **S40** | **Given** jobs being created while a list or get runs · **When** the read completes · **Then** it answers from one consistent copy of the store, with no error and no half-written job |
| **S41** | **Given** the REST handlers before the extraction · **When** characterization tests pin them over HTTP · **Then** namespace isolation, the identical `404`, `kind=ingest`, `total` before paging, the default limit and ordering behave as before, and the same tests pass after the extraction |

---

## Frontend — Presentation (CLI) #frontend-role

**Scope:** the terminal surface only: `jobs list`, `jobs show`, the removed `jobs status`, and every hint that names the single-job command. The CLI is an HTTP client of [routes_jobs.py](../../../archon_search/server/routes_jobs.py): it reads dict keys of the REST body, never the server types. `jobs_cmd.py` still uses the older inline pattern (`httpx.get`, raw `resp.text`); this slice moves it to the helpers the `route` and `explain` commands use (`_error_message`, `_json_payload`, the `--json` option named as in [route.py](../../../archon_search/cli/route.py): Q27, Q29).
**Owns layer:** Presentation.

**Done when**

- [ ] `jobs list` accepts `--kind` and `--source` (repeatable), `--cursor` and `--json`, sends them as REST query parameters, and sends `--cursor` only when given — S25
- [ ] The table prints the full 36-character id with widened header and rule, ends with `Showing N of T jobs.`, adds a `Next page: --cursor <value>` line when `next_cursor` is not null (replacing the old `use --limit` text), prints `No jobs found.` for an empty list, and cleans every server string — S5, S24
- [ ] An id copied from `jobs list` is accepted by `jobs show` — S24
- [ ] `jobs show` gains `--json` printing the REST body (indent 2, sorted keys) and nothing else on stdout; text and JSON modes share the exit codes (1 for FAILED, FAILED_EXPIRED, CANCELLED and an unknown id) — S26
- [ ] `jobs show --wait` text behaviour is untouched; `--wait --json` sends progress lines to stderr, prints the final job in any terminal status and exits 1 for FAILED, FAILED_EXPIRED and CANCELLED, and prints nothing on stdout after a timeout or an interrupt — S27
- [ ] `jobs status` is deleted with its four-line output and its module docstring entry; no alias — S28
- [ ] `_jobs_status_hint` is renamed to match its text and every hint, helper-built or literal, says `archon-search jobs show <id>` — S29
- [ ] A rejected filter, a rejected cursor, a `401`, a stopped server and an unexpected body each end with one stderr message and exit 1; a `limit` outside 1–200 stays Click's usage error (exit 2) — S10, S11, S12, S30
- [ ] The module imports only `_helpers`, `constants`, click, httpx and the standard library — S21

---

## Backend — Entities · Use Cases · Adapters · Frameworks (Python) #backend-role

**Scope:** everything non-CLI. Writes both unit and integration tests for its tasks. Characterization tests of the REST behaviour that stays come first (they pin the old handlers over HTTP before the extraction); the old tests that pin the lax filter behaviour, `jobs status` output or the 8-character id are rewritten, not re-pinned.
**Owns layers:** Entities, Use Cases, Interface Adapters, Frameworks & Drivers.

**Done when**

- [ ] Characterization tests pin the REST list and get behaviour that stays before the extraction — S41, S6, S7, S14
- [ ] The vocabulary and the one class-to-kind table live in [model.py](../../../archon_search/jobs/model.py); `_job_type` and the filter map derive from it; `_KIND_TYPE_MAP` is gone; a guard test covers every job class and the store's chains — S8, S23
- [ ] `JobsService.list` runs the flow once, in the fixed order, with the C2 texts, scoped to the caller's namespace, and raises only `ServiceError`; `JobsService.get` answers the new kind for an unknown id and for another namespace alike — S3, S4, S5, S6, S7, S9, S10, S11, S12, S13, S14, S19, S36, S40
- [ ] The new `ServiceErrorKind` has code `not_found`, the fixed text `Job not found` and no telemetry entry; each of the four other exhaustive REST tables and the closed-set pins gain it — S22
- [ ] `build_jobs_service` and `build_jobs_service_from_state` exist beside the other builders; REST builds per request from `state.job_store`, MCP lazily from its `job_store` argument; both read the same store — S1, S2
- [ ] `GET /jobs` and `GET /jobs/{job_id}` are adapters with an exhaustive table closed with `assert_never`; handler names, `200`, `401`, `404` and the framework `limit` `422` are unchanged; `GET /jobs` declares the string-detail `422` beside the framework entry; both OpenAPI snapshots are regenerated together — S20, S21
- [ ] `list_jobs` and `get_job` register before the key-store gate, resolve the caller first, guard a missing store with the `export_collection` answer, render through `schemas.py` and turn `ServiceError` into `McpErrorResponse` with no per-kind branch; descriptions carry the `kind`/`job_type` note and the polling guidance; neither is on the disconnect-cancel list — S1, S2, S15, S16, S17, S18
- [ ] Render functions in [schemas.py](../../../archon_search/server/schemas.py) build `JobResponse` and `JobListResponse` from the outcome, used by REST and MCP — S1, S19
- [ ] Registry row, `JOBS_*` field parity, adapter-thinness extension (`routes_jobs.py` handlers, `list_jobs`, `get_job`; the synthetic MCP trees gain the two tool functions) pass — S31, S32
- [ ] Every count of tools in docstrings and tests says 25 and 21; the test names that carry 23 and 19 are renamed — S33
- [ ] The ratcheting layer-boundary allowlist is re-checked: no entry becomes stale, because the `routes_jobs` edges it lists import helpers and constants that stay (Q26) — S21
- [ ] The service and both tools record no telemetry and never put a rejected value in a response or log — S35, S36
- [ ] A [BREAKING.md](../../../BREAKING.md) entry and its index row record the new tools, the removed command and the three REST changes — S34

---

## Tester #tester-role

**Scope:** the tester owns **e2e and manual** tests plus the project close-out. **Unit and integration** tests belong to the implementing dev, in each implementation task's `Tests` block. Harness facts: the smoke lane ([tests/smoke](../../../tests/smoke/conftest.py)) spawns a real `archon-search serve` subprocess with real models and is local and pre-release only (not in PR CI, needs the model cache, one suite at a time, `-n 8` fixed); every module carries the `smoke_e2e` xdist group. [test_four_interface_parity.py](../../../tests/smoke/test_four_interface_parity.py) is the template for REST (`httpx`), MCP (`fastmcp.Client` over `/mcp/`) and CLI (`--json` subprocess); [test_route.py](../../../tests/smoke/test_route.py) is the S4 template. The smoke server has one static API key, so one namespace: cross-namespace behaviour is integration-only (Q21). Jobs are cheap to create in smoke through a reindex (`POST /collections/{name}/reindex`), an export or the seeded ingest; sync needs configuration and the two newest kinds need graph or maintenance, so they are proven below e2e. An empty list needs a fresh server, so it is proven below e2e too.

**Allocation** — each scenario at the cheapest level that proves it *(unit + integration are dev-written; e2e + manual are the tester's tasks)*

| Scenario | Cheapest level |
|----------|----------------|
| S3, S5, S9, S13, S14, S19, S22, S23, S35, S36, S40 | unit (service, kind-table guard, error-kind pins; S14 and S40 on a store fake) |
| S12, S25, S26, S28, S29, S30 | unit (CLI through Click's runner; S29 greps the CLI source too) |
| S24 | unit (table, footer, next-page line, control characters) + **e2e** (an id from `jobs list` accepted by `jobs show`) + manual (terminal readability of the 36-character table) |
| S27 | unit (progress to stderr, exit codes; the existing `--wait` tests stay) |
| S8, S11 | unit (service) + integration (REST and MCP on a real app with a real store, all ten kinds created through the store) |
| S10 | unit (service) + integration (REST `422` body, MCP code) + **e2e** (one bad value per interface against the real server) |
| S6, S7 | integration (real app and store, two namespaces; the identical not-found answer on REST and MCP, the CLI line through the REST bridge) |
| S15, S16, S17, S18, S20, S21, S32, S33, S41 | integration or pin tests (missing-store tool call, identity refusal, `tools/list` counts, the disconnect-pin test, the default-suite OpenAPI snapshot test, the layer and thinness guards, the characterization suite) |
| S31 | unit (the registry, field-parity and kind-table tests are the proof) |
| S38 | integration (store reloaded from its file; stale cursor rejected) + manual (a real restart) |
| S1 | integration (the BE-22 four-interface pattern on one real app: one shape from one code path) + **e2e** (start a reindex or export, compare `GET /jobs/{id}`, `get_job` and `jobs show --json`) |
| S2 | integration + **e2e** (seed at least three jobs of two kinds, filter and page with `limit` 1 on REST, MCP and `jobs list --json`, compare ids and order) |
| S4 | unit + **e2e** (the `limit` 1 loop above, until `next_cursor` is null) |
| S37 | **e2e** (a started job read through all three until it ends) |
| S39 | integration (more than 200 store jobs, default and `limit` 200) + manual (an agent's context with a large `result`) |
| S34 | manual (stale-claim greps over [BREAKING.md](../../../BREAKING.md), the index row and the docs) |

**E2E tasks (tester, `tests/smoke/test_jobs.py`, planned)**

- One module: start a job (a reindex, or the export the MCP template uses), then read it through REST, `fastmcp.Client` and the CLI `--json`, compare bodies (S1, S37); seed two or more jobs of two kinds, filter and page by `limit` 1 on all three and compare ids and order (S2, S4); one bad value per interface (S10); an id from `jobs list` into `jobs show` (S24); `jobs status` as a subprocess exiting 2 with "No such command" (S28).
- Rewrite the smoke tests that pin removed behaviour: [test_cli.py](../../../tests/smoke/test_cli.py) `test_e2e_jobs_status_after_reindex` and the "Track progress with: archon-search jobs status" assertion for reindex (S29), and the docker CLI smoke [test_docker_cli.py](../../../tests/smoke/docker/test_docker_cli.py) `jobs status` cases (gated by `ARCHON_SEARCH_RUN_DOCKER_SMOKE`).
- After the module lands, re-measure the child-suite floor `_EXPECTED_MIN_PASSED` and its comment in [test_rest.py](../../../tests/smoke/test_rest.py) (77 today), as S4's close-out did (Q22).

**Manual tests** (the repo's convention is `#manual_test` bullets in the tasks file; no separate manual-test document exists)

- **S24:** `jobs list` against a server with many jobs in a real terminal: the 36-character table reads well, the next-page line is easy to copy, `--json | jq` works.
- **Agent flow (S1, S37):** a real MCP agent starts `export_collection`, polls `get_job` until a terminal status, then reads `result` or `error`; and lists with a filter, then pages with `next_cursor`.
- **S38:** restart the server with jobs in the store, list, take a cursor, restart again after the job is evicted or the file is edited, and confirm the stale cursor is rejected with the restart text.
- **S39:** list 200 jobs with large results in an agent session and confirm the default of 50 keeps the context small.
- **S34:** [BREAKING.md](../../../BREAKING.md) and the index row read correctly; case-insensitive stale-claim greps for `jobs status`, "23 tools", "23 total", "19 tools always register", "REST-only" next to `/jobs`, "8-character" job ids and "20 `ServiceErrorKind`" (now 21; [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) line 493).

**Done when**

- [ ] The cross-interface smoke run starts a job and reads it through REST, MCP and the CLI `--json`; bodies agree; filtered and paged lists agree on ids and order — S1, S2, S4, S37
- [ ] One bad value per interface is rejected with a message that names the allowed values — S10
- [ ] An id printed by `jobs list` is accepted by `jobs show`, and `jobs status` is an unknown command — S24, S28
- [ ] The smoke tests that pinned `jobs status` and the old hint text are rewritten, and the docker CLI smoke is updated — S29
- [ ] The smoke floor `_EXPECTED_MIN_PASSED` and its comment are re-measured after the module lands — no scenario (Q22)
- [ ] Manual checks pass: terminal readability, the agent flow, the restart and stale-cursor run, the large-result run, and [BREAKING.md](../../../BREAKING.md), its index row and the docs against the stale-claim greps — S24, S34, S38, S39
- [ ] Close-out: the Documentation update list is worked through, the draft `.tsp` files and the emitted `.openapi.yaml` move to `tsp_contract/`, [learnings.md](../../../learnings.md) is updated as the root [CLAUDE.md](../../../CLAUDE.md) requires, and the default suite, `uvx ruff@0.17.3 check .` and the 85% coverage gate pass — no scenario (close-out)

---

## Documentation update

Docs the feature touches — the tasks file's close-out task works through this list. List only real files. Each file carries a reason: *new feature* / *contradiction with code* / *no change needed*. One rule for every entry: *contradiction with code* = the doc conflicts with the code today; *new feature* = the doc is accurate today and must be created or changed for this feature, which includes a statement that becomes false at cutover; precedence contradiction > new feature > no change needed. Line numbers are from the investigation and are re-checked at close-out. Every edited page's `Last reviewed` / `Next review` dates move, as [990_documentation_index_and_contribution_guide.md](../../Architecture/990_documentation_index_and_contribution_guide.md) requires.

- [ ] [05_jobs_get_and_list-brief.md](./05_jobs_get_and_list-brief.md) — *no change needed* (source brief; its `## References` back-link to this plan is added by the planning step)
- [ ] [05_jobs_get_and_list-team-plan.md](./05_jobs_get_and_list-team-plan.md) — *new feature* (this file)
- [ ] [roadmap.md](./roadmap.md) — *new feature* — tick roadmap S5 (line 61; its Plan link is already there) and add the Tasks link in the landing commit
- [ ] [CLAUDE.md](../../../CLAUDE.md) — *new feature* — the `services/` list gains `JobsService`, its command and outcome and `build_jobs_service`; the `tsp_contract/` rule is applied at close-out
- [ ] [AGENTS.md](../../../AGENTS.md) — *new feature* — line 65 (the `services/` list gains `JobsService`, its command and outcome and `build_jobs_service`) and line 82 (the 23-tool list and count become 25 with `list_jobs` and `get_job`); line 86 lists `jobs` without its subcommands and stays true
- [ ] [20_application_service_layer_with_enforced_boundaries_and_interface_parity.md](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) — *new feature* — a new dated Amendment for S5 (jobs service, the one new kind, the jobs render in `schemas.py`, the vocabulary home, the `jobs status` cutover)
- [ ] [110_component_catalog_and_layer_breakdown.md](../../Architecture/110_component_catalog_and_layer_breakdown.md) — *contradiction with code* — line 171 (`routes_jobs.py` omits `GET /jobs` and resume) and line 204 (`jobs_cmd.py` has only `status`); also *new feature*: the `services/` table gains the jobs service and its command, the container and error rows, the `jobs/model.py` row (line 238) names the vocabulary, and the `schemas.py` row names the jobs render (precedence applies)
- [ ] [120_services_and_integration_architecture.md](../../Architecture/120_services_and_integration_architecture.md) — *contradiction with code* — line 152 describes `jobs status` and line 146 says CLI write commands print `archon-search jobs status <job_id>` (false at cutover: the precedence rule applies); also line 76 (23 total and the tool table gain `list_jobs` and `get_job`) and line 142 (clients poll `GET /jobs/{id}` or list; add MCP)
- [ ] [140_error_handling_strategy.md](../../Architecture/140_error_handling_strategy.md) — *new feature* — the `ServiceErrorKind` table or text names the new kind and its wire texts; the MCP codes gain the jobs tools
- [ ] [520_api_design_and_contracts.md](../../Architecture/520_api_design_and_contracts.md) — *contradiction with code* — line 46 and line 98 call `/jobs/*` REST-only and line 44 omits `GET /jobs`; also *new feature*: line 43 (23 total and the list become 25 with the two tools), the mirrored pairs gain `list_jobs` ↔ `GET /jobs` and `get_job` ↔ `GET /jobs/{job_id}`, and the schema and service lists
- [ ] [530_technical_debt_refactoring_roadmap.md](../../Architecture/530_technical_debt_refactoring_roadmap.md) — *new feature* — API-3 (line 28): the `GET /jobs` list now has an MCP mirror; only `POST /jobs/{id}/resume` remains unmirrored
- [ ] [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) — *contradiction with code* — line 627 (the `jobs` CLI row names only `status`); also *new feature*: the `GET /jobs` and `GET /jobs/{job_id}` rows (the new `422`), line 543 and the tool table (25 total, 21 always, a row per new tool; guarded by [test_mcp_tool_count_docs.py](../../../tests/test_mcp_tool_count_docs.py)), line 493 (the `ServiceErrorKind` count 20 → 21), lines 620–621 (the export and import rows quote the `jobs status` hint)
- [ ] [200_testing_strategy.md](../../Architecture/200_testing_strategy.md) — *new feature* — the smoke section gains the jobs module; the `tests/services/`, parity and thinness lists gain jobs
- [ ] [990_documentation_index_and_contribution_guide.md](../../Architecture/990_documentation_index_and_contribution_guide.md) — *new feature* — the interface-parity row lists S5's artefacts, and the review dates of every page above
- [ ] [100_jobs_and_async_operations.md](../../UserManual/100_jobs_and_async_operations.md) — *contradiction with code* — `jobs show 3f2a9c1e` with an 8-character id (lines 94–106, 180) cannot work; also *new feature*: the `jobs status <id>` section (line 101) is removed, `jobs list` gains `--kind`, `--source`, `--cursor`, `--json` and the next-page line, `jobs show` gains `--json`, the REST table (lines 128–129) names the `422` and the new kinds, and an MCP section for `list_jobs` and `get_job`
- [ ] [50_ingestion_and_collections.md](../../UserManual/50_ingestion_and_collections.md) — *new feature* — lines 153 and 159 quote `jobs status` hints
- [ ] [90_export_import.md](../../UserManual/90_export_import.md) — *new feature* — line 160 (and its neighbours) quote `jobs status <job_id>`
- [ ] [140_running_with_docker.md](../../UserManual/140_running_with_docker.md) — *new feature* — line 326, the CLI table row `jobs status`
- [ ] [160_troubleshooting.md](../../UserManual/160_troubleshooting.md) — *new feature* — the page quotes `jobs status`; the hint becomes `jobs show`
- [ ] [40_backup_restore_disaster_recovery.md](../../OperatorGuide/40_backup_restore_disaster_recovery.md) — *new feature* — line 179 names the `jobs status` hint after an import `--wait` timeout
- [ ] [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md) — *new feature* — line 15 (23 tools → 25, 19 → 21), line 109 (23 entries → 25; guarded by [test_mcp_tool_count_docs.py](../../../tests/test_mcp_tool_count_docs.py)), the tool table and the per-tool notes
- [ ] [06_error_handling.md](../../DeveloperGuide/06_error_handling.md) — *new feature* — the MCP code table gains `list_jobs` and `get_job` under `validation_error`, `not_found` and `internal_error`; the schema-validated tool count and its fixed-text list gain the two tools
- [ ] [README.md](../../../README.md) — *new feature* — line 214 (23 total, 19 always → 25, 21) and the tool list ([test_readme_contract.py](../../../tests/test_readme_contract.py) requires every tool name backticked)
- [ ] [BREAKING.md](../../../BREAKING.md) — *new feature* — one `[next release]` entry: the two new MCP tools and the count change (23 → 25, 19 → 21), the removed `jobs status` command and its replacement, the three REST changes and the `jobs list` id and option changes
- [ ] [03_breaking_changes_index.md](../../MigrationGuide/03_breaking_changes_index.md) — *new feature* — a new NR row for the BREAKING entry, in the same change
- [ ] [docker-test-runner.md](../../docker-test-runner.md) — *new feature* — line 352 maps `jobs status <id> reports status (S15)` to a test that is rewritten
- [ ] [CLAUDE.md](../../../tests/CLAUDE.md) (the tests guide) — *new feature* — the smoke module list gains `test_jobs.py`; the `tests/services/`, field-level parity and thinness lists gain jobs
- [ ] [tsp_contract](../../../tsp_contract) — *new feature* — the draft `.tsp` files of this slice (this folder and `api-contracts/`) move to `tsp_contract/` with the emitted `.openapi.yaml` beside them, as the root [CLAUDE.md](../../../CLAUDE.md) prescribes
- [ ] [learnings.md](../../../learnings.md) — *new feature* — read before the work and updated at close-out as the root [CLAUDE.md](../../../CLAUDE.md) (Memory and learning) requires, within its caps
- [ ] [CHANGELOG.md](../../../CHANGELOG.md) — *no change needed* — lines 163 and 252 record history of `jobs status` hints; the new entry belongs in [BREAKING.md](../../../BREAKING.md)

**Consulted (read-only)**

- [00_service_layer_foundation_brief.md](./00_service_layer_foundation_brief.md), [04_route-brief.md](./04_route-brief.md), [04_route-team-plan.md](./04_route-team-plan.md), [03_explain-team-plan.md](./03_explain-team-plan.md) — S0–S4 precedent for the pattern, the contract layout and the documentation list
- [01_lancedb_as_local_vector_store.md](../../ADRs/01_lancedb_as_local_vector_store.md), [05_opt_in_local_telemetry_no_raw_query.md](../../ADRs/05_opt_in_local_telemetry_no_raw_query.md) — constraint none: the job store is a JSON file, and jobs have no telemetry
- [010_engineering_principles_and_constraints.md](../../Architecture/010_engineering_principles_and_constraints.md), [100_system_architecture_overview.md](../../Architecture/100_system_architecture_overview.md), [130_data_architecture_and_persistence.md](../../Architecture/130_data_architecture_and_persistence.md) — the no-`str(exc)` rule, the job store's crash recovery and the jobs file; no statement to change

---

## Open questions

No question needs the owner: each is a lookup in the cited code or docs, an answer fixed by the brief's Key Decisions (REST names and limits win; the three defects are fixed for every interface), a sibling precedent, a process choice, or a design call the plan makes from that code; none was put to the owner, and the plan decisions can be overturned before the tasks are cut. The status is `planned`. Q1–Q7 are the brief's Open Questions, copied verbatim; Q8 onward are unknowns the investigation found. **Open: None.** A caller or operator can see the outcome of Q1 (the `422` texts), Q2 (the not-found text on MCP), Q5 (the table and the next-page line), Q14 (`--wait` with `--json`) and Q33 (the counts).

**Kinds of question** (so "Open: None" stays honest): *lookup* (a fact read from the cited lines, no choice): Q3, Q6, Q13, Q15, Q16, Q26, Q33; *derived* (the brief's Key Decisions, a sibling precedent or an existing pin fixes the answer): Q7, Q8, Q10, Q11, Q12, Q17, Q18, Q20, Q27, Q29; *process choice*: Q21, Q22, Q24, Q25, Q28; *plan decision* (a design call grounded in the cited code): Q1, Q2, Q4, Q5, Q9, Q14, Q19, Q23, Q30, Q31, Q32.

*Resolved in this revision:*

- **Q1** — *Status code and body for a bad filter or cursor on REST: 422 (matches FastAPI and the other service-backed routes) or 400; and the MCP code (`validation_error` family used by the other tools) and message text.* → *plan*: `422` with `{"detail": text}`. [routes_search.py](../../../archon_search/server/routes_search.py), [routes_search_with_context.py](../../../archon_search/server/routes_search_with_context.py) and [routes_explain.py](../../../archon_search/server/routes_explain.py) map `VALIDATION` to `422`; only [routes_route.py](../../../archon_search/server/routes_route.py) answers `400`, to keep a wire it already had. `GET /jobs` has no wire to keep for these inputs (today it answers an empty list or page 1), and the framework's own `422` for `limit` already exists on this route. MCP: `validation_error` (`VALIDATION_ERROR_CODE`) with the same text. Texts (C2, rule order): `limit must be between 1 and 200`; `status must be one of: PENDING, QUEUED, RUNNING, DONE, FAILED, FAILED_EXPIRED, CANCELLED, CANCELLING`; `kind must be one of:` the ten job types; `source must be one of: user, backup, maintenance`; `cursor does not match a job in this listing; restart the listing without a cursor`. None echoes the rejected value (a Pydantic-style echo is what [service_error.py](../../../archon_search/services/service_error.py) warns against). A kind list mixing known and unknown values is rejected whole, not narrowed → C2, S10, S11, S36.
- **Q2** — *MCP code and text for "job not found", and whether it matches the REST `Job not found` text.* → *plan*: a new kind, code `not_found`, fixed text `Job not found`, the same text on REST, MCP and (as `Job <id> not found.`) the CLI. `NOT_FOUND` cannot be reused: its fixed text is `collection not found` ([service_error.py](../../../archon_search/services/service_error.py) `_FIXED_DETAILS`) and a fixed-detail kind refuses another text. MCP already answers `not_found` for a missing collection, so the code is the family's → C2, S7, S22.
- **Q3** — *Valid `source` values: confirm the full set (`user`, `backup`, `maintenance`, others?) before the allowed-values message is written.* → Lookup: exactly three. `IngestJob.source` is `Literal["user", "backup", "maintenance"]` enforced in `__post_init__` against `_VALID_INGEST_SOURCES` ([types.py](../../../archon_search/types.py) lines 10 and 49); export, import and migration jobs narrow it to `user` or `backup`; `maintenance` is set only by [maintenance_loop.py](../../../archon_search/jobs/maintenance_loop.py) and `backup` by [backup_loop.py](../../../archon_search/jobs/backup_loop.py). The filter accepts all three for every kind (a combination that matches nothing is an empty list, not an error) → C2, C3, S9.
- **Q4** — *Where the job kind and status constants live (the job model or the service) and how the kind map is derived so a new job class cannot be forgotten again.* → *plan*: [model.py](../../../archon_search/jobs/model.py), beside `_job_type` and `job_to_dict`: one table of job class to kind string; `_job_type` is derived from it (exact type lookup, `ingest` for the base class), the filter map is its reverse, the statuses and the sources are exposed from `types.py` (the private sources set becomes public). `JobKind` in `types.py` has only `sync` and `metadata_reindex` and is the response `kind` field, a different concept, so it is not the home. A guard test fails when a subclass of `IngestJob` has no entry (C3, S23).
- **Q5** — *CLI table layout with 36-character ids, and the wording of the cursor line.* → *plan*: keep the columns and order (ID, TYPE, COLLECTION, STATUS, STARTED, ELAPSED), widen only the ID column from 8 to 36 and the rule with it, the footer `Showing N of T jobs.`, and one extra line `Next page: --cursor <next_cursor>` when `next_cursor` is not null, replacing `use --limit to see more (max: 200)` (a limit cannot pass 200). The cursor value is a server string and is cleaned. The exact strings are pinned by unit tests → C7, S24.
- **Q6** — *Service construction: `JobsService` takes the `JobStore` through `services/container.py`; check that MCP's `create_app` gets the same store object as REST (it already receives `job_store`).* → Lookup: yes. [app.py](../../../archon_search/server/app.py) passes `job_store=app.state.job_store` into the MCP app and `app.state.job_store` is the store given to `create_app`; [mcp.py](../../../archon_search/server/mcp.py) `create_app` takes `job_store: JobStore | None = None`. The builders follow the route and explain pattern: `build_jobs_service(job_store)` and `build_jobs_service_from_state(state)` → C4, S1.
- **Q7** — *Whether a missing job store on MCP answers like `export_collection` (`JOB_STORE_NOT_CONFIGURED_DETAIL`, internal error).* → Derived from the precedent: yes, `job store not configured` with `internal_error` (`export_collection` and `import_collection` in [mcp.py](../../../archon_search/server/mcp.py)); the tools register regardless, as the brief says → C4, C6, S15.
- **Q8** — *Are `status`, `kind` and `source` matched case-insensitively after the change?* → Derived from REST as the reference: yes, unchanged (status upper-cased, kind and source lower-cased in the command); the allowed-values texts list the canonical forms → C1, S9.
- **Q9** — *Blank filter values and an empty `cursor=`.* → *plan*: a blank value is not in the allowed set, so it is a validation error like any unknown value; an empty `cursor` string is not a job id and is rejected like an unknown cursor (the CLI sends `--cursor` only when given). One rule covers a cursor that is unknown, gone, another namespace's or filtered out, because the lookup is in the caller's filtered, sorted list → C2, S10, S11.
- **Q10** — *`limit` validation: FastAPI bounds REST, MCP and the service have none.* → Derived from roadmap D5 and the S1–S4 pattern: the REST handler keeps `Query(ge=1, le=200)` so its wire and snapshot entry stay; the service checks the same range (MCP has no framework bound) with `limit must be between 1 and 200`; the CLI keeps Click's `IntRange` → C1, C2, S12.
- **Q11** — *Does the outcome carry domain jobs or pre-serialised dicts, and who builds `JobResponse`?* → Derived from ADR 20 rule 1 (`services/` may not import `server/`): the outcome carries domain `IngestJob` objects; the render functions in [schemas.py](../../../archon_search/server/schemas.py) build `JobResponse` with `job_to_dict` → C1, C8.
- **Q12** — *Where do the render functions live?* → Derived from the S3 and S4 precedent (`render_explain_outcome`, `render_route_outcome` in [schemas.py](../../../archon_search/server/schemas.py)): there, so MCP never imports a route module → C8.
- **Q13** — *Registry `service_method` format for a two-method service.* → Lookup: it is a free string. Only [registry.py](../../../tests/parity/registry.py) uses the key; no test validates its format. The row reads `JobsService.list, JobsService.get`; MCP claims `list_jobs` and `get_job` (two claims), CLI claims `jobs list` and `jobs show`, the pending waiver and the `jobs status` claim are removed → C9, S31.
- **Q14** — *`--json` with `--wait`, and what a timeout or an interrupt prints.* → *plan*: `_poll_job_to_end` echoes progress lines to stdout, which would corrupt `--json`, so in JSON mode they go to stderr (an option of the shared helper that other commands do not pass); the final job is printed in any terminal status and the exit code follows the text mode (1 for FAILED, FAILED_EXPIRED, CANCELLED), which `_poll_job` already gives by exiting 1 for any non-DONE end; after a timeout or an interrupt the helper returns `{}`, nothing is printed on stdout and the exit code stays 0, exactly as text mode returns silently there. Changing that silent exit 0 is out of scope (brief) → C7, S27.
- **Q15** — *Does `jobs show --wait` exit 1 on FAILED or CANCELLED?* → Lookup: yes. `_poll_job` ([_helpers.py](../../../archon_search/cli/_helpers.py) lines 371–375) prints `Job <status>: <error>` and exits 1 for any end other than DONE; only a timeout or an interrupt returns `{}` silently. The contracts findings' "exits 0" is wrong (Contradictions).
- **Q16** — *Are the new tools on the disconnect-cancel list?* → Lookup and precedent: no. `SEARCH_TOOL_NAMES` is `{"search", "search_with_context", "explain"}` ([mcp.py](../../../archon_search/server/mcp.py) line 175) and `route` is deliberately not on it; the two tools are short store reads → C6, S18.
- **Q17** — *REST identity: `request.state.namespace` today, `caller_identity` (401) in the service-backed routes.* → Derived from the S3 and S4 precedent: `caller_identity` ([authz.py](../../../archon_search/server/authz.py)). `APIKeyMiddleware` stamps the namespace on every authenticated request, so production behaviour is identical; only an app mounted without it answers `401` instead of an attribute error → C1, C5, S16.
- **Q18** — *How does `GET /jobs` declare the new `422` in OpenAPI?* → *derived*, with a caveat: [schemas.py](../../../archon_search/server/schemas.py) `route_422_response()` is the precedent for a route that also rejects requests itself (it keeps the framework's `HTTPValidationError` reference), but its description text names the graph-communities code, which means nothing on jobs. The route declares its own `422` entry built the same way, with the `ErrorDetail` model and a jobs-specific description, so both bodies are documented; `GET /jobs/{job_id}` gains none. Both [snapshots](../../../tests/contract/openapi_snapshot.json) ([second copy](../../../tests/server/openapi_snapshot.json)) are regenerated together → C5, S20.
- **Q19** — *Hint rename scope: the helper "and its callers" or the literal strings too?* → *plan*: all of them, because the Acceptance says every hint says `jobs show`. Helper-built: [backup_cmd.py](../../../archon_search/cli/backup_cmd.py) (`_JOBS_STATUS_HINT`), [collection.py](../../../archon_search/cli/collection.py) (line 525), [export_cmd.py](../../../archon_search/cli/export_cmd.py) (line 149, also the import command's timeout). Literal: [collection.py](../../../archon_search/cli/collection.py) lines 110, 161 and 722, [ingest.py](../../../archon_search/cli/ingest.py) line 66, [sync.py](../../../archon_search/cli/sync.py) line 60, and the [jobs_cmd.py](../../../archon_search/cli/jobs_cmd.py) module docstring. A source scan test fails on any remaining `jobs status` → C7, S29.
- **Q20** — *Sort stability: ties in `created_at`.* → Derived: no tiebreak key is added (REST has none and the brief fixes the order as newest first). The sort is stable, `JobStore.list()` returns a copy in insertion order, and the cursor is the last id of the page, so pages do not shift when a job is created (it sorts first) → C1, S14.
- **Q21** — *Does the smoke harness support a second namespace for an end-to-end cross-namespace check?* → Process: no. [conftest.py](../../../tests/smoke/conftest.py) starts one server with one static key; cross-namespace not-found is integration-only (S6, S7).
- **Q22** — *New smoke module or an extension of `test_cli.py`, and the smoke floor.* → Process: a new `tests/smoke/test_jobs.py` (S3, S4 precedent), plus the rewrites of the two existing smoke tests that pin `jobs status`; the floor `_EXPECTED_MIN_PASSED` (77 today) is re-measured after the module lands.
- **Q23** — *The persistence chains in `jobs/store.py`.* → *plan*: the load chain and the save loop are two more hand-written class-to-string chains; deriving them is persistence work outside the brief's "kind map" scope and risks the crash-recovery sets keyed by the same strings, so they stay and a guard test pins their string set to the table (S23). If a later slice wants one table everywhere, it starts from C3.
- **Q24** — *Where do the `.tsp` and `.openapi.yaml` live?* → Process: drafted beside the plan, the HTTP pair in `api-contracts/` (the only place `@typespec/http` resolves, [package.json](./api-contracts/package.json)), moved to `tsp_contract/` at close-out ([CLAUDE.md](../../../CLAUDE.md); the S2–S4 precedent).
- **Q25** — *Docs beyond the brief's list.* → Process: in scope, the pages in *Documentation update*, an ADR 20 Amendment (as S1–S4) and a [BREAKING.md](../../../BREAKING.md) entry with its index row; [CHANGELOG.md](../../../CHANGELOG.md) stays unchanged.
- **Q26** — *Does the layer-boundary allowlist change?* → Lookup: no entry becomes stale. [test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py) lists the `routes_jobs` imports of [_collection_job.py](../../../archon_search/server/_collection_job.py), [routes_collections.py](../../../archon_search/server/routes_collections.py), [routes_graph.py](../../../archon_search/server/routes_graph.py) and [routes_sync.py](../../../archon_search/server/routes_sync.py); what they import (`INTERNAL_ERROR_DETAIL`, `JOB_SUPERSEDED_DETAIL`, `_persist_job_status`, `run_job`) stays in `routes_jobs.py`; the one symbol this slice moves, `_KIND_TYPE_MAP`, has no importer outside that module.
- **Q27** — *Does `jobs_cmd.py` move to the shared helpers (`_error_message`, `_json_payload`) or keep its inline pattern?* → Derived from the sibling commands: it moves, because `--json` needs the shared payload helper and a `422` body needs the shared error formatter; the old raw `resp.text` print goes away → C7.
- **Q28** — *Which existing tests pin removed behaviour?* → Process: [test_jobs_cmd.py](../../../tests/test_jobs_cmd.py) (the `jobs status` tests, the truncated-id test and the footer tests), [test_cli_backup.py](../../../tests/test_cli_backup.py), [test_cli_export.py](../../../tests/test_cli_export.py), [test_routes_jobs.py](../../../tests/test_routes_jobs.py) and the registry; the smoke and docker tests named under Tester. They are rewritten against the new behaviour, not re-pinned; no existing REST test pins a bad filter or cursor, so nothing there is un-pinned.
- **Q29** — *`--json` flag name: `json_flag` or `as_json`?* → Derived from the nearest precedent: `json_flag`, as [route.py](../../../archon_search/cli/route.py) (the option text is `--json` either way) → C7.
- **Q30** — *How are the different cursor failures told apart?* → *plan*: they are not. One text covers every cursor failure (unknown, gone, another namespace's, filtered out): the service cannot and must not tell them apart, which is also what keeps another namespace's job ids undiscoverable → C2, S11.
- **Q31** — *Does `get_job` accept an empty or whitespace id?* → *plan*: no special case: an empty id is not a job, so it is the not-found answer; REST cannot route an empty path segment, MCP passes it to the service → C1, S7.
- **Q32** — *Does the service re-validate the page's namespace after paging?* → *plan*: no; the namespace filter runs before sort, total and cursor, so nothing outside it can enter `items`, `total` or `next_cursor` → C1, S6.
- **Q33** — *Which counts and names change beyond the brief's list?* → Lookup: see Contradictions. 23 → 25 and 19 → 21 in [AGENTS.md](../../../AGENTS.md), [README.md](../../../README.md), [120_services_and_integration_architecture.md](../../Architecture/120_services_and_integration_architecture.md), [520_api_design_and_contracts.md](../../Architecture/520_api_design_and_contracts.md), [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md), [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md), the `create_app` docstring in [mcp.py](../../../archon_search/server/mcp.py), [test_readme_contract.py](../../../tests/test_readme_contract.py) and [test_mcp_slice1_be3.py](../../../tests/integration/test_mcp_slice1_be3.py) (counts, docstrings, header and the two test function names); and the `ServiceErrorKind` count 20 → 21 wherever stated (the 600 page, line 493, is one) → S33.

---

## References

- **Brief:** [05_jobs_get_and_list-brief.md](./05_jobs_get_and_list-brief.md)
