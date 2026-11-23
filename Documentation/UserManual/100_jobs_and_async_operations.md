**Purpose**: Understand the async job model and manage jobs from the CLI, REST and MCP.
**Audience**: End users / operators
**Status**: Stable
**Last reviewed**: 2026-11-23 / **Next review**: 2027-07-29

# Jobs and async operations

## Principles

1. **Write operations are asynchronous.** Every CLI command that mutates the index submits a job to the running server and returns a job ID immediately — the CLI does not do the work itself (`archon_search/cli/`; the write commands are HTTP proxies). Not every job is client-submitted, though: the server's own lifespan starts a **server-initiated** `SyncJob` on any boot where the startup collection sync actually runs — see "The startup sync is a job too" below.
2. **The server must be running.** Because write commands proxy to REST, they require `archon-search serve` (or `start`). On connection refused the message is chosen by `_server_connect_fail_msg(base_url)` (`cli/_helpers.py`), which first probes `GET /ready` on the target. If the probe returns a usable `503` — `checks.storage == "ok"` and either `checks.models == "pending"` (startup model warm-up or validation still running) or `checks.sync == "pending"` (lifespan startup sync still running) — it prints `archon-search is starting up. Please wait for it to finish loading models, then retry.` (`_SERVER_STARTING_MSG`). In all other probe-success cases it prints `archon-search serve is not running. Start it first with: archon-search serve` (`_SERVER_NOT_RUNNING_MSG`). When the probe itself **fails** (connection refused / timeout): for a **custom `--api-url`** the function returns `_SERVER_NOT_RUNNING_MSG` immediately without consulting the local OS service manager (S530 — the local service describes a different server); for the **default URL** (`http://localhost:8765`) it falls through to a managed-service check (`launchd`/`systemd`/Windows) and returns `_SERVER_STARTING_MSG` if the service process is alive, `_SERVER_NOT_RUNNING_MSG` otherwise. Because the probe hits the server directly, the "starting up" hint works for a foreground `archon-search serve` too, not just a managed service.
3. **Poll for completion.** The server tracks each job through a lifecycle; you check progress with `archon-search jobs show <id>`, by polling `GET /jobs/{id}`, or, from an MCP client, with the `get_job` tool. Commands that support `--wait` do this polling for you.
4. **Jobs are namespaced.** `GET /jobs` and `GET /jobs/{id}` and the MCP tools `list_jobs` and `get_job` only ever return jobs in the caller's token namespace; a job in another namespace reads as `404` on REST and as `not_found` (`Job not found`) on MCP, exactly like an id that does not exist (`server/routes_jobs.py`, `services/jobs_service.py`).

## Why writes are jobs

Ingesting, reindexing, exporting, or rebuilding communities can take seconds to minutes. Rather than block the CLI (or an HTTP client) for the whole duration, the server accepts the request, creates a job, starts the work in the background, and returns `202 Accepted` with the job record. This keeps the CLI responsive, survives client disconnects, and lets several clients observe the same job.

Operations that run as jobs:

| Operation | CLI | REST route |
|---|---|---|
| Ingest a file or directory | `archon-search ingest` | `POST /ingest` |
| Add a collection | `archon-search collection add` | `POST /collections/` |
| Reindex (re-embed) a collection | `archon-search collection reindex` | `POST /collections/{name}/reindex` |
| Reindex metadata only | `archon-search collection reindex-metadata` | `POST /collections/{name}/reindex-metadata` |
| Apply a schema migration | `archon-search collection migrate` | `POST /collections/{name}/migrate` |
| Sync pinned collections | `archon-search sync` | `POST /sync` (admin key only) |
| Export a collection | `archon-search export` | `POST /collections/{name}/export` |
| Import a collection | `archon-search import` | `POST /collections/{name}/import` |
| Rebuild graph communities | `archon-search graph build-communities` | `POST /graph/{collection}/rebuild-communities` |
| Generate a collection description now | `archon-search collection describe` | `POST /collections/{name}/describe` |
| Scheduled backups | (automatic) | `POST /backup/trigger` |

See [Ingestion and collections](50_ingestion_and_collections.md) and [Export / import](90_export_import.md) for the operation-specific flags.

A description job (`POST /collections/{name}/describe`) is created `RUNNING` and ends `DONE` with `result` `{"outcome", "description_status"}` — the outcome is `generated`, `failed` (for example the provider is down, or the collection stayed busy while the text was saved; `description_status` reads `failed` then even when the store could not record the failure, see the troubleshooting page), `alreadyRunning`, `refusedManual` or `superseded` — or `FAILED` only when the job itself broke: an unexpected server error (`error` `internal error`) or the server shutting down while it ran (`error` `the server is shutting down`). It cannot be cancelled (`DELETE /jobs/{id}` answers `409`), never blocks deleting its collection, and is listed with `GET /jobs?kind=description`.

### The startup sync is a job too

Unlike every other row in the table above, the startup collection sync is not submitted by a client — the server's own lifespan opens a `SyncJob` (namespace `default`, `source: "user"`) and drives it through the same `RUNNING` → `DONE`/`FAILED` lifecycle as a manual `POST /sync` (`CANCELLED` when server shutdown interrupts either). It appears in `GET /jobs` on **any boot where the startup sync actually runs** — not on a boot where it is suppressed by the crash-loop guard (`GET /status` reports `sync_result: "suppressed"` instead; see [Troubleshooting](160_troubleshooting.md)). `DELETE /jobs/{id}` on it returns `409` — like a manual `POST /sync` job, it is deliberately **not cancellable** (see the REST surface table below).

A sync job names no collection (`COLLECTION` is blank), yet it writes the collections it syncs. `DELETE /collections/{name}` therefore answers `503` `store_busy` — retry after it completes — only while a sync (startup or `POST /sync`) is writing *that* collection, not for the sync's whole run; a collection removed from the config before the sync reaches it is skipped, not re-created. Conversely, a sync does not remove a collection gone from the config while a job or an MCP ingest may still write it: its `result["errors"]` says so and the next sync retries (see [Troubleshooting](160_troubleshooting.md)).

## Job lifecycle

Every job carries a `status` drawn from the `JobStatus` enum (`archon_search/types.py`):

```
PENDING / QUEUED ──▶ RUNNING ──▶ DONE
   │                    │
   │                    ├─▶ FAILED ──▶ FAILED_EXPIRED   (an ingest the maintenance loop stops retrying)
   │                    │     ▲  └──▶ CANCELLED        (an ingest of a collection DELETE /collections/{name} removes)
   │                    └─▶ CANCELLING ──▶ CANCELLED
   │                            ▲
   ├──── (PENDING only) ────────┘
   ├──── (PENDING only) ──▶ FAILED   (the job could not start)
   └──── (PENDING ingest) ──▶ CANCELLED   (DELETE /collections/{name})
```

- **`PENDING`** — created, work not yet started (ingest, reindex, delete jobs start here).
- **`QUEUED`** — an export, import or migration job is waiting for a scheduler slot (a resumed job re-enters here). A `POST /collections/{name}/migrate` rewrite, a community rebuild, a metadata reindex and a manual sync (`POST /sync`) are created `RUNNING`. A migration re-enters `QUEUED` when resumed (`POST /jobs/{id}/resume`); a community rebuild, metadata reindex or sync shows `QUEUED` only in a row an older server wrote, and the server rewrites such a row `FAILED` with `error` `"never started; the server restarted before it ran"` when it starts, so it is terminal (evicted after 7 days; `DELETE /jobs/{id}` then answers `200`). A legacy `PENDING` sync job never runs either, and the next `POST /sync` marks it `FAILED` with `error` `"never started; superseded by a newer request"` (best-effort).
- **`RUNNING`** — the work is in progress.
- **`DONE`** — completed successfully. The `result` field holds any output (e.g. ingest `warnings`). For the ingest jobs created by `POST /ingest` and `POST /collections/` (i.e. `archon-search ingest` and `collection add`; **not** reindex or sync) `DONE` additionally means the lazily-loaded models (embedder *and* reranker cross-encoder) have been warmed: the task waits for `warmup_models()` before flipping to `DONE`, so a `--wait` that reports success is followed by a `POST /search` that answers promptly rather than one that blocks on a cold cross-encoder build (S281). Import jobs (`POST /collections/{name}/import`, i.e. `archon-search import`) do the same at the end of their `indexing` phase (non-empty archives only), warming the embedder that serves the imported collection plus the reranker: an import's vectors come from the archive, so nothing else builds that embedder, and without it the first single-collection search after `DONE` found it cold and silently ran FTS-only, dropping every vector-only hit (S288). Multi-collection search embeds with the global embedder, which the server's startup warm-up builds. The wait is capped at 180 s and is best-effort — on timeout or model error the job still reaches `DONE` (the content is ingested regardless), logs a WARNING, and the build keeps running in the background: searches that arrive before it finishes are answered degraded — FTS-only while the embedder is cold, without reranking while the cross-encoder is.
- **`FAILED`** — the job errored; the `error` field says why. Expected failures carry a specific message (e.g. a missing graph extra, an import refusal, an ingest `path` that does not exist: `path does not exist or is not a file/directory: <path>`, with `<path>` the request's `path` as the server received it); an unexpected one carries fixed text such as `ingest failed; see the server log for details`, with the cause in the server log. A maintenance retry job (`source: "maintenance"`) whose task cannot be started is marked `FAILED` with `maintenance retry could not be started; see the server log for details`. An ingest or reindex job still `PENDING` when the server starts lost its task with the previous process and is marked `FAILED` with `never started; the server restarted before it ran` (a path ingest is then retried by the maintenance loop like any failed ingest — unless an older server saved it, see `FAILED_EXPIRED`; a reindex is not retried: run `collection reindex` again). A `PENDING` ingest or reindex job that cannot start goes straight to `FAILED` — when its `RUNNING` status cannot be saved, or when a reindex's embedding model fails to load (`CANCELLED` instead for a reindex cancelled meanwhile). Some bulk jobs can be resumed (see below). A manual sync whose `POST /sync` answered `500` because its task could not start is marked `FAILED` with `error` `"sync failed"` (best-effort; for what a failed write of that status leaves behind see [Error handling](../Architecture/140_error_handling_strategy.md#jobstore-persist-failures-and-post-sync)).
- **`FAILED_EXPIRED`** — a terminal state for `FAILED` ingest jobs that aged out (`[maintenance] retry_max_age_hours`, default 72, counted from the original request) or exhausted retries (`retry_max_attempts`, default 3, per submission), or that the maintenance loop never retries: one saved by an older server (its original request, scopes included, is unknown), one that failed after you cancelled it, or one that failed `process_restart` (it was running when the server died). Never re-enqueued. Surfaced in `GET /jobs?status=FAILED_EXPIRED` and in `GET /status`. See the operator [maintenance & jobs guide](../OperatorGuide/50_maintenance_and_jobs.md).
- **`CANCELLING` / `CANCELLED`** — a `DELETE /jobs/{id}` on an active job sets `CANCELLING`; the job settles to `CANCELLED` when it stops. An ingest, `collection add` or reindex job cancelled while still `PENDING` (a reindex also while its embedding model loads) ends `CANCELLED` without doing any work: no chunks are written, and a reindex leaves the collection's embedding model unchanged (a pending model change still awaits a reindex). A reindex clears the collection's `reindex_job_id` (while it still points at that job) before it reports `CANCELLED`, so once you see `CANCELLED` you can start a new reindex. The exception is a `PENDING` job that no task runs — a metadata-reindex or community-rebuild job an older server left `PENDING`: cancelling it leaves it `CANCELLING` (which blocks `DELETE /collections/{name}` of its collection) until the next restart, which completes the cancel (`CANCELLED`; see the [incident runbook](../OperatorGuide/90_incident_runbook.md)). The same holds for any job you cancel while it is still `PENDING` if the server stops before its task has run: the restart ends it `CANCELLED`, not `FAILED` `"process_restart"`, and does not suppress the startup sync. An ingest or reindex left `PENDING` across a restart is marked `FAILED` when the server starts (see `FAILED` above), and an ingest the maintenance loop re-enqueued after a failure (`source: "maintenance"`) is started at once, so it cancels like any other ingest (while it waits for a busy collection it stays `CANCELLING` until the collection frees); cancelling one also stops the maintenance loop from retrying that file again — re-submit it to try again. A retry that a server shutdown interrupts is no cancel of yours: one still waiting stays `PENDING` (marked `FAILED` `never started; the server restarted before it ran` at the next start), one running ends `CANCELLED`, and either way the file is retried on a later pass, the interrupted retry having used one of its attempts. A `FAILED` job is terminal, so `DELETE /jobs/{id}` on it changes nothing and does not stop the retries of its file. `DELETE /collections/{name}` also ends the deleted collection's `FAILED` and not-yet-started ingest jobs `CANCELLED`, in every namespace. A `RUNNING` job is not interrupted — it settles once its work finishes: `CANCELLED`, keeping what it wrote (a reindex cancelled during its ingest does not switch the embedding model; one cancelled just after it, while the switch is being saved, ends `CANCELLED` with the new model already active, since its vectors were re-embedded with it), or `FAILED` if the work fails. A cancel that lands after an ingest or import has written everything — during its pre-`DONE` model warm-up — still ends the job `CANCELLED`, but nothing is rolled back: the ingested chunks, or the imported collection, stay in place. An import cancelled mid-`ingesting` likewise keeps the documents written so far, leaving a partial collection. Re-running such an import therefore needs `force_overwrite=true` (`archon-search import --force-overwrite`). Without it, a re-run after a warm-up cancel is refused with `409` `collection_exists`; after a mid-`ingesting` cancel the partial collection is not a finished one (its FTS rebuild and centroid recompute run only in the `indexing` phase), so the up-front check lets the request through (`202`) and the job ends `FAILED` with `collection '<name>' already exists; use force_overwrite=true to overwrite` (the leftover is recognised from the cancelled job's record, so once that job is evicted from the job store, 7 days after its last update, a re-run gets `409` again). A sync job cannot be cancelled: `DELETE /jobs/{id}` on it answers `409` `{"detail": "a sync cannot be cancelled"}`, so a manual sync (`POST /sync`) ends `DONE` or `FAILED` — `CANCELLED` only when the server shuts down mid-sync. A description job (`job_type` `description`) cannot be cancelled either: `DELETE /jobs/{id}` on it answers `409` `{"detail": "a description job cannot be cancelled"}` and the job runs to its end.

`DONE`, `FAILED_EXPIRED`, and `CANCELLED` are final — the job will not change status again. `FAILED` is terminal for the job's own work, but the job can still move on: a failed ingest to `FAILED_EXPIRED` (the maintenance loop stops retrying it) or `CANCELLED` (`DELETE /collections/{name}` removes its collection), and a failed export, import or migration back to `QUEUED` (`POST /jobs/{id}/resume`).

**Stopping the server (`SIGTERM`, `docker stop`, `launchctl stop`).** What a job in flight shows afterwards depends on its kind (measured by stopping a real server mid-job and restarting it on the same data directory). Ingest (`POST /ingest`, `collection add`), reindex and sync (manual or startup) jobs are cancelled by the shutdown: they are written `CANCELLED` before the process exits and are still `CANCELLED` after the next start, not `FAILED`. Export, import and migration jobs are not cancelled or awaited: one still running when the process exits is `RUNNING` in the jobs file and the next start rewrites it `FAILED` with `error: process_restart` (resume it with `POST /jobs/{id}/resume`); one that finishes during the shutdown ends `DONE`, and a `QUEUED` one stays `QUEUED` and runs after the next start. If the process is killed instead (`kill -9`, OOM, a container runtime's `SIGKILL` after the stop grace period), every job that was `RUNNING` — whatever its kind — becomes `FAILED` `process_restart` on the next start; an ingest or sync one also suppresses the next startup sync until a clean `POST /sync`.

## The `jobs` CLI group

`archon-search jobs` (`cli/jobs_cmd.py`) has two subcommands, `list` and `show`. Both are HTTP clients of `GET /jobs` and `GET /jobs/{id}`, and both accept `--api-url` (default `http://localhost:8765`) and `--api-key` (falls back to `ARCHON_SEARCH_API_KEY` or the key file). Every hint the write commands print (`ingest`, `sync`, `collection`, `backup`, `export`, `import`) says `archon-search jobs show <job_id>`.

### `jobs list`

Tabular listing, newest first, one page at a time.

```bash
archon-search jobs list
archon-search jobs list --status running --status queued   # repeatable filter
archon-search jobs list --kind export --kind import         # repeatable filter on the job kind
archon-search jobs list --source backup                     # repeatable filter: user, backup or maintenance
archon-search jobs list --limit 100                         # 1..200, default 50
archon-search jobs list --cursor <next_cursor>              # the next page (the value on the "Next page:" line)
archon-search jobs list --json                              # the REST response body, nothing else on stdout
```

Output columns: `ID` (the full 36-character job id, so an id copied from the table is accepted by `jobs show`), `TYPE`, `COLLECTION`, `STATUS`, `STARTED`, `ELAPSED`. `COLLECTION` (the job's `collection` field) is blank for a sync job, which spans every collection, for a legacy delete job, and for a reindex job saved by an older server; a reindex job created now names its collection. Below the table it prints `Showing N of M jobs.` (where `N` is the row count of this page and `M` the total matching jobs across all pages). When more jobs match than this page holds, one more line follows, `Next page: --cursor <next_cursor>`; pass that value back as `--cursor` for the next page (a `--limit` cannot pass 200, so the cursor is how you read past it). When no job matches at all, it prints `No jobs found.` with no table; a `--cursor` that names the last job of the listing prints the table header, no rows and `Showing 0 of M jobs.`.

The filters `--status`, `--kind` and `--source` are matched case-insensitively and repeats are OR-ed within one filter (the filters themselves are AND-ed). The allowed values are the `status` names in the lifecycle above (`PENDING`, `QUEUED`, `RUNNING`, `DONE`, `FAILED`, `FAILED_EXPIRED`, `CANCELLING`, `CANCELLED`); for `--kind`, `ingest`, `reindex`, `delete`, `export`, `import`, `migration`, `community_rebuild`, `sync`, `metadata_reindex` and `description` (the job's `job_type`); for `--source`, `user`, `backup` and `maintenance`. A value outside those, an empty value, or a `--cursor` that names no job of the filtered list (for example one the server evicted, or one that the new filters exclude) is refused by the server with `422`: the command prints `Error: <the server's text>` to stderr, which names the allowed values and never echoes the rejected one, and exits `1`. For a stale cursor, restart the listing without `--cursor`.

With `--json`, the command prints the REST body of `GET /jobs` (`items`, `next_cursor`, `total`; indent 2, sorted keys) and nothing else on stdout, an empty page included; errors still go to stderr with exit `1`.

### `jobs show <id>`

Full detail for one job, by its full job id (as printed by `jobs list`, the write commands and the REST `job_id` field) — `job_id`, `job_type`, `status`, `collection`, `source`, `source_path`, timestamps, and (when present) `result`, `progress`, and `error`.

```bash
archon-search jobs show 3f2a9c1e-5b7d-4e0a-9c42-8d1f6a7b2e90
archon-search jobs show 3f2a9c1e-5b7d-4e0a-9c42-8d1f6a7b2e90 --wait                     # poll until terminal
archon-search jobs show 3f2a9c1e-5b7d-4e0a-9c42-8d1f6a7b2e90 --wait --timeout 900       # cap the wait (default 600s)
archon-search jobs show 3f2a9c1e-5b7d-4e0a-9c42-8d1f6a7b2e90 --json                     # the REST body of GET /jobs/{id}
```

Without `--wait`, a job that does not exist, or belongs to another namespace, prints `Job <id> not found.` to stderr and exits `1`; with `--wait` the polling prints `Error polling job: server returned 404: ...` instead and exits `1`.

Without `--wait`, `show` exits `1` if the job is in `FAILED`, `FAILED_EXPIRED`, or `CANCELLED` — handy in scripts, and it is the one-shot status check (no polling). With `--json` it prints the full REST job body (indent 2, sorted keys) instead of the detail lines and keeps the same exit codes; with `--wait --json` the progress lines and the `Polling stopped — job continues on server` line go to stderr, so stdout holds only the final body (or nothing, after a timeout or Ctrl-C), and a final status of `FAILED`, `FAILED_EXPIRED` or `CANCELLED` exits `1` after the body is printed. Plain `--wait` (no `--json`) on such a job prints `Job <STATUS>: <error>` to stderr, no detail lines, and exits `1`; after a timeout or Ctrl-C both forms exit `0`, the job keeps running on the server.

## The `--wait` flag

The write commands that support `--wait` (`ingest`, `sync`, `collection add`, `collection reindex`) poll `GET /jobs/{id}` on a fixed interval via the shared `_poll_job` helper (`cli/_helpers.py`; `collection describe --wait` has its own exit rules, see [Ingestion and collections](50_ingestion_and_collections.md)) until the job reaches a terminal status, printing `phase: processed/total` progress lines along the way for the jobs that report progress (export, import and migration jobs; an ingest, sync or reindex job carries no `progress`, so none are printed). On `DONE` the command exits `0`; on `FAILED`/`FAILED_EXPIRED`/`CANCELLED` it prints `Job <STATUS>: <error>` and exits `1`. Ctrl-C prints `Polling stopped — job continues on server` and detaches — the job keeps running on the server.

`export --wait`, `import --wait` and `backup --now --wait` share one contract instead (`cli/export_cmd.py` for export and import, `cli/backup_cmd.py` for backup): they take `--timeout SECONDS` (default `300`) and exit `0` on `DONE` or when that timeout elapses — the job keeps running on the server, and a recovery hint goes to stderr — and `2` when a job ends `FAILED`/`FAILED_EXPIRED`/`CANCELLED`. `export` and `import` print `[phase] processed/total` progress lines and `Export FAILED: <error>`, `Import FAILED: <error>` or `Import CANCELLED: ...` rather than `Job <STATUS>: <error>`. `backup --now --wait` still exits `2` on a timeout if any job already ended `FAILED`/`FAILED_EXPIRED`/`CANCELLED` (see [Export and import](90_export_import.md) and the [CLI reference](../Architecture/600_api_reference_or_public_interface.md)).

```bash
# Submit and block until ingest finishes (or fails)
archon-search ingest --path ./docs --collection handbook --wait
```

## REST surface

All routes require a `Bearer` token (`server/routes_jobs.py`). `GET /openapi.json` is the authoritative schema.

| Route | Purpose |
|---|---|
| `GET /jobs` | List jobs (namespace-filtered), newest first. Query params: `status`, `kind` and `source` (each repeatable, matched case-insensitively), `limit` (1..200, default 50), `cursor`. `status` is one of the lifecycle names above, `kind` one of the ten `job_type` values (`ingest`, `reindex`, `delete`, `export`, `import`, `migration`, `community_rebuild`, `sync`, `metadata_reindex`, `description`) and `source` one of `user`, `backup`, `maintenance`. `422` `{"detail": "<text>"}` for a `status`, `kind` or `source` outside those (an empty value included) or a `cursor` that names no job of the filtered list: the text names the allowed values (or says to restart the listing without a cursor) and never echoes the rejected value; a `limit` outside 1..200 answers the framework's own `422` validation body instead. Response envelope below. |
| `GET /jobs/{id}` | Fetch one job; `404` `{"detail": "Job not found"}` if missing or in another namespace. |
| `POST /jobs/{id}/resume` | Transition a `FAILED` **export / import / migration** job back to `QUEUED` for retry. `409` if the job type is not resumable or is not `FAILED`; `422` if the backing file is gone; `500` `{"detail": "internal error"}` if the resume could not be saved (the job stays `FAILED`, unless its `updated_at` is more than 7 days old: the store's corrective rewrite of its file then evicts it, as any job-store write evicts terminal jobs of that age). |
| `DELETE /jobs/{id}` | Cancel an active job (sets `CANCELLING`, returns `202`); idempotent `200` on already-terminal jobs; `409` `{"detail": "a sync cannot be cancelled"}` for any non-terminal `SyncJob` (the startup sync's or a `POST /sync` one, a legacy `PENDING` row included) and for any non-terminal description job (`job_type` `description`), which answers `{"detail": "a description job cannot be cancelled"}`; `500` `{"detail": "internal error"}` if the cancel could not be saved (the job keeps its status), and `500` `{"detail": "Unknown job status: <status>"}` for a job in a status DELETE does not handle (e.g. `QUEUED`). |

`GET /jobs` returns a cursor-paginated envelope object (never a bare array):

| Field | Type | Meaning |
|---|---|---|
| `items` | array | The page of jobs, newest first. |
| `next_cursor` | string \| null | Continuation token — pass it back as the `cursor` query param to fetch the next page; `null` on the last page. |
| `total` | integer | Total jobs matching the filters, across all pages. |

Jobs are sorted newest first by `created_at`; the cursor is the `job_id` of the last item of the page, so a job created while you page does not shift the next page. Each item carries the same fields as `GET /jobs/{id}` (`job_id`, `job_type`, `status`, `collection`, `source`, `source_path`, `created_at`, `updated_at`, `result`, `progress`, `error`, `namespace` and the rest).

```bash
# List running + pending jobs
curl -s -H "Authorization: Bearer $KEY" \
  "http://127.0.0.1:8765/jobs?status=RUNNING&status=PENDING"

# Page through every export, 20 at a time: the first page has no cursor, then pass next_cursor back as cursor until it is null
curl -s -H "Authorization: Bearer $KEY" \
  "http://127.0.0.1:8765/jobs?kind=export&limit=20"
curl -s -H "Authorization: Bearer $KEY" \
  "http://127.0.0.1:8765/jobs?kind=export&limit=20&cursor=$NEXT_CURSOR"

# Retry a failed export
curl -s -X POST -H "Authorization: Bearer $KEY" \
  "http://127.0.0.1:8765/jobs/$JOB_ID/resume"

# Cancel a running job
curl -s -X DELETE -H "Authorization: Bearer $KEY" \
  "http://127.0.0.1:8765/jobs/$JOB_ID"
```

Note: only `ExportJob`, `ImportJob`, and `MigrationJob` support `resume`. Ingest and reindex jobs are not resumable — re-submit them instead.

## MCP tools

MCP clients read jobs through two tools on `/mcp` (`server/mcp.py`), built on the same service as `GET /jobs` and `GET /jobs/{id}` (`services/jobs_service.py`). They register on every server, and a server that has no job store answers both with `{"error": "job store not configured", "code": "internal_error"}`. Neither tool starts, cancels or resumes a job; cancel and resume stay REST-only.

| Tool | Arguments | Answer |
|---|---|---|
| `list_jobs` | `status?: list[str]`, `kind?: list[str]`, `source?: list[str]` (omitted or empty means no filter; values of one filter are OR-ed, the filters AND-ed, case-insensitively; the allowed values are the REST ones above), `limit: int = 50` (1 to 200), `cursor?: str` | The same envelope as `GET /jobs`: `{items, next_cursor, total}`, every item a full job body with its `result` and `error`. A bad filter, a `limit` outside 1..200 or a `cursor` that names no job of the filtered list answers `{"error": <text>, "code": "validation_error"}`; the text names the allowed values (or, for a cursor, says to restart the listing without one) and never echoes the rejected value. |
| `get_job` | `job_id: str` (the full id, as `list_jobs` and `export_collection` return it) | The same body as `GET /jobs/{id}`. An unknown id and another namespace's job both answer `{"error": "Job not found", "code": "not_found"}`. |

Both tools only ever see the caller's own namespace. Page `list_jobs` with `next_cursor`: pass it back as `cursor` until it is `null`; the default `limit` of 50 keeps large `result` values out of the model's context window. To follow a job you started (for example an export), call `get_job` until `status` is `DONE`, `FAILED`, `FAILED_EXPIRED` or `CANCELLED`, then read `result` or `error`; `progress` shows how far a running job is. `job_type` names the kind of job; the job's own `kind` field is a different thing, set for migration, sync and metadata-reindex jobs only. If a response fails its schema the answer is `{"error": "list_jobs response failed schema validation", "code": "schema_validation_error"}` (`get_job` likewise); treat it as a server bug. See the [MCP integration guide](../DeveloperGuide/05_mcp_integration.md) for the full tool list and error codes.

## Seeing active jobs in `status`

`archon-search status` adds a job-queue summary line **only when work is in progress** (`cli/status.py`). It queries `GET /jobs?status=RUNNING` and `?status=PENDING` and, if either is non-zero, prints:

```
Jobs: 1 running, 3 queued — run `archon-search jobs list` for details
```

When nothing is active the line is omitted, so an idle server stays quiet. Counts above 50 display as `50+`. `GET /status` itself does not expose a running/queued count — it only reports the `FAILED_EXPIRED` ingest count — so this line comes from the extra `GET /jobs` calls, not from the status payload.

## Worked example

```bash
# 1. Submit an ingest — returns a job ID immediately (202)
$ archon-search ingest --path ./handbook --collection handbook
Ingest job submitted: 3f2a9c1e-5b7d-4e0a-9c42-8d1f6a7b2e90. Collection: 'handbook'
Track progress with: archon-search jobs show 3f2a9c1e-5b7d-4e0a-9c42-8d1f6a7b2e90

# 2. Check the queue at a glance
$ archon-search status
...
Jobs: 1 running, 0 queued — run `archon-search jobs list` for details

# 3. Watch it to completion
$ archon-search jobs show 3f2a9c1e-5b7d-4e0a-9c42-8d1f6a7b2e90 --wait
job_id       3f2a9c1e-5b7d-4e0a-9c42-8d1f6a7b2e90
job_type     ingest
status       DONE
collection   handbook
...
```

## Related documents

- [Index](00_index.md) — UserManual table of contents.
- [Ingestion and collections](50_ingestion_and_collections.md) — the operations that create jobs.
- [Export / import](90_export_import.md) — resumable bulk jobs.
- [Running the server](40_running_the_server.md) — the server the CLI proxies to.
- [Operator: maintenance and jobs](../OperatorGuide/50_maintenance_and_jobs.md) — retry policy, `FAILED_EXPIRED`, and the maintenance loop.
- [API reference](../Architecture/600_api_reference_or_public_interface.md) — full REST + MCP + CLI surface.
