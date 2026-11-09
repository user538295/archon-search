// C4 — Explain telemetry, recorded once per outcome in the service (Use Cases <-> telemetry writer).
// Label EndpointKind.explain (already in the entry enum; no new enum value, no new field; the structural no-raw-query invariant of ADR 05 is untouched: the entry factories have no query parameter, the service logs collection names and exception type names only).
namespace ExplainTelemetryContract;

enum Outcome {
  success,
  timeout,
  internal_error,
  not_recorded,
}

// What is recorded per result. Success uses the explain-specific factory (collection, result count, latency, correlation id, RAG Fusion fields; NO doc ids, unlike search). Failures use the shared error factory with this endpoint label.
model Recording {
  situation: string;
  outcome: Outcome;
  // For success: the chosen collection, or "" for a fan-out or when routing picked none (REST's value today, kept on every interface).
  collection?: string;
}

// Rows (the shared ServiceError telemetry table applies; decided in plan Q8):
//   success, any path, on REST, MCP (new for fan-out) and via the CLI -> success
//   FanoutTimeoutError (kind timeout)                                  -> timeout     (REST recorded internal_error/other before: a telemetry-only REST change; MCP recorded nothing before)
//   explain_failed, explain_stage_failed, routing_unavailable          -> internal_error (REST already records them; MCP already records an unexpected and a stage failure on every path, a fan-out included, and a routing failure on the routed path; routing_unavailable cannot occur on a fan-out: no change for any of them)
//   metadata_store_error                                               -> internal_error (REST already records it; MCP records it on its single and routed paths, and starts recording it on a fan-out)
//   embedder_not_ready, embedder_load_failed                           -> internal_error (both new on REST; MCP records embedder_load_failed today and starts recording embedder_not_ready; neither can occur on a fan-out, which never uses the embedder cache)
//   validation kinds, not_found, no_collections_available, graph_communities_not_built -> not_recorded
// A writer failure never aborts the response. The stage-timings log record keeps collection "" for a fan-out.
model TelemetryRows {
  rows: Recording[];
}
