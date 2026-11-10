// C8 — Shared jobs wire render (Interface Adapters <-> Interface Adapters).
// JobResponse and JobListResponse already live in server/schemas.py (no move). New: one render function per outcome (single job, job list) in server/schemas.py that builds those models from the service outcome with job_to_dict; REST and MCP both call it, so a field cannot differ between interfaces and MCP never imports routes_jobs (ADR 20 rule 2).
// The service outcome carries domain jobs; only the render knows the wire shape.
namespace SharedJobsSchemasContract;

model RenderJobOutcome {
  input: string;
  output: string;
}

const renders: RenderJobOutcome[] = #[
  #{ input: "Job (domain object)", output: "JobResponse: the 18 fields of job_to_dict (job_id, status, created_at, updated_at, result, error, namespace, progress, source, source_path, collection, retry_count, output_path, archive_path, kind, migrations_applied, backup_confirmed, job_type)" },
  #{ input: "JobsListOutcome", output: "JobListResponse: items (each as above), next_cursor, total" }
];
