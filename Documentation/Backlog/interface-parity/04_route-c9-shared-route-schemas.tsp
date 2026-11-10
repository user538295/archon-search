// C9 — The shared route wire-schema module. Interface Adapters <-> Interface Adapters (REST and MCP).
// RouteRequest and RouteResponse (Pydantic) move from server/routes_route.py to server/schemas.py, where ExplainRequest, ExplainResponse, ErrorDetail and CodedErrorDetail already live, so MCP never imports a route module (layer-boundary rule 2; the allowlist gets no entry). Moved verbatim: class names, field names, field order, defaults, no docstring added (a class docstring would become an OpenAPI description) and no validator (a Pydantic validator would answer 422 where REST answers 400); the models still carry no `extra="forbid"`. Both OpenAPI snapshots (tests/contract/openapi_snapshot.json and tests/server/openapi_snapshot.json) stay byte-identical: that is the proof nothing on the wire moved. No re-export from routes_route.py.
// One render, render_route_outcome(outcome) -> RouteResponse, beside render_explain_outcome, called by REST and MCP. Every field maps one to one; null pre_context stays null.
// The dataclass RouteResponse in archon_search/types.py (same four fields, used only by tests/test_types.py) is deleted so the name has one meaning, and tests/test_types.py drops its three uses. The unrelated dataclass Query next to it is not touched.
namespace RouteSchemasContract;

model RouteRequest {
  query: string;
  slots?: integer | null;
}

model RouteResponse {
  pre_context: string | null;
  pinned_names: string[];
  routable_names: string[];
  decomposer_invoked: boolean;
}

interface RouteRender {
  // The one render from the service outcome (C1) to the response model.
  renderRouteOutcome(pre_context: string | null, pinned_names: string[], routable_names: string[], decomposer_invoked: boolean): RouteResponse;
}
