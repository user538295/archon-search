// C3 — Steps shared with search, and the explain-specific steps (Use Cases, internal) plus the pipeline seam (Use Cases <-> core).
// "Reused rather than copied": the steps of SearchService live in archon_search/services/service_steps.py as module-level functions, shared by search, search_with_context and explain. Where explain differs, the shared step takes the difference as a parameter.
// Shared as they are: lookup_collection (search's name pre-check included: an invalid pinned name is not_found before any store call, as is an unknown name; a store failure is metadata_store_error; plan Q4), enqueue (telemetry never breaks the request), elapsed_ms, build_acl_gate (takes a search hit OR a scored candidate: one builder for both; explain calls it once per top-level result, never for near-misses).
// Shared, parameterised by the caller: map_failures(run, fallback=...) (extended by C2; search passes internal, explain explain_failed); resolve_hyde(..., failure_kind, timeout, fts_only) (the caller passes its own timeout, the service module's own `_SEARCH_TIMEOUT_SECONDS` global, read at call time, and the kind a non-retryable failure becomes); log_failure / report_failure (the caller's FailureLogs lines say what each kind logs: explain keeps REST's `explain failed for ...`, `multi-collection explain failed`, `explain stage ... failed`, metadata and routing lines, so the runbook and 140_error_handling_strategy.md stay true, plan Q7); log_stage_timings / run_with_stage_timings (return the recorder's timings in StageTimed, not only log them: explain puts them in the response; None when the feature is off).
// Explain-private (archon_search/services/explain_service.py): ExplainService._select_embedder (embedder selection) and ExplainService._record_success (success recording). Two steps in all are explain-only.
interface ExplainSteps {
  // No search budget, NEVER the 0.5 s warm-up bound; never degrades to keyword-only; no embedder cache in the app -> the global embedder with a warning log (REST's behaviour; MCP used to fall back silently, which is log-only and has no BREAKING entry: the service has this one behaviour, plan S22).
  // Where the wait is: EmbedderCache.get_or_load returns quickly, because make_embedder is lazy (embedder.py lines 243-245, no weights are loaded) and runs through asyncio.to_thread. The cache's 120 s (_LOAD_WAIT_TIMEOUT_SECONDS) bounds only a call that waits for ANOTHER call's make_embedder (EmbedderNotReadyError -> embedder_not_ready kind) and is practically never the cold-start wait. The weights (and a possible model download) load on the FIRST embed: Embedder.embed -> asyncio.to_thread(backend.encode), under a threading.Lock in ModelEmbedder._load (embedder.py lines 91-105, 225-231). Explain puts no timeout on that embed; WARMUP_TIMEOUT_SECONDS (300 s) applies only inside WarmupCoordinator.warmup(), which explain's path never calls.
  // When a client abandons the call, the server cancels only the waiting request: the asyncio.to_thread worker cannot be cancelled, keeps loading and fills the cached embedder, so a retry joins the same load (the cold start is not restarted). Any other load failure -> embedder_load_failed kind (REST keeps its plain-text 500).
  selectEmbedderUnbounded(collectionModel: string): string;
  // HyDE with embedder_warm=true (no keyword-only degrade, no warm-up); bounded only by the HyDE 30 s cap. No run_within_budget around explain: there is no 30 s search budget (brief Out of Scope).
  resolveHydeWarm(): string;
  // The ACL-gate builder is NOT an explain variant: service_steps.build_acl_gate serves search hits and scored candidates alike. Explain builds the gate once per top-level result (never near-misses); no separate step exists.
  // Search's success recorder writes doc ids; explain uses ExplainService._record_success with its own telemetry factory (EndpointKind.explain, TelemetryEntry.from_explain_result, no doc ids, C4).
  recordExplainSuccess(): string;
}

// The routing step, new to services/ (ExplainService._run_routed and _rank; today copied in both adapters). Uses the public pipeline.global_embedder only (never the private attribute MCP used), the namespace-filtered collection list as the ACL boundary, and MultiCollectionRouter.rank_with_scores unchanged. Only the embed and rank steps map to routing_unavailable; a failure of the metadata listing (get_all_collections_meta) is metadata_store_error; no collections -> no_collections_available. The router's search_url is unused on this path.
model RoutingStep {
  chosen_collection: string;
  candidates: string[];
}

// Pipeline seam (unchanged signature): SearchPipeline.explain. The service validates first because the pipeline raises ValueError for graph_mode with collections and for neither/both selections.
// Routing-vector reuse (plan Q1, decided): the routing vector is passed as query_vector only when HyDE produced none, graph_mode is absent and the chosen collection's model equals the configured model; otherwise the query is embedded again. A test pins that the results equal the embed-twice results; if it shows any difference, embed twice.
model PipelineExplainCall {
  collection?: string;
  collections?: string[];
  top_k: int32;
  rerank: boolean;
  // The embedder is passed for single and routed calls only; a fan-out passes none and the pipeline embeds with the global embedder.
  pass_embedder: boolean;
  query_vector?: float32[];
}
