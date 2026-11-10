# Feature Brief: Route on one shared service (REST, MCP, CLI)

**Story Points:** 13 — estimated 2026-11-10 with /estimate (the brief first said 8; the [plan](./04_route-team-plan.md) and the estimation record say 13)

Slice S4 of the [interface parity roadmap](./roadmap.md). It follows the rules C1-C14 of [Brief 00](./00_service_layer_foundation_brief.md) and the pattern of slices S1 ([brief](./01_search_brief.md)), S2 ([brief](./02_search_with_context-brief.md)) and S3 ([brief](./03_explain-brief.md)). The roadmap line (roadmap S4, [roadmap.md](./roadmap.md) line 57) reads "MCP new; CLI new; REST converges onto one `RouteService` (REST wire unchanged)", so moving `POST /route` onto a `RouteService` is in scope, as S3 did for explain (roadmap D10), because the router call is the only place the feature's logic lives and a second and third copy would break principle 1.

## Problem

An agent or operator who has a question and many collections cannot ask "which collections should I search for this?" except through REST. `POST /route` (`server/routes_route.py`) builds a `MultiCollectionRouter` inline in the handler; MCP has no route tool and the CLI has no `route` command, so the parity registry carries two pending S4 waivers. MCP agents that want the answer today must fetch every collection's metadata and rank it themselves.

## Goal

The same query returns the same `routable_names`, `pinned_names`, `pre_context` and `decomposer_invoked` through REST, MCP and `archon-search route`, from one `RouteService` code path. The parity registry reports Route as covered on all three interfaces, with no waiver left for S4.

## Users & Context

- Agents (MCP) that hold a prompt and must pick which collections to pass to `search`: they call `route` first, then `search` per name.
- Operators and developers who want to see in a terminal which collections the router picks for a prompt, next to `search` and `explain`.
- API clients (REST): no change on the wire. Request and response shape, statuses (`400`, `504`, `500`), content types, bodies and the OpenAPI snapshot stay as they are; the one accepted delta is that the plain-text `500` now carries the request-id and CORS headers every other answer has (plan Q25).

## Core Flow

1. The caller sends a query and optionally `slots` (how many collections the router may return; the server default is `routing_shortlist_size`, 8).
2. The service rejects a blank query and `slots < 1`, takes the caller's namespace and its collections, and keeps the pinned collections that live in that namespace.
3. The service embeds the query once, ranks the namespace's collections (confidence gate, cut to `slots`) and builds the response. Pinned collections are not scored.
4. The response carries `pinned_names`, `routable_names` (ranked), `pre_context` (a `<search_collections>` text block, or null) and `decomposer_invoked`. It has no scores. The query is never echoed in a successful response or recorded in telemetry.
5. CLI: `archon-search route "<query>" [--slots N] [--json]` prints the pinned and routable names, one per line, with a note when `pre_context` is null and why it matters; `--json` prints the REST body in the repo's `--json` format.
6. MCP: a new `route` tool takes `query` and optional `slots` and returns the same body; errors come back as `McpErrorResponse` with a code.

## In Scope

- `RouteService.route` with its own command and outcome types. It reuses the shared pieces of S1-S3 (the `ServiceError` type and its wire text, stage timings, the failure-log and telemetry steps) and does not copy them; the namespace's collections come through the pipeline, not a collection lookup (plan Q10). Telemetry label stays `route`.
- `POST /route` rewritten as an adapter with no change in wire behaviour, schema or OpenAPI shape; `RouteRequest` and `RouteResponse` move out of `routes_route.py` into the shared schema home so MCP never imports a route module.
- New MCP tool `route`, an adapter over the service (23 tools after this slice, 19 without a key store).
- New CLI command `route` in its own module, an HTTP client of `POST /route`, with its own request-timeout constant and its own message for a read timeout.
- Parity registry row (service method set, both waivers removed), field-level parity mapping, adapter-thinness test extended to `route`, characterization tests for the REST behaviour that stays, docs (`UserManual/60_searching.md` gets MCP and CLI sections; `600_api_reference_or_public_interface.md`, `520_api_design_and_contracts.md`, `AGENTS.md`, `README.md`, `DeveloperGuide/05_mcp_integration.md` and every page that says "REST-only: `/route`" or "22 tools"), `BREAKING.md` entry for the new MCP tool, a smoke run through the real server on all three interfaces.

## Out of Scope

- Scores in the response: `/route` returns none today and REST is the reference (see Key Decisions; roadmap D5 covers only conflicting defaults and limits). Explain keeps showing scores.
- Moving explain's routing onto the same code: explain ranks with no gate, no cut and another router construction, and returns scores; S3 settled it and no output changes here.
- Capping `slots`: cost scales with the number of collections, not with `slots`, so a cap would protect nothing and change REST.
- Chunk-level ACL (`acl_context`) on route: routing sees collection names and descriptions only; the namespace is the boundary, as on REST.
- Changing REST's 422 text for a missing or non-string `query`: left to roadmap slice X1.
- Router scoring, centroid and hybrid strategy, confidence threshold, the LLM decomposer call (it lives in the caller; ADR 04).

## Key Decisions

- **Build a `RouteService`, not adapter-local router calls** (chosen over wiring MCP and CLI straight to the router): principle 1 and the Definition of Done require one implementation; MCP cannot reach `app.state.embedder` anyway; the cost is touching working REST code, covered by characterization tests.
- **REST behaviour wins on every difference** (roadmap S4: "REST wire unchanged"; D5 covers only conflicting defaults and limits and D10 is S3-scoped): REST's wire stays as it is: status, content type and body of every answer (accepted deltas: the plain-text `500` gains the request-id and CORS headers every other answer has, plan Q25, and an app mounted without the auth middleware answers `401` instead of an attribute error, plan Q11). The service raises errors that carry a code; REST shows the status (`400`, `504`, `500`), MCP shows the code, the CLI shows the message.
- **MCP and CLI return everything REST returns** (chosen over names only): one contract; the text block is what an agent injects into its prompt. The CLI prints names and flags by default and the full body with `--json`.
- **Keep REST's input rules** (chosen over a `slots` cap): blank query and `slots < 1` rejected, 30-second limit, no upper bound on `slots`, no `BREAKING.md` entry for REST (the `500`'s extra headers are additive and not breaking, plan Q25).
- **MCP follows the S3 pattern for errors and the no-echo rule**: a rejected query is never echoed; codes follow the service's error table; the exact code names are fixed in the plan.
- **Separate CLI module and command**, flag `--slots` in the REST field name, `--json`, `--api-url`, `--api-key`, no range checks in the CLI (the server answers), exit code 1 for every failure the CLI handles (a Click usage error, such as a non-integer `--slots`, exits 2; plan Q17).

## Edge Cases & Constraints

- **Empty namespace, or three or fewer routable collections, or a failed confidence gate**: `pre_context` is null and `decomposer_invoked` is false. `routable_names` tells them apart: filled means "few collections, search them all"; empty means nothing matched, nothing exists (then `pinned_names` is empty too), or every collection is pinned (then `pinned_names` is filled). The CLI says so in one line, the MCP tool description says it.
- **Cold embedder**: a call made before the server's model warm-up has finished, or after it failed, loads the model inside the 30-second window and can time out (`504 routing timed out` on REST, `timeout` on MCP; on the CLI the server's message followed by a line telling the user to run again, and the same line after the CLI's own read-timeout message when the server does not answer). The CLI request timeout is set a little above 30 s so the server's answer arrives first.
- **Pinned collections**: come from the server-wide config, filtered to the caller's namespace, never scored, never in `routable_names`.
- **A failed collection listing**: REST answers a plain-text `500` today, so MCP gets `internal_error` / `route failed` with no retry signal, where MCP `search` and `explain` answer the retryable `metadata_store_error` for the same store failure. Accepted: REST behaviour wins (plan Q9). The CLI prints the server's `500` text and exits 1.
- **Collections without a centroid or with another embedding model**: unscored, placed last by name, as today.
- **`pre_context` is text for a language model and is built from document-derived descriptions** (escaped by the router's `_render_description`): the CLI's text mode never prints it (`--json` carries it, as data) and the MCP description tells agents to treat it as data.
- **Telemetry**: success, validation error, timeout and internal error are recorded on every interface; MCP records nothing today because it has no tool. The structural no-raw-query invariant is untouched.
- **Counts that change**: the MCP tool count goes from 22 to 23 (19 always registered, up from 18) in `AGENTS.md`, `README.md`, `DeveloperGuide/05_mcp_integration.md`, `520_api_design_and_contracts.md`, `tests/test_readme_contract.py` and `tests/integration/test_mcp_slice1_be3.py`.
- **Duplicate `RouteResponse`**: a same-shaped dataclass sits in `types.py` (used by `tests/test_types.py` only); the plan removes or renames it so the name has one meaning.
- **Old tests** that patch `_build_router` in `routes_route.py` are re-pointed at the service seam, not re-pinned.

## Open Questions

For `/plan-maker`; resolved by the plan, whose Q1-Q6 answer each of these, and which names the outcomes a user can see (the MCP codes and texts, the CLI's wait and usage exit code, the run-again hint after a 504 or a read timeout, the failed-listing `internal_error` with no retry signal on MCP, the `500`'s headers).

- **Embedder source:** REST uses `app.state.embedder`; MCP and a service reach `embedder_cache` and `pipeline.global_embedder`. Verify they are the same object, or pick one, so the same query ranks the same on every interface. Decide the cold-start error mapping (`embedder_not_ready`, load failure) against explain's.
- **MCP error codes** for blank query, `slots < 1`, timeout and internal error, and how `400` survives next to the service's `VALIDATION` kind (`422` on REST for search).
- **Disconnect cancellation:** `/route` is not on `CancelOnDisconnectMiddleware` and `route` would not be in `SEARCH_TOOL_NAMES`; keep it that way or add both (the call is one embedding, not a pipeline).
- **CLI timeout constant and the 30-second limit:** the `constants.py:19` TODO ties the limit to `/route`; decide whether the service takes the limit from a shared constant.
- **Schema home** for `RouteRequest` and `RouteResponse` and the fate of the `types.py` duplicate.
- **Telemetry stage timings** on the validation-error path (not emitted today).

## Future Iterations

- A `--scores` view on route (REST, MCP and CLI together) if agents need to see why a collection was picked.
- A configurable routing time limit, if cold starts hurt in real use.
- One routing code path for route and explain, if the two ever need to agree on gating.

## Recommendation

Build it now, while S1-S3 are fresh. The MCP tool and the CLI command are small; the real work is the service extraction behind a REST route that must not change on the wire (status, content type, body), which is why the characterization tests come first. Do not compromise on one implementation (no router call in either adapter), on REST staying unchanged (OpenAPI snapshot and statuses), or on the smoke run that sends one query through REST, MCP and the CLI and compares the names.

## Acceptance (observable)

- The same query returns the same `routable_names`, `pinned_names`, `pre_context` and `decomposer_invoked` through REST, the MCP `route` tool and `archon-search route --json` against a running server.
- `archon-search route` text output lists pinned and routable names and says when `pre_context` is null.
- A blank query and `slots < 1` are rejected on all three interfaces; a call that exceeds 30 s answers `504 routing timed out` on REST, a timeout code on MCP and a clear error with exit code 1 on the CLI (the server's 504 message followed by a run-again hint).
- The OpenAPI snapshots are unchanged and REST responses are unchanged on the wire (the plain-text `500` gains the request-id and CORS headers, plan Q25); the MCP tool count is 23 everywhere it is stated.
- `BREAKING.md` records the new MCP tool; the parity registry marks Route as covered on all three interfaces with both waivers gone; the default suite, `uvx ruff@0.17.3 check .` and the 85% coverage gate pass.

---

## References

- **Team plan:** [04_route-team-plan.md](./04_route-team-plan.md)
- **Roadmap:** [roadmap.md](./roadmap.md), slice S4
