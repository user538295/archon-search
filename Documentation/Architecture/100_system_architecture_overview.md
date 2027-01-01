**Purpose**: Give a medior engineer a load-bearing mental model of `archon-search` end to end.
**Audience**: Engineers onboarding to `archon-search`; reviewers of cross-cutting changes.
**Status**: Draft
**Last reviewed**: 2026-11-08
**Next review**: 2027-02-08

# System Architecture Overview

`archon-search` is a single-process, local-first hybrid retrieval server. It indexes on-disk corpora into a LanceDB store, serves search over a FastAPI HTTP control plane and an MCP endpoint (both share a Bearer-token middleware), and keeps the index in sync with the filesystem via a watchdog observer. All runtime state lives under `~/.archon-search/` by default; `ARCHON_SEARCH_DATA_DIR` relocates the entire tree to a single root (used by the Docker image to put everything under `/data`). Lazy path accessors in `paths.py`, `key_manager.py`, `jobs/model.py`, `language_detector.py`, and `cli/ingest.py` all read this env var on every call, so the relocation is consistent across modules.

## Principles

1. **Layered pipeline, single orchestrator.** Ingest and query flow through a fixed sequence of stages owned by `SearchPipeline`; modules below it are replaceable, modules above only depend on the pipeline. The adapters above it (REST routes, MCP tools, the OpenAI shim) share the transport-free `archon_search/services/` layer, which imports no web framework and nothing from `server/` or `cli/` ([ADR 20](../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md), enforced by `tests/test_layer_import_boundary.py`).
2. **Two-stage retrieval is non-negotiable.** Every query is `(vector + FTS) hybrid retrieval -> cross-encoder rerank`. The rerank stage is part of the contract, not an optimisation.
3. **One auth boundary, two transports.** REST and MCP share `APIKeyMiddleware`. Exempt paths are `/health` and `/ready` (`_EXEMPT_PATHS` in `server/middleware_auth.py`); `/docs`, `/openapi.json` and `/redoc` are exempt only when `[server].docs_enabled = true`.
4. **Filesystem is source of truth.** Corpora on disk drive the index, not the other way around. Watchers + the sync engine reconcile drift.
5. **State is local, opt-in, and inspectable.** LanceDB, the JSON job store, the API-key file, and telemetry JSONL all live under `~/.archon-search/`. Nothing leaves the host by default.

## C4 Level 1: System Context

```mermaid
graph TD
    HTTP[HTTP clients<br/>curl, scripts, CLI tools]
    MCP[MCP clients<br/>LLM agents, IDE tools]
    FS[On-disk corpora<br/>Markdown, PDF, source code]
    OP[Operator<br/>archon-search CLI]

    AS[archon-search server<br/>FastAPI + FastMCP, single process<br/>+ recycled docling parse-worker child process]

    HOME[~/.archon-search/<br/>LanceDB, jobs file,<br/>.search.env, telemetry logs]
    MODELS[PyTorch embedder + reranker<br/>model cache<br/>HuggingFace hub layout<br/>under ~/.archon-search/models]

    HTTP -->|Bearer auth, REST| AS
    MCP -->|Bearer auth, MCP HTTP| AS
    OP -->|spawns / queries| AS
    AS <-->|read + watch| FS
    AS <-->|read/write| HOME
    AS -->|loads weights| MODELS
```

External actors are HTTP clients, MCP clients, the operator using the CLI, and the local filesystem. The single server process is the only thing that touches LanceDB and model weights.

## C4 Level 2: Container View

```mermaid
graph TD
    subgraph proc[archon-search process]
        CLI[CLI entrypoint<br/>archon_search.cli.main]
        APP[FastAPI app<br/>server.app.create_app]
        AUTH[APIKeyMiddleware<br/>server.middleware_auth]
        PIPE[SearchPipeline<br/>pipeline.py]
        ROUTER[MultiCollectionRouter<br/>router.py]
        WATCH[WatcherManager<br/>watcher.py]
        SYNC[SearchCollectionSync<br/>sync.py]
        JOBS[JobStore<br/>jobs/store.py]
        TEL[TelemetryWriter + Pruner<br/>telemetry/]
        KEY[key_manager.py]
    end

    LANCE[(LanceDB<br/>~/.archon-search/search)]
    KEYFILE[(~/.archon-search/.search.env<br/>mode 600)]
    JOBSFILE[(~/.archon-search/<br/>archon-search-jobs.json)]
    LOGS[(~/.archon-search/<br/>search-logs/*.jsonl)]
    CORPUS[(On-disk corpora)]
    MODELS[PyTorch embedder + cross-encoder<br/>weights]

    CLI -->|spawns| APP
    APP --> AUTH
    APP --> PIPE
    APP --> JOBS
    APP --> WATCH
    APP --> TEL
    PIPE -->|vector + FTS| LANCE
    PIPE -->|embed / rerank| MODELS
    WATCH -->|on_change| SYNC
    SYNC --> PIPE
    SYNC <-->|scan + read| CORPUS
    JOBS <--> JOBSFILE
    KEY -->|load_or_generate_key<br/>at startup| APP
    KEY <--> KEYFILE
    TEL --> LOGS
```

The CLI starts the process; `create_app` wires `SearchPipeline`, `JobStore`, telemetry, and middleware together. The API key is loaded by `load_or_generate_key()` at startup and passed into `APIKeyMiddleware` as a constructor argument (the middleware does not import `key_manager` itself). `MultiCollectionRouter` is not a client of the server: its caller reads the collection metadata and passes it in. **D9** — the FastMCP HTTP app built by `create_mcp_http_app` (in `server/mcp.py`) is now mounted at `/mcp` on the same FastAPI app, on the same uvicorn process and port (8765 default), inside the `create_app` lifespan via `app.mount("/mcp", create_mcp_http_app(...))`. There is no second uvicorn instance and no second port — REST and MCP share one event loop. The mount is gated on `config.mcp.enabled` (default `true`); when `false`, `/mcp` is never mounted. The watcher feeds change events to `SearchCollectionSync`, which drives the pipeline.

## C4 Level 3: Component View — Retrieval Pipeline

```mermaid
flowchart LR
    Q[Query string]
    P[parser.py<br/>DocumentParser]
    C[chunker.py<br/>DocumentChunker]
    E[embedder.py<br/>Embedder / ModelEmbedder]
    S[store.py<br/>SearchStore<br/>vector + FTS hybrid]
    R[reranker.py<br/>Reranker / ModelReranker]
    PL[pipeline.py<br/>SearchPipeline]

    LD[language_detector.py<br/>LanguageDetector]

    subgraph ingest[Ingest path]
      P --> LD --> C --> E --> S
    end

    subgraph query[Query path]
      Q --> E2[Embedder.embed_one]
      E2 --> SH[SearchStore.hybrid_search_with_trace<br/>RRF over vector + FTS]
      SH --> ACL[acl.apply_acl_filter]
      ACL --> R2[Reranker.rerank_candidates<br/>cross-encoder, top_k or top_k_return]
      R2 --> OUT[SearchResult list]
    end

    PL -.orchestrates.-> ingest
    PL -.orchestrates.-> query
```

A re-read (reindex, folder sync, watcher; `reread=True`) keeps the file's scopes and expiry date, see [Reindex semantics](130_data_architecture_and_persistence.md#reindex-semantics). `SearchPipeline.ingest_file` runs `parser -> language_detector -> chunker -> embedder -> store`, assigning sequential chunk IDs, detecting document language (C2, when `config.multilingual=True`), and propagating ACLs and language tags to all chunks. **E1a** — when `graph.enabled = true`, `ingest_file` also calls a post-ingest extraction hook: `GraphExtractor.extract(chunks) -> GraphExtractionResult` (prose NER/RelEx + code-symbol paths). The prose path delegates to `ProseExtractionBackend` (`archon_search/prose_extraction_backend.py`), a lazily-loaded, one-per-process `gliner.GLiNER` checkpoint — `knowledgator/gliner-relex-multi-v1.0`, pinned by revision in `paths.py` — whose `load()` and `inference()` both run off the event loop via `asyncio.to_thread`; the checkpoint is multilingual, so corpus language is not a constraint. It returns entity spans *and* directed relations in one pass, so typed edges (`uses`, `implements`, `depends_on`, …) are produced locally with no LLM provider and no network beyond the first model fetch, merged additively alongside the `related_to` co-occurrence edges. Code-symbol chunks never reach the prose engine. A model-artifact load failure degrades this document to code-symbol-only extraction with a sanitized warning — it never fails the ingest. Followed by `GraphStore.writeGraph(collection, result)` to persist nodes and edges to the `_archon_graph_{col}_nodes` / `_archon_graph_{col}_edges` LanceDB tables. **E2f** — after `write_graph()` completes, `ingest_file` calls `on_synonym_edges_written(collection, ns)` (when not None and `config.graph.enrichment_auto = true`), which triggers `MaintenanceLoop.schedule_synonym_enrichment()`. The synonym enrichment background job: reads all entity nodes, compares pre-stored entity name embeddings with all-pairs Python cosine similarity within entity-type groups (no ANN index), and writes `synonym_of` edges above `config.graph.synonym_threshold` (default 0.85). `AliasLoader` reads a TOML alias file (if `config.graph.alias_file` is set) and produces manual `synonym_of` edges with `extraction_method="manual"`, which are written first; their entity-ID pairs are passed as a `skip_pairs` set to `SynonymDetector` so alias-covered pairs are excluded from cosine comparison. A missing or unreadable alias file logs a WARNING and does not abort enrichment. Synonym enrichment failure is caught, logged as WARNING, and never propagates to the ingest response. `SearchPipeline.search` runs `embedder -> store.hybrid_search_with_trace -> acl filter -> reranker`. **E1a** — when `graph_mode="naive"`, `search` and `search_many` call a pre-search expansion hook before embedding: `GraphExpander.expand(query)` matches query n-grams against graph nodes and appends first-degree neighbour entity names to the query; because `get_neighbours()` is type-agnostic, synonym edges are traversed automatically — a search for "K8s" surfaces content from the "Kubernetes" node without query rewriting; `SearchPipelineResult.graph_expansion_applied` reports whether expansion contributed terms. **E1b** — community detection is a separate, explicit operator step: `archon-search graph build-communities <collection>` (via `CommunityBuilder`) clusters the entity graph using the Leiden algorithm (`leidenalg`/`igraph`), persists communities to `_archon_graph_{col}_communities`, and selects MMR chunk representatives per community; **E2f** — `CommunityBuilder` uses all edges including synonym edges (already type-agnostic), so synonym-linked entities naturally land in the same community. At query time, when `graph_mode="local"`, the pipeline resolves query entities via n-gram matching, looks up their community memberships, fetches `representative_chunk_ids[]` from those communities, and merges them with hybrid search candidates before reranking; when `graph_mode="global"`, all community representative chunks are fetched across the collection, capped at `max_global_candidates`, and reranked. When `graph_mode="local"`, the pipeline falls back to hybrid search when no matching entities or communities are found; when `graph_mode="global"`, an absent or empty communities table raises `GraphCommunitiesNotBuiltError` → `422`. `SearchPipelineResult.graph_expansion_applied` is `True` whenever community candidates were merged. `SearchPipeline.explain` (A4) runs `embedder -> store.hybrid_search_with_trace (amplified pool) -> acl filter -> reranker.rerank_candidates -> sort -> split top-k / near-misses`, and returns `ExplainPipelineResult`. **E1c** — `explain` gains `graph_mode: "naive" | "local" | "global" | null`; when set, dispatches to graph-aware candidate retrieval paths (same dispatch logic as `search`) and attaches `GraphProvenance` (with `TraversalStep` chain) to each graph-retrieved candidate; `ExplainPipelineResult.graph_mode_applied` reports the attempted mode. Standard hybrid candidates in the same response carry `graph_provenance=null`; near-misses structurally omit it. **E2h** — `graph_mode` gains a fourth value: `"ppr"` (Personalised PageRank). When `graph_mode="ppr"`, `PPRWalker.walk()` seeds a personalization vector from query N-gram entity matches and their mention-row counts, runs `networkx.pagerank` in a thread, and prepends the top-K entity-linked chunks before the hybrid candidates; falls back to hybrid when no entities match or no mention rows exist. `ppr_entities_matched` in `SearchResponse` / `ExplainResponse` reports the seed entity count (0 = fell back to hybrid). PPR is mutually exclusive with `collections` (multi-collection fan-out) and `scope_filter` → `422`. `ingest_directory` additionally computes a centroid over all batch vectors and updates `CollectionMeta`, and asks an injected description lifecycle to generate the auto description in the background when one is wired (the ingest never waits for the model; see [110_component_catalog_and_layer_breakdown.md](110_component_catalog_and_layer_breakdown.md) for module roles).

## Architecture Patterns

### Layered pipeline

Stages are independent classes wired by the orchestrator. The ordering `parser -> front-matter strip -> enricher.prepare -> chunker -> enricher.enrich_chunk -> embedder -> store -> reranker` is enforced by `SearchPipeline`; no other module should bypass it. **C3a**: `MarkdownEnricher` sits between front-matter extraction and the chunker; `prepare()` builds a heading-offset table from the stripped text, then `enrich_chunk()` is called per chunk to merge `_heading` and `_section_path` into each `ChunkRecord.metadata`. **C3c**: `CodeEnricher` (in `archon_search/code_enricher.py`) is dispatched by `SearchPipeline` for code-file extensions (`.py`, `.ts`, `.js`, `.go`, `.rs`, `.java`, `.sh`) instead of `MarkdownEnricher`. It follows the same two-pass `prepare()` / `enrich_chunk()` protocol; `prepare()` uses tree-sitter to build a `ScopeTable` of function/class/method/module scope boundaries, and `enrich_chunk()` resolves the innermost scope for each chunk's `start_offset` to populate `_symbol_type`, `_containing_function`, `_containing_class`, `_module_path`, and `_symbol_subtype` in `ChunkRecord.metadata`. Tree-sitter is an optional dependency (`[code]` extra); missing grammars degrade gracefully with a one-time INFO log and no ingest abort. Backends (`EmbedderBackend`, `RerankerBackend`) are Protocols, so a deterministic backend can be swapped in for evaluation (`archon_search/eval/backends.py`).

### Two-stage hybrid retrieval

`SearchStore.hybrid_search_with_trace` performs vector ANN and FTS, fuses them with Reciprocal Rank Fusion, returns the fused candidates (the pipeline asks each leg for `max(top_k_retrieve * 3, 20)`, raised to at least `top_k` when the request gives one). The cross-encoder reranker then narrows to `top_k_return`, or to the request's `top_k` when given. ACL filtering sits between the two stages so the reranker never wastes work on chunks the namespace cannot see.

### Multi-collection routing via centroid pre-ranking (and optional hybrid blend)

`MultiCollectionRouter.rank` scores each collection's stored centroid against the query embedding (cosine), applies a confidence gate, and shortlists. Collections whose `embedding_model` does not match the router's configured model (or have no centroid) are moved to an "unscored" list and appended after the scored shortlist; if no collections can be scored at all, the confidence gate is bypassed and unscored collections are returned up to `shortlist_size`. Three tiers in `get_pre_context`:

- `n_routable <= 3`: no decomposer, search all.
- `4 <= n_routable <= shortlist_size`: decomposer selects directly, no centroid ranking.
- `n_routable > shortlist_size`: centroid pre-rank, then decomposer picks from the shortlist.

**B4 — hybrid routing strategy (opt-in):** When `routing_strategy = "hybrid"` is set in `archon-search.toml`, the router blends each collection's centroid score with a description-embedding cosine score:

```
score = (1 - w) * centroid_score + w * description_score
```

where `w = routing_description_weight` (default `0.3`). The blend activates only when the collection's `description_embedding` field is non-null, non-zero, and dimensionally consistent with the query embedding. Collections without a valid `description_embedding` fall back to pure centroid scoring. The `description_embedding` artifact is stored in `CollectionMeta` and written together with the description text by the shared write-description operation (`DescriptionWriter`), which embeds the text with the collection's own embedder; the metadata recompute carries it and only fills in a legacy description that has none, when its embedder has the collection's model. The default strategy remains `"centroid"` — no operator action is needed to preserve pre-B4 behavior. See ADR-07 for the full decision.

The router reads no metadata itself and does not import the pipeline: `RouteService` and the eval runner seed it through `initial_metadata`, and `ExplainService` passes the rows to `rank_with_scores`.

### Local-first persistence

LanceDB at `cfg.db_path` (default `~/.archon-search/search`) is the only durable index. `JobStore` is a JSON file with atomic rename writes and crash-recovery (RUNNING/CANCELLING jobs become FAILED on load; a job cancelled while still PENDING becomes CANCELLED). The API key is 32 bytes of entropy encoded as 64 hex characters (`secrets.token_hex(32)`) and stored in `~/.archon-search/.search.env`, chmod 600. See [130_data_architecture_and_persistence.md](130_data_architecture_and_persistence.md) for layout.

### Graph viewer

**E2j** — `GET /graph/{collection}/view` serves a self-contained browser-facing HTML page (no CDN dependencies) that fetches the collection graph via `GET /graph/{collection}` and renders it as a force-directed network using the inlined vis-network library. Auth is resolved from the `Authorization: Bearer` header (standard path) or a short-lived (60 s) `?view_token=` minted by `POST /graph/{collection}/view-token` (scoped to one namespace and collection; the former `?token=<API key>` form was removed) so the page can be opened directly in a browser without custom headers and without ever putting the API key in a URL. The page embeds a freshly minted view token, never the key, as a JS variable for the client-side graph fetch.

### Single auth boundary

`APIKeyMiddleware` is added to the FastAPI app produced by `create_app`. The same middleware class is also added to the FastMCP HTTP app constructed by `create_mcp_http_app`, which (since D9) is mounted at `/mcp` on the shipped server (see Runtime Topology below). Only `/health` and `/ready` are exempt (`_EXEMPT_PATHS` in `server/middleware_auth.py`); `/docs`, `/redoc` and `/openapi.json` are exempt (and registered) only when `[server].docs_enabled` is true. The graph-view path (`/graph/{collection}/view`) additionally accepts a `?view_token=` query param in place of the header (middleware exemption, not a full bypass — the token is an HMAC bound to one namespace and collection and the middleware verifies it). The middleware also stamps `request.state.admin`, which the policy in `services/authz.py` (`require_admin`; REST reaches it through `require_admin_dependency` in `server/authz.py`) turns into admin-only `403`s shared by REST and MCP. A body-size limit (`middleware_body_limit.py`, `[server].max_request_body_mb`) runs before authentication and answers `413`. The middleware resolves a namespace per request (default or from `[namespaces]` config) and attaches it to `request.state.namespace`. MCP tool closures recover that namespace via `_get_request_namespace()` (FastMCP `get_http_request()` -> `request.state.namespace`), so MCP calls are namespace-isolated through the same auth boundary as REST — see [ADR 09](../ADRs/09_mcp_http_mount_and_namespace_propagation.md). See [150_security_and_privacy_architecture.md](150_security_and_privacy_architecture.md) for the threat model and [600_api_reference_or_public_interface.md](600_api_reference_or_public_interface.md) for the wire contract.

## Runtime Topology

One Python process. `uvicorn` serves the FastAPI app produced by `create_app`; `run_server` calls `uvicorn.run(app, host=..., port=...)`. **D9** — the FastMCP HTTP app defined by `create_mcp_http_app` is mounted at `/mcp` on that same app, on the same port (8765 default), inside the `create_app` lifespan. The mount is wrapped in `mcp_starlette.router.lifespan_context(app)` delegation, because FastMCP's `StreamableHTTPSessionManager` task group only starts once the sub-app's own lifespan is entered; the `app.mount("/mcp", ...)` call happens only after that context has entered, so a failed MCP startup never leaves a zombie route (Starlette has no `app.unmount()`). The whole block is wrapped so a mount failure logs a warning and continues — MCP must never block REST startup. The mount is gated on `config.mcp.enabled` (default `true`); when `false`, `/mcp` is never mounted. `app.state.mcp_bound` (bool) is set `True` only after a successful mount and is read by `_build_mcp_status` in `routes_status.py`. Background tasks owned by the FastAPI lifespan when `config.telemetry.enabled` is true: `TelemetryWriter`, `Pruner` (both gated behind the telemetry-enabled config flag, which defaults to false). The watchdog `Observer` runs in its own thread per `CollectionWatcher` and posts coroutines back to the main event loop. Long-running ingest/reindex work runs as asyncio tasks tracked in `app.state._background_tasks` (see `server/_collection_runtime.py`, `services/ingest_job.py`, `services/reindex_service.py`; FastAPI's `BackgroundTasks` is not used) with job state recorded in the `JobStore` (see [120_services_and_integration_architecture.md](120_services_and_integration_architecture.md) for sequence diagrams). **D2** — `BackupLoop` (always instantiated; single trigger+completion `asyncio.gather` pair) is started as an asyncio background task in the lifespan and stored on `app.state.backup_loop`. **D5** — `MaintenanceLoop` (always instantiated; single trigger loop) is started as a second asyncio background task alongside `BackupLoop` and stored on `app.state.maintenance_loop`. When `interval_hours = 0` (the default) the loop waits indefinitely on `_trigger_event` — no scheduled passes fire, but `POST /maintenance/trigger` still delivers on-demand passes. **D6** — `validate_models_async` (from `model_validation.py`) is spawned as a one-shot, non-blocking background task in the lifespan; its `ModelValidationResult` is stored on `app.state.model_validation` (`None` while pending) and surfaced in `GET /status` (`model_validation`) and `GET /ready` (`checks.models`). Startup never blocks on it, preserving the lazy-load contract and sub-2-second boot. **Shared LLM client (collection descriptions)** — every feature that calls a language model (HyDE, RAG Fusion, graph community summaries, collection descriptions) goes through one consumer-owned `LlmClient` Protocol (`archon_search/llm_client/`): `create_app` composes one client per feature from that feature's own `[hyde]`, `[rag_fusion]`, `[graph]` or `[description]` section with `server/llm_composition.py::build_llm_client` (`app.state.hyde_client`, `app.state.rag_fusion_client`, `app.state.graph_client`, `app.state.description_client`; five providers: `anthropic`, `openai`, `ollama`, `llama_cpp`, `claude_cli`), and the lifespan closes them at shutdown after the background tasks are cancelled and the description lifecycle has drained. **Startup background tasks of the LLM features**, all tracked in `app.state._background_tasks` (cancelled and awaited at shutdown) and none blocking boot: `resolve_context_windows` (`app.state._llm_window_task`; probes each local client's context window within `LOCAL_SERVER_PROBE_TIMEOUT_SECONDS`, never raises) and, only when `[description] enabled = true`, the description reachability probe (`run_description_probe`; sends no prompt and no document text; result on `app.state.description_reachability`; it always starts when the feature is enabled, independent of `backfill_on_startup` and of how the startup sync ended, so the unreachable WARNING and `/status` reachability hold even under a suppressed sync) and, only with `backfill_on_startup`, the description backfill (`run_description_backfill`; waits for the startup sync, is skipped with one INFO when the sync is suppressed, and otherwise waits for the probe and the window task, then requests one generation per undescribed collection through the lifecycle). Description generation itself is not a startup task: the `DescriptionLifecycle` built in `create_app` serialises it (ingest, `POST /collections/{name}/describe` and backfill requests) off the request path.

## Deployment units (C9)

The same Python process runs in three supported deployment topologies; the seam between them is the CLI subcommand that launches uvicorn:

1. **Host service (`archon-search install` + `archon-search start`).** Wires `LaunchdSearchService` / `SystemdSearchService` (`platform/macos.py`, `platform/linux.py`) so the OS supervises restart-on-crash. `start` delegates to `launchctl` / `systemctl` and returns immediately; the child process is `python -m archon_search.server`. Default host is `127.0.0.1`. State lives under `~/.archon-search/`.
2. **Foreground (`archon-search serve`).** Container / CI / `nohup` topology — `cli/serve.py` calls `load_config(path, serve=True)`, which flips the host default from `127.0.0.1` to `0.0.0.0` only when `ARCHON_SEARCH_CONTAINER=1` (the Docker image sets it; a native `serve` stays on loopback), then invokes `run_server(config, config_path)` in the foreground (`config_path` is `--config`, or `None` for the default path) (no platform service management). `ARCHON_SEARCH_HOST` / `ARCHON_SEARCH_PORT` env vars still override host and port.
3. **Docker image.** Ships `archon-search serve` as the `CMD` under `tini` as PID 1; `ARCHON_SEARCH_DATA_DIR=/data` redirects every runtime path (LanceDB index, logs, telemetry, key file, jobs file, fasttext/graph models, ingest history) onto a single mounted volume, so the embedder/reranker weights (`/data/models`, pre-created in the image) sit on that volume too; `ARCHON_SEARCH_CONTAINER=1` attaches a `StreamHandler(sys.stderr)` to the `archon_search` logger so `docker logs` captures application output. Two image variants — CPU (`:latest`) and NVIDIA GPU (`:gpu`) — are built from the same `Dockerfile` via the `BASE_IMAGE` build-arg and published to GHCR on tag push by `.github/workflows/archon-search-release.yml`. See [`UserManual/140_running_with_docker.md`](../UserManual/140_running_with_docker.md) and [`OperatorGuide/10_deployment_topologies.md`](../OperatorGuide/10_deployment_topologies.md).

All three topologies share the same `run_server` codepath, the same FastAPI app, and the same auth middleware — the deployment unit is the only thing that changes.

## Install Profile Registry (C0)

`archon_search/profiles.py` defines three tiered install profiles (`minimal`, `balanced`, `max`) for English and multilingual model stacks. The profile controls which `embedding_model`, `reranker_model`, and `chunk_size` are written into `archon-search.toml` at install time.

The install flow (`archon_search/install/`, orchestrated by `installer.py`):

1. Prompts for or validates the profile and multilingual flag.
2. Applies a Jina CC-BY-NC-4.0 license gate for multilingual `balanced`/`max` (those profiles use `jinaai/jina-reranker-v2-base-multilingual`).
3. **C2**: When `multilingual=True`, prompts for CC-BY-SA 3.0 fasttext license acceptance (or checks `--accept-fasttext-license`) and downloads `lid.176.ftz` to `~/.archon-search/models/`.
4. Detects reinstall with a mismatched profile; raises `NeedsForceDeleteError` when embedder or chunk_size differs. The caller prompts an interactive run to confirm rebuilding the index; a `--non-interactive` run exits non-zero and prints the exact `--force --delete-db` command.
5. Writes profile config (`[database].profile`, `embedding_model`, `reranker_model`, `multilingual`, `chunk_size`) to `archon-search.toml`.
6. Configures the torch device in `[database]` (`installer.py` Step 9, `_probe_and_configure_device`): a machine with no GPU, a declined GPU prompt or `--disable-gpu` writes `device = "cpu"` explicitly; an accepted Apple GPU or CUDA is written as `device = "auto"` only after both models load and run on an accelerator (`_accelerator_validated`, which calls `model_validation.validate_device` with `auto`), otherwise the wizard prints `Warning: <Apple GPU|CUDA> validation failed — falling back to CPU.` and writes `device = "cpu"`. On linux/x86_64 with CUDA accepted and `torch.cuda.is_available()` false, the wizard first swaps torch to the `+cu132` build (`extras._install_cuda_torch`) and verifies the swap in a fresh interpreter. It then re-reads the config.
7. Checks available disk space against the planned-download byte total (the profile plus every selected extra), requiring twice that total free.
8. Pre-warms the configured embedder and reranker before service registration (`install/prewarm.py::_prewarm_models`), from the config re-read at step 6: downloads each snapshot (`model_store.ensure_model`, into `<data-dir>/models`), then loads it through the server's own backend (`ModelEmbedder.encode` / `ModelReranker.predict`) on `[database].device`, releasing it before the next. An embedder that fails to download or load raises `InstallError`: the wizard exits `1` without starting the service and rolls the config back per branch — a fresh install removes the config, `.bak` and wizard record (`.toml.wizard.json`) it wrote, a re-run restores the previous config from its `.bak` and keeps the previous wizard record, and a `--force --delete-db` reinstall keeps the new config and its `.bak` and records the new config. A reranker failure only warns: `/search` and `/search-with-context` skip reranking while it cannot load, but `/explain` with reranking on fails. `--skip-preload` skips this step.
9. Registers and starts the OS service.

The multilingual minimal profile sets `reranker_model = ""` (no reranker), which causes `create_pipeline()` in `pipeline.py` to pass `reranker=None` to `SearchPipeline`. `SearchPipeline` guards every reranker call with `if self.reranker is None`.

## Failure and Recovery Posture

Crash recovery and error handling are covered in [140_error_handling_strategy.md](140_error_handling_strategy.md). Key invariants set here:

- `JobStore` is the only thing that can declare a job FAILED on restart.
- The FastAPI lifespan in `server/app.py` calls `SearchStore.connect()`, then `SearchStore._run_startup_migrations()` (the idempotent startup migrations in one call, including the nullable metadata columns such as `default_ttl_seconds`, `description_source` and `description_status`), then hands `collection_sync.sync()` on all configured collections (auto-reindex on chunk-size change, best-effort) to `asyncio.create_task` so it runs *concurrently with* serving rather than delaying it; `connect()` itself does not invoke the migrations.
- The watcher debounces filesystem events (default 5 s) so a burst of writes triggers exactly one reindex.
