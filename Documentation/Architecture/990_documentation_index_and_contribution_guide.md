Purpose: Single entry point to all `archon-search` documentation, plus the rules for adding and maintaining docs.
Audience: Medior engineers contributing to or navigating the `archon-search` documentation set.
Status: Draft
Last reviewed: 2026-12-17 / Next review: 2027-12-17

# Documentation Index and Contribution Guide

## Guiding principles

1. **One index, one source of navigation.** Every doc under `/Documentation/` is listed here (exception: `Completed/` is an unindexed transient area intentionally excluded from the main index — see [Completed](#completed)). If a doc is not in this index, it does not exist as far as readers are concerned.
2. **Numbered prefixes encode reading order.** `000`–`099` are foundations, `100`–`299` are architecture (including testing/perf/a11y at `200`–`220`), `300`–`499` are unallocated, `500`–`599` are workflows and roadmap-style technical reference, `600` is API reference, `990` is meta. The cadence table below groups `500`–`699` together as "Technical reference"; the workflows label on `500`–`599` is a narrative gloss, not a strict taxonomy. #Unverified
3. **Source of truth is code.** Docs explain intent and trade-offs; they never replace `/openapi.json`, `BREAKING.md`, or the test suite.
4. **Cross-link liberally.** Every doc should point readers to neighbours; orphan docs are a smell.
5. **Review on a cadence.** Architecture quarterly, technical reference bi-annual, process and meta annual, ADRs only when superseded (never edited after acceptance) — see [Maintenance and review cadence](#maintenance-and-review-cadence).

## Architecture

| File | Purpose |
| --- | --- |
| [`Architecture/000_introduction_and_guiding_principles.md`](./000_introduction_and_guiding_principles.md) | Project introduction, scope, and top-level guiding principles. |
| [`Architecture/010_engineering_principles_and_constraints.md`](./010_engineering_principles_and_constraints.md) | Engineering values, hard constraints, non-goals. |
| [`Architecture/100_system_architecture_overview.md`](./100_system_architecture_overview.md) | High-level architecture and pipeline overview. |
| [`Architecture/110_component_catalog_and_layer_breakdown.md`](./110_component_catalog_and_layer_breakdown.md) | Per-module catalog: parser, chunker, embedder, store, reranker, pipeline, router, profiles (C0). |
| [`Architecture/120_services_and_integration_architecture.md`](./120_services_and_integration_architecture.md) | FastAPI server, MCP endpoint, OS service integration, external interfaces. |
| [`Architecture/130_data_architecture_and_persistence.md`](./130_data_architecture_and_persistence.md) | LanceDB layout, FTS index, indexing state, on-disk paths under `~/.archon-search/`. |
| [`Architecture/140_error_handling_strategy.md`](./140_error_handling_strategy.md) | Status code conventions, retry semantics, failure modes. |
| [`Architecture/150_security_and_privacy_architecture.md`](./150_security_and_privacy_architecture.md) | Bearer auth, namespaces, ACL, telemetry privacy invariants. |
| [`Architecture/160_operational_readiness_monitoring_and_reliability.md`](./160_operational_readiness_monitoring_and_reliability.md) | Health, status, telemetry, alerts, on-call. |
| [`Architecture/200_testing_strategy.md`](./200_testing_strategy.md) | Test pyramid, markers (`live`, `eval`, `integration`, `benchmark`, `archon_unset_data_dir`), coverage gate, parallel isolation autouse, `Path.home()` ratchet. |
| [`Architecture/210_performance_and_scalability.md`](./210_performance_and_scalability.md) | Latency budgets, eval baselines, scaling considerations. |
| [`Architecture/220_accessibility_and_internationalization.md`](./220_accessibility_and_internationalization.md) | CLI accessibility posture and internationalization scope (English-only by design). |
| [`Architecture/500_development_workflows_and_conventions.md`](./500_development_workflows_and_conventions.md) | `uv`, pytest, lint, commit and branch conventions. |
| [`Architecture/510_release_and_environment_strategy.md`](./510_release_and_environment_strategy.md) | `release.sh`, CalVer tagging, CI/CD, PyPI OIDC. |
| [`Architecture/520_api_design_and_contracts.md`](./520_api_design_and_contracts.md) | Design rules for REST, MCP, and CLI surfaces. |
| [`Architecture/530_technical_debt_refactoring_roadmap.md`](./530_technical_debt_refactoring_roadmap.md) | Grounded register of known debt, severity, triggers, and planned refactors. |
| [`Architecture/540_code_and_architecture_quality_audit.md`](./540_code_and_architecture_quality_audit.md) | Evidence-based production-code and architecture quality audit with a prioritized remediation roadmap. |
| [`Architecture/600_api_reference_or_public_interface.md`](./600_api_reference_or_public_interface.md) | Endpoint-by-endpoint REST, MCP, CLI reference. |
| [`Architecture/990_documentation_index_and_contribution_guide.md`](./990_documentation_index_and_contribution_guide.md) | This file. |

## User Manual

End-user / operator documentation. Audience is medior-technical operators running `archon-search` on their own machine; contributors should read `contributing.md` instead.

| File | Purpose |
| --- | --- |
| [`UserManual/00_index.md`](../UserManual/00_index.md) | Table of contents and reading order for the User Manual; scope and intended audience. |
| [`UserManual/10_installation.md`](../UserManual/10_installation.md) | Install from PyPI or a `uv sync --dev` checkout; Python 3.13+ requirement; optional launchd/systemd service install. |
| [`UserManual/20_wizard.md`](../UserManual/20_wizard.md) | `archon-search wizard`: every prompt and CLI flag, what it configures, and what it does not. |
| [`UserManual/30_configuration.md`](../UserManual/30_configuration.md) | `archon-search.toml` sections, `ARCHON_SEARCH_CONFIG`, defaults, and auth-key resolution. |
| [`UserManual/40_running_the_server.md`](../UserManual/40_running_the_server.md) | `start`/`stop`/`status`/`serve`, bind address, exposed endpoints, uniform Bearer auth. |
| [`UserManual/50_ingestion_and_collections.md`](../UserManual/50_ingestion_and_collections.md) | `ingest`/`sync`/`collection` CLI and REST; pinned collections, the watcher, and reindex triggers. |
| [`UserManual/55_chunk_metadata_and_enrichment.md`](../UserManual/55_chunk_metadata_and_enrichment.md) | Core schema vs auto-enrichment chunk fields, where each comes from, how they surface, and how to backfill. |
| [`UserManual/60_searching.md`](../UserManual/60_searching.md) | Query the index over REST, MCP and the `archon-search search` / `search-with-context` / `route` CLI: `POST /search`, `POST /search-with-context`, `POST /route`, hybrid pipeline behavior. |
| [`UserManual/65_graph_search.md`](../UserManual/65_graph_search.md) | GraphRAG: entity graph, the four `graph_mode` paths, synonym resolution, and the browser graph viewer. |
| [`UserManual/70_code_graph_and_impact.md`](../UserManual/70_code_graph_and_impact.md) | Index a code corpus into a typed def/ref graph and run "what breaks if I change X?" impact analysis. |
| [`UserManual/80_explain_and_debugging.md`](../UserManual/80_explain_and_debugging.md) | `POST /explain`, the MCP `explain` tool and `archon-search explain`: per-stage retrieval provenance to debug and tune routing, reranking, and scoring. |
| [`UserManual/85_openai_compatible_api.md`](../UserManual/85_openai_compatible_api.md) | OpenAI-compatible shim (`GET /v1/models`, `POST /v1/chat/completions`) for OpenAI-native tools; retrieval only, no LLM. |
| [`UserManual/90_export_import.md`](../UserManual/90_export_import.md) | Package a collection into a portable `.tar.gz` archive and unpack it into the same or another instance, as background jobs. |
| [`UserManual/100_jobs_and_async_operations.md`](../UserManual/100_jobs_and_async_operations.md) | The async job model; submit, poll, and manage namespaced jobs from CLI (`--wait`), REST and MCP. |
| [`UserManual/120_telemetry.md`](../UserManual/120_telemetry.md) | Opt-in local query telemetry, no-raw-query invariant, `doc_id` leak risk, read-back endpoints. |
| [`UserManual/130_ttl_and_scoping.md`](../UserManual/130_ttl_and_scoping.md) | Per-chunk `expires_at` TTL expiry and `scopes` tags; one-time schema migration and maintenance pruning. |
| [`UserManual/140_running_with_docker.md`](../UserManual/140_running_with_docker.md) | Run from the published Docker image: `docker run` / `docker compose`, env-var matrix, `/data` persistence. |
| [`UserManual/150_multi_instance_setup.md`](../UserManual/150_multi_instance_setup.md) | Run a native-service prod instance and a Docker dev-UAT instance side by side; data, key, and port isolation. |
| [`UserManual/160_troubleshooting.md`](../UserManual/160_troubleshooting.md) | Diagnose common runtime failures via `/health`, `/ready`, `/status`, and the log; auth, empty results, stuck jobs. |

## Migration Guide

Versioning, upgrade procedure, and the contract-change index. Audience: maintainers and operators upgrading between CalVer releases.

| File | Purpose |
| --- | --- |
| [`MigrationGuide/01_versioning_and_release_model.md`](../MigrationGuide/01_versioning_and_release_model.md) | CalVer scheme, how to read `YY.M.<rev-count>`, where the version comes from (`hatch-vcs` + tags), how to read `BREAKING.md`. |
| [`MigrationGuide/02_upgrade_procedure.md`](../MigrationGuide/02_upgrade_procedure.md) | Generic upgrade flow: read `BREAKING.md`, back up `~/.archon-search/`, stop, install, verify with `/health` + smoke search; rollback procedure. |
| [`MigrationGuide/03_breaking_changes_index.md`](../MigrationGuide/03_breaking_changes_index.md) | Chronological index of `BREAKING.md` entries with one-line migrations and links to the authoritative source. |
| [`MigrationGuide/04_config_migration.md`](../MigrationGuide/04_config_migration.md) | `archon-search.toml` keys, the `export_enabled` silent-coerce quirk (TEL-1), validation via `archon-search config show`. |
| [`MigrationGuide/05_data_migration.md`](../MigrationGuide/05_data_migration.md) | On-disk layout under `~/.archon-search/`, what survives upgrades, manual reindex via `archon-search collection reindex`, gap to roadmap D3. |
| [`MigrationGuide/06_client_migration_examples.md`](../MigrationGuide/06_client_migration_examples.md) | Python / TypeScript / MCP before-and-after diffs, with CLI and OpenAI-shim notes, for the queued breaking changes: NR-1 (MCP `search` response shape), NR-2 (`top_k` sets the number of results) and the later search entries, plus the security and operations batch (NR-43 … NR-46). |

## Developer Guide

Integration-side documentation for engineers consuming `archon-search` from another application (Python/TypeScript clients, MCP-aware tooling). End-user / operator material lives in [User Manual](#user-manual); these docs assume you are *calling* the server, not running it.

| File | Purpose |
| --- | --- |
| [`DeveloperGuide/01_overview.md`](../DeveloperGuide/01_overview.md) | Scope, non-goals, REST/MCP duality, auth model in one paragraph. |
| [`DeveloperGuide/02_authentication.md`](../DeveloperGuide/02_authentication.md) | API-key resolution, Bearer header, per-namespace keys. |
| [`DeveloperGuide/03_rest_client_python.md`](../DeveloperGuide/03_rest_client_python.md) | `httpx` examples for search, collections, jobs, route, health. |
| [`DeveloperGuide/04_rest_client_typescript.md`](../DeveloperGuide/04_rest_client_typescript.md) | Same flows in TypeScript with hand-written types matching `schemas.py`. |
| [`DeveloperGuide/05_mcp_integration.md`](../DeveloperGuide/05_mcp_integration.md) | The MCP tool set and when each registers, the search/ingest/collection/document tool table (the rest are in `600`), Claude Code wiring, SDK usage. |
| [`DeveloperGuide/06_error_handling.md`](../DeveloperGuide/06_error_handling.md) | REST status codes, MCP `McpErrorResponse`, retry guidance, 500/504 on pipeline failure (`CON-5` resolved in A3). |
| [`DeveloperGuide/07_versioning_and_breaking_changes.md`](../DeveloperGuide/07_versioning_and_breaking_changes.md) | CalVer scheme, `BREAKING.md` reading guide, client pinning. |

## Operator Guide

Production-grade operations documentation for SREs and sysadmins running `archon-search` on a single host. Complements [`160_operational_readiness_monitoring_and_reliability.md`](./160_operational_readiness_monitoring_and_reliability.md) with concrete topology, alerting, backup, capacity, runbook, and upgrade procedures.

| File | Purpose |
| --- | --- |
| [`OperatorGuide/00_index.md`](../OperatorGuide/00_index.md) | Table of contents and reading order for the Operator Guide. |
| [`OperatorGuide/10_deployment_topologies.md`](../OperatorGuide/10_deployment_topologies.md) | Single-host topologies: bind address, supervision (`launchd`, `systemd --user`), and reverse-proxy/TLS guidance. |
| [`OperatorGuide/20_monitoring_and_alerts.md`](../OperatorGuide/20_monitoring_and_alerts.md) | What to probe, what each endpoint (`/health`, `/ready`, `/status`, `/indexing-state`, `/telemetry/*`) reports, thresholds, and gaps. |
| [`OperatorGuide/30_logging.md`](../OperatorGuide/30_logging.md) | Application log config: file rotation, level, text vs JSON, and shipping structured logs to an aggregator. |
| [`OperatorGuide/40_backup_restore_disaster_recovery.md`](../OperatorGuide/40_backup_restore_disaster_recovery.md) | What to back up, restore steps, and DR scenarios — file-system snapshot plus the scheduled `.tar.gz` backup loop. |
| [`OperatorGuide/50_maintenance_and_jobs.md`](../OperatorGuide/50_maintenance_and_jobs.md) | The in-process `MaintenanceLoop`: policies, `[maintenance]` config, manual trigger, and per-collection health surface. |
| [`OperatorGuide/60_graph_operations.md`](../OperatorGuide/60_graph_operations.md) | Operate the graph subsystem: enable it, rebuild Leiden communities, inspect, garbage-collect, and run LLM enrichment. |
| [`OperatorGuide/70_key_management_and_rotation.md`](../OperatorGuide/70_key_management_and_rotation.md) | Runbook for issuing, listing, revoking, and rotating API keys against a running server — no restart required. |
| [`OperatorGuide/80_capacity_and_performance.md`](../OperatorGuide/80_capacity_and_performance.md) | Single-process capacity envelope, ingest/search cost surfaces, and sizing heuristics (no horizontal scale, no SLA). |
| [`OperatorGuide/90_incident_runbook.md`](../OperatorGuide/90_incident_runbook.md) | Triage steps for the failures that actually occur in production, using only existing endpoints, logs, and CLI. |
| [`OperatorGuide/100_upgrading.md`](../OperatorGuide/100_upgrading.md) | Upgrade and rollback procedure: reading CalVer + `BREAKING.md`, startup and `MigrationJob` schema migrations; links to `MigrationGuide/`. |

## Architecture Decision Records (ADRs)

| File | Purpose |
| --- | --- |
| [`ADRs/01_lancedb_as_local_vector_store.md`](../ADRs/01_lancedb_as_local_vector_store.md) | Why LanceDB for vectors + FTS. |
| [`ADRs/02_fastembed_for_dense_embeddings.md`](../ADRs/02_fastembed_for_dense_embeddings.md) | Why fastembed for local dense embeddings. *Historical: describes the ONNX/fastembed runtime, replaced by [ADR 18](../ADRs/18_pytorch_runtime_replaces_fastembed.md).* |
| [`ADRs/03_cross_encoder_reranker_second_stage.md`](../ADRs/03_cross_encoder_reranker_second_stage.md) | Why a cross-encoder second stage. |
| [`ADRs/04_multi_collection_router_with_centroid_preranking.md`](../ADRs/04_multi_collection_router_with_centroid_preranking.md) | Why centroid pre-ranking for multi-collection routing. *Its metadata fetch through `get_collections_meta` is superseded by [ADR 21](../ADRs/21_one_collection_detail_and_one_way_to_list_collections.md).* |
| [`ADRs/05_opt_in_local_telemetry_no_raw_query.md`](../ADRs/05_opt_in_local_telemetry_no_raw_query.md) | Telemetry: opt-in, local-only, no raw queries. |
| [`ADRs/06_durable_state_writes_via_fsync.md`](../ADRs/06_durable_state_writes_via_fsync.md) | Durable state writes via fsync (file + parent dir), rotate-only telemetry fsync. |
| [`ADRs/07_description_embedding_hybrid_routing.md`](../ADRs/07_description_embedding_hybrid_routing.md) | Why centroid-only routing stays the default, and how description-embedding hybrid routing is opted into per collection. *Its "backfilled at startup" claim is corrected by [ADR 19](../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md), and its exposure of `description_embedding` through MCP is superseded by [ADR 21](../ADRs/21_one_collection_detail_and_one_way_to_list_collections.md).* |
| [`ADRs/08_per_collection_embedder_lru_cache.md`](../ADRs/08_per_collection_embedder_lru_cache.md) | Why a per-collection `EmbedderCache` LRU, keyed on model name, replaces one global embedder. |
| [`ADRs/09_mcp_http_mount_and_namespace_propagation.md`](../ADRs/09_mcp_http_mount_and_namespace_propagation.md) | Why MCP mounts under the same FastAPI lifespan/port instead of a second server, and how namespace auth propagates into it. |
| [`ADRs/10_coreml_split_providers.md`](../ADRs/10_coreml_split_providers.md) | Why the reranker gets its own `reranker_providers` ONNX execution-provider override, independent of the embedder's `providers`. *Historical: describes the ONNX/fastembed runtime, replaced by [ADR 18](../ADRs/18_pytorch_runtime_replaces_fastembed.md).* |
| [`ADRs/11_embedder_cache_bounded_waiter_timeout.md`](../ADRs/11_embedder_cache_bounded_waiter_timeout.md) | Why a deduplicated `EmbedderCache` waiter is bounded with a timeout instead of waiting on the loader forever. |
| [`ADRs/12_local_prose_relations_enrichment_narrowed.md`](../ADRs/12_local_prose_relations_enrichment_narrowed.md) | Why typed prose relations are produced by the local `gliner` engine and the enrichment protocol narrows to community summarisation only (partially supersedes ADR C6's relationship half). *Its enrichment protocol and factory are replaced by the shared LLM client of [ADR 19](../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md).* |
| [`ADRs/13_graph_device_probe_two_stage_and_memory_guardrail.md`](../ADRs/13_graph_device_probe_two_stage_and_memory_guardrail.md) | Why the graph device probe is two-stage (free availability check, then a validation riding the optional pre-warm) and why the memory lane polices RSS growth under a host-safety ceiling instead of an absolute figure (partially supersedes ADR 12's post-download-validation and `~3.65 GiB` claims). |
| [`ADRs/14_wizard_prewarm_loads_models.md`](../ADRs/14_wizard_prewarm_loads_models.md) | Why the wizard's pre-warm loads each model through the service's own backend after downloading it, why only an embedder failure is fatal, and why the FE-1 post-download re-probe was removed (partially supersedes ADR 10's FE-1 re-probe sentence). |
| [`ADRs/15_unavailable_onnx_providers_fall_back_to_cpu.md`](../ADRs/15_unavailable_onnx_providers_fall_back_to_cpu.md) | Why a configured ONNX provider the installed onnxruntime lacks is dropped with a warning and the models load on CPU, why validation reports that as WARN, and why the installer's accelerator probes still refuse it (partially supersedes ADR 14's NVIDIA exit-`1` tradeoff). *Historical: describes the ONNX/fastembed runtime, replaced by [ADR 18](../ADRs/18_pytorch_runtime_replaces_fastembed.md).* |
| [`ADRs/16_wizard_validates_cuda_before_writing.md`](../ADRs/16_wizard_validates_cuda_before_writing.md) | Why the wizard loads both models under `CUDAExecutionProvider` before writing it (and writes CPU when that fails), why it skips the `+cu126` torch swap when the probe passes, and why the GPU path leaves installing `onnxruntime-gpu` to the operator (partially supersedes ADR 15's unchecked-CUDA tradeoff). *Historical: describes the ONNX/fastembed runtime, replaced by [ADR 18](../ADRs/18_pytorch_runtime_replaces_fastembed.md).* |
| [`ADRs/18_pytorch_runtime_replaces_fastembed.md`](../ADRs/18_pytorch_runtime_replaces_fastembed.md) | Why PyTorch replaces fastembed/ONNX Runtime as the embedder and reranker runtime: `[database].device` replaces the ONNX provider settings, models come from a pinned registry, and stored vectors and reranker scores stay unchanged. |
| [`ADRs/17_mcp_namespace_via_public_get_http_request.md`](../ADRs/17_mcp_namespace_via_public_get_http_request.md) | Why MCP tool closures resolve the caller namespace through FastMCP's public `get_http_request()`, why only `RuntimeError` falls back to the default namespace, and which test guards FastMCP upgrades (partially supersedes ADR 09's private `_current_http_request` mechanism and its import regression test). |
| [`ADRs/C4-hyde-external-llm-dependency.md`](../ADRs/C4-hyde-external-llm-dependency.md) | HyDE's external-LLM dependency: opt-in gating, privacy tradeoffs, and fail-open behavior on provider error. *Its "422 for a missing package" and its 2000-character query cut are superseded by [ADR 19](../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md).* |
| [`ADRs/C5-rag-fusion-external-llm-dependency.md`](../ADRs/C5-rag-fusion-external-llm-dependency.md) | RAG Fusion's external-LLM dependency, privacy tradeoffs, and mutual exclusion with HyDE. *Its "422 for a missing package" and its 2000-character query cut are superseded by [ADR 19](../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md).* |
| [`ADRs/C6-local-llm-provider.md`](../ADRs/C6-local-llm-provider.md) | Why `llama_cpp` is a fifth query-expansion provider (HyDE, RAG Fusion, graph enrichment) rather than a generic OpenAI-compatible provider. *Its adapters, enrichment factory and protocols, and the `claude_cli` graph deferral, are superseded by [ADR 19](../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md).* |
| [`ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md`](../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md) | Why HyDE, RAG Fusion, graph enrichment and collection descriptions share one consumer-owned LLM client (five providers, per-feature context windows, locked-down `claude_cli`), and why descriptions are provider-based, off by default, manual-wins, lifecycle-managed, exported in manifest version 2 and written through one operation that also refreshes the routing vector (partially supersedes ADR C4, C5, C6, 12 and 07). *Later decisions are dated entries in its Amendments section.* *Its MCP schema label rule for `description` is superseded by [ADR 21](../ADRs/21_one_collection_detail_and_one_way_to_list_collections.md).* |
| [`ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md`](../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) | Why `archon_search/services/` is the application layer (search budget, request HyDE, validators and the authz policy moved out of `server/`), why two new in-repo test files enforce it (an import-boundary scan with a ratcheting allowlist, which also checks moved authz names, and an interface-parity registry with waivers), and what is not enforced. |
| [`ADRs/21_one_collection_detail_and_one_way_to_list_collections.md`](../ADRs/21_one_collection_detail_and_one_way_to_list_collections.md) | Why one collection detail serves REST, MCP and the CLI, why `get_collections_meta` is removed with no REST twin, and why the router takes its metadata from its caller (partially supersedes ADR 04, 07 and 19). |
| [`ADRs/22_model_switch_in_place_with_a_restore_point.md`](../ADRs/22_model_switch_in_place_with_a_restore_point.md) | Why a model change rebuilds from saved text and switches the vectors of the live table behind a tagged restore point: the settle rule, quarantine and readers that wait out the switch. |

## Security Guide

Security-focused documentation for security engineers, IT admins, and reviewers signing off a deployment.

| File | Purpose |
| --- | --- |
| [`SecurityGuide/01_threat_model.md`](../SecurityGuide/01_threat_model.md) | Assets, trust boundaries, in-scope and out-of-scope threats for v1. |
| [`SecurityGuide/02_authentication_and_keys.md`](../SecurityGuide/02_authentication_and_keys.md) | Bearer auth, default + per-namespace keys, key file permissions, live + legacy key rotation (D7). |
| [`SecurityGuide/03_authorization_and_acl.md`](../SecurityGuide/03_authorization_and_acl.md) | Namespace scoping, per-chunk ACL semantics, what ACL does not do. |
| [`SecurityGuide/04_telemetry_privacy.md`](../SecurityGuide/04_telemetry_privacy.md) | Opt-in telemetry, no-raw-query invariant, retention, `doc_id` leak risk. |
| [`SecurityGuide/05_network_exposure_and_tls.md`](../SecurityGuide/05_network_exposure_and_tls.md) | Loopback default, no native TLS, wildcard CORS, reverse-proxy guidance. |
| [`SecurityGuide/06_hardening_checklist.md`](../SecurityGuide/06_hardening_checklist.md) | Pre-production checklist with verification commands. |

## Backlog

| File | Purpose |
| --- | --- |
| [`Backlog/01_competitive_analysis_field.md`](../Backlog/01_competitive_analysis_field.md) | Competitive analysis (field-level). |
| [`Backlog/02_competitive_analysis_marveen.md`](../Backlog/02_competitive_analysis_marveen.md) | Competitive analysis (Marveen). |
| [`Backlog/03_world_class_roadmap.md`](../Backlog/03_world_class_roadmap.md) | Long-form roadmap for reaching world-class retrieval quality. Graph track E2b–E2j complete as of 2026-07-12. |
| [`Completed/e0-ux-limitations-and-file-type-gaps-brief.md`](../Completed/e0-ux-limitations-and-file-type-gaps-brief.md) | E0 audit index: 14 user-facing limitations and 8 file-type gaps vs R2R. |
| [`Completed/e0a-file-type-completeness-brief.md`](../Completed/e0a-file-type-completeness-brief.md) | E0a: markitdown core dep + 8 missing file extensions. |
| [`Completed/e0b-silent-failure-transparency-brief.md`](../Completed/e0b-silent-failure-transparency-brief.md) | E0b: HyDE fallback signal, ANTHROPIC_API_KEY env, FAILED_EXPIRED state, telemetry truncation. |
| [`Completed/e0c-api-surface-fixes-brief.md`](../Completed/e0c-api-surface-fixes-brief.md) | E0c: list_documents pagination, max_fanout config, top_k operator cap. |
| [`Completed/e0d-pdf-large-file-support-brief.md`](../Completed/e0d-pdf-large-file-support-brief.md) | E0d: PDF streaming ingest + configurable size guard. |
| [`Completed/e0e-multi-collection-filters-brief.md`](../Completed/e0e-multi-collection-filters-brief.md) | E0e: lift multi-collection filter v1 restriction. |
| [`Backlog/2026-10-30-010-llm-collection-descriptions-brief.md`](../Backlog/2026-10-30-010-llm-collection-descriptions-brief.md) | Provider-based collection descriptions and a shared LLM client (LCD): the brief, its [team plan](../Backlog/2026-10-30-010-llm-collection-descriptions-team-plan.md), [task breakdown](../Backlog/2026-10-30-010-llm-collection-descriptions-tasks.md) and `Backlog/api-contracts/*llm-collection-descriptions*` contracts. Delivered; each "Revised after implementation" note records where the shipped feature differs. Decision record: [ADR 19](../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md). |
| [`Backlog/interface-parity/roadmap.md`](../Backlog/interface-parity/roadmap.md) | Interface-parity roadmap: every feature on REST, MCP and CLI through one implementation in `services/`, as ordered slices S0-S33 with waivers and a decisions log. S0 (service-layer foundation): its [brief](../Backlog/interface-parity/00_service_layer_foundation_brief.md), [team plan](../Backlog/interface-parity/00_service_layer_foundation-team-plan.md) and [task breakdown](../Backlog/interface-parity/00_service_layer_foundation-tasks.md) and `Backlog/interface-parity/00_service_layer_foundation-c*.tsp` contracts; S1 (search): its [brief](../Backlog/interface-parity/01_search_brief.md), [team plan](../Backlog/interface-parity/01_search-team-plan.md) and [task breakdown](../Backlog/interface-parity/01_search-tasks.md); S2 (search_with_context): its [brief](../Backlog/interface-parity/02_search_with_context-brief.md), [team plan](../Backlog/interface-parity/02_search_with_context-team-plan.md) and [task breakdown](../Backlog/interface-parity/02_search_with_context-tasks.md) and the `02_search_with_context-c*.tsp` contracts in [`tsp_contract/`](../../tsp_contract/) (the REST one, `02_search_with_context-c5-rest-search-with-context.tsp`, with its compiled `.openapi.yaml` beside it); S3 (explain): its [brief](../Backlog/interface-parity/03_explain-brief.md), [team plan](../Backlog/interface-parity/03_explain-team-plan.md) and [task breakdown](../Backlog/interface-parity/03_explain-tasks.md) and the `03_explain-c*.tsp` contracts in [`tsp_contract/`](../../tsp_contract/) (the REST one, `03_explain-c5-rest-explain.tsp`, with its `.openapi.yaml`). S4 (route): its [brief](../Backlog/interface-parity/04_route-brief.md), [team plan](../Backlog/interface-parity/04_route-team-plan.md) and [task breakdown](../Backlog/interface-parity/04_route-tasks.md) and the `04_route-c*.tsp` contracts in [`tsp_contract/`](../../tsp_contract/) (the REST one, `04_route-c5-rest-route.tsp`, with its `.openapi.yaml`). S5 (jobs get and list): its [brief](../Backlog/interface-parity/05_jobs_get_and_list-brief.md), [team plan](../Backlog/interface-parity/05_jobs_get_and_list-team-plan.md) and [task breakdown](../Backlog/interface-parity/05_jobs_get_and_list-tasks.md). S6 (job resume and cancel): its [brief](../Backlog/interface-parity/06_job_resume_and_cancel-brief.md), [team plan](../Backlog/interface-parity/06_job_resume_and_cancel-team-plan.md) and [task breakdown](../Backlog/interface-parity/06_job_resume_and_cancel-tasks.md) and the `06_job_resume_and_cancel-c*.tsp` contracts in [`tsp_contract/`](../../tsp_contract/) (the REST one, `06_job_resume_and_cancel-c5-rest-resume-cancel.tsp`, with its `.openapi.yaml`). Decision record: [ADR 20](../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md). |
| [`Backlog/store_cleanup_plan.md`](../Backlog/store_cleanup_plan.md) | `store.py` clean-code remediation: work slices with a proposed dependency order and a per-slice doc checklist. Unowned, unscheduled. |
| [`Backlog/pytorch-runtime-plan.md`](../Backlog/pytorch-runtime-plan.md) | RT1: replace fastembed/ONNX Runtime with PyTorch for the embedder and reranker, phase by phase, with its implementation status. |

## Completed

`Documentation/Completed/` holds finished work items that have been resolved and closed: completed feature briefs, resolved bug reports confirmed "not a product defect," and other work items that no longer require active tracking. These files may be deleted from the working tree once either (a) their content is fully superseded by code, tests, or updated documentation, or (b) they were triaged as "not a product defect" and the environmental condition is documented or guarded against; git history is the preservation mechanism. Do not edit files in `Completed/` — if a resolved finding resurfaces, open a new backlog item instead.

## Root-level docs

| File | Purpose |
| --- | --- |
| [`quick_start.md`](../quick_start.md) | 5-minute onboarding for new contributors. |
| [`docker-test-runner.md`](../docker-test-runner.md) | Docker test runner and dev-shell — running the full test suite (including smoke + graph extras) in a container; `archon-test-runner` and `archon-dev-shell` services. |
| [`../../BREAKING.md`](../../BREAKING.md) | BREAKING.md — compatibility contract; every release that changes an existing API contract adds an entry here. |
| [`../../CHANGELOG.md`](../../CHANGELOG.md) | Per-release changelog; generated and prepended by `release.sh` via git-cliff. Do not edit by hand. |
| [`../../cliff.toml`](../../cliff.toml) | git-cliff configuration — commit grouping, tag pattern, and CHANGELOG.md rendering rules. |

## Contribution guide

### Adding a new document

1. **Pick the right bucket.** Architecture lives under `Architecture/`, decisions under `ADRs/`, backlog items under `Backlog/`. Anything else needs discussion in PR review first.
2. **Number the file.** Architecture: extend the existing numeric range with a 10-step gap (e.g. next testing-adjacent doc → `230_…`, since `220_accessibility_and_internationalization.md` is taken). ADRs: monotonically increasing two-digit prefix. Use lowercase, snake-cased filenames.
3. **Write the metadata header.** Every doc starts with a 4-line header followed by a single H1, then 3–5 principles up front:
   ```
   Purpose: <one sentence>
   Audience: <who reads this>
   Status: Draft | Active | Deprecated
   Last reviewed: YYYY-MM-DD / Next review: YYYY-MM-DD
   ```
4. **Update this index.** Add a row in the correct table with a one-line purpose and a relative link. PRs that add docs without updating this index should not be merged — this is a policy, not a CI-enforced gate (no workflow under `.github/workflows/` currently lints the index). #Unverified
5. **Cross-link contextually.** Reference neighbouring docs with relative paths in a "Related documents" section at the bottom and inline where it helps the reader.
6. **Use Mermaid for diagrams.** Embed fenced ` ```mermaid ` blocks; do not check in rendered images unless the diagram cannot be expressed in Mermaid.
7. **Trace to code.** Where the doc describes behaviour, name the module/file/function so future readers can verify. Never paraphrase code rules without a pointer.
8. **Respect existing terminology.** Collection, namespace, ACL, centroid, pipeline have specific meanings — see [`110_component_catalog_and_layer_breakdown.md`](./110_component_catalog_and_layer_breakdown.md).

### Updating an existing document

- Bump `Last reviewed` and `Next review` whenever the content changes materially.
- If a doc becomes inaccurate, prefer fixing it in the same PR as the code change. Stale docs are a release blocker only when they document a public surface (REST/MCP/CLI/config).
- Breaking surface changes also require a `BREAKING.md` entry — see [`/BREAKING.md`](../../BREAKING.md).

### Maintenance and review cadence

| Document kind | Cadence | Owner |
| --- | --- | --- |
| Architecture (`100`–`299`) | Quarterly | Maintainer of the affected module |
| Technical reference (`500`–`699`) | Bi-annual | Whoever last shipped a related change |
| Process and meta (`000`–`099`, `990`) | Annual | Project lead |
| ADRs | Reviewed only when superseded; never edited after acceptance — supersede instead | Original author |

Review means: re-read end-to-end, fix what is wrong, bump the header dates, and open a PR even if the diff is small. A review with no diff is still a valid review — record it in the PR description.

## Related documents

- [`000_introduction_and_guiding_principles.md`](./000_introduction_and_guiding_principles.md) — start here if you are new.
- [`600_api_reference_or_public_interface.md`](./600_api_reference_or_public_interface.md) — public surface reference.
- [`/BREAKING.md`](../../BREAKING.md) — compatibility contract.
- [`/README.md`](../../README.md) — project-level readme.
