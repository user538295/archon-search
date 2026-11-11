// C2 — ServiceError kinds and the jobs validation rules (Use Cases, read by every adapter's error table).
// VALIDATION is reused (code validation_error, caller-supplied detail built from typed data, never from an exception and never echoing the rejected value).
// One new kind is added to the closed set (20 to 21): JOB_NOT_FOUND, code not_found, fixed detail "Job not found" (REST's text today). NOT_FOUND cannot carry it: its fixed detail is "collection not found" and a fixed-detail kind refuses another text.
// JOB_NOT_FOUND records no telemetry (absent from the telemetry table; the brief has none for jobs).
// The new kind adds one row to each exhaustive adapter table closed with assert_never: routes_search.py, routes_search_with_context.py, routes_explain.py, routes_route.py (unreachable rows; no `case _` fallback), plus the tests that pin the closed set. routes_jobs.py gets its own table with the same exhaustiveness.
namespace JobsServiceErrorContract;

enum NewKind {
  JOB_NOT_FOUND,
}

// Wire pair of the new kind, one definition in services/service_error.py, used by REST (404 body) and MCP (error + code).
model JobNotFoundWire {
  code: "not_found";
  detail: "Job not found";
}

// The five validation rules, in the order they run, with the fixed texts. Allowed-value lists name the values and echo nothing the caller sent.
// Status, kind and source are matched case-insensitively; a blank value matches nothing and is rejected like any other unknown value.
// The kind list is the shared vocabulary's job_type values (C3): ten today, community_rebuild and metadata_reindex included.
// The allowed-values texts are built, not typed: "status must be one of: " + ", ".join(JOB_STATUSES), likewise JOB_KINDS and JOB_SOURCES (C3). A unit test pins the final texts below byte for byte, so a changed tuple fails that test instead of silently changing the wire text. JOB_KINDS is in display order (the JobType order of C3), JOB_STATUSES in JobStatus order, JOB_SOURCES in the order user, backup, maintenance.
model JobsValidationRule {
  order: int32;
  rejects: string;
  detail: string;
}

const rules: JobsValidationRule[] = #[
  #{ order: 1, rejects: "limit outside 1 to 200", detail: "limit must be between 1 and 200" },
  #{ order: 2, rejects: "a status not in the set", detail: "status must be one of: PENDING, QUEUED, RUNNING, DONE, FAILED, FAILED_EXPIRED, CANCELLED, CANCELLING" },
  #{ order: 3, rejects: "a kind not in the set", detail: "kind must be one of: ingest, reindex, delete, export, import, migration, community_rebuild, sync, metadata_reindex, description" },
  #{ order: 4, rejects: "a source not in the set", detail: "source must be one of: user, backup, maintenance" },
  #{ order: 5, rejects: "a cursor that matches no job of the filtered, sorted list (unknown, gone after a restart, another namespace's, or filtered out by the current filters; an empty string included)", detail: "cursor does not match a job in this listing; restart the listing without a cursor" }
];

// Adapter mapping (each adapter owns its table):
//   REST   : VALIDATION -> 422 {"detail": text}; JOB_NOT_FOUND -> 404 {"detail": "Job not found"}; every other kind is an unreachable row.
//   MCP    : McpErrorResponse(error=detail, code=code) with no per-kind branch: validation_error, not_found.
//   CLI    : reads the REST answer: prints the server's detail, exit 1.
