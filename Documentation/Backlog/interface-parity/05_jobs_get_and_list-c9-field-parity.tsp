// C9 — Parity registry row and field-level parity for jobs (test-side seam).
// "Waiver" means two different things in tests/parity; this slice removes the first, uses none of the second, and adds CLI-option exemptions that are neither:
//   1. The registry-level pending slice waiver (tests/parity/registry.py): the S5 row's MCP claim {kind: pending, pending_slice: S5, reason: "No MCP tool yet"} is replaced by two real claims, and the `jobs status` claim is removed. Nothing is waived at the registry level.
//   2. Field-level waivers (tests/parity/field_registry.py, the `waived_surfaces` and `waiver_reason` keys of a row): no jobs row carries one.
//   3. CLI-option exemptions (the `exemptions` argument of verify_request, like TRANSPORT_EXEMPTIONS): options that map to no command field. The jobs request checks pass their own exemption dicts (names only: verify_request takes Mapping[str, Collection[str]], as TRANSPORT_EXEMPTIONS does), and the reason for each option is a comment beside its entry in field_registry.py (the list below is the source of those comments); the shared TRANSPORT_EXEMPTIONS stays as it is (a test pins it).
// Registry row, tests/parity/registry.py "S5 Jobs get and list": service_method is the free string "JobsService.list, JobsService.get" (pinned by a new S5 test beside the S2-S4 pins in tests/parity/test_parity.py); REST claims GET /jobs and GET /jobs/{job_id}; MCP claims list_jobs and get_job; CLI claims `jobs list` and `jobs show`.
// Field level: tests/parity/field_registry.py gains JOBS_* tables, checked by tests/parity/field_parity.py. field_parity.py takes one command, one REST request model, one MCP tool and one top-level CLI command per check, and jobs has two operations with no REST request model (GET query and path parameters), nested CLI commands (`jobs list`, `jobs show`) and a response whose service-side items are domain IngestJob objects. The Backend task owns the smallest extension that fits (all in tests/parity/):
//   - a separate frozen dataclass JobsFieldParitySurfaces (FieldParitySurfaces is a frozen dataclass of `type` members used by four slices; it and its four surface sets stay unchanged, and no unions are added to it) with two instances, JOBS_LIST_SURFACES and JOBS_GET_SURFACES, and its own collectors, collect_jobs_request_fields and collect_jobs_response_fields, which return the same LiveFields mapping that verify_request and verify_response already take; each operation has its own request and response tables (JOBS_LIST_REQUEST_FIELD_MAPPINGS, JOBS_GET_REQUEST_FIELD_MAPPINGS, JOBS_LIST_RESPONSE_FIELD_MAPPINGS, JOBS_GET_RESPONSE_FIELD_MAPPINGS);
//   - the REST request side is a RestOperation(method, path) in place of a model type: its fields are the names of the operation's query and path parameters read from the live app's OpenAPI document (create_app(...).openapi(), as tests/server/test_openapi_schema.py builds it), because GET /jobs and GET /jobs/{job_id} have no request model;
//   - cli_command accepts a space-separated path ("jobs list", "jobs show"): the collector walks the Click groups from the top-level command;
//   - the service side of a response is a leaf source, not a model type: the keys job_to_dict returns for a base IngestJob (the render's input, C8) plus next_cursor and total for the list, items[].<key> for each key in the list.
// Which side the job leaves are compared on: the wire shape. The domain IngestJob has no output_path, archive_path, kind, migrations_applied, backup_confirmed or job_type (subclass fields, or derived by the render) and carries off-wire fields (ingest_options and its four leaves, cancel_requested, cancelled_before_start; persisted in the jobs file only), so comparing the domain dataclass leaves with the wire models would report both lists as failures. The source side is therefore job_to_dict's 18 keys, which is exactly what REST's JobResponse and the MCP tool carry. The three off-wire domain fields are outside the compared set by construction, not by a waiver; the limit of the check is stated here: it proves REST and the render agree on names (the MCP response column is a declaration of REST's model, not an independent read; S1 and S2 prove body equality), never that a render keeps a domain field (S1, S19 and the job_to_dict tests prove that).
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

// Request fields per operation. REST = the operation's query or path parameter; MCP = the tool's input property; CLI = the longest-form option or the positional argument.
const listRequestFields: FieldMapping[] = #[
  #{ concept: "status (repeatable): --status", surfaces: #[Surface.service, Surface.rest, Surface.mcp, Surface.cli] },
  #{ concept: "kind (repeatable): --kind", surfaces: #[Surface.service, Surface.rest, Surface.mcp, Surface.cli] },
  #{ concept: "source (repeatable): --source", surfaces: #[Surface.service, Surface.rest, Surface.mcp, Surface.cli] },
  #{ concept: "limit: --limit", surfaces: #[Surface.service, Surface.rest, Surface.mcp, Surface.cli] },
  #{ concept: "cursor: --cursor", surfaces: #[Surface.service, Surface.rest, Surface.mcp, Surface.cli] }
];

const getRequestFields: FieldMapping[] = #[
  #{ concept: "job_id (REST path parameter, CLI positional)", surfaces: #[Surface.service, Surface.rest, Surface.mcp, Surface.cli] }
];

// CLI options that map to no command field, passed to verify_request per operation as names only. Each has a reason, kept as a comment beside its entry in field_registry.py; none is a waiver.
model CliOptionExemption {
  operation: string;
  option: string;
  reason: string;
}

const cliOptionExemptions: CliOptionExemption[] = #[
  #{ operation: "list and get", option: "--json", reason: "output format of the CLI; the transport option the other slices exempt too" },
  #{ operation: "list and get", option: "--api-url", reason: "where the CLI sends the request; transport" },
  #{ operation: "list and get", option: "--api-key", reason: "how the CLI authenticates; transport" },
  #{ operation: "get", option: "--wait", reason: "a CLI loop over GET /jobs/{id}; a blocking wait on REST or MCP is out of scope, agents poll get_job" },
  #{ operation: "get", option: "--timeout", reason: "bounds that CLI loop only (meaningful with --wait)" }
];

// Response leaves. Service side = the keys of job_to_dict (the render's input), REST = JobListResponse / JobResponse, MCP = the same models the tools return, declared as REST's model (precedent: tests/parity/test_field_parity.py lines 838-841 pin the declaration, not the tool body), so the MCP column is checked by declaration only; S1 and S2 are the proof of body equality. The CLI has no response surface: its --json prints the REST body, its table is a view.
const listResponseFields: FieldMapping[] = #[
  #{ concept: "next_cursor", surfaces: #[Surface.service, Surface.rest, Surface.mcp] },
  #{ concept: "total", surfaces: #[Surface.service, Surface.rest, Surface.mcp] },
  #{ concept: "items[].<each of the 18 job_to_dict keys>", surfaces: #[Surface.service, Surface.rest, Surface.mcp] }
];

const getResponseFields: FieldMapping[] = #[
  #{ concept: "<each of the 18 job_to_dict keys>", surfaces: #[Surface.service, Surface.rest, Surface.mcp] }
];
