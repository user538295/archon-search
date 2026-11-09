import "@typespec/http";
import "@typespec/openapi";

using Http;
using OpenAPI;
// Regenerate the .openapi.yaml beside this file with TypeSpec 1.17.0. TypeSpec resolves @typespec/http from the .tsp file's own folder, so copy this file into Documentation/Backlog/interface-parity/api-contracts/ (its package.json and node_modules hold @typespec/compiler, @typespec/http, @typespec/openapi3; tsp_contract/ has none of its own), run there: tsp compile 03_explain-c5-rest-explain.tsp --emit @typespec/openapi3 --output-dir <tmp>, copy <tmp>/@typespec/openapi3/openapi.yaml back as 03_explain-c5-rest-explain.openapi.yaml and delete the copy.
// C5 — REST POST /explain (client <-> server). The seam the new CLI `explain` command consumes. STANDING contract: the route is rewritten as a thin adapter over ExplainService but its wire shape does NOT change (request and response schemas, status codes, Retry-After, OpenAPI shape). This file documents the existing frozen shape; both OpenAPI snapshots (tests/contract/openapi_snapshot.json and tests/server/openapi_snapshot.json) stay byte-identical, which is the check that nothing moved.
// The documented component names, `additionalProperties: false` on the request and response models, operationId (explain_endpoint_explain_post, set below with @operationId so the function keeps its name) and the handler docstring (published as the operation description, set below with @doc, kept verbatim) are the Pydantic ones. This TypeSpec rendering is logical: it does not reproduce titles or the Pydantic anyOf spelling (the 422 anyOf order differs from the snapshots: here HTTPValidationError, ErrorDetail, CodedErrorDetail; there HTTPValidationError, CodedErrorDetail, ErrorDetail), and the `format: int32` / `format: double` annotations in the yaml are TypeSpec's. The snapshots do not declare the text/plain 500 or the 503 Retry-After header (the route's responses= mapping has neither); this file models both because they are real behaviour of the route (routes_explain.py _error_response).
// Decided (plan Q4, Q8; Q5 is withdrawn): an invalid collection name now answers 404 collection not found, not 503 (explain's lookup keeps search's name check; the 404 response is already modelled below); the service owns the embedder-cache call (ExplainService._select_embedder), and the REST table maps the embedder_not_ready kind to 503 with Retry-After 30 (routes_explain.py _error_response; the fan-out never uses the cache); an embedder-load failure for any other reason keeps its plain-text 500 through the embedder_load_failed kind (plan Q11, modelled below as its own text/plain error); the other REST change is telemetry (a fan-out timeout is recorded `timeout`; embedder_not_ready and an embedder-load failure are now recorded), which is not part of this wire contract. No model below changes.
@service(#{ title: "Archon Search REST explain (S3, unchanged wire shape)" })
namespace ExplainRestApi;

// Inlined as an `enum` list on the wire, not a named component (the snapshots have no GraphMode schema).
alias GraphMode = "naive" | "local" | "global" | "ppr";

// Cross-field rules the request model enforces (framework 422 list): query and collection stripped and non-blank; collections non-empty with non-blank names, de-duplicated; collection and collections never both; collections with more than one distinct name need rerank true. Neither collection nor collections = centroid routing. Limits are checked against the operator's config in services/explain_command.py normalize_explain_command, not in the route: fan-out count above max_fanout and top_k above top_k_max (422 plain detail); there is no static maximum in the schema.
@extension("additionalProperties", false)
model ExplainRequest {
  query: string;
  collection?: string | null;
  collections?: string[] | null;
  @minValue(1)
  top_k?: int32 = 5;
  rerank?: boolean = true;
  hyde?: boolean = false;
  rag_fusion?: boolean = false;
  graph_mode?: GraphMode | null;
  scope_filter?: string | null;
}

alias AclSource = "frontmatter" | "sidecar" | "collection_default";

// Always present on top-level results; never on near-misses.
model AclGateSchema {
  allowed_principals?: string[] | null;
  source?: AclSource | null;
  sidecar_path?: string | null;
  warnings?: string[];
}

alias IngestedBy = "cli" | "http" | "watcher" | "reindex";

@extension("additionalProperties", false)
model ExplainScoreBreakdown {
  vector_rank: int32 | null;
  vector_score: float64 | null;
  vector_score_kind: string | null;
  fts_rank: int32 | null;
  fts_score: float64 | null;
  fts_score_kind: string | null;
  rrf_score: float64;
  // null when rerank is false.
  reranker_score: float64 | null;
}

@extension("additionalProperties", false)
model TraversalStepResponse {
  entity: string;
  entity_id: string;
  // At least one of relationship, community_id, chunk_id is set.
  relationship?: string | null;
  community_id?: string | null;
  chunk_id?: string | null;
}

@extension("additionalProperties", false)
model GraphProvenanceResponse {
  steps: TraversalStepResponse[];
}

@extension("additionalProperties", false)
model ExplainResult {
  doc_id: string;
  chunk_id: string;
  source_path: string;
  text: string;
  // The reranker score when present, else the rrf score.
  score: float64;
  breakdown: ExplainScoreBreakdown;
  file_type?: string = "";
  indexed_at?: string = "";
  updated_at?: string = "";
  ingested_by?: IngestedBy = "cli";
  language?: string = "";
  metadata?: Record<string>;
  acl?: string[] | null;
  collection?: string = "";
  graph_provenance?: GraphProvenanceResponse | null;
  acl_gate: AclGateSchema;
}

// Same as ExplainResult minus text, graph_provenance and acl_gate (structural absence).
@extension("additionalProperties", false)
model ExplainNearMiss {
  doc_id: string;
  chunk_id: string;
  source_path: string;
  score: float64;
  breakdown: ExplainScoreBreakdown;
  file_type?: string = "";
  indexed_at?: string = "";
  updated_at?: string = "";
  ingested_by?: IngestedBy = "cli";
  language?: string = "";
  metadata?: Record<string>;
  acl?: string[] | null;
  collection?: string = "";
}

@extension("additionalProperties", false)
model RoutingCandidate {
  collection: string;
  centroid_score: float64 | null;
}

@extension("additionalProperties", false)
model RoutingExplain {
  invoked: boolean;
  chosen_collection: string;
  confidence_threshold: float64;
  chosen_below_threshold: boolean;
  candidates: RoutingCandidate[];
}

@extension("additionalProperties", false)
model RagFusionSubQueryResult {
  variant_index: int32;
  result_count: int32;
  top_doc_ids: string[];
}

model ExcludedCollectionSchema {
  name: string;
  reason: string;
}

@extension("additionalProperties", false)
model ExplainResponse {
  rerank: boolean;
  // null when a collection was pinned or several were given.
  routing: RoutingExplain | null;
  // The chosen collection; "" for a fan-out.
  collection?: string = "";
  acl_filtered: boolean;
  results: ExplainResult[];
  near_misses: ExplainNearMiss[];
  excluded_collections?: ExcludedCollectionSchema[];
  embedding_model?: string = "";
  hyde_applied?: boolean = false;
  // The key is OMITTED from the body when stage timings are disabled.
  stage_timings_ms?: Record<float64> | null;
  rag_fusion_applied?: boolean = false;
  rag_fusion_queries_used?: int32 = 0;
  rag_fusion_attempted?: boolean = false;
  rag_fusion_failure_reason?: string | null;
  rag_fusion_sub_queries?: RagFusionSubQueryResult[] | null;
  graph_mode_applied?: GraphMode | null;
  ppr_entities_matched?: int32 | null;
}

model ErrorDetail {
  detail: string;
  code?: string | null;
}

model CodedErrorMessage {
  code: string;
  message: string;
}

model CodedErrorDetail {
  detail: CodedErrorMessage;
}

// Component names are FastAPI's own (ValidationError, HTTPValidationError), as the snapshots publish them.
model ValidationError {
  loc: (string | int32)[];
  msg: string;
  type: string;
  input?: unknown;
  ctx?: Record<unknown>;
}

model HTTPValidationError {
  detail?: ValidationError[];
}

model Ok {
  @statusCode _: 200;
  @body body: ExplainResponse;
}

// {"detail": {"code": "invalid_scope_filter", "message": "..."}}
@error
model ScopeFilterInvalid {
  @statusCode _: 400;
  @body body: CodedErrorDetail;
}

// "collection not found" (a pinned name, or every name of a fan-out unknown) or "no collections available" (routing with an empty namespace).
@error
model CollectionNotFound {
  @statusCode _: 404;
  @body body: ErrorDetail;
}

// Three body shapes, preserved: the framework list (model-level rules), a plain string detail (fan-out and top_k limits, scope_filter with graph_mode, graph_mode with [graph] disabled, graph_mode with collections), and the coded object (graph_communities_not_built).
@error
model Unprocessable {
  @statusCode _: 422;
  @body body: HTTPValidationError | ErrorDetail | CodedErrorDetail;
}

// JSON detail "<stage> error: <ExceptionType>" for a pipeline-stage failure, or "explain failed" for a HyDE or pipeline failure.
@error
model ExplainFailed {
  @statusCode _: 500;
  @body body: ErrorDetail;
}

// The second 500 shape: a failure to load the embedder for a reason other than not-ready is a plain-text 500 with the body `Internal Server Error` (not JSON), as Starlette sends it today. The service reports it as the embedder_load_failed kind and REST's table keeps the plain text.
@error
model InternalServerErrorPlainText {
  @statusCode _: 500;
  @header("Content-Type") contentType: "text/plain";
  @body body: string;
}

// code metadata_store_error (no Retry-After), service_unavailable (routing could not complete, no Retry-After) or embedder_not_ready (Retry-After 30).
@error
model ServiceUnavailable {
  @statusCode _: 503;
  @header("Retry-After") retryAfter?: int32;
  @body body: ErrorDetail;
}

// Multi-collection fan-out only; a single-collection explain has no search budget and cannot answer 504. Body {"detail": "Search timed out"}.
@error
model FanoutTimedOut {
  @statusCode _: 504;
  @body body: ErrorDetail;
}

@route("/explain")
interface Explain {
  @operationId("explain_endpoint_explain_post")
  @doc("""
    Return the per-stage retrieval/reranking trace for a query, plus the
    routing decision when no collection is pinned.

    503 is reserved for meta-lookup / router failures (mirrors A3's /search
    taxonomy); pipeline-stage failures (store / reranker) surface as 500 with a
    stage-specific detail. The query is never echoed in the response or telemetry.
    """)
  @post explain(@body body: ExplainRequest): Ok | ScopeFilterInvalid | CollectionNotFound | Unprocessable | ExplainFailed | InternalServerErrorPlainText | ServiceUnavailable | FanoutTimedOut;
}
