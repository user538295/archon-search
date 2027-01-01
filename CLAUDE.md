# CLAUDE.md

Guidance for Claude Code in this repository. **Deliberately thin** — it carries only what you cannot grep for. Module inventories, API surfaces, and signatures live in the source (single source of truth) and in `Documentation/`; see the map at the bottom. Testing rules live in `tests/CLAUDE.md`.

## Project

`archon-search` is a standalone hybrid retrieval + routing server: LanceDB vector store, PyTorch dense embeddings, a cross-encoder reranker, a multi-collection router, FastAPI HTTP control plane, and an MCP endpoint sharing the same auth. Runtime state lives under `~/.archon-search/`.

- Python `>=3.13`, managed with `uv`.
- Package directory `archon_search/` (underscore), distribution `archon-search` (hyphen). `pyproject.toml` `[tool.hatch.build.targets.wheel].packages` is explicit about this — don't "fix" it.
- Version comes from git tags via `hatch-vcs` (CalVer `YY.M.<rev-count>`); never hardcode versions.

## Common commands

```bash
uv sync --dev                  # dev install
uv run archon-search           # entry point archon_search.cli.main:main
uv run archon-search serve     # foreground (container / direct-run); binds 127.0.0.1 natively, 0.0.0.0 only
                               # when ARCHON_SEARCH_CONTAINER=1; never touches launchd/systemd, blocks until SIGTERM/Ctrl-C
uv run pytest                  # full suite — see tests/CLAUDE.md before running
uvx ruff@0.17.3 check .        # lint, zero findings (rule set pinned in pyproject.toml; CI runs the same)
bash release.sh                # tag + push; CI runs eval + publishes to PyPI via OIDC
                               # `-y` non-interactive, `--dry-run` preview
```

Plain pushes to `main` do **not** publish — only a tag push triggers `archon-search-release.yml`. `git-cliff >= 2.4` is a release-only prerequisite: `brew install git-cliff`, or `cargo install git-cliff --version '>=2.4'`.

## Architecture at a glance

Layered pipeline: `parser.py` → `chunker.py` → `embedder.py` → `store.py` (LanceDB vector + FTS) → `reranker.py` → `pipeline.py` (`SearchPipeline` orchestrates ingest, search, context retrieval). `router.py` does centroid pre-ranking across collections; `watcher.py` + `sync.py` keep on-disk corpora and the index in sync. `services/` is the application layer under the REST, MCP and shim adapters (`SearchService`, `SearchCommand` and `SearchOutcome`, `SearchWithContextCommand` and `SearchWithContextOutcome`, `ExplainService`, `ExplainCommand` and `ExplainOutcome`, `RouteService`, `RouteCommand` and `RouteOutcome`, `ReindexService` (`reindex`, `reindex_metadata`; built by `build_reindex_service_from_state`), `ReindexCommand` and `MetadataReindexCommand`, the create-under-lock job creation (`create_collection_job`), `JobsService` (`list`, `get`, `resume`, `cancel`), `JobsListCommand` and `JobsListOutcome` (with `JobsGetCommand`, `JobsResumeCommand` and `JobsCancelCommand`), `KeysService` (`create`, `list`, `revoke`, `rotate`), `KeysCreateCommand` and `KeysCreateOutcome` (with the list, revoke and rotate pairs), `CollectionsService` (`list`, `detail`, `detail_of`, `update`), `CollectionUpdateCommand`, `CollectionsListOutcome`, `CollectionRecord` and `CollectionDetailRecord`, `CollectionRegistryService` (`add`, `delete`; built by `build_collection_registry_service_from_state`), `CollectionAddCommand`, `CollectionDeleteCommand` and `CollectionDeleteOutcome`, `CollectionRuntime` (the port to ingest slots, the ingest job task, a job's tracked task and the watcher), `IngestService` (`submit`, `ingest`, `run`; built by `build_ingest_service_from_state`), `IngestCommand`, `IngestDocument` and `ItemResult`, the ingest job task (`run_ingest_job`), the collection lock rule (`acquire_collection_lock`), `DocumentsService` (`list`, `list_expiring`, `delete`), `DocumentsListCommand` and `DocumentsListOutcome`, `DocumentsExpiringCommand` and `DocumentsExpiringOutcome`, `DocumentsDeleteCommand` and `DocumentsDeleteOutcome`, the `build_search_service`, `build_explain_service`, `build_route_service`, `build_jobs_service`, `build_keys_service`, `build_collections_service` and `build_documents_service` container, the shared service steps, search budget, request HyDE, validators, service errors and shared wire text, authz policy; it never imports `server/` or `cli/`, and the CLI never imports it, both checked by `tests/test_layer_import_boundary.py`; `tests/parity/` fails when a REST route, MCP tool or CLI command is neither claimed nor waived; ADR 20); `server/` splits routes per resource (`routes_*.py`) behind `app.py`; MCP mounts at `/mcp` and the optional OpenAI shim at `/v1`, both on the REST port. `jobs/` holds the async job store plus the `BackupLoop` / `MaintenanceLoop`. `install/` is the OS-service installer package. `llm_client/` is the shared LLM client behind HyDE, RAG Fusion, graph community summaries and collection descriptions. Graph, telemetry, and eval subsystems are documented in the map below.

Per-module detail: `Documentation/Architecture/110_component_catalog_and_layer_breakdown.md`.

## Hard invariants

These are the rules that are not discoverable by reading one file. Everything else: read the source.

- **`GET /openapi.json` is the authoritative HTTP contract.** Keep it in sync; record breaking REST/MCP changes in `BREAKING.md`.
- **`paths.py` `get_data_dir()`** (env `ARCHON_SEARCH_DATA_DIR`, default `~/.archon-search/`) is the single source every path accessor derives from — one env var relocates the whole runtime tree, including model weights (`get_models_dir()` = `<data>/models`, Hugging Face hub layout; no separate cache env var).
- **Lifespan startup never awaits slow work.** uvicorn binds the listening socket only after lifespan startup returns, so anything awaited there keeps the port closed (clients get `ConnectError`, not a served 503). Spawn with `asyncio.create_task` and track in `app.state._background_tasks`.
- **Auxiliary writes never fail their primary operation.** Post-ingest graph extraction, mention cleanup on document delete, and the synonym-enrichment callback are all wrapped in `try/except` that logs WARNING and returns — a bad graph write must never fail an ingest or document delete. Removing a collection's graph tables is part of a collection delete, not auxiliary: a collection delete fails when its graph data cannot be removed (a sync drop, a `force_overwrite` import, an add and the first creation of a chunk table only log it and go on).
- **Never put `str(exc)` in a wire-facing `detail` or job `error` field** for a caught exception whose message embeds internals. Define one sanitized `DETAIL`/`CODE` constant pair next to the exception.
- **`store.py` SQL predicates go through `_where_eq` / `_where_in`** (which quote via `_sql_quote_str` in `store_filters.py`), never f-strings. `tests/test_no_fstring_sql.py` fails the build otherwise.
- **`STORE_SCHEMA_VERSION` bump policy:** increment it in `store.py` whenever a structural change to the shared `_schema()` (chunk table) or `_meta_schema()` (collection metadata) requires migrating existing rows, and add the matching `MigrationSpec` to `SearchStore._all_migrations()`. **Exceptions:** per-collection chunk-table-only changes (e.g. `migrate_acl`) and nullable columns added to `_archon_collection_meta` by a startup migration in `_run_startup_migrations()` (`community_rebuild_job_id`, `metadata_reindex_job_id`, `description_source`, `description_status`) do NOT bump it. Current value: `1` — version 1's `migrate_expires_at_and_scopes` is NOT applied at startup (operators run `POST /collections/{name}/migrate`); `migrate_default_ttl_seconds` is also a startup step, so for it the route is a no-op.
- **Collection/namespace names** may not contain `__` or lead/trail with `_` — this guards the `_archon_graph_{ns}__{col}_*` graph table names. Enforced by `_validate_namespace` for namespaces, by `GraphStore._validate_collection` for graph tables, and by `IngestService` for a new collection name on every ingest (a name already stored keeps loading; `store.is_valid_collection_name` allows both).
- **All `GraphStore` public methods take `ns` as the LAST parameter.**
- **Telemetry never sees a raw query.** Factory methods in `telemetry/entry.py` must not accept a `query` parameter — the guarantee is structural, not a policy check.
- **`search_with_context` has no `graph_mode` argument (a stale client gets FastMCP's own argument error); use `search`** — permanent design decision, not deferred work.
- Every new `Path.home()` callsite needs a `tests/path_home_allowlist.txt` entry (file, lineno, sha).
- **Authorization is enforced on the server, in one place each.** Admin-only routes and MCP tools go through `server/authz.py` (the FastAPI half) and the policy in `services/authz.py` (admin comes from the record of the authenticated key, whatever its namespace: the default key, or a managed key created with `admin`; TOML namespace tokens never are). Collection ownership is checked by `SearchStore` (`CollectionOwnershipError`, fixed wire text) and at the entry of `SearchPipeline.ingest_*`. The one cross-namespace data action a caller is granted is an admin's document delete: `DocumentsService.delete` acts under the owner's namespace, so the store check is not bypassed. Separately, `POST /collections/{name}/migrate` runs additive column migrations over every namespace's tables, for any key that can see `{name}`. Client-supplied ingest paths go through `ingest_path_policy.py` / `_path_safety.py` (deny list always, `[ingest].allowed_roots` for non-admin callers). Archive import/export is confined to `<data>/exports/<ns>/` and `<backup>/<ns>/`. ACL sidecar problems fail closed.
- **Model loads and accelerator work are serialized.** `torch_runtime.accelerator_lock` (every load and batch forward on `mps`) and `TRANSFORMERS_LOCK` (every `transformers` import and `from_pretrained`; order: accelerator lock, then this one). Warm-up goes through `warmup_coordinator.py`; validation probes the pipeline's own embedder/reranker, never fresh copies. LanceDB connections go through `lance_session.py` (capped caches).
- **Every model call goes through `llm_client/`, and every consumer catches `LlmCallFailure` and falls back.** Every path that changes a collection's documents requests its description through the one routine `SearchPipeline.finalize_collection_change` (removals: `finalize_after_removal`); import and eval do not.

## Documentation map

Full documentation lives under `Documentation/`. Treat the **source as the single source of truth** — when a doc and the code disagree, fix the doc. When you change behavior a doc describes, update it in the same PR. ADRs are append-only: supersede with a new ADR, never edit an accepted one.

Start here: `Architecture/990_documentation_index_and_contribution_guide.md` (index of every doc), `Architecture/100_system_architecture_overview.md` (C4 + pipeline), `Architecture/110_component_catalog_and_layer_breakdown.md` (every module → layer → public symbols), `Architecture/600_api_reference_or_public_interface.md` (REST + MCP + CLI surface).

| Topic | Doc |
|---|---|
| Vision, non-goals | `Architecture/000_introduction_and_guiding_principles.md` |
| Hard invariants (CalVer, coverage, no-raw-query) | `Architecture/010_engineering_principles_and_constraints.md` |
| Sync/async integrations (HTTP, MCP, watcher, jobs) | `Architecture/120_services_and_integration_architecture.md` |
| LanceDB schema, FTS, RRF, persistence, graph tables | `Architecture/130_data_architecture_and_persistence.md` |
| Error taxonomy and HTTP-status mapping | `Architecture/140_error_handling_strategy.md` |
| Auth, ACL, telemetry privacy | `Architecture/150_security_and_privacy_architecture.md` |
| Health/status surface, service install, runbooks | `Architecture/160_operational_readiness_monitoring_and_reliability.md` |
| Test markers and coverage rules | `Architecture/200_testing_strategy.md`, `tests/CLAUDE.md` |
| Routing knobs and latency regression guards | `Architecture/210_performance_and_scalability.md` |
| CLI a11y posture, i18n scope (English-only by design) | `Architecture/220_accessibility_and_internationalization.md` |
| Dev workflow, package vs distribution naming | `Architecture/500_development_workflows_and_conventions.md` |
| `release.sh`, CalVer, CI workflows | `Architecture/510_release_and_environment_strategy.md` |
| OpenAPI as authoritative, MCP/REST relationship | `Architecture/520_api_design_and_contracts.md` |
| Tech-debt register | `Architecture/530_technical_debt_refactoring_roadmap.md` |
| MCP mount + namespace propagation | `ADRs/09_mcp_http_mount_and_namespace_propagation.md` (see `ADRs/` for LanceDB, embedder, reranker, router, telemetry) |
| Shared LLM client, collection descriptions | `ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md` |
| Graph operations, community rebuilds | `OperatorGuide/60_graph_operations.md`, `UserManual/65_graph_search.md` |
| Config reference | `UserManual/30_configuration.md`, `archon-search.toml.example` |
| Roadmap, planned work | `Documentation/Backlog/03_world_class_roadmap.md`, `Documentation/Backlog/` |
| Onboarding | `Documentation/quick_start.md`, `contributing.md` (repo root) |
| End-user / operator guides | `Documentation/UserManual/`, `Documentation/OperatorGuide/` |

`Documentation/Completed/` is an archive — off-limits for editing; trashing superseded files is sanctioned.

## TypeSpec contracts

`tsp_contract/` holds all `.tsp` contract files and their generated `openapi.yaml`. When designing a new API surface or integration seam, save the `.tsp` there, and the compiled output (`tsp compile .`) beside it. Related planning docs (brief, tasks, team-plan) live alongside.

## Memory and learning

**Before any task:** read `learnings.md` in full and apply it — the "What Has Worked" patterns, and the "What Has Failed" ones to avoid. Note which entries you act on.

**After any task:** update `learnings.md`. Increment `(×N)` and refresh the date on every entry you acted on. New entries start at `(×1)`, format `**[Date] (×N) — [Task type]**`, action-first and project-specific ("Avoid relative imports in /utils — the build step resolves them incorrectly", not "be careful with imports"). Skip adding if nothing new arose, but still increment what you used. Never add general best practices or restatements of existing entries.

**Hard caps, non-negotiable: under 30 lines AND under 256 chars per line.** Compact before adding if either is breached: merge same-theme entries, compress to a single bullet, delete what is stale or now enforced by a code guard, a test, or this file. Only evict when compression is not enough — lowest `N` first, ties broken by oldest date. Full detail for compacted entries lives in `learnings-archive.md` (grep it, never read it whole).
