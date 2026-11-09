// C2 — ServiceError kinds for explain and the explain normaliser (Use Cases; the adapters' error tables read it).
// ADR 20 does not mention explain's errors: reusing ServiceError and extending the closed ServiceErrorKind set for explain is THIS plan's decision (plan Q11), recorded in the new ADR 20 Amendment. The six kinds below are the ONLY additions; the existing twelve keep their codes, fixed details and telemetry. Each new kind is added to the three exhaustive REST tables (the match ending in assert_never in server/routes_search.py, server/routes_search_with_context.py and server/routes_explain.py) and pinned in tests/services/test_service_error.py; tests/server/test_routes_search_service_adapter.py (line 169) asserts its table covers exactly set(ServiceErrorKind), so it gains the six rows.
namespace ExplainServiceErrorContract;

// Existing kinds explain also raises (unchanged): validation, invalid_graph_mode, graph_disabled, scope_filter_graph_mode_incompatible, invalid_scope_filter, graph_communities_not_built, not_found, metadata_store_error, embedder_not_ready, timeout.
// Explain does NOT use hyde_failed or internal: their fixed text is "search failed", while REST explain answers "explain failed" as a JSON 500.
enum NewServiceErrorKind {
  // Any unexpected failure of an explain call (HyDE resolution included). Fixed detail "explain failed"; REST JSON 500 {"detail": "explain failed"}; MCP code internal_error.
  explain_failed,
  // A pipeline stage failed (ExplainStageError). Detail is built from typed data only: "<stage> error: <ExceptionTypeName>"; the original exception goes to the log, never the wire. REST JSON 500; MCP internal_error with the same text.
  explain_stage_failed,
  // Loading the collection's embedder failed for a reason other than not-ready (plan Q11, Q8, S27). Fixed detail "explain failed"; code internal_error (MCP unchanged). REST keeps today's PLAIN-TEXT 500 "Internal Server Error" (the body Starlette sends when the exception escapes the route today), rendered by REST's own table as search renders its `internal` kind; no JSON body. Telemetry internal_error (new on REST).
  embedder_load_failed,
  // Routing could not complete (router or embedding failure). Detail ROUTING_UNAVAILABLE_DETAIL, code service_unavailable. REST 503 without Retry-After; MCP now answers service_unavailable (was internal_error).
  routing_unavailable,
  // graph_mode (ANY mode) given with a `collections` list (one name included; REST and MCP both reject it today). Detail "graph_mode is not supported with multi-collection fanout; use a single collection" (REST's text); REST 422 plain detail; MCP code graph_mode_multi_collection_unsupported, kept.
  graph_mode_multi_collection_unsupported,
  // The caller's namespace holds no collection to route to. Fixed detail "no collections available"; code not_found; REST 404.
  no_collections_available,
}

// The wire code per kind that MCP shows (McpErrorResponse(error=detail, code=code), no per-kind branch, ADR 20). REST maps kind -> status in its own table.
model KindWire {
  kind: string;
  code: string;
  // Fixed text, or "built from typed data" for the kinds whose detail names a typed value.
  detail: string;
  rest_status: int32;
  // Value of the Retry-After header; only embedder_not_ready (30 s).
  retry_after_seconds?: int32;
  // Telemetry the service records once for this kind: none, or status + error_kind (see C4).
  telemetry?: string;
}

// ORDER of validation is the effective order REST applies (roadmap D10: REST is the reference; "service order is canonical" as in S1). REST validates in three phases: the request model's FIELD rules (server/schemas.py ExplainRequest: the framework reports every failing field rule at once, the service reports the first), then its model rule (the after-validator), then the handler body, whose rules now live in services/explain_command.py normalize_explain_command. The service runs the same rules in the same sequence; the first failing rule wins:
//   1. query: strip, non-empty                      -> validation            (field rule)
//   2. collection / collections: strip, non-blank names, de-duplicate (order kept), non-empty list -> validation   (field rules)
//   3. top_k below 1                                 -> validation ("top_k must be at least 1")   (field rule, Field(ge=1))
//   4. graph_mode not in the set                     -> invalid_graph_mode    (field rule, the GraphMode type)
//   5. collection together with collections          -> validation            (model rule)
//   6. rerank=false with more than one distinct collection -> validation ("reranking cannot be disabled for multi-collection search in v1")   (model rule)
//   7. collection count above max_fanout             -> validation (fanout_exceeded_detail)        (handler body)
//   8. top_k above top_k_max                         -> validation (top_k_exceeded_detail)         (handler body)
//   9. scope_filter syntax                           -> invalid_scope_filter
//  10. scope_filter with graph_mode                  -> scope_filter_graph_mode_incompatible ("scope_filter is not supported with graph_mode")
//  11. graph_mode while [graph].enabled is false     -> graph_disabled ("graph_mode requires [graph] enabled=true in server config")
//  12. graph_mode with collections (any mode)        -> graph_mode_multi_collection_unsupported
// Neither collection nor collections is NOT an error: it selects centroid routing. REST keeps its request model for rules 1-6 (framework 422 list, frozen OpenAPI). Rules 1, 2, 5 and 6 call the normaliser (normalize_query, normalize_collection, dedupe_collections, check_explain_selection, via _call_normaliser, the S2 pattern), so those texts live once. Rules 3 and 4 are Pydantic constraints in server/schemas.py ExplainRequest (Field(ge=1) on top_k, the GraphMode type); normalize_explain_command repeats them for MCP and the CLI with the texts TOP_K_BELOW_MINIMUM_DETAIL and INVALID_GRAPH_MODE_DETAIL (services/search_command.py). MCP's texts for rules 11, 10 and 12 and for a whitespace collection name change to these REST texts, and its generic "invalid explain request" for a rejected query or pinned collection (rules 1-2) becomes the failing rule's own fixed text (BREAKING.md texts entry, plan Q22); its rules 3 and 4 texts ("top_k must be at least 1", "graph_mode must be one of [...]", INVALID_GRAPH_MODE_DETAIL at services/search_command.py line 44) already were the service's strings, so they do not change.
model ExplainValidationOrder {
  steps: string[];
}

// Pipeline exceptions -> kinds (the service's failure mapping; a CancelledError and every BaseException pass through):
//   CollectionNotFoundError (all names unknown)  -> not_found
//   MetadataLookupError / store failure -> metadata_store_error (an invalid pinned name is not_found: explain's lookup runs search's name pre-check first, plan Q4)
//   FanoutTimeoutError                           -> timeout
//   EmbedderNotReadyError (the cache call on the pinned and routed paths; it cannot occur on a fan-out, which never uses the cache, plan Q5) -> embedder_not_ready
//   any other failure while loading the collection's embedder -> embedder_load_failed
//   GraphCommunitiesNotBuiltError                -> graph_communities_not_built (text rendered from the typed collection; identical to str(exc), checked in pipeline.py)
//   ExplainMultiCollectionNoRerankError          -> NOT mapped (map_failures in services/service_steps.py has no branch; it would fall to explain_failed). Unreachable: normalize_explain_command rejects rerank=false with several collections first (rule 6).
//   ExplainStageError                            -> explain_stage_failed
//   any other Exception                          -> explain_failed
model PipelineFailureMapping {
  rules: string[];
}
