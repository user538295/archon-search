**Purpose**: Describe the operational surface of `archon-search` — what an operator can observe, how the service is installed and lifecycled, and the runbooks for the failure modes that actually occur.
**Audience**: Operators running `archon-search` on a workstation or single server, and maintainers extending its observability surface.
**Status**: Draft
**Last reviewed**: 2026-11-10
**Next review**: 2027-02-10

# Operational Readiness, Monitoring, and Reliability

`archon-search` is a single-process local daemon. There is no fleet, no orchestrator, and no upstream control plane — operational tooling reflects that. This document is the canonical reference for what the service exposes, how it is installed and supervised by the host OS, and what to check first when something is wrong. The component map is in `Architecture/100_system_architecture_overview.md`; failure-mode taxonomy lives in `Architecture/140_error_handling_strategy.md`; release lifecycle is in `Architecture/510_release_and_environment_strategy.md`.

## Principles

1. **No formal SLOs, SLIs, or SLAs.** `archon-search` is a local service. No availability or latency objective is declared or contractually promised. Latency p50/p95 are *captured* (telemetry, eval harness) as regression guards, not as production targets.
2. **Observability is local-only.** Health, status, indexing state, and telemetry are all served from the same process to the same operator. Nothing is exported off-box. Telemetry is opt-in and disabled by default (`Architecture/000_introduction_and_guiding_principles.md`, principle 4).
3. **OS-native supervision.** The service is registered as a `launchd` user agent (macOS) or `systemd --user` unit (Linux). The OS — not `archon-search` — is responsible for restart-on-crash and start-at-login.
4. **`/health` and `/ready` are unauthenticated; everything else requires bearer auth.** `GET /health` (liveness) and `GET /ready` (readiness) exist so a supervisor or installer can probe the port without holding the API key.
5. **State recovery via re-sync, not via clever rollback.** When indexes drift, the runbook is to re-run `archon-search sync` or `archon-search collection reindex`. There is no transactional repair path. Concurrent multi-collection syncs no longer lose progress: `IndexingStateStore` (`archon_search/progress.py`) serializes all mutating writes to `.indexing_state.json` via an internal `threading.RLock` (A6 closed `CON-3`; see `Architecture/530_technical_debt_refactoring_roadmap.md`). On-disk durability under power-loss or torn writes is still open, tracked under A7 (fsync).

## Reliability targets

| Pillar | Status                                                                                                                                                  |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------- |
| SLO    | **Not declared.** Single-tenant local service; no availability or latency objective.                                                                    |
| SLI    | Latency p50/p95 captured by `telemetry/reader.py::compute_stats` and `tests/eval/`. Treat both as **regression guards**, not production indicators.     |
| SLA    | **None.** No external promise of uptime or response time.                                                                                               |

If a future deployment needs an SLO, declare it in this document and pick an SLI that is *already* being captured — do not introduce hidden objectives.

## Observability surface

```mermaid
flowchart LR
  op[Operator / Supervisor] -->|GET /health| H[routes_health.py<br/>unauth]
  op -->|GET /ready| R[routes_ready.py<br/>unauth]
  op -->|GET /status<br/>Bearer auth| S[routes_status.py]
  op -->|GET /indexing-state<br/>Bearer auth| I[routes_state.py]
  op -->|GET /telemetry/stats<br/>GET /telemetry/entries| T[routes_telemetry.py]
  R --> RS[SearchStore.ping&#40;&#41;]
  S --> SS[SearchStore + IndexingStateStore]
  T --> TR[TelemetryReader<br/>~/.archon-search/search-logs/*.jsonl]
  proc[archon-search process] --> LOG[~/.archon-search/logs/archon-search.log]
```

### HTTP endpoints

| Endpoint                 | Auth        | Returns                                                                                                | Source                                  |
| ------------------------ | ----------- | ------------------------------------------------------------------------------------------------------ | --------------------------------------- |
| `GET /health`            | None        | `{"status": "running"}`. Liveness probe; no business state, no version and no MCP bind address (those are in the authenticated `GET /status`). Never returns 503. | `server/routes_health.py`               |
| `GET /ready`             | None        | `{"ready": bool, "checks": {"storage": "ok"\|"fail", "models": "pending"\|"ok"\|"warn"\|"fail", "sync": "pending"\|"ok"\|"warn"\|"fail"}}`. Readiness probe; returns HTTP 200 when storage is connected, `checks.models` is not `"pending"`, **and** the lifespan's startup collection sync is not still running; HTTP 503 otherwise. **D6** — `checks.models` reflects the background model-validation result; its probe outcome (`"warn"`/`"fail"`) does **not** gate `ready` or the HTTP status on its own — except that a failed warm-up which left the default embedder (or a configured reranker) cold answers 503 until the background recovery (`run_warmup_recovery`, 5 s doubling to 300 s) loads it; while validation has not finished (bounded as listed under [`validation_timeout_seconds`](../UserManual/30_configuration.md#database)) it reads `"pending"` and the endpoint answers 503 (S631); a failed warm-up reports `checks.models: "fail"` at once and ends the models gate even while validation runs. Model warm-up gates the same way: `checks.models` reads `"pending"` and the endpoint answers 503 until the warm-up task finishes. This is unconditional — the lifespan starts a warm-up task on every startup, and `[database].eager_load_embedders` only widens its scope from the default embedder to every per-collection model (S279). The startup-sync gate is likewise independent of that flag: `checks.sync` reads `"pending"` (and the endpoint answers 503) while the startup sync task is still running, else `"fail"` if the sync raised or completed with per-collection errors in `SyncResult.errors`, else `"warn"` if the crash-loop guard suppressed the sync (`sync_result == "suppressed"`), else `"ok"` — like `models`, `sync: "fail"`/`sync: "warn"` are informational only and do NOT gate `ready` (`/ready` answers 200 with either). | `server/routes_ready.py`                |
| `GET /status`            | Bearer      | Top-level `running` (bool, always `true` when this handler responds), `pid`, `version`, `warmup_result` (`"pending"\|"done"\|"failed"\|null`; warm-up runs on every startup, so `null` only before the lifespan has started the task), `sync_result` (`"pending"\|"done"\|"failed"\|"suppressed"\|null`; `null` when no collections are configured, `"suppressed"` when the crash-loop guard refused to start the startup sync), a per-collection list with `name`, `path`, `doc_count`, `chunk_count`, `status`, `watching`, `processed_files`, `total_files`, `eta_seconds`, `error`, `error_count` (filtered to caller's namespace), a `readiness` sub-object (`storage_connected`, `embedder_warm`, `reranker_warm`, `jobs`, `collections_indexing`, `collections_failed`, `watcher`), and a `model_validation` sub-object — always present, the all-null pending object until `validated_at` is set (S488); fields in [600_api_reference_or_public_interface.md](600_api_reference_or_public_interface.md). `path`, `doc_count`, and `chunk_count` are live: `path` is the configured absolute path of the collection (`""` for one with no configured path), `doc_count` is the meta row's count and `chunk_count` is counted from the store when the response is built (`0` when that count fails). | `server/routes_status.py`               |
| `GET /indexing-state`    | Bearer      | Machine-readable raw indexing state: per-collection `status`, file counters, timestamps, error, `error_count`. Empty object when no state file exists. | `server/routes_state.py`                |
| `GET /telemetry/stats`   | Bearer (admin key) | Aggregate stats over `[since, until]`: `total_queries`, `success_rate`, p50/p95 `latency_ms`, `by_endpoint`, `by_collection`, `error_breakdown`, `skipped_lines`. `enabled: false` body when telemetry is off. | `server/routes_telemetry.py`            |
| `GET /telemetry/entries` | Bearer (admin key) | Paginated raw entries with `collection`, `endpoint`, `status`, `error_kind` filters. Hard cap `limit ≤ 200`. | `server/routes_telemetry.py`            |

**Endpoint shape asymmetry — intentional**: `/health` is a *liveness* probe (`{status}`); `/ready` is a *readiness* probe (`{ready, checks}`). They serve different consumers and have different failure semantics. `/health` never returns 503 — if the process can answer at all, it is alive. `/ready` returns 503 when `SearchStore.ping()` fails, while the startup model warm-up (run on every start) or the background model validation is still pending, or while the lifespan's startup collection sync is still running, signalling that the service cannot yet serve search requests. Neither endpoint requires auth; both are safe to expose to supervisors that do not hold the API key.

**Gating vs. informational**: `/ready` is the correct gate for "can I send a query yet?" checks (e.g. installer warm-up polls, load-balancer health checks). `/status` is informational — it requires auth and returns per-collection progress, watcher state, and the full `readiness` sub-object including embedder/reranker warm status and job queue depth. Use `/ready` for automated gating; use `/status` for operator inspection.

**Description health (C7)**: with `[description] enabled = true`, `/status` carries a `description` sub-object (provider, key availability, `reachable` from the one-shot startup probe — `null` until probed, effective context window and its source, the backfill flag, last attempt result and time). It is informational only: description health never enters `/ready` or `model_validation.provider_warnings`, and the probe is not repeated while the server runs. The field is `null` when the feature is off.

**`watcher.running` flag**: the `readiness.watcher.running` field on `/status` reflects the live state of the watchdog observer. The legacy top-level `watching` field on each `StatusCollectionEntry` item is per-collection (whether that collection's path is being watched) and remains separate. Do not conflate the two — `readiness.watcher.running = false` means the watcher process is not running at all; `collections[].watching = false` means that specific collection is not under active file-watch (e.g. it was registered without a path). The watcher exists whenever `[collections].watch` is on, so `running` is `true` also on a server with no folder, and a folder added at run time shows as watched once its observer has started.

**MCP endpoint (D9)**: the MCP control plane is served at `/mcp` on the **existing REST port** (8765 default) — there is no separate MCP port or process. It is mounted inside the FastAPI lifespan when `config.mcp.enabled` is `true` (the default). `GET /status` (not the unauthenticated `GET /health`) exposes an `mcp` object with `mcp.enabled` (bool) and `mcp.bindAddress` (the `host:port/mcp` URL the MCP endpoint is reachable on, e.g. `127.0.0.1:8765/mcp`); the field is `null` when `config.mcp.enabled = false` or the mount failed to start. Because the mount is best-effort, a mount failure leaves REST fully functional and is logged at WARNING — check `~/.archon-search/logs/archon-search.log` if `/mcp` is unreachable while REST answers.

### Correlation IDs and `X-Request-ID`

`RequestContextMiddleware` (`archon_search/server/middleware_context.py`) runs on every HTTP request. It reads the inbound `X-Request-ID` header (or the header name configured via `[observability].request_id_header`), validates it against the regex `^[A-Za-z0-9._-]{1,128}$`, and either accepts the caller-supplied value or mints a fresh `uuid4().hex`. The resolved ID is:

- Written back as the `X-Request-ID` response header on **every** response (including `/health`, `401`, and `422`).
- Stored in the `correlation_id` ContextVar (`archon_search/observability.py`), which is read by structured-log emit sites in `/search`, `/search-with-context`, and the MCP `search`, `search_with_context`, `ingest_file`, and `ingest_directory` tools, and by `SearchService`, `ExplainService` and `RouteService` (`ExplainService` serves REST `/explain` and the MCP `explain` tool, logging and recording the `explain` telemetry entry once for both; `RouteService` does the same for REST `/route` and the MCP `route` tool and its `route` entry).
- Recorded on each `TelemetryEntry` (when telemetry is enabled) via the `correlation_id` field.

Clients that want to correlate their log lines with server-side log lines should send a stable `X-Request-ID` (one per logical request). Clients that do not supply one will still receive a server-minted ID in the response they can use for retroactive correlation.

The header name can be changed from the default `"X-Request-ID"` via `[observability].request_id_header` in `archon-search.toml`. Both the inbound check and the response header use the configured name, lowercased.

### Log file

`configure_logging()` (`archon_search/logging_setup.py`) is called in `run_server()` right after the config path is resolved, before anything there logs. When `[logging].log_file` is non-empty (the default is `~/.archon-search/logs/archon-search.log`; `ARCHON_SEARCH_DATA_DIR`, when set, replaces any non-empty value with `<data dir>/logs/archon-search.log`), it opens a `TimedRotatingFileHandler` that rotates at UTC midnight and retains `[logging].backup_count` (default 7) rotated files. File logging is therefore **active by default** — no explicit opt-in is required.

Set `log_file = ""` to disable file logging and write to stderr only (recommended for containers and multi-worker deployments). For Docker the simpler path is to keep TOML at defaults and rely on `ARCHON_SEARCH_CONTAINER=1` (baked into the published image): `configure_logging()` then attaches a `StreamHandler(sys.stderr)` to the `archon_search` logger in addition to any file handler, so `docker logs` captures application output regardless of `log_file`. The container handler uses the same formatter as the file handler (text or JSON per `[logging].format`).

When `log_file` is non-empty, `configure_logging()` sets `logger.propagate = False` to prevent duplicate output — log output goes **only** to the file, not to stderr. Operators expecting logs in both destinations simultaneously must use a separate log-forwarding solution. macOS launchd users should be aware that `StandardErrorPath` output will be empty while `log_file` is configured.

**Log format**: when `[logging].format = "json"` (default is `text`), each record is a single-line JSON object suitable for ELK, Loki, or Datadog. JSON records emitted during an active HTTP request include a `correlation_id` field matching the request's `X-Request-ID`.

Three independent code paths reference the log path and they are **not kept in sync**:

- `platform/macos.py::LaunchdSearchService.register` derives the fixed `get_data_dir() / "logs" / "archon-search.log"` (`~/.archon-search/logs/archon-search.log` unless `ARCHON_SEARCH_DATA_DIR` is set) and writes it into the plist's `StandardOutPath` / `StandardErrorPath`. It does **not** read `cfg.log_file`.
- `logging_setup.py::_attach_file_handler` (called by `configure_logging()` in the server process) creates `Path(cfg.log_file).expanduser().parent` and opens `cfg.log_file`. It does not feed `cfg.log_file` into the plist.
- The installer's readiness gate (`install/installer.py::_service_log_offset` / `_service_log_crash`) reads `cfg.log_file` for startup crash lines. It does not feed `cfg.log_file` into the plist either.

Consequence: if an operator customizes `cfg.log_file`, the macOS plist will still point at the data-dir-derived default path. For the running service this is moot: the plist (and the systemd unit) also set `ARCHON_SEARCH_DATA_DIR`, so the server's own `log_file` is that same path whatever the TOML says; a customized `log_file` takes effect only for a `serve` run with the variable unset. The `cfg.log_file`-driven directory creation only affects code paths that actually open `cfg.log_file` (the in-process `TimedRotatingFileHandler`).

The Linux unit (`platform/linux.py::_UNIT_TEMPLATE`) delegates stdout/stderr to `journalctl --user -u archon-search`. There is no rotation policy in the systemd unit itself — rotation is handled in-process by `TimedRotatingFileHandler`.

### Telemetry JSONL

When `telemetry.enabled = true` in `~/.archon-search/archon-search.toml`:

- `telemetry/writer.py` runs a single background drain task per process, fed by a bounded `asyncio.Queue` (default 1024). When the queue is full it drops the **oldest** entry, never the new one, and emits one rate-limited warning per minute. Drop atomicity is asserted in the module docstring: `enqueue()` is intentionally synchronous because the drop-and-replace sequence must not interleave with the drain loop.
- One file per UTC day at `~/.archon-search/search-logs/YYYY-MM-DD.jsonl`. Each line is ≤ 8 KiB; oversize entries truncate `result_doc_ids` via binary search and set `truncated: true`.
- `telemetry/reader.py` parses these files for the `/telemetry/*` endpoints. Malformed lines increment `skipped_lines` and are surfaced in the response, never silently swallowed.
- `telemetry/pruner.py` deletes files where `file_date < today - retention_days` once every 24 hours. Today's file is never deleted regardless of retention.
- **Structural invariant**: telemetry entries cannot carry the raw query string. The factory methods in `telemetry/entry.py` do not accept a `query` parameter. Do not add one.

`export_enabled = true` is coerced to `false` with a warning at config load (v1); there is no remote sink.

### Stage-latency surface (`stage_timings_ms`)

When `[observability].stage_timings_enabled = true` (the default), `bind_stage_recorder()` wraps the active request with a `StageRecorder` (`archon_search/observability.py`). Individual pipeline stages — embedder, router, store, reranker — are each wrapped with `record_stage("<stage_name>")`, which records blocked-coroutine wall time using `time.perf_counter()`. HyDE generation is excluded: it runs under `paused_stage_recorder()`, so neither its LLM call nor its hypothesis `embed` appears, and `total` omits its wall time — including any wait for a cold embedding model that the hypothesis embed absorbs on `explain` (when HyDE is requested, not suppressed (`graph_mode` set or RAG Fusion on) and produced a vector, that embed absorbs the cold build of the serving embedder, the collection's or the global one on a fan-out, and the pipeline reuses the vector without a further embed; a routed call embeds first in `ExplainService._rank` with the global embedder, inside the timed window, so a cold global model stays in `total`, and a chosen collection on another model has its cold embedder absorbed in HyDE only when HyDE ran; a pinned call without HyDE embeds first in the pipeline, inside the timed window); `search_with_context` skips HyDE on a cold embedder, like `search`, so there is nothing to absorb. The bounded `warmup_for_search` wait is never paused: on single-collection `POST /search` and on `POST /search-with-context` it runs inside the timed window and stays in `total`.

At the end of each handled request the structured log line emitted by the route (for `explain`, by `ExplainService`, for every path: pinned, routed and fan-out; for `route`, by `RouteService`, for REST `/route` and the MCP `route` tool, with a null `collection`) includes a `stage_timings_ms` key with a `dict[str, float]` of stage names to milliseconds. For `POST /explain` (REST) and the `explain` MCP tool, `stage_timings_ms` is also **included in the response body** when timings are enabled; when `stage_timings_enabled = false` the field is absent from the response entirely. The log line carries `stage_timings_ms` on a failed call too for `search` and `route` (`run_with_stage_timings(log_on_failure=True)`), but `explain` logs it only for a successful call (`log_on_failure=False`). `route` leaves the timings out of its response body.

**Interpretation note**: the recorded durations are blocked-coroutine wall time, not pure stage CPU time. They include any event-loop scheduling latency that accumulates between the `yield` in the calling coroutine and the actual stage execution. Do not interpret them as CPU profiles; treat them as relative ordering and rough magnitude indicators for identifying which stage dominates latency on a given query.

## Service install and lifecycle

```mermaid
flowchart TB
  CLI[archon-search install] --> INST[cli/install_cmd.py::install]
  INST --> CFG[Create data-dir/archon-search.toml<br/>if absent]
  INST --> DIRS[mkdir db_path, logs/]
  INST --> LEGACY[Detect + remove legacy<br/>service definition]
  INST --> REG[service.register&#40;&#41;]
  REG -->|macOS| L[LaunchAgents/com.archon.search.plist]
  REG -->|Linux| U[~/.config/systemd/user/archon-search.service]
  REG -->|Windows| X[NotImplementedError]
  INST --> START[service.start&#40;&#41;]
  INST --> WAIT[Poll GET /health up to 60s]
```

The active install path is `cli/install_cmd.py::install` (wired into `cli/main.py`). `archon_search/install/installer.py::RealInstaller` (constructed via `create_installer`) is the **profile-aware installer** called by `cli/install_cmd.py` — it handles disk-space checks, profile selection, Jina license gating, config writes, model pre-warming, service registration, and health polling. The full C0 install flow is documented in `100_system_architecture_overview.md` (see "Install Profile Registry (C0)").

The `SearchServiceLifecycle` ABC (`platform/service.py`) declares `start`, `stop`, `restart`, `status`, `register`, `unregister`, plus a side-effect-free `validate_registration` hook (default: accept; platforms that validate override it) and `replace_registration`, which the installer calls to run `validate_registration`, then `pre_activate_cleanup` (a best-effort stop: a failed stop is logged at DEBUG, not raised), then `register`, so a registration the platform refuses leaves the running service untouched. Concrete implementations:

- **macOS (`platform/macos.py::LaunchdSearchService`)** — writes `~/Library/LaunchAgents/com.archon.search.plist`; `KeepAlive=true`, `ThrottleInterval=60`, wrapped in `/usr/sbin/taskpolicy -b` (background QoS). `start()` is a no-op if `launchctl list com.archon.search` already reports it loaded. The plist is rendered with `plistlib` and the `run-server.sh` wrapper `shlex.quote`s its paths; `validate_registration()` refuses paths the plist or wrapper cannot carry intact, or that the server would read back stripped of surrounding whitespace, and `register()` runs the same check (`_validated_service_paths`) first, dry-run included; see `OperatorGuide/10_deployment_topologies.md`.
- **Linux (`platform/linux.py::SystemdSearchService`)** — writes `~/.config/systemd/user/archon-search.service`; `Restart=always`, `RestartSec=5`, `Nice=10`, `CPUQuota=50%`. `register()` runs `daemon-reload`, `systemctl --user enable`, and `loginctl enable-linger $USER` so the service survives logout. `validate_registration()` refuses an empty or undetermined interpreter path and paths the unit file cannot carry, or that the server would read back stripped of surrounding whitespace, and `register()` runs the same check (`_validated_unit_fields`) first, dry-run included. The empty-interpreter and server-strip refusals are shared with macOS via `platform/service.py` and run first, before the systemd-specific checks; see `OperatorGuide/10_deployment_topologies.md`.
- **Windows (`platform/windows.py::WindowsSearchService`)** — every lifecycle method, `validate_registration` included (so the wizard fails before any download), raises `NotImplementedError("Windows service management not yet supported — run archon-search start manually")`. `status()` always reports `running=False`.

GPU detection (`platform/runtime.py::SearchRuntime.detect_gpu_type`) is **not gated by OS**: it first invokes `nvidia-smi` on any platform, and returns `GpuType.CUDA` whenever `nvidia-smi` exits with rc=0. Only if `nvidia-smi` is missing or fails does it fall back to checking `platform.system() == "Darwin" and platform.machine() == "arm64"`, which returns `GpuType.METAL` (shown as `Apple GPU (mps)` in the wizard). Otherwise it returns `GpuType.NONE` and the wizard writes `device = "cpu"`.

`RealInstaller.configure_device(device, section=...)` writes `[<section>].device` (default `[database]`) and skips the rewrite when the value is unchanged. `archon-search wizard` calls `BaseInstaller.run()` (`cli/install_cmd.py::wizard`), which detects the GPU at its internal "Step 2b" and writes `[database].device` at its internal "Step 9" (`_probe_and_configure_device`) — these are the step comments in `install/installer.py`, not the user-facing step numbers in `UserManual/20_wizard.md`. Two facts matter architecturally: an accepted Apple GPU or CUDA is written as `device = "auto"` only after PyTorch's `auto` device resolves to an accelerator **and** both models load and run on it (`_accelerator_validated` → `model_validation.validate_device`, ADR 16); anything else — no GPU detected, a declined prompt, `--disable-gpu`, or a failed check — writes `device = "cpu"` explicitly (a failed check also prints `Warning: <Apple GPU|CUDA> validation failed — falling back to CPU.`), because a re-run keeps the previous `[database].device`. On linux/x86_64 with CUDA accepted and `torch.cuda.is_available()` false, the wizard first swaps torch to the `+cu132` build (`extras._install_cuda_torch`) and verifies the swap in a fresh interpreter; there is no `onnxruntime-gpu` swap and no CoreML or split embedder/reranker device — one `[database].device` covers both models. At runtime an explicit `mps` / `cuda` the host lacks steps down to CPU with one WARNING per process (`torch_runtime.resolve_device`). The per-case matrix is canonical in [`UserManual/20_wizard.md` — `[database]` section](../UserManual/20_wizard.md#database-section). `archon-search install` (`run_register_and_start()`) only registers and starts the service and writes no device. Operators can override by editing `[database].device` after installation.

`[graph].device` is settled separately, after the model pre-warm (`run()`'s internal Step 14; Step 8 in `UserManual/20_wizard.md`), by a two-stage device probe (`install/device_probe.py`): stage 1 (`probe_device_availability`) is a free pre-download check that reports what `torch_runtime.resolve_device` would pick, stage 2 (`probe_device_validation`) reports the device the pre-warm actually placed the model on. Only when both stages validate a non-CPU device is the operator offered the accelerator, with the accelerator as the default. A failed validation shows no prompt: when an accelerator was requested (a candidate other than `cpu`) and the pre-warm placed the model on CPU or produced no device (the graph pre-warm failed or the pre-warm deadline skipped it), `[graph].device = "cpu"` is written and the reason is logged at WARNING, never raised and never printed as wizard UI; the CLI configures no logging, so that WARNING reaches the operator's stderr via `logging.lastResort` (`installer.py::_configure_graph_device`). The no-write case is narrower: only when nothing was requested *and* the pre-warm produced no device does the probe report `not_yet_validated`, logging `Graph accelerator not validated (pre-warm did not run) — leaving CPU.` and writing nothing, because `[graph].device` already defaults to `cpu` and there is no evidence to justify overwriting a value the operator set by hand. `--skip-preload` skips the settle step: stage 1 still runs before any download, but there is no stage 2 and no write. Nothing is settled when graph extraction is not installed, or when its extra failed to install. `--graph-device` supplies the candidate for non-interactive installs (which otherwise take no accelerator, i.e. `cpu`) and is itself overridden by `--disable-gpu`; the same validation gate still decides whether the accelerator or CPU is written.

## Container deployment (C9)

The Docker image bypasses the platform service lifecycle entirely: there is no `launchd` plist and no systemd unit. `tini` runs as PID 1 and execs `archon-search serve`, which calls `load_config(path, serve=True)` (host defaults to `0.0.0.0` because the image sets `ARCHON_SEARCH_CONTAINER=1`; native `serve` stays on `127.0.0.1`) and then `run_server(config, config_path)` in the foreground. Lifecycle is the orchestrator's responsibility: `docker stop` sends `SIGTERM`, uvicorn drains in-flight HTTP requests for at most `[server].graceful_shutdown_seconds` (default 25, passed as `timeout_graceful_shutdown`), the FastAPI lifespan disconnects the store and drains telemetry, and the process exits; `docker-compose.yml` ships a 30-second `stop_grace_period` to give the lifespan room to finish.

**Shutdown behaviour (measured 2026-10-25, Apple M4 Pro host and the arm64 image).** `SIGTERM` on an idle server exits in 0.14–0.27 s with return code −15 (143 as the container's exit status); under search, ingest or mixed load it takes 0.2–0.8 s. In-flight requests complete (clients only see `ConnectError` after the socket closes, no 5xx), running ingest, reindex and sync jobs end `CANCELLED` (and stay so after the next start; a model-change reindex writing its switch is waited for and ends `DONE`), an export or import still running at exit stays `RUNNING` and is rewritten `FAILED` `process_restart` on the next start (one that finishes during the shutdown ends `DONE`), and `docker stop` took 0.40 s with exit 143 and no traceback. `SIGINT` (Ctrl-C) exits with return code 0 in about 0.8 s idle and at most 1.1 s under load — except **during warm-up**, where it waits for the in-flight model load to finish (1.8–3.4 s measured; about 3 s for bge-large), because `from_pretrained` cannot be interrupted and the load runs in a non-daemon thread that is joined at exit; `SIGTERM` during warm-up does not wait. Nothing is corrupted either way. A shutdown during the model-validation window logs no traceback.

Two image variants are published to GHCR on every tag push by `.github/workflows/archon-search-release.yml`: `:latest` / `:<version>` (CPU, base `python:3.13-slim`) and `:gpu` / `:<version>-gpu` (NVIDIA CUDA base image with PyPI's CUDA build of PyTorch). Both bake the source commit into the `org.opencontainers.image.revision` label; `docker inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}'` resolves which commit produced a given pulled tag, which matters because the `:gpu` floating tag is not deleted on a failed GPU build — operators may pull a stale `:gpu` and need to verify the SHA.

The image declares a `HEALTHCHECK` against `GET /ready`:

```
HEALTHCHECK --interval=15s --timeout=5s --start-period=600s --retries=3 \
  CMD python3 -c "import urllib.request, sys; urllib.request.urlopen('http://localhost:8765/ready')" || exit 1
```

The `start-period=600s` gives the storage layer (and the first-start runtime-extras install, plus the model warm-up and any startup sync) time to finish before failures count against the `retries` budget; `docker ps` reports `(healthy)` only once `SearchStore.ping()` returns OK **and** model warm-up, the background model validation and (when applicable) the startup sync have all completed (a failed warm-up ends the models wait at once) — see below. **The `/ready` `ready: bool` (and thus this HEALTHCHECK) is not gated on the model-validation outcome** — D6 added a `checks.models` field that *reports* background model-validation state; a `"warn"`/`"fail"` result never affects `ready` or the HTTP status, but a still-running validation (`"pending"`, bounded as listed under [`validation_timeout_seconds`](../UserManual/30_configuration.md#database)) keeps it at 503 (S631). It **is** gated on model warm-up, on every configuration: the container reports unhealthy until the warm-up task completes, which is how the orchestrator waits for a search-ready server. `[database].eager_load_embedders = true` only extends warm-up to every per-collection model; left at its default `false`, warm-up still covers the default embedder and the reranker, so the first `/search` after a healthy start no longer pays the cold cross-encoder build (S279) — the warm-up task builds the cross-encoder before any embedder, so a warm-up that times out or fails leaves an embedder cold, not the reranker. A warm-up that failed outright still reports `ready: true` (only `checks.models: "fail"` records it), so a healthy start is not by itself proof the models are warm. A per-collection model outside warm-up's scope is still lazily loaded on first use.

`/ready` is **also** gated on the lifespan's startup collection sync — unconditionally, regardless of `eager_load_embedders`. The sync itself is bounded: `_STARTUP_SYNC_TIMEOUT_SECONDS = 1800.0` (`app.py`) wraps it in `asyncio.timeout(...)`, so a wedged or oversized sync is force-marked `checks.sync: "fail"` at 1800s and `/ready` recovers to `200` — it does not gate `ready` (see above), so this is not an unbounded hang. A sync that skipped a collection which a job may still write (an add's first indexing, for one) reports it in its errors, which also ends the startup sync job `FAILED` with `checks.sync: "fail"`; run `POST /sync` once the job has ended. That 1800s bound is well above the default `start-period=600s` + `interval=15s --retries=3` (~645s of grace before `retries` are exhausted), so on a first boot against a large corpus `docker ps` can still report the container unhealthy well before the sync's own ceiling fires. Under a restart policy or an orchestrator's `depends_on: service_healthy`/liveness-probe-triggered restart (plain `docker run`/`docker-compose` does not restart on unhealthy by itself), this can restart the container somewhere in that ~645s–1800s window, discarding the in-flight sync attempt. The bound guarantees the sync eventually terminates and stops gating `ready` — it does not guarantee the container stays `(healthy)` through a single attempt — but because the sync is incremental (already-indexed files are skipped on the next run), a restarted attempt still makes net progress, so successive boots converge on a fully-synced index even under repeated restarts; avoiding the restarts (and the wasted re-scanning) entirely is still preferable. Operators seeding a large corpus on first boot should either raise `--start-period` (or the compose/Kubernetes equivalent) past the expected sync duration, or pre-warm the volume by running an initial sync out-of-band (e.g. `docker run` once with `--health-cmd` disabled, or `archon-search sync --wait` before wiring the container into a restart-triggering orchestrator) so subsequent starts see an already-synced index. `checks.sync: "pending"` on `/ready` (`docker exec <container> curl -s localhost:8765/ready`) confirms this cause directly (`"fail"` once the 1800s bound has been hit); `docker logs` also shows `"startup sync"` log lines to distinguish "still syncing" from a hung or crashed sync. This entire risk is conditional on at least one collection being configured (`pinned_collections` or `[collections]` non-empty, `app.py`) **and** on the crash-loop guard not firing — when the job store reports `crashed_ingest_on_load` (an ingest-family job was rewritten to `FAILED / "process_restart"`, i.e. the previous process died mid-ingest — including inside a previous startup sync, which runs under a `SyncJob` of its own so it leaves that marker) **or** the sticky suppression sentinel file (`archon-search-sync-suppressed.json`, `sync_suppression.py`, under the data dir) already exists from an earlier boot, the task is deliberately not spawned either, and `GET /status` reports `sync_result: "suppressed"` (`/ready`: `checks.sync: "warn"`, still 200). Suppression is **sticky across restarts**: it persists on every boot after the crash — even once the crashed job row has gone terminal and `crashed_ingest_on_load` would no longer fire on its own — until an operator runs `POST /sync`, whose clean completion (no exception, no per-collection errors) deletes the sentinel and moves `sync_result` from `"suppressed"` **or** `"failed"` to `"done"`: with an empty config the startup-sync task is never spawned, so `checks.sync` is always `"ok"` and none of the above applies — this is the state of the bare `docker run` quickstart in `UserManual/140_running_with_docker.md`.

`ARCHON_SEARCH_DATA_DIR=/data` is baked into the image so every runtime path (LanceDB index, logs, telemetry JSONL, key file, jobs file, fasttext/graph models, ingest history) lands on a single mounted volume; the embedder/reranker weights land in `/data/models` on the same volume (the directory is pre-created in the image). Without a volume the key regenerates on every container start. See [`UserManual/140_running_with_docker.md`](../UserManual/140_running_with_docker.md) for the env-var matrix and the dev/test/prod docker-compose stack.

## Runbooks

### Start, stop, status

```bash
archon-search install          # one-time: register service, start, wait for /health
archon-search start            # subsequent starts via the OS supervisor
archon-search stop
archon-search status           # queries the OS supervisor (launchctl / systemctl) — does NOT call GET /status
```

`install --dry-run` prints the plan without touching the filesystem or the service manager.

`archon-search stop` blocks until the OS supervisor reports the service actually stopped, so that once it returns a subsequent `archon-search status` reads `stopped` and `GET /health` is unreachable (S04). `launchctl unload` / `systemctl --user stop` return before the process has fully exited and released its listening socket, so `stop()` polls `status()` (up to ~10 s) after issuing the stop command. On the normal path the CLI prints `archon-search stopped`. If the service is still up at the deadline, `stop()` returns non-zero and logs a WARNING (`archon-search did not report stopped within 10s…`); because the short-lived `stop` CLI process configures no file logging (that is the daemon's job), this WARNING surfaces on stderr, not in `~/.archon-search/logs/archon-search.log`. The CLI, instead of the clean success line, then prints `Warning: archon-search did not confirm stopped within the timeout; it may still be running. Check archon-search status.` to stderr and still exits 0. `uninstall` (`unregister`) deliberately does not wait: it removes the plist/unit and makes no `/health`-down guarantee.

Note: `archon-search status` queries the local OS supervisor (`cli/status.py::status` calls `_get_service().status()` — `launchctl list com.archon.search` on macOS, `systemctl is-active` on Linux) and prints `running (PID N, uptime Ns)` or `stopped`. When the server answers `GET /status` it also prints the collection list, job queue summary, HyDE/RAG key warnings and the collection-description block, but not per-collection ingest progress. To see per-collection progress use `curl -H "Authorization: Bearer $KEY" http://127.0.0.1:8765/status`.

### Search returns nothing

In order:

1. `curl http://127.0.0.1:8765/health` — confirms the process is up. If this fails, check `~/.archon-search/logs/archon-search.log` (macOS) or `journalctl --user -u archon-search` (Linux).
2. `curl http://127.0.0.1:8765/ready` — confirms the storage layer is connected and the service can accept queries. HTTP 503 with `{"ready": false, "checks": {"storage": "fail", "models": ..., "sync": ...}}` means the LanceDB store is not reachable; restart the service or check `~/.archon-search/logs/archon-search.log`. A 503 with `"storage": "ok"` and `"models": "pending"` is not a fault — the startup model warm-up (run on every start) is still loading models or the background model validation is still running; wait and retry. A 503 with `"storage": "ok"`, `"models": "ok"`, and `"sync": "pending"` is also not a fault — the server's own startup collection sync is still running; check the log for `"startup sync"` lines to confirm it is progressing before assuming a hang. This step requires no API key.
3. `curl -H "Authorization: Bearer $KEY" http://127.0.0.1:8765/status` — inspect the per-collection block. A collection with `status: "not_yet_indexed"` or `processed_files < total_files` is still ingesting; consult `eta_seconds`. (The `archon-search status` CLI does not show ingest progress.)
4. `archon-search collection list` — confirm the expected collections actually exist in the caller's namespace. Routing only considers namespace-visible collections (`routes_status.py` filters by `request.state.namespace`).
5. `GET /indexing-state` — machine-readable form of the same data; useful when `error_count > 0`.
6. If indexes look stale, re-run `archon-search sync` or `archon-search collection reindex <name>`.

### Service will not start

- **macOS**: `launchctl load ~/Library/LaunchAgents/com.archon.search.plist` and inspect `~/.archon-search/logs/archon-search.log`. `LaunchdSearchService.start` raises `RuntimeError` containing `launchctl`'s stderr — read it.
- **Linux**: `systemctl --user status archon-search` then `journalctl --user -u archon-search -e`. `SystemdSearchService.start` surfaces `systemctl`'s stderr in its `RuntimeError`.
- **Port already in use**: `lsof -i :8765` (or the configured port). Stop the conflicting process; `install` warns but proceeds if `/health` is already answering.

### Telemetry inconsistency

- If `GET /telemetry/stats` shows `skipped_lines > 0`, one or more lines in the day's JSONL failed schema validation. `TelemetryReader.read_entries` logs `"telemetry: skipping malformed line in <path>"` at WARNING — the offending **filename** is logged but the line **content** is not. Open the file under `~/.archon-search/search-logs/` to diagnose.
- If `GET /telemetry/stats` returns `{"enabled": false}` despite expecting it on, telemetry is disabled in config — `routes_telemetry.py` short-circuits before touching the log directory.
- The pruner runs every 24 hours from process start. To force a prune, restart the service. Today's file is intentionally exempt from deletion.

### FTS index inconsistency (phantom hits or missing results)

**Symptom**: after an ingest, search returns stale results for the updated document, or deleted document content still appears in search results.

**Cause**: `optimize_fts` (C6 incremental path) failed mid-ingest, or the process crashed between `ingest_chunks` and the `optimize_fts` call. The log will show `"optimize_fts failed for collection …; falling back to rebuild_fts_index"` if the fallback ran — if you see this, the FTS index should still be consistent. If the process crashed before either completed, the FTS index may lag the vector store.

**Recovery**:
```bash
archon-search collection reindex <collection-name>
```
This reads every file of the collection's folder again (re-parse, re-embed, FTS index refresh; with a pending model change it rebuilds from saved text instead). Follow the job with `GET /jobs/{job_id}`.

**Note on double-failure**: if both `optimize_fts` AND its `rebuild_fts_index` fallback fail (e.g., disk full, LanceDB corruption), the ingest data is persisted in the vector store but FTS is inconsistent. The ingest API will report `status: "ok"` for the persist step. Run `archon-search collection reindex` to repair.

### API key rotation

The key is auto-generated on first start at `~/.archon-search/.search.env` with mode `0600` (`key_manager.py`). Options for rotation:

- **Live rotation (D7 — no restart required)**: `archon-search key rotate` (or `POST /keys/rotate`) generates a new default key, writes it atomically to `.search.env`, and revokes the old key in `keys.json`. The old key is rejected on the next request (or grace-expires if `[auth].rotate_grace_seconds > 0`). Returns `409` when `ARCHON_SEARCH_API_KEY` env var is set — unset it first.

  **REST and MCP share one current default key**: the mounted MCP sub-app's `APIKeyMiddleware` and `rotate_key` tool are built with `api_key_state=app.state` (`create_mcp_http_app` in `server/mcp.py`, called from the `create_app` lifespan in `server/app.py`), so `/mcp` reads the same `app.state.api_key` as REST on every request. A rotation through either transport (`POST /keys/rotate`, `archon-search key rotate`, MCP `rotate_key`) retires that key and publishes the new one there only after `.search.env` and `keys.json` are both written, so the old default key stops working on both transports at once (or when its grace window ends) — no restart. Rotations are serialized by `KeyStore.rotation_lock`, shared by both transports within the one server process. Recovery from a failed or cancelled rotation: [OperatorGuide 70](../OperatorGuide/70_key_management_and_rotation.md#recovering-from-an-incomplete-rotation).
- **Overwrite the file**: edit `~/.archon-search/.search.env` (preserve `0600`) and restart the service.
- **Override at runtime**: set `ARCHON_SEARCH_API_KEY=<new-key>` in the environment; this takes precedence over the file and over managed keys.
- **Relocate the file**: set `ARCHON_SEARCH_KEY_FILE=<path>` and restart. The new path is read with the same `0600` expectation.

### Stale centroid — symptoms, causes, and recovery

**Symptom**: The log line `logger.warning("Collection %r centroid stale, recompute queued", ...)` appears in `~/.archon-search/logs/archon-search.log`. The `needs_recompute` flag is `True` on one or more collections in `_archon_collection_meta`. Routing scores for the affected collection may be unreliable until the recompute completes.

**Causes**:
- **Model switch**: the embedding model was changed and the stored `centroid_sum_json` was computed under a different model, making it incompatible with current vectors.
- **NaN / Inf in vectors**: a vector batch contained non-finite values (e.g. from a corrupt document or embedder bug). The incremental update is aborted and `needs_recompute` is set to prevent corrupting the sum.
- **Crash between writes**: the server crashed after writing new chunks to the chunk table but before updating `_archon_collection_meta`. On next start the incremental sum is out of sync with the actual chunk set.
- **Delete-only workload**: a series of deletions crossed the `mutations_since_recompute` threshold without any subsequent ingest to re-anchor the sum. The centroid remains valid mathematically but may be stale relative to the current corpus distribution.

**Recovery**:

```bash
# Trigger a full centroid recompute for the affected collection:
archon-search collection reindex <collection-name>

# Or via the MCP tool reindex_collection (argument: collection), then get_job.
```

Calling `recompute_collection_meta` with `force=True` from the pipeline (internal API) also clears the flag. The reindex job runs asynchronously and reports no progress; follow it with `GET /jobs/{job_id}`.

**Monitoring**:

```bash
grep 'centroid stale, recompute queued' ~/.archon-search/logs/archon-search.log
```

On Linux, use `journalctl --user -u archon-search | grep 'centroid stale'`.

**Note on delete-only workloads**: collections that undergo many deletions without subsequent ingest will accumulate `mutations_since_recompute` until the configured threshold is exceeded. When the threshold fires, the pipeline sets `needs_recompute = True` and queues a recompute automatically. If no ingest follows, the recompute must be triggered manually via `archon-search collection reindex <name>`.

### Startup description backfill (BE-35)

`[description].backfill_on_startup = true` (default `false`) fills collections that have no description in a background task once the server is up; it never delays `/ready` and never enters it. The task waits for the startup sync (a suppressed one ends it at once) and for the provider probe, then describes one collection at a time. It is skipped, with one INFO in the log, in two cases: the startup sync is `suppressed` (the previous run died mid-ingest, so the index may be stale: run `archon-search sync`, then restart) and the description provider is not reachable (the probe logs one WARNING naming the provider and the reason: a missing API key, a missing `claude` program, or no answer from the Ollama or llama.cpp host; a llama.cpp host that does not answer is the one per-server `llama_cpp: the server at <host:port> is not reachable (...); requests to it fail until it answers, and where its context window could not be read, 4096 tokens are assumed` WARNING, which the context-window lookup of every `llama_cpp` feature and the startup `llama_cpp_ok` probe share with this probe, so one outage of one server (one `host:port` label) is one line whichever of them finds it first; it is logged by the logger `archon_search.llm_client.llama_cpp_client`; a probe that breaks unexpectedly is no network verdict and is logged through the generic unreachable-provider WARNING instead). A collection with no documents, a manual description, a description, or a failed last attempt (`description_status = failed`) is not touched by the backfill; use `archon-search collection describe <name>`. Stopping the server cancels a running backfill and its generation; no half-written description is stored. The provider probe does not depend on this setting or on the sync: it runs on every start with `[description].enabled = true` (a suppressed sync, or `backfill_on_startup = false`, only change whether the backfill runs), so an unreachable provider is always one WARNING and `description.reachable = false` in `/status`. The probe sends no prompt and no document text (key present, `GET /api/tags`, `GET /props`, or the `claude` program), so a suppressed sync still means no generation call.

### Startup description findings (BE-36)

`archon_search/server/description_startup.py` logs what an operator needs to know about collection descriptions. `create_app` calls `log_description_startup(config.description, section_present=config.description_section_present)` once (`description_section_present` is `True` when the config file has a `[description]` table, even one holding only `enabled = false`); the lifespan spawns `warn_hybrid_without_descriptions` as a tracked background task (`app.state._description_hybrid_task`) before `yield`, because it reads every collection row. Nothing raises (a failing check logs one WARNING naming the check and the error type, and the other checks still run) and nothing blocks the boot or enters `/ready`. While `[description]` is disabled nothing is logged except the off-notice and the hybrid WARNING.

| Finding | Level | Condition |
| --- | --- | --- |
| Provider not reachable (API key missing, or provider package missing) | WARNING, once per process | enabled; the same `warn_once` key as the startup probe's Ollama and cloud findings, so it is never logged twice (a down llama-server has its own per-server key `llama_cpp_unreachable:<host:port>`, shared with the context-window lookup and the `llama_cpp_ok` probe; the label is the lower-cased host and the port of the configured URL, `localhost`, `127.0.0.1` and `[::1]` being three labels and two paths behind one gateway being one; the label is `the configured host` for a value with an `@` after its authority (a deliberate fail-safe, also for a legal `@` in the path) or one that does not parse; a missing reason reads `no reason given`; the `<reason>` of its line is the failing path's own bounded text, not always an exception type: `cannot connect to the llama-server`, `no answer within <n>s`, `HTTP <status>: <server text>` (cut to 200 characters, the prompt masked, nothing else masked) from the context-window lookup; the exception type (`ConnectError`) or `HTTP <status>` from the validation probe; `no answer: ConnectError` or `answered HTTP <status>`, host-free, from the description probe, whose `ollama` reason names the server (`no answer from <host:port>: ConnectError`); no reason carries a parenthesis of its own, since the line wraps it in one); the install command is in this log line only, never in the probe's `reason` (which `/status` shows) |
| `think` ignored | WARNING | enabled, `think` is `true` or `false`, provider is not `ollama` or `llama_cpp` |
| `include_restricted_chunks` ignored | WARNING | enabled, switch on, provider is `anthropic`, `openai` or `claude_cli` |
| Restricted chunks may be sampled | WARNING naming provider and host, plus a second WARNING when the host is not loopback | enabled, switch on, provider is `ollama` or `llama_cpp` |
| Excerpts leave the machine (a retry sends them again) | INFO | enabled with `anthropic`, `openai`, `claude_cli`, or `ollama`/`llama_cpp` on a host that is not loopback |
| Off-notice | INFO | `ANTHROPIC_API_KEY` set and no `[description]` section in the file (`enabled = false` written silences it) |
| Hybrid routing without descriptions | WARNING naming the centroid fallback | `routing_strategy = "hybrid"` and at least one collection has no description (independent of `[description].enabled`, because a manual description counts) |

A missing description provider package (`anthropic`, `openai` or `ollama`; C12) is a WARNING, not a refusal like HyDE and RAG Fusion: the server starts, every generation fails visibly (status `failed`, one WARNING per process), the startup probe reports the provider not reachable and the backfill is skipped. The package check is `server/provider_dependency.py`, shared with the graph guard. "Local" means a loopback host, decided by `is_loopback_host` (the shared `parse_server_address` and `ipaddress`; a value with an `@` outside its authority, such as `http://localhost:80/x@evil.test`, is not loopback; a scheme-less `host:port` is read, a trailing dot is dropped, an IPv4-mapped IPv6 address counts by its IPv4 form through `ipaddress.is_loopback` on Python 3.13 and later; `0.0.0.0`, `host.docker.internal` and an unparsable value are not loopback).

## Maintenance runbook (D5)

`MaintenanceLoop` runs four configurable policies each pass: FTS optimize, orphan chunk cleanup, and expired-chunk pruning (**E2a**, `prune_expired_chunks`) are per-non-excluded-collection; failed-ingest retry is pass-level (runs once per maintenance pass, not per-collection). Disabled by default (`interval_hours = 0`).

### Enabling scheduled maintenance

Add to `~/.archon-search/archon-search.toml`:

```toml
[maintenance]
interval_hours = 24        # run once per day
fts_optimize = true        # optimize FTS indexes
orphan_cleanup = true      # remove chunks whose source file is gone; URL, inline and imported chunks are exempt
                           # (rules: OperatorGuide/50_maintenance_and_jobs.md#orphan-cleanup-rules)
failed_ingest_retry = true # re-enqueue failed ingest jobs
retry_max_attempts = 3
retry_max_age_hours = 72
prune_expired_chunks = true # delete chunks past their expires_at (E2a)
```

Restart the server for the change to take effect.

### Triggering an immediate pass

```bash
# Via CLI (posts POST /maintenance/trigger):
archon-search maintenance run

# Wait for the pass to complete (polls GET /status):
archon-search maintenance run --wait

# Via HTTP directly:
curl -s -X POST http://localhost:8765/maintenance/trigger \
  -H "Authorization: Bearer <your-api-key>"
```

The trigger returns `202` immediately; the pass runs asynchronously in the background.

### Reading maintenance health state

```bash
# Offline-capable (reads .maintenance-state.json directly):
archon-search maintenance status

# JSON output for scripting:
archon-search maintenance status --json

# Via GET /status (includes maintenance block when loop is running):
curl -s http://localhost:8765/status \
  -H "Authorization: Bearer <your-api-key>" | python3 -m json.tool | grep -A 20 '"maintenance"'
```

The `maintenance.collection_health` block in `GET /status` is namespace-scoped to the caller's API key.

### Interpreting the health state

| Field | Meaning |
|---|---|
| `enabled` | `true` when `interval_hours > 0` |
| `last_run_at` | ISO-8601 timestamp of last completed pass; `null` if no pass has run |
| `next_run_at` | ISO-8601 timestamp of next scheduled pass; `null` when disabled |
| `collection_health[n].fts_optimized_at` | Last time FTS was optimized for this collection; `null` if never or index absent |
| `collection_health[n].orphans_removed_last_run` | Number of orphaned source paths removed in the last pass |
| `collection_health[n].last_retry_at` | Last time a failed-ingest retry was enqueued for this collection |
| `collection_health[n].last_error` | Most recent per-collection policy failure, as fixed text naming the policy (e.g. `fts_optimize failed; see the server log for details` — `*_FAILED_DETAIL` in `jobs/maintenance_loop.py`), never the exception text — or `maintenance retry could not be started; see the server log for details` when a failed-ingest retry job could neither be started nor marked `FAILED`; `null` when last pass was clean |
| `collection_health[n].meta_chunk_count` | Chunk count from the O(1) metadata row (written at ingest time) |
| `collection_health[n].mutations_since_recompute` | Mutations since last centroid recompute (from metadata row) |
| `collection_health[n].centroid_recompute_threshold` | Current configured threshold for triggering a centroid recompute |
| `collection_health[n].expired_chunks_removed_last_run` | Number of expired (TTL) chunks pruned for this collection in the last pass |
| `collection_health[n].communities_invalidated` | `true` when the last graph GC removed nodes/edges for this collection, invalidating cached communities |
| `expired_chunk_count` | Live count of chunks with `expires_at < now_utc` in the caller-visible collection tables (not namespace-scoped within shared tables — all tenants in a shared-table collection contribute; see store.py `count_expired_chunks` docstring for the caveat); always an integer (never null); 0 when no expired chunks exist. Resets as chunks are pruned or new TTL-expiry occurs. |
| `last_expired_pruned_at` | ISO-8601 UTC timestamp of the last successful expired-chunk prune pass; `null` until the first prune pass runs. |

### Troubleshooting

**`last_run_at` is always null**: either no pass has been triggered (`interval_hours = 0` and no `POST /maintenance/trigger` called), or `app.state.maintenance_loop` is not set (inspect with `GET /status`).

**`last_error` is non-null for a collection**: a per-collection exception was logged at ERROR level with its traceback; `last_error` names only the failing policy. Check `~/.archon-search/logs/archon-search.log` around the `last_run_at` timestamp for the full traceback.

**Orphan cleanup takes > 60 s**: a WARNING is logged with the elapsed time. Increase `interval_hours` or reduce collection size. The pass still completes — the warning is advisory.

**Failed ingest job not retried**: look the job up (`GET /jobs/{job_id}`, and `GET /jobs` for its path) and the maintenance log lines naming it. Only a `FAILED` path ingest submitted through `POST /ingest` is retried, and only while it is the newest job for its namespace, collection, path and `glob_pattern` (a newer job of the path without a pattern supersedes a patterned one too). Causes, in the order the pass checks them:

- **No `source_path`** — an inline (`documents`) or `POST /collections/` ingest, or a pre-D5 job: never retried (DEBUG `skipping pre-D5 FAILED job`).
- **Excluded collection** — the collection matches `[maintenance].exclude`: left `FAILED`, neither retried nor expired.
- **Superseded** — the path has a newer `PENDING`/`RUNNING`/`DONE`/`FAILED` job (the newest one is the one retried), or a newer job a client cancelled with `DELETE /jobs/{id}` (a user cancel ends the path's retries; a `CANCELLED` written by a server shutdown does not): left `FAILED` (DEBUG `superseded by job`).
- **No stored request (`ingest_options`)** — saved by an older server, so its scopes are unknown: expired `FAILED_EXPIRED` (WARNING `original request is unknown`).
- **Name refused (ownership)** — it failed with `collection name is not available to this namespace` (another namespace's collection, or a configured folder's unstored name): expired, as a retry could claim the name later (WARNING `was refused the collection name`).
- **Cancelled by a client** — it failed after a `DELETE /jobs/{id}`: expired (WARNING `was cancelled by a client`).
- **`process_restart`** — it was running when the server died: expired, as a retry could re-enter the workload that killed the process (WARNING `was running when the previous process died`).
- **Aged out / exhausted** — the original request is older than `retry_max_age_hours`, or the retries of the current submission (any status — a shutdown-interrupted one counts) reached `retry_max_attempts`: expired (WARNING `has aged out` / `has reached max retry attempts`).

To retry anyway, re-submit the path with `POST /ingest` (with its original `glob_pattern`, `chunk_scopes`, `chunk_ttl_seconds` and `X-Ingested-By`): a new submission starts a new chain with the full attempt budget.

**FTS index not found (`fts_optimized_at` stays null after a pass)**: the collection has no FTS index (never searched with FTS or no documents ingested). A WARNING is logged at the DEBUG level and the policy skips silently. Ingest at least one document and run a search to create the FTS index, then re-trigger.

### TTL pruning runbook (E2a)

`MaintenanceLoop` runs an expired-chunk pruning policy as a fourth per-collection pass when `prune_expired_chunks = true` (default). Chunks with `expires_at < now_utc` are deleted and a WARNING is logged with the pruned doc_ids.

**Note on cross-tenant scope**: `prune_expired_chunks` operates on the entire collection table — it is NOT scoped to a single namespace. In multi-namespace deployments where multiple tenants share a collection, pruning triggered by tenant A's maintenance pass also removes expired chunks belonging to other tenants in the same collection.

**Prerequisites**: each collection must have been migrated to E2a schema before TTL chunks can be stored. Un-migrated collections are silently skipped by the prune policy (no error, no deletion). To migrate:

```bash
# Via REST:
curl -s -X POST http://localhost:8765/collections/<name>/migrate \
  -H "Authorization: Bearer <your-api-key>" \
  -H "Content-Type: application/json" \
  -d '{"backup_confirmed": false}'

# Verify migration applied:
curl -s http://localhost:8765/collections/<name>/migrations/pending \
  -H "Authorization: Bearer <your-api-key>"
# Should return {"pending": []} after migration
```

**Key behaviours**:
- `PATCH /collections/{name}` `default_ttl_seconds` is **forward-only**: changing the collection default does NOT retroactively update existing chunks. Only newly ingested chunks pick up the new default.
- `chunk_scopes=[]` (explicit empty list) at ingest time is normalized to `null` — no storage difference from passing `null`.
- A reindex, sync or watcher read keeps a file's scopes and expiry date; only a file the server has never read (no scopes), and a pruned file that was edited since (old scopes, new default expiry), gets the collection `default_ttl_seconds`.
- Pruned chunks disappear permanently. Before deleting, pruning records each document's scopes, expiry date and file time in `_archon_file_memory`, so a reindex, sync or watcher read does not add a removed file back. The file must be edited (or touched) or ingested by a user to return.
- Pruning holds the collection's write lock for each batch. When a collection stays busy past the lock timeout, the `expired_chunk_pruning` policy fails at that batch (`last_error`; earlier batches stay pruned), and the next pass goes on.

**Monitoring expired chunks**:

```bash
# How many expired chunks currently exist in the namespace?
curl -s http://localhost:8765/status \
  -H "Authorization: Bearer <your-api-key>" | python3 -m json.tool | grep -A 5 '"maintenance"'
# Look for expired_chunk_count (live point-in-time count) and last_expired_pruned_at

# Preview the files that are overdue or expire within the next 24 hours:
curl -s "http://localhost:8765/collections/<name>/expiring?within_hours=24" \
  -H "Authorization: Bearer <your-api-key>" | python3 -m json.tool
```

**Disabling TTL pruning** (leave other policies enabled):
```toml
[maintenance]
interval_hours = 24
prune_expired_chunks = false
```

## See also

- `Architecture/100_system_architecture_overview.md` — component layout and request flow.
- `Architecture/140_error_handling_strategy.md` — failure-mode taxonomy, including telemetry write failures and indexing errors surfaced via `error_count`.
- `Architecture/510_release_and_environment_strategy.md` — versioning, release cuts, environment promotion (or its deliberate absence).
