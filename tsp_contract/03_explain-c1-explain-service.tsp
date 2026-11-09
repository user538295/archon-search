// C1 — Explain command, outcome and service (Interface Adapters <-> Use Cases).
// Logical seam: what REST and MCP hand to ExplainService.explain and what they get back. No transport type crosses it. Failures are ServiceError only (C2). New class ExplainService in services/, beside SearchService; built by new container factories (a per-request one from app.state for REST, a lazy one for MCP), as SearchService is.
namespace ExplainServiceContract;

enum GraphMode {
  naive,
  local,
  global,
  ppr,
}

// The resolved caller (services/authz AuthIdentity). Adapters resolve it and refuse a missing identity BEFORE calling the service (ADR 09, ADR 17).
model Caller {
  `namespace`: string;
  admin: boolean;
}

// Raw, adapter-normalised input with REST's field names (ExplainRequest). The service owns the canonical validation (C2).
// Not carried, on purpose: filters, include_metadata, acl_context (explain always returns metadata and acl_gate; brief Out of Scope).
model ExplainCommand {
  // The service strips it; empty after stripping is a validation error (now on every interface and every path).
  query: string;
  // At most one of `collection` or `collections`; NEITHER is valid and means centroid routing (unlike search, which requires one).
  collection?: string;
  collections?: string[];
  // Default 5 (EXPLAIN_TOP_K_DEFAULT in services/explain_command.py), the explain default: never `top_k_return`. The CLI omits the key and REST/MCP apply 5 when the field is absent.
  top_k: int32 = 5;
  // Defaults of services/explain_command.py ExplainCommand: rerank true, hyde false, rag_fusion false.
  rerank: boolean = true;
  hyde: boolean = false;
  rag_fusion: boolean = false;
  // A plain string, one of GraphMode; a value outside the set is the invalid_graph_mode ServiceError.
  graph_mode?: string;
  scope_filter?: string;
}

enum AclSource {
  frontmatter,
  sidecar,
  collection_default,
}

// The ACL provenance envelope, built once by the service for EVERY top-level result (no flag), never for near-misses. The source is sanitised against the valid set (VALID_ACL_SOURCES) here, once.
model AclGate {
  allowed_principals?: string[];
  source?: AclSource;
  sidecar_path?: string;
  warnings: string[];
}

// Required-nullable in archon_search/_diagnostics.py SearchScoreBreakdown (no defaults): every key is always present on the dataclass, `null` when the stage did not rank the candidate. Only rrf_score is non-null.
model ScoreBreakdown {
  vector_rank: int32 | null;
  vector_score: float64 | null;
  vector_score_kind: string | null;
  fts_rank: int32 | null;
  fts_score: float64 | null;
  fts_score_kind: string | null;
  rrf_score: float64;
  reranker_score: float64 | null;
}

model TraversalStep {
  entity: string;
  entity_id: string;
  relationship?: string;
  community_id?: string;
  chunk_id?: string;
}

model GraphProvenance {
  steps: TraversalStep[];
}

// The core candidate (archon_search/_diagnostics.ScoredSearchCandidate), carried raw. Adapters render their wire schema from it; the raw ACL provenance (acl_source, acl_sidecar_path, acl_warning) reaches the wire only through ExplainHit.acl_gate (C10 waives the three on REST and MCP).
model Candidate {
  doc_id: string;
  chunk_id: string;
  text: string;
  source_path: string;
  score_breakdown: ScoreBreakdown;
  collection: string;
  acl?: string[];
  file_type: string;
  indexed_at: string;
  updated_at: string;
  ingested_by: string;
  language: string;
  metadata: Record<string>;
  // archon_search/_diagnostics.GraphProvenance{steps: TraversalStep[]}; null on the non-graph path. An empty steps list is surfaced as-is.
  graph_provenance?: GraphProvenance;
  scopes?: string[];
  acl_source?: string;
  acl_sidecar_path?: string;
  acl_warning: string[];
}

// A top-level result: the candidate plus its gate (always present).
model ExplainHit {
  candidate: Candidate;
  acl_gate: AclGate;
}

// The routing decision, derived ONCE by the service (today built as wire models in both adapters). Present only when no collection was pinned.
model RoutingCandidate {
  collection: string;
  centroid_score?: float64;
}

model RoutingRecord {
  invoked: boolean;
  chosen_collection: string;
  confidence_threshold: float64;
  // True when the chosen collection has no score or a score below the threshold.
  chosen_below_threshold: boolean;
  candidates: RoutingCandidate[];
}

model ExcludedCollection {
  name: string;
  reason: string;
}

model RagFusionSubQuery {
  variant_index: int32;
  result_count: int32;
  top_doc_ids: string[];
}

// Everything an adapter needs to render the response; the derived fields are computed once here. Near-misses are raw candidates, with no gate and no text on the wire.
model ExplainOutcome {
  // Echo of the request flag.
  rerank: boolean;
  routing?: RoutingRecord;
  // The chosen collection; "" for a fan-out (several collections).
  collection: string;
  acl_filtered: boolean;
  results: ExplainHit[];
  near_misses: Candidate[];
  excluded_collections: ExcludedCollection[];
  // Single: the active model of the collection. Routed: the chosen collection's. Fan-out: the configured model. Never empty (MCP used to return "").
  embedding_model: string;
  hyde_applied: boolean;
  // Only when [observability].stage_timings_enabled; absent otherwise (the wire key is then omitted). The recorder spans the WHOLE flow (collection lookup, routing, embedder load, pipeline) with HyDE paused, as REST does today, for single, routed and fan-out calls.
  stage_timings_ms?: Record<float64>;
  rag_fusion_applied: boolean;
  rag_fusion_queries_used: int32;
  rag_fusion_attempted: boolean;
  rag_fusion_failure_reason?: string;
  rag_fusion_sub_queries?: RagFusionSubQuery[];
  graph_mode_applied?: GraphMode;
  ppr_entities_matched?: int32;
}

// One operation. Raises ServiceError (C2) for every failure; never an HTTP, FastMCP or Click type. CancelledError is never swallowed (client disconnect cancels the provider call, ADR 19).
interface ExplainService {
  explain(command: ExplainCommand, caller: Caller): ExplainOutcome;
}
