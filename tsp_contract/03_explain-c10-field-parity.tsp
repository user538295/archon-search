// C10 — Field-level parity for explain (test-side). Same shape as 02_search_with_context-c10-field-parity.tsp: the same checker, a third mapping set.
// Built as `EXPLAIN_SURFACES` in tests/parity/field_parity.py (command ExplainCommand, outcome ExplainOutcome, REST request ExplainRequest and response ExplainResponse, MCP tool "explain" whose response column reads the same REST ExplainResponse model, so it is a declaration pinned by tests/parity/test_field_parity.py, not an independent comparison of the MCP tool's body, CLI command "explain"), with the tables EXPLAIN_REQUEST_FIELD_MAPPINGS and EXPLAIN_RESPONSE_FIELD_MAPPINGS in tests/parity/field_registry.py. The surface-level registry row (service method "ExplainService.explain"; REST POST /explain, MCP explain, CLI explain, the pending waiver removed) is in tests/parity/registry.py.
namespace ExplainFieldParityContract;

enum Surface {
  command,
  rest,
  mcp,
  cli,
}

// Request side, nine fields, no waiver: query, collection, collections, top_k, rerank, hyde, rag_fusion, graph_mode, scope_filter. CLI options: --collection (repeatable; it fills BOTH the `collection` row and the `collections` row), --top-k, --no-rerank (the inverse of rerank: mapped as cli_option "--no-rerank" on the rerank row, which needs no waiver because tests/parity/field_parity.py takes the longest `--` flag of each Click option and compares names only, plan Q15), --hyde, --rag-fusion, --graph-mode, --scope-filter; `query` is the positional argument. The transport trio (--json, --api-url, --api-key) stays an exemption set. No filters, include_metadata or acl_context on any surface.
model FieldMapping {
  command_field: string;
  rest_field?: string;
  mcp_param?: string;
  cli_option?: string;
  waived_surfaces?: Surface[];
  waiver_reason?: string;
}

// Response side (service outcome, REST and MCP; the CLI --json is the REST body, so the CLI is not a response surface). The MCP column is the REST ExplainResponse model read a second time: it is a declaration pinned by tests/parity/test_field_parity.py, not an independent comparison of the MCP body. Dotted leaf paths, `[]` for a list of models. The service's `results[].candidate.*` is the wire's flat `results[].*`, its `score_breakdown.*` the wire's `breakdown.*`; the gate sits beside the candidate in the service (`results[].acl_gate.*`) and on the result on the wire. A near-miss is the candidate itself (`near_misses[].*`).
// A mapping name may be a LIST when one service leaf feeds several wire fields: the wire `score` is the reranker score when a reranker ran, else the RRF score (`_final_score` in server/schemas.py), so `score_breakdown.reranker_score` and `score_breakdown.rrf_score` each map to [`breakdown.<leaf>`, `score`] for results and for near-misses; a surface carries such a field only when it carries every name of the list.
// Service-only leaves carry a waiver on REST and MCP with a reason, fourteen in all (both wire surfaces use the same ExplainResponse model, so a field missing on one of them is a failure): the raw ACL provenance of a result (results[].candidate.acl_source, acl_sidecar_path, acl_warning: shown only through results[].acl_gate); results[].candidate.scopes and near_misses[].scopes (service-internal); the raw ACL provenance of a near-miss (near_misses[].acl_source, acl_sidecar_path, acl_warning: near-misses carry their acl list and no gate); near_misses[].text (a cut candidate never carries its text); and the five leaves of near_misses[].graph_provenance.steps[] (entity, entity_id, relationship, community_id, chunk_id: near-misses carry no graph_provenance).
model ResponseFieldMapping {
  result_field: string;
  rest_field?: string | string[];
  mcp_field?: string | string[];
  waived_surfaces?: Surface[];
  waiver_reason?: string;
}
