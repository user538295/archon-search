---
id: 04-ROUTE
feature: Route on one shared service across REST, MCP and CLI
brief: 04_route-brief.md
purpose: API clients, MCP agents and operators get the same collection routing (pinned_names, routable_names, pre_context, decomposer_invoked) from one RouteService method, and agents and terminals gain the route tool and command that only REST had.
audience: Maintainers of archon-search (and the coding agents that implement this slice without memory of this discussion); the fourth consumer of the service layer built in roadmap S0 and proven in roadmap S1, S2 and S3.
status: planned    # draft (open questions remain) → planned → in-progress → done
roles: [frontend, backend, tester]
architecture: clean
---

# 04-ROUTE · Route on one shared service across REST, MCP and CLI — Team Plan

**Story Points:** 13 — estimated 2026-11-10 with /estimate

**How to read this file**

- **Architecture approach:** Clean Architecture — the default; no override skill was requested. **Layers:** Presentation · Use Cases · Interface Adapters · Entities · Frameworks & Drivers.
- **Deployment boundary and role mapping:** client+server. The CLI is an HTTP-only client of the REST server (ADR 20 rule 4: the `route` command imports nothing from `services/` or `server/`); REST and MCP are server-side adapters in one FastAPI process. There is no browser frontend, so the **Frontend** role is the **CLI** (Presentation); every other layer, the two server adapters included, is **Backend**. Same mapping as [01_search-team-plan.md](./01_search-team-plan.md), [02_search_with_context-team-plan.md](./02_search_with_context-team-plan.md) and [03_explain-team-plan.md](./03_explain-team-plan.md). The repo has no layer folders: `archon_search/cli/` is Presentation, `archon_search/services/` Use Cases, `archon_search/server/` Interface Adapters, [router.py](../../../archon_search/router.py), [collection_meta.py](../../../archon_search/collection_meta.py) and [types.py](../../../archon_search/types.py) Entities, and the store, embedder, config, constants, telemetry and pipeline modules Frameworks & Drivers.
- The **Frontend, Backend, and Tester** sections are the **depth view** — each role's scope, grouped by layer.
- **Contracts** are logical and authored as linked `.tsp` files (TypeSpec 1.17.0). Internal seams, the MCP tool seam, the CLI seams and the parity check are core-construct `.tsp` files beside this plan, each compiled with `--no-emit`; the one HTTP seam, REST `POST /route`, is a TypeSpec HTTP service in [api-contracts/](./api-contracts) with an emitted `.openapi.yaml` (the existing `api-contracts/` project is reused, as [01_search-team-plan.md](./01_search-team-plan.md) did). It documents the existing frozen wire shape, not a new route. Placement follows the siblings: drafted beside the plan (and in `api-contracts/`), moved to `tsp_contract/` at close-out as the root [CLAUDE.md](../../../CLAUDE.md) prescribes (as slices S2 and S3 did), after which every link below is re-pointed.
- **Role tags** (`#frontend-role`, `#backend-role`, `#tester-role`) mark each role-owned section — filter a tag (e.g. in Obsidian) to see one role's whole scope.
- IDs (`S#` scenarios, `C#` contracts, `Q#` questions) are the traceability thread. Vocabulary kept apart on purpose: "roadmap S4" is this slice in the [roadmap](./roadmap.md), "roadmap D#" its decisions, "brief C1–C14" the rules of [Brief 00](./00_service_layer_foundation_brief.md); plan IDs `S#`, `C#`, `Q#` are never those. The brief's six Open Questions are plan Q1–Q6; Q7 onward are unknowns the investigation found. The IDs stay stable: a withdrawn item keeps its ID and says so, and new IDs are appended.
- **Tasks** are not in this file — task breakdown is a separate downstream step that consumes this plan.
- **Rule:** change a contract only by team agreement.

---

## Background

`POST /route` ([routes_route.py](../../../archon_search/server/routes_route.py)) answers "which collections should I search for this query?". The handler (about 140 lines) validates the request, reads the caller's namespace collections from the store, builds a `MultiCollectionRouter` inline through `_build_router`, embeds the query once with `app.state.embedder` under a hard-coded 30-second wait, and answers four fields: `pinned_names`, `routable_names`, `pre_context` (a `<search_collections>` text block, or null) and `decomposer_invoked`. It also writes its own telemetry on four paths, its own stage timings and its own error mapping. MCP has no route tool and the CLI no route command, so the parity registry ([registry.py](../../../tests/parity/registry.py), row "S4 Route") carries two pending S4 waivers, and an agent that wants the answer today must fetch every collection's metadata and rank it itself.

Slices S1–S3 landed the application layer: `SearchService` and `ExplainService` in [search_service.py](../../../archon_search/services/search_service.py) and [explain_service.py](../../../archon_search/services/explain_service.py), the closed error set in [service_error.py](../../../archon_search/services/service_error.py), the shared steps in [service_steps.py](../../../archon_search/services/service_steps.py), the builders in [container.py](../../../archon_search/services/container.py) and the shared wire schemas in [schemas.py](../../../archon_search/server/schemas.py). Route is the fourth consumer, and the first whose REST side must not change on the wire: the OpenAPI snapshots, the statuses (`400`, `504`, a plain-text `500`) and the telemetry stay as they are (the one delta: the plain-text `500` now carries the request-id and CORS headers every other answer has, Q25), which is why the characterization tests come first.

---

## Goal

The same query returns the same `routable_names`, `pinned_names`, `pre_context` and `decomposer_invoked` through REST, MCP and `archon-search route`, from one `RouteService` code path. The parity registry reports Route as covered on all three interfaces, with no waiver left for S4.

---

## Scope

### In Scope

- `RouteService.route` with its own command and outcome types. It reuses the shared pieces of S1–S3 (stage timings, failure log and telemetry helpers, the namespace's collection listing) and copies none of them. Telemetry label stays `route`.
- `POST /route` rewritten as an adapter with no change in wire behaviour, schema or OpenAPI shape. `RouteRequest` and `RouteResponse` move out of [routes_route.py](../../../archon_search/server/routes_route.py) into [schemas.py](../../../archon_search/server/schemas.py) (Q5), so MCP never imports a route module.
- New MCP tool `route`, an adapter over the service (23 tools after this slice, 19 without a key store: Q16).
- New CLI command `route` in its own module, an HTTP client of `POST /route`, with its own request-timeout constant and its own message for a read timeout.
- Two new `ServiceErrorKind` values for the routing timeout and the unexpected failure (Q2, Q8), the validation telemetry recorded by the service (Q7), a named routing-limit constant (Q4) and the label of the shared stage-timing helper widened to admit null, in its failure-logging check as well as its type (Q15).
- Parity registry row (service method set, both waivers removed), field-level parity mapping, adapter-thinness test extended to `route`, characterization tests for the REST behaviour that stays, the six old test files re-pointed from `routes_route._build_router` to the service seam, two of their tests rewritten and two deleted (Q20), the duplicate `RouteResponse` dataclass removed (Q5).
- Docs (the list under *Documentation update*), a [BREAKING.md](../../../BREAKING.md) entry for the new MCP tool with its index row, a smoke run through the real server on all three interfaces.

### Out of Scope

- Scores in the response: `/route` returns none today and REST is the reference (the brief's Key Decisions; roadmap D5 covers only conflicting defaults and limits). Explain keeps showing scores.
- Moving explain's routing onto the same code: explain ranks with no gate, no cut and another router construction, and returns scores; S3 settled it and no explain output changes here.
- Capping `slots`: cost scales with the number of collections, not with `slots`, so a cap would protect nothing and change REST.
- Chunk-level ACL (`acl_context`) on route: routing sees collection names and descriptions only; the namespace is the boundary, as on REST.
- Changing REST's `422` text for a missing or non-string `query`: left to roadmap slice X1.
- Router scoring, centroid and hybrid strategy, confidence threshold, the LLM decomposer call (it lives in the caller; ADR 04).
- Making the routing limit configurable (Future Iteration), cancelling a route call on client disconnect (Q3), a `--scores` view.

---

## Acceptance criteria

- The same query returns the same `routable_names`, `pinned_names`, `pre_context` and `decomposer_invoked` through REST, the MCP `route` tool and `archon-search route --json` against a running server (S1).
- `archon-search route` text output lists pinned and routable names and says when `pre_context` is null (S29).
- A blank query and `slots < 1` are rejected on all three interfaces (S7, S8); a call that exceeds 30 s answers `504 routing timed out` on REST, the code `timeout` on MCP and a clear error with exit code 1 on the CLI (S16, S32).
- The OpenAPI snapshots are unchanged and the REST responses are unchanged on the wire (S24; the plain-text `500` gains the request-id and CORS headers, Q25); the MCP tool count is 23, and 19 without a key store, everywhere it is stated (S26, S41).
- [BREAKING.md](../../../BREAKING.md) records the new MCP tool; the parity registry marks Route as covered on all three interfaces with both waivers gone (S36); the default suite, `uvx ruff@0.17.3 check .` and the 85% coverage gate pass.
- A rejected or failed call never echoes a string query, in a response, telemetry or a log (S15); the four outcomes (success, validation error, timeout, internal error) are recorded in telemetry on every interface (S16, S18, S19, S20); with telemetry off nothing is enqueued and the answer is unchanged (S22). Calls refused before the service runs record nothing (MCP without a configuration or with a `ToolError`, REST `401` and `422`: S24, S25, S27), and FastAPI's `422` echoes a non-string query in `input` (roadmap X1).

---

## What does NOT change

- The REST wire: request and response schemas (component names, field order, defaults, no docstring, no `extra="forbid"`), status codes and bodies (`400 query must not be empty`, `400 slots must be >= 1`, `504 routing timed out`, the plain-text `500`), `operationId` `route_route_post` and the operation `summary` "Route" (both derived from the handler's function name, which stays `route`), the operation `description` (the handler's docstring, kept verbatim; [tests/contract/openapi_snapshot.json](../../../tests/contract/openapi_snapshot.json) line 7573; the `operationId` is at line 7574 and the `summary` at line 7612), `response_model=RouteResponse`, the decorator unchanged and no `responses=` added (it would change the snapshots; explain declares `responses=`, routes_explain.py lines 105-115, route does not), the `422` FastAPI default, and both OpenAPI snapshots ([openapi_snapshot.json](../../../tests/contract/openapi_snapshot.json) and [openapi_snapshot.json](../../../tests/server/openapi_snapshot.json)).
- Router scoring, centroid and hybrid strategy, confidence threshold and tiers (`MultiCollectionRouter`, [ADR 04](../../ADRs/04_multi_collection_router_with_centroid_preranking.md) and [ADR 07](../../ADRs/07_description_embedding_hybrid_routing.md)); `rank_with_scores` and explain's routing.
- The 30-second limit's value; the namespace as the boundary; pinned collections coming from the server-wide config; one router instance per call, also on the shared MCP service (S42).
- The store: no table, field or migration; `STORE_SCHEMA_VERSION` stays (see *Data*).
- `CancelOnDisconnectMiddleware` paths and `SEARCH_TOOL_NAMES` (Q3).

---

## Known limitations / accepted trade-offs

- **A route call made before the model warm-up has finished, or after it failed, can time out.** The lifespan warms the global embedder in a background task ([app.py](../../../archon_search/server/app.py) lines 756-768; `run_model_warmup` in [warmup.py](../../../archon_search/server/warmup.py) awaits `pipeline.warmup_models()`) and `/ready` stays unready until it ends; route never calls the embedder cache, so a call inside that window (or after a failed warm-up, which leaves the embedder lazy) loads the model inside the 30-second window, and a slow load answers `504 routing timed out` on REST, `timeout` on MCP and, from the CLI, the server's message followed by a run-again hint; the CLI also keeps its own read-timeout line, with the same hint, for a server that does not answer within 35 s. Running it again picks up the load that is still going (S16, S17, S32).
- **The CLI's text output never prints the `pre_context` block.** It is a prompt fragment for a language model, built from document-derived descriptions; `--json` carries it, as data (S29, S30, S34).
- **A call a client abandons runs to its end** (one embedding, at most 30 s): `/route` and the `route` tool stay off the disconnect-cancel lists (Q3, S28).
- **`slots` has no upper bound.** REST has none, and a cap would change REST (Out of Scope).
- **A wrong-typed MCP argument is the MCP framework's refusal, not a `McpErrorResponse`**, as for every other tool; the CLI's non-integer `--slots` is Click's usage error (exit 2) (Q17).
- **Route has no `acl_context`**: a collection's name and description are visible to every key of its namespace, as today.
- **MCP agents get no retry signal when the collection listing fails on `route`.** A failed listing is `internal_error` / `route failed` on MCP, while MCP `search` and `explain` answer the retryable `metadata_store_error` for the same store failure. This is the accepted consequence of the brief's "REST behaviour wins on every difference" (Key Decisions): REST answers a plain-text `500` there today (Q9, S18).
- **The plain-text `500` keeps its bytes; its headers and its log change.** The wire (status `500`, `content-type: text/plain; charset=utf-8`, `content-length: 21`, body `Internal Server Error`) is identical, measured (Q25). Today the handler re-raises and Starlette's outermost error middleware builds the answer outside the request-id and CORS middleware; the adapter now returns a `PlainTextResponse` (the [routes_explain.py](../../../archon_search/server/routes_explain.py) precedent), so the answer passes through them: it gains the configured request-id header (`[observability].request_id_header`, default `X-Request-ID`: [config.py](../../../archon_search/config.py) line 134, [app.py](../../../archon_search/server/app.py) lines 1295-1298) and, for a configured origin, `access-control-allow-origin` and `vary: Origin`, like every other answer of the server. The service logs the failure with its traceback (`with_traceback=True`, as S1-S3 do), so the traceback stays in the log. Not breaking, by the criterion of Q25 (Q25, C5, S18).
- **Any `TimeoutError`, not only the 30 s limit, becomes `routing timed out`.** Since Python 3.11 `TimeoutError` is an `OSError` ([140_error_handling_strategy.md](../../Architecture/140_error_handling_strategy.md) line 106), so a store `ETIMEDOUT` during the collection listing also answers `504 routing timed out` on REST, `timeout` on MCP and the server's message plus the run-again hint on the CLI, as today's handler catches `TimeoutError` around its whole try block (C3, S16). Intended: REST wins.
- **The CLI's 35 s timeout assumes a fast collection listing and router build.** Only the embedding wait is bounded by the 30 s limit; the listing and the router construction run before it, unbounded, as today ([routes_route.py](../../../archon_search/server/routes_route.py) lines 120-129), so the server's `504` beats the CLI's read timeout only when they take under 5 s (C8, S32).

---

## Approach & architecture

Clean Architecture, applied to a repo with no layer folders: `archon_search/services/` is the **Use Cases** home. A new `RouteService` class runs the brief's flow once and raises `ServiceError` for every failure; the steps it shares with `SearchService` and `ExplainService` are reused from [service_steps.py](../../../archon_search/services/service_steps.py), not copied; REST and MCP shrink to turning transport input into a command and the outcome into a response through one shared render; the CLI stays an HTTP client of REST and renders the REST body.

### Architecture

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  CLIMAIN["cli/main.py *(mod)*"]
  CLIROUTE["cli/route.py *(new)*"]
  ROUTES["server/routes_route.py *(mod)*"]
  MCP["server/mcp.py *(mod)*"]
  MCPTOOL["MCP tool route *(new)*"]
  SCHEMAS["server/schemas.py *(mod)*"]
  RRR["RouteRequest and RouteResponse *(mod)*"]
  SVC["services/route_service.py *(new)*"]
  CMD["RouteCommand and RouteOutcome *(new)*"]
  CONT["services/container.py *(mod)*"]
  ERR["services/service_error.py *(mod)*"]
  STEPS["services/service_steps.py *(mod)*"]
  CONST["constants.py *(mod)*"]
  TYPES["types.py RouteResponse dataclass *(rm)*"]

  CLIMAIN --> CLIROUTE
  CLIROUTE --> ROUTES
  CLIROUTE --> CONST
  ROUTES --> SVC
  ROUTES --> CONT
  ROUTES --> SCHEMAS
  MCP --> MCPTOOL
  MCP --> SVC
  MCP --> CONT
  MCP --> SCHEMAS
  SCHEMAS --> RRR
  SVC --> CMD
  SVC --> ERR
  SVC --> STEPS
  SVC --> CONST
  CONT --> SVC
  RRR -.-> TYPES

  class CLIROUTE newNode;
  class MCPTOOL newNode;
  class SVC newNode;
  class CMD newNode;
  class CLIMAIN modNode;
  class ROUTES modNode;
  class MCP modNode;
  class SCHEMAS modNode;
  class RRR modNode;
  class CONT modNode;
  class ERR modNode;
  class STEPS modNode;
  class CONST modNode;
  class TYPES rmNode;
```

_Scope limited to changed nodes only: the full component set has 29 nodes and the one-hop expansion also exceeds 15. The unchanged neighbours are in the layer map below; the two parity registries are test data, listed in the companion table instead of drawn._

| Component | Change | Why |
|-----------|--------|-----|
| `RouteService` (`services/route_service.py`) | new | The one code path: validation, namespace collection listing, pinned filter, one seeded router per call under the routing limit, outcome, telemetry |
| `RouteCommand`, its normaliser, `RouteOutcome` (`services/route_command.py`, `services/route_service.py`) | new | Transport-free command (`query`, `slots`) and the four-field outcome; the blank-query check keeps the caller's text unstripped (Q14) |
| `cli/route.py` | new | HTTP client of `POST /route`: names one per line, the null-`pre_context` note, `--json`, own request timeout and read-timeout message |
| MCP tool `route` | new | Adapter over the service; description tells agents what `pre_context` is and when it is null |
| [routes_route.py](../../../archon_search/server/routes_route.py) | modified | Rewritten as an adapter with its own error table (`VALIDATION`→400, timeout→504, failure→a `PlainTextResponse` 500, the [routes_explain.py](../../../archon_search/server/routes_explain.py) precedent), exhaustive over every `ServiceErrorKind` with `assert_never` as that file is (lines 90-91; the other kinds are unreachable rows, never a `case _` fallback that would turn a future kind into a plain 500); keeps the function name `route` and its docstring verbatim (both published in the OpenAPI snapshots); `_build_router`, `_redact_validation`, inline telemetry and timings leave it |
| [mcp.py](../../../archon_search/server/mcp.py) | modified | Registers `route` beside `explain`; lazy service build; docstring count 18→19 and its `config` sentence (lines 458-461, which lists the tools that need `config` and their `*_service_unavailable` log events) gains `route` and `route_service_unavailable` |
| [schemas.py](../../../archon_search/server/schemas.py) | modified | Hosts `RouteRequest`, `RouteResponse` and `render_route_outcome` (C9) |
| `RouteRequest`, `RouteResponse` (Pydantic) | modified | Moved verbatim out of the route module; names, order and defaults frozen by the snapshots |
| [service_error.py](../../../archon_search/services/service_error.py) | modified | Two kinds, `ROUTING_TIMED_OUT` and `ROUTE_FAILED`, with their codes, fixed texts and telemetry outcomes (C2) |
| [service_steps.py](../../../archon_search/services/service_steps.py) | modified | `run_with_stage_timings` and `log_stage_timings` admit a null label, including the `isinstance(collection, str)` failure-path check (Q15) |
| [container.py](../../../archon_search/services/container.py) | modified | `build_route_service` and `build_route_service_from_state` beside the explain builders |
| [constants.py](../../../archon_search/constants.py) | modified | `ROUTING_TIMEOUT_SECONDS`, the CLI route timeout and its margin; the TODO above `SEARCH_TIMEOUT_SECONDS` stops pointing at a literal that is gone (C8) |
| [main.py](../../../archon_search/cli/main.py) | modified | Imports and registers the `route` command |
| [types.py](../../../archon_search/types.py) `RouteResponse` | removed | A same-shaped dataclass, used only by [test_types.py](../../../tests/test_types.py); the name now has one meaning (Q5) |
| [registry.py](../../../tests/parity/registry.py), [field_registry.py](../../../tests/parity/field_registry.py) | modified | Route row claims all three interfaces; a `ROUTE_*` field mapping (C10) |

**Layer map (and role mapping)**

| Layer | Role | Components |
|-------|------|-----------|
| Presentation | **Frontend** (Click CLI) | `cli/route.py` (new), [main.py](../../../archon_search/cli/main.py) registration, [_helpers.py](../../../archon_search/cli/_helpers.py) (unchanged helpers) |
| Use Cases | Backend (Python) | `RouteService.route`, `RouteCommand` and normaliser, `RouteOutcome` (new); shared steps in [service_steps.py](../../../archon_search/services/service_steps.py); [service_error.py](../../../archon_search/services/service_error.py) kinds; [container.py](../../../archon_search/services/container.py) builders; [authz.py](../../../archon_search/services/authz.py) `AuthIdentity` |
| Interface Adapters | Backend (Python) | [routes_route.py](../../../archon_search/server/routes_route.py) (adapter), the MCP `route` tool in [mcp.py](../../../archon_search/server/mcp.py), [schemas.py](../../../archon_search/server/schemas.py) models and render, [app.py](../../../archon_search/server/app.py) wiring (unchanged) |
| Entities | Backend (Python) | `MultiCollectionRouter` ([router.py](../../../archon_search/router.py), unchanged), `CollectionMeta` ([collection_meta.py](../../../archon_search/collection_meta.py)), [types.py](../../../archon_search/types.py) (duplicate removed) |
| Frameworks & Drivers | Backend (Python) | [pipeline.py](../../../archon_search/pipeline.py) `SearchPipeline` (`get_all_collections_meta`, `global_embedder`), [store.py](../../../archon_search/store.py), [embedder.py](../../../archon_search/embedder.py), [config.py](../../../archon_search/config.py), [constants.py](../../../archon_search/constants.py), [entry.py](../../../archon_search/telemetry/entry.py) (`EndpointKind.route`, unchanged) |

**What changes**

- The route logic (validate, list the namespace's collections, pinned filter, router, 30 s limit, response, telemetry, stage timings) moves from the handler to `RouteService.route` (Use Case). The handler shrinks to: resolve the caller, build the command, call the service, render the outcome or the error row (Adapter).
- The MCP `route` tool is a second thin adapter over the same service; the CLI `route` command a client of REST.
- The router factory stays as a module-level seam of the service module, called once per request with today's keyword arguments, so the old tests re-point to it (Q20: their fake apps and two direct `_build_router` tests change too).
- Validation errors, the routing timeout and the unexpected failure become `ServiceError` kinds; REST maps them back to its frozen bodies, MCP shows `detail` and `code`, the CLI shows REST's message.

**Key decisions (from the brief, plus plan decisions flagged *plan*)**

- One `RouteService`, not adapter-local router calls; REST behaviour wins on every difference (the brief's Key Decisions and roadmap S4; D5 covers only conflicting defaults and limits and D10 is S3-scoped, as [03_explain-team-plan.md](./03_explain-team-plan.md) corrected).
- MCP and CLI return everything REST returns; the CLI prints names and flags by default and the full body with `--json`.
- REST's input rules are kept: blank query and `slots < 1` rejected, 30-second limit, no upper bound on `slots`.
- *Plan* — the service reads the namespace's collections and the embedder through `SearchPipeline` (`get_all_collections_meta(namespace)`, `global_embedder`), exactly as `ExplainService` does and as REST's store and embedder objects are the same objects (Q1, Q10).
- *Plan* — two new kinds instead of reusing `TIMEOUT` and `INTERNAL`, so MCP shows `routing timed out` and `route failed`, not "search timed out" and "search failed" (Q8).
- *Plan* — the service records the validation telemetry itself; `ServiceError.telemetry` for `VALIDATION` stays empty so search and explain keep recording nothing for it (Q7).
- *Plan* — the plain-text `500` is a `PlainTextResponse` from the adapter's error table, as in [routes_explain.py](../../../archon_search/server/routes_explain.py) (`_PLAIN_500_BODY`, line 36): the wire stays identical (status `500`, `text/plain`, body `Internal Server Error`) and the service logs the failure with its traceback, as S1–S3 do (the query is never a log argument, which is how S1–S3 meet the no-raw-query rule). Today's handler re-raises, so the log source and the headers change (measured: the answer gains the configured request-id header and, for a configured origin, the CORS headers) although the bytes do not (Q25, C5, S18).
- *Plan* — the routing limit is its own constant, and the shared blank-query helper is not used for the value, because it strips (Q4, Q14).

### Actors & Use Cases

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  AGENT["Agent (MCP client)"]
  OP["Operator or developer (CLI)"]
  RESTC["REST API client"]
  EMB["Embedding model"]
  TEL["Telemetry writer"]
  UCREST(["Route a query via REST"])
  UCMCP(["Route a query via MCP tool route *(new)*"])
  UCCLI(["Route a query via CLI route *(new)*"])
  UCSEARCH(["Search collections by routed names"])
  UCEXPLAIN(["Explain a query"])

  RESTC --> UCREST
  AGENT --> UCMCP
  AGENT --> UCSEARCH
  OP --> UCCLI
  OP --> UCEXPLAIN
  UCCLI --> UCREST
  UCREST --> EMB
  UCMCP --> EMB
  UCREST --> TEL
  UCMCP --> TEL

  class UCMCP newNode;
  class UCCLI newNode;
```

### Flows

#### User Flow

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;

  A["Caller holds a prompt and many collections"]
  B{"Which interface?"}
  C["REST: POST /route"]
  D["MCP: route tool *(new)*"]
  E["CLI: archon-search route *(new)*"]
  F{"Blank query or slots below 1?"}
  G["Rejected: 400, validation_error or exit 1"]
  H["Names returned: pinned_names, routable_names, pre_context, decomposer_invoked"]
  I{"pre_context null?"}
  J["Inject pre_context as data, pick names"]
  K["Search all routable_names, or stop if none"]
  L["search once per chosen name"]

  A --> B
  B --> C
  B --> D
  B --> E
  C --> F
  D --> F
  E --> F
  F -- yes --> G
  F -- no --> H
  H --> I
  I -- no --> J
  I -- yes --> K
  J --> L
  K --> L

  class D newNode;
  class E newNode;
```

#### Data Flow

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;

  CLI["cli/route.py *(new)*"]
  REST["routes_route.py *(mod)*"]
  MCPT["MCP tool route *(new)*"]
  SVC["RouteService *(new)*"]
  PIPE["SearchPipeline"]
  STORE["LanceDB collection meta table"]
  CFG["Config: pinned, shortlist, routing"]
  ROUTER["MultiCollectionRouter"]
  EMBD["Global embedder"]
  TELW["Telemetry writer"]

  CLI -- "POST /route: query, slots" --> REST
  REST -- "RouteCommand" --> SVC
  MCPT -- "RouteCommand" --> SVC
  SVC -- "namespace" --> PIPE
  PIPE -- "read meta rows" --> STORE
  PIPE -- "namespace collections" --> SVC
  CFG -- "pinned, shortlist, strategy" --> SVC
  SVC -- "query, seeded meta, slots" --> ROUTER
  ROUTER -- "embed query once" --> EMBD
  ROUTER -- "pre_context, routable names, flag" --> SVC
  SVC -- "RouteOutcome" --> REST
  SVC -- "RouteOutcome" --> MCPT
  SVC -- "one entry per call" --> TELW

  class CLI newNode;
  class MCPT newNode;
  class SVC newNode;
  class REST modNode;
```

#### Sequence

```mermaid
sequenceDiagram
  participant C as Caller (REST, MCP, or CLI through REST)
  participant A as Adapter (routes_route or MCP route tool)
  participant S as RouteService
  participant P as SearchPipeline
  participant R as MultiCollectionRouter
  participant E as Global embedder
  participant T as TelemetryWriter

  C->>A: query, slots
  A->>S: route(command, caller)
  alt blank query or slots below 1
    S->>T: validation_error entry (empty_query or slot_out_of_range)
    S-->>A: ServiceError validation, no stage timings
    A-->>C: 400, validation_error, or CLI exit 1
  else valid request
    alt the run answers (listing, router build and the 30 s wait together)
      S->>P: get_all_collections_meta(namespace)
      P-->>S: the namespace collections
      S->>R: build one router seeded with them
      S->>R: get_pre_context(query, pinned_names, slots) under 30 s
      R->>E: embed_one(query)
      E-->>R: vector
      R-->>S: pre_context, routable names, decomposer flag
      S->>T: ok entry (pinned and routable names)
      S-->>A: RouteOutcome
      A-->>C: four fields
    else a TimeoutError anywhere in the run (limit passes)
      S->>T: timeout entry
      S-->>A: ServiceError routing_timed_out
      A-->>C: 504, timeout, or CLI error line with the run-again hint
    else any other exception in the run (listing or router build included)
      S->>T: internal_error entry
      S-->>A: ServiceError route_failed
      A-->>C: plain-text 500, internal_error, or CLI exit 1
    end
  end
```

### Prior decisions

| Decision | Rationale | Constraint |
|----------|-----------|------------|
| [ADR 20](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md): the application layer `archon_search/services/` owns each feature once; REST and MCP are adapters, the CLI is an HTTP client of REST; boundaries are enforced by tests | Stop drift between interfaces; make dependency direction checked | `services/` imports no `server`, `cli`, `fastapi`, `starlette`, `fastmcp`, `click`, `httpx`, `uvicorn`; no `server/` file imports a `routes_*` module or `server.mcp` (so `RouteRequest`/`RouteResponse` move to `schemas.py`); a CLI command module imports only `cli/_helpers`, nothing from `services/` or `server/`; allowlist only shrinks; the registry row must claim REST, MCP and CLI |
| ADR 20 Amendments (S1–S3): `ServiceError` over a closed kind set, command + normaliser per service, builders in `container.py` (REST per request from `app.state`, MCP lazily), per-adapter error tables, schemas + render in `schemas.py`, no adapter timeout aliases, field-level parity | Record how S1–S3 applied the pattern | S4 repeats the shape (`RouteCommand`, `RouteOutcome`, `RouteService.route`, factories, REST `_error_response` table, schema move, `ROUTE_*` parity tables) and appends its own dated Amendment; each route handles `EmbedderNotReadyError` itself (the app-wide handler was deleted in S3), which route never needs |
| [ADR 04](../../ADRs/04_multi_collection_router_with_centroid_preranking.md): `MultiCollectionRouter` centroid pre-ranking, confidence gate, tiers, pinned collections removed before tiering | Bound query cost; make "nothing relevant" explicit | Scoring, gate and tiers are unchanged (Out of Scope); the service reuses the router and never re-implements ranking. The ADR's JSON-RPC metadata fetch still holds only for an unseeded router; the service always seeds |
| [ADR 07](../../ADRs/07_description_embedding_hybrid_routing.md): `routing_strategy` default `centroid`, opt-in `hybrid` blend | Diffuse corpora fail the centroid gate | The service passes `routing_strategy` and `routing_description_weight` through unchanged, so every interface ranks the same (explain's router construction omits them and must not be copied) |
| [ADR 05](../../ADRs/05_opt_in_local_telemetry_no_raw_query.md): telemetry has no query field | Privacy independent of operator vigilance | Route telemetry goes through `from_route_response` and `from_error` only; the service, the MCP tool and logs never carry the query |
| [ADR 08](../../ADRs/08_per_collection_embedder_lru_cache.md) and [ADR 11](../../ADRs/11_embedder_cache_bounded_waiter_timeout.md): the embedder cache and its bounded waiter | Per-collection models; a wedged load must not block waiters forever | Route embeds with the pipeline's global embedder (collections on another model score as unscored), never through the cache, so `embedder_not_ready` cannot occur on route (Q1) |
| [ADR 09](../../ADRs/09_mcp_http_mount_and_namespace_propagation.md) (superseded in part by [ADR 17](../../ADRs/17_mcp_namespace_via_public_get_http_request.md)): MCP namespace resolved per request through the public `get_http_request()` | Namespace is the isolation boundary | The MCP `route` tool reads the namespace per call and fails closed without an identity; `get_http_request` stays a module attribute of `mcp.py` |

### Contradictions

**Code vs. docs**

- [60_searching.md](../../UserManual/60_searching.md) lines 68-98 (REST `POST /route`) list `200`, `400` and `504` but no `500`, while the handler re-raises any other exception and Starlette answers a plain-text `500` ([routes_route.py](../../../archon_search/server/routes_route.py) lines 197-213; [140_error_handling_strategy.md](../../Architecture/140_error_handling_strategy.md) line 103 documents it). The code is correct, and the brief names `500` as a REST status. Owner: **doc needs updating**.

**Brief vs. reality** (each is resolved in this revision; the owner is `open question` as the skill requires, pointing at the answer)

- _Checked and accurate:_ "22 tools" (15 registrations before the key-store gate, 4 inside it, 3 after: [mcp.py](../../../archon_search/server/mcp.py)); the `constants.py:19` TODO ([constants.py](../../../archon_search/constants.py) line 19); the two pending S4 waivers ([registry.py](../../../tests/parity/registry.py) lines 91-119); the duplicate dataclass used only by [test_types.py](../../../tests/test_types.py); the 30-second limit as a literal; the `route` telemetry label and `EndpointKind.route`; "MCP records nothing today" (no route tool exists); `routing_shortlist_size` 8 ([config.py](../../../archon_search/config.py) line 364).

- The brief's "Counts that change" list names six places for 22→23, but the count appears in more places and the base count of tools that always register (18) changes too: [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) line 541 and [120_services_and_integration_architecture.md](../../Architecture/120_services_and_integration_architecture.md) line 75 also say 22, and 18→19 appears in [README.md](../../../README.md) line 214, [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md) line 15 (line 107 says only "22 entries": 22 → 23 there, no 18), [test_readme_contract.py](../../../tests/test_readme_contract.py) lines 37 and 43 (22) and 38 and 42 (18), [test_mcp_slice1_be3.py](../../../tests/integration/test_mcp_slice1_be3.py) lines 5, 101, 104 and 115 (22) and 6, 128-134 and 152 (18), [test_mcp_explain.py](../../../tests/server/test_mcp_explain.py) line 112 (`len(app.tools) == 18`), [test_lcd_be32_mcp_description_tools.py](../../../tests/integration/test_lcd_be32_mcp_description_tools.py) lines 32-33 and 37 (22 and 18), [test_mcp_update_collection.py](../../../tests/server/test_mcp_update_collection.py) line 95, [test_mcp_export.py](../../../tests/test_mcp_export.py) line 124 and the docstring at [mcp.py](../../../archon_search/server/mcp.py) line 456. Owner: open question → Q16.
- The brief says the service reuses "collection lookup". [service_steps.py](../../../archon_search/services/service_steps.py) `lookup_collection` looks one collection up and does not fit; the real reuse is `SearchPipeline.get_all_collections_meta(namespace)` plus `run_with_stage_timings`, `report_failure` and `enqueue`. `map_failures` is not reused: it is not a bare fallback ([service_steps.py](../../../archon_search/services/service_steps.py) lines 99-122 also maps `EmbedderNotReadyError`, `SearchBudgetExceeded` and `FanoutTimeoutError` to `TIMEOUT`, `CollectionNotFoundError` to `NOT_FOUND`, `MetadataLookupError` to `METADATA_STORE_ERROR`), so the service catches `TimeoutError` itself first (`ROUTING_TIMED_OUT`) and then its own catch-all (`ROUTE_FAILED`), as the handler does. Owner: open question → Q10.
- The brief says "exit code 1 for every failure" on the CLI. A missing query or a non-integer `--slots` is Click's usage error, exit 2, as for every sibling command ([explain.py](../../../archon_search/cli/explain.py) declares `--top-k` as an integer). Owner: open question → Q17.
- The brief's Open Question on `_build_router` tests and the findings' "pycache hits only": six test sources patch `_build_router` (see Q20). Not a contradiction of the brief, which says "old tests"; recorded so the count is known.
- _Brief corrections made at close-out, beside the ones above:_ the brief says explain ranks with "another embedder", but [explain_service.py](../../../archon_search/services/explain_service.py) line 327 takes `pipeline.global_embedder`, the object route uses; the real difference is the router construction (explain's omits the strategy, weight and gate settings), so the brief reads "another router construction", as this plan's Out of Scope does. The brief and this plan cited roadmap D5 (and D10) for "REST is the reference": D5 ([roadmap.md](./roadmap.md) line 37) covers only conflicting defaults and limits and D10 (line 42) is S3-scoped, as [03_explain-team-plan.md](./03_explain-team-plan.md) already corrected; the citation is the brief's Key Decisions and roadmap S4 (line 57). The brief's story points (8) differed from the estimation record's (13, [2026-11-10-04-route-s4-route-on-one-shared-service.json](../../../.harness-goodies/estimations/2026-11-10-04-route-s4-route-on-one-shared-service.json)); the brief now says 13.

**Findings vs. code** (trusted the code)

- The structured-output findings draw `RouteService` depending directly on [store.py](../../../archon_search/store.py), [embedder.py](../../../archon_search/embedder.py) and [config.py](../../../archon_search/config.py). The code pattern (`ExplainService._run_routed`, `_run_fanout`) reaches the store and the embedder through `SearchPipeline` (`get_all_collections_meta`, `global_embedder`); the plan follows it, which also answers how MCP, which has no `app.state`, gets them (Q10).
- The contracts findings mark "the pipeline's store is the same `SearchStore` as `app.state.search_store`" as an inference; it is read in code: [app.py](../../../archon_search/server/app.py) lines 1418-1419 and [pipeline.py](../../../archon_search/pipeline.py) line 542.
- The backend findings leave `fetch_metadata` caching of an empty list open; it is settled in code (Q12, [router.py](../../../archon_search/router.py) lines 73-75 and 103-104): an empty seeded list is a seeded cache.
- The frontend findings cite smoke models at `tests/test_explain.py` and `tests/test_cli_explain.py`; the real files are [test_explain.py](../../../tests/smoke/test_explain.py) and [test_cli_explain.py](../../../tests/smoke/test_cli_explain.py).

---

## Contracts / seams

Boundaries where roles must agree. **Logical, not code.** Changing one requires team agreement. **Tooling used: TypeSpec 1.17.0.** The internal seams (C1–C4, C9), the MCP tool seam (C6: JSON-RPC tool calls, not REST routes, so no OpenAPI, as in [01_search-c6-mcp-search-tool.tsp](./01_search-c6-mcp-search-tool.tsp)), the CLI seams (C7, C8) and the parity check (C10) are core-construct `.tsp` files beside this plan, each compiled clean with `tsp compile <file> --no-emit`. The one HTTP seam, REST `POST /route` (C5), is a TypeSpec HTTP service in [api-contracts/](./api-contracts) with an emitted `.openapi.yaml` (compiled clean with the `@typespec/openapi3` emitter). C5 changes nothing on the wire: the OpenAPI snapshots, not the emitted YAML, are the byte-level check; the YAML is a logical rendering that also shows the `400`, `504` and plain-text `500` the snapshots do not declare. All files move to `tsp_contract/` at close-out.

**C1 — Route command, outcome and service**  *(Interface Adapters ↔ Use Cases)* — [04_route-c1-route-service.tsp](../../../tsp_contract/04_route-c1-route-service.tsp)
One operation: the service takes a command and a resolved caller and returns an outcome. The command carries REST's two field names (`query`, `slots`); `slots` omitted means the configured `routing_shortlist_size`. The outcome is REST's four fields and nothing else. The flow runs in a fixed order (blank query, `slots`, collection listing, pinned filter, one rank under the limit, outcome, telemetry), the query reaches the router exactly as sent, and failures are `ServiceError` only.

**C2 — ServiceError kinds and the route validation rules**  *(Use Cases, read by every adapter's error table)* — [04_route-c2-service-error-and-validation.tsp](../../../tsp_contract/04_route-c2-service-error-and-validation.tsp)
`VALIDATION` is reused (REST's route table maps it to 400, not the 422 the other routes use); two new kinds, `ROUTING_TIMED_OUT` (code `timeout`, `routing timed out`) and `ROUTE_FAILED` (code `internal_error`, `route failed`), each with its REST status or plain-text 500, MCP code and telemetry outcome. The two validation rules, their order and texts, and the telemetry `error_kind` each records. The new kinds add two unreachable rows (one per kind) to each of the three exhaustive adapter tables (`routes_search.py`, `routes_search_with_context.py`, `routes_explain.py`, each ending in `assert_never`); `routes_openai_shim.py` ends in `case _` with no `assert_never` and needs none. `routes_route.py`'s own table is exhaustive in the same form (three live rows, the other kinds as unreachable rows, `assert_never`), not three rows and a fallback: a `case _` would silently turn a future kind into a plain 500.

**C3 — Shared steps and the router source**  *(Use Cases internal; Use Cases ↔ core)* — [04_route-c3-shared-steps-and-router-source.tsp](../../../tsp_contract/04_route-c3-shared-steps-and-router-source.tsp)
Which S1–S3 steps route reuses (failure log and telemetry, stage timings with a null label that its failure-path check also admits), which it does not (`lookup_collection`, the stripping normaliser, `map_failures`), where the collections and the embedder come from (the pipeline), the one-router-per-call seam with today's keyword arguments, the timeout rule that matches today's handler (`TimeoutError` caught first, then a catch-all), the timed run (listing, router build and `wait_for` together, as today's recorder spans the whole try) and the failure log (with its traceback, never the query: Q25).

**C4 — Route telemetry**  *(Use Cases ↔ telemetry writer)* — [04_route-c4-telemetry.tsp](../../../tsp_contract/04_route-c4-telemetry.tsp)
Label `route`, one record per outcome written by the service on every interface, never the query; the status and `error_kind` per outcome, equal to what REST records today; stage timings as a log record (`collection` null) on success, timeout and internal error only.

**C5 — REST `POST /route`**  *(client ↔ server; the seam the CLI uses; unchanged)* — [04_route-c5-rest-route.tsp](../../../tsp_contract/04_route-c5-rest-route.tsp), [04_route-c5-rest-route.openapi.yaml](../../../tsp_contract/04_route-c5-rest-route.openapi.yaml)
The existing request and response models and the status map: 200; 400 `{"detail"}` for a blank query or `slots < 1`; 422 FastAPI's default list; 504 `{"detail": "routing timed out"}`; a plain-text 500 `Internal Server Error` for any other failure (the adapter returns a `PlainTextResponse`, as explain does: the same status, `text/plain` and body as the re-raise today, plus the request-id and CORS headers every other answer carries; the service logs the failure with its traceback: Q25); no `Retry-After`, no 503. The emitted YAML is a logical rendering, not a replacement for the snapshots.

**C6 — MCP `route` tool**  *(client ↔ server over MCP)* — [04_route-c6-mcp-route-tool.tsp](../../../tsp_contract/04_route-c6-mcp-route-tool.tsp)
Arguments `query` and optional `slots`; response equal to REST's body; errors as `{error, code}` with the four codes fixed here: `validation_error` (blank query, `slots < 1`), `timeout` (`routing timed out`), `internal_error` (`route failed`, also without a configuration) and `schema_validation_error` (kept for `route` as the framework-uniform guard every MCP tool with a Pydantic response has, Q2); registered before the key-store gate; not in the disconnect-cancel set.

**C7 — CLI `route`**  *(Presentation ↔ REST over HTTP)* — [04_route-c7-cli-route.tsp](../../../tsp_contract/04_route-c7-cli-route.tsp)
The positional query and `--slots`, request-body building, the human output (names one per line, the null-`pre_context` note in its two cases, the block never printed), `--json`, exit code 1 for every handled failure (a 504 prints the server's message and the run-again hint) and Click's exit 2 for usage errors.

**C8 — Routing time limit and CLI request timeout**  *(Use Cases ↔ Presentation, through `constants.py`)* — [04_route-c8-routing-limit-and-cli-timeout.tsp](../../../tsp_contract/04_route-c8-routing-limit-and-cli-timeout.tsp)
`ROUTING_TIMEOUT_SECONDS` 30.0 replaces the handler's literal; the CLI request timeout is the limit plus a named 5 s margin (35 s); the pin test; the read-timeout message and the 504's run-again hint (one constant); the rewritten TODO pointer.

**C9 — Shared route wire-schema module**  *(Interface Adapters ↔ Interface Adapters)* — [04_route-c9-shared-route-schemas.tsp](../../../tsp_contract/04_route-c9-shared-route-schemas.tsp)
`RouteRequest` and `RouteResponse` move verbatim to `schemas.py`; one render from the service outcome that REST and MCP both call; the `types.py` duplicate is deleted.

**C10 — Field-level parity for route**  *(test-side)* — [04_route-c10-field-parity.tsp](../../../tsp_contract/04_route-c10-field-parity.tsp)
A fourth surface set and mapping tables: two request fields across the service command, REST, MCP and the CLI; four response leaves across the outcome, REST and MCP; no waiver.

---

## Data

_Skipped: this slice changes no table, field, relationship or migration. Persistence is LanceDB (an embedded vector store, not a relational schema): route only reads the `_archon_collection_meta` table through [store.py](../../../archon_search/store.py) (`get_all_collections_meta`, a full scan filtered by namespace in Python, `_META_TABLE` at line 169) and writes one telemetry JSONL entry. `STORE_SCHEMA_VERSION` ([store.py](../../../archon_search/store.py) line 235) is not bumped, no `MigrationSpec` is added, and the `TelemetryEntry` model in [entry.py](../../../archon_search/telemetry/entry.py) gains no field (`EndpointKind.route` and the `empty_query` and `slot_out_of_range` error kinds already exist). Routing reads only name, description, centroid, `active_embedding_model`, counts and, under the hybrid strategy, `description_embedding` ([router.py](../../../archon_search/router.py) line 23). The two moved Pydantic models are wire schemas, covered by C5 and C9._

---

## Scenarios #tester-role

Behavioural only — step-level detail is produced by the tasks below. Covers happy, unhappy, edge and non-functional paths for the service, REST, MCP, CLI and the release. "Every interface" means REST, MCP and the CLI (through REST).

| id | Scenario (Given / When / Then) |
|----|--------------------------------|
| **S1** | **Given** a namespace with several collections · **When** the same query is routed through REST, the MCP `route` tool and `archon-search route --json` on one running server · **Then** all three return the same `routable_names`, `pinned_names`, `pre_context` and `decomposer_invoked` |
| **S2** | **Given** three or fewer routable collections that pass the gate · **When** a query is routed · **Then** `routable_names` is filled, `pre_context` is null and `decomposer_invoked` is false |
| **S3** | **Given** a namespace with no collection · **When** a query is routed · **Then** `routable_names` is empty, `pinned_names` is empty, `pre_context` is null and `decomposer_invoked` is false |
| **S4** | **Given** scored collections whose best similarity is below the confidence threshold · **When** a query is routed · **Then** `routable_names` is empty, `pre_context` is null and `decomposer_invoked` is false |
| **S5** | **Given** more than three routable collections that pass the gate · **When** a query is routed with `slots` N · **Then** `routable_names` holds at most N names, best first, `pre_context` is a `<search_collections>` block built from escaped descriptions and `decomposer_invoked` is true |
| **S6** | **Given** `slots` omitted, given, or very large · **When** a query is routed · **Then** the cut is `routing_shortlist_size` (8) when omitted, `slots` when given, and no upper bound is applied |
| **S7** | **Given** a blank or whitespace-only query (alone, or together with `slots` below 1) · **When** it is routed on any interface · **Then** it is rejected first with `query must not be empty` (REST `400`, MCP `validation_error`, CLI exit 1 with the message) and nothing is searched |
| **S8** | **Given** `slots` 0 or negative with a valid query · **When** it is routed on any interface · **Then** it is rejected with `slots must be >= 1` (REST `400`, MCP `validation_error`, CLI exit 1 with the server's message; the CLI checks no range itself) |
| **S9** | **Given** `pinned_collections` configured, some living in the caller's namespace · **When** a query is routed · **Then** `pinned_names` holds those in the namespace, in config order, none of them is scored or appears in `routable_names`, and a pinned name from another namespace never appears; when every collection of the namespace is pinned, `routable_names` is empty, `pre_context` is null and `pinned_names` is filled |
| **S10** | **Given** collections in two namespaces · **When** a caller of one routes · **Then** only that namespace's collections are ranked and listed, and descriptions of the other never reach `pre_context` |
| **S11** | **Given** collections without a centroid or on another embedding model · **When** a query is routed · **Then** they are unscored and placed after the scored ones, by name |
| **S12** | **Given** `routing_strategy` hybrid, a description weight and a threshold in the config · **When** a query is routed on any interface · **Then** every interface ranks the same: strategy, weight and threshold are passed to the router unchanged |
| **S13** | **Given** any successful call · **When** the response is read · **Then** it has exactly the four fields, no scores, no collection descriptions outside `pre_context` and no echo of the query |
| **S14** | **Given** a query with leading or trailing whitespace · **When** it is routed · **Then** the router receives it exactly as sent, as REST does today |
| **S15** | **Given** a query holding a sentinel string · **When** it succeeds, is rejected, times out or fails · **Then** the sentinel is in no response body, telemetry entry or log line, on any interface |
| **S16** | **Given** a routing call that exceeds 30 s · **When** it runs · **Then** REST answers `504` `routing timed out`, MCP answers `timeout` with `routing timed out`, the CLI prints the server's message followed by the run-again hint and exits 1, and one `timeout` entry is recorded |
| **S17** | **Given** a freshly restarted server whose model warm-up has not finished (or failed) · **When** `archon-search route` is run at once and then again · **Then** the first call may end with the 504 message and the CLI's run-again hint (or the CLI's own read-timeout line), and the second call succeeds |
| **S18** | **Given** the collection listing, the router build or the embedder load fails with an unexpected error · **When** a query is routed · **Then** REST answers its plain-text `500` `Internal Server Error` (a `PlainTextResponse`: the same status, content type and body as today, now with the request-id header, Q25), MCP answers `internal_error` with `route failed`, the cause is logged with its traceback and never with the query, and one `internal_error` entry is recorded |
| **S19** | **Given** telemetry enabled · **When** a call succeeds on any interface · **Then** one `route` entry is written with `collections` = pinned names then routable names and the `decomposer_invoked` flag, never the query; the MCP tool records it too |
| **S20** | **Given** telemetry enabled · **When** a blank query or `slots` below 1 is rejected · **Then** one `validation_error` entry is written with `empty_query` or `slot_out_of_range`, and no stage-timings record is emitted for that call |
| **S21** | **Given** `stage_timings_enabled` on · **When** a call succeeds, times out or fails unexpectedly, the collection listing and the router build included · **Then** one `stage_timings` log record is written with endpoint `route`, `collection` null and a `total` key that covers the listing, the router build and the embedding wait (the run the service times; a validation error is rejected before it and logs none); with it off, no record |
| **S22** | **Given** the telemetry writer raises on enqueue · **When** any call runs · **Then** the call's answer is unchanged and one warning `telemetry enqueue failed: <ExceptionType>` is logged; **Given** telemetry is off (no writer) · **Then** the answer is the same, nothing is enqueued and nothing is logged as an error (the REST test `test_route_handler_no_entries_when_writer_none` of [test_routes_route_telemetry.py](../../../tests/server/test_routes_route_telemetry.py) line 237 is re-pointed, and the MCP tool gets its twin) |
| **S23** | **Given** one call · **When** it runs · **Then** one router is built, seeded with the namespace's collections (an empty list included), and no self-HTTP metadata fetch happens |
| **S24** | **Given** the rewritten route · **When** REST is exercised and the OpenAPI document is generated · **Then** statuses, bodies and `operationId` are as before, a missing or non-string `query` still answers FastAPI's `422`, an unauthenticated call still `401`, both refusals record no telemetry entry, and both OpenAPI snapshots are byte-identical |
| **S25** | **Given** an MCP call with no authenticated identity · **When** the tool runs · **Then** it is refused before anything else and never served as the default namespace and records no telemetry entry; the namespace is read per call; REST resolves the caller the same way as explain |
| **S26** | **Given** the MCP app · **When** its tools are listed · **Then** `route` is present with `query` and optional `slots`, the count is 23 with a key store and 19 without, and the description says what `pre_context` is, when it is null and to treat it as data |
| **S27** | **Given** an MCP app built without a configuration, or an outcome that fails its own schema · **When** `route` is called · **Then** the answer is `route failed` with `internal_error`, or the fixed schema text with `schema_validation_error`, and the failure is logged, never echoed; an app built without a configuration records no telemetry entry (no service exists) |
| **S28** | **Given** a client that disconnects mid-call on REST or MCP · **When** the call is running · **Then** it is not cancelled: `route` and `/route` stay off the disconnect lists, and the pinned lists are unchanged (the tests prove the lists, not when the call ends) |
| **S29** | **Given** a running server · **When** `archon-search route "<query>"` runs · **Then** pinned names then routable names print one per line, the two groups are visibly separate, a null `pre_context` adds one line saying so and why it matters (filled: "few collections (3 or fewer), search them all"; empty: nothing matched, nothing exists (then `pinned_names` is empty too), or every collection is pinned (then `pinned_names` is filled)), the block is not printed and the exit code is 0 |
| **S30** | **Given** `--json` · **When** the command runs · **Then** stdout is the REST body in the repo's format (indent 2, sorted keys) and nothing else |
| **S31** | **Given** `--slots` given, omitted, or not an integer · **When** the command runs · **Then** `slots` is sent only when given, the server validates the range, and a non-integer is Click's usage error with exit 2 |
| **S32** | **Given** a server that answers late or never · **When** the command runs · **Then** a 504 body prints the server's message followed by the run-again hint with exit 1, and no answer within 35 s (30 s limit plus a 5 s margin) prints the CLI's own read-timeout line, with the same hint, and exit 1 |
| **S33** | **Given** a stopped server, a missing key, a non-200 answer, a 200 body that is not JSON or not a JSON object (both modes: [search.py](../../../archon_search/cli/search.py) lines 164-175, [search_with_context.py](../../../archon_search/cli/search_with_context.py) lines 167-178, [explain.py](../../../archon_search/cli/explain.py) lines 318-329), or (human mode only; `--json` bypasses just the field-type shape check, S30) a 200 body with wrong field types · **When** the command runs · **Then** one message on stderr and exit 1 |
| **S34** | **Given** a name holding control characters · **When** the human output prints it · **Then** it is cleaned as data (no terminal escape); `--json` keeps it as the server sent it |
| **S35** | **Given** `--api-url` and `--api-key` · **When** the command runs · **Then** the request goes to that URL with that Bearer key |
| **S36** | **Given** the parity registry · **When** its test runs · **Then** the Route row names `RouteService.route`, claims `POST /route`, MCP `route` and CLI `route`, both S4 waivers are gone and every live route, tool and command is claimed |
| **S37** | **Given** the field-level parity check · **When** it runs · **Then** `query` and `slots` map across the command, REST, MCP and CLI, and the four response leaves across the outcome, REST and MCP, with no waiver |
| **S38** | **Given** the guard tests · **When** they run · **Then** `routes_route.py` (whole module) and the `route` tool body import none of the forbidden service modules, MCP imports no route module, `services/` imports no framework, `cli/route.py` imports only `_helpers`, and no adapter keeps a copy of the route wire text |
| **S39** | **Given** the closed `ServiceErrorKind` set · **When** the tests run · **Then** `ROUTING_TIMED_OUT` and `ROUTE_FAILED` have a code, fixed text and telemetry outcome, and every exhaustive adapter table covers them; the tests that pin the closed kind set are rewritten with them (Backend Done-when) |
| **S40** | **Given** the shared type module · **When** the suite runs · **Then** the name `RouteResponse` means only the Pydantic model, and the type tests no longer reference the dataclass |
| **S41** | **Given** the release · **When** docs are checked · **Then** the tool count says 23 (19 base) wherever stated, no page says "REST-only: `/route`", [BREAKING.md](../../../BREAKING.md) and its index row record the new tool, and the stale-claim greps are clean |
| **S42** | **Given** the MCP app, whose one lazily built service every call reuses · **When** two calls run, one after the other and concurrently in two namespaces · **Then** each call builds its own router (two calls, two routers, none kept on `app.state`) and each answer holds only its own namespace's names; the two per-request-lifecycle tests of [test_routes_route.py](../../../tests/test_routes_route.py) (`test_build_router_called_once_per_request`, line 435, and `test_app_state_has_no_router_attribute`, line 503; cited by [210_performance_and_scalability.md](../../Architecture/210_performance_and_scalability.md) line 164, [80_capacity_and_performance.md](../../OperatorGuide/80_capacity_and_performance.md) line 16 and CON-2 in [530_technical_debt_refactoring_roadmap.md](../../Architecture/530_technical_debt_refactoring_roadmap.md) line 73) are re-pointed to the service's factory and prove it for REST |

---

## Frontend — Presentation (CLI) #frontend-role

**Scope:** the terminal surface only: the new `route` command in its own module, its registration, and its read-timeout message. The CLI is an HTTP client of [routes_route.py](../../../archon_search/server/routes_route.py): it reads dict keys of the REST body, never the server types. Models after [explain.py](../../../archon_search/cli/explain.py) (POST, a string query argument, `--json`) and [search_with_context.py](../../../archon_search/cli/search_with_context.py).
**Owns layer:** Presentation.

**Done when**

- [ ] Names print one per line, pinned then routable, and a null `pre_context` adds the one-line note in both its cases; the block is never printed — S29
- [ ] `--json` prints the REST body in the repo's format and nothing else on stdout — S30
- [ ] `--slots` is sent only when given; the CLI checks no range; a non-integer is Click's exit 2 — S8, S31
- [ ] A rejected request, a 504, a 500, a stopped server, a missing key and an unexpected body (a non-JSON or non-object 200 in both modes; wrong field types in human mode only, `--json` bypasses just that check) each end with one stderr message and exit 1 — S7, S8, S16, S18, S33
- [ ] A 504 `routing timed out` prints the server's message followed by the run-again hint, and no answer within 35 s ends with the CLI's own read-timeout line with the same hint, formatted from the constant — S16, S32
- [ ] Server strings are cleaned of control characters in human mode; `--api-url` and `--api-key` are honoured — S34, S35
- [ ] The module imports only `_helpers`, `constants`, click, httpx and the standard library, and is registered in [main.py](../../../archon_search/cli/main.py) — S38

---

## Backend — Entities · Use Cases · Adapters · Frameworks (Python) #backend-role

**Scope:** everything non-CLI. Writes both unit and integration tests for its tasks. Characterization tests of the REST behaviour that stays come first (they pin the old handler through its HTTP surface before the extraction); the six old test files that patch `routes_route._build_router` are re-pointed at the service module's router factory, not re-pinned (Q20).
**Owns layers:** Entities, Use Cases, Interface Adapters, Frameworks & Drivers.

**Done when**

- [ ] `RouteService.route` runs the flow once, in order, with REST's texts, and raises only `ServiceError` — S2–S8, S13, S14
- [ ] Pinned names come from the config, are filtered to the namespace, are never scored — S9, S10, S11
- [ ] The service passes strategy, weight, threshold and the shortlist size to one seeded router per call; the namespace listing and the embedder come from the pipeline; two calls build two routers, also on the shared MCP service — S12, S23, S42
- [ ] Timeout and unexpected failure map to the two new kinds; REST renders its frozen `504` and plain-text `500`; MCP renders `routing timed out` / `route failed` — S16, S18, S39
- [ ] An integration test on a `create_app` stack with `cors_origins` set asserts the failing `/route`: status `500`, `text/plain`, body `Internal Server Error`, plus the configured request-id header and, for a request with an `Origin`, the CORS headers (they exist only on that stack) — S18
- [ ] The service records telemetry for success, validation error, timeout and internal error, and logs stage timings with a null label on success, timeout and internal error (not validation); a writer failure never breaks the call, and a call refused before the service runs or made with telemetry off records nothing — S15, S16, S18, S19, S20, S21, S22, S24, S25, S27
- [ ] `run_with_stage_timings` logs the partial timings of a failed run for a null label too: the `isinstance(collection, str)` check at [service_steps.py](../../../archon_search/services/service_steps.py) line 306 also admits `None` (log unless the label is callable), so the timeout and internal-error records of S21 are written — S21
- [ ] `POST /route` is an adapter: OpenAPI snapshots, statuses and bodies unchanged; `RouteRequest`, `RouteResponse` and `render_route_outcome` live in [schemas.py](../../../archon_search/server/schemas.py); `_build_router` leaves the route module — S24, S40
- [ ] The MCP `route` tool is registered beside `explain`, built lazily, identity-first, with the four fixed codes and the described `pre_context` semantics; the count is 23 / 19; the tool stays out of `SEARCH_TOOL_NAMES` and the REST path out of the middleware list — S25, S26, S27, S28
- [ ] `ROUTING_TIMEOUT_SECONDS`, the CLI timeout and its margin are named constants with a pin test; the TODO pointer is rewritten — S32
- [ ] The duplicate `RouteResponse` dataclass is gone and its test references with it — S40
- [ ] Registry row, `ROUTE_*` field parity, adapter-thinness extension (`routes_route.py` whole module, `route` tool), `routes_route.py` in `_ADAPTER_SOURCES` with the route wire texts (`routing timed out`, `route failed`, `query must not be empty`, `slots must be >= 1`) added to `_DUPLICATED_STRING_CONSTANTS` and, as for explain's `_EXPLAIN_FAILED_WIRE_USE`, a regex for a bare `"route failed"` that is not a `logger.exception(` message ([test_service_error.py](../../../tests/services/test_service_error.py) lines 244-283), and the two new rows in each of the three exhaustive tables pass — S36, S37, S38, S39
- [ ] Adding `route` to `_MCP_SCANNED_TOOLS` ([test_adapter_thinness.py](../../../tests/test_adapter_thinness.py) line 47) makes `scan_adapters` raise `LookupError` (line 173) for every synthetic MCP tree without a `route` function, so the fixture trees that stub `search`, `search_with_context` and `explain` (the base tree at line 248, the `explain(q)` tree at line 302, the helper tree at line 351) gain an `async def route`, and S38 gets route twins of the explain tests: forbidden import in the tool body (line 288), helper violation (line 351) and the missing-tool `LookupError` (line 412) — S38
- [ ] The tests that pin the closed kind set gain the two kinds: the `{row[0] for row in _ERROR_TABLE} == set(ServiceErrorKind)` checks of [test_routes_explain_service_adapter.py](../../../tests/server/test_routes_explain_service_adapter.py) (line 136) and [test_routes_search_service_adapter.py](../../../tests/server/test_routes_search_service_adapter.py) (line 168), and in [test_service_error.py](../../../tests/services/test_service_error.py) the exact kind-value set (`test_kind_set_is_the_closed_plan_set`, line 50) and the exact set of kinds that record telemetry (`test_every_kind_has_a_code_and_a_telemetry_decision`, lines 103-116; both new kinds record) — S39
- [ ] Every count of tools in code docstrings and tests says 23 / 19 — S26, S41
- [ ] The BE-22 four-interface integration test ([test_be22_four_interface_parity.py](../../../tests/integration/test_be22_four_interface_parity.py)) gains route: on one real app with stubbed models, REST, the MCP `route` tool and the CLI `--json` return one shape from one code path (not the ranking: stubbed vectors are zero) — S1
- [ ] Characterization first, then re-pointing: the REST behaviour that stays is pinned over HTTP before the extraction; the six old test files move to the service seam, and their apps are re-pointed per file: the bare-`FastAPI` fakes ([test_routes_route_telemetry.py](../../../tests/server/test_routes_route_telemetry.py) lines 37 and 421, the route fake of [test_stage_timings_handlers.py](../../../tests/server/test_stage_timings_handlers.py) line 109) supply `pipeline` (namespace-filtered `get_all_collections_meta`, `global_embedder`) and `config` instead of `search_store` and `embedder`; the `create_app` tests ([test_routes_route.py](../../../tests/test_routes_route.py) lines 42 and 342, [test_routes_e2e.py](../../../tests/test_routes_e2e.py) lines 79, 681, 763 and 896) set only `app.state.search_store = mock_store` while the real `pipeline.store` stays real, so each site that reaches `/route` also sets `app.state.pipeline.store = mock_store`, as [test_routes_e2e.py](../../../tests/test_routes_e2e.py) lines 766-767 already does; [test_telemetry_e2e.py](../../../tests/server/test_telemetry_e2e.py) and [test_http_multi_collection.py](../../../tests/integration/test_http_multi_collection.py) are checked per file; the two direct `_build_router` tests ([test_routes_route.py](../../../tests/test_routes_route.py) lines ~465-497) are rewritten against the service's router factory; in [test_routes_route_telemetry.py](../../../tests/server/test_routes_route_telemetry.py) the `_redact_validation` test (line ~275) is deleted (the failed rule picks the `error_kind`, Q7) and the `HTTPException(503)` pass-through test (lines ~380-394, no telemetry) is deleted, because an unexpected failure is now `ROUTE_FAILED`: a plain-text `500` and an `internal_error` entry — S12, S18, S20, S24

---

## Tester #tester-role

**Scope:** the tester owns **e2e and manual** tests plus the project close-out. **Unit and integration** tests belong to the implementing dev, in each implementation task's `Tests` block. Harness facts: the smoke lane ([tests/smoke](../../../tests/smoke/conftest.py)) spawns a real `archon-search serve` subprocess with real models and is local and pre-release only (not in PR CI, needs the model cache, one suite at a time, `-n 8` fixed); every module carries the `smoke_e2e` xdist group. [test_four_interface_parity.py](../../../tests/smoke/test_four_interface_parity.py) is the template for REST (`httpx`), MCP (`fastmcp.Client` over `/mcp/`) and CLI (`--json` subprocess); [test_explain.py](../../../tests/smoke/test_explain.py) is the S3 template (module-scoped second-collection fixture through `_seed_corpus`, structure assertions, `_run_cli` from [test_cli_explain.py](../../../tests/smoke/test_cli_explain.py)). No smoke test calls `/route` today. The smoke namespace holds collections that sibling modules leave behind, so e2e assertions compare the three interfaces with each other, check structure and `routable_names` containing the seeded collection, never a fixed winner or order. The smoke server's config has no `pinned_collections`, so e2e asserts `pinned_names == []` on all three; the pinned path is proven at the integration level (Q24). The smoke models are warm (the fixture polls ready), so a real cold start cannot be reproduced there (S17 is manual).

**Allocation** — each scenario at the cheapest level that proves it *(unit + integration are dev-written; e2e + manual are the tester's tasks)*

| Scenario | Cheapest level |
|----------|----------------|
| S2, S3, S4, S5, S6, S11, S13, S14 | unit |
| S12, S15, S19, S20, S21, S22, S27 | unit |
| S18 | unit + integration (a `create_app` stack with `cors_origins` set: a failing `/route` carries the configured request-id header and the CORS headers, which exist only on that stack; Q25) |
| S30, S31, S33, S34, S35 | unit |
| S36, S37, S39, S40 | unit (the registry, field-parity, kind-table and type tests are the proof) |
| S9, S10, S23, S25, S42 | integration (real store or a real app; pinned and namespace behaviour and per-call router isolation proven here, not in smoke) |
| S24, S26, S28, S38 | integration (the default-suite OpenAPI snapshot test, `tools/list`, the disconnect-pin test, the guard tests) |
| S16 | integration (patch the service module's `wait_for` with a raising stub, as `test_E3_5b_timeout_returns_504` does for `routes_route.asyncio.wait_for`, [test_routes_e2e.py](../../../tests/test_routes_e2e.py) lines 227-241, or lower the limit constant with a slow fake router) + unit for the MCP code and the CLI 504 message |
| S1 | integration (the BE-22 four-interface pattern on one real app with stubbed models: proves one shared path and shape, not ranking, because stubbed vectors are zero) + **e2e** (real server) |
| S7, S8 | unit + **e2e** (blank query and `slots=0` rejected on REST, MCP and CLI against the real server) |
| S29 | unit + **e2e** (CLI human mode once as a subprocess: exit 0, names one per line, no ANSI escape, the null-`pre_context` note) |
| S32 | unit (`httpx.ReadTimeout` patch, as [test_explain_fe4.py](../../../tests/cli/test_explain_fe4.py)) + constants pin + **e2e** (a fake never-answering `/route` server on `serving_in_thread`: the 35 s read-timeout line and exit 1; ungated, about 35 s of wall time, Q4) |
| S17 | manual |
| S41 | manual |

**E2E tasks (tester, `tests/smoke/test_route.py`, planned)**

- One module with a module-scoped second collection; one query through REST, `fastmcp.Client` and the CLI `--json`, compared on the four fields (S1); blank query and `slots=0` on all three (S7, S8); CLI human mode once (S29); the slow-server CLI test (S32). Client timeouts derive from the CLI constant, not literals.
- After the module lands, re-measure the child-suite floor `_EXPECTED_MIN_PASSED` and its comment in [test_rest.py](../../../tests/smoke/test_rest.py) (71 today, measured 79 after S3), as S3's close-out did, so the comment stays accurate.

**Manual tests** (the repo's convention is `#manual_test` bullets in the tasks file; no separate manual-test document exists)

- **S17:** restart the server, run `archon-search route "<query>"` at once, expect the 504 message with the run-again hint (or the CLI's own read-timeout line) if the model warm-up has not finished, run it again, expect success.
- **Agent flow:** a real MCP agent calls `route`, then `search` once per returned name, and treats `pre_context` as data.
- **Terminal readability:** the human output reads well in a real terminal; `--json | jq` works.
- **S41:** [BREAKING.md](../../../BREAKING.md) and the index row read correctly; case-insensitive stale-claim greps for "REST-only" with `/route` and for "22 tools", "22 total", "18 tools always register", "13 search, ingest, collection, and document" (now 14) and "13 schema-validated" (now 14, [06_error_handling.md](../../DeveloperGuide/06_error_handling.md) line 109) and "18 `ServiceErrorKind`" / "eighteen" (now 20; [140_error_handling_strategy.md](../../Architecture/140_error_handling_strategy.md) line 84, [110_component_catalog_and_layer_breakdown.md](../../Architecture/110_component_catalog_and_layer_breakdown.md) line 170 and [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) line 491; the S3 count in [ADR 20](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) is history and stays) are clean, excluding [BREAKING.md](../../../BREAKING.md), the ADRs, Backlog, Completed and the historical migration rows.

**Done when**

- [ ] The cross-interface smoke run sends one query through REST, MCP and the CLI `--json` against a real server and the four fields agree; a blank query and `slots=0` are rejected on all three — S1, S7, S8
- [ ] The CLI runs once in human mode against the real server: exit 0, names one per line, no ANSI escape, the null-`pre_context` note — S29
- [ ] The slow-server CLI test shows the 35 s read-timeout line and exit 1, with client timeouts derived from the CLI constant — S32
- [ ] The smoke floor `_EXPECTED_MIN_PASSED` and its comment in [test_rest.py](../../../tests/smoke/test_rest.py) are re-measured after the module lands — no scenario (Q23)
- [ ] Manual checks pass: the cold-start run (S17), the agent flow, terminal readability, and [BREAKING.md](../../../BREAKING.md), its index row and the docs against the stale-claim greps — S17, S41
- [ ] Close-out: the Documentation update list is worked through, the draft `.tsp` files and the emitted `.openapi.yaml` move to `tsp_contract/`, [learnings.md](../../../learnings.md) is updated as the root [CLAUDE.md](../../../CLAUDE.md) requires, and the default suite, `uvx ruff@0.17.3 check .` and the 85% coverage gate pass — no scenario (close-out)

---

## Documentation update

Docs the feature touches — the tasks file's close-out task works through this list. List only real files. Each file carries a reason: *new feature* / *contradiction with code* / *no change needed*. One rule for every entry: *contradiction with code* = the doc conflicts with the code today; *new feature* = the doc is accurate today and must be created or changed for this feature, which includes a statement that becomes false at cutover; precedence contradiction > new feature > no change needed. Line numbers are from the investigation and are re-checked at close-out. Every edited page's `Last reviewed` / `Next review` dates move, the rule of [990_documentation_index_and_contribution_guide.md](../../Architecture/990_documentation_index_and_contribution_guide.md) line 205.

- [ ] [04_route-brief.md](./04_route-brief.md) — *contradiction with code* — still stale in the brief: "error translation, collection lookup" as reused shared pieces (line 32; the namespace listing comes through the pipeline, Q10), "exit code 1 for every failure" (line 54; Click usage errors exit 2, Q17) and the tool-count statements that give 23 without 19 or list only the 22 → 23 change (lines 34 and 64; Q16)
- [ ] [04_route-team-plan.md](./04_route-team-plan.md) — *new feature* (this file)
- [ ] [roadmap.md](./roadmap.md) — *new feature* — tick roadmap S4 (line 57) and add its Plan (and Tasks) links in the landing commit
- [ ] [CLAUDE.md](../../../CLAUDE.md) — *new feature* — line 30 (the `services/` list) gains `RouteService`, its command and outcome and `build_route_service`; the `tsp_contract/` rule (line 88) is applied at close-out
- [ ] [AGENTS.md](../../../AGENTS.md) — *new feature* — line 65 (the `services/` list), line 80 (route modules and the disconnect list: `route` is not on it, state it), line 82 (the 22-tool list and count become 23 with `route`), line 86 (the CLI subcommand list gains `route`; the helpers are shared by four commands, not three)
- [ ] [20_application_service_layer_with_enforced_boundaries_and_interface_parity.md](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) — *new feature* — a new dated Amendment for S4 (route service, the two kinds, validation telemetry recorded by the service, the schema move, the null stage-timing label, the routing-limit constant, route kept off the disconnect lists, the no-embedder-cache rule)
- [ ] [110_component_catalog_and_layer_breakdown.md](../../Architecture/110_component_catalog_and_layer_breakdown.md) — *new feature* — line 28 (the Services row), the `services/` table (lines 131-142: two new files, the container and error rows; `service_steps.py` is line 141 and `authz.py` line 142), line 167 (the route row and its two-objects-share-a-name sentence), line 151 ("the 13 search, ingest, collection, and document tools" → 14; the per-tool schema-failure texts gain `route response failed schema validation`), line 152 (the schema row names only `ExplainResponse`: route validates through `RouteResponse` in `schemas.py`), line 170 (the `routes_explain.py` row says "the 18 `ServiceErrorKind`s": 20), line 182 (the `schemas.py` row gains the route models) and line 274 (the `types.py` row lists the deleted `RouteResponse`)
- [ ] [120_services_and_integration_architecture.md](../../Architecture/120_services_and_integration_architecture.md) — *new feature* — line 33 (the Route row gains the service), lines 55-61 (failure-mapping text names two services), line 75 (22 total, and the tool table gains `route`)
- [ ] [140_error_handling_strategy.md](../../Architecture/140_error_handling_strategy.md) — *contradiction with code* — line 175 ("the mapping from internal exception to `ErrorKind` is the responsibility of the route handler" is already false for explain, whose kinds are declared once in `ServiceError.telemetry`, and becomes false for route at cutover; the precedence rule applies); also *new feature*: line 83 ("`/route` ... its failure path falls through to the generic 500 re-raise" is false at cutover: the service maps it to `ROUTE_FAILED` and the adapter returns the plain-text `500`), rows at lines 69, 70, 72, 92 and 103 name the route handler as the source of the checks; they become service rows with REST's table, and the MCP `route` codes are added; line 16 (`wait_for` in `routes_route.py`), line 84 ("the 18 `ServiceErrorKind`s" becomes 20) and the generic-500 row at line 103 (the re-raise becomes an adapter-returned plain-text `500`)
- [ ] [210_performance_and_scalability.md](../../Architecture/210_performance_and_scalability.md) — *new feature* — line 130 (route no longer wraps the stage recorder in the handler; the service does) and line 164 (`routes_route._build_router` moves to the service module)
- [ ] [520_api_design_and_contracts.md](../../Architecture/520_api_design_and_contracts.md) — *new feature* — line 14 (services implemented once), line 43 (22 total and the list), lines 44-46 (the REST-only list loses `/route`; `route` joins the mirrored pairs), line 62 (the `schemas.py` row gains the route models), line 68 (the models are no longer inline in the route module), lines 70 and 74 (the sentences on inline schemas name the route router), line 98 (the inline precedent names `routes_route.py`) and line 100 ("REST-only (e.g. `/route`, `/jobs/*`)")
- [ ] [530_technical_debt_refactoring_roadmap.md](../../Architecture/530_technical_debt_refactoring_roadmap.md) — *new feature* — line 28 (API-3 lists `route` among the REST-only items), line 29 (API-4: "the 13 ... tools" → 14), line 73 (CON-2 names `routes_route._build_router`) and line 168 (the TODO sweep of the `constants.py` TODO)
- [ ] [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) — *contradiction with code* — line 249 lists only `400` and `504` for `/route` (the plain-text `500` is omitted, as in 60_searching: the precedence rule applies); also *new feature*: lines 243-247 (the `routes_route.py` section and the row's schema home), line 541 and the tool table (22 tools total, 18 always, and a `route` row; guarded by [test_mcp_tool_count_docs.py](../../../tests/test_mcp_tool_count_docs.py)), the CLI table (lines 590-606, a `route` row) and line 491 ("one of the 18 `ServiceErrorKind`s": 20)
- [ ] [990_documentation_index_and_contribution_guide.md](../../Architecture/990_documentation_index_and_contribution_guide.md) — *new feature* — line 53 (the searching page row), line 166 (the interface-parity row lists S0–S3 artefacts; S4's are added), and the review dates of every page above
- [ ] [200_testing_strategy.md](../../Architecture/200_testing_strategy.md) — *new feature* — the smoke section gains the route test and its second-collection fixture (line 155 lists the smoke modules); lines 58-60 (the `tests/services/`, parity and thinness lists gain route)
- [ ] [60_searching.md](../../UserManual/60_searching.md) — *contradiction with code* — the REST section (lines 68-98) lacks the `500` and cites `routes_route.py:RouteRequest` (line 72), which moves; also gains the MCP and CLI route sections (the brief) and the intro lines 11-13
- [ ] [00_index.md](../../UserManual/00_index.md) — *new feature* — line 34 (the searching row names the CLI commands `search` and `search-with-context`; `route` joins)
- [ ] [120_telemetry.md](../../UserManual/120_telemetry.md) — *new feature* — line 38 ("`route` — instrumented in the **REST** endpoint") is false after cutover: the service records it on every interface; lines 57, 60, 63 and 155 stay true
- [ ] [160_troubleshooting.md](../../UserManual/160_troubleshooting.md) — *new feature* — lines 76-78 ("504 from `/route`") gain the MCP `timeout` code and the CLI's run-again hint (printed after the server's 504 message, and after its own read-timeout line)
- [ ] [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md) — *new feature* — line 15 (22 tools → 23, 18 → 19), line 16 ("The 13 search, ingest, collection, and document tools" → 14; the per-tool schema-failure texts gain `route response failed schema validation`), line 107 (22 entries → 23; guarded by [test_mcp_tool_count_docs.py](../../../tests/test_mcp_tool_count_docs.py)), the tool table from line 23 (a `route` row), the "Difference vs REST" bullets (lines 40-49) and line 113 (telemetry side effects name three tools)
- [ ] [06_error_handling.md](../../DeveloperGuide/06_error_handling.md) — *new feature* — lines 28 and 51 (the `400` and `504` rows for `POST /route` gain the MCP and CLI view) and the MCP code table (lines 107-130: `validation_error`, `timeout`, `internal_error` rows gain `route`; the `schema_validation_error` row at line 109 says "the 13 schema-validated tools" (14) and lists the fixed text per tool, so it gains `route response failed schema validation` on `route`; the sentence at line 132 says "the 13 search, ingest, collection, and document tools": 14)
- [ ] [03_rest_client_python.md](../../DeveloperGuide/03_rest_client_python.md) — *new feature* — line 214 ("exact `detail` strings from `routes_route.py`"): the strings now live in the service
- [ ] [03_authorization_and_acl.md](../../SecurityGuide/03_authorization_and_acl.md) — *new feature* — line 120 ("`POST /route` filters routing candidates to the caller's namespace (`routes_route.py`)") now describes the service and the MCP tool too
- [ ] [README.md](../../../README.md) — *new feature* — line 214 (22 total, 18 always) and the tool list (lines 216-232; [test_readme_contract.py](../../../tests/test_readme_contract.py) requires every tool name backticked)
- [ ] [BREAKING.md](../../../BREAKING.md) — *new feature* — one `[next release]` entry: the new MCP `route` tool, the count change (22→23, 18→19) and the four codes
- [ ] [03_breaking_changes_index.md](../../MigrationGuide/03_breaking_changes_index.md) — *new feature* — a new NR row for the BREAKING entry, in the same change
- [ ] [CLAUDE.md](../../../tests/CLAUDE.md) (the tests guide) — *new feature* — line 38 (the smoke module list gains `test_route.py`), the `tests/services/` list (line 68), field-level parity "three commands" (line 69) and the thinness scan list (line 71) gain route
- [ ] [tsp_contract](../../../tsp_contract) — *new feature* — the draft `.tsp` files of this slice (this folder and `api-contracts/`) move to `tsp_contract/` with the emitted `.openapi.yaml` beside them, as the root [CLAUDE.md](../../../CLAUDE.md) prescribes
- [ ] [learnings.md](../../../learnings.md) — *new feature* — read before the work and updated at close-out as the root [CLAUDE.md](../../../CLAUDE.md) (Memory and learning) requires, within its caps
- [ ] [40_running_the_server.md](../../UserManual/40_running_the_server.md) — *no change needed* — line 68 (the route table row) stays true
- [ ] [04_telemetry_privacy.md](../../SecurityGuide/04_telemetry_privacy.md) — *no change needed* — the route fields (lines 42, 55-60) stay true
- [ ] [80_capacity_and_performance.md](../../OperatorGuide/80_capacity_and_performance.md) — *new feature* — line ~184 ("any fallback to pinned collections happens upstream in `routes_route.py`, not in the router" goes stale: it happens in `RouteService`); the fresh-router-per-request statements (lines 16 and 95) stay true; verify
- [ ] [01_overview.md](../../DeveloperGuide/01_overview.md) — *new feature* — line 26 (the "13 schema-validated" MCP tools count becomes 14; the entry names only `ExplainResponse`: route validates through `RouteResponse` in `schemas.py`); lines 29 and 34 name `/route` as a surface and stay true
- [ ] [07_versioning_and_breaking_changes.md](../../DeveloperGuide/07_versioning_and_breaking_changes.md) — *new feature* — line 15 (13 → 14 Pydantic-gated MCP tools; the entry names only `ExplainResponse`: route validates through `RouteResponse` in `schemas.py`)
- [ ] [160_operational_readiness_monitoring_and_reliability.md](../../Architecture/160_operational_readiness_monitoring_and_reliability.md) — *new feature* — line 70 (the `correlation_id` read sites name the `/route` handler; the service emits it now)
- [ ] [quick_start.md](../../quick_start.md) — *new feature* — line 37 (the CLI subcommand list gains `route`)

**Consulted (read-only)**

- [00_service_layer_foundation_brief.md](./00_service_layer_foundation_brief.md), [01_search_brief.md](./01_search_brief.md), [01_search-team-plan.md](./01_search-team-plan.md), [02_search_with_context-team-plan.md](./02_search_with_context-team-plan.md), [03_explain-brief.md](./03_explain-brief.md), [03_explain-team-plan.md](./03_explain-team-plan.md) — S0–S3 precedent for the pattern, the contract layout and the documentation list
- [04_multi_collection_router_with_centroid_preranking.md](../../ADRs/04_multi_collection_router_with_centroid_preranking.md), [07_description_embedding_hybrid_routing.md](../../ADRs/07_description_embedding_hybrid_routing.md), [05_opt_in_local_telemetry_no_raw_query.md](../../ADRs/05_opt_in_local_telemetry_no_raw_query.md), [08_per_collection_embedder_lru_cache.md](../../ADRs/08_per_collection_embedder_lru_cache.md), [11_embedder_cache_bounded_waiter_timeout.md](../../ADRs/11_embedder_cache_bounded_waiter_timeout.md), [09_mcp_http_mount_and_namespace_propagation.md](../../ADRs/09_mcp_http_mount_and_namespace_propagation.md), [17_mcp_namespace_via_public_get_http_request.md](../../ADRs/17_mcp_namespace_via_public_get_http_request.md) — constraints; none needs a change
- [80_explain_and_debugging.md](../../UserManual/80_explain_and_debugging.md) — explain's routing, ranks with no gate (matches the brief)
- [150_security_and_privacy_architecture.md](../../Architecture/150_security_and_privacy_architecture.md), [04_rest_client_typescript.md](../../DeveloperGuide/04_rest_client_typescript.md), [CHANGELOG.md](../../../CHANGELOG.md) — mention route or tools in passing or record history (no `[next release]` section exists in the changelog); no statement to change

---

## Open questions

No question needs the owner: each is a lookup in the cited code or docs, an answer fixed by the brief's Key Decisions (REST behaviour wins), a sibling precedent or an existing test pin, a process choice, or a design call the plan makes from that code; none was put to the owner, and the plan decisions can be overturned before the tasks are cut. The status is `planned`. Q1–Q6 are the brief's Open Questions, copied verbatim (the brief marks its own section as resolved by them); Q7 onward are unknowns the investigation found. **Open: None.** Lookups and derived answers are one line each; the plan decisions that change what a caller or operator sees keep their reasoning in full (Q2, Q4, Q8, Q9, Q17, Q25).

**Kinds of question** (so "Open: None" stays honest): *lookup* (a fact read from the cited lines, no choice): Q1, Q10, Q12, Q16, Q22; *derived* (the brief's Key Decisions, REST as the reference, a precedent or a pin fixes the answer, the plan only spells it out): Q3, Q5, Q6, Q9, Q11, Q13, Q14, Q15, Q20; *process choice*: Q18, Q19, Q21, Q23, Q24; *plan decision* (a design call grounded in the cited code): Q2, Q4, Q7, Q8, Q17, Q25. A caller or operator can see the outcome of Q1 (a cold-start call answers `504` / `timeout` and the CLI adds the run-again hint), Q2 (MCP error codes), Q4 (the CLI waits up to 35 s), Q8 (the texts MCP shows), Q9 (a failed listing is `internal_error` on MCP, no retry signal), Q16 (23 tools, 19 without a key store, in `tools/list` and in the one BREAKING entry), Q17 (a non-integer `--slots` exits 2, not 1; the human output checks the body's shape; a 504 ends with the run-again hint) and Q25 (the plain-text `500` gains headers); the rest change nothing a caller or operator sees.

*Resolved in this revision:*

- **Q1** — *Embedder source: REST uses `app.state.embedder`; MCP and a service reach `embedder_cache` and `pipeline.global_embedder`. Verify they are the same object, or pick one, so the same query ranks the same on every interface. Decide the cold-start error mapping (`embedder_not_ready`, load failure) against explain's.* → Lookup: the same object. `app.state.embedder` ([app.py](../../../archon_search/server/app.py) line 1352) goes to the pipeline (line 1420) and is read as `pipeline.global_embedder` ([pipeline.py](../../../archon_search/pipeline.py) line 612), which the MCP app receives (app.py line 1036) and `ExplainService` uses ([explain_service.py](../../../archon_search/services/explain_service.py) lines 254, 327). Route never calls the embedder cache, so `embedder_not_ready` cannot occur (raised only at [embedder_cache.py](../../../archon_search/embedder_cache.py) line 124); a slow cold load hits the 30 s limit (`ROUTING_TIMED_OUT`, then the CLI run-again hint), a load failure is `ROUTE_FAILED`; explain's 503 is not adopted (REST wins) → C3, S16, S17, S18.
- **Q2** — *MCP error codes for blank query, `slots < 1`, timeout and internal error, and how `400` survives next to the service's `VALIDATION` kind (`422` on REST for search).* → *plan*, from the service error table and S3's explain precedent ([service_error.py](../../../archon_search/services/service_error.py) `_CODES`; [mcp.py](../../../archon_search/server/mcp.py) `explain` tool): blank query and `slots < 1` → `validation_error` with REST's texts `query must not be empty` and `slots must be >= 1`; timeout → `timeout` with `routing timed out`; internal error → `internal_error` with `route failed` (also the no-configuration answer, as explain does with `explain failed`); a response failing its schema → `schema_validation_error` (kept for `route` as the framework-uniform guard: every MCP tool with a Pydantic response has it, so route follows the precedent rather than carving out an exception). `400` survives because each REST route has its own error table ([routes_explain.py](../../../archon_search/server/routes_explain.py) `_error_response`): route's table maps `VALIDATION` to 400, search's and explain's keep 422 → C2, C6, S7, S8, S16, S18, S27.
- **Q3** — *Disconnect cancellation: `/route` is not on `CancelOnDisconnectMiddleware` and `route` would not be in `SEARCH_TOOL_NAMES`; keep it that way or add both (the call is one embedding, not a pipeline).* → Derived from the existing pins: keep it out. One embedding bounded by 30 s, no ADR requires cancellation, the middleware lists exact paths ([app.py](../../../archon_search/server/app.py) line 1303) and `SEARCH_TOOL_NAMES` is pinned to exactly three tools ([test_mcp_cancel_on_disconnect.py](../../../tests/server/test_mcp_cancel_on_disconnect.py) lines 391-392) → S28.
- **Q4** — *CLI timeout constant and the 30-second limit: the `constants.py:19` TODO ties the limit to `/route`; decide whether the service takes the limit from a shared constant.* → *plan*: the TODO is real ([constants.py](../../../archon_search/constants.py) lines 18-20: "see /route for parity" above `SEARCH_TIMEOUT_SECONDS`), and the handler's `30.0` is a literal ([routes_route.py](../../../archon_search/server/routes_route.py) line 140). A new `ROUTING_TIMEOUT_SECONDS` = 30.0, not a reuse of the search budget (different meaning; raising one must not raise the other), read by the service from its own module alias; `CLI_ROUTE_REQUEST_TIMEOUT_SECONDS` = limit + a named 5 s margin = 35 s, margin as `CLI_SEARCH_REQUEST_TIMEOUT_MARGIN_SECONDS`; the TODO pointer is rewritten to name the new constant; pin test like [test_constants_cli_explain_timeout.py](../../../tests/test_constants_cli_explain_timeout.py). The 35 s e2e test for a never-answering server is not gated by an env var (S3 gated its 155 s one; 35 s is bearable in the local smoke lane) → C8, S32.
- **Q5** — *Schema home for `RouteRequest` and `RouteResponse` and the fate of the `types.py` duplicate.* → Derived from the S3 precedent: [schemas.py](../../../archon_search/server/schemas.py) (beside `ExplainRequest` line 1314, `ExplainResponse` line 1350, `render_explain_outcome` line 1392; `mcp.py` already imports from it), moved verbatim so the snapshots stay byte-identical; the dataclass `RouteResponse` ([types.py](../../../archon_search/types.py) line 184) is deleted, its only user being [test_types.py](../../../tests/test_types.py); the neighbouring dataclass `Query` has no production user (test_types.py imports it, lines 19, 63, 69, 248) and is unrelated dead code, not touched → C9, S40.
- **Q6** — *Telemetry stage timings on the validation-error path (not emitted today).* → Derived from REST as the reference: stays absent. Both `400` checks raise before `_emit_timings` is called ([routes_route.py](../../../archon_search/server/routes_route.py) lines 109-113, 181-195); in the service the validation runs before the timed run, so no record is emitted, while the validation telemetry is recorded (Q7) → C3, S20, S21.
- **Q7** — *How is a validation error recorded, when `TelemetryOutcome` carries only `timeout` and `internal_error` and no kind maps `VALIDATION` to telemetry?* → Derived from the S3 pattern: the service records it itself (`status` `validation_error`, `error_kind` `empty_query` or `slot_out_of_range`, chosen by which rule failed, never by the text); `ServiceError.telemetry` for `VALIDATION` stays empty, so search and explain keep recording nothing ([test_service_error.py](../../../tests/services/test_service_error.py) pins that); `_redact_validation` leaves the route module → C2, C4, S20.
- **Q8** — *Reuse `TIMEOUT` and `INTERNAL`, or add kinds?* → *plan*: add `ROUTING_TIMED_OUT` and `ROUTE_FAILED`. The fixed texts of the existing kinds are `search timed out` and `search failed` ([service_error.py](../../../archon_search/services/service_error.py) lines 61 and 31), which MCP would show for a route call and which a fixed-detail kind refuses to override; explain's REST-local override works for REST only. The wire text lives once in `service_error.py`, and [routes_route.py](../../../archon_search/server/routes_route.py) joins `_ADAPTER_SOURCES` in [test_service_error.py](../../../tests/services/test_service_error.py) with the four route wire texts added to `_DUPLICATED_STRING_CONSTANTS` and a regex for a bare `"route failed"` (Backend Done-when), so no adapter keeps a copy. The cost is two unreachable rows (one per kind) in each of the three exhaustive tables ([routes_explain.py](../../../archon_search/server/routes_explain.py) lines 48-91 and the search routes), the S3 precedent of six new kinds. The tests that pin the closed set are rewritten with them: the two `set(ServiceErrorKind)` table checks, `test_kind_set_is_the_closed_plan_set` and the exact set of kinds that record telemetry (Backend Done-when) → C2, S39.
- **Q9** — *A failed collection listing: REST's unhandled `500` or explain's `metadata_store_error` 503?* → REST wins (the brief's Key Decisions and roadmap S4, [roadmap.md](./roadmap.md) line 57; D10 is S3-scoped): the listing is unguarded in the handler ([routes_route.py](../../../archon_search/server/routes_route.py) line 120) and falls into the generic branch, a plain-text `500` recorded `internal_error`/`other`. The service maps it to `ROUTE_FAILED`, not `METADATA_STORE_ERROR` (the service catches `TimeoutError` first for `ROUTING_TIMED_OUT`, then its own catch-all for `ROUTE_FAILED`; `map_failures` is not used, see Contradictions). Accepted consequence: MCP agents get `internal_error` / `route failed` for this failure, with no retry signal, where MCP `search` and `explain` give the retryable `metadata_store_error`; the brief decided it ("REST behaviour wins on every difference", Key Decisions); how REST renders that `500` is Q25 → C2, S18, Known limitations.
- **Q10** — *Where does the service get the namespace's collections: the pipeline or the store (the container passes the pipeline; MCP has no `app.state`)?* → Lookup: the pipeline. `SearchPipeline.get_all_collections_meta(namespace)` is the store's listing filtered by namespace ([pipeline.py](../../../archon_search/pipeline.py) line 4001), REST's own read, over `app.state.search_store` ([app.py](../../../archon_search/server/app.py) lines 1418-1419); `lookup_collection` looks up one collection and is not used → C3.
- **Q11** — *REST identity: `request.state.namespace` today, `caller_identity` (401) in explain and search.* → Derived from the S3 precedent: `caller_identity`, as explain ([routes_explain.py](../../../archon_search/server/routes_explain.py) line 125; [authz.py](../../../archon_search/server/authz.py) lines 21-45). `APIKeyMiddleware` stamps the namespace on every authenticated request, so production behaviour is identical; only an app mounted without it answers `401` instead of an attribute error → S24, S25.
- **Q12** — *`MultiCollectionRouter(initial_metadata=[])` for an empty namespace: does an empty seeded list stop the self-HTTP fetch?* → Lookup: yes. The cache is checked with `is not None` ([router.py](../../../archon_search/router.py) lines 73-75 and 103-104), so `[]` is a seeded cache and an empty namespace answers empty, null, false without a fetch; the service always seeds → S3, S23.
- **Q13** — *The missing-`app.state.embedder` fallback in `_build_router` (a throwaway `ModelEmbedder` per call).* → Derived from Q1 (the service takes `pipeline.global_embedder`): dropped. The fallback ran only where a test app set no embedder ([routes_route.py](../../../archon_search/server/routes_route.py) lines 52-54, 116); no production path builds an app without it (app.py line 1352); tests that relied on it are re-pointed (Q20) → C3.
- **Q14** — *The shared `normalize_query` strips; REST routes the query unstripped.* → Derived from REST as the reference: the service rejects a blank query with the same text and passes the caller's unstripped query to the router ([search_command.py](../../../archon_search/services/search_command.py) lines 212-217; [routes_route.py](../../../archon_search/server/routes_route.py) line 136) → C1, S14.
- **Q15** — *The `/route` stage-timings record carries `collection` null, and the shared helper types the label as a string.* → Derived from the existing pin: the helper's label admits null, and its failure branch check `if log_on_failure and isinstance(collection, str)` ([service_steps.py](../../../archon_search/services/service_steps.py) line 306) also admits `None` (log unless the label is callable; the guard at line 298 is unchanged), so S21's timeout and internal-error timings are still logged ([test_stage_timings_handlers.py](../../../tests/server/test_stage_timings_handlers.py) pins `collection is None`) → C3, S21.
- **Q16** — *Which counts change, and does `route` register before the key-store gate?* → Lookup: 15 `@app.tool()` registrations before the `if key_store is not None` gate ([mcp.py](../../../archon_search/server/mcp.py) line 1361), 4 inside it, 3 after (22 total, 18 unconditional); `route` registers unconditionally beside `explain`, so 23 and 19. The doc list is under Contradictions; [test_mcp_tool_count_docs.py](../../../tests/test_mcp_tool_count_docs.py) derives counts from code → C6, S26, S41.
- **Q17** — *CLI details the brief leaves open: print `pre_context`? exit code of a non-integer `--slots`? shape check? wait notice?* → by the brief and the sibling precedent: human mode prints names and the null note, never the block (the brief's Core Flow 5; `--json` carries it); `--slots` is an integer option, so a non-integer is Click's usage error exit 2, as `--top-k` on the siblings (the brief's "exit 1 for every failure" is read as every failure the CLI handles); a 200 body that is not JSON or not a JSON object exits 1 in both modes (search.py lines 164-175, search_with_context.py lines 167-178, explain.py lines 318-329) and only the field-type shape check is human-mode only, `--json` bypasses it, as the siblings do; a 504 `routing timed out` is followed by the run-again hint (the brief's cold-embedder edge case: the server's 504 arrives before the CLI's 35 s read timeout, so the hint cannot hang on the read timeout alone), from the one constant the read-timeout line uses; no wait notice (the longest wait is 35 s, and only explain, which waits minutes, prints one). The exact wording of the null note and of the read-timeout line is the implementer's, within the constraints in C7 → C7, S29-S34.
- **Q18** — *Where do the `.tsp` and `.openapi.yaml` live?* → Process: drafted beside the plan, the HTTP pair in `api-contracts/` (its `node_modules` is the only place `@typespec/http` resolves, [package.json](./api-contracts/package.json)), moved to `tsp_contract/` at close-out ([CLAUDE.md](../../../CLAUDE.md) line 88; the S2 and S3 precedent).
- **Q19** — *Docs beyond the brief's list.* → Process: in scope, the pages in *Documentation update*, an ADR 20 Amendment (as S1–S3) and a [BREAKING.md](../../../BREAKING.md) entry with its index row; [CHANGELOG.md](../../../CHANGELOG.md) has no `[next release]` section and stays unchanged.
- **Q20** — *Which tests patch `_build_router`, and what is the new seam?* → Derived from the S3 precedent: six sources patch it ([test_routes_route.py](../../../tests/test_routes_route.py), [test_routes_e2e.py](../../../tests/test_routes_e2e.py), [test_routes_route_telemetry.py](../../../tests/server/test_routes_route_telemetry.py), [test_stage_timings_handlers.py](../../../tests/server/test_stage_timings_handlers.py), [test_telemetry_e2e.py](../../../tests/server/test_telemetry_e2e.py), [test_http_multi_collection.py](../../../tests/integration/test_http_multi_collection.py)); the new seam is the service module's router factory, called once per request with keyword arguments (`_FakeColRouter.get_pre_context(**kwargs)` needs them); two direct `_build_router` tests are rewritten and two tests deleted (the `_redact_validation` import, the `HTTPException(503)` pass-through); the per-file re-pointing is in the Backend Done-when → C3, S23.
- **Q21** — *Is the cross-interface same-answer check an integration test (dev) or only the smoke test (tester)?* → Process: both. The BE-22 pattern on one real app with stubbed models is a dev integration test (one path and shape, not ranking), the tester's smoke test proves it with real models → S1.
- **Q22** — *Is `tests/test_no_wire_str_exc.py` affected?* → Lookup: no entry needed. [test_no_wire_str_exc.py](../../../tests/test_no_wire_str_exc.py) (lines 1-60) guards `server/`, `jobs/` and `services/` for a stringified caught exception and has no `routes_route` entry; the service logs the cause as `exc_info` (Q25) and the CLI is not guarded.
- **Q23** — *Does the smoke floor in `test_rest.py` need a change?* → Process: only a re-measure after the route module lands, to keep its comment accurate (tester task).
- **Q24** — *Is a pinned-collection e2e wanted?* → Process: no; the smoke server's config has no `pinned_collections` and a second configured server per worker is costly; pinned behaviour is proven at the integration level (S9, S10), e2e asserts `pinned_names == []` parity.
- **Q25** — *What does the REST-visible plain-text `500` become, how is it logged, and is it breaking?* → *plan* (decision D-A): the adapter's table returns `PlainTextResponse("Internal Server Error", status_code=500)` for `ROUTE_FAILED` (the [routes_explain.py](../../../archon_search/server/routes_explain.py) precedent, `_PLAIN_500_BODY` line 36), where today the handler re-raises. **Measured** with a throwaway script on the real `create_app` stack (`cors_origins` set, a request with an `Origin` header, `raise_server_exceptions=False`), comparing a `/route` call whose router build raises (the re-raise) with a probe route returning `PlainTextResponse(500, "Internal Server Error")`: status `500`, `content-type: text/plain; charset=utf-8`, `content-length: 21` and body `Internal Server Error` are identical; the re-raise carries no other header (Starlette's outermost error middleware builds it outside the request-id and CORS middleware), the returned response additionally carries the configured request-id header (`[observability].request_id_header`, default `X-Request-ID`), `access-control-allow-origin` and `vary: Origin`. **Log:** the service logs the failure with its traceback (`with_traceback=True`, as S1-S3: [explain_service.py](../../../archon_search/services/explain_service.py) lines 459-521, [search_service.py](../../../archon_search/services/search_service.py) lines 637-668, [service_steps.py](../../../archon_search/services/service_steps.py) lines 195-210), as the re-raise gets its traceback logged today; the S15 no-query rule holds the way S1-S3 meet it: `FailureLogLine` ([service_steps.py](../../../archon_search/services/service_steps.py) lines 164-180) never takes the query as an argument, and the record carries the exception type (`cause_type_name`) and the cause as `exc_info`. **Not breaking:** roadmap principle 4 ([roadmap.md](./roadmap.md) line 16) sends every behaviour change to [BREAKING.md](../../../BREAKING.md); status, content type and body do not change, and the added headers are additive and the same ones every other answer of the server carries, so no conforming client that worked before can break on them; the log change is operator-side. The entry for the new MCP tool stays the only one → Known limitations, C3, C5, S18.

---

## References

- **Brief:** [04_route-brief.md](./04_route-brief.md)
- **Tasks:** [04_route-tasks.md](./04_route-tasks.md)
