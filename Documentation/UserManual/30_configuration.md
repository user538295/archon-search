**Purpose**: Configure `archon-search` via `archon-search.toml` and environment variables.
**Audience**: End users / operators
**Status**: Stable
**Last reviewed**: 2026-11-09 / **Next review**: 2027-11-09

# Configuration

## Principles

1. **One file, one process.** All server config lives in a single TOML file. The default is `<data-dir>/archon-search.toml` (`~/.archon-search/archon-search.toml` unless `ARCHON_SEARCH_DATA_DIR` is set); the `ARCHON_SEARCH_CONFIG` environment variable can redirect to any other path.
2. **Defaults are safe.** Every key has a default in `archon_search/config.py:SearchConfig`; a missing file or missing section uses defaults rather than failing.
3. **The auth key is a separate concern.** API keys live in `~/.archon-search/.search.env` (mode `600`), not in the TOML — see [Authentication](#authentication).
4. **Validation is strict where it matters.** Numeric ranges (port, thresholds, retention) raise `ConfigError` on bad values, as does a boolean or `inf`/`nan` in a number key and a fractional value in an integer key; malformed TOML fails loudly at load time. String fields are coerced permissively via `str()`, so e.g. `host = 123` becomes `"123"` rather than raising.

The fully annotated reference is `archon-search.toml.example` at the repo root — every key, default, and validation rule is commented there. This page is the task-oriented summary.

## Config file location

The loader (`archon_search.config.get_default_config_path`) resolves the path as follows:

1. If `ARCHON_SEARCH_CONFIG` is set, use it. Tilde and relative paths are expanded; relative paths resolve against the current working directory, not `$HOME`.
2. Otherwise use `<data-dir>/archon-search.toml` — `$ARCHON_SEARCH_DATA_DIR/archon-search.toml`, default `~/.archon-search/archon-search.toml`. An invalid `ARCHON_SEARCH_DATA_DIR` (empty, relative) raises `ConfigError`, so every command that resolves the config — `serve`, `start`, `config show/get/set`, `wizard`, `install`, `uninstall --delete-db` — prints `Error: ...` and exits `1`.

The default used to be `~/.archon-search/archon-search.toml` regardless of `ARCHON_SEARCH_DATA_DIR`. When `ARCHON_SEARCH_CONFIG` is unset, `<data-dir>/archon-search.toml` does not exist and that legacy file does, `serve` (in the server log, once `[logging]` is applied), `config show/get/set`, `wizard`, `install` and `uninstall --delete-db` log a WARNING: move the file into the data dir or set `ARCHON_SEARCH_CONFIG` to it (see `BREAKING.md`) — before re-running `wizard` (which otherwise writes a fresh default config to the data dir) or `install` (which otherwise exits 1 with `No configuration found at <path>`).

If the file does not exist, the loader returns an all-defaults `SearchConfig` — the server still starts.

You can inspect or edit the live config from the CLI:

```bash
archon-search config show
archon-search config get server.port
archon-search config set server.port 9000
```

`config show` prints the *effective* config: the file's contents plus every `[server]`, `[database]`, `[routing]`, `[collections]`, and `[logging]` key, and the `enabled` toggle of `[telemetry]`, `[hyde]`, `[rag_fusion]` and `[description]`, that the file omits, filled in with its `SearchConfig` default (`config get` resolves the same keys, so `archon-search config get description.enabled` prints `False` when the file has no `[description].enabled`). The install wizard deliberately writes only the choices you actually made — a default it never asked about (a `--non-interactive` run without the matching flag) is left out, with one exception: a fresh install always writes `[server].host = "127.0.0.1"` (unless `--host` is passed) so the bind address is explicit and stays loopback if the config is later reused inside the container, where `archon-search serve` would otherwise default to `0.0.0.0` — so the file on disk is normally shorter than what `config show` prints. Values present in the file are echoed verbatim, and keys and sections the defaults do not cover (`[hyde].model`, `[jobs]`, …) are passed through unchanged.

`config set` coerces the value in this order: bool (case-insensitive `"true"`/`"false"`) → int → float → string. Keys must be in `section.field` form. `config set` validates the resulting file with the loader the server uses: a value of the wrong type or out of range (for example `archon-search config set description.enabled maybe`) is refused with an error and the file is left unchanged. Unknown sections and keys are still accepted without error (a misspelt key is written and then ignored). There is no install flag for descriptions: the wizard asks, and scripts use `archon-search config set description.enabled true`.

## Sections

Each section below maps 1:1 to a dataclass on `SearchConfig`. Tables list the notable keys; open `archon-search.toml.example` for the exhaustive list plus validation bounds.

### `[server]`

Bind address and port for the HTTP API (MCP mounts on the same port).

| Key | Default | Meaning |
| --- | --- | --- |
| `host` | `127.0.0.1` | Bind address. `archon-search serve` also binds `127.0.0.1` natively; inside a container (`ARCHON_SEARCH_CONTAINER=1`, set by the Docker image) it flips the default to `0.0.0.0`. An explicit `ARCHON_SEARCH_HOST` or this key wins in both cases. |
| `port` | `8765` | Must be in `[1, 65535]`. Override at runtime with `ARCHON_SEARCH_PORT`. There is **no `--port` CLI flag** at runtime. |
| `docs_enabled` | `false` | Serve the Swagger UI (`/docs`), ReDoc (`/redoc`) and `/openapi.json` **without authentication**. Off by default: `/docs` and `/redoc` do not exist and `/openapi.json` needs a Bearer token. |
| `cors_origins` | `[]` | Browser origins (`scheme://host[:port]`) allowed to call the API cross-origin. Empty sends no CORS header at all. `"*"` or a malformed origin raises `ConfigError`; credentials are never allowed, methods and headers are fixed. A `413` from the body cap carries the CORS headers for a listed origin. |
| `max_request_body_mb` | `32` | Largest request body accepted, in MiB (≥1). A larger body (declared in `Content-Length` or streamed) is refused with `413 {"detail": …, "code": "request_body_too_large"}` **before authentication** and before it is buffered. Raise it only if you ingest very large inline `documents` batches. |
| `graceful_shutdown_seconds` | `25` | Seconds the server lets open HTTP requests finish after `SIGTERM` before it cancels them (≥1). It does not apply to jobs: an ingest, reindex or sync job answers `202` at once and is cancelled by the shutdown (`CANCELLED`), and an export, import or migration still running at exit is `FAILED` `process_restart` on the next start (see [Running with Docker](140_running_with_docker.md)). Keep it below your container runtime's stop grace period (`docker stop` waits 30 s before `SIGKILL`). |

### `[database]`

Vector store location, models, chunking, and device selection.

| Key | Default | Meaning |
| --- | --- | --- |
| `db_path` | `~/.archon-search/search` | LanceDB on-disk location. Tilde is expanded. Ignored (replaced by `<data dir>/search`) whenever `ARCHON_SEARCH_DATA_DIR` is set — the Docker image and a service installed by `archon-search install` always set it. |
| `embedding_model` | `BAAI/bge-small-en-v1.5` | Dense-embedding model name. Only the models in the registry (`archon_search/model_specs.py`) are supported — the 19 listed under [Supported embedding models](50_ingestion_and_collections.md#supported-embedding-models); any other name does not stop the server: it starts, `/ready` reports `checks.models: "fail"` and the log carries `unsupported model '<name>'; supported: …`; the same name is rejected with `422` on a collection. |
| `reranker_model` | `Xenova/ms-marco-MiniLM-L-6-v2` | Cross-encoder for second-stage scoring. One of `Xenova/ms-marco-MiniLM-L-6-v2`, `Xenova/ms-marco-MiniLM-L-12-v2`, `BAAI/bge-reranker-base`, `jinaai/jina-reranker-v2-base-multilingual`, `BAAI/bge-reranker-v2-m3`; any other name does not stop the server: it starts, `/ready` reports `checks.models: "fail"` and the log carries `unsupported model '<name>'; supported: …`. `""` disables the reranker. |
| `chunk_size` | `512` | Target chunk size in tokens (>0). |
| `auto_reindex_on_chunk_size_change` | `true` | Reindex affected collections on startup when `chunk_size` changes. |
| `device` | `auto` | Torch device the embedder and reranker run on: `auto` (CUDA if available, else the Apple GPU `mps`, else CPU), `cpu`, `mps` or `cuda`. An explicit `mps`/`cuda` that the host lacks steps down to CPU with a WARNING and a `device unavailable: <requested>; models loaded on cpu` entry in `GET /status` → `model_validation.provider_warnings`. Replaces the removed `providers` and `reranker_providers` keys: a config file that still holds one fails to load with a `ConfigError` (`[database].providers was replaced by [database].device (auto\|cpu\|mps\|cuda); see BREAKING.md`). See [`10_installation.md`](10_installation.md#device-selection-gpu-acceleration). |
| `top_k_retrieve` | `15` | Base of the first-stage candidate pool (>0): the pool is `max(top_k_retrieve × 3, 20)` candidates, raised to at least the request's `top_k` when one is given. |
| `top_k_return` | `5` | Results returned per query when the request gives no `top_k` (>0); also the OpenAI shim's count unless `[openai_shim].top_k` is set. |
| `validation_timeout_seconds` | `60.0` | Timeout in seconds for the background model-validation probe. A float: fractional values such as `1.5` are honoured, not truncated; values ≤0 warn and fall back to 60.0; a boolean, `inf` or `nan` is a config error. `GET /ready` answers `503`/`checks.models: "pending"` until model warm-up and this probe both finish; a failed warm-up ends the wait at once with `checks.models: "fail"`. The probe starts alongside warm-up and never fails startup (its only exception is a shutdown cancellation arriving during the startup probes below, which propagates); it first runs its startup probes in order: the llama-server reachability probe (5 s per server, the same wait as the context-window lookup and the description probe give a local server, the servers asked at once; only for an enabled `[hyde]`, `[rag_fusion]`, `[graph]` or `[description]` whose `provider` is `llama_cpp`), the graph NER importability check (only when `[graph].enabled`), and the extraction-model probe (up to min(`[graph].extraction_timeout_seconds`, 75 s); only when configured — `[graph].enabled`, `[graph].extraction_model` set, a `[graph].provider` whose package is installed (`anthropic`, `openai` and `ollama` need theirs, otherwise the server logs a WARNING with the install command and graph enrichment stays off) and, for `llama_cpp`, a reachable llama-server). Only then does this timeout start, so it bounds only the last part of the `/ready` `503` window. A timeout reports `checks.models: "fail"`: both `embedder_ok` and `reranker_ok` false with `validation timed out after <N>s`. A `warn`/`fail` result never gates readiness. |
| `centroid_recompute_threshold` | `10000` | Full centroid recompute after this many mutations (≥1). |
| `profile` | `""` | Install profile (`minimal`/`balanced`/`max`), set by `wizard --profile`. |
| `multilingual` | `false` | Per-document language detection (requires `archon-search[multilingual]` + `lid.176.ftz`). |
| `language_detection_confidence_threshold` | `0.7` | Minimum fasttext confidence in `(0.0, 1.0]`; below it → `language="unknown"`. |
| `embedder_cache_size` | `3` | LRU cache of embedder instances (≥1). The default `embedding_model` is the pipeline's own embedder: it is pinned, never evicted and **not counted** here. Evicting a warm embedder releases its memory (garbage collection plus the accelerator's driver cache). |
| `eager_load_embedders` | `false` | Widens the startup model warm-up's **scope**. Warm-up itself always runs: at `false` it loads the default `embedding_model` plus the reranker cross-encoder; at `true` it additionally loads every per-collection `active_embedding_model`. `GET /ready` reports `503`/`checks.models: "pending"` until it and the background model validation finish, either way (a failed warm-up ends the wait with `checks.models: "fail"`). |

### `[search]`

Multi-collection fan-out execution bounds, the top-k ceiling, and the context-window ceiling.

| Key | Default | Meaning |
| --- | --- | --- |
| `max_fanout` | `8` | Max collections accepted in one multi-collection request (≥1): `POST /search`, `POST /explain`, the MCP `search` and `explain` tools (`validation_error`), `archon-search search` and `archon-search explain` (the server's `422`). The OpenAI shim does not refuse a larger namespace: for the model `archon-search` it searches the first `max_fanout` collections of the namespace listing and logs the rest. |
| `fanout_leg_trim` | `40` | Per-leg candidate pool kept by local RRF score before the global merge (≥1). When a request gives a `top_k`, the trim is `max(fanout_leg_trim, top_k)`, so a large `top_k` is not cut short before the merge. |
| `fanout_timeout_seconds` | `30.0` | Whole-fan-out timeout; exceeding it returns HTTP 504 (>0). |
| `top_k_max` | `100` | Operator ceiling on `top_k` (>0): REST `POST /search`, `POST /search-with-context` and `POST /explain` (`422`), the MCP `search`, `search_with_context` and `explain` tools (`validation_error`), and `archon-search search`, `search-with-context` and `explain` (the server's `422`). It also bounds the OpenAI shim's `[openai_shim].top_k` key: a larger value fails config load. |
| `context_window_max` | `10` | Operator ceiling on `context_window` (neighbour chunks per side of a hit) accepted by `search_with_context` on every interface (REST `POST /search-with-context`, the MCP tool and `archon-search search-with-context`); a value outside `[0, context_window_max]` is refused (`422` on REST, `code="validation_error"` on MCP) with `context_window must be in [0, <max>]; got <n>` (integer ≥1, so the default window of `1` stays valid). No upper limit, like `top_k_max`: each hit fetches up to `2 * context_window_max` neighbour chunks in one query, so raise it with care. |

### `[routing]`

How the centroid router selects which collections to search.

| Key | Default | Meaning |
| --- | --- | --- |
| `routing_shortlist_size` | `8` | Collections considered before parallel search (>0). |
| `routing_confidence_threshold` | `0.30` | Minimum centroid confidence to dispatch to a collection, in `[0.0, 1.0]`. |
| `routing_strategy` | `centroid` | `centroid` (pure vector) or `hybrid` (blends description-embedding cosine). |
| `routing_description_weight` | `0.3` | Weight for description cosine in hybrid mode, in `[0.0, 1.0]`; ignored when `centroid`. |

Routing tuning is covered in more depth in [`60_searching.md`](./60_searching.md).

### `[collections]`

Static collection definitions and the watcher.

| Key | Default | Meaning |
| --- | --- | --- |
| `pinned_collections` | `[]` | Paths always included in every search, regardless of routing. |
| `collections` | `[]` | Static collection paths (managed via `collection add/remove` or directly). |
| `watch` | `false` | Watch source directories (watchdog) and reindex on change. |

### `[jobs]`

Concurrency and checkpointing for bulk export/import/migration jobs.

| Key | Default | Meaning |
| --- | --- | --- |
| `max_concurrent_bulk` | `1` | Max concurrent export/import/migration jobs (>0). Ingest/reindex/delete dispatch immediately regardless. |
| `checkpoint_interval` | `100` | Documents written between progress checkpoints (>0). |

### `[logging]`

| Key | Default | Meaning |
| --- | --- | --- |
| `level` | `INFO` | `DEBUG`/`INFO`/`WARNING`/`ERROR`/`CRITICAL` (case-insensitive). |
| `log_file` | `~/.archon-search/logs/archon-search.log` | Rotating log path. Set to `""` to disable file logging (recommended for containers / multi-worker). Ignored (replaced by `<data dir>/logs/archon-search.log`) whenever `ARCHON_SEARCH_DATA_DIR` is set — the Docker image and a service installed by `archon-search install` always set it. An explicit `""` is the exception: it stays empty. |
| `format` | `text` | `text` or `json` (structured, for Loki/Datadog/ELK). |
| `backup_count` | `7` | Rotated files to keep (≥0; `0` = never delete). |

File logging uses a `TimedRotatingFileHandler` (UTC-midnight rotation) which is **not** multi-process safe — set `log_file = ""` behind a multi-worker process manager. When `log_file` is non-empty, output goes only to the file (stderr propagation is disabled). Details and log shipping live in [`../OperatorGuide/30_logging.md`](../OperatorGuide/30_logging.md).

### `[observability]`

Correlation-ID propagation and per-stage latency recording.

| Key | Default | Meaning |
| --- | --- | --- |
| `stage_timings_enabled` | `true` | Record per-stage wall times; surfaced as `stage_timings_ms` in logs, in `POST /explain` and in the MCP `explain` tool. Set `false` to suppress. |
| `request_id_header` | `X-Request-ID` | Header carrying the correlation ID (read inbound, echoed on every response). Must be non-empty. |

### `[mcp]`

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | Mount the MCP endpoint at `/mcp` on the REST port. When `false`, no mount is created and `GET /status`/`GET /health` report `mcp: null`. |

### `[auth]`

| Key | Default | Meaning |
| --- | --- | --- |
| `rotate_grace_seconds` | `0` | Grace window (seconds) after a key rotation before the old key is rejected; `0` = immediate revocation. Range `0`…`3153600000` (100 years; the cap only keeps the old key's expiry inside the representable date range), else config load fails. The `POST /keys/rotate` body's `grace_seconds` (same range) overrides this per call. |

Full key lifecycle and rotation are in [`../SecurityGuide/02_authentication_and_keys.md`](../SecurityGuide/02_authentication_and_keys.md).

### `[ingest]`

| Key | Default | Meaning |
| --- | --- | --- |
| `max_file_mb` | `100` | Per-file size guard in MiB, applied to files and to inline documents. `0` = unlimited (it was the default before 2026-10-25). Positive values reject any file whose size **strictly exceeds** the limit (a file exactly equal is accepted); directory ingest skips oversized files per-file and continues. Negative raises `ConfigError`. |
| `max_tasks_per_child` | `25` | PDFs and images are parsed (and OCR'd) in a separate worker process; the worker exits after this many files and a fresh one takes over. Worker exit is what returns the OCR engine's native memory to the OS, so a lower value caps memory harder while paying the worker restart (~9 s) more often. Must be `>= 1`; anything else raises `ConfigError`. |
| `allowed_roots` | `[]` | Absolute directories a client-supplied ingest path must lie under. Empty adds no scope restriction beyond the always-on deny list, **but a non-admin key may not ingest by path at all while it is empty** (admin keys, inline `documents` and single-key deployments are unaffected). Entries must be absolute paths. Paths in `[collections]` are operator-trusted and skip this list (the credential deny list still applies). See [Letting a team key ingest by path](./50_ingestion_and_collections.md#letting-a-team-key-ingest-by-path). |
| `parse_timeout_seconds` | `0` | Wall-clock bound in seconds (≥0) on one PDF or image conversion; `0` means no bound, so a slow conversion is never abandoned. A positive value adds the per-MiB allowance below; on timeout that one document fails with a sanitized error, the worker is killed and the pool is replaced. With `0`, a wedged conversion (malformed or hostile PDF) holds the parse worker and, for REST and MCP ingest, its ingest slot until the server restarts (after `max_concurrent_tasks` such ingests every REST and MCP ingest, text files included, is refused with `ingest_busy`; watcher and sync ingests take no slot and instead block on the parse lock, each pinning an executor thread, which may starve other work), and the stuck thread cannot be cancelled, so interpreter exit can hang until the process is killed: set a positive value such as `3600` if you ingest untrusted files (the first parse of a fresh worker counts against the bound). |
| `parse_timeout_seconds_per_mb` | `10` | Seconds added to a positive `parse_timeout_seconds` per MiB of the file (≥0; `0` keeps it flat; no effect while `parse_timeout_seconds` is `0`), so a large scan is judged by its size: docling runs on the CPU on macOS, about 3.8 s per MiB of scanned PDF measured on an Apple M-series Mac. |
| `max_zip_entries` | `10000` | Most entries a zip-based Office file (docx, pptx, xlsx, epub) may hold (≥1); checked on the central directory before the file is opened. |
| `max_zip_uncompressed_mb` | `512` | Most total uncompressed MiB such a file may hold (≥1); same check. |
| `max_discovered_files` | `100000` | Most files one directory ingest enumerates (≥1); a larger tree is refused (REST job error / MCP `validation_error`). Hidden directories, `node_modules`, `__pycache__`, `venv` and `site-packages` are not walked and do not count. |
| `max_concurrent_tasks` | `4` | Ingests running at once across all collections (≥1): the jobs of `POST /ingest`, `POST /collections/` and the MCP `add_collection` tool, and every MCP `ingest_file` / `ingest_directory` / `ingest_documents` call, which holds its slot for the whole call. A further request is refused with code `ingest_busy` (REST: `503` with a `Retry-After` header), before any lock, job or config write; nothing is queued. Maintenance retries, the watcher and syncs take no slot. |

### `[hyde]` and `[rag_fusion]`

Optional LLM-backed recall boosters, both **disabled by default**. They share the same provider/model/rate-limit shape; RAG Fusion adds `num_queries`. Enable a request-side booster via the `hyde` / `rag_fusion` flags on `POST /search`, `POST /search-with-context` or `POST /explain`, the MCP `search`, `search_with_context` or `explain` tool, or `archon-search search` / `archon-search search-with-context` / `archon-search explain` with `--hyde` / `--rag-fusion`. The OpenAI shim sends neither flag, so it never applies them.

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `false` | Master switch. When off, the matching request flag has no effect (`hyde_applied`/`rag_fusion_applied: false`; a `hyde=true` request additionally reports `expansion_warning: "HyDE expansion failed"`; a `rag_fusion=true` one reports nothing and leaves `rag_fusion_attempted: false`). |
| `provider` | `anthropic` | One of `anthropic`, `ollama`, `openai`, `claude_cli`, `llama_cpp`. Use `ollama` or `llama_cpp` for air-gapped deployments (query text stays local). |
| `model` | `claude-haiku-4-5-20251001` | Generation model. Required for `ollama`/`openai`/`llama_cpp`; a model tag/id for those providers. |
| `ollama_base_url` | `http://localhost:11434` | Ollama server URL; used only when `provider = "ollama"`. |
| `llama_cpp_base_url` | `http://localhost:8080` | llama-server URL; used only when `provider = "llama_cpp"`. Use a small, direct-response instruct model — a reasoning model burns the whole `max_tokens` budget on hidden chain-of-thought and leaves `hyde_applied`/`rag_fusion_applied` `false` (the first empty answer per process logs one WARNING). |
| `ollama_context_tokens` | unset | Context window (tokens) assumed for the Ollama server; used only when `provider = "ollama"`. Unset assumes 4096 and logs a startup WARNING; 8192 is a good start (≥1). A long query is cut to fit this window (see below). |
| `timeout_seconds` | `10.0` | Per-request LLM timeout; on timeout the search runs on the plain query (`hyde_applied`/`rag_fusion_applied: false`; the first failure per process logs one WARNING) (>0). |
| `max_requests_per_minute` | `60` | Per-process rate limit (≥1); **not** enforced for `ollama`/`claude_cli`/`llama_cpp`. |
| `num_queries` *(rag_fusion only)* | `2` | LLM-generated query variants, range `1–5`. Total searches = `num_queries + 1`. |

**Long queries.** The query goes into a short prompt, so it is sized to the model's window before the call. A cloud provider (`anthropic`, `openai`, `claude_cli`) receives the **whole** query, however long: nothing is counted or cut (only the request-size limit `[server].max_request_body_mb`, 32 MiB by default, bounds it). On `ollama` and `llama_cpp` the server keeps the head of the query, cut at a word boundary, that fits the window next to the prompt and the answer the feature itself asks for (200 tokens for HyDE, 150 per variant for RAG Fusion; a query is trimmed only when it is larger than what the window leaves after that answer, the prompt and the boundary allowances) (for `llama_cpp` counted exactly by llama-server (`/apply-template` renders the prompt with the chat framing and the `think` setting the call will send, `/tokenize` counts it, and 4 tokens are held back for the join of template and query), estimated for `ollama` as the token estimate, a gpt2 tokenizer count with a surcharge for digits, emoji and the `<|endoftext|>` literal, plus a 20% margin, after 64 tokens are held back for the chat framing Ollama adds) and sends only that to the model; the search itself still uses your full query. If the window leaves no room for any query text (a window barely above the feature's own answer size plus its prompt), the feature is skipped for that call (`hyde_applied`/`rag_fusion_applied: false`) and the server logs one WARNING per process that names the window.

> **Privacy warning:** with `provider = "anthropic"`, `"openai"`, or `"claude_cli"`, enabling these features sends raw query text to the provider on every boosted request. `provider = "ollama"` or `"llama_cpp"` keeps query text on the local host (zero-transmission). Enabling either feature causes the wizard to create `<data-dir>/.secrets.env` (`~/.archon-search/.secrets.env` by default; mode 0600) for provider API keys — created whatever the provider, though `ollama`/`claude_cli`/`llama_cpp` need none. See [`60_searching.md`](./60_searching.md) for worked examples and the residency caveats.

### `[description]`

LLM-generated collection descriptions (used by the query router and shown by `collection info`), **disabled by default**. Same provider/model shape as `[hyde]`, with its own timeout and no rate limit (generations run one at a time per process).

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `false` | Master switch. Set it with `archon-search config set description.enabled true`; there is no install flag. |
| `provider` | `anthropic` | One of `anthropic`, `ollama`, `openai`, `claude_cli`, `llama_cpp`. |
| `model` | `claude-haiku-4-5-20251001` | Generation model. Required for `ollama`/`openai`/`llama_cpp`. For `claude_cli`, leaving the key out or keeping the default omits `--model` (Claude Code's own default model); an empty string is a config error. |
| `ollama_base_url` | `http://localhost:11434` | Ollama server URL; used only when `provider = "ollama"`. |
| `llama_cpp_base_url` | `http://localhost:8080` | llama-server URL; used only when `provider = "llama_cpp"`. |
| `ollama_context_tokens` | unset | Context window (tokens) assumed for the Ollama server; used only when `provider = "ollama"`. Unset assumes 4096 and logs a startup WARNING; 8192 is a good start (≥1). |
| `backfill_on_startup` | `false` | Describe existing collections that have no description when the server starts, one at a time in the background, after the startup sync and a check that the provider is usable. Skipped with one log INFO when the startup sync is suppressed or the provider is not reachable. The provider check itself runs at every start while `enabled = true`, whatever this setting and the sync did, so a problem with the provider (an Ollama or llama.cpp server that does not answer, a missing API key, `claude` program or package) always gets its WARNING and `reachable: false` in `/status`; the check sends no prompt and no document text. Collections with no documents, a manual description, a description, or a failed last attempt are left alone (`collection describe` handles those). |
| `timeout_seconds` | `30.0` | Per-attempt LLM timeout; a cold local model may need more (>0). |
| `max_sample_chunks` | `100` | Most chunks sampled for one description (≥1). On `ollama` and `llama_cpp` the context window can cut the sample far below it (at the assumed 4096 window a thinking model gets 2 chunks of 512 tokens, or 1 of a digit-heavy chunk, and a window too small for even one chunk fails the generation naming the window): the server logs one INFO line `N of M excerpts` per generation when the window cut the sample, so an operator sees it. A window of 8192 or more gives a useful sample. |
| `think` | `default` | `true`, `false` or `"default"` (send no thinking control). Honoured by `ollama` and `llama_cpp` only; set `false` when a reasoning model returns no usable answer. Unless `false`, a call asks for up to 3072 extra answer tokens for the thinking (a real reasoning model used 1.9k to 2.4k) and a local window gives up to half of the sample room for it; a reasoning model needs an `ollama_context_tokens` of 8192 or more and a longer `timeout_seconds` than the default (a warm real 35B model took about 25 s, close to the 30 s default, and a cold load adds more). |
| `include_restricted_chunks` | `false` | Local providers (`ollama`, `llama_cpp`) only: also sample chunks that carry an access list. The description may then contain text from chunks the access list hides, and every caller who can see the collection reads it; with a non-loopback host that text also leaves the machine. `anthropic`, `openai` and `claude_cli` never sample such chunks, whatever this says. |

> **Privacy warning:** with `provider = "anthropic"`, `"openai"` or `"claude_cli"`, excerpts of your documents leave the machine. `ollama` and `llama_cpp` keep the text local only while their base URL points at this host. By default only chunks without an access list are sampled. A scripted `config set description.enabled true` does not install provider packages: add the extra (`hyde` for `anthropic`, `openai-provider`, `ollama`) yourself; `llama_cpp` and `claude_cli` need none.

**Startup messages.** The server logs these once when it starts and never refuses to start because of them (nothing is logged while `[description]` is disabled, except the first and last):

- **INFO, off-notice**: `ANTHROPIC_API_KEY` is set and the config file has no `[description]` section. Add `[description]` with `enabled = true` to turn descriptions on, or write `[description]` with `enabled = false` to silence the notice.
- **WARNING, provider not reachable**: the API key of an `anthropic` or `openai` provider is not set, or its package (`anthropic`, `openai`, `ollama`) is not installed (the message gives the install command). A missing package does not stop the server: every generation then fails with `description_status = failed` and the startup backfill is skipped.
- **WARNING, `think` ignored**: `think` is `true` or `false` with `anthropic`, `openai` or `claude_cli`, which have no thinking switch.
- **WARNING, `include_restricted_chunks`**: ignored with `anthropic`, `openai` and `claude_cli`; with `ollama` or `llama_cpp` it names the provider and host and says that restricted text may appear in descriptions every reader of the collection can see, with a second WARNING when the host is not loopback.
- **INFO, excerpts leave the machine**: for `anthropic`, `openai`, `claude_cli`, and for `ollama` or `llama_cpp` on a host that is not loopback (`localhost`, `127.x`, `::1` count as loopback; `0.0.0.0` and `host.docker.internal` do not). A retry sends the excerpts again.
- **How a server is named and judged local**: the messages name a server by `host:port` only (host lower-cased, the default port of `http` 80 or `https` 443 filled in when none is written), never by credentials, path or query. A host that is not a plain ASCII DNS name of at most 253 characters (letters, digits, `-`, `_`) or an IP literal is refused like an `@` below, and so is an IPv6 zone id (`[::1%25lo]`), a port outside 1 to 65535, and any value with a control or other non-printable character: such a value is named `the configured host` and counts as not loopback, so a stray escape sequence or a very long host never reaches a log line. A value with an `@` after its authority (`http://localhost:8080/v1/@x`, `localhost/x@evil.test`) is refused whole on purpose, because a credential could hide there: it is named `the configured host` and counts as not loopback, so the INFO above appears even when the address is local (move the `@` out of the URL). One server is one `host:port`: two paths behind one gateway (`http://gw:8080/a`, `http://gw:8080/b`) share one WARNING and one reachability answer, and `localhost`, `127.0.0.1` and `[::1]` are three servers. Every refused value shares the one name `the configured host`, so two different servers that both have an `@` after the authority (`http://a.test:1/v1/@x`, `http://b.test:2/v1/@y`) count as one server: the startup `llama_cpp_ok` check asks only the first of them and the second takes its answer (move the `@` out of both URLs). Loopback is judged by the address you wrote, not by where the traffic ends up: a `127.0.0.1` port that `ssh -L` forwards or Docker publishes counts as local even when the model runs on another machine. Spellings that are not plainly `localhost` or an IP literal count as not loopback (`127.1`, `2130706433`, `127.0.0.1.nip.io`, fullwidth letters): write `localhost` or `127.0.0.1`.
- **WARNING, hybrid routing without descriptions**: with `[routing] routing_strategy = "hybrid"` and collections that have no description, routing uses the centroid alone for them. This one is logged whether or not `[description]` is enabled.

### `[maintenance]`

In-process maintenance passes (FTS optimize, orphan cleanup, failed-ingest retry, expired-chunk pruning, graph GC). **Disabled by default** (`interval_hours = 0`), but `POST /maintenance/trigger` always works.

| Key | Default | Meaning |
| --- | --- | --- |
| `interval_hours` | `0` | Hours between scheduled passes; `0` = no scheduled pass (≥0). |
| `fts_optimize` | `true` | Optimize the FTS index each pass. |
| `orphan_cleanup` | `true` | Remove chunks whose `source_path` no longer exists (URL-sourced, inline-ingested and imported chunks skipped). |
| `failed_ingest_retry` | `true` | Re-enqueue and run failed `IngestJob`s within the retry limits (newest failed job per file only, `exclude`d collections skipped; a retry keeps the original request's TTL, scopes and `X-Ingested-By`, and a failed ingest without a stored request — saved by an older server — is expired, never retried). |
| `retry_max_attempts` | `3` | Max retry attempts per submission of a file, per collection — every retry started uses one, even one a server shutdown interrupted; a re-submission (`POST /ingest`) gets the full number again (≥1). |
| `retry_max_age_hours` | `72` | Only retry failures whose original request is newer than this — the window does not restart with each retry (≥0; `0` disables retry and logs a warning: each pass moves every `FAILED` ingest job of a file whose newest job failed to `FAILED_EXPIRED` — jobs on an `exclude`d collection, and failures a newer pending, running, successful or client-cancelled job of the same file supersedes, stay `FAILED`). |
| `prune_expired_chunks` | `true` | Prune chunks whose `expires_at < now`. |
| `graph_gc` | `true` | Graph GC: prune stale mentions, orphaned nodes and unsupported mention-derived edges. `false` skips it on every pass, including manual triggers. |
| `exclude` | `[]` | Collections to skip (bare name = all namespaces; `{ns}/{col}` = one namespace). |
| `version_retention_hours` | `24` | How long a superseded LanceDB table version (manifest, transaction and data files) is kept before a pass deletes it, in hours (≥1). Every ingest batch and every collection-meta write commits a version, so disk use grows with ingest volume until a pass cleans up. The newest version is never removed, so readers are unaffected. The same window applies to the cleanup after a document delete. **Runs only in maintenance passes:** set `interval_hours > 0` or call `POST /maintenance/trigger`. |

Operating maintenance and jobs is covered in [`../OperatorGuide/50_maintenance_and_jobs.md`](../OperatorGuide/50_maintenance_and_jobs.md).

### `[backup]`

Scheduled per-collection backup via the in-process `BackupLoop`. **Disabled by default.**

| Key | Default | Meaning |
| --- | --- | --- |
| `interval_hours` | `0` | Hours between backup ticks; `0` (or negative) disables scheduled backups (≥0). |
| `keep` | `7` | Archives retained per collection; `0` = never rotate (warns when paired with `interval_hours > 0`). |
| `exclude` | `[]` | Collections to skip (same matching as `[maintenance].exclude`). |
| `output_dir` | `""` | Archive root; empty resolves to `<data-dir>/backups`. Paths with fewer than 3 components fall back to the default and log an ERROR. |

Backup and restore procedures live in [`../OperatorGuide/40_backup_restore_disaster_recovery.md`](../OperatorGuide/40_backup_restore_disaster_recovery.md).

### `[graph]`

GraphRAG entity extraction, communities, synonyms, and PageRank. **Disabled by default**; requires the `archon-search[graph]` extra. Enabling and **re-ingesting** is required to populate graph tables — existing chunks are not auto-extracted.

Prose entity and relation extraction additionally needs a model checkpoint, which is a separate artifact from the extra: the pinned GLiNER model `knowledgator/gliner-relex-multi-v1.0` (`GRAPH_NER_MODEL_NAME` / `GRAPH_NER_MODEL_REVISION` in `archon_search/paths.py`). One component, several spellings: these docs call it the **prose extraction engine** (the model it loads: the prose extraction model/checkpoint), while the code keeps `GRAPH_NER_*` constant and environment-variable names and a `graph_ner_status` startup probe. Those `GRAPH_NER_` names are a naming holdover from the engine this one replaced — same component, not a second one. It is fetched from Hugging Face into `<data-dir>/models/graph/` — pre-warmed by `archon-search wizard`, or downloaded lazily by the server on first graph ingest if the wizard did not do it, exactly as the embedding and reranker models are. A checkpoint that cannot be fetched or loaded does not fail ingest: chunks still embed and persist, code-symbol graph nodes are unaffected, prose extraction is skipped, and a warning lands in `IngestResult.warnings`. The failure latches for the life of the server process, so the remedy is to make the checkpoint reachable and restart. Details: [`../OperatorGuide/60_graph_operations.md`](../OperatorGuide/60_graph_operations.md). The checkpoint is multilingual — corpus language is not a constraint on prose extraction, and `multilingual = true` does not change what the graph gets out of a non-English document.

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `false` | Master switch for the graph subsystem (entity extraction, PPR, communities, community/graph routes). `true` with the `gliner` *library* absent raises `ConfigError` at startup; a failed *checkpoint* load is not fatal (see above). LLM-backed enrichment (below) additionally needs `provider` set — both gates must be open (`enabled=true` AND `provider` set) for community summaries to be produced. |
| `provider` | `null` | Enrichment provider for **community summaries only**: one of `anthropic`, `openai`, `ollama`, `llama_cpp`, `claude_cli`. Typed relationship labels are *not* produced here — they come from the local prose extraction model, with no provider configured and no network access. `null` (default) disables enrichment entirely — no LLM call, preserving the air-gap guarantee; unlike `[hyde]`/`[rag_fusion]`, this field IS the enrichment enable gate (there is no separate `[graph].enrichment_enabled`). `claude_cli` sends each community's summary prompt to the `claude` program on standard input (tools disabled), on your Claude Code login; `claude` must be on `PATH`. `anthropic`, `openai` and `ollama` need their package (extras `hyde`, `openai-provider` and `ollama`): when it is missing and `[graph].enabled` is true, the server still starts, logs one WARNING with the install command, and graph enrichment stays off (communities are built without summaries) — unlike `[hyde]`/`[rag_fusion]`, which refuse to start. |
| `extraction_model` | `null` | Bare model name for the configured `provider` (e.g. `"claude-haiku-4-5-20251001"`, an Ollama tag, or a llama.cpp model name — the wizard writes the name shown by `llama cli -cl`, or, when that command is unavailable, a `.gguf` path relative to the cache directory it was scanned from) — never a `"provider:model"` string. Logs a WARNING once at build time if `provider` is set but this is empty, except for `claude_cli`, where a missing model means Claude Code's own default model and nothing is logged. |
| `llama_cpp_base_url` | `http://localhost:8080` | llama-server URL for graph enrichment; used only when `provider = "llama_cpp"`. |
| `ollama_base_url` | `http://localhost:11434` | Ollama server URL for graph enrichment; used only when `provider = "ollama"`. |
| `ollama_context_tokens` | unset | Context window (tokens) assumed for the Ollama server; used only when `provider = "ollama"`. Unset assumes 4096 and logs a startup WARNING; 8192 is a good start (≥1). |
| `extraction_timeout_seconds` | `30.0` | Per-request timeout (seconds) for enrichment LLM calls. |
| `extraction_rate_limit_rpm` | `60` | Per-minute rate limit for enrichment LLM calls; applies to `anthropic` and `claude_cli` (account quotas) — a call over the cap fails at once and that community keeps no summary. `openai`, `ollama` and `llama_cpp` are not throttled. |
| `extraction_token_budget` | `1024` | Max output tokens requested per enrichment LLM call. On `ollama` and `llama_cpp` the prompt is sized to the model's window minus this value, the answer ceiling of the call, so a higher value takes room from the community's entity names and passages and a lower one gives it back. |
| `backend_threshold_edges` | `10000` | Edge count above which in-memory traversal becomes latency-noticeable; crossing it logs a WARNING (≥1). |
| `leiden_resolution` | `1.0` | Leiden resolution; higher → more, smaller communities (>0). |
| `max_community_size` | `10` | Max entities per community before splitting (≥1). A community Leiden cannot split further stays larger (a WARNING says so). On `ollama` and `llama_cpp` the summary prompt lists the entity names first and the community's passages after them, all within the model's input room: of a community with more names than fit (about 420 code-symbol names at the assumed 4096 window, measured with this repository's own symbol names) only the first names that fit are sent, one WARNING per process says so, and the passages get what is left. Names that all fit are all sent, whatever they leave for the passages. Names that must be cut are held to half of the room when the community has passages, so the passages keep the other half (about half as many names as above); with no passage, or when the first name alone is larger than that half, they may take the whole room. A community of tens of thousands of names is cut to the room before it is counted, so the server never sees a request far longer than the room. |
| `community_summary_chunks` | `3` | MMR-selected representative chunks per community (≥1). |
| `max_global_candidates` | `100` | Cap on community chunks fed to the reranker in `global` mode (≥1). |
| `max_inspection_nodes` / `max_inspection_edges` | `5000` / `25000` | Ceilings on nodes/edges returned by `GET /graph/{collection}` (≥1). |
| `max_cross_collection_collections` | `8` | Most collection names one `GET /graph/cross-collection` (or MCP `get_graph_cross_collection`) call may name (≥2); more is refused with `422` / `validation_error`. |
| `gc_rebuild_communities` | `true` | Rebuild communities after graph GC removes nodes. |
| `gc_rebuild_cpu_priority` | `low` | Rebuild-thread CPU priority: `low`/`normal`/`high` (per-thread effect is Linux-only). |
| `synonym_threshold` | `0.85` | Cosine threshold for automatic synonym edges, in `(0.0, 1.0]`. |
| `alias_file` | `null` | TOML file of manual aliases (`"K8s" = "Kubernetes"`); missing/unreadable → WARNING, treated as unset. |
| `enrichment_auto` | `true` | Run synonym enrichment automatically after each ingest. |
| `ppr_damping` | `0.85` | Personalised PageRank damping, strictly in `(0.0, 1.0)`. |
| `ppr_top_entities` | `20` | Top-ranked entities returned by PPR before chunk lookup (≥1). |
| `naive_max_expansion_terms` | `20` | Cap on terms added by naive graph-mode query expansion (≥1). |
| `ner_confidence` | `0.5` | Minimum engine score for a span to become a node/mention, in `(0.0, 1.0]`. Raising this starves `relation_confidence` of candidates, since relations only reference spans that already cleared `ner_confidence`. |
| `relation_confidence` | `0.75` | Minimum engine score for a relation to become a typed edge, in `(0.0, 1.0]`. Only relations between spans that already cleared `ner_confidence` are candidates. |
| `device` | `cpu` | Torch device for the prose extraction engine: `auto` (CUDA if available, else `mps`, else CPU), `cpu`, `mps` or `cuda`. An explicit accelerator the host lacks steps down to CPU with a WARNING rather than failing. Its own `[graph]` setting — never inherited from `[database].device`. Defaults to `cpu`: the engine's guardrails are tuned for CPU, and an accelerator is allowed but unmeasured. Replaces the removed `[graph].providers` key (`serve` and `start` refuse a config file that still holds it; `archon-search wizard` drops it). |

Graph search modes (`naive`/`local`/`global`/`ppr`) are documented in [`65_graph_search.md`](./65_graph_search.md); operator-side graph management in [`../OperatorGuide/60_graph_operations.md`](../OperatorGuide/60_graph_operations.md).

### `[openai_shim]`

OpenAI-compatible API shim (G9). **Disabled by default** — when off, no `/v1` routes are registered.

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `false` | Master switch for `POST /v1/chat/completions` and `GET /v1/models`. |
| `inject_citations` | `true` | Append `[Source: {source_path}]` per chunk in the assistant reply. |
| `top_k` | unset | Optional integer ≥1: the shim's result count on both models. Unset, the shim returns `[database].top_k_return` results. Must not exceed `[search].top_k_max`, otherwise config load fails (also while the shim is disabled). A request's `top_k` is accepted and ignored. |

See [`85_openai_compatible_api.md`](./85_openai_compatible_api.md) for usage.

### `[telemetry]`

Opt-in local query telemetry. **Disabled by default.** Raw query text is never written to disk (structural guarantee).

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `false` | Master switch. |
| `retention_days` | `30` | Files older than this are pruned at startup and every 24h (≥1). |
| `log_dir` | `~/.archon-search/search-logs` | Output directory (non-empty). Ignored (replaced by `<data dir>/search-logs`) whenever `ARCHON_SEARCH_DATA_DIR` is set — the Docker image and a service installed by `archon-search install` always set it. |
| `hash_doc_ids` | `false` | HMAC-SHA256 `result_doc_ids` before write, severing the mapping to filesystem paths in shared logs. |
| `export_enabled` | `false` | Reserved. **Setting `true` is silently coerced to `false` with a warning** — remote export is not implemented in v1. |

Full telemetry surface: [`120_telemetry.md`](./120_telemetry.md) and [`../SecurityGuide/04_telemetry_privacy.md`](../SecurityGuide/04_telemetry_privacy.md).

### `[namespaces]`

Optional `string = string` mapping of raw token → namespace. Entries must be string key / string value pairs or `ConfigError` is raised. See [`150_multi_instance_setup.md`](./150_multi_instance_setup.md) and [`../SecurityGuide/03_authorization_and_acl.md`](../SecurityGuide/03_authorization_and_acl.md) for namespace semantics.

## Authentication

The API key is **not** stored in the TOML. The key manager (`archon_search/key_manager.py:load_or_generate_key`) resolves in this order:

1. **`ARCHON_SEARCH_API_KEY`** (highest priority) — a lowercase hex string of at least 32 characters. Any other non-empty value (uppercase, non-hex, shorter) makes the server **refuse to start** with a `ConfigError` that names the rule and never echoes the key.
2. **`ARCHON_SEARCH_KEY_FILE`** if set, otherwise `<data-dir>/.search.env` (`~/.archon-search/.search.env` by default). The first `ARCHON_SEARCH_API_KEY=` line is used; the loader forces the file mode to `600`. A key file that exists but cannot be read, is not valid UTF-8 text, or holds an invalid key, also refuses startup and is left untouched.
3. **Auto-generation** — on first start with no env var and no file, a 64-char hex token is generated, written atomically (mode `600`, never over an existing file), and used.

`[namespaces]` tokens must be at least 32 printable ASCII characters without whitespace, and a token may not equal the default key, or startup fails with a `ConfigError`. The default key is the only admin key (see [`../SecurityGuide/03_authorization_and_acl.md`](../SecurityGuide/03_authorization_and_acl.md)).

`archon-search key rotate` (or `POST /keys/rotate`) rotates the default key live without a restart; it returns `409` when `ARCHON_SEARCH_API_KEY` is set. Full key management, rotation, and multi-key workflows are in [`../SecurityGuide/02_authentication_and_keys.md`](../SecurityGuide/02_authentication_and_keys.md) and [`../OperatorGuide/70_key_management_and_rotation.md`](../OperatorGuide/70_key_management_and_rotation.md).

## Environment variables

Read at config load, key resolution, and by every lazy path accessor. All overrides take effect on the next `load_config` call.

| Variable | Effect | Default |
| --- | --- | --- |
| `ARCHON_SEARCH_CONFIG` | Path to `archon-search.toml`. | unset → `<data-dir>/archon-search.toml` |
| `ARCHON_SEARCH_API_KEY` | Bearer token; highest priority, bypasses the key file. | unset → key file or auto-generated |
| `ARCHON_SEARCH_KEY_FILE` | Path to the key file (absolute). Takes precedence over `ARCHON_SEARCH_DATA_DIR` for the key file. | unset → `<data-dir>/.search.env` |
| `ARCHON_SEARCH_HOST` | Bind-address override (env > TOML > default). Empty = not set. | unset → `[server].host` |
| `ARCHON_SEARCH_PORT` | Bind-port override; int `1–65535` or raises `ConfigError`. Empty = not set. | unset → `[server].port` |
| `ARCHON_SEARCH_DATA_DIR` | Relocate the whole runtime tree (DB, logs, telemetry, key file, jobs file, models). Must be absolute; empty raises `ConfigError`. Docker sets `/data`. When set it wins over the TOML for `[database].db_path`, `[logging].log_file` and `[telemetry].log_dir` (they become `<data dir>/search`, `<data dir>/logs/archon-search.log`, `<data dir>/search-logs`, silently, except that an explicit empty `log_file` stays empty): to keep any of the three outside the data dir, leave this variable unset. | unset → `~/.archon-search/` |
| `ARCHON_SEARCH_CONTAINER` | `"1"` attaches a stderr handler so `docker logs` captures output and makes `serve` bind `0.0.0.0` instead of `127.0.0.1`. Docker sets `1`. | unset → no stderr handler, loopback bind |
| `HF_HUB_OFFLINE` | huggingface_hub's own offline switch, honoured by the model store (`archon_search/model_store.py`): with `1`, `on`, `yes` or `true` (any case) a model snapshot missing from `<data-dir>/models` is an error instead of a download. Embedder and reranker weights live in that directory in the Hugging Face hub layout (`models--<org>--<name>/snapshots/<revision>/`). | unset → missing models are downloaded |

`ARCHON_SEARCH_DATA_DIR` also relocates the TOML config file: without `ARCHON_SEARCH_CONFIG` it is `<data-dir>/archon-search.toml`, so on a mounted data volume the config lives on that volume too. `ARCHON_SEARCH_CONFIG` takes precedence and can point anywhere, inside or outside the data dir.

## Related documents

- [`00_index.md`](./00_index.md) — UserManual table of contents.
- [`20_wizard.md`](./20_wizard.md) — the interactive setup wizard that writes this file.
- [`40_running_the_server.md`](./40_running_the_server.md) — applying config changes.
- [`60_searching.md`](./60_searching.md) — HyDE, RAG Fusion, and routing tuning.
- [`65_graph_search.md`](./65_graph_search.md) — graph search modes and `[graph]` tuning.
- [`120_telemetry.md`](./120_telemetry.md) — telemetry in detail.
- [`140_running_with_docker.md`](./140_running_with_docker.md) — Docker env-var matrix and persistence layout.
- [`160_troubleshooting.md`](./160_troubleshooting.md) — config load errors.
- [`../OperatorGuide/50_maintenance_and_jobs.md`](../OperatorGuide/50_maintenance_and_jobs.md) — running maintenance passes.
- [`../SecurityGuide/02_authentication_and_keys.md`](../SecurityGuide/02_authentication_and_keys.md) — key lifecycle and rotation.
- [`../Architecture/600_api_reference_or_public_interface.md`](../Architecture/600_api_reference_or_public_interface.md) — REST + MCP + CLI reference (`GET /openapi.json` is authoritative for HTTP).
