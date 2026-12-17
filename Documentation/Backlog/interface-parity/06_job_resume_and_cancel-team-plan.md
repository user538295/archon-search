---
id: 06-JOBCTL
feature: Job resume and cancel on one shared service across REST, MCP and CLI
brief: 06_job_resume_and_cancel-brief.md
purpose: API clients, MCP agents and operators restart a failed export, import or migration and stop an unwanted job with the same rules and the same outcomes from one JobsService, and a queued job (including a freshly resumed one) can finally be cancelled.
audience: Maintainers of archon-search (and the coding agents that implement this slice without memory of this discussion); the sixth consumer of the service layer built in roadmap S0 and proven in roadmap S1 to S5.
status: done    # draft (open questions remain) → planned → in-progress → done
roles: [frontend, backend, tester]
architecture: clean
---

# 06-JOBCTL · Job resume and cancel on one shared service across REST, MCP and CLI — Team Plan

**Story Points:** 13 — estimated 2026-12-15 with /estimate

**How to read this file**

- **Architecture approach:** Clean Architecture — the default; no override skill was requested. **Layers:** Presentation · Use Cases · Interface Adapters · Entities · Frameworks & Drivers.
- **Deployment boundary and role mapping:** client+server. The CLI is an HTTP-only client of the REST server (ADR 20 rules 3 and 4: the CLI jobs module imports no other `cli/` module except `cli/_helpers`, and nothing from `services/` or `server/`); REST and MCP are server-side adapters in one FastAPI process over one job store. There is no browser frontend, so the **Frontend** role is the **CLI** (Presentation); every other layer, the two server adapters included, is **Backend**. Same mapping as [05_jobs_get_and_list-team-plan.md](./05_jobs_get_and_list-team-plan.md) and [04_route-team-plan.md](./04_route-team-plan.md). The repo has no layer folders: `archon_search/cli/` is Presentation, `archon_search/services/` Use Cases, `archon_search/server/` Interface Adapters, the job model and types ([types.py](../../../archon_search/types.py), [model.py](../../../archon_search/jobs/model.py)) Entities, and the job store ([store.py](../../../archon_search/jobs/store.py)) with its JSON file, the scheduler and the filesystem checkpoint sources Frameworks & Drivers.
- The **Frontend, Backend, and Tester** sections are the **depth view** — each role's scope, grouped by layer.
- **Contracts** are logical and authored as linked `.tsp` files (TypeSpec 1.17.0). Internal seams, the MCP tool seam, the CLI seam and the parity check are core-construct `.tsp` files in [tsp_contract](../../../tsp_contract), each compiled with `--no-emit`; the one HTTP seam, REST `POST /jobs/{job_id}/resume` and `DELETE /jobs/{job_id}`, is a TypeSpec HTTP service in `tsp_contract/` with an emitted `.openapi.yaml` (regenerated through the existing [api-contracts/](./api-contracts) project, the only place `@typespec/http` resolves; the regenerate note is in the `.tsp` header). Placement, checked today: the root [CLAUDE.md](../../../CLAUDE.md) says to save a `.tsp` in `tsp_contract/` when designing; roadmap S2–S5 drafted theirs beside the plan and moved them to `tsp_contract/` at close-out (they are there now; roadmap S1's `01_search-c*.tsp` files were never moved). S6 applies the rule: the eight internal contract files (C1–C4, C6–C9) live in [tsp_contract](../../../tsp_contract) and each compiles there with `tsp compile <file> --no-emit`. The HTTP pair (C5) was drafted in `api-contracts/` (`@typespec/http` resolves from that folder's `node_modules` and `tsp_contract/` has none, so a compile there fails on the import) and moved to `tsp_contract/` by BE-18, as roadmap S2–S5's did, with the regenerate note in its header.
- **File placement:** the brief, this plan and the tasks file live in [this folder](./) beside the [roadmap](./roadmap.md) and the plans 00–05, a deliberate convention of the interface-parity series (the root [CLAUDE.md](../../../CLAUDE.md) says they sit beside the `.tsp` files in `tsp_contract/`, but the roadmap S1–S5 plans never moved either); only the contracts live in `tsp_contract/`.
- **Role tags** (`#frontend-role`, `#backend-role`, `#tester-role`) mark each role-owned section — filter a tag (e.g. in Obsidian) to see one role's whole scope.
- IDs (`S#` scenarios, `C#` contracts, `Q#` questions) are the traceability thread. Vocabulary kept apart on purpose: "roadmap S6" is this slice in the [roadmap](./roadmap.md), "roadmap D#" its decisions, "brief C1–C14" the rules of [Brief 00](./00_service_layer_foundation_brief.md); plan IDs `S#`, `C#`, `Q#` are never those. The brief's seven Open Questions are plan Q1–Q7; Q8 onward are further questions the plan answers or leaves open. The IDs stay stable: a withdrawn item keeps its ID and says so, and new IDs are appended.
- **Tasks** are not in this file — task breakdown is a separate downstream step that consumes this plan.
- **Rule:** change a contract only by team agreement.

---

## Background

An export, import or migration job that fails (for example after a server restart) can be restarted through REST only (an import from its checkpoint), and any job can be stopped through REST only: MCP and the CLI have neither. All of the rules live in two handlers in [routes_jobs.py](../../../archon_search/server/routes_jobs.py) (`resume_job`, `delete_job`), straight against the job store ([store.py](../../../archon_search/jobs/store.py)): the resume order is not found, not a resumable kind, not `FAILED`, source file gone, then one atomic move `FAILED` to `QUEUED`; the cancel order is not found, already terminal (200, unchanged), a sync or description job that is not finished (409), `PENDING` or `RUNNING` to `CANCELLING` (202), `CANCELLING` unchanged (202). The two handlers also carry two defects every new interface would copy: `DELETE` of a `QUEUED` job falls into the final branch and answers `500 {"detail": "Unknown job status: QUEUED"}` — and a resumed job is `QUEUED`, so resume-then-cancel fails on every interface — and the two routes answer errors in different shapes (resume `{"error": …}` with `reason` or `current_status`, cancel `{"detail": …}`).

Slices roadmap S1–S5 built the application layer: services in [services](../../../archon_search/services), the closed error set in [service_error.py](../../../archon_search/services/service_error.py), the builders in [container.py](../../../archon_search/services/container.py) and the shared wire schemas in [schemas.py](../../../archon_search/server/schemas.py). roadmap S5 put `JobsService` there with `list` and `get` ([jobs_service.py](../../../archon_search/services/jobs_service.py)) and the two MCP tools `list_jobs` and `get_job`; this slice adds the two write operations to the same service. Jobs are in memory and in one JSON file; a resumed or cancelled job is a status change on that row, observed by the scheduler ([scheduler.py](../../../archon_search/jobs/scheduler.py)) and by the running task.

---

## Goal

An agent, an operator and an API client resume and cancel the same jobs, with the same rules and the same outcomes, from one `JobsService` code path. `POST /jobs/{id}/resume`, `DELETE /jobs/{id}`, the new MCP tools `resume_job` and `cancel_job`, and the new CLI commands `archon-search jobs resume` and `jobs cancel` return the same job body. The parity registry reports S6 as covered on all three interfaces with no pending waiver, and the field-level parity tables pass with no field waiver.

---

## Scope

### In Scope

- `JobsService.resume` and `JobsService.cancel`, with their own command types, reusing `ServiceError` and the shared wire text. Namespace scoping lives in the service (roadmap D8). No telemetry; the one log line the service writes is the cause of a store write failure (Q12).
- `POST /jobs/{id}/resume` and `DELETE /jobs/{id}` rewritten as adapters.
- Fixes in the shared logic, for every interface: cancel of a `QUEUED` job ends `CANCELLED` instead of `500`; the resume errors (job not found, not a resumable kind, not `FAILED`, source file missing) answer `{"detail": "<text>"}` like cancel and the rest of REST, and the not-`FAILED` text names the current status because the `current_status` key goes away.
- Three more not-cancellable rules, owner decisions Q15 and Q31: cancelling a migration job that is `RUNNING` or `CANCELLING` is refused on every interface with a `409` conflict (`a running migration cannot be cancelled; it cannot stop safely`), because `_migration_task` cannot stop safely; a `QUEUED` migration job still goes straight to `CANCELLED`. The same refusal, with one text per kind (`a running community rebuild cannot be cancelled; it cannot stop safely`, `a running metadata reindex cannot be cancelled; it cannot stop safely`), applies to a community-rebuild and a metadata-reindex job that is not finished, because their tasks never read `CANCELLING` either; both kinds are created `RUNNING` by their route and are never `QUEUED` or `PENDING` on a live store, so no straight-to-`CANCELLED` branch exists for them.
- A resumed export always starts over from an empty temp file, owner decision Q16: no document is written twice after a restart, a resume works after an ordinary failure too, and the export checkpoint no longer blocks a resume (the source-missing `422` applies to imports only). This is a small task-side change in [export_archive.py](../../../archon_search/jobs/export_archive.py) (the writer opens the temp file truncating) with the `_export_task` lifecycle text in [routes_export.py](../../../archon_search/server/routes_export.py); imports and migrations resume as today.
- The "resumable" and "cancellable" job-kind rules move out of the handlers into [model.py](../../../archon_search/jobs/model.py), next to `KIND_FILTER_CLASSES`, with a guard test (Q4).
- New MCP tools `resume_job` and `cancel_job` (27 tools after this slice, 23 without a key store). They are writes: a client disconnect never cancels them. They register whether or not other features are configured and read the namespace from the caller's key. The `cancel_job` description warns that cancelling an import leaves the batches written so far in place and that a `CANCELLED` job cannot be resumed.
- New CLI commands `jobs resume` and `jobs cancel`, built on the shared CLI helpers and the `--json` convention, with `--wait` and `--timeout`.
- Parity registry row (service method set; MCP and CLI claims replace the two S6 pending waivers), field-level mapping, adapter-thinness test extended to resume and cancel, characterization tests for the REST behaviour that stays, both OpenAPI snapshots regenerated, the docs under *Documentation update*, the 27-tool count in every test that pins it, a [BREAKING.md](../../../BREAKING.md) entry per change surface, and a smoke run through the real server on all three interfaces that fails a job, resumes it, cancels it and reads the result.

### Out of Scope

- Resume of ingest, reindex or other job kinds: only export, import and migration jobs can restart; other kinds keep answering `409` (not resumable). A new feature, not a parity gap.
- Making sync and description jobs cancellable: nothing can interrupt them; unchanged.
- Rolling back what a cancelled job wrote (a cancelled import keeps its partial collection): unchanged, documented in the tool text and the manual.
- Resuming a `CANCELLED` job: unchanged (only `FAILED` resumes).
- A confirmation prompt or `--yes` on `jobs cancel`: the 36-character id makes a typo unlikely, and the CLI has no such prompt for other job commands.
- A blocking "wait for the job" call on MCP or REST: agents poll `get_job`; `--wait` stays a CLI loop over `GET /jobs/{id}`.
- Admin gating of resume and cancel: any key of the owning namespace can do both today; unchanged.
- The validation-error echo of the request body for every route (roadmap X1) and any REST error-shape change beyond resume.
- Making a running migration, community rebuild or metadata reindex stoppable, or any change to `_migration_task` or those two tasks (Q15, Q31: the cancel is refused instead), and any change to how an import or a migration resumes.

---

## Acceptance criteria

- A `FAILED` job resumed through `POST /jobs/{id}/resume`, the MCP `resume_job` tool and `archon-search jobs resume --json` (one job per interface, as S1) returns the same body shape field for field, status `QUEUED`; likewise a cancel of one job per interface in the same state through `DELETE /jobs/{id}`, `cancel_job` and `jobs cancel --json` (S1, S14, S15). A second resume of the same id answers the not-`FAILED` conflict, so one id never gets the same resume body twice.
- A job in another namespace is "not found" on all three, with the same text (S7, S19). A sync or description job that is not finished answers its conflict on all three (S18). A resumed job (`QUEUED`) can be cancelled and ends `CANCELLED` on all three (S16).
- Cancelling a `RUNNING` or `CANCELLING` migration job is refused with the conflict `a running migration cannot be cancelled; it cannot stop safely` on all three interfaces (S25); a `QUEUED` one still ends `CANCELLED` (S15). A community-rebuild or metadata-reindex job that is not finished is refused the same way, with its own text (S54).
- A resumed export, after an ordinary failure or after a restart, produces an archive holding each document exactly once; a failed export can always be resumed, and the source-missing error is for imports only (S2, S4, S51).
- Every resume error on REST is `{"detail": "<text>"}`; the not-`FAILED` text names the current status (S6, S11).
- `jobs cancel` on a finished job exits 0 and prints the final status (`Job <id> already <STATUS>.` and then the job detail for `DONE`, `FAILED` and `FAILED_EXPIRED`; the detail alone for `CANCELLED`); it never prompts (S33).
- The MCP tool count is 27, and 23 without a key store, everywhere it is stated (S27, S45); [BREAKING.md](../../../BREAKING.md) records the new tools, the new commands and the four REST changes (S46); the parity registry marks S6 covered on all three with no pending waiver and the field tables pass with no field waiver (S38, S39); the default suite, `uvx ruff@0.17.3 check .` and the 85% coverage gate pass.
- A store write failure on either call leaves the job in its old status and answers the fixed text `internal error` on every interface, with the cause only in the log (S10, S22).
- Jobs resume and cancel enqueue no telemetry (S48).

---

## What does NOT change

- The REST success wire: `JobResponse` (the 18 fields, their names, order and defaults), `202` for a resume and for a cancel that starts stopping a job, `200` and the unchanged body for a job already terminal, the handler function names `resume_job` and `delete_job`, the `404` text `Job not found` for an unknown id and for another namespace's job, the two conflict texts for sync and description jobs, the `401` for an unauthenticated call.
- The check order of both operations (see C1), and the resumable kinds (export, import, migration); a terminal job of any kind, a migration, community-rebuild or metadata-reindex job included, is still returned unchanged before the not-cancellable rules run.
- `cancel_requested` and `cancelled_before_start` stay off the wire; resume does not clear `error`, `progress`, `result` or either flag (Q10).
- The job store: no field, file format or migration (see *Data*); `JobStore.transition` is the one compare-and-set both operations use, with its rollback on a failed write.
- The tasks, except the export temp file: `_import_task` ([routes_export.py](../../../archon_search/server/routes_export.py)), `_migration_task` ([routes_collections.py](../../../archon_search/server/routes_collections.py)), the scheduler, the maintenance loop and the load-time crash recovery are untouched, and the import and migration resume rules are as today (Q15, Q16). `_export_task` keeps its flow; its only change is that its temp file starts empty (Q16).
- `jobs list`, `jobs show`, `list_jobs`, `get_job`, `export_collection`, `import_collection` and their wire; `_poll_job_to_end`, `_poll_job` and the exit codes of every other command that waits.
- Admin gating: none, as today.

---

## Known limitations / accepted trade-offs

- **A running community rebuild or metadata reindex cannot be stopped either (owner decision Q31).** Their tasks ([routes_graph.py](../../../archon_search/server/routes_graph.py), [routes_collections.py](../../../archon_search/server/routes_collections.py)) never read `CANCELLING`, so the cancel is refused with `409` instead of the `202 CANCELLING` they answered before, and the job must run to its end. Both jobs are created `RUNNING` and are never `QUEUED` on a live store, so unlike a migration they have no cancellable state at all until they finish.
- **A running migration cannot be stopped.** `_migration_task` in [routes_collections.py](../../../archon_search/server/routes_collections.py) never reads `CANCELLING`, so the cancel is refused (owner decision Q15, `409`) instead of being accepted and ignored; the job must run to its end. A migration job is created `RUNNING` and is `QUEUED` only after a resume, so in practice the one migration cancel that works is the resume-then-cancel of a waiting job.
- **A resumed export starts over.** Its progress and temp file restart from zero (owner decision Q16), so the work already done is done again; the export's `progress` is informational, not a checkpoint. An import still continues after the lines it consumed; a resumed migration starts over too (`_migration_task` never continued from its checkpoint, and its rewrite is idempotent), as it always did.
- **`CANCELLING` takes time.** The job keeps writing until its task checks the flag (an export after each document, an import after each checkpoint batch); the cancel call returns at once and the caller polls. `jobs cancel --wait` can run as long as the task takes to notice, up to the `--timeout` (default 600 s).
- **An export notices a cancel only after each written document.** `_export_task` reads `CANCELLING` inside its document loop ([routes_export.py](../../../archon_search/server/routes_export.py)); a cancel that lands while it is reading nothing yet, while it packages the archive, or on an empty collection (no document is written) is never read and the export ends `DONE`. Task behaviour, unchanged; the caller sees it through the final status.
- **A job still active after two compare-and-set misses is returned as it is.** The bounded retry (Q11) ends with the re-read job; if another writer left it `RUNNING`, REST answers `200` and `jobs cancel` exits 0 though nothing was cancelled, and only the body's status says so. In-process it cannot happen (no `await` between read and write); the bound is a defence against another writer.
- **Cancelling a resumed import can reopen the name for a new import (S52).** A `FAILED` import that stopped in its `ingesting` phase keeps its collection claim and phase; resumed and cancelled while `QUEUED`, it ends `CANCELLED` with both, so `is_ingesting_cancel_leftover` ([routes_export.py](../../../archon_search/server/routes_export.py)) is true for the partial collection. A new `POST /import` or `import_collection` of that name without `force_overwrite` then answers `202` and its job fails with the documented `already exists` error, instead of the `409` `collection_exists`. The partial collection is never overwritten; this is the cancelled-mid-`ingesting` rule applied to a cancel that used to be impossible, noted in the manual and [BREAKING.md](../../../BREAKING.md).
- **A `QUEUED` export cancelled after a restart leaves its temp file on disk (S53).** The cancel settles the job without running a task, so `writer.cleanup()` never runs and the partial `.export-<id>.jsonl.tmp` (document text and vectors) stays, as it does today for any restart-failed export that is never resumed; after Q16 nothing reads it again. Accepted: the service stays free of filesystem deletes (it only checks an import archive), and the leak is documented in the manual; no owner decision is needed.
- **A cancel does not undo.** A cancelled import keeps the batches already written (and a `--force-overwrite` import already dropped the original); a cancel that lands during the final warm-up leaves a complete collection. A `CANCELLED` job cannot be resumed.
- **A job that fails while it is `CANCELLING` ends `FAILED`, not `CANCELLED`** (the task writes `FAILED` in its error branches), stays resumable and keeps `cancel_requested`. Task behaviour, unchanged.
- **Stale fields survive a resume.** The resumed `QUEUED` job still shows the old `error` text (for example `process_restart`), and that text can stay on the job after it ends `DONE`: no task clears `error` on success ([routes_export.py](../../../archon_search/server/routes_export.py) writes only `status` and `result` on `DONE`, and the migration task likewise); resume changes the status only (Q10).
- **A repeat cancel of a `CANCELLED` job and a fresh cancel of a `QUEUED` job look the same on REST and in the CLI** (`200`, status `CANCELLED`); the CLI therefore prints the `Job <id> already <STATUS>.` line (then the job detail) only for `DONE`, `FAILED` and `FAILED_EXPIRED`, and the job detail alone for `CANCELLED` (Q30).
- **Four behaviours change on REST and go into [BREAKING.md](../../../BREAKING.md):** the resume error body shape (and the removed `error`, `reason` and `current_status` keys), `DELETE` of a `QUEUED` job (a `500` becomes a `200`), `DELETE` of a `RUNNING` or `CANCELLING` migration job and of an unfinished community-rebuild or metadata-reindex job (a `202` becomes a `409`), and the resume of a failed export (a `422` for a gone temp file becomes a `202`; the run starts over); both OpenAPI snapshots change.
- **The tool-count pins are hard-coded in every slice.** The literals are edited once more (five test files and the expected tool-name list of one of them, Q24); deriving them is a follow-up outside this slice.
- **[mcp.py](../../../archon_search/server/mcp.py) grows by two tools** inside the `create_app` closure, as the earlier tools do; splitting the file is out of scope.
- **The service now touches the filesystem** (the source-file check): the same `Path.exists()` calls the handler makes today, synchronous inside a synchronous service, which keeps the read-check-transition sequence free of `await` (Q8).

---

## Approach & architecture

Clean Architecture, applied to a repo with no layer folders: `archon_search/services/` is the **Use Cases** home. `JobsService` gains `resume` and `cancel`, which run the brief's rules once and raise `ServiceError` for every failure; both are plain synchronous methods over the one collaborator the service already holds, the job store. REST and MCP shrink to turning transport input into a command and the returned job into a response through the one shared render; the CLI stays an HTTP client of REST. Which job classes may be resumed and which may not be cancelled live in [jobs/model.py](../../../archon_search/jobs/model.py) beside the kind table, so a new job class cannot be forgotten. Five new `ServiceErrorKind` members carry the resume and cancel failures, one of them for a store write failure because `INTERNAL` has the fixed text "search failed". The CLI gets two commands on the existing `jobs` group; no [main.py](../../../archon_search/cli/main.py) change is needed.

### Architecture

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  CLIJOBS["cli/jobs_cmd.py *(mod)*"]
  CLICMDS["jobs resume and jobs cancel commands *(new)*"]
  ROUTES["server/routes_jobs.py resume_job and delete_job *(mod)*"]
  MCP["server/mcp.py *(mod)*"]
  TOOLS["MCP tools resume_job and cancel_job *(new)*"]
  SVC["services/jobs_service.py JobsService resume and cancel *(mod)*"]
  CMD["JobsResumeCommand and JobsCancelCommand *(new)*"]
  ERR["services/service_error.py five new kinds *(mod)*"]
  TABLES["other REST error tables: routes_search, routes_search_with_context, routes_explain, routes_route *(mod)*"]
  MODEL["jobs/model.py resumable and not-cancellable rules *(mod)*"]
  EXPORT["jobs/export_archive.py ExportArchiveWriter starts from an empty temp file *(mod)*"]
  EXPTASK["server/routes_export.py _export_task lifecycle *(mod)*"]
  PARITY["tests/parity/registry.py, field_registry.py *(mod)*"]

  CLIJOBS --> CLICMDS
  CLICMDS --> ROUTES
  ROUTES --> SVC
  MCP --> TOOLS
  TOOLS --> SVC
  SVC --> CMD
  SVC --> ERR
  SVC --> MODEL
  EXPTASK --> EXPORT
  ROUTES --> ERR
  TABLES --> ERR
  PARITY --> ROUTES
  PARITY --> MCP
  PARITY --> CLIJOBS

  class CLICMDS newNode;
  class TOOLS newNode;
  class CMD newNode;
  class CLIJOBS modNode;
  class ROUTES modNode;
  class MCP modNode;
  class SVC modNode;
  class ERR modNode;
  class TABLES modNode;
  class MODEL modNode;
  class EXPORT modNode;
  class EXPTASK modNode;
  class PARITY modNode;
```

*Scope limited to changed nodes only: the full component set has 39 nodes and the one-hop expansion also exceeds 15. Unchanged neighbours ([cli/_helpers.py](../../../archon_search/cli/_helpers.py), [cli/main.py](../../../archon_search/cli/main.py), [server/schemas.py](../../../archon_search/server/schemas.py) and its render, [services/container.py](../../../archon_search/services/container.py), [services/authz.py](../../../archon_search/services/authz.py), [jobs/store.py](../../../archon_search/jobs/store.py) with its JSON file, [jobs/scheduler.py](../../../archon_search/jobs/scheduler.py), the maintenance loop, the export temp file and import archive, and the tasks) are in the layer map below; the four other REST error tables and the two parity files are drawn as one node each.*

| Component | Change | Why |
|-----------|--------|-----|
| `JobsService` ([jobs_service.py](../../../archon_search/services/jobs_service.py)) | modified | Gains `resume` and `cancel`: the rule orders of C1, namespace scoping, the source-file check, the store transitions, the bounded cancel retry and the translation of a store write failure; module docstring ("list and get", "logs nothing") updated |
| `JobsResumeCommand`, `JobsCancelCommand` ([jobs_command.py](../../../archon_search/services/jobs_command.py)) | new | Transport-free commands (the job id), each with its own normaliser, next to `JobsGetCommand` |
| [service_error.py](../../../archon_search/services/service_error.py) | modified | Five new kinds (21 to 26) with wire codes, REST statuses and texts (C2); the shared wire text constants for the sync, description and internal-error texts move here from the route module (`SYNC_JOB_NOT_CANCELLABLE_DETAIL`, `DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL`, `REST_INTERNAL_ERROR_DETAIL`) |
| [model.py](../../../archon_search/jobs/model.py) | modified | Hosts the resumable class set and the not-cancellable rules (sync and description while not finished; migration while `RUNNING` or `CANCELLING`) beside `KIND_FILTER_CLASSES`, with the guard test (C3, Q4); module docstring and `__all__` follow |
| [export_archive.py](../../../archon_search/jobs/export_archive.py) | modified | `ExportArchiveWriter` opens its temp file truncating instead of appending, so every export run starts from an empty file and an archive holds each document once (Q16) |
| [routes_export.py](../../../archon_search/server/routes_export.py) `_export_task` | modified | Lifecycle text and tests state that a run, fresh or resumed, starts from an empty temp file; progress already restarts at zero in its first step (nothing else changes; `_import_task` is untouched) |
| [routes_jobs.py](../../../archon_search/server/routes_jobs.py) | modified | `resume_job` and `delete_job` rewritten as adapters (caller from `caller_identity`, service call, status derived from the returned job, render through `render_job_outcome`); `_error_response` gains five real rows; the two not-cancellable constants and the sets `_ACTIVE_STATUSES` and `_TERMINAL_STATUSES` leave the handlers; the DELETE `responses` descriptions updated |
| Four other REST error tables ([routes_search.py](../../../archon_search/server/routes_search.py), [routes_search_with_context.py](../../../archon_search/server/routes_search_with_context.py), [routes_explain.py](../../../archon_search/server/routes_explain.py), [routes_route.py](../../../archon_search/server/routes_route.py)) | modified | Each is closed with `assert_never`, so each gains five unreachable rows |
| [mcp.py](../../../archon_search/server/mcp.py) | modified | Registers `resume_job` and `cancel_job` before the key-store gate on the shared lazy service, with annotations (Q6) and schema-validation guards; docstring counts 21 to 23 base tools; the comments at the disconnect-cancel set and the service builder name the new tools |
| MCP tools `resume_job` and `cancel_job` | new | Adapters over the service; descriptions carry the polling guidance and the cancel warnings; writes, so not on the disconnect-cancel list |
| [jobs_cmd.py](../../../archon_search/cli/jobs_cmd.py) | modified | Gains the two commands (`jobs resume`, `jobs cancel`) with `--wait`, `--timeout`, `--json`; module docstring lists four commands |
| [registry.py](../../../tests/parity/registry.py), [field_registry.py](../../../tests/parity/field_registry.py) | modified | S6 row claims all three interfaces; request and response tables for the two operations (C9) |

**Layer map (and role mapping)**

| Layer | Role | Components |
|-------|------|-----------|
| Presentation | **Frontend** | [jobs_cmd.py](../../../archon_search/cli/jobs_cmd.py) (`jobs resume`, `jobs cancel` added), [_helpers.py](../../../archon_search/cli/_helpers.py) (unchanged), [main.py](../../../archon_search/cli/main.py) (unchanged) |
| Use Cases | Backend | `JobsService` (two methods added), the two command types, [service_error.py](../../../archon_search/services/service_error.py), [container.py](../../../archon_search/services/container.py) (unchanged), [authz.py](../../../archon_search/services/authz.py) (unchanged) |
| Interface Adapters | Backend | [routes_jobs.py](../../../archon_search/server/routes_jobs.py), [mcp.py](../../../archon_search/server/mcp.py) and the two tools, the four other REST error tables, [schemas.py](../../../archon_search/server/schemas.py) (render unchanged), [app.py](../../../archon_search/server/app.py) (unchanged) |
| Entities | Backend | [types.py](../../../archon_search/types.py) (`JobStatus`, `IngestJob` and its subclasses; unchanged), [model.py](../../../archon_search/jobs/model.py) (the two class sets added) |
| Frameworks & Drivers | Backend | [store.py](../../../archon_search/jobs/store.py) `JobStore` and the jobs JSON file (unchanged), [scheduler.py](../../../archon_search/jobs/scheduler.py) (unchanged), the export temp file ([export_archive.py](../../../archon_search/jobs/export_archive.py) modified) and import archive on disk, the parity registries, the OpenAPI snapshots |

**What changes**

- `JobsService` gains `resume` and `cancel`; the rules leave [routes_jobs.py](../../../archon_search/server/routes_jobs.py) and exist once. The cancel path gains the `QUEUED` branch (straight to `CANCELLED`) and the bounded retry that handles a scheduler promotion between the read and the cancel.
- The resumable class set and the not-cancellable rules (sync, description, community rebuild and metadata reindex while not finished; running or cancelling migration) live in [jobs/model.py](../../../archon_search/jobs/model.py); a guard test fails when a job class is left unclassified.
- `POST /jobs/{id}/resume` and `DELETE /jobs/{id}` become adapters; every resume error is `{"detail": text}`; `DELETE` answers `200` for a `QUEUED` job settled to `CANCELLED` and `202` only when the job is or becomes `CANCELLING`.
- Five new service error kinds join the closed set, with a row in all five REST tables and fixed or constant texts. Cancel refuses a running or cancelling migration and an unfinished community-rebuild or metadata-reindex job (three more texts of `job_not_cancellable`); resume of an export no longer checks a file.
- `ExportArchiveWriter` starts every export run from an empty temp file, so a resumed export starts over without duplicate documents.
- MCP gains `resume_job` and `cancel_job` (the first tools with annotations); the tool count becomes 27 and 23.
- The CLI gains `jobs resume` and `jobs cancel`; both accept `200` and `202`; `jobs cancel` exits 0 for every success (a refused cancel of a sync, description, migration, community-rebuild or metadata-reindex job answers `409` and exits 1).
- The parity registry, the field-level tables and the adapter-thinness test cover the two operations.

**Key decisions (from the brief)**

- **Build `resume` and `cancel` in `JobsService`, not adapter-local store calls** (principle 1 and the Definition of Done; roadmap S16–S24 rely on it).
- **Cancel of a `QUEUED` job goes straight to `CANCELLED`**, at the cost of a REST behaviour change in [BREAKING.md](../../../BREAKING.md).
- **Unify REST resume errors on `{"detail": …}`** (owner decision, 2026-12-15), at the cost of a break for clients that read `error` or `current_status`.
- **CLI `--wait` on both commands**, reusing the `jobs show --wait` loop.
- **No cancel prompt; cancel of a finished job exits 0** (owner decisions, 2026-12-15).
- **Tools named `resume_job` and `cancel_job`**, matching `list_jobs` and `get_job`.
- **Owner decisions 2026-12-15 (Q15, Q16, Q31):** a running migration cannot be cancelled (refused, `409`; Q31 extends it to an unfinished community rebuild and metadata reindex); a resumed export always starts over from a clean temp file.
- **Everything else follows REST** (roadmap D5): same rules, same texts for the sync and description conflicts.

### Actors & Use Cases

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  AGENT["MCP agent"]
  OPER["Operator, CLI user"]
  CLIENT["REST API client"]
  SCHED["Scheduler"]
  UCRESMCP(["Resume a failed job via MCP resume_job *(new)*"])
  UCCANMCP(["Cancel a job via MCP cancel_job *(new)*"])
  UCRESCLI(["Resume a failed job via jobs resume *(new)*"])
  UCCANCLI(["Cancel a job via jobs cancel *(new)*"])
  UCWAIT(["Wait for the job to settle with --wait *(new)*"])
  UCRESREST(["Resume a failed job via REST *(mod)*"])
  UCCANREST(["Cancel a job via REST *(mod)*"])
  UCQUEUED(["Cancel a queued job straight to CANCELLED *(new)*"])
  UCGET(["Get a job via get_job, jobs show or GET /jobs/id"])
  UCPROMOTE(["Promote a queued job to RUNNING"])

  AGENT --> UCRESMCP
  AGENT --> UCCANMCP
  AGENT --> UCGET
  OPER --> UCRESCLI
  OPER --> UCCANCLI
  OPER --> UCGET
  CLIENT --> UCRESREST
  CLIENT --> UCCANREST
  UCRESCLI --> UCWAIT
  UCCANCLI --> UCWAIT
  UCCANMCP --> UCQUEUED
  UCCANCLI --> UCQUEUED
  UCCANREST --> UCQUEUED
  SCHED --> UCPROMOTE

  class UCRESMCP newNode;
  class UCCANMCP newNode;
  class UCRESCLI newNode;
  class UCCANCLI newNode;
  class UCWAIT newNode;
  class UCQUEUED newNode;
  class UCRESREST modNode;
  class UCCANREST modNode;
```

*Context only: "Get a job" is unchanged (roadmap S5) and is how every caller follows a job after resume or cancel; "Promote a queued job" is the scheduler's existing step, whose race with a cancel the service handles (S20). The job store is a driver, not a person: it appears in the layer map, not here. "Resume a failed job via REST" changes its error shape; "Cancel a job via REST" gains the `QUEUED` case.*

### Flows

#### User Flow

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  FAIL["A job ends FAILED, or the caller started the wrong job"]
  SHOW["Read the job: get_job, jobs show or GET /jobs/id"]
  WHICH{"Restart it or stop it?"}
  RESUME["Resume: resume_job, jobs resume or POST resume *(new)*"]
  CANCEL["Cancel: cancel_job, jobs cancel or DELETE *(new)*"]
  QUEUED["Job is QUEUED, the scheduler starts it from its checkpoint"]
  CANQ{"Job status?"}
  SETTLED["QUEUED: CANCELLED at once *(new)*"]
  STOPPING["PENDING or RUNNING: CANCELLING, settles when the task stops"]
  REFUSED["Sync, description or running migration: refused with a conflict *(new)*"]
  DONEAGAIN["Already finished: returned unchanged, exit 0"]
  ERRS["Error with a detail text: not found, not resumable, not FAILED, source missing, not cancellable *(mod)*"]
  POLL["Poll get_job, or --wait on the command *(new)*"]
  FINAL["Final status: DONE, FAILED, CANCELLED"]

  FAIL --> SHOW
  SHOW --> WHICH
  WHICH -- restart --> RESUME
  WHICH -- stop --> CANCEL
  RESUME --> QUEUED
  RESUME -.-> ERRS
  QUEUED --> POLL
  QUEUED -- "changed my mind" --> CANCEL
  CANCEL --> CANQ
  CANCEL -.-> ERRS
  CANQ -- QUEUED --> SETTLED
  CANQ -- "PENDING, RUNNING" --> STOPPING
  CANQ -- finished --> DONEAGAIN
  CANQ -- "sync, description, running migration" --> REFUSED
  STOPPING --> POLL
  POLL --> FINAL

  class RESUME newNode;
  class CANCEL newNode;
  class SETTLED newNode;
  class REFUSED newNode;
  class POLL newNode;
  class ERRS modNode;
```

#### Data Flow

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;

  CLI["CLI jobs resume and jobs cancel *(new)*"]
  ROUTES["routes_jobs.py *(mod)*"]
  TOOLS["MCP tools resume_job and cancel_job *(new)*"]
  SVC["JobsService resume and cancel *(mod)*"]
  STORE["JobStore and jobs file"]
  DISK["import archive; export temp file, emptied when a run starts"]
  RENDER["render_job_outcome"]
  SCHED["JobScheduler"]
  TASK["running task"]

  CLI -- "HTTP POST resume, DELETE" --> ROUTES
  ROUTES -- "command and caller" --> SVC
  TOOLS -- "command and caller" --> SVC
  SVC -- "read the job" --> STORE
  SVC -- "import archive exists?" --> DISK
  SVC -- "transition: FAILED to QUEUED, ACTIVE to CANCELLING, QUEUED to CANCELLED" --> STORE
  SVC -- "domain job" --> ROUTES
  SVC -- "domain job" --> TOOLS
  ROUTES -- "domain job" --> RENDER
  TOOLS -- "domain job" --> RENDER
  RENDER -- "JobResponse JSON" --> ROUTES
  RENDER -- "same JSON" --> TOOLS
  SCHED -- "list QUEUED, promote to RUNNING" --> STORE
  TASK -- "checks CANCELLING, writes CANCELLED" --> STORE

  class CLI newNode;
  class TOOLS newNode;
  class ROUTES modNode;
  class SVC modNode;
```

#### Sequence

```mermaid
sequenceDiagram
  participant AG as MCP agent
  participant TL as MCP tool cancel_job
  participant SV as JobsService
  participant ST as JobStore
  participant RD as render_job_outcome

  AG->>TL: cancel_job with job_id
  TL->>TL: resolve caller identity, guard missing job store
  TL->>SV: cancel command and caller
  SV->>ST: get the job
  ST-->>SV: job, or none
  alt unknown id or another namespace
    SV-->>TL: ServiceError job not found
    TL-->>AG: error Job not found, code not_found
  else job is finished
    SV-->>TL: the job, unchanged
  else sync or description job not finished, or a migration job RUNNING or CANCELLING
    SV-->>TL: ServiceError not cancellable
    TL-->>AG: error with the conflict text, code job_not_cancellable
  else PENDING, RUNNING or QUEUED
    SV->>ST: transition to CANCELLING, or to CANCELLED for QUEUED
    alt the store write fails
      ST-->>SV: write error, status restored
      SV->>SV: log the cause
      SV-->>TL: ServiceError store write failed
      TL-->>AG: error internal error, code internal_error
    else status changed meanwhile, for example promoted to RUNNING
      ST-->>SV: no match
      SV->>ST: re-read and apply the rules once more to the new status
      ST-->>SV: job after the second attempt
    else moved
      ST-->>SV: the updated job
    end
  end
  SV-->>TL: the job
  TL->>RD: render
  RD-->>TL: JobResponse as JSON
  TL-->>AG: same body as DELETE /jobs/id
```

### Prior decisions

| Decision | Rationale | Constraint |
|----------|-----------|------------|
| [ADR 20](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md): `archon_search/services/` owns each feature once; REST and MCP are adapters, the CLI is an HTTP client of REST; boundaries are enforced by tests | One implementation per feature (roadmap principle 1); stop REST, MCP and CLI drifting; make dependency direction checked | Resume and cancel move out of [routes_jobs.py](../../../archon_search/server/routes_jobs.py) into `JobsService`; the service imports no `fastapi`, `fastmcp`, `click`, `httpx`, `uvicorn` and takes no request or `HTTPException` object; REST and MCP are thin ([test_adapter_thinness.py](../../../tests/test_adapter_thinness.py) extended); no store write in MCP or the CLI; the CLI jobs commands import only `cli/_helpers`; the new MCP tools and CLI commands are claimed in [registry.py](../../../tests/parity/registry.py) (the S6 row's two pending waivers become claims; the `service_method` string is pinned by [test_parity.py](../../../tests/parity/test_parity.py)); any `routes_jobs` edge the move resolves is deleted from the ratcheting allowlist in [test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py) (the list only shrinks; a stale entry fails the test) |
| ADR 20 Amendments (roadmap S1–S5): `ServiceError` over a closed `ServiceErrorKind` set; the detail is fixed and never built from an exception (the cause rides on `__cause__`); a per-adapter exhaustive error table closed with `assert_never`; MCP has no per-kind branch; builders in [container.py](../../../archon_search/services/container.py); jobs commands with their own normalisers, one render in [schemas.py](../../../archon_search/server/schemas.py), vocabulary in [jobs/model.py](../../../archon_search/jobs/model.py) placed so a new job class cannot be forgotten; no telemetry for jobs | One error vocabulary and one place for wire text; one render for every interface | Each new kind needs a code, a fixed or caller text, and a row in all five REST tables; the resume and cancel kind rules sit in [jobs/model.py](../../../archon_search/jobs/model.py) next to `KIND_FILTER_CLASSES`; MCP wraps the render in `except ValidationError` with a fixed `<tool> response failed schema validation` text; extend the `JOBS_*` field tables; append a dated S6 entry to ADR 20's Amendments (append-only) |
| [ADR 06](../../ADRs/06_durable_state_writes_via_fsync.md): durable writes go through `_durable_io`; a store `OSError` is caught narrowly and answered as `500 {"detail": "internal error"}` | Crash-safe state | A write failure on resume or cancel leaves the status unchanged and answers the sanitized `internal error`; because services may not import `fastapi`, the persist-failure mapping moves into the service and catches any exception the store write raises, not only `OSError` (the handlers catch `Exception` today, and `JOB_WRITE_FAILURES` in [_job_store_faults.py](../../../tests/_job_store_faults.py) pins a `TypeError` to the same `500`) (new kind `job_store_write_failed`) while REST keeps the `500` envelope; the status check and the move are one compare-and-set in the store (callers are serialised by the one event loop); no raw durable writes in new code ([test_no_raw_durable_writes.py](../../../tests/test_no_raw_durable_writes.py)) |
| [ADR 09](../../ADRs/09_mcp_http_mount_and_namespace_propagation.md) (partly superseded) and [ADR 17](../../ADRs/17_mcp_namespace_via_public_get_http_request.md): MCP mounted at `/mcp` in the same process; the namespace is resolved per call through the public `get_http_request`; a missing identity fails closed | Namespace is the isolation boundary | `resume_job` and `cancel_job` resolve the caller through `_get_request_identity()`, never from an argument; MCP shares the very job store REST reads ([app.py](../../../archon_search/server/app.py) passes `app.state.job_store` to the MCP app); `get_http_request` stays a module attribute of [mcp.py](../../../archon_search/server/mcp.py) |
| [ADR 19](../../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md) amendment (cancellation and sessions): disconnect cancels `/search` and `/explain` and the MCP search tools only | Abandoned reads should stop their provider calls | The two routes and the two tools are writes: neither is added to `CancelOnDisconnectMiddleware` paths nor to `SEARCH_TOOL_NAMES` in [mcp.py](../../../archon_search/server/mcp.py), so a client disconnect never cancels them |
| [ADR 01](../../ADRs/01_lancedb_as_local_vector_store.md): single-process, file-backed state | No multi-process coordination needed | Informs only: the resume and cancel races are within one process (one event loop, one store), so the compare-and-set and a bounded retry suffice |

### Contradictions

**Code vs. docs**

- [90_export_import.md](../../UserManual/90_export_import.md) lines 148 and 153 call export and import "checkpointed, resumable jobs" and say a resumed export "re-opens its tmp file"; the code does not: `_export_task` re-streams the whole collection into a temp file that [export_archive.py](../../../archon_search/jobs/export_archive.py) opens in append mode, and a normal failure deletes it, so a normally failed export with a checkpoint cannot be resumed (`422`) and a temp file a restart kept would receive every document again. Resolved by owner decision Q16 (2026-12-15): the code changes so a resumed export starts over from an empty temp file, and the doc is rewritten to say that. Owner: **doc needs updating** (and the Q16 code change, S51).
- [routes_jobs.py](../../../archon_search/server/routes_jobs.py) declares `ErrorDetail` for the resume `404`, `409` and `422` responses, but the handler answers `{"error": …}` bodies (the OpenAPI declaration never matched the wire). The code is the issue and this slice fixes it. Owner: **code is the issue** (fixed by S6; the snapshots need no resume change, only the two DELETE descriptions).
- [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) line 285 (`{"error": "job_not_resumable"}`), [140_error_handling_strategy.md](../../Architecture/140_error_handling_strategy.md) line 79 (`resume_job` answers `{"error": "not_found"}`), [100_jobs_and_async_operations.md](../../UserManual/100_jobs_and_async_operations.md) lines 132 and 164–168 (the `QUEUED` `500`, "resume is REST-only", "cancel and resume stay REST-only"), [06_error_handling.md](../../DeveloperGuide/06_error_handling.md) line 169 (`QUEUED` → `500`), [520_api_design_and_contracts.md](../../Architecture/520_api_design_and_contracts.md) line 46 and [00_index.md](../../UserManual/00_index.md) line 40 ("REST-only") and [530_technical_debt_refactoring_roadmap.md](../../Architecture/530_technical_debt_refactoring_roadmap.md) API-3 (line 28) are accurate today and become false at cutover. Owner: **doc needs updating** (new feature; see *Documentation update*).

**Brief vs. reality** (each is answered in the question it points to, the owner being `open question` as the skill requires; Q15, Q16 and Q31 by owner decision of 2026-12-15, the rest in this plan)

- **A cancelled running migration never reaches `CANCELLED`** (the brief's Core Flow says an active job "settles to `CANCELLED` when its task stops"). Verified: `_migration_task` in [routes_collections.py](../../../archon_search/server/routes_collections.py) has no `CANCELLING` check; the job ends `DONE` or `FAILED`. Resolved by owner decision Q15 (2026-12-15, option B): cancelling a `RUNNING` or `CANCELLING` migration is refused with a `409`; the brief's list of not-cancellable jobs (sync and description) gains it. The community-rebuild and metadata-reindex tasks behave the same way (no `CANCELLING` check, route-run, never `QUEUED`), so owner decision Q31 (2026-12-15, option B) refuses an unfinished cancel of those two kinds too. Owner: open question → Q15, Q31 (decided).
- **"Resume restarts the job from its checkpoint" holds for an import, not for an export** (verified in [routes_export.py](../../../archon_search/server/routes_export.py) and [export_archive.py](../../../archon_search/jobs/export_archive.py)). Resolved by owner decision Q16 (2026-12-15, option C): a resumed export starts over from an empty temp file, so the brief's source-missing `422` for an export whose temp file is gone disappears and `source_not_found` is for imports only. Owner: open question → Q16 (decided).
- **A resumed migration does not continue from its checkpoint either** (the brief's Core Flow 2 said an import and a migration continue from their checkpoint). Verified: `_migration_task` always restarts the rewrite from zero and keeps `progress` for observability only ([test_migrate_rewrite_dispatch_e2e.py](../../../tests/integration/test_migrate_rewrite_dispatch_e2e.py), `test_migration_job_resume_from_failed_state_reaches_done`); only an import continues. The rewrite is idempotent, so nothing changes in the code; the brief sentence is corrected. Owner: **doc needs updating** (the brief and the resume wording of every page that says a migration continues).
- **The owner decisions supersede three statements of the brief** (Core Flow 2 and the "Resume with the file gone" edge case name the export temp file; Core Flow 3 and Out of Scope list only sync and description as not cancellable); the brief now carries both decisions in Core Flow 2 to 4, Key Decisions, Edge Cases and Acceptance.
- **`ServiceErrorKind.INTERNAL` has the fixed text "search failed"**, wrong for a jobs store write failure whose wire text is `internal error` ([service_error.py](../../../archon_search/services/service_error.py)). A new kind carries it. Owner: open question → Q1 (answered).
- **The brief says no job call logs, but a store write failure's cause must be logged somewhere.** `ServiceError` carries no log text and the module docstring of [jobs_service.py](../../../archon_search/services/jobs_service.py) says the service logs nothing. The plan lets the service log the cause of a write failure, and only that. Owner: open question → Q12 (answered).
- **The cancel race with the scheduler needs a retry the REST handler does not have.** Today a `None` from `transition` re-reads and answers the job as it is; the brief wants a promoted job treated as `RUNNING`. Owner: open question → Q11 (answered).
- **No MCP tool sets annotations today** ([mcp.py](../../../archon_search/server/mcp.py) has none), yet the brief asks about a destructive hint. Owner: open question → Q6 (answered).
- **More tests pin the tool count than the two the brief names:** besides [test_readme_contract.py](../../../tests/test_readme_contract.py) and [test_mcp_slice1_be3.py](../../../tests/integration/test_mcp_slice1_be3.py), [test_mcp_explain.py](../../../tests/server/test_mcp_explain.py), [test_mcp_update_collection.py](../../../tests/server/test_mcp_update_collection.py) and [test_mcp_export.py](../../../tests/test_mcp_export.py) assert 21 without a key store; [test_mcp_tool_count_docs.py](../../../tests/test_mcp_tool_count_docs.py) derives its counts and needs no edit. A plain test update. Owner: open question → Q24 (answered).
- **The smoke lane cannot catch a job `FAILED` by timing** (jobs end in milliseconds, a kill is not reliable) and its floor `_EXPECTED_MIN_PASSED` in [test_rest.py](../../../tests/smoke/test_rest.py) is 91 today. Owner: open question → Q21, Q23 (answered).
- **`jobs cancel` cannot reuse `_exit_for_failure_status`** ([jobs_cmd.py](../../../archon_search/cli/jobs_cmd.py)), which counts `CANCELLED` as a failure; and the CLI's one-status success constant is not enough because both commands answer `200` or `202`. Owner: open question → Q18 (answered).
- **The brief's "`jobs cancel` on a finished job prints `already <STATUS>`" cannot be exact for `CANCELLED`:** a fresh cancel of a `QUEUED` job and a repeat cancel both answer `200` with status `CANCELLED`. Owner: open question → Q30 (answered).
- **Resume and cancel read `request.state.namespace` today**, not `caller_identity` like the S5 routes. Owner: open question → Q13 (answered).

**Facts checked against the code**

- The check order of both handlers, the persist-failure `500` of both, the `cancelled_before_start` rule (set only for `PENDING`) and the `500 "Unknown job status: QUEUED"` branch match the brief ([routes_jobs.py](../../../archon_search/server/routes_jobs.py)).
- `JobStore.transition` is a compare-and-set that restores memory and re-raises on a failed write; the scheduler promotes with the same compare-and-set (`{QUEUED}` to `RUNNING`), so a cancel and a promotion exclude each other ([store.py](../../../archon_search/jobs/store.py), [scheduler.py](../../../archon_search/jobs/scheduler.py)).
- `cancel_requested` is read by [maintenance_loop.py](../../../archon_search/jobs/maintenance_loop.py) only for base ingest retry chains; for a `QUEUED` export, import or migration it has no effect, so setting it on a `QUEUED` cancel is harmless and keeps the client's decision recorded.
- `job_store` reaches the MCP app from `app.state.job_store`, the object REST reads ([app.py](../../../archon_search/server/app.py)); the one lazily built service in [mcp.py](../../../archon_search/server/mcp.py) is shared by all four jobs tools.
- A migration job is created `RUNNING` (`create_migration(status=RUNNING)` in [routes_collections.py](../../../archon_search/server/routes_collections.py)) and is `QUEUED` only after a resume; a `QUEUED` migration job has not started (the scheduler's promotion is the same compare-and-set a cancel uses), so its cancel still goes straight to `CANCELLED` and nothing in the code argues against it.
- A resume reaches `_export_task` through the same dispatch as a first run (`_real_dispatch` in [app.py](../../../archon_search/server/app.py)), with no resume flag; the task's first step already sets progress to zero, `tmp_path` is set when the job is created, and `ExportArchiveWriter` counts lines from zero over an append-mode file, which is why a kept temp file duplicates documents.
- A resumed import that failed in its `ingesting` phase keeps `collection_claimed` and the `ingesting` progress phase, so cancelling it while `QUEUED` makes `is_ingesting_cancel_leftover` true; the two import entries (`POST /import`, `import_collection`) then let a new import of that name through to the job's own `already exists` refusal (S52). A `QUEUED` export cancelled never runs `writer.cleanup()`, so a restart's partial temp file stays (S53).
- A backup-sourced export cancelled while `QUEUED` is dropped cleanly: `BackupLoop._drain_completed` ([backup_loop.py](../../../archon_search/jobs/backup_loop.py)) treats `CANCELLED` as "Backup cancelled" and stops tracking it.
- A community-rebuild and a metadata-reindex job are created `RUNNING` by their route and run in that route's own task ([routes_graph.py](../../../archon_search/server/routes_graph.py), [routes_collections.py](../../../archon_search/server/routes_collections.py): "the job is never QUEUED"); neither task reads `CANCELLING`, and the route comments say `DELETE /jobs/{id}` moves the row to `CANCELLING` without stopping the task, which then ends `DONE` or `FAILED`. A `CANCELLING` row also keeps blocking a new rebuild or reindex of the collection (`_REBUILD_ACTIVE_STATUSES`, `_REINDEX_METADATA_ACTIVE_STATUSES`). So the refusal of Q31 has no `QUEUED` branch to keep: the rule is "refuse while not finished", as for sync and description jobs.
- At load time `QUEUED` community-rebuild, metadata-reindex, sync and description rows are failed, so a legacy `QUEUED` row of those kinds is terminal before any cancel; only export, import and migration jobs can be `QUEUED` on a live store ([store.py](../../../archon_search/jobs/store.py) `_load`).

---

## Contracts / seams

Boundaries where roles must agree. **Logical, not code.** Changing one requires team agreement. **Tooling used: TypeSpec 1.17.0.** The internal seams (C1–C4, C8), the MCP tool seam (C6: JSON-RPC tool calls, not REST routes, so no OpenAPI), the CLI seam (C7) and the parity check (C9) are core-construct `.tsp` files in [tsp_contract](../../../tsp_contract), each compiled clean there with `tsp compile <file> --no-emit`. The one HTTP seam, REST `POST /jobs/{job_id}/resume` and `DELETE /jobs/{job_id}` (C5), is a TypeSpec HTTP service in [tsp_contract](../../../tsp_contract) with an emitted `.openapi.yaml` (compiled clean with the `@typespec/openapi3` emitter, run from the [api-contracts/](./api-contracts) project because `@typespec/http` resolves only from that folder's `node_modules`; the regenerate note is in the `.tsp` header). C5 documents the existing wire plus the deltas; the OpenAPI snapshots, not the emitted YAML, are the byte-level check.

**C1 — Jobs resume and cancel: commands and service**  *(Interface Adapters ↔ Use Cases)* — [06_job_resume_and_cancel-c1-jobs-resume-cancel-service.tsp](../../../tsp_contract/06_job_resume_and_cancel-c1-jobs-resume-cancel-service.tsp)
Two operations on the existing `JobsService`: resume takes a command (the job id) and the resolved caller and returns the job as `QUEUED`; cancel takes the same and returns the job as it is after the call. Resume runs, in order: not found (unknown id or another namespace), not a resumable kind, not `FAILED` (the text names the current status), source archive missing (import only: the archive; export and migration: no check, an export starts over, Q16), then one compare-and-set `FAILED` to `QUEUED` that touches no other field. Cancel runs, in order: not found; terminal, returned unchanged for every kind; a sync, description, community-rebuild or metadata-reindex job that is not finished, or a migration job that is `RUNNING` or `CANCELLING`, a conflict (Q15, Q31); `PENDING` or `RUNNING` to `CANCELLING` with `cancel_requested` set (and `cancelled_before_start` for `PENDING`); `CANCELLING` unchanged; `QUEUED` straight to `CANCELLED` with `cancel_requested` set. A compare-and-set that finds the status changed re-reads the job (a job gone meanwhile answers not found, as in S13) and applies the rules once more to the new status (two attempts at most; the second miss returns the re-read job as it is, see Known limitations); a store write failure (any exception the write raises, not only `OSError`) is logged by the service and raised as the store-write-failed kind. Every `JobStatus` is handled by name, so the handler's defensive `Unknown job status` branch (a `500`) and its OpenAPI description clause are deleted, not moved. Both methods are plain synchronous methods with no `await` between the read and the write, return domain jobs (never wire models), record no telemetry and raise `ServiceError` only.

**C2 — ServiceError kinds and the resume and cancel wire table**  *(Use Cases, read by every adapter's error table)* — [06_job_resume_and_cancel-c2-service-error-kinds.tsp](../../../tsp_contract/06_job_resume_and_cancel-c2-service-error-kinds.tsp)
`job_not_found` is reused (code `not_found`, `404`, `Job not found`). Five kinds are new (26 in all): not resumable (`409`, code `job_not_resumable`, fixed text `only export, import, and migration jobs support resume`), not `FAILED` (`409`, code `job_not_failed`, a caller text naming the current status), source missing (imports only, `422`, code `source_not_found`, fixed text `source archive not found; cannot resume`), not cancellable (`409`, code `job_not_cancellable`, five caller constants: `a sync cannot be cancelled` and `a description job cannot be cancelled` that REST answers today, and the new `a running migration cannot be cancelled; it cannot stop safely`, `a running community rebuild cannot be cancelled; it cannot stop safely` and `a running metadata reindex cannot be cancelled; it cannot stop safely`; the closed set stays 26) and store write failed (`500`, code `internal_error`, fixed text `internal error`). Every REST body is `{"detail": text}`; MCP answers `error` = the text, `code` = the code with no per-kind branch. Each new kind adds a real row to the jobs REST table and an unreachable row to the four other exhaustive REST tables and to the closed-set pins; none has telemetry. The wire texts live in `services/` (the three constants leave the route module).

**C3 — Resumable and not-cancellable job kinds**  *(Entities ↔ Use Cases)* — [06_job_resume_and_cancel-c3-job-kind-rules.tsp](../../../tsp_contract/06_job_resume_and_cancel-c3-job-kind-rules.tsp)
The resumable class set (export, import, migration) and the not-cancellable rules in [jobs/model.py](../../../archon_search/jobs/model.py) beside the kind table: sync, description, community rebuild and metadata reindex while not finished, migration while `RUNNING` or `CANCELLING` (a `QUEUED` migration is cancellable), plus the source check (import only) and the cancel action per status. A guard test fails when a job class in the kind table is unclassified for either rule: not in the resumable set nor in the test's explicit not-resumable list, and not under a not-cancellable rule nor in the test's explicit cancellable list, so a new unstoppable class is never silently cancellable (a failing test, never an import-time error).

**C4 — Service construction and the job store**  *(Interface Adapters ↔ Use Cases wiring)* — [06_job_resume_and_cancel-c4-service-construction.tsp](../../../tsp_contract/06_job_resume_and_cancel-c4-service-construction.tsp)
Unchanged builders, new consumers: REST builds per request from `app.state.job_store`, MCP builds one service lazily from `create_app`'s `job_store` (the same object), shared by the four jobs tools; the service holds only the store; the store's compare-and-set and its rollback on a failed write are the primitive both operations use. No store, file-format or model change; the missing-store answer on MCP is `job store not configured` with `internal_error`.

**C5 — REST `POST /jobs/{job_id}/resume` and `DELETE /jobs/{job_id}`**  *(client ↔ server; the seam the CLI uses)* — [06_job_resume_and_cancel-c5-rest-resume-cancel.tsp](../../../tsp_contract/06_job_resume_and_cancel-c5-rest-resume-cancel.tsp), [06_job_resume_and_cancel-c5-rest-resume-cancel.openapi.yaml](../../../tsp_contract/06_job_resume_and_cancel-c5-rest-resume-cancel.openapi.yaml)
Resume answers `202` with the job (`QUEUED`), and `404`, `409`, `422` (imports only), `500` with `{"detail": text}`. Cancel answers `202` when the job is or becomes `CANCELLING`, `200` for everything else that succeeds (a `QUEUED` job settled to `CANCELLED`, or a terminal job unchanged), and `404`, `409` (sync, description, running migration, or an unfinished community rebuild or metadata reindex), `500` with `{"detail": text}`. The deltas from today are the resume error shape, the `QUEUED` cancel (`500` to `200`), the refused migration, community-rebuild and metadata-reindex cancel (`202` to `409`), the export resume without a `422`, the updated DELETE descriptions and `caller_identity`. The contract files omit the `401`, as the sibling C5 contracts do (the handlers declare it, the API-key middleware answers it, and it does not change).

**C6 — MCP `resume_job` and `cancel_job` tools**  *(client ↔ server over MCP)* — [06_job_resume_and_cancel-c6-mcp-resume-cancel-tools.tsp](../../../tsp_contract/06_job_resume_and_cancel-c6-mcp-resume-cancel-tools.tsp)
Argument `job_id`; the response equals REST's job body; errors as `{error, code}` with `not_found`, `job_not_resumable`, `job_not_failed`, `source_not_found`, `job_not_cancellable`, `internal_error` (a store write failure, or no job store) and `schema_validation_error` (the render wrapped in `except ValidationError`, logged, a fixed text per tool). Registered before the key-store gate (27 tools, 23 without a key store); writes, so not in the disconnect-cancel set; the first tools with annotations (Q6); descriptions carry the polling guidance and the cancel warnings, say that a running migration, community rebuild or metadata reindex cannot be cancelled and that resuming an export restarts it from the beginning.

**C7 — CLI `jobs resume` and `jobs cancel`**  *(Presentation ↔ REST over HTTP)* — [06_job_resume_and_cancel-c7-cli-jobs-resume-cancel.tsp](../../../tsp_contract/06_job_resume_and_cancel-c7-cli-jobs-resume-cancel.tsp)
The options of both commands, the text and `--json` output, the `already <STATUS>` line (text mode, printed before the detail), the exit codes with and without `--wait`, and the rule that both accept `200` and `202`; no prompt.

**C8 — Shared job wire render**  *(Interface Adapters ↔ Interface Adapters)* — [06_job_resume_and_cancel-c8-shared-job-render.tsp](../../../tsp_contract/06_job_resume_and_cancel-c8-shared-job-render.tsp)
`render_job_outcome` is unchanged and gains four callers (the resume and delete routes and the two new tools), six adapter callers in all with `GET /jobs/{id}` and `get_job`. The resume route used to answer a plain dictionary that bypassed `JobResponse` validation; it now goes through the render.

**C9 — Registry row and field-level parity for resume and cancel**  *(test-side)* — [06_job_resume_and_cancel-c9-field-parity.tsp](../../../tsp_contract/06_job_resume_and_cancel-c9-field-parity.tsp)
The registry row (`JobsService.resume, JobsService.cancel`; MCP claims `resume_job` and `cancel_job`; CLI claims `jobs resume` and `jobs cancel`; both pending waivers gone) and two more operations in the field tables: `job_id` across the service command, REST path parameter, MCP input and CLI argument, and the 18 shared response leaves. No field-level waiver; the CLI-option exemptions (`--json`, `--api-url`, `--api-key`, `--wait`, `--timeout`) carry a stated reason each.

---

## Data

*Skipped: this slice changes no table, field, relationship or migration, and the project has no relational schema for jobs. Jobs live in one JSON file, `archon-search-jobs.json` ([model.py](../../../archon_search/jobs/model.py) `get_jobs_file`), kept by `JobStore` ([store.py](../../../archon_search/jobs/store.py)). Resume and cancel call the existing compare-and-set `transition` with statuses and the already-persisted `cancel_requested` and `cancelled_before_start` flags; `IngestJob` and its subclasses, `JobStatus`, `job_to_dict` and the file format ([types.py](../../../archon_search/types.py)) are unchanged, and no new status exists. A `QUEUED` job cancelled to `CANCELLED` is a terminal row that the load-time recovery already leaves alone, so no migration tooling is involved (the project has none for the jobs file). The only vocabulary added is in code, not persisted: the two class sets of C3.*

---

## Scenarios #tester-role

Behavioural only — step-level detail is produced by the tasks below. Covers happy, unhappy, edge and non-functional paths for the service, REST, MCP, CLI and the release. "Every interface" means REST, MCP and the CLI (through REST).

| id | Scenario (Given / When / Then) |
|----|--------------------------------|
| **S1** | **Given** a `FAILED` import job (archive present) in the caller's namespace · **When** it is resumed through `POST /jobs/{id}/resume`, the MCP `resume_job` tool and `jobs resume --json` (one job per interface) · **Then** all three return the same job body shape field for field, status `QUEUED` (REST `202`), the same `job_id`, and the scheduler later starts it |
| **S2** | **Given** a `FAILED` export after an ordinary failure (temp file deleted, with and without a progress value) and one a restart left `FAILED` with a partial temp file · **When** each is resumed · **Then** each answers `202` `QUEUED` (an export is never refused for a missing file) and its run starts from an empty temp file |
| **S3** | **Given** a `FAILED` import with its archive, and a `FAILED` migration job · **When** resumed · **Then** both answer `202` `QUEUED` (a migration job needs no file) |
| **S4** | **Given** a `FAILED` import whose archive is gone · **When** it is resumed on any interface · **Then** the answer is the source-missing error (REST `422`, MCP `source_not_found`, CLI the server text and exit 1) and the job is still `FAILED` |
| **S5** | **Given** a `FAILED` ingest, reindex, delete, sync, description, community-rebuild and metadata-reindex job · **When** each is resumed · **Then** each answers the not-resumable error (REST `409`, MCP `job_not_resumable`) with the text `only export, import, and migration jobs support resume`, and the kind check runs before the status check (a `RUNNING` ingest job answers not-resumable, not not-`FAILED`) |
| **S6** | **Given** an export, import or migration job in each status other than `FAILED` (`PENDING`, `QUEUED`, `RUNNING`, `CANCELLING`, `DONE`, `FAILED_EXPIRED`, `CANCELLED`) · **When** resumed · **Then** each answers the not-`FAILED` conflict (REST `409`, MCP `job_not_failed`) whose text names the current status, and the job is unchanged |
| **S7** | **Given** an unknown id, or the id of another namespace's job · **When** it is resumed on any interface · **Then** the answer is identical for both: REST `404` `{"detail": "Job not found"}`, MCP `not_found` with `Job not found`, CLI `Job <id> not found.` on stderr and exit 1 |
| **S8** | **Given** a job that fails several rules at once (another namespace, a non-resumable kind, not `FAILED`, source missing) · **When** it is resumed · **Then** the first failing rule in the fixed order (not found, kind, status, source) is the one reported |
| **S9** | **Given** one `FAILED` job · **When** two callers resume it at once · **Then** exactly one gets the `QUEUED` job and the other gets the not-`FAILED` conflict naming `QUEUED`; the job is `QUEUED` once and dispatched once |
| **S10** | **Given** a job store whose write fails, with an `OSError` and with a non-`OSError` such as a `TypeError` (both entries of `JOB_WRITE_FAILURES`) · **When** a `FAILED` job is resumed · **Then** the job is still `FAILED`, the answer is the fixed text `internal error` (REST `500`, MCP `internal_error`, CLI exit 1), the cause is in the log with its traceback, and no path or exception text reaches the caller |
| **S11** | **Given** every resume error (not found, not resumable, not `FAILED`, source missing, write failure) · **When** REST answers it · **Then** the body is `{"detail": "<text>"}` with no `error`, `reason` or `current_status` key, the OpenAPI document already declares `ErrorDetail` for those statuses (the wire now matches it), and both snapshots keep it |
| **S12** | **Given** a `FAILED` job that carries an old `error` text, a progress value and `cancel_requested` · **When** it is resumed · **Then** only the status (and `updated_at`) changes: `error`, `progress` and `result` keep their values, the two cancel flags stay off the wire, and the three interfaces return the same body |
| **S13** | **Given** a job that disappears from the store between the read and the write (evicted) · **When** resume or cancel runs · **Then** the answer is not found, never an internal error |
| **S14** | **Given** a `PENDING` job and a `RUNNING` job · **When** each is cancelled on any interface · **Then** the job is `CANCELLING` (REST `202`), `cancel_requested` is set, `cancelled_before_start` is set only for the `PENDING` one, and the body is the same on all three interfaces (one job per interface) |
| **S15** | **Given** a `QUEUED` export, a `QUEUED` import and a `QUEUED` migration job · **When** each is cancelled · **Then** each ends `CANCELLED` at once (REST `200`, not `500`) with `cancel_requested` set and `cancelled_before_start` not set, the scheduler never starts it, and the body is the same on all three interfaces (one job per interface) |
| **S16** | **Given** a `FAILED` job just resumed (so `QUEUED`) · **When** it is cancelled on each interface · **Then** it ends `CANCELLED` (or, if the scheduler promoted it first, `CANCELLING` and then its task's end status for an export or import, see S20; a resumed migration job promoted first is `RUNNING`, so its cancel is refused with the conflict of S25), and a later resume answers the not-`FAILED` conflict naming `CANCELLED` |
| **S17** | **Given** a job already `CANCELLING` that is not a sync, description, migration, community-rebuild or metadata-reindex job (those answer the conflict of S18, S25 and S54), and a job already `DONE`, `FAILED`, `FAILED_EXPIRED` or `CANCELLED` of any kind (sync, description, migration, community-rebuild and metadata-reindex included) · **When** cancelled · **Then** the job is returned unchanged: `202` for `CANCELLING`, `200` for the terminal ones, nothing written |
| **S18** | **Given** a sync job and a description job that are not finished · **When** each is cancelled on any interface · **Then** the answer is the conflict (REST `409`, MCP `job_not_cancellable`) with the existing text (`a sync cannot be cancelled`, `a description job cannot be cancelled`) and the job is unchanged |
| **S19** | **Given** an unknown id, or the id of another namespace's job · **When** it is cancelled on any interface · **Then** the answer is identical for both, the same `Job not found` text as for resume |
| **S20** | **Given** a `QUEUED` job the scheduler promotes to `RUNNING` between the service's read and its cancel · **When** the cancel runs · **Then** it is handled as a `RUNNING` job (`CANCELLING`, `202`) after one re-read, not as an error (a promoted export or import; a promoted migration job is `RUNNING`, so the re-read answers the S25 conflict instead); if a second attempt also misses, the re-read job is returned as it is |
| **S21** | **Given** a job that ends (`DONE`, `FAILED`, `CANCELLED`) between the read and the cancel · **When** the cancel runs · **Then** the answer is the job as it now is, the idempotent `200`, never an error |
| **S22** | **Given** a store whose write fails, with an `OSError` and with a non-`OSError` such as a `TypeError` · **When** a `PENDING`, `RUNNING` or `QUEUED` job is cancelled · **Then** the job keeps its status, the answer is `internal error` (REST `500`, MCP `internal_error`), and the cause is logged only |
| **S23** | **Given** a cancelled job · **When** the flags are read · **Then** `cancel_requested` is set by the client cancel of an active and of a `QUEUED` job, neither flag is on the wire, and the maintenance retry logic treats it as the client's decision (it ends an ingest retry chain; it has no effect on bulk jobs) |
| **S24** | **Given** a `RUNNING` import with batches already written · **When** it is cancelled · **Then** the call returns at once with `CANCELLING`, the job keeps writing until its task checks the flag and then ends `CANCELLED`, the batches written so far stay, and a resume of the `CANCELLED` job answers the not-`FAILED` conflict naming `CANCELLED` |
| **S25** | **Given** a migration job that is `RUNNING`, and one that is `CANCELLING` · **When** each is cancelled on any interface · **Then** the answer is the conflict (REST `409`, MCP `job_not_cancellable`, CLI the server text and exit 1) with the text `a running migration cannot be cancelled; it cannot stop safely`, the job is unchanged and nothing is written; a `QUEUED` migration job (just resumed) still ends `CANCELLED` (S15) and a finished one answers the idempotent `200` (S17) |
| **S26** | **Given** a server stopped while a bulk job (export, import or migration) was `CANCELLING`, and while an ingest job (bulk jobs are never `PENDING`) was `PENDING` and `CANCELLING` with `cancelled_before_start` set · **When** the store reloads · **Then** the first is `FAILED` with `process_restart` and can be resumed, the second is `CANCELLED`; a `QUEUED` export, import or migration job survives the restart and can be cancelled |
| **S27** | **Given** the MCP app · **When** its tools are listed · **Then** `resume_job` and `cancel_job` are present with their `job_id` argument, the count is 27 with a key store and 23 without, both register before the key-store gate whatever else is configured, both carry their annotations (`cancel_job` destructive), neither is on the disconnect-cancel list (a client disconnect never cancels them), and the descriptions carry the polling guidance, the import-keeps-batches warning, the CANCELLED-cannot-resume note, the running-migration, community-rebuild and metadata-reindex refusal and the export restart note |
| **S28** | **Given** an MCP app built without a job store · **When** either tool is called · **Then** the answer is `job store not configured` with `internal_error`, as `get_job` answers, and both tools are registered |
| **S29** | **Given** an MCP call with no authenticated identity · **When** either tool runs · **Then** it is refused before anything else and never served as the default namespace; the namespace is read per call |
| **S30** | **Given** every service error of the two operations · **When** MCP answers it · **Then** `error` is the text and `code` is the C2 code with no per-kind branch in [mcp.py](../../../archon_search/server/mcp.py); a render that fails its schema answers the fixed text `<tool> response failed schema validation` with `schema_validation_error`, logged, never echoed |
| **S31** | **Given** the rewritten routes · **When** REST is called with and without authentication · **Then** the caller comes from `caller_identity` (an unauthenticated call is `401`, as before), the namespace is the caller's, and the handler names and `operationId`s are unchanged |
| **S32** | **Given** `jobs resume JOB_ID` · **When** it runs in text mode and with `--json` · **Then** the job prints (detail, or the REST body with indent 2 and sorted keys and nothing else on stdout) and the exit code is 0; an unknown id prints `Job <id> not found.` on stderr and exits 1; a `409` or `422` prints the server's text on stderr and exits 1 |
| **S33** | **Given** `jobs cancel JOB_ID` for a `RUNNING`, a `QUEUED`, a `DONE`, a `FAILED` and a `CANCELLED` job · **When** it runs in text mode and with `--json` · **Then** it never asks for confirmation, prints the job detail (in text mode, preceded by `Job <id> already <STATUS>.` for `DONE`, `FAILED` and `FAILED_EXPIRED`, and the detail alone for `CANCELLED` and `CANCELLING`; with `--json` the REST body only, never the `already` line) and exits 0 in every case; a sync or description job exits 1 with the conflict text |
| **S34** | **Given** `jobs resume --wait` · **When** the job ends, times out, or the caller interrupts · **Then** it polls with `_poll_job_to_end` (Q18), prints the final job, exits 0 for `DONE` and 1 for `FAILED`, `FAILED_EXPIRED` and `CANCELLED`; a timeout prints `Timed out after <N>s. Job <id> continues on server.` on stderr and an interrupt prints `Polling stopped — job continues on server` through the helper's `echo` (stdout in text mode, stderr with `--json`); both exit 0; with `--json` the progress goes to stderr and stdout holds only the final body |
| **S35** | **Given** `jobs cancel --wait` · **When** the job ends `CANCELLED`, ends `DONE`, `FAILED` or `FAILED_EXPIRED` before the cancel lands, times out, or the caller interrupts · **Then** it prints the final job and exits 0 in every case (timeout and interrupt included, with the messages of S34); with `--json` progress goes to stderr and stdout holds only the body |
| **S36** | **Given** a stopped server, a missing key, a `401`, a `404`, a `409`, a `422`, a `500` or an unexpected `200` or `202` body · **When** either command runs without `--wait` · **Then** one stderr message (the server's `detail` where it sent one, cleaned of control characters) and exit 1; `200` and `202` are both success |
| **S37** | **Given** server strings with control characters in the job (id, status, error, result) · **When** either command prints in text mode · **Then** every string is cleaned; `--json` prints the body as sent; the id is placed in the URL as typed, like `jobs show` |
| **S38** | **Given** the parity registry · **When** the parity tests run · **Then** the S6 row's `service_method` is `JobsService.resume, JobsService.cancel`, REST claims both routes, MCP claims `resume_job` and `cancel_job`, the CLI claims `jobs resume` and `jobs cancel`, and no pending waiver is left |
| **S39** | **Given** the field-level tables · **When** the parity tests run on the real tree · **Then** `job_id` and the 18 response leaves match across the service command, REST, MCP and the CLI for both operations with no field-level waiver, and only the stated CLI-option exemptions are used |
| **S40** | **Given** the adapters · **When** the thinness and layer-boundary tests scan them · **Then** [routes_jobs.py](../../../archon_search/server/routes_jobs.py) (scanned whole-module) holds no forbidden import, and the `resume_job` and `delete_job` handler bodies and the two tool bodies hold no `JobStore` call (the module keeps its ingest, reindex and task store writes, so the store-call check covers those four bodies only), the CLI jobs module imports no other `cli/` module except `cli/_helpers` and nothing from `services/` or `server/`, `services/` imports no transport, no stale allowlist entry remains, and the synthetic-tree twins catch a forbidden import in a tool body and a store call in a handler or tool body |
| **S41** | **Given** the five new service error kinds · **When** the closed-set tests and every REST error table are checked · **Then** each of the five exhaustive tables has a row for each kind, each kind has its code, status and text (C2), a fixed-text kind refuses a caller text, `job_not_failed` and `job_not_cancellable` require one, and none records telemetry |
| **S42** | **Given** every job class in [types.py](../../../archon_search/types.py) (enumerated with the existing helper of [test_job_store.py](../../../tests/test_job_store.py)) · **When** the guard test runs · **Then** each is classified for the resumable rule (in the set or in the test's explicit not-resumable list) and for the cancel rule (under a not-cancellable rule or in the test's explicit cancellable list), the sets are subsets of the kind table, and a new class left unclassified for either rule fails the test (a failing test, never an import-time error) |
| **S43** | **Given** the rewritten routes · **When** the OpenAPI document is generated · **Then** both snapshots differ from today only in two DELETE descriptions: the `409` text gains the running-migration conflict and the `500` text loses the `QUEUED` clause; the resume error models are unchanged (they already declare `ErrorDetail`) |
| **S44** | **Given** the REST handlers before the rewrite · **When** characterization tests pin them over HTTP · **Then** `200` for each terminal status, `202` for `PENDING`, `RUNNING` and `CANCELLING`, the identical `404`, the sync and description `409`, the persist-failure `500` with the job unchanged and its logged traceback, and the off-wire flags behave as before, and the same tests pass after the rewrite |
| **S45** | **Given** the repository after the change · **When** counts and claims are checked · **Then** every statement of the tool count says 27 and 23 without a key store (docstring, [README.md](../../../README.md), [AGENTS.md](../../../AGENTS.md), the guides, and the literals in [test_readme_contract.py](../../../tests/test_readme_contract.py), [test_mcp_slice1_be3.py](../../../tests/integration/test_mcp_slice1_be3.py), [test_mcp_explain.py](../../../tests/server/test_mcp_explain.py), [test_mcp_update_collection.py](../../../tests/server/test_mcp_update_collection.py), [test_mcp_export.py](../../../tests/test_mcp_export.py)), every "16 schema-validated tools" says 18, every "21 `ServiceErrorKind`s" says 26, and the stale-claim greps find no current page that still says resume or cancel is REST-only, pins the `QUEUED` `500` or the resume `error` and `current_status` keys, says a migration can be cancelled, or says an export resumes from its checkpoint or re-opens its temp file |
| **S46** | **Given** the release notes · **When** [BREAKING.md](../../../BREAKING.md) and the index rows are read · **Then** they record the two new tools, the two new commands, the resume error-shape change, the `QUEUED` cancel change, the refused migration cancel and the export resume that starts over (and no longer answers `422`), one entry per change surface, each with its index row |
| **S47** | **Given** jobs in two namespaces (two keys) · **When** a caller of one resumes or cancels a job of the other · **Then** REST, MCP and the CLI answer the same not-found text and nothing changes |
| **S48** | **Given** telemetry enabled · **When** resume or cancel succeeds or fails on any interface · **Then** nothing is enqueued and the only log line written by the service is the cause of a store write failure |
| **S49** | **Given** a real server and a job made to fail (an import of a crafted archive with a corrupt line) · **When** the job is resumed, cancelled and read through REST, MCP and the CLI · **Then** the three agree on the bodies and statuses at each step: `FAILED`, `QUEUED` after resume, `CANCELLED` after the cancel (or `CANCELLING` and then the task's end status if the scheduler promoted it first), and the resume of a finished job answers its conflict |
| **S50** | **Given** a backup-sourced export that is `QUEUED` · **When** it is cancelled · **Then** it ends `CANCELLED` and the backup loop drops it as a cancelled backup without error |
| **S51** | **Given** an export that a restart left `FAILED` with a partial temp file, and an export that failed normally · **When** each is resumed and runs to the end · **Then** the archive holds each of the collection's documents exactly once (its `doc_count` equals the collection's chunk count and the lines of `documents.jsonl`), progress restarted from zero, and no temp file is left |
| **S52** | **Given** a `FAILED` import that stopped in its `ingesting` phase with its collection claimed, then resumed and cancelled while `QUEUED` (so `CANCELLED`, claim and phase kept) · **When** a new `POST /import` or `import_collection` of the same collection name without `force_overwrite` is sent · **Then** it is let through (REST `202`, MCP a job) instead of the `409` `collection_exists`, and its job ends `FAILED` with the documented `already exists` error; the partial collection is not overwritten |
| **S53** | **Given** a `QUEUED` export whose partial temp file a restart left on disk · **When** it is cancelled · **Then** it ends `CANCELLED` and the temp file stays on disk (accepted leak, as for any restart-failed export never resumed: no task ran, so no cleanup ran), stated in Known limitations and the manual |
| **S54** | **Given** a community-rebuild job and a metadata-reindex job that are `RUNNING` (and one of each `CANCELLING`), and one of each already `DONE` · **When** each is cancelled on any interface · **Then** the unfinished ones answer the conflict (REST `409`, MCP `job_not_cancellable`, CLI the server text and exit 1) with the text `a running community rebuild cannot be cancelled; it cannot stop safely` or `a running metadata reindex cannot be cancelled; it cannot stop safely`, the job is unchanged, nothing is written and the task is not touched; the finished ones answer the idempotent `200` (S17) |

---

## Frontend — Presentation (CLI) #frontend-role

**Scope:** the terminal surface only: the new `jobs resume` and `jobs cancel` commands in [jobs_cmd.py](../../../archon_search/cli/jobs_cmd.py). The CLI is an HTTP client of [routes_jobs.py](../../../archon_search/server/routes_jobs.py): it reads dict keys of the REST body, never the server types, and imports no other `cli/` module except `cli/_helpers` ([_helpers.py](../../../archon_search/cli/_helpers.py)) and nothing from `services/` or `server/`. The module already uses the shared helpers for `jobs list` and `jobs show` (`_error_message`, `_json_payload`, `_send_or_exit`, `_poll_job_to_end`, the `--json` option named as in [route.py](../../../archon_search/cli/route.py)); the new commands follow the `show` option block exactly. It writes the unit tests of the CLI and rewrites, not re-pins, any CLI test that pins removed behaviour (none known: no CLI command called resume or cancel exists today; the REST resume bodies are not read by the CLI). No [main.py](../../../archon_search/cli/main.py) change: the `jobs` group is already registered ([main.py](../../../archon_search/cli/main.py)).
**Owns layer:** Presentation.

**Done when**

- [ ] `jobs resume JOB_ID` and `jobs cancel JOB_ID` exist with `--wait`, `--timeout` (default 600, minimum 1, only with `--wait`), `--json`, `--api-url`, `--api-key`, send `POST /jobs/{id}/resume` and `DELETE /jobs/{id}`, and never prompt — S32, S33
- [ ] Both accept `200` and `202` as success; text mode prints the job with the existing detail printer, `--json` prints the REST body (indent 2, sorted keys) and nothing else on stdout — S32, S33, S36
- [ ] `jobs cancel` exits 0 for every success: a finished job prints `Job <id> already <STATUS>.` and then the job detail for `DONE`, `FAILED` and `FAILED_EXPIRED`, and the job detail alone for `CANCELLED` and `CANCELLING` (Q30); it does not reuse `_exit_for_failure_status`, which counts `CANCELLED` as a failure — S33, S35
- [ ] `jobs resume --wait` polls with `_poll_job_to_end` in both modes, prints the final job and exits 0 for `DONE`, 1 for `FAILED`, `FAILED_EXPIRED` and `CANCELLED`; `jobs cancel --wait` does the same with exit 0 for every terminal status; a timeout (`Timed out after <N>s. Job <id> continues on server.` on stderr) or an interrupt (`Polling stopped — job continues on server`, through the helper's `echo`) exits 0; with `--json` the progress and interrupt lines go to stderr through the helper's opt-in `echo` callable — S34, S35
- [ ] An unknown id prints `Job <id> not found.` on stderr and exits 1; `409` (a sync, description, running migration, community-rebuild or metadata-reindex cancel, or a resume conflict), `422` and `500` print the server's `detail` through `_error_message` (no special casing of the old `error` or `current_status` keys exists in the CLI); a stopped server, a missing key, a bare `401` and an unexpected body each end with one stderr message and exit 1 — S32, S36
- [ ] The unexpected-body guard (not JSON, not an object, no text status) is one private helper in [jobs_cmd.py](../../../archon_search/cli/jobs_cmd.py) used by the new commands instead of a third copy (Q20) — S36
- [ ] Every server-derived string printed in text mode goes through `_clean` — S37
- [ ] The module docstring lists the four commands; the module adds no import from another `cli/` module, from `services/` or `server/`, and no heavy import (the startup-latency test stays green) — S40
- [ ] CLI unit tests (Click runner, `httpx.post` and `httpx.delete` patched, `_poll_job_to_end` patched or driven through the REST bridge [_cli_testclient_bridge.py](../../../tests/_cli_testclient_bridge.py)) in new `tests/cli/test_jobs_resume.py` and `tests/cli/test_jobs_cancel.py`, in the style of [test_jobs_show.py](../../../tests/cli/test_jobs_show.py) — S32–S37

---

## Backend — Entities · Use Cases · Adapters · Frameworks (Python) #backend-role

**Scope:** everything non-CLI. Writes both unit and integration tests for its tasks. Characterization tests of the REST behaviour that stays come first (they pin the old handlers over HTTP before the rewrite); the old tests that pin removed behaviour are rewritten, not re-pinned: [test_jobs_list_resume.py](../../../tests/test_jobs_list_resume.py) (the resume `error`, `current_status`, `reason`, `source_not_found` and `not_found` body assertions in `test_resume_non_failed_job`, `test_resume_missing_archive`, `test_resume_ingest_job_not_resumable`, `test_resume_wrong_namespace` and the three migration `409` tests, and the logger assertion of the persist-failure test at line 549, which moves from the routes logger to the service's logger, as the service now logs the cause, Q12), [test_be33_description_job.py](../../../tests/integration/test_be33_description_job.py) (the resume `error` assertion on a description job), [test_routes_jobs.py](../../../tests/test_routes_jobs.py) (`test_delete_job_in_unhandled_status_names_the_status_value`, which pins the `QUEUED` `500`; its sibling for a legacy `QUEUED` row stays valid; and the logger assertion of the delete persist-failure test at line 741, which moves to the service's logger too), the registry row in [registry.py](../../../tests/parity/registry.py), and the two OpenAPI snapshots (two DELETE descriptions change). No existing test pins the export `422` branch (a `FAILED` export with a progress value and no temp file), a resume race, or an appended export temp file ([test_export_archive.py](../../../tests/test_export_archive.py) has no such test), so those are new Q16 tests, not rewrites: that export resumes `202`, the writer over a stale temp file starts empty, and the race lives in the service unit tests (S9, S20). Dropping `_TERMINAL_STATUSES`, `_ACTIVE_STATUSES` and the three wire texts from the route module breaks their importers, which are migrated, not shimmed: for the status sets [test_types_failed_expired.py](../../../tests/test_types_failed_expired.py) (its `routes_jobs` terminal-set test is deleted: the rule lives in [jobs/model.py](../../../archon_search/jobs/model.py) now), [test_import_worker.py](../../../tests/test_import_worker.py) (a local `{RUNNING, PENDING}` set), [conftest.py](../../../tests/integration/conftest.py) of the integration suite, [test_s930_export_of_foreign_collection_refused.py](../../../tests/integration/test_s930_export_of_foreign_collection_refused.py), [test_secfix_cross_namespace_write.py](../../../tests/integration/test_secfix_cross_namespace_write.py) and [test_no_internal_error_leak_sync.py](../../../tests/test_no_internal_error_leak_sync.py) (the store's terminal set, as [test_docker_smoke.py](../../../tests/test_docker_smoke.py) already does); for the texts the sources [routes_graph.py](../../../archon_search/server/routes_graph.py), [routes_sync.py](../../../archon_search/server/routes_sync.py), [routes_collections.py](../../../archon_search/server/routes_collections.py) and [_collection_job.py](../../../archon_search/server/_collection_job.py) (`INTERNAL_ERROR_DETAIL`) and the tests [test_be33_description_job.py](../../../tests/integration/test_be33_description_job.py), [test_be34_describe_route.py](../../../tests/integration/test_be34_describe_route.py), [test_be34_describe_task_end.py](../../../tests/test_be34_describe_task_end.py) and [test_csp120_be3_sync_route.py](../../../tests/server/test_csp120_be3_sync_route.py), which import from `archon_search.services.service_error` instead. The internal-error constant is renamed `REST_INTERNAL_ERROR_DETAIL` there because [mcp.py](../../../archon_search/server/mcp.py), which imports names from the same module, already defines its own and different `INTERNAL_ERROR_DETAIL` (`internal error; see the server log for details`); the four source importers and the three test importers named above switch to the new name, and the `routes_jobs` alias `JOB_STORE_WRITE_FAILED_DETAIL` (used only by [test_routes_jobs.py](../../../tests/test_routes_jobs.py) and [test_e0d_be4_ingest_route_413.py](../../../tests/test_e0d_be4_ingest_route_413.py)) is deleted and those two tests use `REST_INTERNAL_ERROR_DETAIL` too. The CLI tests are under Frontend, the smoke tests under Tester.
**Owns layers:** Entities, Use Cases, Interface Adapters, Frameworks & Drivers.

**Done when**

- [ ] Characterization tests pin the REST resume and cancel behaviour that stays before the rewrite (`200` terminal, `202` active and `CANCELLING`, `404` isolation, sync and description `409`, persist failure with the job unchanged, off-wire flags) — S44, S7, S17, S18, S19
- [ ] The resumable class set and the not-cancellable rules (sync and description while not finished; migration while `RUNNING` or `CANCELLING`) live in [model.py](../../../archon_search/jobs/model.py) beside `KIND_FILTER_CLASSES`; a guard test covers every job class; the route module's inline `isinstance` chains and its `_ACTIVE_STATUSES` and `_TERMINAL_STATUSES` copies for these rules are gone (the store and the CLI keep their own sets; one shared set per layer is out of scope) — S42
- [ ] `JobsResumeCommand` and `JobsCancelCommand` (frozen, one field, own normalisers) join [jobs_command.py](../../../archon_search/services/jobs_command.py); `JobsService.resume` and `JobsService.cancel` run the C1 rule orders once, scoped to the caller's namespace, are plain synchronous methods with no `await`, return domain jobs and raise only `ServiceError`; the resume source check is for imports only (an export is never refused for a file, a migration never was); the cancel path refuses a `RUNNING` or `CANCELLING` migration, and a community-rebuild or metadata-reindex job that is not finished, with the matching not-cancellable text of C2 and covers `QUEUED` to `CANCELLED` with `cancel_requested` set and `cancelled_before_start` not set, the bounded two-attempt retry, and the terminal-before-kind order — S2, S3, S5, S6, S8, S9, S12, S13, S14, S15, S17, S18, S20, S21, S23, S25, S54
- [ ] A store write failure of any exception type (an `OSError` and a `TypeError`, as `JOB_WRITE_FAILURES` parametrises) leaves the status unchanged, is logged once with its cause by the service (and nothing else is logged), and is raised as the store-write-failed kind from the exception; the module docstring no longer says the service logs nothing — S10, S22, S48
- [ ] `ExportArchiveWriter` opens its temp file truncating so an export run, fresh or resumed, starts from an empty file; `_export_task` keeps its flow (progress already restarts at zero) and its docstring says so; tests: the writer over a stale temp file, `_export_task` run over a stale temp file and after an ordinary failure, the archive's document count equal to the collection's — S2, S51
- [ ] The resumed-import cancel of S52 is covered on a real app (a `FAILED` import with `collection_claimed` and an `ingesting` phase, resumed, cancelled: `POST /import` and `import_collection` let a same-name import through to its `already exists` failure), and the `QUEUED` export cancel of S53 leaves its temp file in place (asserted, as the accepted behaviour) — S52, S53
- [ ] A migration cancel is refused without touching `_migration_task` or [routes_collections.py](../../../archon_search/server/routes_collections.py), and a community-rebuild or metadata-reindex cancel is refused without touching their tasks ([routes_graph.py](../../../archon_search/server/routes_graph.py)); the REST, MCP and CLI answers are covered on a real app and store with a migration job created `RUNNING` and a job of each other kind created by its route — S25, S54
- [ ] Five new `ServiceErrorKind` members with their codes, statuses and texts (C2); the wire text constants for sync, description and internal error (`REST_INTERNAL_ERROR_DETAIL` for the last) live in `services/` and [routes_jobs.py](../../../archon_search/server/routes_jobs.py) imports them for its own use but keeps no copy or re-export, every other importer being migrated (listed in the scope above); each of the five exhaustive REST tables gains a row per kind; the closed-set pins and the per-route every-kind checks cover them — S41
- [ ] `resume_job` and `delete_job` are adapters: caller from `caller_identity`, service call, `render_job_outcome` (resume no longer bypasses `JobResponse`), status `202` for resume and for a cancelled-to-`CANCELLING` job, `200` otherwise, handler names kept, route `responses` descriptions updated (the DELETE `409` text gains the running-migration, community-rebuild and metadata-reindex conflicts and the `500` text no longer names `QUEUED`; resume already declares `ErrorDetail` for `404`, `409`, `422` and `500`), both OpenAPI snapshots regenerated together — S1, S11, S31, S43
- [ ] `resume_job` and `cancel_job` register before the key-store gate on the shared lazy service, resolve the caller first, guard a missing store with the `get_job` answer, render inside `except ValidationError` (logged, fixed per-tool text), turn `ServiceError` into `McpErrorResponse` with no per-kind branch, carry the annotations of Q6 and the descriptions of C6, and are on neither the disconnect-cancel list nor `SEARCH_TOOL_NAMES`; the comments at those two places and the `create_app` docstring (21 to 23 base tools) are updated — S27, S28, S29, S30
- [ ] Registry row (`JobsService.resume, JobsService.cancel`, pinned by a new S6 test beside the roadmap S2–S5 pins in [test_parity.py](../../../tests/parity/test_parity.py); MCP and CLI claims replace both pending waivers), field-level tables for the two operations in [field_registry.py](../../../tests/parity/field_registry.py) with the surface and collector extension C9 names, adapter-thinness extended (`_MCP_SCANNED_TOOLS` gains the two tools; [routes_jobs.py](../../../archon_search/server/routes_jobs.py) is already scanned whole-module for imports; the test has no store-call detector today, so one is added, scoped to the `resume_job` and `delete_job` bodies and the two tool bodies, with a synthetic-tree twin), and the layer-boundary allowlist re-checked (no entry is expected to go, Q27) — S38, S39, S40
- [ ] Every count of tools in docstrings and tests says 27 and 23 (the literals in [test_readme_contract.py](../../../tests/test_readme_contract.py), [test_mcp_slice1_be3.py](../../../tests/integration/test_mcp_slice1_be3.py) with its arithmetic comments and test names, [test_mcp_explain.py](../../../tests/server/test_mcp_explain.py), [test_mcp_update_collection.py](../../../tests/server/test_mcp_update_collection.py), [test_mcp_export.py](../../../tests/test_mcp_export.py); the tool-name list of the be3 file gains both names; a re-grep of `tests/` for other 21 or 25 pins is part of the task); [test_mcp_tool_count_docs.py](../../../tests/test_mcp_tool_count_docs.py) derives its counts and needs no edit but must stay green — S45
- [ ] The tool scan of [test_readme_contract.py](../../../tests/test_readme_contract.py) matches the literal `@app.tool()` (for the count of 25, the 21 and 4 split and the README name check), but the two new tools carry annotations (`@app.tool(annotations=...)`, Q6), so the scan and its name regex are widened to `@app.tool(` in the same task: totals 27, 23 unconditional and 4 gated, and the README must name both new tools — S45
- [ ] Ordering: the pages that tests read — [README.md](../../../README.md), [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md) and [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) (read by `test_readme_contract.py` and `test_mcp_tool_count_docs.py`) — get their count and tool-table edits in the same task that registers the tools, not at close-out, or the default suite fails in between — S45
- [ ] Integration tests on the real app and store: resume and cancel on every interface, resume-then-cancel with the scheduler tick short or paused, the cancel-versus-promotion and cancel-versus-completion races on a spy or fake store, the persist failure through [_job_store_faults.py](../../../tests/_job_store_faults.py), two namespaces, a `QUEUED` backup export cancelled; the cancel outcomes of S14, S15, S18 and S25 compared over REST, MCP and the CLI bridge (one job per interface, same body or same conflict text); a held import cancelled and the store reloaded from its file (S24, S26) — S1, S4, S7, S14, S15, S16, S18, S19, S20, S21, S24, S25, S26, S47, S50
- [ ] The service and both tools record no telemetry — S48
- [ ] [BREAKING.md](../../../BREAKING.md) entries and their index rows, one per change surface (new MCP tools and the count, new CLI commands, the four REST changes) — S46

---

## Tester #tester-role

**Scope:** the tester owns **e2e and manual** tests plus the project close-out. **Unit and integration** tests belong to the implementing dev, in each implementation task's `Tests` block. Harness facts: the smoke lane ([conftest.py](../../../tests/smoke/conftest.py)) spawns a real `archon-search serve` subprocess with real models and is local and pre-release only (not in PR CI, needs the model cache, one suite at a time, `-n 8` fixed); every module carries the `smoke_e2e` xdist group. [test_jobs.py](../../../tests/smoke/test_jobs.py) (roadmap S5) is the template and holds the reusable helpers (`_mcp_session`, `_rest_post`, `_rest_job`, `_wait_for`, `_cli_jobs_command`, the unknown-id constants); [test_four_interface_parity.py](../../../tests/smoke/test_four_interface_parity.py) is the REST, MCP and CLI comparison template. The smoke server has one static key and so one namespace (cross-namespace is integration only), and its scheduler ticks every 5 s while integration apps tick every 0.1 s. Jobs end in milliseconds, so a smoke test can neither catch a job `RUNNING` nor make one `FAILED` by timing.

**Allocation** — each scenario at the cheapest level that proves it *(unit + integration are dev-written; e2e + manual are the tester's tasks)*

| Scenario | Cheapest level |
|----------|----------------|
| S2, S3, S5, S8, S9, S10, S12, S13, S20, S21, S22, S23, S41, S42, S48 | unit (service on a real `JobStore(path=tmp)` or a fake store; S9, S20, S21 and S13 on a spy or fake store that makes the compare-and-set miss or the job vanish; S10 and S22 with a failing write, asserting the status, the fixed text and the logged cause; S41 and S42 are the pin and guard tests) |
| S14, S15, S18 | unit (service) + integration (real app and store: the same body or the same conflict text over REST, MCP and the CLI bridge, one job per interface) |
| S32, S33, S34, S35, S36, S37 | unit (CLI through Click's runner: S33 asserts no prompt, the three `already` lines and exit 0 for every status; S34 and S35 the exit codes per final status and the timeout and interrupt paths, with `--json` progress on stderr; S36 each error text; S37 control characters) + **e2e** for S34 (`jobs resume --wait` on a job that fails again exits 1) + **manual** for S33 and S35 (a real terminal: no prompt, `already <STATUS>`, exit 0, `--wait` progress) |
| S38, S39, S40 | unit and pin tests (the registry pin, the field-parity run on the real tree, the thinness scan with its synthetic twins and the layer-boundary test are the proof) |
| S44, S43 | characterization and snapshot tests (default suite; the snapshot test regenerates both documents) |
| S1 | integration (the BE-22 four-interface pattern on one real app: one body from one code path) + **e2e** (three failed jobs, one resumed per interface, bodies compared minus volatile `updated_at`) |
| S4 | integration + **e2e** (a failed import whose archive is unlinked: the same `422` text and `FAILED` on all three) |
| S6 | unit + **e2e** (resume of a `DONE` export: the same conflict text naming `DONE` on all three) |
| S25 | unit (service) + integration (real app and store: a `RUNNING` migration job, REST `409`, MCP `job_not_cancellable`, the CLI line through the REST bridge; a `QUEUED` one ends `CANCELLED`) + **manual** (a real running migration) |
| S54 | unit (service: the two kinds in each status, the texts, the terminal-first order) + integration (real app and store: a job of each kind created `RUNNING` by its route, REST `409`, MCP `job_not_cancellable`, the CLI line through the REST bridge) |
| S52, S53 | integration (real app and store; S52 through `POST /import` and the MCP `import_collection`, S53 with a temp file left on disk) + **manual** (the manual text states both) |
| S51 | unit (the writer over a stale temp file) + integration (`_export_task` run over a stale temp file and after an ordinary failure: the archive's document count equals the collection's, no temp file left) + **manual** (a real restart) |
| S7, S19 | integration (real app and store, two namespaces; identical not-found on REST and MCP, the CLI line through the REST bridge) + **e2e** (an unknown id on all three, with the shared constants of [test_jobs.py](../../../tests/smoke/test_jobs.py)) |
| S11 | integration (REST bodies of every resume error) + snapshot test |
| S16 | integration (real app with a short or paused scheduler: resume then cancel ends `CANCELLED` on every interface; the promoted case ends `CANCELLING` and the task's status) + **e2e** (best effort, see below) |
| S17 | unit + **e2e** (cancel of a `DONE` job: `200`, `already DONE`, exit 0 on all three, using the export [test_jobs.py](../../../tests/smoke/test_jobs.py) already starts) |
| S24 | integration (a slow or held import worker: `CANCELLING`, partial batches kept, resume of `CANCELLED` refused) + **manual** (a real large import) |
| S26 | integration (store reloaded from its file) + **manual** (a real kill of a long export or import, restart, resume) |
| S27, S28, S29, S30, S31 | integration or pin tests (`tools/list` count and annotations, the missing-store call, identity refusal, the error code table, the disconnect pin, `caller_identity`) |
| S45 | pin tests for the counts (dev, including the widened tool scan of `test_readme_contract.py`) + **manual** (the stale-claim greps over the live docs) |
| S46 | **manual** ([BREAKING.md](../../../BREAKING.md) and its index rows read against the change list) |
| S47 | integration (two keys, all three interfaces) |
| S49 | **e2e** (the single smoke module below) |
| S50 | integration (a `QUEUED` backup-sourced export cancelled; the backup loop's drain) |

**E2E tasks (tester, `tests/smoke/test_job_resume_cancel.py`, planned)**

- One module, one way to make a job `FAILED` (Q21): write an import archive with a valid manifest and one corrupt line into the namespace's export directory of the smoke data directory (the format helper is [test_import_worker.py](../../../tests/test_import_worker.py) `_make_archive`), start `POST /import` into a new collection name with `on_error` set to `fail`, and wait for `FAILED` with the archive still present. A resume re-runs it and fails again, which is enough to prove `FAILED` to `QUEUED`; repairing the archive file between failure and resume (the reader opens the path at run time, Q21) lets one resumed job reach `DONE`.
- Resume one failed job per interface (REST `httpx`, `fastmcp.Client`, `jobs resume --json` as a subprocess) and compare the bodies (S1); resume with the archive unlinked on each (S4); resume a `DONE` export for the conflict text (S6); an unknown id on each (S7, S19); cancel a `DONE` export on each (S17, exit 0 `already DONE`); `jobs resume --wait` on a job that fails again exits 1 (S34).
- Resume then cancel straight away on each interface and read the result with `get_job`, `jobs show` and `GET /jobs/{id}` (S16, S49). The 5 s tick makes a cancel while `QUEUED` very likely but not certain; if the cancel answers `CANCELLING` (promoted first) the test retries with a fresh failed job, at most three times, and the deterministic proof stays the integration test (Q22).
- After the module lands, re-measure the child-suite floor `_EXPECTED_MIN_PASSED` and its comment in [test_rest.py](../../../tests/smoke/test_rest.py) (91 today), as S4 and S5 did (Q23).
- The docker CLI smoke ([test_docker_cli.py](../../../tests/smoke/docker/test_docker_cli.py)) needs no change (Q29).

**Manual tests** (the repo's convention is `#manual_test` bullets in the tasks file; no separate manual-test document exists)

- **Agent flow (S1, S16, S49):** a real MCP agent starts an import, sees it fail, calls `resume_job`, then `cancel_job`, and reads the result with `get_job`.
- **Restart (S26):** kill a server with a long export or import running, restart, `jobs show` the `FAILED` `process_restart` job, `jobs resume` it, and for an import confirm it continues after the lines already consumed; for an export confirm the resumed run starts over and the finished archive holds each document once (S51).
- **Real cancel (S24):** cancel a long running import on a big collection; observe the `CANCELLING` lag, the partial collection that stays, `jobs cancel --wait` progress, and that `jobs resume` of the `CANCELLED` job is refused; also try `jobs cancel` on a running migration, a community rebuild and a metadata reindex and read the conflict texts (S25, S54).
- **Terminal (S33, S35):** `jobs cancel` in a real terminal: no prompt, `already <STATUS>` on a finished job, exit code 0 in a shell script; `--wait` progress on stderr with `--json | jq`.
- **S45, S46:** [BREAKING.md](../../../BREAKING.md) and its index rows read correctly; case-insensitive stale-claim greps over the live docs (exempt: the existing [BREAKING.md](../../../BREAKING.md) entries, [CHANGELOG.md](../../../CHANGELOG.md), `Documentation/Completed/*` and `Documentation/Backlog/**`) for "25 tools", "25 total", "21 tools always register", "16 schema-validated", "21 `ServiceErrorKind`", "REST-only" next to resume or cancel, `Unknown job status`, `current_status`, the resume `error` key, "21 kinds in all", and the removed or renamed symbols `JOB_STORE_WRITE_FAILED_DETAIL`, `_SYNC_JOB_NOT_CANCELLABLE_DETAIL`, `_DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL` and (for the jobs route) `INTERNAL_ERROR_DETAIL` (the `INTERNAL_ERROR_DETAIL` of `mcp.py` stays).

**Done when**

- [ ] The smoke run fails a job, resumes it and cancels it, and reads the result through REST, MCP and the CLI; bodies agree at each step — S1, S16, S49
- [ ] The resume errors (archive gone, not `FAILED`, unknown id) and the finished-job cancel agree on all three interfaces — S4, S6, S7, S17, S19
- [ ] `jobs resume --wait` on a job that fails again exits 1 — S34
- [ ] The smoke floor `_EXPECTED_MIN_PASSED` and its comment are re-measured after the module lands — no scenario (Q23)
- [ ] Manual checks pass: the agent flow, the restart and resume, the real cancel, the terminal run, and [BREAKING.md](../../../BREAKING.md), its index rows and the docs against the stale-claim greps — S24, S25, S26, S33, S35, S45, S46, S51
- [ ] Close-out: the Documentation update list is worked through (the three test-read pages already landed with the tool registration), the C5 `.tsp` and its emitted `.openapi.yaml` already moved from `api-contracts/` to [tsp_contract](../../../tsp_contract) (BE-18), [learnings.md](../../../learnings.md) is updated as the root [CLAUDE.md](../../../CLAUDE.md) requires, [CLAUDE.md](../../../tests/CLAUDE.md) and [200_testing_strategy.md](../../Architecture/200_testing_strategy.md) list the new smoke module, and the default suite, `uvx ruff@0.17.3 check .` and the 85% coverage gate pass — no scenario (close-out)

---

## Documentation update

Docs the feature touches — the tasks file's close-out task works through this list. List only real files. Each file carries a reason: *new feature* / *contradiction with code* / *no change needed*. One rule for every entry: *contradiction with code* = the doc conflicts with the code today; *new feature* = the doc is accurate today and must be created or changed for this feature, which includes a statement that becomes false at cutover; precedence contradiction > new feature > no change needed. Line numbers are from the investigation and are re-checked at close-out. Three pages are read by tests ([README.md](../../../README.md), [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md), [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md): their tool count and tool table are pinned by `test_readme_contract.py` and `test_mcp_tool_count_docs.py`), so their count edits land with the tool registration, not at close-out. Every edited page's `Last reviewed` / `Next review` dates move, as [990_documentation_index_and_contribution_guide.md](../../Architecture/990_documentation_index_and_contribution_guide.md) requires.

- [ ] [06_job_resume_and_cancel-brief.md](./06_job_resume_and_cancel-brief.md) — *no change needed* (source brief; it already carries the owner decisions Q15 and Q16 and the corrected migration-resume sentence, updated together with this plan, and its `## References` back-link to this plan is in place)
- [ ] [06_job_resume_and_cancel-team-plan.md](./06_job_resume_and_cancel-team-plan.md) — *new feature* (this file)
- [ ] [roadmap.md](./roadmap.md) — *new feature* — tick roadmap S6 (line 62) and add the Plan and Tasks links in the landing commit
- [ ] [AGENTS.md](../../../AGENTS.md) — *new feature* — line 65 (the `services/` list gains the resume and cancel commands and methods), line 82 (the 25-tool list and count become 27 with `resume_job` and `cancel_job`), line 86 (the `jobs` subcommand list gains `resume` and `cancel`, if it names them)
- [ ] [README.md](../../../README.md) — *new feature* — line 214 (25 total, 21 always register, become 27 and 23) and the tool list ([test_readme_contract.py](../../../tests/test_readme_contract.py) requires every tool name backticked)
- [ ] [20_application_service_layer_with_enforced_boundaries_and_interface_parity.md](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) — *new feature* — a new dated Amendment for S6 (resume and cancel on `JobsService`, the five new kinds and the closed set of 26, the resume error-shape change, the kind rules in [jobs/model.py](../../../archon_search/jobs/model.py), the service's one log line); its S5 text stays
- [ ] [110_component_catalog_and_layer_breakdown.md](../../Architecture/110_component_catalog_and_layer_breakdown.md) — *new feature* — line 144 (the [services/jobs_service.py](../../../archon_search/services/jobs_service.py) row gains resume and cancel), line 173 (the [routes_jobs.py](../../../archon_search/server/routes_jobs.py) row), line 206 ("two subcommands" becomes four), lines 171, 173 and 174 (21 `ServiceErrorKind`s becomes 26), line 155 (the [mcp.py](../../../archon_search/server/mcp.py) row, "16 … tools validate" becomes 18), line 278 (the [types.py](../../../archon_search/types.py) row says `cancel_requested` is "set by `DELETE /jobs/{id}`"; a `QUEUED` cancel sets it too), line 238 (the [store.py](../../../archon_search/jobs/store.py) row says a legacy `QUEUED` row would be "neither cancellable nor evictable" and that `DELETE /jobs/{id}` sets `cancel_requested` with its `CANCELLING` only; a `QUEUED` cancel now settles to `CANCELLED` and sets it there too), line 135 (the [service_error.py](../../../archon_search/services/service_error.py) row: "21 kinds in all" becomes 26 with the five new kinds, and its constants list gains the three moved texts and `REST_INTERNAL_ERROR_DETAIL`), lines 173 and 177 (the `routes_jobs` row names `JOB_STORE_WRITE_FAILED_DETAIL`, which is deleted; line 177 names the route module's `INTERNAL_ERROR_DETAIL`, now `REST_INTERNAL_ERROR_DETAIL` in `services/service_error.py`)
- [ ] [120_services_and_integration_architecture.md](../../Architecture/120_services_and_integration_architecture.md) — *new feature* — line 76 (25 total becomes 27 and the tool table gains the two tools), line 35 (the route table rows for resume and delete)
- [ ] [130_data_architecture_and_persistence.md](../../Architecture/130_data_architecture_and_persistence.md) — *new feature* — line 108 names `resume_job` and `delete_job` as the persist-failure routes; the `OSError` mapping now lives in `JobsService` and the routes keep the `500` envelope; the line also names the deleted alias `JOB_STORE_WRITE_FAILED_DETAIL` (the text is `REST_INTERNAL_ERROR_DETAIL` in `services/service_error.py`)
- [ ] [140_error_handling_strategy.md](../../Architecture/140_error_handling_strategy.md) — *new feature* — line 79 (`resume_job` answers `{"error": "not_found"}`, false at cutover), line 105 (the persist-failure row names `resume_job` and `delete_job` as the routes that map the store error; that mapping moves into `JobsService`), line 87 (21 kinds becomes 26; the new kinds' texts), line 104 (the `500` row for `DELETE` with an unrecognized `JobStatus` is deleted with the branch), lines 99 and 100 (the `_SYNC_JOB_NOT_CANCELLABLE_DETAIL` and `_DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL` names move to `services/service_error.py` without the underscore), line 105 (also names the deleted alias `JOB_STORE_WRITE_FAILED_DETAIL`), line 164 (the cancel handshake lists `{PENDING, RUNNING}`; add the `QUEUED` to `CANCELLED` step and the migration refusal)
- [ ] [200_testing_strategy.md](../../Architecture/200_testing_strategy.md) — *new feature* — the smoke section (line 155 lists the smoke modules) gains the resume and cancel module; lines 59 and 92 (parity and the integration tests that name [test_jobs_list_resume.py](../../../tests/test_jobs_list_resume.py))
- [ ] [520_api_design_and_contracts.md](../../Architecture/520_api_design_and_contracts.md) — *new feature* — line 43 (25 total becomes 27 and the list gains the two tools), line 46 (the REST-only list loses `POST /jobs/{job_id}/resume` and `DELETE /jobs/{job_id}`), the mirrored pairs gain `resume_job` ↔ `POST /jobs/{job_id}/resume` and `cancel_job` ↔ `DELETE /jobs/{job_id}`
- [ ] [530_technical_debt_refactoring_roadmap.md](../../Architecture/530_technical_debt_refactoring_roadmap.md) — *new feature* — API-3 (line 28) no longer lists `jobs` (resume + cancel) as MCP gaps; API-4 (line 29) "16 schema-validated MCP tools" becomes 18
- [ ] [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) — *new feature* — line 284 (the DELETE row: add the `QUEUED` case and the `200` versus `202` rule), line 285 (the resume row: "from its last checkpoint" is true for imports only; `{"error": "job_not_resumable"}` becomes the `detail` bodies and the texts; the `422` for an export tmp file goes), the DELETE row also names the `409` for a migration, community-rebuild or metadata-reindex job, line 543 (25 tools becomes 27, the tool table gains two rows; guarded by [test_mcp_tool_count_docs.py](../../../tests/test_mcp_tool_count_docs.py)), line 493 (the `ServiceErrorKind` count), the CLI table (line 630: `jobs` row gains `resume` and `cancel`), line 281 (names the deleted alias `JOB_STORE_WRITE_FAILED_DETAIL`)
- [ ] [990_documentation_index_and_contribution_guide.md](../../Architecture/990_documentation_index_and_contribution_guide.md) — *new feature* — the interface-parity row lists S6's artefacts, and the review dates of every page above
- [ ] [100_jobs_and_async_operations.md](../../UserManual/100_jobs_and_async_operations.md) — *new feature* — line 75 ("two subcommands, `list` and `show`" becomes four), line 131 (the resume row states the `detail` bodies and the status-naming text), line 132 (the DELETE row pins the `QUEUED` `500`; it becomes the `QUEUED` to `CANCELLED` rule), lines 164–168 (resume and cancel are no longer REST-only: the MCP section's "two tools" becomes four, with `resume_job` and `cancel_job`, and the CLI section gains `jobs resume` and `jobs cancel` with `--wait` and the exit codes), line 67 (`CANCELLING` / `CANCELLED`: "a `DELETE /jobs/{id}` on an active job sets `CANCELLING`") and line 132 gain the rule that a running migration, community rebuild or metadata reindex cannot be cancelled (`409`), the resume row's `422` is for imports only
- [ ] [90_export_import.md](../../UserManual/90_export_import.md) — *contradiction with code* — lines 148 and 153: export is not a checkpointed job today (it re-streams into an append-mode temp file, it does not "re-open" it), and after Q16 a resumed export starts over; the import wording (resume after the last consumed line) stays; also *new feature*: lines 153 and 155 name only `POST /jobs/{job_id}/resume` and `DELETE /jobs/{job_id}` (add the MCP tools and CLI commands), the resume text loses "the backing file is gone" for exports, and the cancel text keeps its "never rolls anything back" statement as the basis of the `cancel_job` warning, plus two notes: a cancelled resumed import that stopped mid-`ingesting` lets a new import of that name through to its `already exists` failure (S52), and a `QUEUED` export cancelled after a restart leaves its partial temp file on disk (S53)
- [ ] [00_index.md](../../UserManual/00_index.md) — *new feature* — line 40 "(cancel and resume are REST-only)"
- [ ] [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md) — *new feature* — line 15 (25 tools becomes 27, 21 becomes 23), line 16 ("the 16 search, ingest, collection, document, and job tools validate" becomes 18), line 21 (the list of tools outside the core set), line 47 (a thin-adapter bullet beside `list_jobs` and `get_job`), line 110 (25 entries becomes 27; guarded by [test_mcp_tool_count_docs.py](../../../tests/test_mcp_tool_count_docs.py)), the tool table, the first tool annotations
- [ ] [06_error_handling.md](../../DeveloperGuide/06_error_handling.md) — *new feature* — line 169 (the `QUEUED` `500` text, accurate today, false at cutover), the 409 row at line 32, the `409` and `422` rows (the `422` is import-only), the MCP code table gains `job_not_resumable`, `job_not_failed`, `source_not_found` and `job_not_cancellable`, lines 110 and 133 ("16 schema-validated tools" becomes 18)
- [ ] [07_versioning_and_breaking_changes.md](../../DeveloperGuide/07_versioning_and_breaking_changes.md) — *new feature* — line 15 ("The 16 … MCP tools validate return values" becomes 18)
- [ ] [01_overview.md](../../DeveloperGuide/01_overview.md) — *new feature* — line 26 (the schema-validation row names `JobResponse`; the tool count it implies)
- [ ] [03_breaking_changes_index.md](../../MigrationGuide/03_breaking_changes_index.md) — *new feature* — one new NR row per [BREAKING.md](../../../BREAKING.md) entry (NR-109 is the last one today); the page also states the totals in prose (174 [BREAKING.md](../../../BREAKING.md) headings at line 17, 109 indexed entries at line 32), which move with the new entries and rows
- [ ] [BREAKING.md](../../../BREAKING.md) — *new feature* — `[next release]` entries, one per change surface: (1) the two new MCP tools and the count change (25 to 27, 21 to 23), (2) the two new CLI commands, (3) the REST changes: the resume error body (`error`, `reason` and `current_status` become `detail`, with the not-`FAILED` text naming the status) `DELETE` of a `QUEUED` job (`500` becomes `200` `CANCELLED`), `DELETE` of a `RUNNING` or `CANCELLING` migration job and of an unfinished community-rebuild or metadata-reindex job (`202` becomes `409`) and the resume of a `FAILED` export (no `422` for a gone temp file; the run starts over from an empty temp file), with the note that cancelling a resumed import that failed mid-`ingesting` lets a new import of that name through to its `already exists` failure (S52)
- [ ] [CLAUDE.md](../../../tests/CLAUDE.md) — *new feature* — the smoke-lane paragraph gains the new smoke module; the `tests/services/`, `tests/parity/` and thinness entries (lines 68, 69 and 71) gain resume and cancel
- [ ] [learnings.md](../../../learnings.md) — *new feature* — read before the work and updated at close-out as the root [CLAUDE.md](../../../CLAUDE.md) (Memory and learning) requires, within its caps
- [ ] [CLAUDE.md](../../../CLAUDE.md) — *new feature* — the `tsp_contract/` rule is applied: the eight internal `.tsp` files of this slice are already there, and the C5 `.tsp` with its emitted `.openapi.yaml` moved there with BE-18
- [ ] [90_incident_runbook.md](../../OperatorGuide/90_incident_runbook.md) — *new feature* — line 47 (step 2, `DELETE /jobs/{job_id}`) says a `QUEUED` export, import or migration job is not cancellable (`500` `"Unknown job status: QUEUED"`) and describes the `202` `CANCELLING` outcome for a running job; after cutover a `QUEUED` bulk job answers `200` `CANCELLED`, a running or cancelling migration and an unfinished community-rebuild or metadata-reindex job `409`; the CLI and MCP alternatives are added
- [ ] [CHANGELOG.md](../../../CHANGELOG.md) — *no change needed* — history only; the new entries belong in [BREAKING.md](../../../BREAKING.md)

**Consulted (read-only)**

- [05_jobs_get_and_list-brief.md](./05_jobs_get_and_list-brief.md), [05_jobs_get_and_list-team-plan.md](./05_jobs_get_and_list-team-plan.md), [05_jobs_get_and_list-tasks.md](./05_jobs_get_and_list-tasks.md), [04_route-team-plan.md](./04_route-team-plan.md) — roadmap S4 and S5 precedent for the pattern, the contract layout, the counts and the documentation list
- [00_service_layer_foundation_brief.md](./00_service_layer_foundation_brief.md) — rules C1–C14
- [D1-D2-collection-export-import-plan.md](../../Completed/D1-D2-collection-export-import-plan.md), [D1-D2-collection-export-import-brief.md](../../Completed/D1-D2-collection-export-import-brief.md) — origin of the resume contract (history, exempt from the stale-claim greps)
- [100_system_architecture_overview.md](../../Architecture/100_system_architecture_overview.md), [40_backup_restore_disaster_recovery.md](../../OperatorGuide/40_backup_restore_disaster_recovery.md), [03_world_class_roadmap.md](../03_world_class_roadmap.md) — context on jobs, resume and cancel; no statement to change
- [05_jobs_get_and_list-c6-mcp-jobs-tools.tsp](../../../tsp_contract/05_jobs_get_and_list-c6-mcp-jobs-tools.tsp) — the S5 contract that states 25 and 21; history, not edited

---

## Open questions

No question is open. Q15, Q16 and Q31, which the brief left undecided or review found, were decided by the owner on 2026-12-15 (all three are in the decision log below with the code facts checked behind them); every other question is answered below from the code, the brief's decisions or a sibling precedent, and where the answer is a design call it is marked *proposal* and the owner can overrule it at review without reopening the rest.

**Kinds of question** (so the count stays honest): *owner decision*: Q15, Q16, Q31 (2026-12-15); *lookup* (a fact read from cited code, no choice): Q5, Q7, Q27; *derived* (the brief's Key Decisions or Acceptance, a sibling precedent or an existing pin fixes the answer): Q2, Q4, Q8, Q9, Q10, Q13, Q14, Q19, Q20, Q23, Q24, Q25, Q26, Q28, Q29; *plan proposal* (a design call grounded in the cited code): Q1, Q3, Q6, Q11, Q12, Q17, Q18, Q21, Q22, Q30.

**Resolved questions (decision log)**

- **Q1** — Brief, verbatim: "**Exact `detail` text** of each resume error and its HTTP status (404, 409, 422); the MCP code per case (`job_not_found`, `job_not_resumable`, `job_not_failed`, `source_not_found`, others?) and whether `ServiceErrorKind` needs new members." → *proposal*: five new kinds (C2): not resumable `409` `job_not_resumable` (`only export, import, and migration jobs support resume`, REST's existing `reason` text), not `FAILED` `409` `job_not_failed` (a caller text naming the status, for example `job is QUEUED; only a FAILED job can be resumed`), source missing `422` `source_not_found` (imports only, `source archive not found; cannot resume`), not cancellable `409` `job_not_cancellable` (five caller constants after Q31: the two existing REST texts and, for a running migration, `a running migration cannot be cancelled; it cannot stop safely`, Q15; Q31 adds `a running community rebuild cannot be cancelled; it cannot stop safely` and `a running metadata reindex cannot be cancelled; it cannot stop safely`) and store write failed `500` `internal_error` (`internal error`); `job_not_found` (`404`, `not_found`) is reused. Closed set 21 to 26. The old `ServiceErrorKind.INTERNAL` cannot carry the write failure because its fixed text is "search failed". Every REST body is `{"detail": text}` → C2, S4–S8, S11, S30, S41.
- **Q2** — Brief, verbatim: "**REST status for a `QUEUED` cancel**: `200` (already settled) or `202`." → *derived*: `200`. A `QUEUED` job has no task, so the call settles it (`CANCELLED`, terminal) before it answers, which is what `200` means for a terminal job; `202` stays for a job that is or becomes `CANCELLING`. The service returns the job only and the adapter derives the code from its status (`CANCELLING` → `202`, anything else → `200`), so a race that finds the job promoted (`CANCELLING`) answers `202` and one that finds it finished answers `200` → C1, C5, S14, S15, S20.
- **Q3** — Brief, verbatim: "**`--wait` exit codes**: `jobs resume --wait` follows `jobs show` (1 for `FAILED`, `FAILED_EXPIRED`, `CANCELLED`); what `jobs cancel --wait` returns when the job ends `DONE` or `FAILED` before the cancel lands." → *proposal*: `jobs resume --wait` follows `jobs show`: `0` for `DONE`, `1` for `FAILED`, `FAILED_EXPIRED` and `CANCELLED`. `jobs cancel --wait` exits `0` for every terminal status it reaches (`CANCELLED`: the cancel landed; `DONE`, `FAILED`, `FAILED_EXPIRED`: the job ended first, the idempotent outcome), by the same reasoning as the brief's finished-job decision (a script that cancels "if still running" must not fail after a race); a transport or HTTP error exits `1`; a timeout or interrupt exits `0` after the helper's own timeout or interrupt message, as `jobs show --wait` does → C7, S34, S35.
- **Q4** — Brief, verbatim: "**Where the "cancellable" and "resumable" kind rules live** (job model next to `KIND_FILTER_CLASSES`) so a new job class cannot be forgotten." → *derived* from the roadmap S5 precedent and the brief: [model.py](../../../archon_search/jobs/model.py) beside `KIND_FILTER_CLASSES` — a resumable class set (export, import, migration) and not-cancellable rules (sync and description while not finished; migration while `RUNNING` or `CANCELLING`) — with a guard test over the kind table; the route module's `isinstance` chains go → C3, S42.
- **Q5** — Brief, verbatim: "**Service construction**: reuse `build_jobs_service_from_state`; check that MCP's `create_app` gets the same store object as REST." → *lookup*: yes. REST builds per request with `build_jobs_service_from_state`; MCP reuses the one lazy service of `_shared_jobs_service()`; [app.py](../../../archon_search/server/app.py) passes `app.state.job_store` (the store given to `create_app`) to the MCP app at every mount path; nothing new in [container.py](../../../archon_search/services/container.py) → C4.
- **Q6** — Brief, verbatim: "**MCP annotations** for the two write tools (destructive hint for `cancel_job`) and whether `cancel_job` needs the in-flight task handle (REST cancel does not use one today)." → *proposal*: no task handle (REST cancel is a store transition the task polls; verified). Annotations: no tool sets any today ([mcp.py](../../../archon_search/server/mcp.py)), and FastMCP 4.1.4 accepts them on `tool`. Set them on these two only: both writes (not read-only) and closed-world, `cancel_job` destructive and idempotent, `resume_job` not destructive; pinned by an integration test on the listed tools; the first use is noted in the DeveloperGuide. If the owner prefers no new convention the annotations are dropped and only the description warns → C6, S27.
- **Q7** — Brief, verbatim: "**Missing job store on MCP**: answer like `get_job` (S5)." → *lookup*: answers like `get_job` (`job store not configured`, code `internal_error`); both tools register regardless of other features → C4, C6, S28.
- **Q8** — *Return shape and synchronicity of the service.* → *derived* from S5: a bare domain job, synchronous methods with no `await` between the read, the checks and the write (the import archive check is the same synchronous `Path.exists()` the handler makes today), so the read-check-transition sequence is effectively atomic on the one event-loop thread and the store's compare-and-set is the second guard; no outcome dataclass is needed because the REST status derives from the returned status (Q2) → C1.
- **Q9** — *Does a `QUEUED` cancel set `cancelled_before_start`?* → *derived*: no, only `cancel_requested`; the load-time recovery reads the flag only for `CANCELLING` rows and a `QUEUED` to `CANCELLED` row is terminal; the maintenance loop reads `cancel_requested` for ingest retry chains only → C1, S15, S23.
- **Q10** — *Does resume clear stale `error`, `result` or the cancel flags?* → *derived* (roadmap D5, "everything else follows REST"): no; the transition changes the status only, as today. A resumed job's body keeps its old `error` until the task ends (Known limitations); changing that is a wire change outside the brief → C1, S12.
- **Q11** — *Cancel race with the scheduler: how many retries.* → *proposal*: when the compare-and-set misses (the job's status changed since the read), re-read and apply the rules to the new status once more; two attempts at most, and after a second miss return the re-read job as it is (the idempotent answer). A promoted `QUEUED` job is thereby cancelled as `RUNNING`. In-process the race cannot interleave (the service has no `await`), so the retry is the defence against any other writer and is tested on a store that makes the compare-and-set miss → C1, S20, S21.
- **Q12** — *Where the persist-failure cause is logged.* → *proposal*: in the service, once, with the exception text and traceback, at the point it catches the store error; it then raises the store-write-failed kind from the exception (the cause rides on `__cause__`, the text stays fixed). `ServiceError` carries no log text and the adapters would need the exception, which they do not receive; logging in the service gives one site for REST and MCP and is the only log line the service writes, so the module docstring changes from "logs nothing" to "logs only a store write failure" → C1, C2, S10, S22, S48.
- **Q13** — *REST identity: `request.state.namespace` today.* → *derived* from roadmap S3–S5: `caller_identity` ([authz.py](../../../archon_search/server/authz.py)); the API-key middleware stamps the namespace on every authenticated request, so production behaviour is identical → C5, S31.
- **Q14** — *Cancel of a `QUEUED` job of a kind nothing schedules, and the rule order.* → *derived*: the order of the handler stays (not found, terminal, not-cancellable rule, status): a `QUEUED` sync or description job answers the conflict, a `QUEUED` migration job does not (Q15); an unfinished community-rebuild or metadata-reindex job answers the conflict too (Q31). For any other kind a `QUEUED` job goes to `CANCELLED`; on a live store only export, import and migration jobs can be `QUEUED` (the load-time recovery fails the rest), and the existing legacy-row test stays valid → C1, S15, S18.
- **Q15** — *A cancelled `RUNNING` migration never reaches `CANCELLED`.* → *owner decision, 2026-12-15, option B*: cancelling a migration job that is `RUNNING` or `CANCELLING` is refused on every interface with a conflict (REST `409`, MCP `job_not_cancellable`, CLI the server text and exit 1), text `a running migration cannot be cancelled; it cannot stop safely`. It is a third not-cancellable rule beside sync and description, served by the same service path and the same kind (a third caller constant, and Q31 adds two more; the closed set stays 26), so no new `ServiceErrorKind` is needed; `_migration_task` is not changed (rejected: keeping the silent `202`, or teaching the task to stop). Checked first: a migration job is created `RUNNING` and is `QUEUED` only after a resume; a `QUEUED` migration job has never started, so it still goes straight to `CANCELLED` and a finished one answers the idempotent `200` (the terminal check runs first); nothing in the code argues against that. REST behaviour change (`202` to `409`), so a [BREAKING.md](../../../BREAKING.md) entry → C1, C2, C3, C5, S15, S17, S25.
- **Q16** — *An export resume does not continue from its checkpoint.* → *owner decision, 2026-12-15, option C*: a resumed export always starts over from a clean temp file; the export's `progress` is informational and no longer blocks a resume, so the source-missing `422` for an export whose temp file is gone disappears and `source_not_found` (text `source archive not found; cannot resume`) applies to imports only. Imports and migrations resume unchanged. Checked in the code: a resume and a first run reach `_export_task` through the same dispatch with no resume flag, the task's first step already sets progress to zero, and `ExportArchiveWriter` opened its temp file in append mode (and deletes it on an exception), so the change is to open it truncating: a fresh run has no file (no-op), a run after an ordinary failure has none, and a run after a restart finds a stale one and empties it; the archive then holds each document once. A task change in [export_archive.py](../../../archon_search/jobs/export_archive.py) (and the `_export_task` lifecycle text in [routes_export.py](../../../archon_search/server/routes_export.py)) is in scope, and a REST behaviour change (a failed export with a checkpoint used to answer `422`, now `202`), so a [BREAKING.md](../../../BREAKING.md) entry → C1, C2, C5, S2, S4, S51.
- **Q17** — *CLI text output.* → *proposal*: `jobs resume` and `jobs cancel` print the job with the existing detail printer used by `jobs show`; `jobs cancel` prints the line `Job <id> already <STATUS>.` and then the same detail for a `200` with `DONE`, `FAILED` or `FAILED_EXPIRED`, and the detail alone for `CANCELLED` and `CANCELLING`; all on stdout, errors on stderr; no follow-up hint → C7, S32, S33.
- **Q18** — *How `--wait` and the success statuses are implemented.* → *proposal*: both commands poll with `_poll_job_to_end` in text and in `--json` mode (the text-mode `_poll_job` exits 1 for every non-`DONE` end, which is wrong for cancel), print the final job, and apply their own exit rule (Q3); `--json` progress goes to stderr through the helper's existing opt-in `echo`; the one-status constant of `jobs show` is replaced by a set of the two success statuses in these commands → C7, S34, S35, S36.
- **Q19** — *Job id quoting, request timeout, hints.* → *derived*: the id is placed in the URL raw, like `jobs show`; job ids are UUIDs and the sibling norm does not quote them. The default httpx timeout applies (both calls are one store write, no collection lock; the handlers take none). No `jobs show` hint is printed after the call; the id is already known to the caller → C7, S37.
- **Q20** — *The unexpected-body guard.* → *derived* ("never a second convention"): `show_cmd` and `list_cmd` each repeat the block; the new commands share one private helper in [jobs_cmd.py](../../../archon_search/cli/jobs_cmd.py) rather than add a third and fourth copy; the old two are not refactored in this slice → C7, S36.
- **Q21** — *How the smoke run makes a job `FAILED`.* → *proposal*: a crafted import archive with one corrupt line, imported with `on_error` set to fail into a new collection, on the shared smoke server (option B of the investigation); a dedicated server with a hand-edited store file (option A) is closer to a real restart but boots a second server, so the real restart stays a manual check (S26). Checked: `_import_task` builds `ImportArchiveReader(Path(job.archive_path))` ([routes_export.py](../../../archon_search/server/routes_export.py)) and the reader opens the archive from that path on every `read_manifest` and `iter_docs` call ([export_archive.py](../../../archon_search/jobs/export_archive.py)), so a file repaired between failure and resume is the one the resumed run reads → S49.
- **Q22** — *Smoke determinism of resume then cancel.* → *proposal*: accept either path in the smoke test only through a bounded retry with a fresh failed job (the 5 s tick makes a `QUEUED` cancel very likely, not certain); a job promoted first ends as its task ends (it fails again quickly, so `CANCELLED` is not guaranteed on that path). The deterministic proof is the integration test with a short or paused scheduler → S16, S49.
- **Q23** — *The smoke floor.* → *derived*: `_EXPECTED_MIN_PASSED` is 91 in [test_rest.py](../../../tests/smoke/test_rest.py) today; it is re-measured after the new module lands and the comment above it updated, as earlier slices did.
- **Q24** — *Tests that pin the tool count beyond the two the brief names.* → *derived*: besides [test_readme_contract.py](../../../tests/test_readme_contract.py) and [test_mcp_slice1_be3.py](../../../tests/integration/test_mcp_slice1_be3.py), the `== 21` literals of [test_mcp_explain.py](../../../tests/server/test_mcp_explain.py), [test_mcp_update_collection.py](../../../tests/server/test_mcp_update_collection.py) and [test_mcp_export.py](../../../tests/test_mcp_export.py) become 23, with their comments and the renamed test names of the be3 file, whose expected tool-name list (around line 123, it names the jobs tools) gains `resume_job` and `cancel_job` too; [test_mcp_tool_count_docs.py](../../../tests/test_mcp_tool_count_docs.py) derives its counts from the registered tools and needs no edit. Deriving every pin is a follow-up outside the slice → S45.
- **Q25** — *Where the `.tsp` and `.openapi.yaml` live.* → *derived*: the root [CLAUDE.md](../../../CLAUDE.md) names `tsp_contract/`, so the eight internal `.tsp` files are saved there now and compile there with `--no-emit`; the HTTP pair stays in `api-contracts/` (the only place `@typespec/http` resolves, [package.json](./api-contracts/package.json); a compile from `tsp_contract/` fails on that import) and moved to `tsp_contract/` with BE-18, as S5's did.
- **Q26** — *Docs beyond the brief's list.* → *derived*: in scope, the pages in *Documentation update*, an ADR 20 Amendment (as roadmap S1–S5) and [BREAKING.md](../../../BREAKING.md) entries, one per change surface with an index row each; [CHANGELOG.md](../../../CHANGELOG.md) stays unchanged.
- **Q27** — *Does the layer-boundary allowlist change?* → *lookup*: the allowlist in [test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py) holds four edges into `routes_jobs` (from [_collection_job.py](../../../archon_search/server/_collection_job.py), [routes_collections.py](../../../archon_search/server/routes_collections.py), [routes_graph.py](../../../archon_search/server/routes_graph.py), [routes_sync.py](../../../archon_search/server/routes_sync.py)). When the wire texts move to `services/`, each of those modules still imports other names from the route module (`_persist_job_status`, `JOB_SUPERSEDED_DETAIL`, `REINDEX_FAILED_DETAIL`, `IngestRequest` and the task helpers), so no edge disappears and no entry is deleted, but the stored reasons go stale for [routes_graph.py](../../../archon_search/server/routes_graph.py) ("and an error detail": it keeps only `_persist_job_status`) and read loosely for `_collection_job.py` and `routes_sync.py` (they keep `JOB_SUPERSEDED_DETAIL`), so the three reason strings are updated in the same task (the test compares edges, not reasons); the test fails on a stale entry, so it is re-run after the migration → S40.
- **Q28** — *Counts beyond the tool count.* → *derived*: the closed set of `ServiceErrorKind` goes 21 to 26 and "16 schema-validated MCP tools" goes to 18 (both new tools render through `JobResponse` inside `except ValidationError`), in every page that states them (the Documentation update list) → S45.
- **Q29** — *Does the docker CLI smoke need a resume or cancel check?* → *derived*: no; the host smoke module covers the commands and the brief does not ask for it → Tester.
- **Q30** — *The CLI's `already <STATUS>` line for `CANCELLED`.* → *proposal*: a `200` with status `CANCELLED` is both a fresh cancel of a `QUEUED` job and a repeat cancel, and REST cannot tell them apart; the CLI prints the `already <STATUS>.` line (then the detail) only for `DONE`, `FAILED` and `FAILED_EXPIRED`, and the detail alone for `CANCELLED`; exit code 0 either way, so the brief's acceptance ("exits 0 and prints the final status") holds. If the owner wants the exact `already CANCELLED` wording, the service must return an outcome that says whether this call changed the job → C7, S33.
- **Q31** — *Do community-rebuild and metadata-reindex jobs get the same refusal as a running migration?* → *owner decision, 2026-12-15, option B* (found in review cycle 1): cancelling a community-rebuild or metadata-reindex job that is not finished is refused on every interface with a conflict (REST `409`, MCP `job_not_cancellable`, CLI the server text and exit 1), one text per kind in the style of Q15: `a running community rebuild cannot be cancelled; it cannot stop safely` and `a running metadata reindex cannot be cancelled; it cannot stop safely`. Checked first: `_community_rebuild_task` ([routes_graph.py](../../../archon_search/server/routes_graph.py)) and the metadata-reindex task ([routes_collections.py](../../../archon_search/server/routes_collections.py)) never read `CANCELLING`, so the old `202 CANCELLING` was ignored and the task ended `DONE` or `FAILED`, while the `CANCELLING` row kept blocking a new rebuild or reindex of the collection. Unlike a migration, both jobs are created `RUNNING` by their route, run in that route's task and are never `QUEUED` or `PENDING` on a live store (a legacy `QUEUED` row is failed at load), so no straight-to-`CANCELLED` branch exists; the rule is "refuse while not finished" like sync and description (a terminal job is still returned unchanged first). Same service path and the same kind (two more caller constants, five in all; the closed set stays 26), no change to either task. A REST behaviour change (`202` to `409`), so it joins the migration entry in [BREAKING.md](../../../BREAKING.md); rejected: keeping the silent `202` and documenting it → C1, C2, C3, C5, C6, C7, S54.

---

## References

- **Brief:** [06_job_resume_and_cancel-brief.md](./06_job_resume_and_cancel-brief.md)
- **Tasks:** [06_job_resume_and_cancel-tasks.md](./06_job_resume_and_cancel-tasks.md)
