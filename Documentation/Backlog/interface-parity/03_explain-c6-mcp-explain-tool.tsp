// C6 — MCP `explain` tool (client <-> server over MCP/JSON-RPC at /mcp). A tool call, not a REST route, so core constructs only and no OpenAPI (as 01_search-c6-mcp-search-tool.tsp).
// Thin adapter: resolve the caller (fail closed, ADR 17, before building anything), build ExplainCommand, call ExplainService.explain (C1), render the outcome through the shared explain schema module (C9), turn ServiceError into McpErrorResponse(error=detail, code=code) with no per-kind branch (ADR 20).
namespace McpExplainToolContract;

// The tool signature does not change (checked by the field-level parity, C10).
model ExplainToolArguments {
  query: string;
  collection?: string;
  collections?: string[];
  top_k: int32;
  rerank: boolean;
  hyde: boolean;
  rag_fusion: boolean;
  graph_mode?: string;
  scope_filter?: string;
}

// Success: the REST ExplainResponse JSON (C9), dumped with nulls kept, with stage_timings_ms omitted when None. A response that fails its own schema answers the fixed schema_validation_error ("explain response failed schema validation", mcp.py _INVALID_EXPLAIN_RESPONSE_DETAIL, kept) and is logged, never sent.
// Error: {error: detail, code: code}. The codes below are kept exactly (agents branch on them); the rest follow ServiceError kinds (C2).
enum KeptErrorCode {
  invalid_graph_mode,
  graph_disabled,
  scope_filter_graph_mode_incompatible,
  graph_mode_multi_collection_unsupported,
  timeout,
  embedder_not_ready,
}

// The convergence rules (what changes for MCP; eleven BREAKING.md entries, plan Q22: the brief's nine, then the error texts, then the error telemetry):
//   the brief's nine: embedding_model filled; stage_timings_ms on fan-out when enabled; telemetry on fan-out success; blank query rejected on fan-out; metadata_store_error on the single and routed paths (an invalid pinned name included, plan Q4; the fan-out already answered it); service_unavailable for routing failure; not-found text "collection not found" (the name is no longer echoed); no default_collection fallback and no SearchConfig() default (without a config the tool answers the fixed "explain failed" / internal_error and logs, as `search` does); validation order follows the service (C2);
//   error texts, one entry (differences 14-19): the generic "invalid explain request" (mcp.py line 936: blank query, top_k below 1 and the other request-model rules) becomes the failing rule's own fixed text, for example "query must not be empty" or "top_k must be at least 1" (still no echo of the input); graph_disabled "graph_mode requires [graph] enabled=true in server config" (was without "in server config"); scope_filter with graph_mode "scope_filter is not supported with graph_mode" (was a longer text); graph_mode with collections "graph_mode is not supported with multi-collection fanout; use a single collection" (was "... (collections parameter)"); a whitespace collection name "collection names must not be empty or whitespace" (was "... must not be whitespace"); the codes are unchanged; the invalid_graph_mode text "graph_mode must be one of [...]" (mcp.py line 799) is already the service's string (search_command.py line 43) and does not change;
//   error telemetry, one entry: a fan-out metadata failure and a fan-out timeout are recorded (status timeout for the timeout), and embedder_not_ready is recorded; none was before (MCP already records an unexpected and a stage failure on a fan-out).
//   metadata_store_error carries an agent-side cost: BREAKING.md line 364 tells agents to treat it as retryable, but a bad collection name now answers it on explain while `search` answers not_found for the same name; the entry says so plainly (plan Q4).
// Kept on purpose, no entry: a response that fails its own schema answers schema_validation_error (the adapter's render failed, as `search` does; REST answers its plain-text 500), and an invalid graph_mode value answers invalid_graph_mode (REST answers its framework 422 list).
// Not a change: embedder_not_ready on the fan-out path (a fan-out never uses the embedder cache, so it cannot occur; plan Q5, withdrawn). A rejected query is never echoed (fixed texts only).
// The tool may not import services.validators, services.request_hyde, services.search_budget or telemetry.entry, nor call a helper that does (adapter-thinness test, extended to `explain`). The helpers only explain used are deleted: _enqueue_internal_error, _resolve_embedder_by_model, _validate_scope_filter (and the _check_scope_filter import).
model McpExplainRules {
  rules: string[];
}
