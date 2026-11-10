// C3 — The shared steps RouteService reuses from S1-S3, and where its collaborators come from. Use Cases internal; Use Cases <-> core (SearchPipeline, MultiCollectionRouter).
// Reused unchanged: map_failures (any exception that is not already a ServiceError becomes the fallback kind), report_failure and enqueue (service-side failure log + telemetry), elapsed_ms, log_stage_timings, FailureLogLine / FailureLogs. NOT reused: lookup_collection (route lists a namespace, it never looks one collection up; the brief's "collection lookup" reuse is really pipeline.get_all_collections_meta, see plan Contradictions) and normalize_query's stripped return value (C1).
// Changed: run_with_stage_timings and log_stage_timings (services/service_steps.py) type their collection label as a string; /route logs the record with `collection: null` today and tests/server/test_stage_timings_handlers.py pins `rec.collection is None`, so the label must admit null (a type change only; every other caller passes a string as before). Route runs with log_on_failure=true so timeout and internal failures still log their partial timings, as the handler does today; validation errors happen before the timed run and log none.
// Collaborators: the namespace's collections come from SearchPipeline.get_all_collections_meta(namespace) (pipeline.py), which is store.get_all_collections_meta() filtered by namespace, exactly REST's read (the pipeline's store IS app.state.search_store: app.py:1418-1419, pipeline.py:542). The embedder is SearchPipeline.global_embedder, the object REST reads as app.state.embedder (app.py:1352, 1375, 1420; pipeline.py:543, 612). The pinned names are path_to_collection_name over config.pinned_collections (archon_search/sync.py), filtered to the namespace's names.
// The router factory stays a module-level seam of the service module (the S2/S3 rule: tests patch the service module, adapters keep no alias): called once per request with the same keyword arguments as today (config, shortlist size, embedder, initial_metadata), seeded with the namespace's collections (an empty list is a seeded cache: MultiCollectionRouter checks `is not None`, router.py:73-75, 103-104, so no self-HTTP fetch), strategy and description weight passed through from config (ADR 07). One router instance per call, never shared: it keeps per-call state (last_routable_names, decomposer_was_invoked). The REST fallback that built a throwaway ModelEmbedder when app.state.embedder was absent is dropped (a test-harness-only path).
// Timeout rule: a TimeoutError raised anywhere in the run (the 30 s wait_for or any other source) becomes ROUTING_TIMED_OUT, as today's handler catches it around its whole try block (routes_route.py:164). Every other exception becomes ROUTE_FAILED (log text keeps REST's "route handler failed: <ExceptionType>", type name only).
namespace RouteSharedStepsContract;

model CollectionMeta {
  name: string;
  `namespace`: string;
  description: string;
  active_embedding_model: string;
}

model RouterArguments {
  // Caller's `slots`, or config.routing_shortlist_size.
  shortlist_size: int32;
  // Only the caller's namespace; possibly empty.
  initial_metadata: CollectionMeta[];
  // config.routing_strategy: "centroid" | "hybrid"; config.routing_description_weight; config.routing_confidence_threshold; config.embedding_model.
  strategy: string;
}

interface RouteSteps {
  listNamespaceCollections(`namespace`: string): CollectionMeta[];
  pinnedNamesIn(collections: CollectionMeta[]): string[];
  // Called with keyword arguments query, pinned_names, available_slots (= shortlist_size); returns the pre_context and leaves last_routable_names and decomposer_was_invoked on the router.
  rank(query: string, pinned_names: string[], available_slots: int32): string | null;
}
