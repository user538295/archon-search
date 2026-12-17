// C9 — Parity registry row and field-level parity for resume and cancel (test-side seam).
// Registry (tests/parity/registry.py, row "S6 Job resume and cancel"): service_method becomes the free string "JobsService.resume, JobsService.cancel" (pinned by a new S6 test beside the S2-S5 pins in tests/parity/test_parity.py); REST claims POST /jobs/{job_id}/resume and DELETE /jobs/{job_id} (already claimed); the two pending waivers (pending_slice S6) become real claims: MCP `resume_job` and `cancel_job`, CLI `jobs resume` and `jobs cancel`. Nothing is waived at the registry level.
// Field level (tests/parity/field_registry.py, field_parity.py): two more operations next to the S5 list and get, each with its own request and response tables, built on the S5 jobs surfaces type. Request concept: job_id only, across the service command, REST path parameter, MCP tool input and CLI argument. Response: the 18 job_to_dict keys across the render, REST and MCP (the same shared response leaves as S5 get). No field-level waiver. CLI-option exemptions, each with a reason beside its entry: --json, --api-url, --api-key, --wait, --timeout.
// Harness note: the S5 collector reads REST path and query parameters from the live OpenAPI document; resume and cancel share the path parameter name job_id but differ by method (POST /jobs/{job_id}/resume, DELETE /jobs/{job_id}), so the surface type identifies the REST operation by method and path, which S5's RestOperation(method, path) already does.
namespace ResumeCancelFieldParityContract;

enum Surface {
  service,
  rest,
  mcp,
  cli,
}

model RequestFieldMapping {
  concept: string;
  service: string;
  rest: string;
  mcp: string;
  cli: string;
}

model CliExemption {
  option: string;
  reason: string;
}

// job_id on every surface; the response leaves are the shared 18 keys.
model OperationTables {
  operation: "resume" | "cancel";
  request: RequestFieldMapping[];
  exemptions: CliExemption[];
}
