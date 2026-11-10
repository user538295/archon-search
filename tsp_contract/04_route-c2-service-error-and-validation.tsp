// C2 — ServiceError kinds route uses, their wire text per adapter, and the validation rules. Use Cases; read by REST's error table, MCP and the exhaustive tables of the other adapters.
// ServiceErrorKind (services/service_error.py) is a closed StrEnum: every kind needs a row in _CODES and in every exhaustive `match` + assert_never table (routes_search.py, routes_search_with_context.py, routes_explain.py), so the two new kinds below force two rows (one per kind) in each of those three files; routes_openai_shim.py ends in `case _` with no assert_never and needs no row; route's own REST table (routes_route.py) is exhaustive too, the form of routes_explain.py:90-91: a `match` over every ServiceErrorKind ending in `case _: assert_never(kind)`, three live rows (VALIDATION to 400, ROUTING_TIMED_OUT to 504, ROUTE_FAILED to the plain-text 500) and the other kinds listed as unreachable rows, never a `case _` fallback that would silently turn a future kind into a plain 500; those rows are unreachable for route (the existing explain rows for EXPLAIN_FAILED show the precedent).
// Reused: VALIDATION (code validation_error, caller-supplied detail; route's REST table maps it to 400, NOT the 422 the other routes use; each REST route has its own table, so this does not touch search or explain).
// New: ROUTING_TIMED_OUT (code timeout, fixed detail "routing timed out", telemetry timeout/timeout) and ROUTE_FAILED (code internal_error, fixed detail "route failed", telemetry internal_error/other). The wire text lives once in service_error.py (a ROUTING_TIMEOUT_DETAIL and a ROUTE_FAILED_DETAIL constant); routes_route.py joins _ADAPTER_SOURCES in tests/services/test_service_error.py, with the route wire texts ("routing timed out", "route failed", "query must not be empty", "slots must be >= 1") added to _DUPLICATED_STRING_CONSTANTS and, as for explain's _EXPLAIN_FAILED_WIRE_USE, a regex for a bare "route failed" that is not a logger.exception( message, so no adapter keeps a copy.
// Not used by route: EMBEDDER_NOT_READY (raised only by the embedder cache, embedder_cache.py:124, and route never calls the cache), EMBEDDER_LOAD_FAILED, METADATA_STORE_ERROR (REST answers a failed collection listing with its plain-text 500 today, so the service maps it to ROUTE_FAILED; accepted consequence: MCP agents get internal_error with no retry signal where MCP search and explain give the retryable metadata_store_error, as the brief's "REST behaviour wins on every difference" decides), ROUTING_UNAVAILABLE (explain's 503).
namespace RouteServiceErrorContract;

enum RouteErrorKind {
  validation,
  routing_timed_out,
  route_failed,
}

// What each adapter shows for each kind. REST wire bytes are frozen: 400 and 504 carry {"detail": <text>}; the 500 is the plain-text "Internal Server Error" (a PlainTextResponse from the adapter's table: status, content type and body as Starlette's re-raise answers today; no JSON body, no Retry-After, no 503 exists on route).
model KindWire {
  kind: RouteErrorKind;
  code: string;
  detail: string;
  rest_status: int32;
  rest_body_is_json: boolean;
  // MCP always answers {error: detail, code: code}; the CLI shows REST's message and exits 1.
  mcp_code: string;
  // Telemetry status and error_kind recorded by the service; validation is recorded by the service itself (see ValidationRule).
  telemetry_status: string;
  telemetry_error_kind: string;
}

// The two validation rules, checked in this order, first failure wins. Texts are REST's today (clients and tests pin them).
model ValidationRule {
  order: int32;
  detail: string;
  telemetry_error_kind: string;
}

// Row set of the contract (values, not code):
//   validation        -> code validation_error  rest 400 json   mcp validation_error  telemetry validation_error / empty_query | slot_out_of_range (service-recorded; ServiceError.telemetry stays None for the kind, so search and explain still record nothing for it)
//   routing_timed_out -> code timeout           rest 504 json   mcp timeout           telemetry timeout / timeout
//   route_failed      -> code internal_error    rest 500 plain  mcp internal_error    telemetry internal_error / other
// ValidationRule rows: (1) "query must not be empty" -> empty_query; (2) "slots must be >= 1" -> slot_out_of_range. The error_kind comes from which rule failed, never from matching the text.
// MCP-only codes kept as the other tools have them: "route failed" + internal_error when the app has no configuration; schema_validation_error with the fixed "route response failed schema validation" when the outcome fails its own schema. A call without an authenticated identity is refused with ToolError before anything else (ADR 17).
model RouteErrorRows {
  kinds: KindWire[];
  validation_rules: ValidationRule[];
}
