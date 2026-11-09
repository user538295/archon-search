// C7 — `archon-search explain` command (Presentation <-> REST over HTTP).
// The CLI is an HTTP client of REST: the explain command imports nothing from services/ or server/ (ADR 20 rule 4; the one permanent exception is cli/serve.py's lazy server.app import), builds the REST request body itself and renders the REST body. Own module cli/explain.py (rule 3: it may import only cli/_helpers), registered in cli/main.py. Follows ./02_search_with_context-c7-cli-search-with-context.tsp (the S2 drafts were moved to tsp_contract/ at its close-out). --api-url and --api-key are honoured (plan S42).
namespace CliExplainContract;

model CliExplainOptions {
  // Positional argument.
  query: string;
  // Repeatable and OPTIONAL. None -> neither key in the body (centroid routing); one -> `collection`; several -> `collections`. Never an empty `collections` list (REST would answer 422).
  collection: string[];
  // Omitted from the body when not given, so the server default (5) applies, not top_k_return. The CLI hard-codes no range; the server validates.
  top_k?: int32;
  // Sends rerank=false only when given; omitted otherwise.
  no_rerank: boolean;
  // Sent only when true.
  hyde: boolean;
  rag_fusion: boolean;
  // Server validates the value.
  graph_mode?: string;
  scope_filter?: string;
  // Transport options (exempt in C10).
  json: boolean;
  api_url: string;
  api_key?: string;
  // No filters, include_metadata or acl_context options exist (brief Out of Scope).
}

// Human output on stdout: each result as `search` prints it (rank, score, collection, source path, excerpt) with its score breakdown indented below (a null part prints as `-`, the _NULL mark of cli/explain.py; a null score kind is left out); then sections for routing (when present), near-misses (no new renderer: _echo_near_misses reuses the shared _result_line with text="", since near-misses carry no text), excluded collections; the RAG Fusion failure reason and the applied flags rendered by the command itself. No results: "No results found." and the sections still print. acl_gate, graph provenance, stage timings and sub-queries are --json only. Every server string printed is cleaned (_clean). The shared note printer is NOT used: it would print excluded collections on stderr a second time and reads expansion_warning, which explain responses lack.
// --json: the REST body verbatim in the repo's format (indent 2, sorted keys), nothing else on stdout; the wait notice goes to stderr.
// Exit code 1 for every failure: connection failure, missing key, any REST error (503 shows "(retry after 30s)"), an unexpected response shape, and the read timeout (C8).
enum CliExit {
  ok,
  failure,
}

model CliExplainOutcome {
  exit: CliExit;
  json_body?: string;
  stdout_lines: string[];
  stderr_lines: string[];
}

// Uses module-level httpx.post inside the new module (tests patch archon_search.cli.explain.httpx.post and the cli_against_app bridge only routes module-level calls). Own shape check for the human path (nested breakdown, routing, candidates, near-misses, excluded collections); the --json path bypasses it.
