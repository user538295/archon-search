**Purpose**: Document where `archon-search` keeps state on disk, the LanceDB schemas it writes, and how ingest mutates that state.
**Audience**: Maintainers and operators of an `archon-search` install.
**Status**: Draft
**Last reviewed**: 2026-12-21
**Next review**: 2027-03-21

# Data Architecture and Persistence

archon-search is a single-user local service. All persistent state lives under a single root directory (`~/.archon-search/` by default; relocatable to any path via `ARCHON_SEARCH_DATA_DIR`, which the published Docker image sets to `/data`). There is no database server, no remote storage, and no built-in backup; the user owns the data.

See also: [100_system_architecture_overview.md](100_system_architecture_overview.md), [120_services_and_integration_architecture.md](120_services_and_integration_architecture.md), [160_operational_readiness_monitoring_and_reliability.md](160_operational_readiness_monitoring_and_reliability.md).

## Principles

1. **One directory, owned by the user.** All state lives under a single root — `~/.archon-search/` by default, or `$ARCHON_SEARCH_DATA_DIR` if set (the Docker image sets this to `/data`). Nothing escapes the root unless the user explicitly points an override env var (`ARCHON_SEARCH_KEY_FILE`, `ARCHON_SEARCH_CONFIG`) elsewhere.
2. **LanceDB is the source of truth.** Vector + FTS data and per-collection metadata live in LanceDB tables; everything else (TOML, JSON, JSONL) is derived or operational.
3. **Stable, content-addressed identifiers.** `doc_id` is `sha256(resolved_source_path)`; `chunk_id` is `<doc_id>-<6-digit-index>`. This is enforced by regex in `archon_search/store.py`.
4. **Telemetry is opt-in, locally retained, never exported.** No raw query text is ever persisted (structural guarantee — see `telemetry/entry.py`).
5. **No backup, no replication.** The user is responsible for backing up `~/.archon-search/`. Loss of the directory loses the index.

## On-disk layout under `~/.archon-search/`

In the table below, paths are relative to the data-directory root — `~/.archon-search/` by default, or `$ARCHON_SEARCH_DATA_DIR` if set (the Docker image sets this to `/data`).

| Path | Owner | Contents | Notes |
|------|-------|----------|-------|
| `archon-search.toml` | user (or `config_cmd` CLI) | runtime config | optional; missing file → all defaults (`config.py::load_config`). Default location from `config.get_default_config_path()`; `ARCHON_SEARCH_CONFIG` overrides it. |
| `.search.env` | `key_manager.py` | `ARCHON_SEARCH_API_KEY=<hex>` | mode `0600`; auto-generated on first start if missing. Resolved lazily via `get_key_file()`. |
| `.secrets.env` | wizard (`install/service_ops._create_secrets_env`) | provider env vars the operator adds (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`) | mode `0600`, created empty and only if absent when HyDE or RAG Fusion is enabled (any provider), or when the graph enrichment or `[description]` provider the wizard wrote is `anthropic` or `openai` (`WizardFeatures.api_key_features`). Loaded by the macOS launchd wrapper (`run-server.sh`) and the systemd unit's `EnvironmentFile=-`. Resolved lazily via `platform.service.get_secrets_env_file()`. |
| `run-server.sh` | `platform/macos.py` (`LaunchdSearchService.register()`) | launchd wrapper: sources `.secrets.env` when present, then execs the server | macOS only; mode `0755`; regenerated on every service install |
| `keys.json` | `key_manager.py` (`KeyStore`) | Durable multi-key store: JSON array of `KeyRecord` objects (`id`, `token_hash`, `namespace`, `label`, `created_at`, `expires_at`, `status`, `admin`). Written with mode `0o600` via `atomic_write_bytes`. Created on first managed-key operation (D7). `KeyStore` parses it once per `(mtime_ns, size, inode)` and returns copies; `create_key` / `rotate` return the frozen dataclasses `CreatedKey` / `RotationOutcome`, not dicts. |
| `exports/<namespace>/` | `jobs/export_archive.py` (`exports_dir`) | `<collection>-<timestamp>.tar.gz` archives written by export jobs: `manifest.json` (the exporting `namespace`; manifest version 2 adds `description_source` next to `description`) and `documents.jsonl` | one directory per namespace, created `0700`; the caller cannot choose it (`output_path` was removed). An export streams into a `.export-<uuid>.jsonl.tmp` (a UUID of its own, not the job id) file in that directory that `ExportArchiveWriter` opens truncating, so every run, a resumed one included, starts from an empty file and the archive holds each document once (a `QUEUED` export cancelled after a restart leaves its temp file on disk: no task runs to clean it up). Import reads only the caller's own `exports/<namespace>/` and `<[backup].output_dir>/<namespace>/`; a pre-2026-10-25 flat `exports/*.tar.gz` is importable only by the default namespace |
| `backups/<namespace>/` | `jobs/backup_loop.py` | scheduled per-collection backup archives (`[backup].output_dir` defaults to `<data-dir>/backups`) | same archive format as exports |
| `search/` | `store.py` (LanceDB) | vector + FTS + collection meta tables | `db_path` config key, honoured only while `ARCHON_SEARCH_DATA_DIR` is unset (set, `load_config` forces `<data-dir>/search`); created on `SearchStore.connect()` |
| `search/sync_manifest.json` | `sync.py` | `{collection name: folder path}` of the folders the sync manages (it drops a managed collection gone from the config) | `<db_path>/sync_manifest.json`; atomic-rename writes |
| `search/folder_names.json` | `sync.py` | `{resolved folder path: collection name}`: the name each configured folder keeps while it stays in the config, seeded from the sync manifest | `<db_path>/folder_names.json`; written at startup, by the installer's bootstrap sync, on a collection add over REST or MCP (and its rollback) and on a delete; a lost or bad file is re-derived, never an error |
| `search-logs/` | `telemetry/writer.py` | `YYYY-MM-DD.jsonl` per UTC day | only if `[telemetry].enabled = true`; `[telemetry].log_dir`, honoured only while `ARCHON_SEARCH_DATA_DIR` is unset (set, `load_config` forces `<data-dir>/search-logs`) |
| `logs/archon-search.log` | server | server logs | `[logging].log_file`, honoured only while `ARCHON_SEARCH_DATA_DIR` is unset (set, `load_config` forces `<data-dir>/logs/archon-search.log`, except an explicit empty `log_file`, which stays empty) |
| `archon-search-jobs.json` | `jobs/store.py` | job state for long-running ingest/reindex | `get_jobs_file()` in `jobs/model.py` |
| `archon-search-sync-suppressed.json` | `sync_suppression.py` | sticky sentinel for the startup-sync crash-loop guard: one `suppressed_at` ISO timestamp | `get_sync_suppressed_file()`, resolved fresh from `get_data_dir()` on every call, no per-path env override; written when the lifespan suppresses the startup sync, deleted by a clean `POST /sync` (`routes_sync._clear_degraded_sync_state`); presence persists suppression across a process restart |
| `.indexing_state.json` | `progress.py` (`IndexingStateStore`) | per-collection indexing progress/status | atomic-rename writes; RMW serialized by an internal `RLock` (see "Indexing state") |
| `.maintenance-state.json` | `jobs/maintenance_loop.py` (`MaintenanceLoop`) | last/next run timestamps, per-collection health, expiry and graph-GC timestamps | atomic-rename write after each pass; absent/corrupt → fresh empty state (no error); see "Maintenance state" |
| `models/` | written by `install/licenses.py`, read by `language_detector.py`; also the embedder/reranker model cache written by `model_store.py` and read by `embedder.py`, `reranker.py`, `install/prewarm.py`, and `model_validation.py`'s startup probes | fasttext language detector (`lid.176.ftz`); embedding + cross-encoder PyTorch weights (`model.safetensors`, `config.json`, `tokenizer.json`) | fasttext file only if `multilingual=True`, resolved lazily via `paths.get_fasttext_models_dir()`. The weights are stored in the Hugging Face hub layout (`models--<org>--<name>/snapshots/<revision>/`) at the revision pinned in `model_specs.py`; `model_store.ensure_model` downloads them on a miss and honours `HF_HUB_OFFLINE`, and nothing overrides the `models/` location. Old `models--Qdrant--*` / `models--Xenova--*` ONNX directories from the previous runtime are no longer used and can be deleted |
| `models/graph/<model>-<revision>/` | `model_store.ensure_pinned_snapshot` (a pinned-revision download restricted to the 7 files of `GRAPH_NER_MODEL_FILES`), then loaded with `local_files_only=True` by `prose_extraction_backend.py` | pinned GLiNER prose-extraction checkpoint cache; `<model>` is `GRAPH_NER_MODEL_NAME` with its repo-id `/` replaced by `--`, `<revision>` is `GRAPH_NER_MODEL_REVISION` | resolved lazily via `paths.get_graph_models_dir()` — the only accessor, and both constants live in `paths.py` too, so a revision bump moves the directory. Populated by the wizard's graph pre-warm (`install/prewarm.py` `_prewarm_graph_model`, non-fatal) when the graph extra is installed, otherwise on the first `ProseExtractionBackend.load()`; not guaranteed to exist before either. `model_validation.py` never touches this path — `graph_ner_status()` probes engine importability only. A missing or unloadable artifact degrades prose extraction to code-symbol-only instead of failing an ingest |
| `models/token-counter/` | `model_store.ensure_pinned_snapshot` (a pinned-revision download restricted to `TOKEN_COUNTER_MODEL_FILES`, i.e. `tokenizer.json`), loaded by `llm_client/token_counter.py` | pinned gpt2 tokenizer (`TOKEN_COUNTER_MODEL_NAME` at `TOKEN_COUNTER_MODEL_REVISION`) that sizes `ollama` prompts; hub layout inside, so no revision segment in the directory name | resolved lazily via `paths.get_token_counter_models_dir()`; fetched by the wizard pre-warm (non-fatal) and by the Docker image build (`scripts/prefetch-token-counter.py`), otherwise on first use |
| `history/sessions/` | `cli/ingest.py` | default `--sessions-dir` for the `ingest` subcommand | resolved lazily via `get_data_dir()` |

**Modes.** The data directory and every subdirectory the server creates (jobs, sync, telemetry, logs, archives, LanceDB directories, key files, installer and macOS service paths) are created `0700` and the files `0600` through `_durable_io.ensure_private_dir` / `PRIVATE_DIR_MODE` / `PRIVATE_FILE_MODE`; `atomic_write_json` writes `0600`. An existing directory is tightened only inside the data dir, so a shared `/srv` or `/var/log` is never chmodded. The model cache is filled by `huggingface_hub` under the process umask, so `model_store._ensure_snapshot` makes `<data-dir>/models` `0700` before a download and, in a `finally`, calls `_durable_io.restrict_tree_to_owner` (directories `0700`, regular files `0600`; symlinks skipped, entries owned by another uid left alone). A cache hit runs the same tightening when the cache directory gives group or others any access (a `0755` tree an earlier version left), so an upgraded volume is fixed the first time a model loads; a failure there is logged and never raised (it cannot fail a hit or replace a download error), and a symlinked cache root is left alone. **Table versions.** Each ingest batch and each meta-table write commits a LanceDB table version; `[maintenance].version_retention_hours` (default 24) lets a maintenance pass delete superseded ones (`SearchStore.prune_versions`, `GraphStore.prune_versions`), and the same window applies to `optimize_fts`. All LanceDB connections go through `lance_session.new_lance_session()` (64 MiB metadata cache, 512 MiB index cache).

Override paths:
- `ARCHON_SEARCH_DATA_DIR` (C9) — relocates the entire layout above, `archon-search.toml` included unless `ARCHON_SEARCH_CONFIG` is set. The Docker image sets `ARCHON_SEARCH_DATA_DIR=/data`. Read lazily on every call by `paths.get_data_dir()`, `key_manager.get_key_file()`, `jobs.get_jobs_file()`, `paths.get_models_dir()`, `paths.get_fasttext_models_dir()`, `paths.get_graph_models_dir()`, `platform.service.get_secrets_env_file()`, `config.get_default_config_path()` (when `ARCHON_SEARCH_CONFIG` is unset), `cli/ingest.py`, and `config.load_config()`, which — when the variable is set — overwrites `db_path`, `log_file` (unless empty) and `[telemetry].log_dir` with `<data-dir>/search`, `<data-dir>/logs/archon-search.log` and `<data-dir>/search-logs` after the TOML is applied, so the TOML values of those three keys are ignored without a warning (measured; `config.py` override block after the env handling). `ARCHON_SEARCH_DATA_DIR` set is the case for the Docker image and for the launchd/systemd service `archon-search install` registers.
- `ARCHON_SEARCH_KEY_FILE` overrides `.search.env` location (takes precedence over `ARCHON_SEARCH_DATA_DIR` for the key file).
- `ARCHON_SEARCH_API_KEY` (env var) overrides reading any key file entirely.
- `ARCHON_SEARCH_CONFIG` overrides `archon-search.toml` location.
- `FASTEMBED_CACHE_PATH` is no longer read: the embedder and reranker weights always live in `<data-dir>/models` (`paths.get_models_dir()`). The Docker image's `/data/models` directory, on the mounted volume, therefore holds them.

## Durability contract

Every durable JSON/bytes write of runtime state routes through a single helper module, `archon_search/_durable_io.py`, rather than calling `os.replace`/`write_text`/`write_bytes` directly. The helper exposes four functions:

- `atomic_write_json(path, data)` — write to `path.tmp`, `flush()`, `os.fsync(file_fd)`, `os.replace(tmp, path)`, then `os.fsync(parent_dir_fd)`.
- `atomic_write_bytes(path, data, mode=0o600)` — same sequence, but the temp file is created with `os.open(..., O_WRONLY | O_CREAT | O_EXCL, mode)`, so the file permission is set at creation (no chmod-after window) and a pre-existing temp file is signalled as `FileExistsError` rather than silently overwritten.
- `fsync_dir(path)` — fsync one directory entry. The primitive both writers above use for their parent-directory sync.
- `fsync_tree(root)` — fsync every file under `root`, then every directory deepest-first, then `root`. For publishing a whole extracted directory with one same-filesystem rename: the rename is atomic, but only durable once its contents are. Nested directories matter — syncing only `root` can survive a crash as a valid-looking top-level file beside empty subdirectories (2026-08-19-030).

The crucial property is that the helper fsyncs **both the file and the parent directory**: the parent-directory fsync is what makes the `os.replace` rename itself durable. fsync is never retried — on `EIO` the kernel may already have marked the page clean (POSIX "fsyncgate"), so a retry is unsafe. The helper is **not internally synchronized**; callers must serialize writes to the same path. Both writers remove their temp file on **any** exception raised before `os.replace` completes — not only `OSError`, so a serialization `TypeError` or a `KeyboardInterrupt` cannot leave a half-written (for `.search.env`, secret-bearing) temp file behind — and then re-raise; the cleanup suppresses its own `OSError`, so the original exception is the one that propagates. `atomic_write_json` opens its temp file before that cleanup scope, so a failed open never unlinks a file the call did not create, and `atomic_write_bytes` leaves alone a pre-existing temp file that made its `O_EXCL` open fail — such a leftover (from a crash mid-write) makes every later `atomic_write_bytes` to that path fail with `FileExistsError` until it is removed.

**`DurabilityUnconfirmedError`** (an `OSError` subclass that keeps the cause's `errno`) is what both writers raise when the parent-directory fsync fails **after** `os.replace` succeeded: the new file is published and readable, only the rename's crash durability is unconfirmed. Any other `OSError` from a writer means nothing was published. A caller that cares about the difference catches `DurabilityUnconfirmedError` first; every other caller handles it like any `OSError` (see the matrix below).

The production call sites of the helper (the graph model's tree-publishing site went away with the wizard's model provisioning — the GLiNER checkpoint is now written by `huggingface_hub`, outside this codebase; `_durable_io.fsync_tree` consequently has no production caller today, only `tests/test_durable_io.py`):

| Site | Helper | File written |
|------|--------|--------------|
| `progress.IndexingStateStore.write` | `atomic_write_json` | indexing-state JSON |
| `sync.SearchCollectionSync._write_manifest` | `atomic_write_json` | sync manifest |
| `sync.manifest_remove_entry` | `atomic_write_json` | sync manifest |
| `sync._write_folder_names` | `atomic_write_json` | `folder_names.json` |
| `jobs/store.py::JobStore._write_atomic` | `atomic_write_json` | `archon-search-jobs.json` |
| `sync_suppression.write_sync_suppressed_sentinel` | `atomic_write_json` | `archon-search-sync-suppressed.json` |
| `key_manager._generate_and_write` | `atomic_write_bytes` | `.search.env` (mode `0600`) — bootstrap and `persist_key` |
| `key_manager._write_key_file` | `atomic_write_bytes` (in `asyncio.to_thread`) | `.search.env` (mode `0600`) — key rotation |
| `key_manager.KeyStore._write` | `atomic_write_bytes` | `keys.json` (mode `0600`) |
| `telemetry/hasher.load_or_create_salt` | `atomic_write_bytes` | `.telemetry-salt` (mode `0600`) |
| `maintenance_loop.MaintenanceLoop._save_state` | `atomic_write_json` | `.maintenance-state.json` |
| `backup_loop.BackupLoop._save_state` | `atomic_write_json` | `.backup-state.json` |
| `install/installer.py::RealInstaller` — `configure_device`, `persist_fresh_config` | `atomic_write_bytes` | `archon-search.toml` (mode `0600`) |
| `install/installer.py::RealInstaller.write_server_key` | `atomic_write_bytes` | `.search.env` (mode `0600`) |
| `install/config_writer.py` — `_write_profile_config`, `_revert_graph_enabled_flag`, `_revert_multilingual_flag`; `install/extras.py` — `_revert_query_expansion_flags`, `_revert_graph_enrichment_flags`, `_revert_description_flags` | `atomic_write_bytes` | `archon-search.toml` (mode `0600`) |
| `install/config_writer.py::_record_wizard_values` | `atomic_write_bytes` | `archon-search.toml.wizard.json` (mode `0600`) |
| `install/licenses.py::_download_fasttext_model` | `atomic_write_bytes` | `lid.176.ftz` (mode `0644`) |
| `eval/live_report.py` — `write_live_report_json`, `write_live_report_markdown` | `atomic_write_bytes` | live-eval report (mode `0644`) |

A CI lint gate, `tests/test_no_raw_durable_writes.py`, scans `archon_search/**/*.py` (excluding the helper itself) for raw write patterns and fails the build on new ones; a handful of out-of-scope one-shot writes carry a `# durable-write-exempt` allow-list comment (deliberately not a `# noqa:` code, which ruff would reject as invalid) — the two TOML config writers (`config.py`, `cli/config_cmd.py`), the OS service-unit files (`platform/macos.py` ×2, `platform/linux.py`), the install lock's `O_EXCL` open (`install/lock.py`) and the telemetry writer's own append handle (`telemetry/writer.py`). The gate matches the marker string only; it does not validate the justification, so a stale one survives a green run — read the justification when reviewing a waiver.

### Telemetry durability (rotate-only fsync)

Telemetry does **not** use `_durable_io`. `TelemetryWriter` (`telemetry/writer.py`) holds a persistent per-date file descriptor and appends each line **without per-line fsync**. It fsyncs only at boundaries: on a UTC-date rollover it does `fsync(old_fd) + close(old_fd)` before opening the new day's file, and `drain_and_stop()` does a final `fsync + close` on shutdown. This keeps the hot path cheap while still flushing on rotation and clean shutdown; the trade-off is that an unclean crash can lose up to one kernel writeback window of telemetry lines (see Known limits).

### Error-propagation matrix

Per-call-site `OSError` handling is deliberate, not uniform:

| Site | On `OSError` |
|------|--------------|
| `sync._write_manifest` + progress writes invoked through sync | **Swallowed** by `sync.py::_safe_state_update` (`except Exception`); partial state is recoverable on the next sync pass. |
| `sync.manifest_remove_entry` | **Swallowed** by its own local `except OSError`, logged as a WARNING. An absent, unreadable or non-object manifest is left as it is (no write). |
| `sync._write_folder_names` | **Swallowed**: logged as a WARNING; names are then derived again from the sync manifest and the config. |
| `key_manager._generate_and_write` | **Propagates** — fatal at startup; the operator must intervene. Concurrent-bootstrap `FileExistsError` is recovered (the other writer won the race). |
| `key_manager._write_key_file` (rotation) | `DurabilityUnconfirmedError` is logged as a WARNING and treated as written. Any other `OSError` (directory creation included) is logged with its traceback and raised as `KeyFileWriteError` (`ROTATE_WRITE_FAILED_DETAIL`); `keys.json` is not touched. |
| `key_manager.KeyStore._write` | `DurabilityUnconfirmedError` is logged as a WARNING and the mutation succeeds. Any other `OSError` propagates: inside a rotation it becomes `RotationIncompleteError` (`ROTATE_KEYS_JSON_FAILED_DETAIL`); from `POST /keys` / `DELETE /keys/{key_id}` the JSON `500` `key creation failed; see the server log for details` / `key revocation failed; see the server log for details` (`CREATE_KEY_FAILED_DETAIL`, `REVOKE_KEY_FAILED_DETAIL`), from MCP `create_key` / `revoke_key` `internal_error` with the same text; from the startup write of the TOML records it fails the lifespan, so the server does not start. |
| `telemetry/hasher.load_or_create_salt` | **Swallowed**: logged as an ERROR and doc-id hashing is disabled for the session. |
| Route-driven `jobs/store` persist failures — any exception from the durable write (`routes_jobs.py` `POST /ingest`, and `JobsService.resume` and `JobsService.cancel` for `POST /jobs/{id}/resume` and `DELETE /jobs/{id}`; `routes_collections.py` add_collection + reindex_collection + migrate_collection + reindex_metadata; `routes_graph.py` rebuild_communities; `routes_sync.py` trigger_sync) | **Propagates** to the route's job-creation `except Exception` (for reindex, reindex-metadata and rebuild-communities the one in `services/collection_job.create_collection_job`, under the collection lock, which it then releases), which logs it and raises `ServiceError(JOB_STORE_WRITE_FAILED)`, which the route renders as `JSONResponse({"detail": "internal error"}, status_code=500)` (`REST_INTERNAL_ERROR_DETAIL` in `services/service_error.py`; the other routes return that response from their own `except`); the `transition` of a resume or a cancel is caught by `except Exception` in `JobsService`, logged there with its traceback, and raised as `ServiceError(JOB_STORE_WRITE_FAILED)` with the fixed text `internal error`, which the routes answer with the same `500` and the MCP tools with `{"error": "internal error", "code": "internal_error"}`. `create_job` (the funnel for every `create*`) removes the job from memory before re-raising — because `atomic_write_json` can raise after `os.replace` (parent-directory fsync), it first rewrites the file from memory (best-effort), so the job stays on disk only if that corrective rewrite fails too, until the next successful write of any job (durability across a crash is not guaranteed: after a failed directory fsync, a later fsync that succeeds does not prove the earlier rename reached the disk (`_durable_io.py`: do not retry fsync), so a crash can still leave either version); `update` (and `update_progress`) keeps the update in memory and re-raises, so the next successful write of any job persists it — a restart before that write loads the last-saved status (a `RUNNING` one, or a `CANCELLING` one cancelled while it was running, as `FAILED` `process_restart`; a `CANCELLING` one cancelled while still `PENDING`, as `CANCELLED`); `transition` instead restores the old status in memory (and with it the old `updated_at`, so the corrective rewrite's age eviction can drop a terminal job whose old `updated_at` is more than 7 days old), makes the same corrective rewrite, and re-raises, so a failed cancel leaves the job at its old status and a failed resume leaves the job `FAILED`. Migrate (rewrite), reindex-metadata, rebuild-communities and `POST /sync` create their job `RUNNING` in one write, so a failed persist (any exception, logged) leaves no job in memory and the route answers the same `500` without spawning a task (`POST /sync` also releases `app.state.sync_lock`; if spawning its task fails, it marks the saved job `FAILED` via `persist_job_status` first). The background ingest task (`services/ingest_job.run_ingest_job`) logs and marks the job `FAILED`, logging (with traceback) and suppressing any secondary exception from that terminal write (`persist_job_status`: `OSError`, a JSON-serialization `TypeError`/`ValueError`, or defensively a `KeyError` for a job no longer in the store); a failed persist of their `transition({PENDING}, RUNNING)` claim (the job stays `PENDING`, which nothing would ever run) is handled the same way: the job is marked `FAILED` and no ingest runs; the reindex job of `ReindexService` does the same and clears `reindex_job_id` while it still names the job, writing `CANCELLED` instead of `FAILED` when a `DELETE /jobs/{id}` landed meanwhile; it guards every job status write and pointer clear the same way. |
| Telemetry `_append` | **Swallowed** by `_run`'s `except (OSError, ValueError)`; the entry is dropped (best-effort). |

`DurabilityUnconfirmedError` is an `OSError`, so every site above other than the two `key_manager` rotation/`KeyStore` writers treats a post-rename directory-fsync failure as a failed write, although the file was published. The mapping of route-driven job-store persist failures (any exception, not only `OSError`) to `500` is recorded in [140_error_handling_strategy.md](140_error_handling_strategy.md#jobstore-persist-failures-and-post-sync).

### Known limits

- **tmpfs caveat.** The crash-injection integration tests verify the write *sequence* on a disk-backed filesystem and **skip on tmpfs**; CI must pass a disk-backed `--basetemp` (GitHub Actions' default `/tmp` is tmpfs). The tests do not simulate power loss — `os._exit()` leaves the kernel page cache intact.
- **Telemetry crash window.** Telemetry can lose up to one kernel writeback window of lines on an unclean crash (Linux default ~5s via `dirty_writeback_centisecs`, longer under load), because per-line fsync is deliberately rejected.
- **macOS `F_FULLFSYNC` is not used.** `os.fsync()` on Darwin flushes the kernel buffer cache but not the device's internal write cache, so the "survives power loss" property is conditional on the device having power-loss protection.
- **Windows is not exercised.** `platform/windows.py` is a stub; the helper's behavior there is best-effort and untested.

The full rationale, alternatives, and consequences are in [ADR-06: Durable State Writes via fsync](../ADRs/06_durable_state_writes_via_fsync.md).

## LanceDB layout

LanceDB lives in `~/.archon-search/search/` (configurable via `[database].db_path` while `ARCHON_SEARCH_DATA_DIR` is unset; set, it is `<data-dir>/search`). Besides the per-collection graph tables below, it contains:

- **One chunk table per collection.** Table name = collection name (validated against `^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$` in `store.py::_COLLECTION_RE`).
- **One shared metadata table** named `_archon_collection_meta` (constant `_META_TABLE`). The `_archon_` prefix is reserved; user collections cannot start with it (filtered out of `list_collections`).
- **One shared file-memory table** named `_archon_file_memory` (`file_memory_store.py`, owned by `SearchStore`), created by its first row. One row per `(collection, doc_id)`, collection casefolded: `collection`, `doc_id`, `scopes` (`list<utf8>`), `expires_at` (`utf8`), `updated_at` (`utf8`, the file time of the last read). It holds what no chunk can: the values of a file that expired-chunk pruning removed, or whose write failed after its old chunks were deleted. A row is dropped when a user ingests the file, when the document is deleted and when the collection is dropped; a row of a file that has chunks again has no effect, because the chunks' values win. Exports do not carry it. Version cleanup (`prune_versions`) covers it.

### Chunk-table schema (`SearchStore._schema`)

| Field | Type | Notes |
|-------|------|-------|
| `doc_id` | `utf8` | sha256 hex of resolved source path |
| `chunk_id` | `utf8` | `<doc_id>-<NNNNNN>` |
| `text` | `utf8` | chunk text (FTS-indexed) |
| `vector` | `list<float32>[embedding_dim]` | dense embedding |
| `source_path` | `utf8` | absolute resolved path at ingest time |
| `indexed_at` | `utf8` | ISO 8601 |
| `file_type` | `utf8` | e.g. `md`, `py`, … |
| `language` | `utf8` | **C2 three-state contract**: `""` = never processed (pre-C2 / legacy chunk); `"unknown"` = processed by `LanguageDetector` but confidence below threshold; `"<code>"` = ISO 639-1 or ISO 639-3 code (e.g. `"fr"`, `"de"`). The `language=<code>` search filter returns only chunks matching that exact state; `language=unknown` returns `"unknown"`-tagged chunks only; no filter returns all three states. Only populated when `config.multilingual=True` at ingest time. |
| `metadata` | `utf8` | JSON-encoded `dict[str,str]`; size-bounded (see `validate_metadata`). **C3a**: text-format files carry `_heading` (nearest preceding heading text, capped at 512 chars) and `_section_path` (e.g. `"Installation > macOS > Homebrew"`, capped at 512 chars, left-truncated) after ingest. Non-text or heading-free chunks carry empty strings for both keys. **C3b**: PDF and image files (docling-parsed sources) carry `_page_start` (1-indexed page number as `str`; always present) and, when a chunk spans a page boundary, `_page_end` (last page as `str`; absent when equal to `_page_start`). The internal page-break marker `<!-- archon-search:pagebreak:v1 -->` is an implementation detail that is excised before chunking and never reaches `ChunkRecord.text`, API responses, or the FTS index. **C3c**: source-code files (`.py`, `.ts`, `.js`, `.go`, `.rs`, `.java`, `.sh`) carry five symbol-level fields populated by `CodeEnricher` at ingest time: `_symbol_type` (one of `"function"`, `"method"`, `"class"`, `"module"`), `_containing_function` (innermost function/method name, `""` if none), `_containing_class` (innermost class name, `""` if none), `_module_path` (dotted module path derived from the file path and optional `collection_root`; falls back to `file_path.stem` when `collection_root` is `None`), and `_symbol_subtype` (e.g. `"python-function"`, `"typescript-class"`). When tree-sitter is not installed or the grammar is missing, only `_module_path` is populated; when `collection_root` is `None`, `_module_path` equals `file_path.stem`. Code files do NOT receive `_heading` / `_section_path` keys. **Not-disk-ingested markers** (`NOT_DISK_INGESTED_CHUNK_MARKERS`, `constants.py`): `_inline` = `"true"` on chunks written by inline ingest (`POST /ingest` with `documents`, S293; stamped in `pipeline.py`) and `_imported` = `"true"` on chunks written by `import` (`_decode_chunk`, `server/routes_export.py`) — chunks not ingested from a file on this host (an imported chunk's `source_path` may still name a file here after a same-host restore), so `MaintenanceLoop` orphan cleanup never deletes them ([Orphan cleanup rules](../OperatorGuide/50_maintenance_and_jobs.md#orphan-cleanup-rules)). Disk re-ingest replaces imported rows with unmarked ones only when the path resolves to the archived `doc_id` (typically a same-host restore) and the ingest writes chunks; otherwise they stay beside the new rows, still marked. Export carries the markers as stored. No column or schema-version change: an absent key means disk-backed, so rows imported before the `_imported` marker existed are still swept. |
| `custom_score` | `float32` | nullable |
| `ingested_by` | `utf8` | call-site identity: one of `cli` / `http` / `watcher` / `reindex` / `mcp` (defined by `_types.IngestedBy`; legacy `archon-search-cli` is normalized at boundaries) |
| `updated_at` | `utf8` | ISO 8601 |
| `acl` | `list<utf8>` (nullable) | `None`=open, `[]`=deny-all, `[ns…]`=allowed namespaces |
| `expires_at` | `utf8` (nullable) | ISO 8601 UTC fixed-width timestamp (`YYYY-MM-DDTHH:MM:SS.ffffffZ`); `null` = never expires. Computed at ingest time from `chunk_ttl_seconds` (request-level) → `default_ttl_seconds` (collection meta) → `null`, for a user's ingest; a re-read keeps the file's value (see [Reindex semantics](#reindex-semantics)). **E2a** — added by `migrate_expires_at_and_scopes` (in-place migration at `introduced_at=1`; run `POST /collections/{name}/migrate` to apply). |
| `scopes` | `list<utf8>` (nullable) | List of scope tags (e.g. `["user:alice"]`); `null` = unscoped (matches any `scope_filter`). Assigned at ingest time from `chunk_scopes` in the ingest request, for a user's ingest; a re-read keeps the file's value (see [Reindex semantics](#reindex-semantics)). `chunk_scopes=[]` is normalized to `null`. **E2a** — added by `migrate_expires_at_and_scopes`. |

Metadata bounds enforced by `store.py::validate_metadata`: max 50 fields (`META_MAX_FIELDS`, the `_inline` / `_imported` marker keys included) — key ≤ 256 chars, value ≤ 4096 chars. An import therefore refuses an archived document whose metadata holds 50 fields other than `_imported` with `` malformed doc at line N: metadata has no room for the `_imported` marker (at most 50 fields) ``; one holding 50 fields including `_imported` imports, the marker overwriting it.

The per-field partition map (**system** / **filterable** / **ranking** / **audit**) for `ChunkRecord` lives in `archon_search/_types.py` as docstrings on the dataclass — see the source for the authoritative breakdown. The categories drive how A2 (filters) and future ranking/audit work each field; this doc does not duplicate the assignment.

### Collection-metadata schema (`SearchStore._meta_schema`)

| Field | Type | Notes |
|-------|------|-------|
| `name` | `utf8` | collection name |
| `description` | `utf8` | The collection's description text, at most `MAX_DESCRIPTION_CHARS` (600) characters; `""` = none. Either generated by the configured model (`description_generator.py`, written through `description_writer.py`) or set manually (`PUT /collections/{name}/description`, MCP `set_collection_description`, CLI `collection set-description`, an import); `description_source` records which. |
| `centroid_json` | `utf8` | JSON-encoded list of floats — the routing centroid; `""` if unset |
| `doc_count` | `int64` | |
| `chunk_count` | `int64` | |
| `active_embedding_model` | `utf8` | embedding model currently used for this collection's index; `""` when not yet set (defaults to global `config.embedding_model` at query time) |
| `pending_embedding_model` | `utf8` (nullable) | model requested via `PATCH /collections/{name}` that requires a reindex before becoming active; `null` when no model change is pending |
| `needs_reindex` | `bool` | `true` when `pending_embedding_model` differs from `active_embedding_model` and a reindex has not yet completed; cleared to `false` by a landed model switch, in the same row write that makes the new model active |
| `reindex_job_id` | `utf8` (nullable) | job ID of the collection's active reindex (`POST /collections/{name}/reindex` writes it under the collection lock — `create_collection_job` — and its `409` guard reads it); the reindex job clears it (a landed model switch in its promoting row write), while it still names that job, on every exit before the job's terminal status, so it is `null` when no reindex is active — except after a crash, a failed clear or a switch that could not be undone (quarantine: the pointer is kept for the next start's `settle`), which leave a stale id that the guard ignores and the next reindex overwrites |
| `community_rebuild_job_id` | `utf8` (nullable) | job ID of the collection's active community rebuild, written under the collection lock by `POST /graph/{collection}/rebuild-communities` (its `409` guard reads it) and cleared by `_community_rebuild_task` before the job's terminal status, so `null` otherwise — a crash or a failed clear leaves a stale id, which the next rebuild overwrites; added by `_migrate_community_rebuild_job_id` |
| `metadata_reindex_job_id` | `utf8` (nullable) | job ID of the collection's active non-dry-run metadata reindex, written under the collection lock by `POST /collections/{name}/reindex-metadata` (its `409` guard reads it) and cleared by the task of `ReindexService` before the job's terminal status, so `null` otherwise — a crash or a failed clear leaves a stale id, which the next non-dry-run request overwrites; added by `_migrate_metadata_reindex_job_id` |
| `last_indexed` | `utf8` | ISO 8601 or `""` |
| `last_described` | `utf8` | ISO 8601 or `""` |
| `described_at_doc_count` | `int64` | `-1` sentinel = unset |
| `namespace` | `utf8` | added by `migrate_namespace`; defaults to `default` |
| `centroid_sum_json` | `utf8` | JSON-encoded `list[float]` — element-wise sum of all chunk vectors. Combined with `chunk_count`, satisfies `centroid = centroid_sum / chunk_count`. Added by B5 incremental-centroid maintenance; `""` when unset or not yet migrated. |
| `mutations_since_recompute` | `int64` | Counter incremented on every ingest batch and every delete operation; reset to `0` after a full `recompute_collection_meta` (unless a batch landed during its scan, when the row keeps its counter and incrementally maintained totals). Used to detect high-churn collections that need a periodic drift-reset recompute. `-1` sentinel = pre-B5 row (treated as 0 at read time). |
| `needs_recompute` | `bool` | Set `True` when incremental maintenance cannot proceed (model mismatch detected, NaN/Inf in a vector batch, or centroid sum absent from a pre-B5 store). The pipeline calls `recompute_collection_meta` automatically when this flag is `True` before the next search or routing query against the collection. Cleared to `False` on successful full recompute (not when a batch landed during its scan). A description write never sets it: a description stored without a vector (the embed failed) is repaired only when a recompute runs for another reason. |
| `schema_version` | `int64` | **D3** — tracks which structural migrations (to the shared chunk-table schema or the collection-metadata schema) have been applied to this collection. Added by `_run_startup_migrations()` idempotently; defaults to `0` for all rows (including pre-D3 collections read before the migration runs). Compared against `STORE_SCHEMA_VERSION` by `pending_migrations()` to determine which migrations need to be applied. Updated to `STORE_SCHEMA_VERSION` by `apply_in_place_migrations()` on success; left unchanged if a rewrite migration is cancelled or fails mid-way. |
| `default_ttl_seconds` | `int64` (nullable) | Collection-level TTL default in seconds; `null` = no default. When set, newly ingested chunks without per-request `chunk_ttl_seconds` inherit `expires_at = ingest_time + default_ttl_seconds`, for a user's ingest; a re-read keeps the file's value (see [Reindex semantics](#reindex-semantics)). Forward-only — PATCH does NOT retroactively update existing chunks. **E2a** — added by `migrate_default_ttl_seconds` (in-place migration at `introduced_at=1`, also run by `_run_startup_migrations()` so every metadata write finds the column). |
| `description_source` | `utf8` (nullable) | Where the description came from: `generated` or `manual`; `null`/`""` = none. A row that holds a description but stores no source reads `generated` (legacy rows and the `NULL` the migration leaves). Added by `_migrate_description_columns` at every server start. |
| `description_status` | `utf8` (nullable) | Stored outcome of the last description attempt: `ok` or `failed`; `null`/`""` = no description and no failed attempt. A row with a description and no stored status reads `ok`; a failed attempt on a collection without a description stores `failed` and leaves the source empty. `pending` is a memory-only overlay applied at the API edge: the store never writes or reports it, and refuses to write it. The same holds for a `failed` the store could not take (any failed generation whose status could not be stored: the collection lock stayed busy past `INGEST_LOCK_TIMEOUT_S` for the record of the failure, after a busy save of a generated text or after a provider failure; a store error while recording; or a run that broke before it could record, for example a row unreadable at the slot): the lifecycle remembers the failure in memory, keyed by the store's per-collection `description_version` of the row the run started from (an in-process counter that every landed guarded `write_description` and every `delete_collection_meta` that removes a row bumps; a delete that finds no row (an absent row, another namespace's), a table drop alone and a vector-only change do not, because none of them changes the description state: the meta row survives a table drop), and readers see `failed` over the unchanged row (description kept) while that version is current; a later change of the collection's description state, a deletion of the meta row followed by a new collection of that name, or the next unstored failure replacing it ends the memory. The stored column keeps its old value, and a restart reads it as it was. Added by `_migrate_description_columns`. |

The three B5 columns are additive and populated lazily: rows written by an older binary that lacks B5 will have `None` for all three fields, which the store treats identically to the `needs_recompute = True` state and triggers a full recompute on next access. See also `BREAKING.md` for mixed-version deployment caveats.

### Per-collection graph tables (E1a / E1b / E2b / E2c / E2g)

**Table-naming scheme (E2b):** all graph tables follow the pattern `_archon_graph_{ns}__{col}_nodes|edges|communities|mentions` (double `__` separator between namespace and collection). Pre-namespacing tables (`_archon_graph_{col}_*`) are orphans after an upgrade — a startup WARNING lists them; delete manually, or delete the collection of that name.

**Removal (roadmap S14/S15).** A collection's graph tables (every namespace's, the pre-namespacing ones included, matched by exact name) are removed with the collection: by a delete (before the chunk table; a failure fails the delete), a sync drop and a `force_overwrite` import (a failure is logged). Tables left under a name without a chunk table are removed when a folder is added under it and before its chunk table is first created (`SearchStore.drop_orphan_graph`), so a new collection starts with no graph data. The removal goes through the search store's connection, so it works with the graph off.

When `[graph].enabled = true`, `GraphStore` creates two auxiliary tables per collection on first ingest:

- **`_archon_graph_{ns}__{col}_nodes`** — one row per unique entity. Key columns: `id` (stable SHA-256-derived entity ID), `entity_type` (e.g. `"concept"`, `"person"`, `"code_symbol"`), `entity_name` (bare display name — for `code_symbol` nodes, this is the unqualified symbol name only, never path-qualified), `chunk_count` (mention count), `name_embedding` (nullable `float64` list — set during synonym enrichment), `pagerank_score` (nullable `float64` — persisted by `GraphStore.write_pagerank_scores` after background `PageRankBuilder` pass; null until first recompute), `source_path` (nullable `utf8` — the source file a `code_symbol` node was extracted from; lets `compute_impact` disambiguate same-named symbols by a caller-supplied `file_path`; the `ensure_graph_tables` S68 migration only *adds* this nullable column to pre-S68 tables — it does not populate existing rows, so it stays `NULL` on legacy rows until the file is re-ingested; `compute_impact` falls back to highest-pagerank resolution when every candidate's `source_path` is still `NULL`). Written by `GraphStore.write_graph` during ingest.
- **`_archon_graph_{ns}__{col}_edges`** — one row per relationship. Key columns: `id` (stable SHA-256-derived edge ID), `source_node_id`, `target_node_id`, `relationship_type` (string from `RelationshipType` enum — values: `"uses"`, `"implements"`, `"depends_on"`, `"related_to"`, `"synonym_of"`, `"calls"`, `"imports"`, `"defines"`, `"inherits"` — the three the prose engine makes primary are `"uses"`, `"implements"` and `"depends_on"`: directed, non-normalised edges written straight from the GLiNER checkpoint's own relation output at ingest, with no LLM provider and no network involved), `extraction_method` (nullable string — `"manual"` for alias-file synonyms, `"embedding"` for ANN-detected synonyms, `"extracted"` for AST-proven def/ref edges, `"inferred"` for cross-file best-guess matches; **every prose-graph edge leaves it `None`** — an earlier revision of this line claimed `"ner"`, a value no code has ever written, exactly the vocabulary-by-example risk flagged in `Completed/e2g-k1-contract-confirmation.md`. That covers both prose shapes: the undirected, `sorted()`-normalised `"related_to"` co-occurrence edge, of which the prose path is the only producer, and the directed typed edges the engine asserts. So the two prose shapes are told apart by `relationship_type`, not by `extraction_method`; and a typed edge is told apart from a def/ref edge of the *same* `relationship_type` by `extraction_method is None` (def/ref writes `"extracted"`/`"inferred"`). One consequence worth knowing: the engine's relation vocabulary also includes `"calls"`/`"imports"`/`"defines"`/`"inherits"`, and `_edge_is_defref` classifies **any** edge of those four types as def/ref tier regardless of `extraction_method`, so a prose-asserted edge of one of them is GC-exempt — `_MENTION_DERIVED_RELATIONSHIP_TYPES`, the set the unsupported-edge sweep works over, is exactly `{related_to, uses, implements, depends_on}`), `source_doc_id` (last writer wins — edge IDs carry no `doc_id`, so two documents asserting the same pair share one row; used by `delete_graph_by_doc`, **not** by orphan GC, which works from the mentions table). Written by `GraphStore.write_graph` during ingest. Tag-collision precedence: `"extracted"` always wins over `"inferred"` and is never downgraded (Q11, E2g).

**E1b** adds a third auxiliary table per collection, populated only by the explicit CLI command `archon-search graph build-communities <collection>` (via `CommunityBuilder`). It is **never** auto-populated during ingest:

**`_archon_graph_{ns}__{col}_communities`** (`GraphStore.ensure_communities_table()`):

| Column | Type | Description |
|--------|------|-------------|
| `community_id` | string | Stable community identifier |
| `entity_ids` | list[string] | Member entity IDs (from `_archon_graph_{col}_nodes`) |
| `representative_chunk_ids` | list[string] | MMR-selected chunk IDs for retrieval |
| `summary_text` | string? | Optional LLM abstractive summary; null when no `extraction_model` is configured |
| `built_at` | string (ISO 8601 UTC) | UTC timestamp of last `build-communities` run; stored as `pa.utf8()` following the same convention as other timestamp columns |

The table becomes stale whenever new entities are ingested after the last `build-communities` run. `GET /status` exposes `graph.last_built_at` per collection to signal staleness. `graph_mode="local"` falls back to hybrid search when the table is absent or empty; `graph_mode="global"` raises `GraphCommunitiesNotBuiltError` → `422`.

**E2b** adds a fourth auxiliary table per collection — the entity–chunk mentions incidence table (see `graph_store.py`):

- **`_archon_graph_{col}_mentions`** — one row per entity–chunk pair (`entity_id`, `chunk_id`, `doc_id`). Written by `GraphStore.write_mentions` during ingest when `[graph].enabled = true`. Provides the raw data for IDF computation in E2c.

**E2c — TF-IDF salience scoring for graph inspection**: `GET /graph/{collection}` and `GET /graph/cross-collection` accept a `?salience=frequency|tfidf` query parameter. In tfidf mode, `graph_inspector.py` computes a TF-IDF score for each node using:

```
TF(entity, collection) = chunk_count / total_chunks_in_collection
IDF(entity)            = log((num_namespace_collections + 1) / df(entity))
salience_tfidf         = TF × max(IDF, 0)
```

where `chunk_count` comes from the mentions table, `total_chunks_in_collection` from `CollectionMeta.chunk_count`, and `df(entity)` is the count of namespace collections containing the entity (computed in one batch pass via `GraphStore.get_entity_presence_across_collections`). IDF is namespace-scoped; cross-namespace IDF computation is not supported. In frequency mode (the default), salience is `chunk_count / total_chunks_in_collection` clamped to `[0.0, 1.0]` (unchanged from E2b). In tfidf mode, salience is non-negative (TF × max(IDF, 0)); the upper bound is unbounded (TF-IDF can exceed 1.0), while the lower bound is 0.0 (IDF is clamped non-negative; under valid inputs df ≤ N so IDF ≥ 0, making the floor a defensive guard only). Single-collection namespaces produce identical node ordering under both modes because every entity receives the same IDF factor `log(2)`, which cancels in ranking.

**TF zero-guard**: when `total_chunks_in_collection = 0`, TF is 0 and thus salience is 0 for all nodes in that collection.

**TF clamping**: in frequency mode, TF is additionally clamped to `[0.0, 1.0]` to handle mentions-table / collection-meta drift. In tfidf mode, TF is unclamped — the IDF factor already provides the intended unbounded upper range; a TF > 1.0 from stale meta produces inflated salience, which is accepted as a degraded-accuracy condition rather than a correctness error.

**df fallback**: if an entity is not found in the presence map (possible when a collection's node table is unreadable or was written before E2b), `df` falls back to 1, giving the entity the maximum IDF boost. A WARNING is logged when the fallback fires.

### Timestamp format

`indexed_at` and `updated_at` are stored as fixed-width UTC strings: **`YYYY-MM-DDTHH:MM:SS.ffffffZ`** (26 characters, always 6 fractional digits, always `Z` suffix). The canonical producer is `archon_search._types.normalize_iso_utc`.

**Mixed-storage transition window**: rows indexed before A2 may carry variable-precision ISO 8601 timestamps (e.g. `2025-01-02T10:00:00Z` without microseconds). Because date-range filter comparisons use lexicographic SQL ordering against the `indexed_at` column, mixed-precision rows may sort incorrectly and produce wrong date-range filter results. Run `archon-search collection reindex-metadata <name> --normalize-timestamps` (offline-friendly, online-safe) to rewrite all rows to the fixed-width format and restore correct ordering.

### Full-text index

FTS is built per chunk table on the `text` column via `store.py::rebuild_fts_index` using `lancedb.index.FTS`. The hybrid search path (`hybrid_search_with_trace`) issues a vector search and an FTS search in parallel, fuses results with Reciprocal Rank Fusion (`_RRF_K=60`), and gracefully falls back to vector-only if no FTS index exists.

**C6 — Incremental FTS maintenance**: as of C6, normal ingest and delete operations no longer trigger a full `rebuild_fts_index()`. Instead:

- `store.optimize_fts(collection)` wraps `table.optimize()` to incorporate newly added and deleted rows into the existing FTS index incrementally (O(delta), not O(collection-size)).
- `store.delete_document(skip_fts_optimize=False)` calls `optimize_fts` after the LanceDB delete; pass `skip_fts_optimize=True` from ingest paths that will call `optimize_fts` separately at batch end.
- A caller's document delete (`DocumentsService.delete` → `SearchPipeline.delete_document` under the owner's namespace) removes the chunks and subtracts the counts under the collection lock, then runs `optimize_fts` outside it, cleans the document's graph rows and, when chunks were removed, calls `finalize_after_removal`. A document hidden from a non-admin caller is refused under the lock before anything is removed. If FTS maintenance fails after the removal, the caller gets an error and graph clean-up and finalize are skipped; a repeat answers "Document not found" and retries the graph clean-up.
- `pipeline.ingest_file` and `pipeline.ingest_directory` call `optimize_fts` at batch end (not per-file) under Plan A (`store.supports_incremental_fts_delete = True`). They fall back to `rebuild_fts_index` per the Plan B branch if that flag is `False`, and also fall back on `optimize_fts` exception.
- `store.reindex_metadata` does **not** call any FTS method — it only writes `file_type`, `updated_at`, `ingested_by`, and `indexed_at`; the `text` column (the sole FTS-indexed column) is never modified.
- `rebuild_fts_index` remains available for operator-initiated full FTS repair (not called from ingest paths automatically).

**Known limitations (C6)**:
- BM25 scores after N incremental `optimize()` calls may differ numerically from a fresh rebuild. Equivalence is defined as result-set membership, not score equality.
- If `optimize_fts` fails mid-ingest, the fallback is a full `rebuild_fts_index()` — see `pipeline.py`.
- Lance commits optimistically: overlapping `optimize()` / `create_index()` calls on one table raise a commit conflict. `SearchStore` serializes them per collection with an index lock (`index_maintenance`: `optimize_fts`, `rebuild_fts_index`, version pruning). Chunk writes do not take it; an `optimize_fts` overtaken by a delete or update rebuilds the index instead. A caller that also needs the collection lock (maintenance passes) takes the index lock first, so writers never wait behind another caller's index work.

### Filter execution and over-fetch

A2 adds query-side filtering (`archon_search/filters.py`, `archon_search/store_filters.py`). Filter execution splits into two phases:

1. **SQL WHERE clause** (LanceDB-side, `store_filters.build_where`): handles `file_type`, `source_path_prefix`, `indexed_after`, `indexed_before`. **E2a**: also handles exact `scope_filter` values via `(scopes IS NULL OR list_has(scopes, '<value>'))` — the `scopes IS NULL` arm ensures unscoped chunks always pass through. These are expressed as SQL predicates pushed into the LanceDB query. For how values are quoted into those predicates and the CI guard that enforces it, see [`150_security_and_privacy_architecture.md` → "SQL boundary defense-in-depth (A5b)"](./150_security_and_privacy_architecture.md#sql-boundary-defense-in-depth-a5b).
2. **Python post-filter** (in-memory, `pipeline.py`): handles `source_path_glob` via `fnmatch.fnmatchcase`. **No path semantics**: `*` matches `/`, and `**` is identical to `*` — there is no shell-style directory-boundary awareness. **E2a**: also handles `scope_filter` with a trailing `*` (wildcard prefix match). Wildcard scope matching is Python-side on the top-k candidate set after LanceDB retrieval; unscoped chunks (`scopes is None`) always pass through the wildcard filter.

Because glob and ACL filtering happen after retrieval, the pipeline over-fetches candidates before post-processing: `hybrid_search_with_trace` takes the per-leg `candidate_depth` from its caller (`pipeline.py`) and returns every fused candidate.
- Default: `max(top_k_retrieve * 3, 20)` — standard RRF over-fetch, used by single-collection `search` / `explain` and by `search_many` without a glob. When a `search` or `search_many` request gives `top_k`, the depth is raised to at least `top_k` (`SearchPipeline._candidate_pool`); `explain` accepts a `top_k` but does not raise its pool for it (it keeps `max(top_k_retrieve * 3, 20)`).
- `search_many` with a glob: `max(candidate_depth * GLOB_OVERFETCH_FACTOR, 60)` where `GLOB_OVERFETCH_FACTOR = 5` (`store_filters.py`) — extra headroom to absorb glob × ACL attrition (the base `candidate_depth` here is already the `top_k`-raised depth). Single-collection `search` applies no glob multiplier.

**Known limitation (E2a):** the glob over-fetch does not account for wildcard `scope_filter`. When both `source_path_glob` and a wildcard `scope_filter` (trailing `*`) are active simultaneously, two independent Python-side post-filters apply — the 5x glob over-fetch factor may not compensate for the compounded attrition, and the caller may receive fewer than `top_k` results: raising the depth to `top_k` does not guarantee `top_k` results, because up to `top_k` return only when enough candidates survive the ACL, glob and wildcard-scope post-filters (and, on a multi-collection search, the per-leg trim). No additional over-fetch multiplier is applied for `scope_filter`.

### Migrations (idempotent, run at startup)

**D3: `STORE_SCHEMA_VERSION`** — a module-level integer constant in `store.py` (currently `1`). Every structural change to `_schema()` or `_meta_schema()` that requires existing rows to be migrated must increment this constant and register a `MigrationSpec` in `SearchStore._all_migrations()`. `GET /collections/{name}/migrations/pending` compares each collection's `schema_version` against this constant and returns the list of unapplied specs. `GET /status` reports `store_schema_version` (the constant) and `collections_schema_behind` (count of collections below it).

The five startup migrations below are formalised as `MigrationSpec` entries with `kind=in_place` and `introduced_at=0`. They run via `SearchStore._run_startup_migrations()` on every server startup (alongside infrastructure steps that are not `MigrationSpec` entries: `_migrate_schema_version()` adds the `schema_version` column, `_migrate_community_rebuild_job_id()` and `_migrate_metadata_reindex_job_id()` add the two job-id columns, and `_migrate_description_columns()` adds the nullable `description_source` and `description_status` columns; `migrate_default_ttl_seconds()` also runs there, see below). Adding a nullable column to `_archon_collection_meta` through such a startup step does not bump `STORE_SCHEMA_VERSION`. Every metadata writer names every column, and LanceDB's merge fails for a key the table lacks, so each opener of the store that writes metadata runs `_run_startup_migrations()` right after `connect()`: the server lifespan, the installer's collection bootstrap and the eval runner (`connect()` itself stays free of side effects).

- `migrate_namespace` — adds `namespace` column to `_archon_collection_meta` if absent.
- `migrate_description_embedding` — adds `description_embedding_json` column to `_archon_collection_meta` if absent (B4).
- `migrate_acl` — adds nullable `acl` column to each chunk table that lacks it.
- `migrate_centroid_sum` — adds `centroid_sum_json`, `mutations_since_recompute`, and `needs_recompute` columns to `_archon_collection_meta` if absent (B5).
- `migrate_per_collection_model` — adds `active_embedding_model`, `pending_embedding_model`, `needs_reindex`, and `reindex_job_id` columns to `_archon_collection_meta` if absent, backfilling `active_embedding_model` from the pre-C1 `embedding_model` column. Idempotent: a second run is a no-op. The old `embedding_model` column is dropped after backfill.

**E2a migrations (`introduced_at=1`)**: unlike the five startup migrations above, these are catalogued for `POST /collections/{name}/migrate`, which operators run for each collection after upgrading to E2a (`migrate_default_ttl_seconds` is additionally a startup step, so for that spec the route is a no-op):

- `migrate_expires_at_and_scopes` — adds `expires_at` (`utf8`, nullable) and `scopes` (`list<utf8>`, nullable) columns to every collection's chunk table. Idempotent: running it twice produces no error and no data change (column-existence guard). Until migrated, TTL/scope data is silently omitted from ingest rows.
- `migrate_default_ttl_seconds` — adds `default_ttl_seconds` (`int64`, nullable) column to `_archon_collection_meta`. Idempotent.

**D3 migration-kind taxonomy:**
- `in_place` — idempotent `add_columns()` call; completes in under a second; no data rewrite required. Applied synchronously by `POST /collections/{name}/migrate` (returns `200`) or automatically at startup.
- `rewrite` — batch read/transform/write of all chunks via `apply_rewrite_migration()`; runs as a `MigrationJob` — created RUNNING by `POST /collections/{name}/migrate` (RUNNING → DONE), or QUEUED → RUNNING → DONE when resumed via `POST /jobs/{id}/resume` (or the MCP `resume_job` tool or `jobs resume`) and claimed by the scheduler, in which case it starts over; a `QUEUED` migration can be cancelled and ends `CANCELLED`, a `RUNNING` or `CANCELLING` one cannot (`409` `job_not_cancellable`, because `_migration_task` never reads `CANCELLING`); requires `backup_confirmed: true` before dispatch; acquires the per-collection `asyncio.Lock` for its duration. Each batch uses delete-then-add (non-atomic): a crash between delete and re-add loses that batch's rows. The `backup_confirmed` flag is the primary mitigation.
- `export_rebuild` — classified and surfaced in the pending list; execution deferred to D5 (operators must re-ingest manually). `POST /collections/{name}/migrate` returns `422` for this kind.

## Entity relationships

```mermaid
erDiagram
    COLLECTION ||--o{ DOCUMENT : contains
    DOCUMENT ||--|{ CHUNK : "chunked into"
    COLLECTION ||--|| COLLECTION_META : "described by"
    COLLECTION_META {
        string name PK
        string description
        string centroid_json
        int doc_count
        int chunk_count
        string active_embedding_model
        string pending_embedding_model
        bool needs_reindex
        string reindex_job_id
        string community_rebuild_job_id
        string metadata_reindex_job_id
        string namespace
        int schema_version
    }
    COLLECTION {
        string name PK
    }
    DOCUMENT {
        string doc_id PK "sha256(resolved source_path)"
        string source_path
        string indexed_at
    }
    CHUNK {
        string chunk_id PK "doc_id-NNNNNN"
        string doc_id FK
        string text "FTS-indexed"
        list vector "fixed-size float32"
        string metadata "JSON dict[str,str]"
        list acl "nullable; null=open"
    }
```

Notes:
- A `COLLECTION` is materialized as one LanceDB chunk table; `DOCUMENT` is not a separate table — it is a logical grouping of chunks sharing a `doc_id`.
- `COLLECTION_META` rows live in the shared `_archon_collection_meta` table, one row per `(name, namespace)`. Reassigning a collection to a different namespace is refused (`update_collection_meta` raises `ValueError`).
- The `centroid` is persisted as a JSON-encoded list of floats in `centroid_json`; the `MultiCollectionRouter` reads these to rank collections per query.

## Ingest data flow

```mermaid
flowchart LR
    A[Source file on disk] --> B[parser.py: read raw text/HTML/PDF/office/image]
    B --> B2[pipeline.py::_extract_front_matter<br/>text extensions only: .md, .txt, .rst, .html]
    B2 --> B3{extension?}
    B3 -- code .py/.ts/.js etc --> B6[code_enricher.py::prepare<br/>C3c: tree-sitter parse → ScopeTable]
    B3 -- PDF/image docling --> B4[enricher.py::preprocess<br/>C3b: excise page-break markers<br/>build post-removal page table]
    B3 -- other text types --> B5[enricher.py::prepare<br/>C3a: build heading offset table]
    B4 --> C[chunker.py: split into chunks of chunk_size<br/>assigns start_offset/end_offset per record]
    B5 --> C
    B6 --> C
    C --> C2[enricher.enrich_chunk or code_enricher.enrich_chunk per record<br/>C3a: merge _heading/_section_path<br/>C3b: merge _page_start/_page_end for docling<br/>C3c: merge _symbol_type/_containing_function/etc for code]
    C2 --> D[embedder.py: PyTorch dense vectors]
    D --> E[ACL resolution<br/>acl.py: front-matter _acl > sidecar]
    E --> F[store.py: ingest_chunks<br/>append to LanceDB chunk table]
    F --> G[FTS index<br/>optimize_fts at batch end; rebuild_fts_index for first-time or fallback]
    F --> H[_do_update_meta_on_add<br/>doc_count, chunk_count, centroid<br/>per batch inside ingest_chunks]
```

**One write of a document at a time.** A write deletes the document's chunks and then adds the new ones, each under its own store call, so `SearchPipeline._locked_document` holds an in-process lock, keyed by the casefolded collection name and `doc_id`, from that delete to the last write. Overlapping ingests of one `source_path` therefore leave one copy. The order is always document lock, then collection lock, and the wait has no bound. It covers ingests only, not a document delete or an archive import.

Note: step `H` (`_do_update_meta_on_add`) runs inside `store.ingest_chunks()` on every batch — centroid, `doc_count`, and `chunk_count` are maintained incrementally (B5 incremental path, unconditional since D4). A drift-correction full recompute (`recompute_collection_meta`) fires if any batch sets `needs_recompute=True`. Every path that adds, replaces or removes documents, and expired-chunk pruning, ends in the one routine `SearchPipeline.finalize_collection_change(collection, namespace, recompute=...)`: `store.touch_last_indexed()` (lock, re-read, `last_indexed` only, so it cannot overwrite a description written meanwhile), then the recompute when the caller saw the signal, then a non-blocking `request_generation(ingest)` on the description lifecycle (none when `[description]` is off: no request). The callers are `_finalize_batch_ingest` (`ingest_directory`, `ingest_documents`; the sync's full ingest, the reindex job and the MCP directory tool go through `ingest_directory`), `ingest_file` itself for a single-file ingest (`finalize=True`; REST, MCP, CLI, failed-ingest retry; batch callers pass `finalize=False`), `SearchCollectionSync._apply_collection_changes` (the startup/`POST /sync` incremental path and the watcher's `sync_collection`), and `finalize_after_removal(collection, namespace, counts_stale=False)` (`SearchPipeline.delete_document`; the maintenance orphan sweep and expired-chunk pruning through `MaintenanceLoop(on_documents_removed=...)`, the lifespan passing the pipeline's method: recompute only when the delete left `needs_recompute` set, always for pruning, which removes chunks without touching the row; nothing at all without a lifecycle). Without a lifecycle (`[description]` off, the default) the single-file ingest and the removal paths skip the routine entirely (S19); a batch ingest and the sync still stamp and recompute as they always did. The documents are already written when the routine runs, so for the single-file ingest and the removal paths (`_finalize_quietly`) a failure in it (a store error) is logged and never fails the ingest, delete or sweep; a batch ingest keeps propagating it, and the sync logs it and carries on. The lifecycle's 20% rule decides whether a request does anything, so a delete or sync that moves the document count by less than 20% leaves the description alone.

### Reindex semantics

A reindex, folder sync and the watcher call `ingest_file` / `ingest_directory` with `reread=True`. Under the document lock, before the delete, the new records take the `scopes` and `expires_at` of the stored chunks (rows that disagree keep the earliest date), else of the file-memory row; a file in neither is new and gets the collection default. A removed file whose date has passed and whose modification time (compared as an instant) is unchanged is not parsed or written: the result is `ok` with 0 chunks. An edited one returns with its old scopes and a new default expiry. A user's ingest (`reread=False`) takes both values from its request.

`sync.py` records `indexed_chunk_size` on the **per-collection** checkpoint (one value per collection in `state.collections`, written by `_ingest_collection` / `_apply_collection_changes`), not per document. When the current configured `chunk_size` differs from the stored `indexed_chunk_size` and the value is non-zero:

- If `[database].auto_reindex_on_chunk_size_change = true` (default) → `force_full_reindex = True` is set and `_check_collection_changes` returns every eligible file as "to add", so the **entire collection** is re-chunked, re-embedded, and replaces the existing chunks (`sync.py`, `_check_collection_changes`, chunk-size guard and the `force_full_reindex` return).
- If `false` → no reindex is triggered; a collection-scoped warning is logged (`"Chunk size mismatch for '%s' …"`, naming `archon-search collection reindex <name>`) and the collection is left as-is until a manual reindex is run (`sync.py`, `_check_collection_changes`).

`force_full_reindex` is **also** set when `indexed_chunk_size is None` — no completed sync-state entry exists — again only if `auto_reindex_on_chunk_size_change = true` (`sync.py`, `_check_collection_changes`). `indexed_chunk_size is None` covers two different states, and the two call sites label them differently on purpose:

- **`sync()` Step 7** only ever sees collections with no incomplete state entry (mid-flight ones are diverted to Step 6.5's resume path first), so `indexed_chunk_size is None` there always means "no state entry at all" — e.g. the collection was ingested once via HTTP/MCP and is only now coming under sync's control. If the collection already holds chunks (`chunk_count > 0`), rebuilding it is a genuine reindex (S483); if it has none, it is a first-time add. Guard: `indexed_chunk_size is not None or chunk_count > 0` (`sync.py`, `sync()` Step 7, `name_to_chunk_count`).
- **`sync_collection()`** (the watcher path) can also see a collection whose state entry exists but is mid-flight (`IN_PROGRESS`/`PENDING` — the startup sync for it hasn't finished yet, S276). That is not a reindex regardless of `chunk_count`, so it must stay `ingested_by = "watcher"`. Only when there is no state entry at all (`cp is None`) does the same `chunk_count > 0` case from `sync()` apply and label the rebuild `"reindex"`. Guard: `indexed_chunk_size is not None or (cp is None and chunk_count > 0)` (`sync.py`, `sync_collection()`).

A real chunk-size or embedding-model change on an already-`DONE` collection always carries a recorded `indexed_chunk_size`, so both guards' first arm (`indexed_chunk_size is not None`) covers it identically at both call sites.

The same `force_full_reindex` path is taken when the configured embedding model differs from the indexed one (`sync.py`, `_check_collection_changes`, embedding-model guard); the doc-level "no reindex for embedding-model changes" claim refers only to automatic per-file reindexing — at the collection level the next sync rebuilds everything. A manual `collection reindex` (`ReindexService.reindex`, REST `202` + job, MCP `reindex_collection`) reads every file of the folder again, or, with a pending per-collection model, switches the model without reading any file:

#### Model switch and restore point

A model change reads the saved chunk texts from one pinned version (read tag `archon-read-<hex>`), embeds them with the target model and switches: tag the table version `archon-switch-<job id>`, one `merge_insert` on `chunk_id` that replaces only the vectors, one collection-row write (active model, centroid, no pending model, no job pointer, no description vector), drop the tag, refresh the FTS index. While the row still points to the tag's job, a failed or interrupted switch is restored from the tag, live or at the next start; otherwise it landed. A switch that cannot be restored quarantines the collection. Version cleanup drops a leftover switch tag of a collection that takes writes. The service then records the new model in the indexing state, so the next sync does not re-read the folder. Rationale: [ADR 22](../ADRs/22_model_switch_in_place_with_a_restore_point.md).

## Telemetry persistence

When `[telemetry].enabled = true`:

- `TelemetryWriter` (`telemetry/writer.py`) appends one JSON object per line to `~/.archon-search/search-logs/<YYYY-MM-DD>.jsonl` (UTC date) via a persistent per-date file descriptor with rotate-only fsync (see [Telemetry durability](#telemetry-durability-rotate-only-fsync) above). One file per UTC day; bounded async queue (`queue_size=1024`); entries beyond `MAX_ENTRY_BYTES=8192` get `result_doc_ids` truncated with `truncated=true`.
- `Pruner` (`telemetry/pruner.py`) runs once per 24 hours and deletes `*.jsonl` files whose UTC date is strictly older than `now - retention_days` (i.e. a file exactly `retention_days` old is kept; see `telemetry/pruner.py`, `Pruner.prune_once`). Default `retention_days = 30`. Today's file is never deleted; malformed filenames are skipped.
- `[telemetry].export_enabled = true` is **not** honored — `config.py` (`_apply_toml`, the `[telemetry]` branch) logs a warning and forces the value to `false`. No external transmission path exists in v1.

The persisted schema is the closed field set declared in `telemetry/entry.py::DOCUMENTED_SCHEMA_FIELDS`; no raw query text is ever in any field (see `150_security_and_privacy_architecture.md`).

## Job state

Long-running operations (ingest, reindex, delete) are tracked in `~/.archon-search/archon-search-jobs.json` (resolved lazily via `get_jobs_file()` in `jobs/model.py`; honours `ARCHON_SEARCH_DATA_DIR`). Each job carries `JobStatus ∈ {PENDING, QUEUED, RUNNING, DONE, FAILED, FAILED_EXPIRED, CANCELLED, CANCELLING}` plus a `result` dict or an `error` string (see `archon_search/types.py::IngestJob`). A path ingest created by `POST /ingest` (and each maintenance retry of it) also persists `ingest_options` — the request a `MaintenanceLoop` retry re-applies (`IngestOptions`: `submitted_path`, `ingested_by`, `chunk_ttl_seconds`, `chunk_scopes`, `glob_pattern`; the `glob_pattern` key is left out of the row when there is none, so a server that knows `ingest_options` but not this key keeps reading such rows, and loads a row that has it without its options) — which `GET /jobs` does not serve; a row without it (every other job, and rows an older server wrote) loads with `ingest_options = None` and is never retried. A server that predates `ingest_options` cannot load such a file: it logs `corrupt jobs file` and starts with no jobs. The file is rewritten on every transition via `atomic_write_json` (see [Durability contract](#durability-contract) above); see source: `archon_search/jobs/store.py` for the exact concurrency model.

**Description job (LCD C10, BE-33).** `DescriptionJob` (`types.py`, `job_type` `"description"`, created RUNNING by `JobStore.create_description`) adds no field to `IngestJob`, so its row holds the base job fields plus the `job_type` tag and nothing else (`kind` is `null`: `JobKind` has no description member). That is deliberate: a server that predates the kind falls through `JobStore._load`'s last branch and rebuilds the row as a plain ingest job, where one extra persisted key would raise inside the load and reset the whole file. A description job found RUNNING at load is rewritten `FAILED` `"process_restart"` like any crashed job, but `"description"` is outside `_INGEST_FAMILY_JOB_TYPES`, so it does not arm the crash-loop guard; a stray QUEUED row is failed as never started (nothing schedules the kind). The kind is in `NEVER_BLOCKING_JOB_KINDS` (it never holds up `DELETE /collections/{name}`), and `DELETE /jobs/{id}` refuses it with `409`.

## Indexing state

Per-collection indexing progress (`status`, file counters, timestamps, `error_count`, and the path/mtime/hash bookkeeping) is persisted in `~/.archon-search/.indexing_state.json` by `IndexingStateStore` (`progress.py`). Each mutation writes the whole file via a tmp-file + `os.replace` atomic rename. The store is **thread-safe**: `write`, `update_collection`, `remove_collection`, `set_trigger`, and `reset_in_progress` are serialized by an internal `threading.RLock`, so concurrent cross-collection writers cannot lose updates (A6 closed `CON-3`; see `Architecture/530_technical_debt_refactoring_roadmap.md`). `read()` is an unlocked snapshot; read-modify-write must go through the locked composite methods. On-disk **durability** under power loss (fsync of the rename) is still open — tracked under A7.

## Maintenance state (D5)

`MaintenanceLoop` persists its pass state in `~/.archon-search/.maintenance-state.json` (resolved via `get_data_dir()`). Written atomically (write-to-temp + rename) by `_save_state()` after every completed pass. Absent or corrupt file → fresh empty state (no error; WARNING logged on corrupt JSON). Read by `routes_status.py::_build_maintenance_status()` and by `cli/maintenance_cmd.py status`.

Schema (C3 contract):
```json
{
  "last_run_at": "<ISO-8601> | null",
  "next_run_at": "<ISO-8601> | null",
  "last_expired_pruned_at": "<ISO-8601> | null",
  "last_graph_gc_at": "<ISO-8601> | null",
  "stale_mention_count": <int>,
  "collection_health": {
    "{namespace}/{collection}": {
      "fts_optimized_at":           "<ISO-8601> | null",
      "orphans_removed_last_run":   <int>,
      "last_retry_at":              "<ISO-8601> | null",
      "last_error":                 "<string> | null",
      "meta_chunk_count":           <int>,
      "expired_chunks_removed_last_run": <int>,
      "mutations_since_recompute":  <int>,
      "communities_invalidated":    <bool>
    }
  }
}
```

`meta_chunk_count` comes from `CollectionMeta.chunk_count` (the O(1) metadata-row value from `store.get_collection_meta()`), not the live `count_rows()` from `CollectionInfo.chunk_count`. The failed-ingest retry keeps no state here: a path's attempt count is the highest `retry_count` among the maintenance retries of its current submission in the job store (keyed by `{namespace}/{collection}/{source_path}`, any status), so it needs no pruning and a re-submitted path starts over; a `retry_counts` key an older server wrote is ignored and dropped by the next pass's write.

## Backup and recovery

Export archives and scheduled backups hold collection documents, not `_archon_file_memory`. There is **no built-in whole-instance backup**. To preserve state, the user must back up `~/.archon-search/` (specifically `search/`, `.search.env`, `keys.json`, `archon-search.toml`, and `archon-search-jobs.json`). `keys.json` contains all managed keys issued via D7 (`KeyStore`); losing it without a backup means all managed keys must be reissued. LanceDB tables are file-based and can be copied while the service is stopped. There is no incremental backup, no snapshot tooling, and no disaster-recovery automation — accepted scope for a local single-user service.
