// C8 — Shared job wire render (Interface Adapters <-> Interface Adapters). Unchanged shape; new callers.
// render_job_outcome(job) in server/schemas.py turns a domain job into JobResponse (the 18 job_to_dict keys). Six adapter callers now: GET /jobs/{id} and the get_job tool (roadmap S5), POST /jobs/{id}/resume, DELETE /jobs/{id}, and the resume_job and cancel_job tools (GET /jobs renders each item through it inside schemas.py). The resume route used to answer a plain job_to_dict dict that bypassed JobResponse validation; it now goes through the render, so a body that fails the schema is caught on resume too (equal for every valid job). The service returns domain jobs and only the render knows the wire shape.
// Off the wire, by construction: cancel_requested, cancelled_before_start, ingest_options, lines_consumed, collection_claimed, collection_claim_revoked, dry_run, tmp_path, force_overwrite.
namespace SharedJobRenderContract;

model JobResponse {
  job_id: string;
  status: string;
  created_at: string;
  updated_at: string;
  result?: string | Record<unknown> | null;
  error?: string | null;
  `namespace`: string;
  progress?: Record<unknown> | null;
  source?: string = "user";
  source_path?: string = "";
  collection?: string = "";
  retry_count?: integer = 0;
  output_path?: string | null;
  archive_path?: string | null;
  kind?: string | null;
  migrations_applied?: string[] | null;
  backup_confirmed?: boolean | null;
  job_type?: string = "ingest";
}

interface JobRender {
  renderJobOutcome(jobId: string): JobResponse;
}
