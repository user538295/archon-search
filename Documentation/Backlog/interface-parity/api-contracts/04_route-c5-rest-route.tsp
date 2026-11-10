import "@typespec/http";
import "@typespec/openapi";

using Http;
using OpenAPI;

// Regenerate the .openapi.yaml beside this file with TypeSpec 1.17.0, from inside this folder (its package.json and node_modules hold @typespec/compiler, @typespec/http, @typespec/openapi, @typespec/openapi3): tsp compile 04_route-c5-rest-route.tsp --emit @typespec/openapi3 --option "@typespec/openapi3.emitter-output-dir={cwd}" --option "@typespec/openapi3.file-type=yaml" --option "@typespec/openapi3.output-file=04_route-c5-rest-route.openapi.yaml". At close-out the pair moves to tsp_contract/ (root CLAUDE.md); tsp_contract/ has no node_modules, so copy the .tsp back here to regenerate (the 03_explain-c5 note).
// C5 — REST POST /route (client <-> server). The seam the CLI `route` command consumes. STANDING contract: the route is rewritten as a thin adapter over RouteService but its wire shape does NOT change (request and response schemas, status codes and bodies, OpenAPI shape). This file documents the existing frozen shape, not a new route; both OpenAPI snapshots (tests/contract/openapi_snapshot.json and tests/server/openapi_snapshot.json) stay byte-identical, which is the check that nothing moved.
// This TypeSpec rendering is logical. The snapshots declare only the 200 and the framework 422 for /route (the handler passes `response_model` and no `responses=`, so adding `responses=` would change the OpenAPI document); the 400, the 504 and the plain-text 500 below are the real wire behaviour the snapshots do not show, kept as they are. The snapshot's titles ("Query", "Slots"), `anyOf` spelling, `security: BearerAuth`, `summary: Route` and `format: int32` annotations are Pydantic's and FastAPI's, not reproduced here. The operationId is the snapshot's route_route_post, set with @operationId.
// Behaviour: 400 {"detail": "query must not be empty"} for a blank or whitespace-only query, checked first; 400 {"detail": "slots must be >= 1"} for slots below 1; no upper bound on slots; 504 {"detail": "routing timed out"} when the 30 s limit passes; 500 is Starlette's plain-text "Internal Server Error" (no JSON body) for any other failure; 422 is FastAPI's default list for a missing or non-string query, whose text is changed by roadmap slice X1, not here. No Retry-After and no 503 on this route. Authentication is the Bearer key; the namespace the key resolves to is the boundary.
@service(#{ title: "Archon Search REST route (S4, unchanged wire shape)" })
namespace RouteRestApi;

// No additionalProperties: false (unlike ExplainRequest): unknown request keys are ignored today.
model RouteRequest {
  query: string;
  // At least 1 when given; omitted or null means the server's routing_shortlist_size (8).
  slots?: int32 | null;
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

model ValidationErrorItem {
  loc: (string | int32)[];
  msg: string;
  type: string;
}

model HTTPValidationError {
  detail?: ValidationErrorItem[];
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
