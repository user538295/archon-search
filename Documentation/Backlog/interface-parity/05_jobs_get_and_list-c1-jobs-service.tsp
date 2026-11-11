// C1 — JobsService, its command and its outcome (Interface Adapters <-> Use Cases).
// One service owns the job read logic that today lives only in server/routes_jobs.py (list_jobs, get_job). REST (C5) and MCP (C6) are adapters over it; the CLI stays an HTTP client of REST (C7) and never imports it.
// Authorization is enforced here, once, inside the service (roadmap D8), and namespace scoping is part of it: the caller's namespace comes in as a resolved identity, never as a command field, and a job of another namespace is indistinguishable from an unknown id.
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
  job_id: string;
}

// Field names are the wire names (snake_case, as job_to_dict and JobResponse); C9 compares leaf names literally.
// The stored job as a domain object (an IngestJob or one of its nine subclasses). The service reads only these fields; every other field passes through to the wire render untouched (C8).
// There is no job_type member: the type string is not a field of the domain object. The render derives it (job_to_dict calls _job_type over the C3 table, C8), so the outcome carries none.
model Job {
  job_id: string;
  status: string;
  `namespace`: string;
  source: string;
  created_at: string;
}

// total counts the caller's jobs that pass the filters, before paging. next_cursor is the id of the last item of this page when more remain, else null. Empty result: items empty, next_cursor null, total 0. A cursor that names the last job of the filtered list is found, so it answers an empty page, next_cursor null and total above 0 (S42); a cursor whose job has left the filtered list (finished while paging status=RUNNING) is stale and rejected (S43).
model JobsListOutcome {
  items: Job[];
  next_cursor: string | null;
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
//   6. sort created_at descending (ties keep the store's insertion order), 7. total, 8. cursor lookup in the filtered, sorted list (unknown cursor: validation failure; never page 1 again), 9. page and next_cursor.
// Kind matching is by exact class, not isinstance: kind=ingest matches only plain ingest jobs.
// get returns the job, or JOB_NOT_FOUND (C2) for an unknown id and for another namespace's job alike.
// Both methods are plain synchronous methods (def, not async def): the JobStore reads they make (get, list) are synchronous and nothing in the flow awaits, unlike the S2-S4 services, which await pipelines. Adapters call them straight from their async handlers. list takes ONE store.list() copy per call and builds filter, total, sort, cursor and page from only that copy (S40 pins this with a spy store); get makes one store.get call.
// Design note (no test can show the absence of interleaving): the service assumes one event-loop thread. With no await in the flow, nothing else on the loop runs between the copy and the page, and nothing in archon_search/ calls JobStore from another thread or executor. store.py _write_atomic (lines 706-741) holds the lock across _evict_old() (which mutates _jobs), the serialisation and the write; get and list take no lock, and eviction runs on the loop thread.
interface JobsService {
  list(command: JobsListCommand, caller: Caller): JobsListOutcome | JobsServiceFailure;
  get(command: JobsGetCommand, caller: Caller): Job | JobsServiceFailure;
}
