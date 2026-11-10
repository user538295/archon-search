// C7 — `archon-search route` command (Presentation <-> REST over HTTP).
// The CLI is an HTTP client of REST: cli/route.py imports nothing from services/ or server/ (ADR 20 rule 4) and no other cli module except _helpers (rule 3); it may import constants and click/httpx. It builds the REST request body itself and renders the REST body. Registered in cli/main.py. Models on cli/explain.py and cli/search_with_context.py. Module-level `import httpx` and `httpx.post`, so the cli_against_app bridge and the tests that patch archon_search.cli.route.httpx.post keep working.
namespace CliRouteContract;

model CliRouteOptions {
  // Positional argument. Any string; the server rejects a blank one.
  query: string;
  // Omitted from the body when not given, so the server default (routing_shortlist_size) applies. Declared as an integer: a non-integer is Click's usage error (exit 2), as --top-k on the sibling commands. No range check in the CLI; the server answers 400 "slots must be >= 1".
  slots?: integer;
  // Transport options (exempt in C10).
  json: boolean;
  api_url: string;
  api_key?: string;
}

// Human output on stdout: the pinned names then the routable names, one per line (a heading per group or a prefix is the implementer's wording; the contract is one name per line and a visible separation of the two groups); then, when pre_context is null, one line that says so and why it matters, in its two cases: routable names filled ("few collections (3 or fewer), search them all": the router returns a null pre_context with routable_names filled only when 3 or fewer collections are routable, router.py:296; more than 3 gives a non-null block) and routable names empty ("nothing matched, nothing exists, or every collection is pinned": nothing exists means pinned_names is empty too; every collection pinned means pinned_names is filled and routable_names is empty, router.py:270-288). When pre_context is not null the human output does not print the block (it is a prompt fragment, read it with --json). Every server string printed (names) is cleaned of control characters (_clean), as data.
// --json: the REST body verbatim in the repo's format (indent 2, sorted keys), nothing else on stdout; the human shape check is bypassed, as in the sibling commands.
// A 200 body that is not JSON or not a JSON object is "Error: server returned unexpected response: <problem>" on stderr, exit 1 in BOTH modes (search.py:164-175, search_with_context.py:167-178, explain.py:318-329); only the field-type shape check (the four fields have the wrong types, same message, exit 1) is human-mode only and --json bypasses it, as the siblings do.
// Exit code 1 for every failure the CLI handles: connection failure, missing key, any non-200 REST answer (400 and 504 print the server's detail through _error_message; a 504 `routing timed out` is followed by the run-again hint, the same text as the read-timeout line, because on a cold embedder the server's 504 arrives first (C8); the 500 prints the server's plain text), an unexpected response, and the read timeout (C8). Click usage errors (a missing query, a non-integer --slots) exit 2, the Click convention every sibling command follows (plan Contradictions).
// No wait notice (the longest wait is 35 s; only explain, whose wait is minutes, prints one).
enum CliExit {
  ok,
  failure,
  usage,
}

model CliRouteOutcome {
  exit: CliExit;
  json_body?: string;
  stdout_lines: string[];
  stderr_lines: string[];
}
