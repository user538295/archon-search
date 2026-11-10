// C1 — JobsService, its command and its outcome (Interface Adapters <-> Use Cases).
// One service owns the job read logic that today lives only in server/routes_jobs.py (list_jobs, get_job). REST (C5) and MCP (C6) are adapters over it; the CLI stays an HTTP client of REST (C7) and never imports it.
// Namespace scoping lives here (roadmap D8): the caller's namespace comes in as a resolved identity, never as a command field, and a job of another namespace is indistinguishable from an unknown id.
// The service imports no fastapi, starlette, fastmcp, click, httpx or uvicorn (ADR 20 rule 1) and raises ServiceError only (C2). It records no telemetry: there are no job call logs today.
namespace JobsServiceContract;

// The resolved caller (services/authz.py AuthIdentity). Only the namespace is read here.
model Caller {
  `namespace`: string;
  admin: boolean;
}

// List command. Every field is normalised by the command module, not by an adapter.
// status, kind and source are repeatable; an empty list means "no filter". Matching is case-insensitive (status upper-cased, kind and source lower-cased), as REST does today.
// limit is 1 to 200 and the default is 50 (roadmap D5: REST bounds win); the service checks the range itself because MCP has no framework bound.
// cursor is the job_id of the last item of the previous page, or absent for page 1.
model JobsListCommand {
  status: string[];
  kind: string[];
  source: string[];
  limit: int32;
  cursor?: string;
}

model JobsGetCommand {
  jobId: string;
}

// The stored job as a domain object (an IngestJob or one of its nine subclasses). The service reads only these fields; every other field passes through to the wire render untouched (C8).
model Job {
  jobId: string;
  status: string;
  `namespace`: string;
  source: string;
  createdAt: string;
  // The job_type the shared vocabulary assigns to the job's class (C3). Not a stored field.
  jobType: string;
}

// total counts the caller's jobs that pass the filters, before paging. nextCursor is the id of the last item of this page when more remain, else null. Empty result: items empty, nextCursor null, total 0.
model JobsListOutcome {
  items: Job[];
  nextCursor: string | null;
  total: int32;
}

// Every failure is a ServiceError of the closed kind set (C2); no HTTP status, no MCP code and no exception text is chosen here.
@error
model JobsServiceFailure {
  kind: string;
  code: string;
  detail: string;
}

// list runs in a fixed order and stops at the first failure:
//   1. limit range, 2. status values, 3. kind values, 4. source values, 5. keep only the caller's namespace jobs and apply the filters,
//   6. sort created_at descending (ties keep the store's insertion order), 7. total, 8. cursor lookup in the filtered, sorted list (unknown cursor: validation failure; never page 1 again), 9. page and nextCursor.
// Kind matching is by exact class, not isinstance: kind=ingest matches only plain ingest jobs.
// get returns the job, or JOB_NOT_FOUND (C2) for an unknown id and for another namespace's job alike.
interface JobsService {
  list(command: JobsListCommand, caller: Caller): JobsListOutcome | JobsServiceFailure;
  get(command: JobsGetCommand, caller: Caller): Job | JobsServiceFailure;
}
