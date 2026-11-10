# Feature Brief: Jobs get and list on one shared service (REST, MCP, CLI)

**Story Points:** 13 — estimated 2026-11-10 with /estimate

Slice S5 of the [interface parity roadmap](./roadmap.md). It follows the rules C1-C14 of [Brief 00](./00_service_layer_foundation_brief.md) and the pattern of slices S1-S4 (latest: [S4 brief](./04_route-brief.md)). The roadmap line (roadmap S5, [roadmap.md](./roadmap.md) line 61) reads "MCP new; CLI converge (`jobs show` and `jobs status` overlap)". Moving the job read logic out of the REST handlers into a service is in scope, as S3 and S4 did for explain and route, because the filter, sort, cursor and namespace logic lives only in `routes_jobs.py` and a second and third copy would break principle 1.

## Problem

An MCP agent that starts a job (`export_collection`, `import_collection`, and every job-returning tool in S16-S24) cannot find out whether it finished, because MCP has no tool to read a job. REST (`GET /jobs`, `GET /jobs/{job_id}`) and the CLI (`jobs list`, `jobs show`, `jobs status`) can. The CLI has two commands, `jobs show` and `jobs status`, that fetch the same endpoint and exit the same way. The list endpoint also has three silent defects that every new interface would copy.

## Goal

An agent, an operator and an API client see the same jobs, filtered, ordered and paged the same way, from one `JobsService` code path. `GET /jobs`, the new MCP tools `list_jobs` and `get_job`, and `archon-search jobs list` / `jobs show` return the same job fields. The CLI has one way to check one job. The parity registry reports S5 as covered on all three interfaces, with no pending waiver and no `jobs status` claim.

## Users & Context

- Agents (MCP) that just started an export, import, or later a reindex or sync and must poll until it ends, then read `result` or `error`.
- Operators who start work from the CLI and want to see what the server is doing, next to `status`, which already points at `jobs list`.
- API clients (REST): same routes and fields. Three behaviours change (see Key Decisions) and go into `BREAKING.md`.

## Core Flow

1. The caller asks for one job by id, or lists jobs.
2. Listing takes optional filters `status`, `kind`, `source` (each repeatable), `limit` (1-200, default 50) and `cursor`. The service keeps only the caller's namespace, applies the filters, sorts newest first, counts `total` before paging, and returns `items`, `next_cursor` and `total`.
3. Getting one job returns its full record, or "not found" if the id is unknown or belongs to another namespace (the two cases look the same).
4. A bad `status`, `kind` or `source` value, or a `cursor` that matches no job, is rejected with a message that names the allowed values or says to restart the listing. It is never an empty list.
5. CLI: `archon-search jobs list [--status S]... [--kind K]... [--source S]... [--limit N] [--cursor ID] [--json]` prints the table with full job ids and, when more pages exist, the `--cursor` value to continue with. `archon-search jobs show JOB_ID [--wait] [--timeout N] [--json]` prints the full record.
6. MCP: `list_jobs(status, kind, source, limit, cursor)` and `get_job(job_id)` return the REST bodies; errors come back as `McpErrorResponse` with a code.

## In Scope

- `JobsService` with `get` and `list`, its own command and outcome types, reusing `ServiceError` and the shared wire text. Namespace scoping lives in the service (D8). No telemetry (no job call logs today).
- `GET /jobs` and `GET /jobs/{job_id}` rewritten as adapters. Job kinds, status values and the kind-to-type map move into one home next to the job model.
- Fixes in the shared list logic, for every interface: `kind` accepts `community_rebuild` and `metadata_reindex` (today they cannot be filtered); an unknown `status`, `kind` or `source` is a validation error; an unknown `cursor` is a validation error instead of restarting at page 1.
- New MCP tools `list_jobs` and `get_job` (25 tools after this slice, 21 without a key store). They are registered whether or not other features are configured and read the namespace from the caller's key.
- CLI: `jobs status` deleted, `jobs show` is the single-job command. `jobs list` gains `--kind`, `--source`, `--cursor`, `--json` and prints full job ids (the current 8-character prefix cannot be passed to `jobs show`, which needs the full id). `jobs show` gains `--json`.
- Every hint that says `archon-search jobs status <id>` now says `archon-search jobs show <id>` (`_helpers._jobs_status_hint` and its callers in `backup_cmd`, `collection`, `ingest`, `sync`, `export_cmd`), plus the docs and tests that quote it. The helper is renamed so its name matches.
- Parity registry row (service method set; MCP claims `list_jobs` and `get_job`; the S5 pending waiver and the `jobs status` claim removed), field-level mapping, adapter-thinness test extended to jobs, characterization tests for REST behaviour that stays, docs (`600_api_reference_or_public_interface.md`, `520_api_design_and_contracts.md`, `AGENTS.md`, `README.md`, `DeveloperGuide/05_mcp_integration.md`, the user-manual jobs pages, every page that says "22/23 tools"), the 25-tool count in `tests/test_readme_contract.py` and `tests/integration/test_mcp_slice1_be3.py`, `BREAKING.md` entry, a smoke run through the real server on all three interfaces.

## Out of Scope

- Resume and cancel: S6. The `kind` filter and the job body stay as they are for them.
- A blocking "wait for the job" call on MCP or REST: agents poll `get_job`; the CLI's `--wait` stays a CLI loop over `GET /jobs/{id}`.
- Renaming the REST `kind` filter or the response field `job_type`: REST names win (D5). The tool descriptions say `kind` matches the response's `job_type`, and that the response's own `kind` field is a different thing (migration, sync and metadata-reindex jobs only).
- Cross-namespace listing, a `--namespace` flag, and any admin view of other callers' jobs.
- Trimming job bodies (hiding `result`, paths) on MCP: same fields as REST for the same key.
- Changing `--wait` timeout and interrupt behaviour of `jobs show`, and the exit codes of other commands that wait.
- Job retention or pruning, and the 422 echo of the request body (roadmap X1).

## Key Decisions

- **Build a `JobsService`, not adapter-local store calls** (chosen over letting MCP read `job_store` directly): principle 1 and the Definition of Done; the REST handlers carry the only copy of the filter and paging logic, and S6 and S16-S24 need it.
- **Fix the three list defects in the service for all interfaces** (chosen over copying them to MCP and CLI, or making only MCP strict): an agent paging with a bad cursor would loop on page 1 forever, and a typo in a filter would read as "no jobs". Costs a REST behaviour change, recorded in `BREAKING.md` (bad filter or cursor: error instead of an empty or restarted list; two kinds now filterable). Same call as roadmap D10 made for explain.
- **Delete `jobs status`; `jobs show` is the one command** (chosen over keeping an alias): roadmap principle 4 (clean cutover, no shims). `show` already prints more, exits the same (1 for FAILED, FAILED_EXPIRED, CANCELLED, 404; 0 otherwise) and has `--wait`. Cost: scripts that call `jobs status` break, and its four-line output is gone; `BREAKING.md` says so and names the replacement.
- **MCP and CLI expose all of REST's list query** (chosen over `status` and `limit` only): field-level parity like S1-S4; more than 200 jobs cannot be read without `cursor`.
- **Limits follow REST** (D5): 1-200, default 50, newest first, `total` before paging.
- **`--json` prints the REST body** in the repo's `--json` format; exit codes stay as in text mode.

## Edge Cases & Constraints

- **Job in another namespace**: not found on all three interfaces. A sync job started by the startup sync, or by `POST /sync`, is visible only to the namespace that owns it (accepted earlier, unchanged).
- **Cursor whose job is gone** (for example after a restart that dropped it): now an error that says to restart the listing. The caller loses its place; accepted (rejecting is safer than silently serving page 1 again).
- **Empty list**: `items: []`, `next_cursor: null`, `total: 0`; the CLI prints `No jobs found.`
- **`kind=ingest`** matches only plain ingest jobs, as today (reindex, delete, sync and the others are their own kinds).
- **`result` is a string or an object, `progress` an object or null**: unchanged; the CLI sanitizes every server string it prints.
- **Job bodies contain server paths** (`source_path`, `output_path`, `archive_path`): the caller's own key already receives them over REST and in `export_collection`; no new exposure.
- **Large `result` values in a 200-item list** can be big for an agent's context window; default limit 50 applies on MCP too.
- **Counts that change**: MCP tool count 23 to 25 (19 to 21 without a key store) in every place `AGENTS.md`, `README.md`, `DeveloperGuide/05_mcp_integration.md`, `520_api_design_and_contracts.md`, `tests/test_readme_contract.py` and `tests/integration/test_mcp_slice1_be3.py` state it.
- **OpenAPI snapshot changes**: `GET /jobs` now declares the new validation error. Unlike S4, the snapshot is not unchanged.
- **Old tests** that pin `jobs status` output, the 8-character id, or the lax filter behaviour are rewritten, not re-pinned.

## Open Questions

For `/plan-maker`:

- **Status code and body for a bad filter or cursor on REST**: 422 (matches FastAPI and the other service-backed routes) or 400; and the MCP code (`validation_error` family used by the other tools) and message text.
- **MCP code and text for "job not found"**, and whether it matches the REST `Job not found` text.
- **Valid `source` values**: confirm the full set (`user`, `backup`, `maintenance`, others?) before the allowed-values message is written.
- **Where the job kind and status constants live** (the job model or the service) and how the kind map is derived so a new job class cannot be forgotten again.
- **CLI table layout** with 36-character ids, and the wording of the cursor line.
- **Service construction**: `JobsService` takes the `JobStore` through `services/container.py`; check that MCP's `create_app` gets the same store object as REST (it already receives `job_store`).
- **Whether a missing job store on MCP** answers like `export_collection` (`JOB_STORE_NOT_CONFIGURED_DETAIL`, internal error).

## Future Iterations

- A `wait` option on `get_job` (long-poll with a bounded timeout) if agents poll too often.
- A compact list shape for MCP (no `result`) if job results grow.
- Time-based cursors that survive a dropped job.
- Job retention and pruning policy (so a cursor rarely goes stale).

## Recommendation

Build it now: it unblocks every later slice that returns a job (S16-S24) and S6. The hardest part is the REST behaviour change for bad filters and cursors, which needs characterization tests first and a clear `BREAKING.md` entry. Do not compromise on one implementation in the service (no store reads in MCP or the CLI), on removing `jobs status` completely including every hint and doc, or on the smoke run that starts a job and reads it through REST, MCP and the CLI.

## Acceptance (observable)

- The same job id returns the same body from `GET /jobs/{id}`, the MCP `get_job` tool and `archon-search jobs show --json`; the same filters return the same ids in the same order from `GET /jobs`, `list_jobs` and `jobs list --json`.
- A job in another namespace is "not found" on all three. `community_rebuild` and `metadata_reindex` can be filtered. A bad `status`, `kind`, `source` or `cursor` is rejected on all three with a message that says what is wrong.
- `archon-search jobs status` no longer exists; every hint printed by `ingest`, `sync`, `collection`, `backup` and `export` says `jobs show`; `jobs list` prints ids that `jobs show` accepts.
- The MCP tool count is 25 everywhere it is stated; `BREAKING.md` records the new tools, the removed command and the REST changes; the parity registry marks S5 covered on all three with no pending waiver; the default suite, `uvx ruff@0.17.3 check .` and the 85% coverage gate pass.

---

## References

- **Team plan:** [05_jobs_get_and_list-team-plan.md](./05_jobs_get_and_list-team-plan.md)
- **Roadmap:** [roadmap.md](./roadmap.md), slice S5
