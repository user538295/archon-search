// C10 — Field-level parity for explain (test-side). Same shape as 02_search_with_context-c10-field-parity.tsp.
// Adds a third surface set EXPLAIN_SURFACES (command, outcome, REST request and response, MCP tool, MCP response = the same REST ExplainResponse model, CLI command "explain") to tests/parity/field_parity.py and EXPLAIN_* mapping tables to tests/parity/field_registry.py. The surface-level registry row (service method "ExplainService.explain"; REST POST /explain, MCP explain, CLI explain with the pending waiver removed) is Backend's.
namespace ExplainFieldParityContract;

enum Surface {
  command,
  rest,
  mcp,
  cli,
}

// Request side, nine fields, no waiver expected: query, collection, collections, top_k, rerank, hyde, rag_fusion, graph_mode, scope_filter. CLI options: --collection (repeatable; fills collection AND collections), --top-k, --no-rerank (the inverse of rerank: mapped as cli_option "--no-rerank" on the rerank row, which needs no waiver because tests/parity/field_parity.py _cli_command_fields takes the longest `--` flag of each Click option and compares names only, plan Q15), --hyde, --rag-fusion, --graph-mode, --scope-filter. The transport trio (--json, --api-url, --api-key) stays an exemption set. No filters, include_metadata or acl_context on any surface.
model FieldMapping {
  command_field: string;
  rest_field?: string;
  mcp_param?: string;
  cli_option?: string;
  waived_surfaces?: Surface[];
  waiver_reason?: string;
}

// Response side (service outcome, REST and MCP; the CLI --json is the REST body). Dotted leaf paths. Service-only leaves carry waivers with a reason: the raw ACL provenance (results[].candidate.acl_source, acl_sidecar_path, acl_warning) against results[].acl_gate.*, the candidate's score_breakdown.* against breakdown.*, scopes, and the routing and hit nesting; both REST and MCP use the same response model, so a field missing on one of them is a failure.
model ResponseFieldMapping {
  result_field: string;
  rest_field?: string;
  mcp_field?: string;
  waived_surfaces?: Surface[];
  waiver_reason?: string;
}
