// C10 — Field-level parity for route (test-side). Same shape as 03_explain-c10-field-parity.tsp: the same checker, a fourth mapping set.
// Built as `ROUTE_SURFACES` in tests/parity/field_parity.py (command RouteCommand, outcome RouteOutcome, REST request RouteRequest and response RouteResponse, both imported from server/schemas.py instead of routes_route.py, MCP tool "route" whose response column reads the same REST RouteResponse model, so it is a declaration pinned by tests/parity/test_field_parity.py and not an independent comparison of the MCP body, CLI command "route"), with the tables ROUTE_REQUEST_FIELD_MAPPINGS and ROUTE_RESPONSE_FIELD_MAPPINGS in tests/parity/field_registry.py. The surface-level registry row in tests/parity/registry.py ("S4 Route": service method "RouteService.route", REST "POST /route", MCP identifier "route", CLI identifier "route", both pending S4 waivers removed) is the other half; the _NO_MCP_TOOL_YET and _NO_CLI_COMMAND_YET reason constants stay, other rows still use them.
namespace RouteFieldParityContract;

enum Surface {
  command,
  rest,
  mcp,
  cli,
}

// Request side, two fields, no waiver: query (CLI: the positional argument) and slots (CLI: --slots, the REST field name). The transport trio --json, --api-url, --api-key stays the exemption set (TRANSPORT_EXEMPTIONS).
model FieldMapping {
  command_field: string;
  rest_field?: string;
  mcp_param?: string;
  cli_option?: string;
  waived_surfaces?: Surface[];
  waiver_reason?: string;
}

// Response side (service outcome, REST and MCP; the CLI --json is the REST body, so the CLI is not a response surface): pre_context, pinned_names, routable_names, decomposer_invoked, one to one, no waiver.
model ResponseFieldMapping {
  result_field: string;
  rest_field?: string;
  mcp_field?: string;
  waived_surfaces?: Surface[];
  waiver_reason?: string;
}
