**Purpose**: Define what to probe, what each `archon-search` endpoint actually tells you, and which alert rules are worth wiring up on a single host.
**Audience**: SREs and sysadmins operating `archon-search` in production.
**Status**: Draft
**Last reviewed**: 2026-11-08
**Next review**: 2027-11-08

# Monitoring and Alerts

`archon-search` exposes a small set of operator-relevant endpoints: the unauthenticated liveness/readiness pair `GET /health` and `GET /ready`, the authenticated `GET /status` and `GET /indexing-state`, and the `/telemetry/*` pair. Each surfaces one slice of state, and several important conditions are **not** covered. Treat this doc as the contract for what alerting can and cannot rely on. The endpoint inventory in [`../Architecture/160_operational_readiness_monitoring_and_reliability.md`](../Architecture/160_operational_readiness_monitoring_and_reliability.md) is the source of truth; this doc adds operator-facing thresholds and known gaps.

## Principles

1. **No SLO is declared.** Latency p50/p95 from `/telemetry/stats` are *regression guards*, not service-level objectives.
2. **Liveness and readiness are distinct.** `GET /health` proves only that the event loop answers (liveness). `GET /ready` proves four things: the storage connection is serviceable, the models check is no longer pending (the startup model warm-up (run on every start) and the background model validation have both finished, or warm-up failed), after a failed warm-up the default embedder and a configured reranker are nevertheless warm, and the lifespan's startup collection sync has finished (readiness). Neither forces a model load. See "Liveness vs readiness" below.
3. **Two endpoints are unauthenticated: `/health` and `/ready`.** Every other endpoint requires a Bearer token — monitoring scrapers must be granted a bona-fide API key. There is no scoped read-only credential. The two unauthenticated probes are deliberately terse and leak no collection names, paths, or counts.
4. **Telemetry is opt-in.** If `[telemetry].enabled = false`, `/telemetry/*` returns `{"enabled": false}` and you have no latency or success-rate data to alert on.

## Endpoint matrix

| Endpoint | Auth | Reflects | Does **not** reflect |
| --- | --- | --- | --- |
| `GET /health` | None | Process is up and accepting HTTP; body is exactly `{"status":"running"}` (`routes_health.py`). The version and the MCP bind address are only in the authenticated `GET /status`. | Storage connectivity, model warm-status, watcher state, indexing progress, queue depth. |
| `GET /ready` | None | Four gating conditions: storage connectivity; the models check is not `pending` (`pending` while model warm-up — run on every startup; `[database].eager_load_embedders` only widens its scope — or the background model validation is still running); after a **failed** warm-up, the default embedder and a configured reranker (`reranker_model` non-empty) must be warm; and the lifespan's startup collection sync has finished. `200` `{ready:true, checks:{storage:"ok", models:..., sync:...}}` when all clear; `503` `{ready:false, ...}` otherwise (`routes_ready.py`). `checks.models` is `"pending"` (gates), `"ok"`, `"warn"` (informational) or `"fail"`; `"fail"` answers `503` only through the default-models rule above (a warm-up that failed *and* left the default embedder or configured reranker cold), otherwise it is informational. A background task retries a failed warm-up (see below), so that `503` clears on its own. `checks.sync` reads `"pending"` while the startup sync is running (gates), else `"fail"` if the sync raised or completed with per-collection errors, else `"warn"` if the crash-loop guard suppressed it (the previous process died mid-ingest, or a sticky sentinel file from an earlier boot already marked it suppressed — suppression persists across restarts until cleared; `GET /status` shows `sync_result: "suppressed"` and a successful `POST /sync` clears both), else `"ok"`; `"fail"` and `"warn"` do NOT gate — both still answer `200`, since neither a corrupted collection nor a stale index must wedge readiness forever (check the log for a WARNING to confirm which). | Anything beyond the coarse `storage`/`models`/`sync` check flags — no names, paths, counts, or queue depth (by design). |
| `GET /status` | Bearer | Richest endpoint. Service fields `running`, `pid`, `version`, `sync_result` (`"pending"`/`"done"`/`"failed"`/`"suppressed"`/`null` — `"suppressed"` means the crash-loop guard skipped the startup sync because the previous process died mid-ingest); per-collection `path`, `doc_count`, `chunk_count`, `status`, `processed_files`, `total_files`, `eta_seconds`, `error`, `error_count`, `watching`; plus the `readiness`, `model_validation`, `backup`, `maintenance`, `telemetry`, `graph`, `description` (collection-description provider health; `null` when the feature is off), and other sub-objects (`routes_status.py`); namespace-filtered (the `description` block's last attempt is process-wide). | Search latency (see `/telemetry/*`), recent per-query failures. |
| `GET /indexing-state` | Bearer | Raw machine-readable indexing state per collection (`routes_state.py`); the same progress data as `/status` minus the service header and sub-objects. | Anything not in `.indexing_state.json`. Returns `{"collections": {}, "last_updated": null, "trigger": null}` when no state file exists. |
| `GET /telemetry/stats?since=&until=` | Bearer, **admin** key (`403` otherwise) | `total_queries`, `success_rate`, p50/p95 `latency_ms`, `by_endpoint`, `by_collection`, `error_breakdown`, `skipped_lines`, `truncated_count` (`routes_telemetry.py`). | Anything when `enabled = false` — body is `{"enabled": false}`. |
| `GET /telemetry/entries?...` | Bearer, **admin** key (`403` otherwise) | Paginated entries with `collection`/`endpoint`/`status`/`error_kind` filters; `limit` capped at 200 (`routes_telemetry.py`). | The raw query string — by structural invariant (`telemetry/entry.py`). |

For exhaustive request/response fields, treat `GET /openapi.json` as authoritative rather than enumerating them here.

## Liveness vs readiness

`archon-search` ships a documented liveness-vs-readiness split (feature B2). The two probes answer different questions and both are reachable without the API key.

### `GET /health` — liveness (what it does not catch)

`GET /health` returns the moment the event loop can answer. It performs **no** internal checks, so it returns `200` even when:

- LanceDB is unreachable (search will then fail — see "Search pipeline failures" below).
- The embedder or reranker model has not been loaded yet.
- The watcher loop has died.
- The job-store file is corrupt.
- The telemetry writer queue is dropping entries.

A passing `/health` only proves the HTTP listener is alive. Use it for `launchd`/`systemd`/reverse-proxy liveness and the install-time up-check — never as a readiness gate.

### `GET /ready` — readiness (storage + pending models check + startup sync; everything else informational)

`/ready` gates on **four conditions**: a storage ping (`SearchStore.ping()`, TTL-cached, timeout-guarded); whether `checks.models` is still `pending` — model warm-up still running (the lifespan starts a warm-up task on **every** startup, regardless of `[database].eager_load_embedders` — that flag only widens the task's scope from the default embedder to every per-collection model) or the background model validation not finished yet (it starts alongside warm-up, never raises, and is bounded as listed under [`validation_timeout_seconds`](../UserManual/30_configuration.md#database); a timeout reports `fail`); whether, after a warm-up that ended `FAILED`, the pipeline's default embedder or a configured reranker is still cold (live state, not the validation result: a slow host's validation timeout reports both probes false even though the models warmed fine, so gating on it could wedge `/ready` forever); and whether the lifespan's backgrounded startup collection sync (`app.state._startup_sync_task`) is still running. It returns `200 {ready:true}` once the store is connected, neither warm-up nor validation is outstanding, the default models serve, and no startup sync is in progress, and `503 {ready:false}` when the storage ping fails or times out, while warm-up or validation is still running, after a failed warm-up that left the default embedder or configured reranker unloaded (that replica cannot embed: every ingest fails and every search runs FTS-only, so a load balancer must not route to it), or while the startup sync is rebuilding the index (`routes_ready.py`). The `503` body is the `ReadinessResponse` model itself, **not** the `{"detail": ...}` error envelope — a 503 here is an expected "not ready yet" signal, not a pipeline error. Distinguish the causes from the body: `checks.storage: "fail"` is a datastore fault; `checks.storage: "ok"` with `checks.models: "pending"` is warm-up or model validation in progress; `checks.storage: "ok"` with `checks.models: "fail"` is a failed warm-up with the default models cold; `checks.sync: "pending"` means the startup sync is still running; `checks.sync: "fail"` means the sync either raised or completed with per-collection errors, but unlike the other causes it does NOT gate the status code — `/ready` still answers `200` in that case.

**Self-healing.** After a failed warm-up the lifespan runs `run_warmup_recovery` (`server/warmup.py`): it retries loading the default models in the background, waiting 5 s and doubling up to a 300 s cap, and stops once the default embedder and a configured reranker are warm (a search or ingest that warms them meanwhile also ends the loop). It then reloads the per-collection models, sets the warm-up result to `DONE` and re-runs the model validation, so `/ready` returns to `200` with no restart and no traffic once a transient cause (a download error, a network timeout) is over. It logs `model warm-up recovered: the default models are warm`. A deterministic cause (an invalid `[database].embedding_model` / `reranker_model`, a full disk, `HF_HUB_OFFLINE=1` with no cached weights) keeps `/ready` at `503` and the retries going until fixed.

Everything else — model-validation outcome, watcher liveness, index-build state, queue depth — is **reported informationally on `/status`** and does **not** gate `/ready`. In particular:

- Cold models (`embedder_warm: false` / `reranker_warm: false`) reported on `/status` never gate `/ready` by themselves; only a `pending` models check does (`warmup_result == "pending"`, or `model_validation` not yet produced), or, after a failed warm-up, a cold default embedder or configured reranker. Once warm-up and validation complete, a per-collection embedder that warm-up did not cover (`eager_load_embedders = false`) can still read cold while `/ready` answers `200`. A per-collection preload failure, a probe-only failure (a validation result that says `fail` while the warm-up's own instances are warm) and an empty `reranker_model` (reranker disabled on purpose) never gate. Reading warm-status never triggers a load (lazy-load contract preserved).
- A `warn` model-validation result (`checks.models`) is informational and never flips `/ready` to `503`; a `fail` does so only through the default-models rule above — otherwise the lazy-load contract means a search may still succeed.
- A `failed` collection surfaces only as the `collections_failed` count on `/status`; it never flips `/ready` to `503`.
- Description health (`description` on `/status`: provider key, startup-probe `reachable`, context window, last attempt) never gates `/ready` and never appears in `provider_warnings`; a down description provider leaves `/ready` at `200`.
- A missing/corrupt indexing-state file never gates readiness (search reads LanceDB, not the state file).
- While the startup sync gate is active, `POST /sync` (and `archon-search sync`) also answers `409` — both share `app.state.sync_lock`.

Point supervisors and load balancers at `/ready` for "route traffic / restart" decisions — it acts on the status code without holding the API key.

### The rich `readiness` block on `/status`

The authenticated `GET /status` carries a `readiness` sub-object (`ReadinessDetail`, `routes_status.py`) with the informational numbers the terse `/ready` body withholds:

- `storage_connected` (bool)
- `embedder_warm` / `reranker_warm` (bool; side-effect-free)
- `jobs.pending` / `jobs.running` (queue-depth counts)
- `collections_indexing` / `collections_failed` (counts derived from indexing state)
- `watcher` — `{running: false}` when no `WatcherManager` was started (`[collections].watch` is off, or startup failed); otherwise `{running: true, watching: [...]}` (also on a server with no folder, where the list is empty; added and deleted folders enter and leave it at run time) (`server/readiness.py`). Note: the per-collection `watching` flag (`= config.watch`) reflects configured intent and can read `true` while `readiness.watcher.running` is `false`. This is expected, not a bug.

## Provider and model validation surface

A background task validates the configured embedder and reranker (and the llama-server reachability for LLM providers) shortly after startup, without blocking boot (feature D6; `model_validation.py`). An unavailable accelerator or an unloadable model surfaces in two places:

- **`GET /ready`** — the `checks.models` field: `pending` while validation runs (this, like a pending warm-up, keeps `/ready` at `503`), `ok` when both models load cleanly, `warn` when a device step-down occurred (e.g. `[database].device = "cuda"` on a host without CUDA → CPU), `fail` when a model could not load (`routes_ready.py`, `_model_check_status`). `fail` also covers a **terminally failed model warm-up** (`warmup_result == "failed"` — the warm-up task raised, exceeded `_WARMUP_TASK_TIMEOUT_SECONDS` = 600s, or finished with at least one model that could not load/warm, named in the `"model warm-up failed: <models>"` WARNING; a timeout logs `model warm-up failed: timed out after 600.0s`, suffixed `; still cold: <models>` when any covered model is still cold) — checked before the `model_validation` result, so it reports `fail` even when `model_validation` itself is clean or still pending. A `fail` changes the `200`/`503` status code only when the warm-up failed and the default embedder or a configured reranker is cold (see "`GET /ready`" above; the background retry clears it); every other `fail`, like `warn`, is informational — search keeps answering, degraded (FTS-only without the embedder, unreranked without the cross-encoder), while each request retries the cold model.
- **`GET /status`** — the `model_validation` sub-object: `{embedder_ok, reranker_ok, llama_cpp_ok, provider_warnings: [...], validated_at}` (`routes_status.py`). While validation is pending, the `*_ok` flags and `validated_at` are `null` (unknown is distinct from failed). `llama_cpp_ok` is also `null` when no ENABLED `[hyde]`/`[rag_fusion]`/`[graph]`/`[description]` uses `llama_cpp` (a disabled section is not probed), and when the validation task crashed and the fallback `failed_result()` recorded `embedder_ok`/`reranker_ok` `false` with `validated_at` set (that path never probes llama-server); otherwise it is `true` when every llama-server an enabled feature uses answered and `false` when any did not (one WARNING `llama_cpp: the server at <host:port> is not reachable ...` per unreachable server; the flag does not say which; warn-not-block). `provider_warnings` carries the actionable messages (e.g. `"device unavailable: cuda; models loaded on cpu"`; a failed model load reads `"embedder probe failed; see the log for details"` or `"reranker probe failed; see the log for details"`). The probe checks the pipeline's own embedder and reranker after warm-up finishes, not throwaway copies, so validation adds no second set of weights to memory.

`provider_warnings` also carries **graph prose-extraction engine state** when `[graph].enabled = true` (`graph_ner_status`, `model_validation.py`), prepended ahead of the probe warnings. It reports either that the `[graph]` extra is missing (`gliner` is not importable) — `graph prose entity extraction is disabled: gliner is not installed. Install archon-search[graph] to use graph prose entity extraction` — or that the probe could not determine it. The missing-extra warning carries no install command; a WARNING in the server log has the exact command for this install method. It does **not** report the model checkpoint: that is fetched lazily on first ingest, and a failed checkpoint load degrades per-document rather than surfacing here. This one is **not** search-affecting either way: it means prose entity/relation extraction is degraded, not that a query will fail. Fix it with that logged command (`pip install 'archon-search[graph]'` in a pip install) or by re-running `archon-search wizard` — see [`60_graph_operations.md`](60_graph_operations.md#provisioning-the-prose-extraction-model); triage it separately from a GPU/provider warning even though both raise `checks.models` to `warn`.

Every entry in `provider_warnings` is operator-actionable **by construction** — `checks.models` grades that field alone, so anything permanent and unactionable put there would pin the check to `warn` for the life of the deployment. There is deliberately no sibling channel for an unactionable disclosure; the `provider_notes` field that once carried one has been removed and nothing replaced it.

Alert on `model_validation.reranker_ok == false` or a non-empty `provider_warnings` to catch a GPU/provider misconfiguration before it fails a user query. HyDE / RAG-Fusion LLM provider reachability is reported separately under the `hyde` / `rag_fusion` sub-objects (`key_available`, `provider`) — it never appears in `provider_warnings`. Collection-description provider health is the `description` block (`key_available`, `reachable`, `last_attempt_ok`, `last_attempt_at`); `reachable` is the verdict of one startup probe that runs whenever `[description]` is enabled and is never refreshed (a provider that fails later shows as `last_attempt_ok: false`), so for the startup verdict alert on the log line: `Collection descriptions: provider <name> is not reachable (<reason>); generations will fail until that is fixed` (for `llama_cpp` the shared `llama_cpp: the server at <host:port> is not reachable (<reason>) …` line), logged once per process.

## Stage-level latency and request-correlation IDs

Feature B1 adds two observability surfaces, controlled by the `[observability]` config section (`config.py:81-83`, `stage_timings_enabled` default `true`, `request_id_header` default `X-Request-ID`):

- **Per-stage timings** (`embed`, `vector`, `fts`, `fuse`, `rerank`, `total`, plus ingest `parse`/`persist`) are emitted as structured log records and surfaced on the `POST /explain` response as `stage_timings_ms`. Use them to answer "which stage got slow?" without a profiler.
- **A request-correlation ID** is minted (or an inbound `X-Request-ID` honored) on every response and threaded into telemetry and logs, so a single request can be traced end-to-end.

These are diagnostics, not an SLA. Detailed field shapes and log-record attributes live in [`30_logging.md`](30_logging.md).

## What `/status` exposes (path and doc-count correctness)

`/status` joins three sources (`routes_status.py`, `status()`): (1) `SearchStore.get_all_collections_meta()`, (2) `IndexingStateStore.read()` from `db_path/.indexing_state.json`, and (3) the config-derived collection paths. The result is namespace-filtered. Per-collection field semantics:

- `path`: the config-resolved absolute storage path (e.g. `~/.archon-search/collections/my-docs`), or `""` when the collection has no configured path (ad-hoc-ingested or config-removed). Fixed in feature `2026-07-15-100` — it is no longer a hardcoded placeholder.
- `doc_count`: the cached `meta.doc_count` (fast, may lag a live recount). `chunk_count`: a **live** store count (`count_chunks`); a failure here logs a warning and reports `0` rather than 500-ing the endpoint.
- `status`: one of the `IndexingStatus` values `pending`, `in_progress`, `done`, `failed`, or the synthetic `not_yet_indexed` when no progress entry exists for a known collection (`routes_status.py`, `status()`). `GET /collections/` uses the same recorded values and adds `indexed` for a collection with chunks but no recorded progress.
- `processed_files` / `total_files`: monotonic counters reset per ingest. `processed_files < total_files` with `status == "in_progress"` is normal.
- `eta_seconds`: `compute_eta_seconds(cp)` — `None` if not enough samples or already complete.
- `error` / `error_count`: last error message and lifetime count for that collection. A non-null `error` does not necessarily mean the collection is unusable — re-ingest may succeed.

## Suggested alert rules

Starting thresholds for a single-host deployment. Tune to local noise; none correspond to a contractual SLO.

| Severity | Signal | Threshold | Rationale |
| --- | --- | --- | --- |
| Critical | `GET /health` 5xx or connection refused | 2 consecutive failures, 60s apart | Process or supervisor failure. |
| Critical | `GET /ready` 503 with `checks.storage == "fail"` | 2 consecutive failures, 60s apart | Storage connection down — search is broken even though the process is live. |
| Warning | `GET /ready` 503 with `checks.storage == "ok"` (i.e. `checks.models` and/or `checks.sync == "pending"`) | Still 503 more than 10 minutes after process start | The startup model warm-up, model validation (bounded as listed under [`validation_timeout_seconds`](../UserManual/30_configuration.md#database)) or the startup collection sync is abnormally slow. Some pending time is normal right after every restart — a large corpus can legitimately keep the startup sync pending past a Docker `start-period` — but a sustained pending state past this threshold points at a stuck model load or an oversized/stuck sync. |
| Warning | `GET /ready` (any status) with `checks.models == "fail"` | Any | Model warm-up failed terminally, or the background model validation could not load a model or timed out (`/status` `model_validation.provider_warnings` reads `validation timed out after <N>s` with both `*_ok` false — raise `[database].validation_timeout_seconds` on a merely slow host). Warm-up fails terminally when the task raised, exceeded `_WARMUP_TASK_TIMEOUT_SECONDS` = 600s, or finished with at least one model that could not load/warm — the log line `"model warm-up failed: <models>"` names them (a timeout logs `model warm-up failed: timed out after 600.0s`, suffixed `; still cold: <models>` when any covered model is still cold). When the cold model is the **default embedder or a configured reranker**, `/ready` answers `503` (the Docker `HEALTHCHECK` turns `unhealthy` once its retries run out) and the background retry (5 s doubling to 300 s) keeps trying; a cause that does not fix itself (invalid model name, full disk, `HF_HUB_OFFLINE=1` without cached weights) needs an operator, so alert on this row lasting longer than about 10 minutes. When only a per-collection model is cold, or the failure is validation-only, `/ready` stays `200` and search keeps answering, degraded — FTS-only while the query embedder is cold, unreranked fused ranking while the cross-encoder is cold; every search retries the cold model, so a transient cause heals on a later query. |
| Warning | `GET /ready` (any status) with `checks.sync == "fail"` | Any | The startup collection sync either raised or completed with per-collection errors in `SyncResult.errors`. **Not Critical**: it does not gate `ready`, so a corrupted collection cannot wedge readiness. Check the log for `"startup sync failed"` / `"startup sync completed with"` and re-run `POST /sync` (or `archon-search sync`, admin key) once the underlying cause is fixed. |
| Warning | `GET /ready` (any status) with `checks.sync == "warn"`, i.e. `/status` `sync_result == "suppressed"` | Any | The previous process died mid-ingest (job marked `FAILED / "process_restart"`) — or a manual sync's best-effort status write failed and the server restarted before the next successful job-store write, so its `RUNNING` row reloaded as `FAILED / "process_restart"` (see [140](../Architecture/140_error_handling_strategy.md#jobstore-persist-failures-and-post-sync)) — so the crash-loop guard skipped the automatic startup sync — and **keeps skipping it on every subsequent restart**, via a sticky sentinel file that survives reboots, until an operator resumes — the index is whatever the crash left behind. **Not Critical**: `/ready` answers `200` and search is served, which is exactly why this needs an alert rather than a probe. Check the log for `"startup sync SUPPRESSED"`, fix the cause (OOM, `kill -9`), then resume with `POST /sync` (or `archon-search sync`) — a clean run moves `sync_result` to `"done"` and `checks.sync` back to `"ok"`. |
| Critical | `GET /status` 5xx | 3 consecutive failures | Auth or storage broken; user search broken too. |
| Warning | `/status` `model_validation.reranker_ok == false` or non-empty `provider_warnings` | Any | Provider/model misconfiguration; searches fall back (unreranked results, or the slower provider) until fixed. **Exception**: a `provider_warnings` entry naming "graph prose entity extraction" or "graph NER model presence" affects graph prose extraction only, never search — see the graph prose-extraction paragraph above. |
| Warning | `error_count` increases on any collection in `/status` | Δ ≥ 1 per 10 minutes | Ingest path is repeatedly failing for that source. |
| Warning | `status == "in_progress"` with `processed_files` unchanged | Stuck > 30 min | Likely a hung ingest job; see [`90_incident_runbook.md`](90_incident_runbook.md). |
| Warning | `/status` `readiness.jobs.pending` climbing without draining | Sustained growth | Queue backing up; check job workers via [`50_maintenance_and_jobs.md`](50_maintenance_and_jobs.md). |
| Warning | `/telemetry/stats` `success_rate < 0.95` over last 24h | When telemetry is enabled | Pipeline regression — surfaces as HTTP 500/504 with `status="internal_error"`/`"timeout"` telemetry entries; see below. |
| Warning | `/telemetry/stats` `latency_ms.p95` regresses ≥ 50% vs. 7d baseline | Rolling window | Slow path; correlate with model load, ingest activity, disk pressure. |
| Warning | `skipped_lines > 0` in `/telemetry/stats` | Any non-zero | Schema-invalid JSONL lines; investigate the day's file under `~/.archon-search/search-logs/`. |
| Info | Telemetry log dir growth > 100 MB/day | Per disk-monitor | Adjust `[telemetry].retention_days` (default 30). |

### Search pipeline failures surface as 5xx (CON-5 resolved in A3)

Pre-A3, `POST /search` returned `200 OK` with `results: []` when the pipeline raised — alerting on HTTP status alone would miss the regression. **A3 resolved this**: pipeline stage exceptions now return HTTP 500 (plain-text `Internal Server Error` body — not JSON), and pipeline timeouts return HTTP 504 with `{"detail": "Search timed out"}`. Both paths emit a telemetry entry with `endpoint="search"` (`"search_with_context"` for `POST /search-with-context` and the MCP tool of that name) and `status="internal_error"` or `status="timeout"`, plus an ERROR-level log record on `archon_search.services.search_service`, the `SearchService` that runs every search (`event_type="search_pipeline_failure"` / `"search_timeout"`). `POST /search-with-context`, added later, behaves the same way. Alerts can key on 5xx rate plus the telemetry `status` field.

Notes:
- The 503 meta-lookup path returns `{"detail": "service unavailable: metadata store could not be reached", "code": "metadata_store_error"}` and, since the search service records every interface's outcome, emits one telemetry entry with `endpoint="search"` (`"search_with_context"` on that tool and `POST /search-with-context`), `status="internal_error"` and error kind `other` (plus the `logger.error` from `archon_search.services.search_service`). The entry is the same as for an unexpected search failure, so a count of `internal_error` entries includes metadata-store outages and the log message tells them apart: `search: meta lookup failed for collection ...` for a single `collection`, `multi-collection search: metadata lookup failed` for a `collections` fan-out (`search_with_context` takes one collection, so only the first form applies to it). A telemetry-only alert does not separate a 503 from a 500 — pair it with a 503-rate alert sourced from access logs or a reverse proxy.
- `HTTP 200` with `results: []` now unambiguously means the pipeline ran successfully and found no matching documents; it is **not** a failure signal.

See `BREAKING.md` and the resolved CON-5 entry in [`../Architecture/530_technical_debt_refactoring_roadmap.md`](../Architecture/530_technical_debt_refactoring_roadmap.md).

## Scraping recipes

### Liveness probe (no auth)

```bash
curl -fsS http://127.0.0.1:8765/health
```

Exit non-zero on failure. Suitable for `launchd`/`systemd` health checks and the reverse proxy's upstream probe.

### Readiness probe (no auth)

```bash
curl -fsS http://127.0.0.1:8765/ready
```

`curl -f` exits non-zero on the `503` "not ready" response, so a load balancer or supervisor can gate traffic on it without holding the API key.

### Status snapshot (auth required)

```bash
curl -fsS -H "Authorization: Bearer ${ARCHON_SEARCH_API_KEY}" \
     http://127.0.0.1:8765/status \
  | jq '{running, version,
         readiness: {storage: .readiness.storage_connected,
                     jobs: .readiness.jobs, watcher: .readiness.watcher.running},
         model_validation,
         collections: [.collections[] | {name, path, doc_count, status, error_count, eta_seconds}]}'
```

### Telemetry rate-and-latency snapshot

```bash
curl -fsS -H "Authorization: Bearer ${ARCHON_SEARCH_API_KEY}" \
     "http://127.0.0.1:8765/telemetry/stats?since=$(date -u -v-1d +%F)" \
  | jq '{total_queries, success_rate, p50: .latency_ms.p50, p95: .latency_ms.p95, skipped_lines}'
```

If the response is `{"enabled": false}`, telemetry is off in config and no further metrics are available.

## Logs

The default rolling log lives under `~/.archon-search/logs/` (macOS) or is captured by `journalctl --user -u archon-search` (Linux). Structured records (stage timings, correlation IDs, search-failure events) and the full logging layout are covered in [`30_logging.md`](30_logging.md).

## Related documents

- [`00_index.md`](00_index.md) — OperatorGuide reading order.
- [`30_logging.md`](30_logging.md) — log layout, stage-timing records, and request-correlation IDs.
- [`50_maintenance_and_jobs.md`](50_maintenance_and_jobs.md) — job queue, maintenance loop, and `/status` maintenance sub-object.
- [`60_graph_operations.md`](60_graph_operations.md) — graph status fields and community rebuilds.
- [`90_incident_runbook.md`](90_incident_runbook.md) — what to do when an alert fires.
- [`../UserManual/40_running_the_server.md`](../UserManual/40_running_the_server.md) — starting and running the server.
- [`../Architecture/160_operational_readiness_monitoring_and_reliability.md`](../Architecture/160_operational_readiness_monitoring_and_reliability.md) — authoritative endpoint catalogue and reliability targets.
