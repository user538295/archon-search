import "@typespec/http";
import "@typespec/openapi";

using Http;
using OpenAPI;

// Regenerate the .openapi.yaml beside this file with TypeSpec 1.17.0. TypeSpec resolves @typespec/http from the .tsp file's own folder, so copy this file into Documentation/Backlog/interface-parity/api-contracts/ (its package.json and node_modules hold @typespec/compiler, @typespec/http, @typespec/openapi3; @typespec/openapi, imported above, arrives transitively with openapi3; tsp_contract/ has none of its own), run there: tsp compile 04_route-c5-rest-route.tsp --emit @typespec/openapi3 --option "@typespec/openapi3.emitter-output-dir=<tmp>" --option "@typespec/openapi3.file-type=yaml" --option "@typespec/openapi3.output-file=04_route-c5-rest-route.openapi.yaml", copy <tmp>/04_route-c5-rest-route.openapi.yaml back beside this file and delete the copy.
// C5 — REST POST /route (client <-> server). The seam the CLI `route` command consumes. STANDING contract: the route is rewritten as a thin adapter over RouteService but its wire shape does NOT change (request and response schemas, status codes and bodies, OpenAPI shape). This file documents the existing frozen shape, not a new route; both OpenAPI snapshots (tests/contract/openapi_snapshot.json and tests/server/openapi_snapshot.json) stay byte-identical, which is the check that nothing moved.
// This TypeSpec rendering is logical. The snapshots declare only the 200 and the framework 422 for /route (the handler passes `response_model` and no `responses=`, so adding `responses=` would change the OpenAPI document); the 400, the 504 and the plain-text 500 below are the real wire behaviour the snapshots do not show, kept as they are. The snapshot's titles ("Query", "Slots"), `anyOf` spelling, `security: BearerAuth`, `summary: Route` annotations are Pydantic's and FastAPI's, not reproduced here; integers are the abstract `integer` scalar, which the emitter renders as a plain `type: integer` like the snapshot's `RouteRequest.slots` (tests/contract/openapi_snapshot.json lines 3315-3336) and the `loc` items of its `ValidationError`, with no `format: int32`. The operationId is the snapshot's route_route_post, set with @operationId. The operationId and `summary: Route` come from the handler's function name and the operation `description` is its docstring (tests/contract/openapi_snapshot.json: description line 7573, operationId line 7574, summary line 7612; and the server snapshot), so the rewritten handler keeps the function name `route`, its docstring verbatim, `response_model=RouteResponse` and no `responses=`; none of that is rendered here.
// Behaviour: 400 {"detail": "query must not be empty"} for a blank or whitespace-only query, checked first; 400 {"detail": "slots must be >= 1"} for slots below 1; no upper bound on slots; 504 {"detail": "routing timed out"} when the 30 s limit passes; 500 is the plain-text "Internal Server Error" (status 500, text/plain, no JSON body) for any other failure: today Starlette answers it when the handler re-raises (traceback logged by the server, answered outside the request-id and CORS middleware, so no request-id header and no CORS header); after the cutover the adapter returns a PlainTextResponse, as routes_explain.py does, with the same status, content type and body (measured: plan Q25) plus the configured request-id header ([observability].request_id_header, default X-Request-ID; config.py:134, app.py:1295-1298) and, for a configured origin, CORS headers every other answer carries, and the service logs the failure with its traceback (plan Q25); 422 is FastAPI's default list for a missing or non-string query, whose text is changed by roadmap slice X1, not here. No Retry-After and no 503 on this route. Authentication is the Bearer key; the namespace the key resolves to is the boundary.
@service(#{ title: "Archon Search REST route (S4, unchanged wire shape)" })
namespace RouteRestApi;

// No additionalProperties: false (unlike ExplainRequest): unknown request keys are ignored today.
model RouteRequest {
  query: string;
  // At least 1 when given; omitted or null means the server's routing_shortlist_size (8).
  slots?: integer | null;
}

// All four fields are always present; no scores and no echo of the query.
model RouteResponse {
  // A <search_collections> text block built from document-derived descriptions; null for an empty namespace, for three or fewer routable collections and for a failed confidence gate.
  pre_context: string | null;
  pinned_names: string[];
  routable_names: string[];
  decomposer_invoked: boolean;
}

model ErrorDetail {
  detail: string;
}

// Component names are FastAPI's own (ValidationError, HTTPValidationError), as the snapshots publish them.
model ValidationError {
  loc: (string | integer)[];
  msg: string;
  type: string;
}

model HTTPValidationError {
  detail?: ValidationError[];
}

alias PlainTextBody = string;

@route("/route")
interface Route {
  @post
  @operationId("route_route_post")
  @doc("Route a query to the appropriate search collections.\n\nReturns the pre_context block to inject before route_task(), along with\nthe resolved pinned and routable collection names and a flag indicating\nwhether the decomposer will be invoked.")
  route(@body body: RouteRequest):
    | {
        @statusCode _: 200;
        @body body: RouteResponse;
      }
    | {
        @statusCode _: 400;
        @body body: ErrorDetail;
      }
    | {
        @statusCode _: 422;
        @body body: HTTPValidationError;
      }
    | {
        @statusCode _: 504;
        @body body: ErrorDetail;
      }
    | {
        @statusCode _: 500;
        @header contentType: "text/plain";
        @body body: PlainTextBody;
      };
}
