# archon-search

**A hybrid search server for your own machine — vector + full-text + reranking + routing across collections, with no external service to trust with your data by default.**

- **PyPI**: https://pypi.org/project/archon-search/
- **GitHub**: https://github.com/user538295/archon-search

Point it at a directory, ask it a question, get back ranked chunks with source paths:

```bash
curl -X POST http://127.0.0.1:8765/search \
  -H "Authorization: Bearer $ARCHON_SEARCH_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"collection": "docs", "query": "how does the router work?"}'
```

```json
{
  "results": [
    {
      "doc_id": "docs/routing.md",
      "chunk_id": "docs/routing.md#3",
      "text": "The router scores each collection's centroid against the query embedding...",
      "score": 0.84,
      "source_path": "/Users/you/project/docs/routing.md",
      "collection": "docs"
    }
  ],
  "acl_filtered": false
}
```

No cloud call happened to produce that by default — the index, the embeddings, and the reranker all run on the box you started `archon-search` on. (HyDE, RAG Fusion, LLM graph enrichment and collection descriptions, all opt-in, are the exception: each calls out to an LLM provider you choose — a local Ollama or llama.cpp server keeps the text on your machine — see [Features](#features).)

## What it's made of

- **LanceDB** as the local vector store — an embedded file format, not a service you have to run alongside it.
- **PyTorch** for dense embeddings and reranking — no GPU required to get started; an NVIDIA or Apple GPU is used when present.
- **A cross-encoder reranker** — first-stage recall from vector + FTS, second-stage precision from the reranker, RRF-fused.
- **A multi-collection router** — one query, many collections; the router scores each collection's centroid and picks which ones actually get searched instead of fanning out to all of them.
- **FastAPI** for the REST control plane, contracted via OpenAPI 3.x — `GET /openapi.json` is the source of truth, not this file.
- **An MCP endpoint** — the same tools your HTTP client uses, exposed to MCP clients (Claude Code, etc.) over the same auth.

It's one process. It persists everything under `~/.archon-search/`. There's no separate vector DB to stand up, no message queue, no second auth system for the MCP side.

## Features

**Search that gets smarter about the query, not just the index:**

- **Vague or short queries under-retrieve with plain vector search.** `hyde=true` on `/search` generates a hypothetical answer and embeds *that* instead of the raw query — closes the gap between "what you typed" and "what the answer looks like." (`archon-search[hyde]`, needs an LLM provider: Anthropic — the default, included in the `hyde` extra — or Ollama (`archon-search[ollama]`, plus a running Ollama server), OpenAI (`archon-search[openai-provider]`), `claude_cli` — uses Claude Code's own login, no extra install and no API key — or `llama_cpp` — a local llama-server instance, no extra install and no API key; use a small, direct-response instruct model, not a reasoning model, or the entire token budget goes to hidden chain-of-thought and HyDE/RAG Fusion fall back to plain search, logging one WARNING per process)
- **One query rarely covers what a broad question needs.** `rag_fusion=true` decomposes the query into sub-queries, searches all of them in parallel, and fuses the results with a second RRF pass. Mutually exclusive with HyDE — pick the one that fits the query shape. (`archon-search[rag_fusion]`, same provider options and extras as HyDE above)
- **Centroids alone can't tell two similar collections apart.** With `[description].enabled = true` (off by default) an LLM writes a one-line description of each collection from sampled chunk excerpts — on every ingest that changes a collection enough, or on demand with `archon-search collection describe` — and `routing_strategy = "hybrid"` blends its embedding into routing. Set or clear one by hand with `collection set-description` / `clear-description`; a manual description is never overwritten. See [Collection descriptions](Documentation/UserManual/50_ingestion_and_collections.md#collection-descriptions).
- **Non-English corpora get silently penalized by English-tuned defaults.** Per-chunk language is detected with fastText at ingest time, and `filters.language` lets you scope a query to it.
- **Different collections need different embedding models** (code vs. prose, different languages) — `active_embedding_model` is set per collection and enforced through ingest, search, and sync; a mismatch raises loud, not silent.

**Retrieval that understands what it's indexing, not just text blobs:**

- **Code search on line-blind chunks returns half a function.** Code files get tree-sitter-aware chunking that keeps function/class boundaries intact instead of cutting on line count.
- **A hit with no location context means opening the file to find your answer.** Headings, section paths, and page numbers get extracted and attached to each chunk at ingest.
- **"Search everything" isn't the same as "search the right thing."** `filters` on `/search` narrow by file type, source-path prefix or glob, and `indexed_after`/`indexed_before` — before the query ever reaches the reranker.
- **A ranked list without a reason is a black box you can't debug.** `/explain` returns the full pipeline trace — vector score, FTS score, rerank score, routing decision — per candidate, with per-stage timings.

**Operations that don't need someone awake at 3am:**

- **API keys that never rotate are a liability, and rotating them without downtime is normally its own project.** `POST /keys/rotate` swaps in a new key while the old one stays valid through a configurable grace period.
- **A crashed backup script means you find out about data loss when you need the backup.** A background loop exports and rotates backups on a schedule — no cron job to babysit.
- **Schema changes usually mean a forced re-ingest.** Migrations run through a versioned `MigrationSpec` registry with documented rollback rules — existing collections migrate in place.
- **FTS index rebuilds that scale with corpus size make maintenance windows scale with corpus size too.** `optimize_fts()` is incremental — it updates what changed, not what already existed.
- **"Works on my machine" isn't a deployment story.** CPU and NVIDIA GPU images are published to GHCR; the tiered install wizard (`minimal` / `balanced` / `max`) picks embedding + reranker models that fit your disk budget instead of downloading everything.

## Installation

```bash
# pip
pip install archon-search
archon-search wizard

# uv (installs the CLI into an isolated managed environment)
uv tool install archon-search
archon-search wizard
```

`archon-search wizard` does the rest: pick a profile (`minimal`, `balanced`, or `max`), it pulls the matching embedding and reranker models and registers the server as a background service. Full profile comparison, flags, and disk-space requirements: [Documentation/UserManual/10_installation.md](Documentation/UserManual/10_installation.md).

Prefer a checkout over a package? Clone and sync:

```bash
git clone https://github.com/user538295/archon-search.git
cd archon-search
uv sync --dev
```

## Uninstall

Stop and unregister the service first, while the CLI is still on disk:

```bash
archon-search uninstall
```

Add `--delete-db` if you also want the search database gone — that's irreversible, it removes every indexed chunk:

```bash
archon-search uninstall --delete-db
```

Then remove the package itself:

```bash
# pip
pip uninstall archon-search

# uv tool
uv tool uninstall archon-search

# checkout / dev install — delete the cloned directory
```

Neither step touches your data. `uninstall` only stops and unregisters the OS service; removing the package only removes the CLI binary. If you want a clean wipe, these paths are still on disk and need manual deletion (shown for the default data dir; with `ARCHON_SEARCH_DATA_DIR` set they live under that dir instead, and `ARCHON_SEARCH_CONFIG`, when set, names the config):

| Path | Contents |
|------|----------|
| `~/.archon-search/archon-search.toml` | Server config |
| `~/.archon-search/.search.env` | API key |
| `~/.archon-search/search/` | LanceDB vector store and FTS index |
| `~/.archon-search/logs/` | Server logs |
| `~/.archon-search/models/` | Downloaded model weights: the embedding/reranker models (PyTorch weights from Hugging Face), the fastText language-ID model (`multilingual` extra), the GLiNER graph model (`graph` extra) |
| `~/.archon-search/search-logs/` | Telemetry JSONL (only if telemetry was enabled) |

Or skip the table and remove all of it in one shot:

```bash
rm -rf ~/.archon-search/
```

That also removes the embedding/reranker weights downloaded into `~/.archon-search/models/`; nothing else holds model weights.

## Quick start

Start the server in the foreground:

```bash
archon-search serve
```

That runs the FastAPI app on the configured host/port — natively `serve` binds `127.0.0.1:8765` (loopback only), the same as the library default used when embedding `SearchConfig` directly. Inside the container (`ARCHON_SEARCH_CONTAINER=1`, set by the image) it binds `0.0.0.0:8765` so the published port is reachable. Set `[server].host` (or `ARCHON_SEARCH_HOST`) to bind anything else; binding all interfaces makes the server reachable from other machines on the network the moment it starts, so put a reverse proxy in front of it (see [Docker](#running-with-docker)) before exposing it past loopback. It blocks until you stop it (Ctrl-C). For a background service managed by launchd/systemd, use `archon-search wizard` instead — see [Installation](#installation).

Once it's up:

- `GET /health` — unauthenticated liveness probe
- `GET /ready` — unauthenticated readiness probe
- `GET /openapi.json` — machine-readable OpenAPI schema (needs a Bearer token unless `[server].docs_enabled = true`)
- `GET /docs` — interactive Swagger UI (only when `[server].docs_enabled = true`; off by default)

Then hit `/search` as shown at the top of this file.

## Running with Docker

Two images, CPU (`:latest`) and NVIDIA GPU (`:gpu`). Both run the foreground `archon-search serve` subcommand, bind to `0.0.0.0:8765`, persist everything under `/data`, and write logs to stderr so `docker logs` actually shows something.

Kick the tires — ephemeral, the key regenerates on every start, nothing persists:

```bash
docker run --rm -p 127.0.0.1:8765:8765 ghcr.io/user538295/archon-search:latest
```

`/health` answers `200` first, but `/ready` answers `503` until storage is connected and the startup model warm-up, the background model validation and the startup sync finish, so poll `/ready` before sending traffic — see [the `docker run` quickstart's smoke test](Documentation/UserManual/140_running_with_docker.md#docker-run-quickstart).

Run it for real — pin the key, pin the volume:

```bash
docker run -d \
  --name archon-search \
  -e ARCHON_SEARCH_API_KEY=$ARCHON_SEARCH_API_KEY \
  -v archon-search-data:/data \
  -p 127.0.0.1:8765:8765 \
  ghcr.io/user538295/archon-search:latest
```

**Skip the volume or the env var and every restart mints a new key** — every token you handed out stops working, silently. Mount a volume so the key persists at `/data/.search.env`, or pass `ARCHON_SEARCH_API_KEY` explicitly. Pick one; don't rely on neither.

Want a dev/test/prod stack with isolated volumes instead of one container? [`docker-compose.yml`](docker-compose.yml) and [`.env.example`](.env.example) have it. Full operator guide — compose stack, image variants, env-var reference, persistence layout: [Documentation/UserManual/140_running_with_docker.md](Documentation/UserManual/140_running_with_docker.md).

**LanceDB is single-writer.** Mount the same data volume into two running containers and the on-disk state is undefined — don't do that.

**The container speaks plaintext HTTP, nothing else.** `-p 8765:8765` would publish it on every host interface, so the examples above (and the compose stack, which publishes `127.0.0.1:<port>:8765`) bind loopback only. Put a reverse proxy (nginx, Caddy, Traefik) in front of it, or add an explicit bind address, before you expose it past loopback. `ARCHON_SEARCH_API_KEY` must be at least 32 lowercase hex characters (`python3 -c "import secrets; print(secrets.token_hex(32))"`).

## Authentication

Every endpoint requires a `Bearer` token in the `Authorization` header, except `GET /health` (which returns only `{"status": "running"}`) and `GET /ready`. `GET /docs`, `GET /redoc` and `GET /openapi.json` do not exist or need a token unless you set `[server].docs_enabled = true`, which serves all three without authentication. One route has a second, narrower credential — the HTML graph viewer `GET /graph/{collection}/view` also accepts a 60-second `?view_token=` that you mint with `POST /graph/{collection}/view-token` (your API key itself never goes in a URL; the old `?token=` form was removed). The default key, or a managed key created with `admin: true`, is the admin key: `POST /keys/rotate`, `/sync`, `/backup/trigger`, `/maintenance/trigger`, `POST /collections/`, `/telemetry/*` and `DELETE /collections/{name}` of a folder in `[collections].collections` answer `403` to a namespace key or a `[namespaces]` token. The key must be at least 32 lowercase hex characters (`ARCHON_SEARCH_API_KEY`) and `[namespaces]` tokens at least 32 printable characters, or the server refuses to start (`archon_search/server/middleware_auth.py`, `key_manager.py`, `config.py`, `archon_search/services/authz.py`). An admin key can also delete a single document in any namespace's collection; its searches, ingests and other collection actions stay in its own namespace. A non-admin key can ingest by path only after the operator sets `[ingest].allowed_roots` — see the [user manual](Documentation/UserManual/50_ingestion_and_collections.md#letting-a-team-key-ingest-by-path).

First start auto-generates a key and writes it to `~/.archon-search/.search.env` at `600`. Running in Docker, CI, or across multiple hosts? Set `ARCHON_SEARCH_API_KEY` — it wins over the file every time. Need the key read from somewhere else? Set `ARCHON_SEARCH_KEY_FILE`. Need the whole runtime tree — index, logs, key file, jobs file, the downloaded model weights, ingest history — under one root instead of `~/.archon-search/`? Set `ARCHON_SEARCH_DATA_DIR` (the Docker image already does this for you, pointing it at `/data`). The embedding/reranker weights follow it into `<ARCHON_SEARCH_DATA_DIR>/models` (`/data/models` in the Docker image).

## Configuration

Everything server-side lives in one file: `~/.archon-search/archon-search.toml` (`$ARCHON_SEARCH_DATA_DIR/archon-search.toml` when that is set; `ARCHON_SEARCH_CONFIG` overrides both).

- `[database]` — `db_path`, `embedding_model`, `chunk_size`, `top_k_return`, model paths, per-collection embedder pool sizing (`embedder_cache_size`, default `3`; `eager_load_embedders`, default `false` — startup always pre-warms `embedding_model` and the reranker cross-encoder; setting it `true` extends that to every distinct per-collection model)
- `[search]` — multi-collection fan-out bounds (`max_fanout`, `fanout_leg_trim`, `fanout_timeout_seconds`) and request ceilings (`top_k_max`, `context_window_max`)
- `[routing]` — `routing_shortlist_size`, `routing_confidence_threshold`, routing strategy
- `[collections]` — `pinned_collections`, static collection definitions, watcher settings
- `[telemetry]` — opt-in local query logging, covered below

The full annotated reference — every key, every default — is `archon-search.toml.example`. This section is the map, not the territory.

## REST API

`GET /openapi.json` is the contract — endpoint shapes, request/response types, error codes, all of it. This README is not. With `[server].docs_enabled = true`, `GET /docs` serves the same thing as an interactive explorer.

Breaking changes to REST or MCP land in [`BREAKING.md`](BREAKING.md), not buried in a changelog entry.

## MCP tools

Your MCP client gets the same server your HTTP client does — same auth, same data, no separate integration to build. 28 tools always register; the 4 key-management tools join whenever `mcp.create_app` gets a key store, which the shipped server always passes — 32 total (`archon_search/server/mcp.py`):

- `search` — hybrid vector + FTS search; returns `{"results": [...], "acl_filtered": bool}`
- `search_with_context` — hybrid search over one collection, each hit with its adjacent chunks (mirrors `POST /search-with-context` and `archon-search search-with-context`)
- `explain` — per-stage retrieval/reranking trace plus routing decision (mirrors `POST /explain` and `archon-search explain`)
- `route` — pick the collections to search for a query: pinned names, routable names and a `pre_context` block for a decomposing model (mirrors `POST /route` and `archon-search route`)
- `ingest_file` — index a single file on the server into a collection and wait for it (`collection` is required; mirrors `POST /ingest` and `archon-search ingest`)
- `ingest_directory` — recursively index a directory, optionally narrowed by `glob_pattern`, with progress and one result per file
- `ingest_documents` — add prepared text (`text` and `source_path` per document) to a collection, with no file behind it on the server (mirrors the `documents` input of `POST /ingest`)
- `list_collections` — the collections of your namespace with path, status, counts and whether each is searchable (mirrors `GET /collections/`)
- `get_collection_meta` — every detail of one collection, the same fields as `GET /collections/{name}`
- `list_documents` — the documents of one collection, ordered by path, with the total and a next-page marker (mirrors `GET /collections/{name}/documents` and `archon-search document list`)
- `list_expiring_documents` — the files of one collection that are overdue or expire within a window, soonest first (mirrors `GET /collections/{name}/expiring` and `archon-search document expiring`)
- `delete_document` — remove one document from a collection's search index by `collection` and `doc_id`; the file on disk is kept, and an admin key reaches every namespace (mirrors `DELETE /collections/{name}/documents/{doc_id}` and `archon-search document delete`)
- `add_collection` — add a folder on the server as a collection by `path` (optional `embedding_model`) and get the ingest job to follow with `get_job`; needs an admin key (mirrors `POST /collections/` and `archon-search collection add`)
- `delete_collection` — remove a collection from the index and the server's folder list by `collection`, keeping the files on disk; a listed folder needs an admin key (mirrors `DELETE /collections/{name}` and `archon-search collection remove`)
- `reindex_collection` — rebuild a collection's search data and get the job to follow with `get_job` or stop with `cancel_job` (mirrors `POST /collections/{name}/reindex` and `archon-search collection reindex`)
- `reindex_metadata` — refresh the file details stored for a collection (optional `dry_run` preview, `normalize_timestamps`) and get the job to follow with `get_job` (mirrors `POST /collections/{name}/reindex-metadata` and `archon-search collection reindex-metadata`)
- `update_collection` — change a collection's embedding model and/or default expiry (mirrors `PATCH /collections/{name}` and `archon-search collection update <name> [--model <model>] [--default-ttl <seconds> | --no-default-ttl]`)
- `set_collection_description` / `clear_collection_description` — set a collection's description by hand or clear it; open to the key whose namespace owns the collection, admin or not (mirrors `PUT` / `DELETE /collections/{name}/description`)
- `export_collection` / `import_collection` — archive a collection out or restore it
- `list_jobs` / `get_job` — list the caller's jobs (filter by `status`, `kind`, `source`; page with `cursor`) or read one by `job_id`; poll `get_job` until a terminal status, then read `result` or `error` (mirrors `GET /jobs`, `GET /jobs/{job_id}` and `archon-search jobs list` / `jobs show`)
- `resume_job` / `cancel_job` — restart a `FAILED` export, import or migration job, or stop a job, by `job_id` (mirrors `POST /jobs/{job_id}/resume`, `DELETE /jobs/{job_id}` and `archon-search jobs resume` / `jobs cancel`); both return the job, so poll `get_job` afterwards
- `get_graph` — entity-graph summary for one collection (nodes, edges, top entities by salience)
- `get_graph_cross_collection` — merged entity graph across 2+ collections
- `graph_impact` — blast-radius caller/callee analysis for a code symbol
- `create_key` / `list_keys` / `revoke_key` / `rotate_key` — API key lifecycle, mirroring the REST `/keys` endpoints (always registered on the shipped server)

A session (`Mcp-Session-Id`) is bound to the credential that created it: another key, the admin key or a rotated key gets `404` for it. `ingest_directory`, `ingest_documents` and `list_collections` return a list on success and an `{"error", "code"}` object on failure, and their advertised `outputSchema` says so (a union of the two; see [`BREAKING.md`](BREAKING.md)). A client that drops a `search`, `search_with_context` or `explain` call cancels the provider call behind it.

## Telemetry (opt-in)

Off by default (`enabled = false`), and it stays off until you flip it. Flip it, and every `search`, `search_with_context`, `search_multi`, `POST /route`, and `/explain` call appends one JSONL line to a daily file under `~/.archon-search/search-logs/`. It never leaves the machine — no export, no phone-home, no exceptions.

### Enabling

```toml
# ~/.archon-search/archon-search.toml
[telemetry]
enabled = true
retention_days = 30          # files older than this are deleted at startup and every 24h
log_dir = "~/.archon-search/search-logs"   # ignored while ARCHON_SEARCH_DATA_DIR is set (then <data dir>/search-logs)
hash_doc_ids = false         # set true to HMAC-SHA256 result_doc_ids before writing to JSONL
```

### What is logged

`query_id` (random UUID), `timestamp` (UTC), `endpoint`, `latency_ms`, `status`, plus whatever's specific to the call — `collection`/`result_count`/`result_doc_ids` for retrieval, `collections`/`decomposer_invoked` for routing. Errors add one more field, `error_kind`, from a closed set: `empty_query | slot_out_of_range | timeout | internal_error | validation_error | other`.

### What is never logged

**The raw query string, never.** Not a policy — a structural guarantee: the factory methods that build telemetry entries have no `query` parameter to pass one in. Exception messages don't make it in either; only the coarse `error_kind` string does.

### The catch: doc_ids leak paths

doc_ids may reveal filesystem paths: `result_doc_ids` comes straight from the file path on disk — `/Users/<name>/Documents/<project>/<file>.md`. Turn telemetry on and those paths, username included, sit in your log files. Set `hash_doc_ids = true` and every `doc_id` gets HMAC-SHA256'd before it's written, opaque to anyone without the salt file at `~/.archon-search/.telemetry-salt`. Decide if that's worth doing before you turn telemetry on, not after.

### `export_enabled` does nothing yet

It's reserved for a future release. Set it to `true` today and the config loader logs a warning and quietly coerces it back to `false` (`archon_search/config.py`). Nothing gets transmitted in v1 — there's no code path that would.

### Telemetry read-back API

Both endpoints return `{"enabled": false}` when telemetry is disabled.

#### `GET /telemetry/stats`

Aggregated query statistics over an optional time window.

| Parameter | Type | Description |
|-----------|------|-------------|
| `since` | YYYY-MM-DD | Start date (inclusive, optional) |
| `until` | YYYY-MM-DD | End date (inclusive, optional) |

Response shape summary:

```json
{
  "schema_version": 1,
  "enabled": true,
  "total_queries": 42,
  "success_rate": 0.95,
  "latency_ms": {"p50": 120, "p95": 380},
  "by_endpoint": {"search": 30, "route": 12},
  "by_collection": {"docs": 25, "code": 17},
  "error_breakdown": {"timeout": 2, "internal_error": 0}
}
```

`success_rate` is `null` when no queries exist in the window.

#### `GET /telemetry/entries`

Paginated raw log entries.

| Parameter | Type | Description |
|-----------|------|-------------|
| `since` | YYYY-MM-DD | Start date (optional) |
| `until` | YYYY-MM-DD | End date (optional) |
| `collection` | string | Filter by collection name (optional) |
| `endpoint` | string | Filter by endpoint (optional) |
| `status` | string | Filter by status (optional) |
| `error_kind` | string | Filter by error kind (optional) |
| `offset` | int | Pagination offset, default 0 |
| `limit` | int | Page size, 1–200, default 50 |

Response includes `entries`, `next_offset`, and `total_in_window`. Clients should continue calling with the returned `next_offset` until `entries` is empty (equivalently, until `next_offset >= total_in_window`).

## Evaluation harness

"Retrieval quality didn't regress" is a claim, not a feeling — `tests/eval/` is what backs it: a synthetic corpus, query/label fixtures, deterministic eval backends, committed thresholds, a measured baseline. It's the sanctioned gate for any change touching retrieval, reranking, routing, or latency.

```bash
uv run pytest -m eval --thresholds-path tests/eval/thresholds.toml tests/eval/test_eval_suite.py
```

The backends are **deterministic** — corpus-aware but label-blind, so metrics hold steady across runs without loading real model weights. Latency p50/p95 is a **regression guard, not a production SLA** — it tells you if this change got slower than the last one, not what to expect in prod.

Current baseline (recall@k, MRR, nDCG@k, reranker lift, routing accuracy, latency percentiles): [`tests/eval/baselines/baseline.md`](tests/eval/baselines/baseline.md), machine-readable twin at `tests/eval/baselines/baseline.json`. Changing a threshold or a fixture? Read [`tests/eval/README.md`](tests/eval/README.md) first — it's the maintenance guide and the waiver policy, not optional reading.

## Development

```bash
git clone https://github.com/user538295/archon-search.git
cd archon-search
uv sync --dev
uv run pytest
```

## License

MIT — see [LICENSE](LICENSE).
