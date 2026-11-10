// C1 — RouteService.route: the one code path behind POST /route, the MCP `route` tool and (through REST) `archon-search route`.
// Interface Adapters <-> Use Cases. Lives in archon_search/services (route_command.py: RouteCommand and its normaliser; route_service.py: RouteService, RouteOutcome). The service imports no server, cli or web package (ADR 20 rule 1) and raises ServiceError for every failure (C2).
// The command carries REST's two request fields under REST's names. `slots` omitted means the server default `routing_shortlist_size` (8, config.py), read from the config by the service, never by an adapter. There is no upper bound on `slots` (REST has none and the brief's Key Decisions keep REST's input rules; roadmap D5 covers only conflicting defaults and limits and does not apply).
// The outcome is REST's four response fields and nothing else: no scores, no query, no collection descriptions. `pre_context` is null for an empty namespace, for three or fewer routable collections and for a failed confidence gate; `routable_names` tells those cases apart (filled = few collections, search them all; empty = nothing matched, nothing exists (then `pinned_names` is empty too), or every collection of the namespace is pinned (then `pinned_names` is filled and nothing is left to rank: router.py:270-288)). `decomposer_invoked` is false whenever `pre_context` is null.
// Flow, in this order: reject a blank query, then `slots` below 1 (C2, recorded as validation errors, no stage timings); list the caller's namespace collections (C3); keep the pinned names that live in that namespace; embed the query once and rank under the 30 s limit (C8), pinned collections never scored; assemble the outcome; record telemetry (C4). The query is passed to the router exactly as the caller sent it (REST today embeds `body.query` unstripped), so the shared `normalize_query` (which returns the stripped text) is NOT used for the value, only its blank-check text is shared.
namespace RouteServiceContract;

model RouteCommand {
  // Any string; a blank or whitespace-only one is rejected, a non-blank one is embedded unchanged.
  query: string;
  // At least 1 when given; omitted means the configured routing_shortlist_size.
  slots?: integer;
}

// The resolved caller (services/authz.py AuthIdentity). Only `namespace` is read: the namespace is the access boundary, there is no chunk-level ACL on route.
model AuthIdentity {
  `namespace`: string;
  admin: boolean;
}

model RouteOutcome {
  pre_context: string | null;
  // Config order, filtered to the caller's namespace, never scored, never in routable_names.
  pinned_names: string[];
  // Ranked best first; collections without a centroid or with another embedding model come last, by name.
  routable_names: string[];
  decomposer_invoked: boolean;
}

interface RouteService {
  // Raises ServiceError (C2) for every failure; the exception that caused it is attached as the cause and never copied into the detail.
  route(command: RouteCommand, caller: AuthIdentity): RouteOutcome;
}
