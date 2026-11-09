// C9 — Shared explain wire-schema module (Interface Adapters <-> Interface Adapters; removes the mcp.py -> routes_explain edge).
// The explain request/response models and constants leave routes_explain.py for a shared home in server/schemas.py (the S2 precedent: it already holds AclGateSchema, ExcludedCollectionSchema, ErrorDetail, SearchResultSchema), so MCP no longer imports routes_explain (ADR 20 rule 2; mcp.py still imports routes_export and routes_collections, whose allowlist edges stay, so the boundary test's count comment goes from eight to seven). The MODELS move with class names, docstrings, field order and defaults byte-identical, because Pydantic names and docstrings are published in both frozen OpenAPI snapshots. What is NOT a verbatim move: the constructors tied to the pipeline candidate (ExplainResponse.from_pipeline_result, the two from_candidate, from_breakdown) are gone and become the one render below (server/schemas.py render_explain_outcome, with _render_near_miss and _routing_explain as its helpers); GraphProvenanceResponse.from_provenance and ExplainResult.from_hit (now taking the service's ExplainHit) still exist, and the breakdown is ExplainScoreBreakdown.model_validate(candidate.score_breakdown, from_attributes=True); and the request model's validators call the service normaliser rules (C2) so the validation texts live once, in the service. No re-export from routes_explain.py; every importer is re-pointed.
namespace SharedExplainSchemasContract;

// What moves (unchanged): ExplainRequest, ExplainResponse, ExplainResult, ExplainNearMiss, ExplainScoreBreakdown, RoutingExplain, RoutingCandidate, RagFusionSubQueryResult, GraphProvenanceResponse, TraversalStepResponse, and the _final_score helper (reranker score else rrf score).
// What moves with them (constants, next to the service error constants): EXPLAIN_FAILED_DETAIL, ROUTING_UNAVAILABLE_DETAIL, ROUTING_UNAVAILABLE_CODE. _EXPLAIN_500_DESCRIPTION stays in the route (OpenAPI text).
// What is deleted: the _SEARCH_TIMEOUT_SECONDS aliases in routes_explain.py and mcp.py (only explain used them).
interface ExplainRendering {
  // ONE render, server/schemas.py render_explain_outcome(outcome), from the service outcome (C1) to the response model, used by REST and MCP, replacing ExplainResponse.from_pipeline_result and its twelve keyword arguments. Results go through ExplainResult.from_hit(ExplainHit); near-misses through the module-level _render_near_miss(candidate) (no text, no gate); the routing record through _routing_explain(record). REST wraps the dump in a JSON response and MCP dumps with nulls kept; both omit stage_timings_ms when it is None.
  render(outcome: ExplainOutcomeRef): ExplainResponseRef;
}

// Opaque references to C1's outcome and to the REST response model (C5).
model ExplainOutcomeRef {}
model ExplainResponseRef {}
