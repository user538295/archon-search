# Feature Brief: Job resume and cancel on one shared service (REST, MCP, CLI)

**Story Points:** 13 — estimated 2026-12-15 with /estimate

Slice S6 of the [interface parity roadmap](./roadmap.md). It follows the rules C1-C14 of [Brief 00](./00_service_layer_foundation_brief.md) and the pattern of slices S1-S5 (latest: [S5 brief](./05_jobs_get_and_list-brief.md)). The roadmap line reads "S6 Job resume and cancel: MCP new; CLI new". Moving the resume and cancel logic out of the REST handlers into `JobsService` is in scope, as S5 did for get and list, because that logic lives only in `routes_jobs.py` (`resume_job`, `delete_job`) and a second and third copy would break principle 1.

## Problem

An MCP agent that starts an export or import and sees it fail (for example after a server restart) cannot restart it from its checkpoint, and an agent or operator that started the wrong job cannot stop it. REST can do both (`POST /jobs/{id}/resume`, `DELETE /jobs/{id}`); MCP and the CLI can do neither. The two REST routes also carry defects that every new interface would copy: `DELETE` on a `QUEUED` job returns `500 "Unknown job status: QUEUED"` (a resumed job is `QUEUED`, so resume-then-cancel fails), and the two routes answer errors in different shapes (resume `{"error": …}`, cancel `{"detail": …}`).

## Goal

An agent, an operator and an API client resume and cancel the same jobs, with the same rules and the same outcomes, from one `JobsService` code path. `POST /jobs/{id}/resume`, `DELETE /jobs/{id}`, the new MCP tools `resume_job` and `cancel_job`, and the new CLI commands `archon-search jobs resume` and `jobs cancel` return the same job body. The parity registry reports S6 as covered on all three interfaces with no pending waiver.

## Users & Context

- Agents (MCP) that started an export or import with `export_collection` or `import_collection`, polled it with `get_job` (S5) and now see `FAILED` or want to stop it.
- Operators who run exports, imports or migrations from the CLI and need to restart a failed one or stop a running one without a raw HTTP call.
- API clients (REST): same routes; the resume error body changes shape and cancel of a `QUEUED` job starts working (see Key Decisions).

## Core Flow

1. The caller names a job by its full id.
2. **Resume**: the job must be a `FAILED` export, import or migration job of the caller's namespace. For an import the archive must still exist. The job moves `FAILED` to `QUEUED`, the scheduler starts it, and the call returns the job (REST `202`). An import continues from its checkpoint (after the lines it consumed); a migration and an export start over (`_migration_task` never continued from its checkpoint, and an export always starts from a clean temp file, owner decision 2026-12-15).
3. **Cancel**: an active job (`PENDING`, `RUNNING`) moves to `CANCELLING` and settles to `CANCELLED` when its task stops (REST `202`). A `QUEUED` job never started, so it moves straight to `CANCELLED`. A job already `CANCELLING` returns unchanged. A job already in a terminal state returns unchanged (REST `200`).
4. A sync job, a description job, a running migration job (`RUNNING` or `CANCELLING`), or a community-rebuild or metadata-reindex job that is not finished cannot be cancelled and answers a conflict (the sync and description texts exist today; the migration, community-rebuild and metadata-reindex texts are new; owner decisions, 2026-12-15). A `QUEUED` migration job never started, so it still goes straight to `CANCELLED`. An unknown id, or a job of another namespace, is "not found" (the two look the same).
5. The caller follows the job with `get_job` / `jobs show` until it reaches a final status.
6. CLI: `archon-search jobs resume JOB_ID [--wait] [--timeout N] [--json]` and `archon-search jobs cancel JOB_ID [--wait] [--timeout N] [--json]` print the returned job (full record with `--json`). `--wait` reuses the `jobs show --wait` loop. `jobs cancel` on a finished job exits 0 and prints "already <STATUS>". No confirmation prompt.
7. MCP: `resume_job(job_id)` and `cancel_job(job_id)` return the REST job body; errors come back as `McpErrorResponse` with a code.

## In Scope

- `JobsService.resume` and `JobsService.cancel`, with their own command types, reusing `ServiceError` and the shared wire text. Namespace scoping lives in the service (D8). No telemetry (no job call logs today).
- `POST /jobs/{id}/resume` and `DELETE /jobs/{id}` rewritten as adapters.
- Fixes in the shared logic, for every interface: cancel of a `QUEUED` job ends `CANCELLED` instead of `500`; the resume errors (job not found, not a resumable kind, not `FAILED`, source file missing) answer `{"detail": "<text>"}` like cancel and the rest of REST. The text of a not-`FAILED` conflict names the current status, since the `current_status` key goes away.
- New MCP tools `resume_job` and `cancel_job` (27 tools after this slice, 23 without a key store). They are writes: a client disconnect never cancels them. They are registered whether or not other features are configured and read the namespace from the caller's key. The `cancel_job` description warns that cancelling an import leaves the batches written so far in place and that a `CANCELLED` job cannot be resumed.
- New CLI commands `jobs resume` and `jobs cancel` as described in Core Flow, built on the shared CLI helpers and the `--json` convention.
- Parity registry row (service method set; MCP and CLI claims replace the two S6 pending waivers), field-level mapping, adapter-thinness test extended to resume and cancel, characterization tests for the REST behaviour that stays, docs (`600_api_reference_or_public_interface.md`, `520_api_design_and_contracts.md`, `AGENTS.md`, `README.md`, `DeveloperGuide/05_mcp_integration.md`, `UserManual/100_jobs_and_async_operations.md`, `UserManual/90_export_import.md`, every page that states the tool count), the 27-tool count in `tests/test_readme_contract.py` and `tests/integration/test_mcp_slice1_be3.py`, `BREAKING.md` entry, a smoke run through the real server on all three interfaces.

## Out of Scope

- Resume of ingest, reindex or other job kinds: only export, import and migration jobs can restart (an export restarts from scratch, see Key Decisions). Other kinds keep answering `409` (not resumable). A new feature, not a parity gap.
- Making sync, description, migration, community-rebuild or metadata-reindex jobs cancellable: nothing can interrupt them (the last three are refused, see Key Decisions); unchanged.
- Rolling back what a cancelled job wrote (a cancelled import keeps its partial collection): unchanged, documented in the tool text and the manual.
- Resuming a `CANCELLED` job: unchanged (only `FAILED` resumes).
- A confirmation prompt or `--yes` on `jobs cancel`: the 36-character id makes a typo unlikely, and the CLI has no such prompt for other job commands.
- A blocking "wait for the job" call on MCP or REST: agents poll `get_job`; `--wait` stays a CLI loop over `GET /jobs/{id}`.
- Admin gating of resume and cancel: any key of the owning namespace can do both today; unchanged.
- The validation-error echo of the request body for every route (roadmap X1) and any other REST error-shape change beyond resume.

## Key Decisions

- **Build `resume` and `cancel` in `JobsService`, not adapter-local store calls** (chosen over letting MCP touch `job_store`): principle 1 and the Definition of Done. The REST handlers hold the only copy of the rules, and S16-S24 and later job-starting tools rely on them.
- **Cancel of a `QUEUED` job goes straight to `CANCELLED`** (chosen over keeping the `500` or sending it through `CANCELLING`): a queued job has no task to stop, and resume always leaves a job `QUEUED`, so resume-then-cancel would fail on every new interface. Costs a REST behaviour change, recorded in `BREAKING.md`.
- **Unify REST resume errors on `{"detail": …}`** (chosen over keeping the two shapes and mapping codes only on MCP): REST has one error shape everywhere else, and a second shape on two sibling routes confuses clients. Costs a break for REST resume clients that read `error` or `current_status`; recorded in `BREAKING.md`. Owner decision, 2026-12-15.
- **CLI `--wait` on both commands** (chosen over a fire-and-forget command only): matches every other CLI job starter and reuses the `jobs show --wait` loop.
- **No cancel prompt** (chosen over a `key revoke`-style `--yes` prompt): a cancel is not like revoking a shared key; the full job id is deliberate input. Owner decision, 2026-12-15.
- **Cancel of a finished job exits 0** (chosen over exit 1): follows REST's idempotent `200`; a script that cancels "if still running" must not fail after a race. The message names the final status. Owner decision, 2026-12-15.
- **Tools named `resume_job` and `cancel_job`** (chosen over `jobs_resume`): matches `list_jobs` and `get_job` from S5.
- **A running community rebuild or metadata reindex cannot be cancelled either** (owner decision, 2026-12-15, chosen over keeping the silent `202`): like the migration task, the community-rebuild and metadata-reindex tasks never read the cancel, so today the call answers `202 CANCELLING`, the task still ends `DONE` or `FAILED`, and the `CANCELLING` row keeps blocking a new rebuild or reindex of the collection. Both jobs are created `RUNNING` by their route and are never `QUEUED` or `PENDING`, so the refusal covers every unfinished status, with one text per kind. Costs a REST behaviour change (`BREAKING.md`).
- **A running migration cannot be cancelled** (chosen over keeping the silent cancel, and over making the migration stoppable): the migration task never reads the cancel, so today the call answers `202 CANCELLING` and the job still ends `DONE` or `FAILED`. A conflict tells the truth and risks no data. Costs a REST behaviour change (`BREAKING.md`). Owner decision, 2026-12-15.
- **A resumed export starts over from a clean file** (chosen over leaving it as is, and over a true continue-from-checkpoint): today a restart leaves the half-written temp file and the resume appends every document again, and an ordinary failure deletes the file so resume answers `422`. Starting over gives no duplicates and makes resume work after both failures. Costs a change in the export task and in the REST resume rule (`BREAKING.md`). Owner decision, 2026-12-15.
- **Everything else follows REST** (D5): same rules, same limits, same texts for sync and description conflicts.

## Edge Cases & Constraints

- **Job in another namespace or unknown id**: not found on all three interfaces, with the same text.
- **Resume race**: two callers resume the same `FAILED` job; the status check and the move to `QUEUED` are one atomic step, so one wins and the other gets the "not FAILED" conflict naming `QUEUED`.
- **Cancel race with the scheduler**: a `QUEUED` job the scheduler promotes to `RUNNING` between the read and the cancel is handled as a `RUNNING` job (`CANCELLING`), not as an error.
- **Community-rebuild and metadata-reindex jobs**: never `QUEUED` or `PENDING` (their route creates them `RUNNING` and runs them), so there is no straight-to-`CANCELLED` case; a cancel while not finished is refused, a finished one answers the idempotent success.
- **Cancel race with completion**: a job that ends between the read and the cancel returns as it is now, with the idempotent success.
- **Resume with the file gone**: the archive (import) is missing, so the call is rejected with an unprocessable-source error and the job stays `FAILED`. An export no longer depends on its temp file: it starts over (Key Decisions).
- **Persist failure** on either call: the job keeps its status, the answer is the sanitized `500 "internal error"`, the cause is logged only.
- **`cancel_requested` flag**: a cancel of a `QUEUED` job sets the same marker as any client cancel, so the maintenance retry logic keeps treating it as the client's decision (verify in `maintenance_loop`).
- **`CANCELLING` takes time**: the job keeps writing until its task stops (documented today); the cancel call returns at once and the caller polls. `--wait` on `jobs cancel` can therefore take as long as the task takes to notice.
- **Counts that change**: MCP tool count 25 to 27 (21 to 23 without a key store) in every place it is stated.
- **OpenAPI snapshot changes**: `POST /jobs/{id}/resume` error bodies and `DELETE /jobs/{id}` (now handles `QUEUED`).
- **Old tests** that pin the resume `error` body, `current_status`, or the `QUEUED` `500` are rewritten, not re-pinned (`tests/test_jobs_list_resume.py`, `tests/integration/test_be33_description_job.py`, the manual text at `100_jobs_and_async_operations.md:132`).

## Open Questions

For `/plan-maker`:

- **Exact `detail` text** of each resume error and its HTTP status (404, 409, 422); the MCP code per case (`job_not_found`, `job_not_resumable`, `job_not_failed`, `source_not_found`, others?) and whether `ServiceErrorKind` needs new members.
- **REST status for a `QUEUED` cancel**: `200` (already settled) or `202`.
- **`--wait` exit codes**: `jobs resume --wait` follows `jobs show` (1 for `FAILED`, `FAILED_EXPIRED`, `CANCELLED`); what `jobs cancel --wait` returns when the job ends `DONE` or `FAILED` before the cancel lands.
- **Where the "cancellable" and "resumable" kind rules live** (job model next to `KIND_FILTER_CLASSES`) so a new job class cannot be forgotten.
- **Service construction**: reuse `build_jobs_service_from_state`; check that MCP's `create_app` gets the same store object as REST.
- **MCP annotations** for the two write tools (destructive hint for `cancel_job`) and whether `cancel_job` needs the in-flight task handle (REST cancel does not use one today).
- **Missing job store on MCP**: answer like `get_job` (S5).

## Future Iterations

- Resume for ingest and reindex jobs, if they gain checkpoints.
- A `wait` option on `cancel_job` and `resume_job` (bounded long-poll) if agents poll too often.
- Cancel for sync and description jobs, if their tasks become interruptible.
- A `--yes` confirmation on `jobs cancel` if mistaken cancels appear in practice.

## Recommendation

Build it now: it closes the job lifecycle on MCP and the CLI right after S5 and unblocks the job-starting slices S16-S24, which all need a stop and a restart. The hardest part is the two REST behaviour changes (resume error shape, `QUEUED` cancel), which need characterization tests first and a clear `BREAKING.md` entry, and the cancel and resume races. Do not compromise on one implementation in the service (no store writes in MCP or the CLI), on the `QUEUED` cancel fix, or on the smoke run that fails a job, resumes it, cancels it and reads the result through REST, MCP and the CLI.

## Acceptance (observable)

- One job per interface (resumed through `POST /jobs/{id}/resume`, the MCP `resume_job` tool and `archon-search jobs resume --json`; cancelled through `DELETE /jobs/{id}`, `cancel_job` and `jobs cancel --json`) gets the same body shape, field for field.
- A job in another namespace is "not found" on all three. A sync or description job that is not finished answers its conflict on all three. A resumed job (`QUEUED`) can be cancelled and ends `CANCELLED` on all three.
- Every resume error on REST is `{"detail": "<text>"}`; the not-`FAILED` text names the current status.
- Cancelling a `RUNNING` or `CANCELLING` migration job answers the conflict `a running migration cannot be cancelled; it cannot stop safely` on all three, and an unfinished community-rebuild or metadata-reindex job answers its own conflict (`a running community rebuild cannot be cancelled; it cannot stop safely`, `a running metadata reindex cannot be cancelled; it cannot stop safely`); a resumed export starts over, so its archive holds each document once and a failed export can always be resumed (owner decisions, 2026-12-15).
- `jobs cancel` on a finished job exits 0 and prints the final status; it never prompts.
- The MCP tool count is 27 everywhere it is stated; `BREAKING.md` records the new tools, the new commands and the REST changes (the resume error shape, the `QUEUED` cancel, the refused running-migration, community-rebuild and metadata-reindex cancel, and the export resume that starts over); the parity registry marks S6 covered on all three with no pending waiver; the default suite, `uvx ruff@0.17.3 check .` and the 85% coverage gate pass.

---

## References

- **Roadmap:** [roadmap.md](./roadmap.md), slice S6
- **Previous slice:** [05_jobs_get_and_list-brief.md](./05_jobs_get_and_list-brief.md)
- **Team plan:** [06_job_resume_and_cancel-team-plan.md](./06_job_resume_and_cancel-team-plan.md)
