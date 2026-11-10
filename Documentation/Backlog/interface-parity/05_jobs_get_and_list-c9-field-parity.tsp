// C9 — Parity registry row and field-level parity for jobs (test-side seam).
// tests/parity/registry.py, row "S5 Jobs get and list": the service method set names JobsService.list and JobsService.get; REST claims GET /jobs and GET /jobs/{job_id}; MCP claims list_jobs and get_job and the pending S5 waiver (_NO_MCP_TOOL_YET) is removed; CLI claims `jobs list` and `jobs show` and the `jobs status` claim is removed.
// tests/parity/field_registry.py gains JOBS_* tables across four surfaces (service command or outcome, REST, MCP, CLI), checked by tests/parity/field_parity.py with no waiver.
namespace JobsFieldParityContract;

enum Surface {
  service,
  rest,
  mcp,
  cli,
}

model FieldMapping {
  concept: string;
  surfaces: Surface[];
}

const requestFields: FieldMapping[] = #[
  #{ concept: "status (repeatable)", surfaces: #[Surface.service, Surface.rest, Surface.mcp, Surface.cli] },
  #{ concept: "kind (repeatable)", surfaces: #[Surface.service, Surface.rest, Surface.mcp, Surface.cli] },
  #{ concept: "source (repeatable)", surfaces: #[Surface.service, Surface.rest, Surface.mcp, Surface.cli] },
  #{ concept: "limit", surfaces: #[Surface.service, Surface.rest, Surface.mcp, Surface.cli] },
  #{ concept: "cursor", surfaces: #[Surface.service, Surface.rest, Surface.mcp, Surface.cli] },
  #{ concept: "job_id", surfaces: #[Surface.service, Surface.rest, Surface.mcp, Surface.cli] }
];

// Response leaves: items, next_cursor, total, and the 18 job fields (C8) across the outcome, REST and MCP. The CLI's --json carries the REST body; its table is a view, exempt from the mapping like other CLI text output.
const responseFields: FieldMapping[] = #[
  #{ concept: "items", surfaces: #[Surface.service, Surface.rest, Surface.mcp] },
  #{ concept: "next_cursor", surfaces: #[Surface.service, Surface.rest, Surface.mcp] },
  #{ concept: "total", surfaces: #[Surface.service, Surface.rest, Surface.mcp] },
  #{ concept: "the 18 job fields", surfaces: #[Surface.service, Surface.rest, Surface.mcp] }
];
