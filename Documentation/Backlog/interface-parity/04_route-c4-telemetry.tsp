// C4 — Route telemetry. Use Cases <-> telemetry writer. The label stays `route` (EndpointKind.route exists). One entry per call, written by RouteService (adapters write none), on every interface: REST today, MCP and the CLI (through REST) now.
// Structural no-raw-query (ADR 05): the entry has no query field; success goes through TelemetryEntry.from_route_response, failures through TelemetryEntry.from_error. A writer failure never breaks the request: one warning "telemetry enqueue failed: <ExceptionType>" (service_steps.enqueue, the same text routes_route.py logs today). No writer configured means nothing is recorded.
namespace RouteTelemetryContract;

enum Outcome {
  success,
  validation_error,
  timeout,
  internal_error,
}

model RouteTelemetryRecord {
  outcome: Outcome;
  // success: "ok"; failures: the status named below.
  status: string;
  // success only: pinned_names followed by routable_names.
  collections?: string[];
  // success only.
  decomposer_invoked?: boolean;
  // failures only: empty_query | slot_out_of_range (validation_error), timeout (timeout), other (internal_error).
  error_kind?: string;
  latency_ms: float64;
  correlation_id?: string;
}

// Same values REST records today (routes_route.py:149-211): success ok with the names and flag; validation_error with empty_query or slot_out_of_range; timeout/timeout; internal_error/other.
// Stage timings (config.observability.stage_timings_enabled) are a log record, not telemetry: event stage_timings, endpoint route, collection null, key `total` plus the stages recorded; emitted on success, timeout and internal error, not on a validation error (C3); the timed run is the collection listing, the router build and the embedding wait together, so `total` covers the listing and a failed listing still emits the record.
model RouteStageTimingsLogRecord {
  endpoint: string;
  collection: null;
  stage_timings_ms: Record<float64>;
}
