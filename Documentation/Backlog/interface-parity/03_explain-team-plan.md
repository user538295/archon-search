---
id: 03-EXPL
feature: Explain on one shared service across REST, MCP and CLI
brief: 03_explain-brief.md
purpose: API clients, MCP agents and operators get the same retrieval trace, derived fields and errors from an explain call on every interface, because one ExplainService method owns the behaviour that REST and MCP each wrote twice, and the terminal gets an explain command.
audience: Maintainers of archon-search (and the coding agents that implement this slice without memory of this discussion); the third consumer of the service layer built in roadmap S0 and proven in roadmap S1 and S2.
status: planned    # draft (open questions remain) → planned → in-progress → done
roles: [frontend, backend, tester]
architecture: clean
---

# 03-EXPL · Explain on one shared service across REST, MCP and CLI — Team Plan

**Story Points:** 20 — estimated 2026-11-09 with /estimate

**How to read this file**

- **Architecture approach:** Clean Architecture — the default; no override skill was requested. **Layers:** Presentation · Use Cases · Interface Adapters · Entities · Frameworks & Drivers.
- **Deployment boundary and role mapping:** client+server. The CLI is an HTTP-only client of the REST server (ADR 20 rule 4: the `explain` command imports nothing from `services/` or `server/`; the one permanent exception is `cli/serve.py`'s lazy `server.app` import, [test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py) lines 280-285); REST and MCP are server-side adapters in one FastAPI process. There is no browser frontend, so the **Frontend** role is the **CLI** (Presentation); every other layer, the two server adapters included, is **Backend**. Same mapping as [01_search-team-plan.md](./01_search-team-plan.md) and [02_search_with_context-team-plan.md](./02_search_with_context-team-plan.md). The repo has no layer folders: `archon_search/services/` is the Use Cases home, the core pipeline and router are classed with Use Cases and Entities (the repo calls them "the core"); the classification changes no role mapping (see Q9 in *Resolved in this revision*).
- The **Frontend, Backend, and Tester** sections are the **depth view** — each role's scope, grouped by layer.
- **Contracts** are logical and authored as linked `.tsp` files (TypeSpec 1.17.0). Internal seams, the MCP tool seam, the CLI seams and the parity check are core-construct `.tsp` files drafted beside this plan, each compiled with `--no-emit`; the one HTTP seam, REST `POST /explain`, is a TypeSpec HTTP service in the `api-contracts/` folder with an emitted `.openapi.yaml`. It documents the existing frozen wire shape, not a new route. Layout follows the real siblings: the S1 drafts sit beside their plan and in `api-contracts/` ([01_search-team-plan.md](./01_search-team-plan.md)); the S2 drafts were moved to `tsp_contract/` at close-out, as the root [CLAUDE.md](../../../CLAUDE.md) prescribes, and this slice's drafts move there too (see Documentation update). The root [CLAUDE.md](../../../CLAUDE.md) (line 88) says `.tsp` files are saved in `tsp_contract/`; drafting them beside the plan and moving them at close-out is an accepted deviation on the S2 precedent, not a rule change.
- **Role tags** (`#frontend-role`, `#backend-role`, `#tester-role`) mark each role-owned section — filter a tag (e.g. in Obsidian) to see one role's whole scope.
- IDs (`S#` scenarios, `C#` contracts, `Q#` questions) are the traceability thread. Vocabulary kept apart on purpose: "roadmap S3" is this slice in the [roadmap](./roadmap.md), "roadmap D#" its decisions, "brief C1–C14" the rules of [Brief 00](./00_service_layer_foundation_brief.md); plan IDs `S#`, `C#`, `Q#` are never those. The brief's three Open Questions are plan Q1–Q3; Q4 onward are unknowns the investigation found. The IDs stay stable: a withdrawn item keeps its ID and says so (S24, Q5), and new IDs are appended (S60).
- **Tasks** are not in this file — task breakdown is a separate downstream step that consumes this plan.
- **Rule:** change a contract only by team agreement.

---

## Background

`explain` (the per-stage retrieval and reranking trace: why each hit ranked where it did, which near-misses were cut, which collection routing chose) has no terminal command, and its logic is written twice: in `POST /explain` ([routes_explain.py](../../../archon_search/server/routes_explain.py), `explain_endpoint`, about 340 lines) and in the MCP tool ([mcp.py](../../../archon_search/server/mcp.py), the `explain` tool body, about 330 lines). MCP imports the REST request and response models, `EXPLAIN_FAILED_DETAIL` and the routing models from the route module, which is the one ratcheted boundary exception left for this feature ([test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py) line 343). Both copies still read the `_SEARCH_TIMEOUT_SECONDS` alias that slice S2 left for explain ([20_application_service_layer_with_enforced_boundaries_and_interface_parity.md](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) line 99).

Slices S1 and S2 landed `SearchService` in [search_service.py](../../../archon_search/services/search_service.py) with its shared steps as private methods, the closed error set in [service_error.py](../../../archon_search/services/service_error.py), the builders in [container.py](../../../archon_search/services/container.py) and the one normaliser in [search_command.py](../../../archon_search/services/search_command.py). The parity registry ([registry.py](../../../tests/parity/registry.py) lines 70-94) already holds a row "S3 Explain" with no service method and a `pending S3` waiver for the CLI. The two explain copies differ in twenty-one observable ways (the brief says fourteen; see Contradictions): MCP returns an empty `embedding_model` on every path, a multi-collection MCP answer has no `stage_timings_ms` and records no telemetry on success, MCP skips the blank-query check on multi-collection calls, a metadata-store or routing failure is `503` on REST but a generic `internal_error` on MCP, the not-found texts differ, and more.

---

## Goal

The same query returns the same trace, the same derived fields and the same errors on REST, MCP and the CLI, from one `ExplainService` code path. The parity registry reports Explain as covered on all three interfaces and the `mcp.py → routes_explain` boundary allowlist entry is gone.

---

## Scope

### In Scope

- `ExplainService.explain` with its own command and outcome types; the steps it shares with `search` (normalisation, collection lookup, embedder selection, HyDE resolution, error translation, stage timings) are reused rather than copied, with explain's own variant where explain differs (the unbounded embedder wait). Telemetry label stays `explain`.
- `POST /explain` rewritten as an adapter. Request and response schemas, status codes, bodies, `Retry-After` and the OpenAPI shape do not change. The only REST change is telemetry: a fan-out timeout is recorded `timeout` (REST records `internal_error` today), and an embedder that is not ready, or fails to load, is now recorded (REST records neither today).
- MCP `explain` rewritten as an adapter, converging on REST's behaviour for everything except the codes listed under Key decisions.
- New CLI command `explain` in its own module, an HTTP client of `POST /explain`, with the stderr wait notice, its own request-timeout constant (about 155 s) and its own message for a read timeout.
- Moving the explain schemas and constants out of `routes_explain.py` into a shared home, so MCP no longer imports `routes_explain`; deleting the explain copies in both adapters and the `_SEARCH_TIMEOUT_SECONDS` alias that S2 left for explain.
- Parity registry row (service method set, CLI waiver removed), field-level parity mapping for the new command, adapter-thinness test extended to explain, stale exemptions removed from [test_no_wire_str_exc.py](../../../tests/test_no_wire_str_exc.py), docs, [BREAKING.md](../../../BREAKING.md), and a smoke run through the real server on all three interfaces.

### Out of Scope

- A search budget for explain (a 30-second limit): explain is a debugging tool; a slow answer beats a failure, and [BREAKING.md](../../../BREAKING.md) already records the unbounded wait.
- A waiting notice for the other CLI commands: not asked for; the helper may be reused later.
- Changing REST behaviour or REST's own 422 text format: REST is the reference. Its default 422 handler echoes the query in `input` for model-level errors; that is fixed for every route in roadmap slice X1, not here. (Reusing the search steps unmodified would have changed REST in four places; each is decided in *Resolved in this revision* (Q5 is withdrawn, so three decisions are live): an invalid collection name stays 503 (Q4), the not-ready case inside the route's try block cannot occur (Q5, withdrawn), an embedder-load failure keeps REST's plain-text 500 (Q11), and the only REST change left is a telemetry status (Q8).)
- Retrieval, reranking, fusion and graph algorithms: unchanged.
- `include_metadata`, `filters` and `acl_context` on explain: explain always returns metadata and `acl_gate`, as today.

---

## Acceptance criteria

- The same query returns the same trace and derived fields through REST, MCP and `archon-search explain --json` against a running server (S1, S2).
- `archon-search explain` text output shows each result with its score breakdown, plus routing, near-miss and excluded-collection sections (S38).
- With a cold embedder the CLI prints the stderr wait notice after about 5 s and returns the answer if it arrives; with no answer after about 155 s it exits with code 1 and the "No answer after 155 s" message (S40, S41, S55).
- MCP error codes `invalid_graph_mode`, `graph_disabled`, `scope_filter_graph_mode_incompatible`, `graph_mode_multi_collection_unsupported`, `timeout` and `embedder_not_ready` are unchanged; REST responses and the OpenAPI snapshots are unchanged (S18, S23, S25, S34, S44).
- Every changed MCP behaviour has a [BREAKING.md](../../../BREAKING.md) entry (S56); the parity registry marks Explain as covered on all three interfaces (S46); the `mcp.py → routes_explain` allowlist entry is deleted (S45); the default suite, `uvx ruff@0.17.3 check .` and the 85% coverage gate pass (S58).

---

## What does NOT change

- Retrieval, reranking, fusion and graph algorithms; `SearchPipeline.explain`'s signature; the router (`rank_with_scores`).
- REST wire shape: request and response schemas (component names, field order, defaults, docstrings), status codes and bodies, `Retry-After`, `operationId`, and both OpenAPI snapshots ([openapi_snapshot.json](../../../tests/server/openapi_snapshot.json) and [openapi_snapshot.json](../../../tests/contract/openapi_snapshot.json)); `acl_gate` on results only, no `text` on near-misses, the no-rerank response shape, the `stage_timings_ms` key omitted when off, and the plain-text `500` an embedder-load failure gets today (S27). REST's only change is the telemetry status of three failures (Q8).
- Explain's unbounded wait for the embedder and the 30 s HyDE cap; no 30 s search budget. The cache's 120 s ([embedder_cache.py](../../../archon_search/embedder_cache.py) line 23) bounds only a call that waits for another call's `make_embedder`, which builds a lazy embedder and loads no weights (that waiter gets `EmbedderNotReadyError`, 503, and rarely meets the limit [INFERENCE]: [search_service.py](../../../archon_search/services/search_service.py) lines 75-78 name a saturated `asyncio.to_thread` executor as one cause of a slow handoff); the weights load on the first embed, which explain does not bound (see Known limitations).
- The MCP tool's argument list and the tool count; the six MCP error codes named in the Acceptance criteria; the rule that MCP never echoes a rejected query.
- The structural no-raw-query telemetry invariant (ADR 05); `CancelOnDisconnectMiddleware` already lists `/explain` ([app.py](../../../archon_search/server/app.py) line 1310) and [mcp_disconnect.py](../../../archon_search/server/mcp_disconnect.py) already covers the tool.
- `search` and `search_with_context`: their behaviour and the tests that pin it stay as they are; only their private steps are extracted. The tests of the closed `ServiceErrorKind` set and of the REST error tables gain the six new kinds (see Backend).
- Persisted data: no table, field, migration or store schema version change.

---

## Known limitations / accepted trade-offs

- **The first explain call after a server start can take minutes, and the terminal command gives up after 155 seconds.** The server sets no time limit of its own, because a slow answer beats a failure (the brief's decision); if the command stops, running it again picks up the model load that is still going, so no work is lost (S41, S60; the reasons are in Q17).
- **If the server is stopped, `archon-search explain` fails at once; only a host that silently drops traffic makes it wait the full 155 seconds.** While it waits, the "Still working" notice wrongly suggests a slow start (a refused connection is caught at once by `_CONNECT_FAIL`; only a connect timeout waits the whole value; accepted, the scope stays, Q16).
- **REST's own error answer for some invalid requests still repeats the query text back** (roadmap X1); MCP never does.
- **The terminal command needs a running server.** There is no mode that works without one.
- **The default text output is long** (score breakdown, routing, near-misses, excluded collections). A shorter `--verbose` split is a Future Iteration in the brief.
- **A routed explain can take a little longer.** The server may have to embed the query a second time, and the answer stays the same (when query expansion or graph mode is on, or the chosen collection uses another model; otherwise it reuses the first embedding, Q1).
- **On an interactive terminal the "Still working" notice can land in the middle of another line of error output,** and it never appears after the call has ended.
- **MCP agents lose the default-collection fallback.** A call without a collection is now routed, and a server running without a configuration answers `explain failed` instead of using built-in defaults (a [BREAKING.md](../../../BREAKING.md) entry).
- **An MCP agent that asks about a collection with an invalid name (for example with a space or `!`) now gets `metadata_store_error`, a code agents are told to retry.** REST already answers this way (503), while MCP `search` answers `not_found` for the same name, so a retrying agent repeats a request that can never succeed (Q4, closed: the brief keeps REST unchanged).
- **With telemetry on, REST now records more failed explain calls.** A call that fails because the embedder is not ready or cannot load is now counted as an error, and a fan-out timeout is counted as `timeout` instead of `internal_error` (Q8).

---

## Approach & architecture

Clean Architecture, applied to a repo with no layer folders: `archon_search/services/` is the **Use Cases** home. A new `ExplainService` class runs the brief's flow once and raises `ServiceError` for every failure; the steps it shares with `SearchService` are extracted from private methods into a shared services module so there is one implementation per behaviour; REST and MCP shrink to converting transport input into a command and the outcome into a response through one shared render; the CLI renders what REST returns.

### Architecture

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  MAIN["cli/main.py *(mod)*"]
  CLI["cli/explain.py *(new)*"]
  HELP["cli/_helpers.py and constants.py *(mod)*"]
  ROUTE["routes_explain.py *(mod)*"]
  MCP["mcp.py explain tool *(mod)*"]
  SCH["server/schemas.py *(mod)*"]
  RS["routes_search.py and routes_search_with_context.py *(mod)*"]
  SVC["ExplainService, ExplainCommand, ExplainOutcome *(new)*"]
  STEPS["Shared service steps module *(new)*"]
  SS["SearchService *(mod)*"]
  ERR["service_error.py *(mod)*"]
  CONT["container.py *(mod)*"]
  APP["app.py: embedder-not-ready handler deleted *(mod)*"]
  GUARD["Boundary, thinness, no-str-exc and parity tests *(mod)*"]
  RMV["Explain logic copies, default_collection fallback, timeout aliases *(rm)*"]

  MAIN --> CLI
  CLI --> HELP
  CLI -->|"HTTP POST /explain"| ROUTE
  ROUTE --> SVC
  MCP --> SVC
  ROUTE --> SCH
  MCP --> SCH
  ROUTE --> ERR
  MCP --> ERR
  CONT --> SVC
  SVC --> STEPS
  SS --> STEPS
  SVC --> ERR
  RS --> ERR
  GUARD --> SVC
  ROUTE -.-> RMV
  MCP -.-> RMV

  class CLI newNode;
  class SVC newNode;
  class STEPS newNode;
  class MAIN modNode;
  class HELP modNode;
  class ROUTE modNode;
  class MCP modNode;
  class SCH modNode;
  class RS modNode;
  class SS modNode;
  class ERR modNode;
  class CONT modNode;
  class APP modNode;
  class GUARD modNode;
  class RMV rmNode;
```

_Scope limited to changed nodes only: the full component set (about 30 components: pipeline, router, embedder cache, telemetry writer, `RequestHyDE`, validators, the store, config and the rest) exceeds 15 nodes and its 1-hop neighbourhood does too; unchanged components appear in the Layer map. The dotted edges are the last known connections of removed code._

| Component | Change | Why |
|-----------|--------|-----|
| `cli/explain.py` | new | The `explain` command in its own module (boundary rule 3): an HTTP client of `POST /explain` with the repeatable optional `--collection`, the wait notice and the read-timeout message |
| `ExplainService`, `ExplainCommand`, `ExplainOutcome` | new | One service method owns the flow: validate, pick the collection (pinned, fan-out or routed), embedder and HyDE, pipeline `explain`, derive the response fields once; own command and outcome types |
| Shared service steps module | new | Collection lookup, failure mapping, HyDE resolution, failure logging, telemetry enqueue and the stage-timing helper leave the private methods of [search_service.py](../../../archon_search/services/search_service.py) so both services call them (C3); six steps carry an explain variant: the embedder step (no search budget and no keyword-only degrade, because the search step bounds the wait at 0.5 s and degrades), the lookup (skips the collection-name pre-check, Q4), the failure log (event text from the caller, Q7), the stage-timing helper (returns the timings), the ACL-gate builder (builds from a scored candidate) and the success recorder (explain's own factory, no doc ids) |
| [search_service.py](../../../archon_search/services/search_service.py) `SearchService` | modified | Its private steps are extracted, not altered; `search` and `search_with_context` behaviour and tests stay green; the stage-timing helper now returns the timings it records |
| [service_error.py](../../../archon_search/services/service_error.py) | modified | Six new kinds for explain-only failures (C2); the explain constants `EXPLAIN_FAILED_DETAIL`, `ROUTING_UNAVAILABLE_DETAIL` and `ROUTING_UNAVAILABLE_CODE` move beside the existing ones |
| [routes_search.py](../../../archon_search/server/routes_search.py) and [routes_search_with_context.py](../../../archon_search/server/routes_search_with_context.py) | modified | Each ends its `ServiceErrorKind` table with `assert_never`, so each gains a row per new kind (they cannot raise them; the OpenAI shim's `case _` fallthrough is left alone) |
| [container.py](../../../archon_search/services/container.py) | modified | A per-request builder from `app.state` for REST and a lazy builder for MCP, beside the search ones |
| [routes_explain.py](../../../archon_search/server/routes_explain.py) | modified | Thin adapter: caller, command, service, one `ServiceError` table, one render; models and constants leave; the handler keeps its function name and docstring verbatim (both are published in the OpenAPI snapshots) |
| MCP `explain` tool in [mcp.py](../../../archon_search/server/mcp.py) | modified | Thin adapter on the same service and render; fail-closed identity first; `McpErrorResponse(error=detail, code=code)` with no per-kind branch; no config means the fixed `explain failed` |
| [schemas.py](../../../archon_search/server/schemas.py) | modified | New home of the explain request and response models, `_final_score` and the render from the service outcome (C9), beside `AclGateSchema` and `ExcludedCollectionSchema` |
| [_helpers.py](../../../archon_search/cli/_helpers.py), [constants.py](../../../archon_search/constants.py), [main.py](../../../archon_search/cli/main.py) | modified | The wait-notice helper lives in `_helpers.py` (a sibling command cannot be imported, rule 3); the ~155 s timeout and ~5 s delay are named constants; `main.py` registers the command |
| [app.py](../../../archon_search/server/app.py) | modified | The app-wide `EmbedderNotReadyError` handler, its docstring and the imports only it uses are deleted: after the cutover every route that loads an embedder through the cache maps the error itself (Q27) |
| Boundary, thinness, no-str-exc and parity tests | modified | The allowlist edge and five exemptions are deleted, the thinness scan gains explain, the registry row and a third field-parity table are added (C10); the closed-set and REST error-table coverage tests gain the six kinds |
| Explain logic copies, `default_collection` fallback, `_SEARCH_TIMEOUT_SECONDS` aliases | removed | Replaced by the service; both aliases were used only by explain |

**Layer map (and role mapping)**

| Layer | Role | Components |
|-------|------|-----------|
| Presentation | **Frontend** (CLI, Click) | `cli/explain.py` (new), [main.py](../../../archon_search/cli/main.py) registration, [_helpers.py](../../../archon_search/cli/_helpers.py) (wait-notice helper); talks to REST over HTTP only |
| Interface Adapters | Backend (Python) | [routes_explain.py](../../../archon_search/server/routes_explain.py), the MCP tool in [mcp.py](../../../archon_search/server/mcp.py), [schemas.py](../../../archon_search/server/schemas.py), [routes_search.py](../../../archon_search/server/routes_search.py) and [routes_search_with_context.py](../../../archon_search/server/routes_search_with_context.py) (error-table rows), [app.py](../../../archon_search/server/app.py) (the `EmbedderNotReadyError` handler deleted; wiring and disconnect paths unchanged), [disconnect.py](../../../archon_search/server/disconnect.py) and [mcp_disconnect.py](../../../archon_search/server/mcp_disconnect.py) (unchanged) |
| Use Cases | Backend (Python) | `ExplainService`, `ExplainCommand`, `ExplainOutcome` and the shared steps module under [services/](../../../archon_search/services/); [search_service.py](../../../archon_search/services/search_service.py), [search_command.py](../../../archon_search/services/search_command.py), [service_error.py](../../../archon_search/services/service_error.py), [container.py](../../../archon_search/services/container.py), [request_hyde.py](../../../archon_search/services/request_hyde.py), [validators.py](../../../archon_search/services/validators.py), [authz.py](../../../archon_search/services/authz.py); the core [pipeline.py](../../../archon_search/pipeline.py) (`SearchPipeline.explain`) and [router.py](../../../archon_search/router.py) (`MultiCollectionRouter`) |
| Entities | Backend (Python) | [_diagnostics.py](../../../archon_search/_diagnostics.py) (`ScoredSearchCandidate`, `SearchScoreBreakdown`, `GraphProvenance`), [_types.py](../../../archon_search/_types.py) (`ExcludedCollection`), the pipeline error types in [pipeline.py](../../../archon_search/pipeline.py), [constants.py](../../../archon_search/constants.py) (`GraphMode`, `VALID_ACL_SOURCES`, the new CLI timeout) |
| Frameworks & Drivers | Backend (Python) | [store.py](../../../archon_search/store.py) (LanceDB), [embedder_cache.py](../../../archon_search/embedder_cache.py), [reranker.py](../../../archon_search/reranker.py), the HyDE and RAG Fusion generators, [entry.py](../../../archon_search/telemetry/entry.py) and the telemetry writer, FastAPI / FastMCP / Click / httpx |

The repo's own docs use a different layer vocabulary ([110_component_catalog_and_layer_breakdown.md](../../Architecture/110_component_catalog_and_layer_breakdown.md)); the labels above are this plan's Clean Architecture classification, as in the S1 and S2 plans.

**What changes**

- `services/` gains `ExplainService` beside `SearchService`, importing core modules and nothing from `server`, `cli`, `fastapi`, `starlette`, `fastmcp`, `click`, `httpx` or `uvicorn` (ADR 20 rule 1), and no module-level `anthropic`.
- The private steps of `SearchService` become shared functions (C3). Six of them cannot be used unchanged: the embedder step (explain has no search budget and never degrades to keyword-only: its cache call returns a lazy embedder at once and the first embed loads the weights with no bound, while a call that waits for another call's `make_embedder` gives up after the cache's own 120 s; HyDE runs with `embedder_warm=True`), the stage-timing helper (explain returns the timings, and its recorder spans the whole flow including lookup, routing and embedder load, as REST does today), the ACL-gate builder (it takes a search hit, explain has a scored candidate and always builds the gate for results), the lookup (no name pre-check, Q4), the failure log (explain's own event texts, Q7) and the success recorder (explain's own telemetry factory, no doc ids, C4).
- Collection routing (list the namespace's collections, embed once, rank by centroid) moves into the service; today both adapters copy it with small differences (the `search_url` and the silent embedder fallback).
- `ServiceErrorKind` gains six kinds (C2). Both exhaustive REST tables gain a row for each.
- REST and MCP resolve the caller, build a command, call the service and render through one shared function (C9); the models and constants leave the route module, so MCP no longer imports `routes_explain` (its imports of `routes_export` and `routes_collections` and their allowlist edges stay).
- Telemetry moves into the service for every interface with the label `explain` (C4).
- The app-wide `EmbedderNotReadyError` handler in `app.py` is deleted (Q27): no route relies on it once `/explain` maps the error through the service.
- The CLI posts the REST body it builds (no `--collection` sends neither key), renders REST's response, and shows the wait notice while the blocking call is in flight (C7, C8).

**Key decisions (from the brief)**

- **Full convergence, not CLI only:** Principle 1 and the Definition of Done require one implementation, and no later roadmap slice covers it; the cost is a larger slice with a [BREAKING.md](../../../BREAKING.md) section for MCP.
- **REST behaviour wins on every REST/MCP difference** (roadmap D10), with one deliberate exception, the embed-once reuse of the routing vector (Q1: the number of embedding calls is not visible on the wire and the results must be equal, pinned by a test): one rule, no REST wire change; the places where reusing the search steps would not have kept it automatic are decided in Q4, Q5, Q8 and Q11 (*Resolved in this revision*): REST keeps 503 for an invalid collection name (Q4), the not-ready case inside the route's try block cannot occur (Q5, withdrawn), REST keeps its plain-text 500 for an embedder-load failure through the sixth kind (Q11), and REST changes only telemetry (Q8).
- **MCP keeps its specific error codes** (`invalid_graph_mode`, `graph_disabled`, `scope_filter_graph_mode_incompatible`, `graph_mode_multi_collection_unsupported`, `timeout`, `embedder_not_ready`) and its no-echo rule: agents branch on these codes. The service raises errors that carry a code; MCP shows the code, REST shows the status.
- **Explain keeps the unbounded embedder wait; the CLI stops at about 155 s, running it again resumes the load, and the notice makes no promise.**
- **The CLI wait notice appears only after about 5 s, on stderr:** shown only when needed, and `--json` stdout stays clean.
- **CLI text output includes breakdown, routing, near-misses and excluded collections.**
- **`--collection` is optional and repeatable; none means routing.** `--top-k` omitted sends nothing, so the server default (5) applies, not `top_k_return`.
- **Separate module and command**, flags in the REST field names in kebab-case, `--json`, `--api-url`, `--api-key`, no range checks in the CLI, exit code 1 for every failure.
- **Decided in this plan from the code and ADRs** (see *Resolved in this revision*): a new `ExplainService` class with its own container builders (Q9); the shared schemas go in `server/schemas.py` (Q10); the closed `ServiceErrorKind` set is extended by six kinds (Q11); the service validates in REST's effective order (Q12); the routing vector is reused under three conditions (Q1), an invalid collection name stays 503 (Q4), explain keeps REST's log lines (Q7), the telemetry outcomes follow the brief (Q8), `--no-rerank` maps to the `rerank` row without a waiver (Q15), the CLI timeout is a plain float (Q16) and the app-wide `EmbedderNotReadyError` handler is deleted (Q27).

### Actors & Use Cases

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  OP["Operator (CLI user)"]
  AG["Agent (MCP client)"]
  AC["API client (REST)"]
  U1(["Explain from the terminal *(new)*"])
  U2(["Wait notice and 155 s stop on the CLI *(new)*"])
  U3(["Explain via MCP *(mod)*"])
  U4(["Explain via REST"])
  U5(["Route a query by centroid"])
  U6(["Fan out explain over several collections *(mod)*"])
  U7(["Record explain telemetry *(mod)*"])
  U8(["Cancel an abandoned explain call"])

  OP --> U1
  OP --> U2
  AG --> U3
  AG --> U6
  AC --> U4
  AC --> U5
  AC --> U6
  AC --> U8
  OP --> U7
  AC --> U7
  AG --> U7

  class U1 newNode;
  class U2 newNode;
  class U3 modNode;
  class U6 modNode;
  class U7 modNode;
```

### Flows

#### User Flow

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;

  A["Run archon-search explain with a query and optional --collection flags *(new)*"]
  B["CLI posts the request to POST /explain"]
  W{"No answer after about 5 s?"}
  N["One stderr line: Still working. Explain can take 2 minutes or more on a cold start. *(new)*"]
  T{"No answer after about 155 s?"}
  X["stderr: No answer after 155 s. The server may still be loading models. Run again. Exit 1 *(new)*"]
  C{"Server accepts the request?"}
  D["Error message on stderr, exit 1"]
  H{"--json given?"}
  E["Each result prints as search prints it, with its score breakdown indented below *(new)*"]
  F["Routing, near-miss and excluded-collection sections print *(new)*"]
  G["REST body printed as JSON, stdout clean *(new)*"]

  A --> B
  B --> W
  W -- yes --> N
  W -- no --> C
  N --> T
  T -- yes --> X
  T -- no --> C
  C -- no --> D
  C -- yes --> H
  H -- no --> E
  E --> F
  H -- yes --> G

  class A newNode;
  class N newNode;
  class X newNode;
  class E newNode;
  class F newNode;
  class G newNode;
```

#### Data Flow

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;

  CLIC["CLI explain *(new)*"]
  RC["REST client"]
  AG["MCP agent"]
  ROUTE["POST /explain route *(mod)*"]
  MCP["MCP explain tool *(mod)*"]
  SVC["ExplainService *(new)*"]
  PIPE["SearchPipeline.explain"]
  ROU["MultiCollectionRouter"]
  EC["EmbedderCache"]
  TEL["Telemetry writer"]
  SCH["Shared explain schemas *(mod)*"]

  CLIC -- "HTTP request body" --> ROUTE
  RC -- "HTTP request body" --> ROUTE
  AG -- "tool arguments" --> MCP
  ROUTE -- "ExplainCommand" --> SVC
  MCP -- "ExplainCommand" --> SVC
  SVC -- "namespace collections, query vector" --> ROU
  SVC -- "embedder for the chosen model" --> EC
  SVC -- "explain arguments" --> PIPE
  PIPE -- "results, near-misses, excluded" --> SVC
  SVC -- "entry without query" --> TEL
  SVC -- "ExplainOutcome" --> ROUTE
  SVC -- "ExplainOutcome" --> MCP
  ROUTE -- "outcome to render" --> SCH
  MCP -- "outcome to render" --> SCH

  class CLIC newNode;
  class SVC newNode;
  class ROUTE modNode;
  class MCP modNode;
  class SCH modNode;
```

#### Sequence

```mermaid
sequenceDiagram
  participant CLI
  participant REST
  participant SVC as ExplainService
  participant EC as EmbedderCache
  participant PIPE as SearchPipeline
  participant TW as TelemetryWriter

  CLI->>REST: POST /explain
  REST->>SVC: explain with command and caller
  SVC->>SVC: normalise and validate in the one order
  alt several collections given (fan-out)
    SVC->>SVC: HyDE with embedder_warm and the global embedder (no embedder cache), capped at 30 s
    SVC->>PIPE: explain with the collections and no embedder (unusable names come back as excluded collections)
    PIPE-->>SVC: results, near-misses, excluded collections, or the fan-out timeout
  else a collection is pinned or routed
    alt a collection is pinned
      SVC->>PIPE: look up the collection in the caller namespace
    else no collection given
      SVC->>PIPE: list the namespace collections
      SVC->>PIPE: embed the query and rank collections by centroid
    end
    SVC->>EC: embedder for the chosen model, no search budget (lazy and returned at once; a call waiting on another call's build gives up after 120 s)
    EC-->>SVC: embedder, or EmbedderNotReadyError
    SVC->>SVC: HyDE with embedder_warm, capped at 30 s
    SVC->>PIPE: explain with collection, top_k, rerank, vector (the first embed loads the weights, no time limit)
    PIPE-->>SVC: results, near-misses, excluded collections
  end
  SVC->>TW: enqueue the entry
  SVC-->>REST: outcome
  REST-->>CLI: 200 with the trace
  alt a ServiceError is raised
    SVC-->>REST: ServiceError kind
    REST-->>CLI: 400 404 422 500 503 or 504
  end
```

### Prior decisions

| Decision | Rationale | Constraint |
|----------|-----------|------------|
| [ADR 20](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) — application-service layer with test-enforced boundaries and interface parity | REST, MCP and CLI had drifted (duplicate logic, route-to-route imports, no parity check) | `ExplainService` lives in `services/` and imports no framework, `server` or `cli` module and no module-level `anthropic`; the shared schemas leave `routes_explain.py` so `mcp.py` stops importing `routes_explain` and that allowlist edge (line 343 of [test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py)) is deleted (a stale entry fails the build; the edges to `routes_export` and `routes_collections` stay, and the count comment goes from eight to seven); `cli/explain.py` imports only `cli/_helpers` and `constants` (rules 3-4); services never receive a request, `HTTPException`, a FastMCP context or a Click context; no `str(exc)` on the wire from the service; the registry row claims `POST /explain`, MCP `explain` and CLI `explain` with the waiver removed; a new dated Amendment is appended, following the pattern S1 and S2 already used (Q24; line 99's alias sentence stays as written) |
| [ADR 20](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) Amendment 2026-11-03 — ServiceError, container, error tables, field parity | The S1 pilot's pattern, reused by S2; ADR 20 mentions explain only in passing (lines 12, 38, 97, 99), so what the next column says about explain is this plan's decision, recorded in the new Amendment | Explain reuses `ServiceError` and extends the closed kind set where it needs new kinds (Q11); one error table per adapter (REST status table, MCP `McpErrorResponse(error, code)` with no per-kind branch); the service is built per request on REST and lazily on MCP through the container; explain gets its own mapping table in the field-level parity registry beside `SEARCH_SURFACES` and `SEARCH_WITH_CONTEXT_SURFACES` (Q2); explain reuses search's shared private steps, with the label `explain`, and must not use the 30 s `SEARCH_TIMEOUT_SECONDS` as a budget (the brief) |
| [ADR 05](../../ADRs/05_opt_in_local_telemetry_no_raw_query.md) — opt-in telemetry, no raw query | Privacy is structural | The service records telemetry with the label `explain` through the existing factories (no query parameter, no new field); the query is never passed or logged |
| [ADR 09](../../ADRs/09_mcp_http_mount_and_namespace_propagation.md) — MCP mount and namespace propagation (partly superseded by ADR 17) | One process, one auth | The MCP adapter resolves the caller per call and passes it to the service, never cached; the namespace reaches every pipeline call |
| [ADR 17](../../ADRs/17_mcp_namespace_via_public_get_http_request.md) — public `get_http_request` (and its 2026-11-03 Amendment) | Public API, fail closed | `get_http_request` stays a module attribute of `mcp.py`; the rewritten tool resolves identity through `_get_request_identity()` and refuses before building anything (today the tool reads `_get_request_namespace()` only) |
| [ADR 11](../../ADRs/11_embedder_cache_bounded_waiter_timeout.md) — bounded waiter timeout | A wedged load must not hang every search | ADR 11 bounds only a call that waits for another call's `make_embedder` (a lazy build that loads no weights), at 120 s: that waiter gets `EmbedderNotReadyError` (REST 503 with `Retry-After: 30`, MCP `embedder_not_ready`, CLI `Error: ... (retry after 30s)`) and rarely meets the limit [INFERENCE: [search_service.py](../../../archon_search/services/search_service.py) lines 75-78 name a saturated `asyncio.to_thread` executor as one cause of a slow handoff]; the weights load on the first embed, which explain does not bound, so explain's wait is not bounded by 120 s; the CLI's ~155 s is the brief's patience limit built from `EMBED_WAIT_SECONDS`, not a server bound; the cache's `_loading` handling is not touched |
| [ADR 08](../../ADRs/08_per_collection_embedder_lru_cache.md) — per-collection embedder LRU cache | Bounded memory | The service gets embedders only through `EmbedderCache.get_or_load`; no per-request model construction |
| [ADR 04](../../ADRs/04_multi_collection_router_with_centroid_preranking.md) — multi-collection router | Avoid fan-out to irrelevant collections | Routing reuses `MultiCollectionRouter` unchanged; the routing-vector reuse is decided in Q1 |
| [ADR 19](../../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md) — shared LLM client; client-abort cancellation | An abandoned call left work running | The service must not swallow `CancelledError`; `/explain` stays in the disconnect middleware so the CLI's abandon at ~155 s cancels the waiting request (the weight-load thread keeps running, so a retry joins it); [test_disconnect_cancels_provider_call_e2e.py](../../../tests/integration/test_disconnect_cancels_provider_call_e2e.py) (fixture lines 88-96 patches the alias on `mcp` and `routes_explain`) is re-pointed when the aliases are deleted |
| [ADR C4](../../ADRs/C4-hyde-external-llm-dependency.md) — HyDE external dependency (partly superseded by ADR 19) | Optional dependency | No module-level `anthropic` import in `services/`; HyDE resolves through [request_hyde.py](../../../archon_search/services/request_hyde.py) |
| [ADR C5](../../ADRs/C5-rag-fusion-external-llm-dependency.md) — RAG Fusion external dependency (partly superseded by ADR 19) | Optional query expansion | `[rag_fusion].timeout_seconds` is operator-configurable (the basis of the "not a proven ceiling" note); the `rag_fusion_*` response fields and `rag_fusion_failure_reason` are unchanged |

### Contradictions

**Code vs. docs**

- None found where a doc is wrong today: the investigation confirmed the 120 s waiter bound of the embedder cache, the disconnect paths, the timeout aliases and the registry row against the code. Statements that are accurate today and become false at cutover (for example [120_telemetry.md](../../UserManual/120_telemetry.md) line 37, which says MCP writes no entry for a successful multi-collection explain, and the "explain is unchanged" lines of [BREAKING.md](../../../BREAKING.md)) are on the Documentation update list as *new feature*, not contradictions.
- Stale code text, not docs: the docstring in [_diagnostics.py](../../../archon_search/_diagnostics.py) lines 22-23 names `routes_explain` for `TraversalStepResponse`, which moves (the comment at [pipeline.py](../../../archon_search/pipeline.py) line 179 says only "Route handlers" and needs no change); the docstring of the app-wide `EmbedderNotReadyError` handler ([app.py](../../../archon_search/server/app.py) lines 1511-1517) says `/explain` falls through to it, which stops being true (the handler is deleted, Q27); the comment in the boundary test says "eight rule 2 violations" and becomes seven; the `create_app` docstring of [mcp.py](../../../archon_search/server/mcp.py) (lines 525-526) says `explain` without a config falls back to `default_collection`, which turns false; the comment at mcp.py line 247 mirrors explain's `invalid explain request`, which loses its referent; the comment above `_EXPLAIN_500_DESCRIPTION` in [routes_explain.py](../../../archon_search/server/routes_explain.py) (lines 83-85) names the app-wide handler. They are fixed with the move (Backend done-when).

**Brief vs. reality** (every item is answered by this plan; the evidence is in *Resolved in this revision*)

- **"Fourteen differences" is not matched one to one.** The brief names about seven and says "and more"; the code shows twenty-one distinct differences: (1) `embedding_model` empty on MCP on every path, not only multi; (2) `stage_timings_ms` missing on MCP fan-out; (3) no success telemetry on MCP fan-out; (4) blank query unchecked, and the query unstripped, on MCP fan-out; (5) metadata-store failure `internal_error` on MCP single and routed paths, an invalid collection name included (REST 503; MCP fan-out already answers `metadata_store_error`); (6) routing failure `internal_error` on MCP; (7) not-found text with the caller's name echoed on MCP; (8) `default_collection` fallback and `SearchConfig()` defaults on MCP without a config; (9) validation order; (10) error telemetry on a fan-out: MCP records neither a metadata failure nor a timeout, and REST records the timeout as `internal_error` (both already record an unexpected and a stage failure; `embedder_not_ready` is recorded by neither, so it is not a difference); (11) routing-vector reuse (Q1); (12) routing `search_url` (cosmetic, inert); (13) absent embedder cache is a warning log on REST and a silent fallback on MCP; (14) query-validation and multi-collection no-rerank messages (REST framework 422 list, MCP fixed `invalid explain request` or its own text; both reject `rerank` false with several collections; only the generic `invalid explain request` is an MCP change); (15) `top_k` below 1 text (not an MCP change: MCP already answers the service's string); (16) the `graph_disabled` text (REST adds `in server config`); (17) the `scope_filter` with `graph_mode` text (MCP's is longer); (18) the `graph_mode` with `collections` text (MCP adds `(collections parameter)`); (19) the whitespace collection-name text (MCP `collection names must not be whitespace`, REST `... empty or whitespace`); (20) a response that fails its own schema (REST plain-text 500, [140_error_handling_strategy.md](../../Architecture/140_error_handling_strategy.md) line 118; MCP `schema_validation_error` with a fixed text, [mcp.py](../../../archon_search/server/mcp.py) lines 928 and 1059); (21) an invalid `graph_mode` value (REST framework 422 list; MCP code `invalid_graph_mode` with `graph_mode must be one of [...]`, mcp.py line 799); texts (16)-(19) are mcp.py lines 807, 816, 840 and 858 against [routes_explain.py](../../../archon_search/server/routes_explain.py) lines 525, 518, 532 and 335, and the MCP text of (14) and (15) is `invalid explain request` (mcp.py line 936). The brief's count cannot be reproduced and does not need to be (Q6, closed): the plan treats the full inventory as the [BREAKING.md](../../../BREAKING.md) checklist (Q22): each difference is either converged (it sits under one of the eleven MCP entries or the one REST entry) or kept on purpose; (11) to (13) are not visible on the wire, and (20) and (21) are each interface's own error format, kept (MCP answers `schema_validation_error` and `invalid_graph_mode`, REST its plain 500 and its framework 422 list).
- **"Nine MCP changes" are not all exact, and not the whole list.** Eight are confirmed; the metadata-store change is partial (the MCP fan-out path already answers `metadata_store_error`, so only the single and routed paths change, and an invalid pinned name joins them, Q4). Two more entries are needed to meet the brief's own acceptance rule (every changed MCP behaviour has an entry): the error texts (differences 14 and 16-19; difference 15, `top_k` below 1, is not an MCP change because MCP already answers the service's `top_k must be at least 1` ([mcp.py](../../../archon_search/server/mcp.py) line 792), and the no-rerank half of difference 14 is the same string on both: the four rules `graph_disabled`, `scope_filter` with `graph_mode`, `graph_mode` with `collections` and whitespace collection names, plus MCP's generic `invalid explain request`, [mcp.py](../../../archon_search/server/mcp.py) line 936, which becomes the failing rule's own text; MCP's `graph_mode must be one of [...]` text, line 799, is already the service's string and does not change), and error telemetry (a fan-out metadata failure and a fan-out timeout, which MCP never recorded, the `timeout` status, and `embedder_not_ready`, which neither interface recorded; MCP's fan-out already records an unexpected and a stage failure). That makes eleven MCP entries, plus one REST telemetry-only entry (Q8). Two items of the earlier inventory are not extra changes: the dropped name echo is part of the brief's not-found text change, and `embedder_not_ready` on the fan-out path cannot occur (Q5, withdrawn). Resolved by the brief's own acceptance rule (Q22).
- **"REST is unchanged" holds once four behaviours are decided (Q5 is withdrawn, so three are live), with one qualification.** Reusing the search steps unmodified would have changed REST in four places; each is decided in this revision: (a) an invalid collection name on REST `/explain` is `503` today (the store raises `ValueError`, REST reports it as a store outage; [BREAKING.md](../../../BREAKING.md) line 387 says "still `503` for an invalid `collection`") and stays `503`, because explain's lookup skips the name check that `search` runs first (Q4); (b) `EmbedderNotReadyError` "inside the route's try block" cannot occur: the cache call sits before the try ([routes_explain.py](../../../archon_search/server/routes_explain.py) lines 708 and 713) and the fan-out branch uses the global embedder, never the cache (Q5, withdrawn); (c) a fan-out timeout is recorded `internal_error`/`other` today and is now recorded `timeout` (Q8); (d) a failure to load the collection's embedder is a plain-text 500 on REST today and stays one, through the sixth kind (Q11). The qualification: REST's telemetry changes for (c) and for two newly recorded failures (`embedder_not_ready` and an embedder-load failure), listed in [BREAKING.md](../../../BREAKING.md) as one telemetry-only entry; no status code, body or header changes.
- **"Steps shared with `search` are reused" is partly false for the embedder step.** The search step bounds the cache wait at 0.5 s and degrades to keyword-only; explain must have no search budget and never degrade (its cache call returns a lazy embedder at once and the first embed loads the weights with no bound; a call that waits for another call's `make_embedder` gives up after the cache's own 120 s), and HyDE must run with `embedder_warm=True`. Reality: explain needs its own variant of that step, and the stage-timing helper, the ACL-gate builder, the success recorder, the lookup and the failure log need a changed shape or an argument (six variants in all, C3). No question; recorded in What changes.
- **The brief's "CLI `_echo_notes` reads `expansion_warning`" is true, and also prints excluded collections on stderr**, so reusing it would print them twice next to the stdout section; the command renders its own notes (C7). No question.
- **The brief cites roadmap D5 for "REST is the reference"; that decision is D10** ([roadmap.md](./roadmap.md) line 42). D5 (line 37) is only about conflicting defaults and limits. This plan cites D10; the brief is amended at close-out (Documentation update). No question.
- **The brief rejects `graph_mode` "with several collections"; the code rejects it with any `collections` list, one name included.** REST ([routes_explain.py](../../../archon_search/server/routes_explain.py) line 530) and MCP ([mcp.py](../../../archon_search/server/mcp.py) line 838) both test `collections is not None`, so a one-name list is rejected too; the plan keeps the code's rule (S18, C2 rule 12) and the brief is amended at close-out. No question.

---

## Contracts / seams

Boundaries where roles must agree. **Logical, not code.** Changing one requires team agreement. **Tooling used: TypeSpec 1.17.0.** The internal seams (C1-C4, C9), the MCP tool seam (C6: JSON-RPC tool calls, not REST routes, so no OpenAPI, as in [01_search-c6-mcp-search-tool.tsp](./01_search-c6-mcp-search-tool.tsp)), the CLI seams (C7, C8) and the parity check (C10) are core-construct `.tsp` files beside this plan, each compiled clean with `tsp compile <file> --no-emit`. The one HTTP seam, REST `POST /explain` (C5), is a TypeSpec HTTP service in `api-contracts/` with an emitted `.openapi.yaml` (compiled clean with the `@typespec/openapi3` emitter). C5 changes nothing on the wire: it is a standing contract for the route the CLI consumes, like [01_search-c7-openai-shim-search.tsp](./api-contracts/01_search-c7-openai-shim-search.tsp) was for the shim; the two OpenAPI snapshots stay the frozen reference.

**C1 — Explain command, outcome and service**  *(Interface Adapters ↔ Use Cases)* — [03_explain-c1-explain-service.tsp](./03_explain-c1-explain-service.tsp)
One operation: the service takes a command and a resolved caller and returns an outcome. The command carries REST's nine field names (no `filters`, `include_metadata` or `acl_context`); neither `collection` nor `collections` is valid and means routing; `top_k` defaults to 5, never `top_k_return`. The outcome carries the ranked results each with a service-built `acl_gate`, the near-misses as raw candidates, a typed routing record built once, `collection`, `embedding_model` (never empty), the derived `hyde_*`, `rag_fusion_*` and `graph_*` fields, and `stage_timings_ms` when enabled. Failures are `ServiceError` only.

**C2 — ServiceError kinds and the explain normaliser**  *(Use Cases, read by every adapter's error table)* — [03_explain-c2-service-error-and-normaliser.tsp](./03_explain-c2-service-error-and-normaliser.tsp)
Six new kinds beside the existing twelve (explain failed, explain stage failed, embedder load failed, routing unavailable, graph mode with a `collections` list, no collections available), each with its wire code, detail and REST status; the validation order (REST's effective order: request-model field rules, then model rules, then handler-body rules); the mapping of pipeline exceptions to kinds. MCP shows `detail` and `code`; REST maps kind to status in its own table; both exhaustive REST tables gain the rows. `embedder_load_failed` keeps REST's plain-text 500 for an embedder-load failure (S27) without a JSON body.

**C3 — Shared steps and the explain variants**  *(Use Cases internal; Use Cases ↔ core)* — [03_explain-c3-shared-steps-and-embedder-wait.tsp](./03_explain-c3-shared-steps-and-embedder-wait.tsp)
Which steps move out of `SearchService` unchanged, which change shape (the timing helper returns the timings), and which have an explain variant (the embedder step with no search budget and no keyword-only degrade, with HyDE run with `embedder_warm`; a lookup without the name pre-check; a failure log with explain's own event texts; an ACL-gate builder from a scored candidate; a success recorder with explain's own factory; with the timing helper, six steps in all); the routing step; the unchanged `SearchPipeline.explain` call and the validation the service owes it.

**C4 — Explain telemetry**  *(Use Cases ↔ telemetry writer)* — [03_explain-c4-telemetry.tsp](./03_explain-c4-telemetry.tsp)
Label `explain`, one record per outcome in the service, no query, `collection` empty for a fan-out; the outcome per kind (decided in Q8: a fan-out timeout is `timeout`; `embedder_not_ready` and `embedder_load_failed` are recorded as `internal_error`).

**C5 — REST `POST /explain`**  *(client ↔ server; the seam the CLI uses; unchanged)* — [03_explain-c5-rest-explain.tsp](./api-contracts/03_explain-c5-rest-explain.tsp), [03_explain-c5-rest-explain.openapi.yaml](./api-contracts/03_explain-c5-rest-explain.openapi.yaml)
The existing request and response models and the status map: 200; 400 coded `invalid_scope_filter`; 404 (`collection not found`, `no collections available`); 422 in three body shapes; 500 JSON (`<stage> error: <Type>` or `explain failed`) and a plain-text 500 (`Internal Server Error`, the body Starlette sends today; the `embedder_load_failed` kind; its own `text/plain` error model in the `.tsp`) for an embedder-load failure other than not-ready; 503 always with a `code`, and `Retry-After` only for `embedder_not_ready`; 504 for a fan-out timeout. The emitted YAML is a logical rendering, not a replacement for the snapshots.

**C6 — MCP `explain` tool**  *(client ↔ server over MCP)* — [03_explain-c6-mcp-explain-tool.tsp](./03_explain-c6-mcp-explain-tool.tsp)
Same nine arguments, response equal to REST's body (nulls kept, `stage_timings_ms` omitted when absent), errors as `{error, code}` with the six kept codes; the convergence rules that become [BREAKING.md](../../../BREAKING.md) entries.

**C7 — CLI `explain`**  *(Presentation ↔ REST over HTTP)* — [03_explain-c7-cli-explain.tsp](./03_explain-c7-cli-explain.tsp)
Options, request-body building (none/one/several `--collection`), human output (results with indented breakdown, routing, near-miss and excluded sections), `--json`, exit code 1 for every failure.

**C8 — CLI wait notice and request timeout**  *(Presentation internal; `constants.py`)* — [03_explain-c8-cli-wait-notice.tsp](./03_explain-c8-cli-wait-notice.tsp)
A shared context-manager helper in `_helpers.py` that prints one stderr line after about 5 s and is cancelled on every exit path; the ~155 s timeout constant, derived from `EMBED_WAIT_SECONDS`, `SEARCH_TIMEOUT_SECONDS` and a named 5 s margin (the brief's patience limit, not a server bound), with its pin test (the margin and the 155 s value); the read-timeout message (formatted from the constant) and its exit code.

**C9 — Shared explain wire-schema module**  *(Interface Adapters ↔ Interface Adapters)* — [03_explain-c9-shared-explain-schemas.tsp](./03_explain-c9-shared-explain-schemas.tsp)
The models and constants that leave `routes_explain.py` (names, docstrings, field order and defaults unchanged, no re-export; the pipeline-candidate constructors `from_pipeline_result` and `from_candidate` do not move verbatim, they become the one render, and the request model's validators call the service normaliser rules so the texts live once), and the one render from the service outcome that REST and MCP both call.

**C10 — Field-level parity for explain**  *(test-side)* — [03_explain-c10-field-parity.tsp](./03_explain-c10-field-parity.tsp)
A third surface set and mapping tables: nine request fields across the service command, REST, MCP and the CLI; response leaves across the outcome, REST and MCP with waivers for the service-only leaves.

---

## Data

_Skipped: this slice changes no table, field, relationship or migration. Persistence is LanceDB (an embedded vector store, not a relational schema): explain only reads chunk tables and the `_archon_collection_meta` table through [store.py](../../../archon_search/store.py) and writes one telemetry JSONL entry. `STORE_SCHEMA_VERSION` is not bumped, no `MigrationSpec` is added, and the `TelemetryEntry` model in [entry.py](../../../archon_search/telemetry/entry.py) gains no field (`EndpointKind.explain` and `from_explain_result` already exist). The explain wire models are contract boundaries, covered by C5 and C9._

---

## Scenarios #tester-role

Behavioural only — step-level detail is produced by the tasks below. Covers happy, unhappy, edge and non-functional paths for the service, REST, MCP, CLI and the release. "Every interface" means REST, MCP and the CLI (through REST).

| id | Scenario (Given / When / Then) |
|----|--------------------------------|
| **S1** | **Given** one running server and a seeded collection, and the warm-up already done · **When** the same query with the same `top_k` goes through REST, MCP and `archon-search explain --json` · **Then** results, breakdowns, near-misses and every derived field agree (scores within tolerance, `stage_timings_ms` compared by shape only), because one `ExplainService.explain` produced them |
| **S2** | **Given** two collections and no `--collection` / no `collection` argument · **When** explain runs on every interface · **Then** `routing` is present with the chosen collection, the threshold, `chosen_below_threshold` and every candidate with its centroid score (nullable), `collection` names the chosen one and `embedding_model` is that collection's |
| **S3** | **Given** several collections · **When** explain runs on every interface · **Then** `collection` is empty, `routing` is null, `embedding_model` is the configured model (never empty, MCP included), and with stage timings enabled `stage_timings_ms` is present on all three (new for MCP) |
| **S4** | **Given** `top_k` 1 on a collection with more candidates · **When** explain runs · **Then** the cut candidates come back in `near_misses` with their breakdown, never with `text` or `acl_gate` |
| **S5** | **Given** a fan-out where one name is unknown or its embedding model differs from the chosen one · **When** explain runs on every interface · **Then** the unusable name is in `excluded_collections` with its reason (`not_found` or `embedding_model_mismatch`) and the others are served; if every name is unknown the call is a 404 |
| **S6** | **Given** every name of a fan-out unknown · **When** explain runs · **Then** REST answers 404 `collection not found`, MCP `not_found` with the same text, the CLI `Error:` and exit 1, and nothing is echoed |
| **S7** | **Given** one pinned collection that does not exist, or lives in another namespace · **When** explain runs · **Then** every interface answers `collection not found` (MCP no longer echoes `Collection 'x' not found`) |
| **S8** | **Given** a caller whose namespace holds no collection and no collection pinned · **When** explain runs · **Then** REST answers 404 `no collections available` and MCP `not_found` with the same text |
| **S9** | **Given** the collection metadata lookup fails on the pinned or routed path · **When** explain runs · **Then** REST answers 503 `metadata_store_error` without `Retry-After` and MCP answers `metadata_store_error` (was `internal_error`) |
| **S10** | **Given** routing cannot complete (the router or the query embedding fails) · **When** explain runs · **Then** REST answers 503 with code `service_unavailable` and no `Retry-After`, and MCP answers `service_unavailable` (was `internal_error`) |
| **S11** | **Given** an invalid pinned collection name such as `bad name!` · **When** explain runs · **Then** REST keeps answering 503 `metadata_store_error` ([BREAKING.md](../../../BREAKING.md) line 387: explain stays 503) and MCP answers `metadata_store_error` (was `internal_error`); the CLI prints `Error:` and exits 1; explain's lookup does not run the name check that `search` runs, so no interface answers 404 (Q4) |
| **S12** | **Given** a blank or whitespace-only query, on a single, routed or fan-out call · **When** explain runs · **Then** every interface rejects it (REST with the framework 422 list; MCP `validation_error` with the failing rule's own fixed text, no longer the generic `invalid explain request`, and now also on fan-out; the CLI prints the text and exits 1), the query is stripped first, and MCP never echoes it |
| **S13** | **Given** several collections and `rerank` false (`--no-rerank`) · **When** explain runs · **Then** the service rejects it as a validation error on every interface with the text `reranking cannot be disabled for multi-collection search in v1`, before the pipeline is called |
| **S14** | **Given** duplicate collection names, a blank name, an empty `collections` list, or `collection` together with `collections` · **When** explain runs · **Then** duplicates are removed keeping order and the others are validation errors on every interface |
| **S15** | **Given** `top_k` below 1, `top_k` above `top_k_max`, or more collections than `max_fanout` · **When** explain runs · **Then** the texts are the shared ones (`top_k must be at least 1`, `top_k_exceeded_detail`, `fanout_exceeded_detail`): REST 422 (a plain detail for the operator limits, the framework list for `top_k` below 1), MCP `validation_error`, the CLI `Error:` and exit 1; the CLI hard-codes no range |
| **S16** | **Given** a request that breaks several rules at once (for example a blank query with `graph_mode` while `[graph]` is disabled) · **When** explain runs · **Then** the first failing rule in the documented order (C2) wins on every interface (here the query rule), so MCP's old order no longer applies; REST's own framework 422 list still names every failing field rule at once |
| **S17** | **Given** a `scope_filter` with invalid syntax · **When** explain runs · **Then** REST answers 400 `{"detail": {"code": "invalid_scope_filter", ...}}`, MCP `invalid_scope_filter`, the CLI `Error:` and exit 1 |
| **S18** | **Given** `graph_mode` with `scope_filter`, with an unknown value, with `[graph]` disabled, or with a `collections` list (one name included) in any mode · **When** explain runs · **Then** the service rejects it with the kinds `scope_filter_graph_mode_incompatible`, `invalid_graph_mode`, `graph_disabled` and `graph_mode_multi_collection_unsupported`; MCP keeps those four codes, keeps its `invalid_graph_mode` text (already the service's string) and takes REST's texts for the other three (`graph_disabled` gains `in server config`, the `scope_filter` text and the `collections` text become REST's shorter ones); REST answers 422 with its plain texts (an unknown value stays the framework 422 list), and `graph_mode_multi_collection_unsupported` is no longer a code only MCP knows |
| **S19** | **Given** `graph_mode` on a collection whose communities are not built · **When** explain runs · **Then** every interface answers `graph_communities_not_built` with the text rendered from the typed collection, identical to today's text; REST keeps its 422 coded body; no telemetry is recorded |
| **S20** | **Given** `graph_mode` with built communities, and `graph_mode` with `hyde` · **When** explain runs · **Then** `graph_mode_applied` and `ppr_entities_matched` are set, results carry `graph_provenance`, HyDE is suppressed and RAG Fusion bypassed, on every interface |
| **S21** | **Given** `hyde` true with a working generator, with a failing generator, and with RAG Fusion · **When** explain runs · **Then** `hyde_applied` and the `rag_fusion_*` fields (`applied`, `queries_used`, `attempted`, `failure_reason`, `sub_queries`) agree on every interface; HyDE is bounded by its 30 s cap; a failure while resolving HyDE is the `explain failed` answer, not `search failed` |
| **S22** | **Given** a cold embedder whose weights take longer than the old 0.5 s warm-up bound to load (they load on the first embed), and separately an app with no embedder cache on `app.state` · **When** explain runs · **Then** the call waits (no 30 s budget, no keyword-only degrade, HyDE runs with `embedder_warm`) and answers with the full trace; with no embedder cache every interface uses the global embedder and the service logs one warning (REST warns today and MCP falls back silently, difference 13; the one behaviour is the warning, a log-only change with no BREAKING entry) |
| **S23** | **Given** the embedder cache raises `EmbedderNotReadyError` (a call that has waited 120 s for another call's `make_embedder` on the pinned or routed path, which is rare because that build loads no weights; a fan-out never uses the cache) · **When** explain runs · **Then** REST answers 503 with `Retry-After: 30` and code `embedder_not_ready`, MCP answers `embedder_not_ready`, the CLI prints `Error: ... (retry after 30s)` and exits 1, and the failure is recorded in telemetry on REST and MCP (new, S29) |
| **S24** | *Withdrawn (Q5): the case cannot occur.* `EmbedderNotReadyError` comes only from the embedder cache; REST calls the cache before its try block and the fan-out path never uses it, so no point exists where it is treated as an unexpected failure. S23 covers every real path; the ID stays so the numbering is stable |
| **S25** | **Given** a fan-out that exceeds its timeout · **When** explain runs · **Then** REST answers 504 `{"detail": "Search timed out"}` and MCP answers `timeout` with `search timed out`, and the CLI prints `Error:` with that text and exits 1; a single-collection explain has no search budget and cannot answer 504 |
| **S26** | **Given** a pipeline stage fails (store or reranker) · **When** explain runs · **Then** REST answers a JSON 500 `<stage> error: <ExceptionType>` and MCP `internal_error` with the same text; the original exception and the query never reach the wire |
| **S27** | **Given** an unexpected failure in the service or the pipeline, and separately a failure to load the collection's embedder for a reason other than not-ready · **When** explain runs · **Then** for the first, REST answers a JSON 500 `explain failed` and MCP `internal_error` `explain failed`; for the second, REST keeps today's plain-text 500 `Internal Server Error` (the service raises the `embedder_load_failed` kind and REST's table renders it as plain text, as `search` renders its `internal` kind) and MCP answers `internal_error` `explain failed` as today; the cause is logged, never put on the wire; the CLI prints a clear `Error:` message for either REST shape and exits 1 (S42) |
| **S28** | **Given** telemetry enabled · **When** a successful explain runs on every interface, single, routed or fan-out · **Then** exactly one entry with the label `explain` is written per call, with the collection (empty for a fan-out) and the result count, with no query and no doc ids; a telemetry writer failure never aborts the response |
| **S29** | **Given** telemetry enabled · **When** a call fails with a fan-out timeout, an unexpected failure, a stage failure, a routing failure, a metadata-store failure, `embedder_not_ready` or an embedder-load failure · **Then** one entry is recorded per call: status `timeout` for the fan-out timeout (REST recorded `internal_error` before), `internal_error` for the others (`embedder_not_ready` and the embedder-load failure are new on REST; MCP also starts recording a fan-out metadata failure, a fan-out timeout and `embedder_not_ready`, while its fan-out already recorded an unexpected and a stage failure); a validation error, a not-found and a communities-not-built are never recorded, and no entry holds the query |
| **S30** | **Given** `[observability].stage_timings_enabled` on, then off · **When** explain runs on a single, routed and fan-out call · **Then** `stage_timings_ms` covers the whole flow (lookup, routing, embedder load, pipeline) with HyDE paused and is present on all three paths and interfaces; with the feature off the key is omitted from the body |
| **S31** | **Given** results from chunks with stored ACL provenance, including an unrecognised source · **When** explain runs · **Then** each top-level result carries `acl_gate` (the source null when unrecognised), near-misses never do, and routing and lookups see only the caller's namespace |
| **S32** | **Given** an MCP app built without a config · **When** the `explain` tool is called · **Then** it answers the fixed `explain failed` with `internal_error` and logs, and no `default_collection` fallback or default config is used |
| **S33** | **Given** an MCP call with no resolvable identity · **When** the `explain` tool is called · **Then** it is refused before any service is built (fail closed, ADR 17), as `search` is |
| **S34** | **Given** each MCP failure the brief keeps · **When** the `explain` tool is called · **Then** the codes `invalid_graph_mode`, `graph_disabled`, `scope_filter_graph_mode_incompatible`, `graph_mode_multi_collection_unsupported`, `timeout` and `embedder_not_ready` are unchanged, a rejected query is never echoed, and a response that fails its own schema still answers `schema_validation_error` on MCP (REST answers its plain-text 500, as today) |
| **S35** | **Given** `rerank` false on a single collection · **When** explain runs · **Then** `rerank` is echoed false, every `reranker_score` is null and `score` is the fusion score, as today |
| **S36** | **Given** a client that disconnects while explain runs (REST and MCP, with HyDE in flight) · **When** the connection closes · **Then** the server cancels the provider call, as before the refactor |
| **S37** | **Given** the CLI · **When** `explain` runs with no `--collection`, one, or several, with and without `--top-k`, `--no-rerank`, `--hyde`, `--rag-fusion`, `--graph-mode` and `--scope-filter` · **Then** the request body has neither collection key, `collection`, or `collections` respectively, `top_k` only when given, `rerank: false` only with the flag, the flags only when set, and no range is checked in the CLI |
| **S38** | **Given** a response with results, near-misses, a routing block and excluded collections · **When** the CLI prints it in human mode · **Then** each result prints as `search` prints it with its breakdown indented below (null parts shown by one convention), followed by routing, near-miss and excluded-collection sections, the RAG Fusion failure reason and the applied flags, with control characters cleaned; with no results it prints `No results found.` and the sections still print; `acl_gate`, graph provenance and stage timings are `--json` only |
| **S39** | **Given** `--json` · **When** the CLI runs · **Then** stdout holds exactly the REST body in the repo's JSON format (indent 2, sorted keys), and the wait notice and any note go to stderr |
| **S40** | **Given** a server that has not answered after about 5 s · **When** the CLI waits · **Then** it prints one stderr line `Still working. Explain can take 2 minutes or more on a cold start.` and keeps waiting; a fast answer prints no notice; the notice never appears after the call has ended, on any exit path |
| **S41** | **Given** no answer after about 155 s · **When** the CLI's read times out · **Then** it prints `No answer after 155 s. The server may still be loading models. Run again.` and exits 1, a connect timeout still means the server is not running, the message is formatted from the constant (120 + 30 + 5 = 155 s, derived from `EMBED_WAIT_SECONDS`, `SEARCH_TIMEOUT_SECONDS` and a named margin), and a test pins the 5 s margin and the resulting 155 s value, as [test_constants_cli_search_timeout.py](../../../tests/test_constants_cli_search_timeout.py) pins its real bounds; the sum is the brief's patience limit, not a server bound, and "Run again" is accurate because a retry joins the load still running on the server (S60) |
| **S42** | **Given** a server that is down, a missing API key, a REST error of each shape (422 list, coded 422, plain 422, coded 400, 404, 503 with `Retry-After`, 504 `Search timed out`, a JSON 500, and the plain-text 500 `Internal Server Error`, which is not JSON) or an unexpected response shape · **When** the CLI runs · **Then** it prints a clear stderr message and exits 1; `--api-url` and `--api-key` are honoured (the request goes to the given URL and carries the given key) |
| **S43** | **Given** the new CLI module · **When** the import-boundary and startup-latency guards run · **Then** it imports only `cli/_helpers`, `constants`, `click`, `httpx` and the standard library, loads no heavy dependency, is registered in `main.py` and calls the module-level `httpx.post` so the test bridge works |
| **S44** | **Given** the rewritten route and the moved models · **When** the OpenAPI snapshots are compared · **Then** both are byte-identical to today's (component names, field order, defaults, descriptions, `operationId`, the handler docstring as the operation description) and still equal each other |
| **S45** | **Given** the schemas and constants moved to the shared module · **When** the boundary guard runs · **Then** `mcp.py` no longer imports `routes_explain` and that allowlist entry is deleted (the entries for `routes_export` and `routes_collections` stay, so the count comment goes from eight to seven), no re-export remains in `routes_explain.py`, and every importer in code and tests is re-pointed |
| **S46** | **Given** the parity registry · **When** its guard runs · **Then** the Explain row has the service method set and claims `POST /explain`, MCP `explain` and the CLI `explain` identifier with the `pending S3` waiver removed |
| **S47** | **Given** the field-level parity check with its third surface set · **When** it runs · **Then** the nine request fields map across the command, REST, MCP and the CLI with no unexplained waiver, and the response leaves of the outcome, REST and MCP match, with a reasoned waiver for each service-only leaf |
| **S48** | **Given** the adapter-thinness test extended to explain · **When** it runs · **Then** `routes_explain.py` and the MCP `explain` tool body import none of the forbidden service modules and call no helper that does |
| **S49** | **Given** the no-`str(exc)` guard · **When** it runs · **Then** the five explain exemptions are deleted, no stale entry remains, and the service puts no exception text on the wire |
| **S50** | **Given** the tests that pin MCP-only explain behaviour · **When** the slice lands · **Then** each is rewritten against the new behaviour, not re-pinned (the developer's checklist; characterization tests written first) |
| **S51** | **Given** the extraction of the shared steps · **When** the S1 and S2 suites run · **Then** `search` and `search_with_context` behave exactly as before, and `ExplainService` calls the shared lookup, HyDE and failure-mapping steps instead of copies |
| **S52** | **Given** a routed call with HyDE off, no `graph_mode` and the chosen collection on the configured model · **When** explain runs · **Then** the query is embedded once and the routing vector is passed to the pipeline as `query_vector` (it is embedded twice when HyDE produced a vector, `graph_mode` is set or the chosen collection is on another model), the same on every interface, and the results equal those of the embed-twice path (Q1) |
| **S53** | **Given** `top_k` omitted · **When** explain runs on every interface · **Then** five results at most are returned (the explain default, not `top_k_return`) and the CLI sends no `top_k` key |
| **S54** | **Given** a model-level REST 422 (both `collection` and `collections`) · **When** explain runs · **Then** REST's body is unchanged, including its echo of the query in `input` (left to roadmap X1) |
| **S55** | **Given** a freshly restarted server and a real terminal · **When** `archon-search explain` runs immediately, and again against a hung server · **Then** the notice appears after about 5 s and the answer arrives; against the hung server the stop message and exit 1 appear after about 155 s |
| **S56** | **Given** `BREAKING.md` and the migration index · **When** reviewed against the full inventory of changed MCP behaviour (the brief's nine plus the error texts, differences 14 and 16-19, and the error telemetry, eleven in all, Q22) and the one REST telemetry change of Q8 (a fan-out timeout recorded `timeout`; `embedder_not_ready` and an embedder-load failure now recorded) · **Then** every change has an entry and an index row, the "explain is unchanged" lines that turn false are annotated, and the `metadata_store_error` entry says plainly that an invalid collection name now answers a code agents are told to retry (Q4) |
| **S57** | **Given** the docs on the Documentation update list and the CLI section of the explain page · **When** reviewed with stale-claim searches · **Then** none says explain has no CLI command, that MCP records no fan-out telemetry, or that the route module owns the schemas |
| **S58** | **Given** the finished change · **When** the default suite, `uvx ruff@0.17.3 check .` and the 85% coverage gate run · **Then** all pass with no warnings |
| **S59** | **Given** terminal output, JSON piped to a processor and a real MCP agent · **When** a person reads the CLI text, pipes the `--json` output to `jq`, and an agent calls `explain` · **Then** the text is readable, the JSON parses, and the agent uses the now-filled `embedding_model` and `stage_timings_ms` |
| **S60** | **Given** the CLI has stopped waiting at its ~155 s limit (or the user pressed Ctrl-C) while the server is still working on an explain call · **When** the connection closes · **Then** the server cancels the waiting request and logs the INFO line `client disconnected from POST /explain: cancelling the request`, as S36 does for other REST and MCP clients; the thread that loads the model weights cannot be cancelled and keeps running, so running the command again joins that load instead of restarting it, and no work is wasted |

---

## Frontend — Presentation (CLI) #frontend-role

**Scope:** the terminal surface only: the new `explain` command in its own module, its registration, and the shared wait-notice helper. The CLI is an HTTP client of [routes_explain.py](../../../archon_search/server/routes_explain.py): it reads dict keys of the REST body, never the server types. Models after [search_with_context.py](../../../archon_search/cli/search_with_context.py) and [search.py](../../../archon_search/cli/search.py).
**Owns layer:** Presentation.

**Done when**

- [ ] `archon-search explain "<query>"` posts to `POST /explain`; no `--collection` sends neither key, one sends `collection`, several send `collections`; `--top-k`, `--no-rerank`, `--hyde`, `--rag-fusion`, `--graph-mode` and `--scope-filter` are sent only when given; the CLI checks no range — S37, S53
- [ ] Human output prints each result as `search` does with its score breakdown indented below, then routing, near-miss and excluded-collection sections, the RAG Fusion failure reason and the applied flags; no results prints `No results found.` with the sections still printed; every server string printed is cleaned; the shared note printer is not used — S38
- [ ] `--json` prints the REST body in the repo's format with stdout otherwise clean — S39
- [ ] The wait-notice helper in [_helpers.py](../../../archon_search/cli/_helpers.py) prints one stderr line after about 5 s, is cancelled on every exit path, and the delay is a named, monkeypatchable constant — S40
- [ ] The request timeout is a named constant in [constants.py](../../../archon_search/constants.py) derived from `EMBED_WAIT_SECONDS`, `SEARCH_TIMEOUT_SECONDS` and a named 5 s margin (155 s) and passed as a plain float like the other commands, with a pin test that fixes the 5 s margin and the resulting 155 s value (as the sibling `test_constants_cli_search_timeout.py` pins real bounds, so the test cannot pass on any positive margin); a read timeout prints the stop message (formatted from the constant) and exits 1, while a connect timeout still means the server is not running — S41
- [ ] Connection failure, missing key, every REST error shape (the 503 shows `(retry after 30s)`) and an unexpected response shape print a clear stderr message and exit 1; `--api-url` and `--api-key` are honoured — S42
- [ ] The new module imports only `cli/_helpers`, `constants` and third-party and standard modules, stays import-light, calls the module-level `httpx.post`, and is registered in [main.py](../../../archon_search/cli/main.py) — S43
- [ ] Every request field of the command has a CLI option or a recorded mapping (the registry row and the field-level check that read the options are Backend's); the `--no-rerank` option maps to the `rerank` row with `cli_option: "--no-rerank"`, which the check accepts without a waiver (Q15) — S47

---

## Backend — Entities · Use Cases · Adapters · Frameworks #backend-role

**Scope:** everything non-CLI. Writes both unit and integration tests for its tasks.

- **Service:** `ExplainService.explain`, `ExplainCommand` and `ExplainOutcome` in `services/`, with their own normaliser (REST's effective order; neither collection nor collections allowed; `graph_mode` rejected with a `collections` list, one name included). The private steps of `SearchService` ([search_service.py](../../../archon_search/services/search_service.py): `_lookup_collection`, `_map_failures`, `_resolve_hyde`, `_report_failure`, `_log_failure`, `_enqueue`, `_elapsed_ms`, `_log_stage_timings`, the stage-timing wrapper) are extracted to a shared services module and called by both services, without changing `search` or `search_with_context`. Not reusable as they are, and given explain variants: `_select_embedder` (0.5 s bound and keyword-only degrade; explain has no search budget and never degrades (its cache call returns a lazy embedder at once, the first embed loads the weights with no bound, and a call that waits for another call's `make_embedder` gives up after the cache's own 120 s), HyDE with `embedder_warm=True`; a load failure other than not-ready becomes the `embedder_load_failed` kind), `_lookup_collection` (explain skips the collection-name pre-check, so an invalid name stays a metadata-store failure, Q4), `_log_failure` (the event text comes from the caller: explain keeps REST's `explain failed for ...` lines, Q7), the stage-timing wrapper (returns the timings; the recorder spans the whole flow), `_build_acl_gate` (takes a search hit; explain builds it from a scored candidate for results only) and `_record_success` (explain uses its own factory, no doc ids) (C1, C3, C4).
- **Routing step:** collection listing, query embedding and `MultiCollectionRouter.rank_with_scores` move into the service from both adapters; it uses the public `global_embedder` only; the routing record is a typed service value; routing failure is a kind, an empty namespace is a kind (C1, C2, C3).
- **Errors:** [service_error.py](../../../archon_search/services/service_error.py) gains six kinds (`explain_failed`, `explain_stage_failed`, `embedder_load_failed`, `routing_unavailable`, `graph_mode_multi_collection_unsupported`, `no_collections_available`) with their codes, details and telemetry; `EXPLAIN_FAILED_DETAIL`, `ROUTING_UNAVAILABLE_DETAIL` and `ROUTING_UNAVAILABLE_CODE` move beside the existing constants; `GraphCommunitiesNotBuiltError` is rendered from its typed collection (identical text to `str(exc)`, verified in [pipeline.py](../../../archon_search/pipeline.py) lines 227-234); the failure mapping never catches `BaseException`. [routes_search.py](../../../archon_search/server/routes_search.py) and [routes_search_with_context.py](../../../archon_search/server/routes_search_with_context.py) end their tables with `assert_never`, so each gains a row per new kind; `routes_openai_shim.py`'s `case _` stays; [test_service_error.py](../../../tests/services/test_service_error.py) pins the closed set, the fixed-detail lists and the constants (its adapter-source scan lists `routes_explain.py` and `schemas.py`) and gains the six kinds (C2).
- **Schemas:** the explain request and response models and `_final_score` move to [schemas.py](../../../archon_search/server/schemas.py) with names, docstrings, field order and defaults unchanged and no re-export; their importers in `routes_explain.py`, `mcp.py` and the tests are re-pointed. The constructors tied to the pipeline candidate (`ExplainResponse.from_pipeline_result`, the result and near-miss constructors) do not move verbatim: they become one render from the service outcome, and the request model's validators call the service normaliser rules so the texts live once. The stale docstring in [_diagnostics.py](../../../archon_search/_diagnostics.py) (lines 22-23), the `create_app` docstring of `mcp.py` (lines 525-526: `explain` without a config no longer falls back to `default_collection`), the comment at `mcp.py` line 247 (it mirrors explain's `invalid explain request`) and the comment above `_EXPLAIN_500_DESCRIPTION` in `routes_explain.py` (lines 83-85, which names the app-wide handler; the description string itself stays so both snapshots stay identical) are updated; the comment at [pipeline.py](../../../archon_search/pipeline.py) line 179 does not name `routes_explain` and stays (C9).
- **REST:** [routes_explain.py](../../../archon_search/server/routes_explain.py) becomes a thin adapter with its own `_error_response` table (`assert_never`), `_render_outcome` and `_call_normaliser`, written out and not imported (boundary rule 2); it keeps `explain_endpoint`'s name and docstring verbatim so both OpenAPI snapshots stay byte-identical, keeps its request model (framework 422 list, `extra="forbid"`), renders the `embedder_not_ready` kind with `Retry-After` through its table (the app-wide `EmbedderNotReadyError` handler in [app.py](../../../archon_search/server/app.py), lines 1509-1536, is deleted with its docstring and the imports only it uses (`EmbedderNotReadyError`, `EMBEDDER_NOT_READY_CODE`, `EMBEDDER_NOT_READY_DETAIL`, `RETRY_AFTER_SECONDS`, `JSONResponse`): every other caller of `EmbedderCache.get_or_load` handles the error itself, Q27), renders `embedder_load_failed` as the plain-text 500 it gets today, keeps 503 `metadata_store_error` for an invalid collection name (Q4) and records the new telemetry statuses of Q8; the `_SEARCH_TIMEOUT_SECONDS` alias is deleted (C5, C9).
- **MCP:** the `explain` tool in [mcp.py](../../../archon_search/server/mcp.py) is rewritten as an adapter on the lazily built service shared with `search`; identity first (fail closed); no config means the fixed `explain failed`; the tool's own validation, routing, embedder, HyDE, timings, telemetry and the `_SEARCH_TIMEOUT_SECONDS` alias are deleted, and with them the helpers only explain used: `_enqueue_internal_error` (line 257), `_resolve_embedder_by_model` (line 464), `_validate_scope_filter` (line 275) and its `_check_scope_filter` import (line 165); `_INVALID_EXPLAIN_RESPONSE_DETAIL` (line 250) stays, because the tool still answers the fixed `schema_validation_error` text when its response fails its own schema; the tool signature is unchanged; the imports from `routes_explain` go, and with the tool's `ExplainRequest` try block the generic `invalid explain request` text goes: the failing rule's own text replaces it (the texts entry), while its `graph_mode must be one of [...]` text is already the service's (C6).
- **Container and telemetry:** per-request and lazy builders in [container.py](../../../archon_search/services/container.py) ([test_container.py](../../../tests/services/test_container.py) updated); explain telemetry with the label `explain` is recorded once per outcome in the service (C4).
- **Guards:** [test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py) line 343 and its count comment, [test_no_wire_str_exc.py](../../../tests/test_no_wire_str_exc.py) lines 188-195 (five entries), the explain fixtures in [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py) (whole-module list gains `routes_explain.py`, scanned tools gain `explain`, the "other tool" fixtures switch to another tool) and the `_SEARCH_TIMEOUT_SECONDS` patches in [test_disconnect_cancels_provider_call_e2e.py](../../../tests/integration/test_disconnect_cancels_provider_call_e2e.py) lines 88-96; the kind-coverage test [test_routes_search_service_adapter.py](../../../tests/server/test_routes_search_service_adapter.py) line 157 (`{row[0] for row in _ERROR_TABLE} == set(ServiceErrorKind)`, so its table gains the six kinds) and the equivalent table in [test_routes_search_with_context.py](../../../tests/server/test_routes_search_with_context.py) line 176; the registry row in [registry.py](../../../tests/parity/registry.py) (`ExplainService.explain`, CLI claim) and a third field-parity set in [field_parity.py](../../../tests/parity/field_parity.py) with tables in [field_registry.py](../../../tests/parity/field_registry.py) (C10); [test_config.py](../../../tests/test_config.py) line 1442 (pins `EMBED_WAIT_SECONDS` equal to the cache's waiter bound) is relied on, not changed. Tests that pin behaviour or names this slice changes are rewritten, not re-pinned (the developer re-runs a grep over `tests/` and `archon_search/` for every name that leaves `routes_explain.py`: `from_pipeline_result`, `from_candidate`, `_final_score`, `EXPLAIN_FAILED_DETAIL`, `ROUTING_UNAVAILABLE_DETAIL`, `ROUTING_UNAVAILABLE_CODE` and the models `ExplainRequest`, `ExplainResponse`, `ExplainResult`, `ExplainNearMiss`, `ExplainScoreBreakdown`, `RoutingExplain`, `RoutingCandidate`, `RagFusionSubQueryResult`, `GraphProvenanceResponse`, `TraversalStepResponse`, plus the `_SEARCH_TIMEOUT_SECONDS` aliases on `routes_explain` and `mcp`; `_EXPLAIN_500_DESCRIPTION` stays in the route module): [test_no_internal_error_leak_rest.py](../../../tests/server/test_no_internal_error_leak_rest.py) lines 297-312 (an embedder-load failure answers the plain-text 500 and records no telemetry: the answer stays, one `internal_error` entry is now recorded) and its `EXPLAIN_FAILED_DETAIL` import (line 51); [test_no_internal_error_leak_mcp.py](../../../tests/server/test_no_internal_error_leak_mcp.py) lines 380-381 (patches `ExplainResponse.from_pipeline_result`, which no longer exists; the schema-failure case patches the shared render) and its `EXPLAIN_FAILED_DETAIL` import (line 73); [test_c1_bug_repros.py](../../../tests/test_c1_bug_repros.py) lines 876-921 and [test_embedder_not_ready_retry_after.py](../../../tests/server/test_embedder_not_ready_retry_after.py) lines 37-41 (they credit the explain 503 to the app-wide handler: the 503 now comes from the route's table, so their wording changes and their expectations hold); [test_mcp.py](../../../tests/test_mcp.py) lines 577, 710, 1471 and 1501 (the `mcp` alias patch and `from_pipeline_result` patches); [test_mcp_search_service.py](../../../tests/server/test_mcp_search_service.py) line 329 (its stale-alias guard sets `mcp_module._SEARCH_TIMEOUT_SECONDS`, which no longer exists, so the guard goes); [test_routes_explain.py](../../../tests/test_routes_explain.py) line 723 (patches the route's alias) and every test that calls `from_pipeline_result` or `from_candidate` ([tests/server/test_routes_explain.py](../../../tests/server/test_routes_explain.py), [test_routes_explain_schemas.py](../../../tests/server/test_routes_explain_schemas.py), [test_be1_shared_constants.py](../../../tests/server/test_be1_shared_constants.py) line 73, [test_be2_ppr_schemas.py](../../../tests/server/test_be2_ppr_schemas.py), [test_e1c_be2_explain_schema_graph_mode.py](../../../tests/test_e1c_be2_explain_schema_graph_mode.py), [test_e1c_be3_pipeline_explain_graph_mode.py](../../../tests/test_e1c_be3_pipeline_explain_graph_mode.py), [test_e2h_be7_ppr_explain.py](../../../tests/test_e2h_be7_ppr_explain.py)), which move to the shared render. The same grep also finds importers that only need re-pointing: [test_sanitized_wire_text_docs.py](../../../tests/test_sanitized_wire_text_docs.py) line 188 (`routes_explain.ROUTING_UNAVAILABLE_DETAIL`), [tests/server/test_routes_explain.py](../../../tests/server/test_routes_explain.py) lines 33-36 and [test_no_internal_error_leak_rest.py](../../../tests/server/test_no_internal_error_leak_rest.py) lines 50-53 (`ROUTING_UNAVAILABLE_*`), [test_e1c_be1_diagnostics_graph_provenance.py](../../../tests/test_e1c_be1_diagnostics_graph_provenance.py) line 23 (`TraversalStepResponse`, `GraphProvenanceResponse`), [test_e0c_be3_validation.py](../../../tests/integration/test_e0c_be3_validation.py) line 42 and [test_e1c_be4_routes_explain_wiring.py](../../../tests/test_e1c_be4_routes_explain_wiring.py) line 22 (`ExplainRequest`, `ExplainNearMiss`).
- **Tests and docs:** characterization tests first for the MCP behaviour that changes; the tests that pin it are rewritten, not re-pinned (notably [test_mcp_explain.py](../../../tests/server/test_mcp_explain.py), which builds the app without a config); [BREAKING.md](../../../BREAKING.md), the migration index rows and the docs on the Documentation update list.

**Owns layers:** Entities, Use Cases, Interface Adapters, Frameworks & Drivers.

**Done when**

- [ ] One service method owns the flow, shares its steps with `search` and `search_with_context` (which behave exactly as before), and REST and MCP render through one table each and one shared render; the old copies are deleted — S1, S51
- [ ] Pinned, routed and fan-out calls return the same trace and derived fields on REST and MCP, `embedding_model` never empty, `routing` typed and built once — S1, S2, S3, S4, S5, S35, S53
- [ ] Validation follows REST's effective order with the decided texts, and every failure is one kind with the REST body and the MCP code: not-found, no collections, metadata store, routing, validation, scope filter, the four graph-mode kinds, communities not built, embedder not ready, embedder load failure, timeout, stage failure and `explain failed` — S6, S7, S8, S9, S10, S12, S13, S14, S15, S16, S17, S18, S19, S23, S25, S26, S27, S34
- [ ] The REST-affecting decisions hold: an invalid collection name stays 503 `metadata_store_error` (Q4), an embedder-load failure keeps REST's plain-text 500, and REST's only change is telemetry: a fan-out timeout is recorded `timeout`, and `embedder_not_ready` and an embedder-load failure are recorded (Q8) — S11, S27, S29
- [ ] Explain waits for the embedder with no search budget and no keyword-only degrade, runs HyDE with `embedder_warm=True`, applies `graph_mode` as before (HyDE suppressed, RAG Fusion bypassed), and reuses the routing vector under the three conditions of Q1 identically on both adapters, pinned by a test that the results equal the embed-twice results — S20, S21, S22, S52
- [ ] `acl_gate` is built once per result and never for near-misses; the stage timings span the whole flow and are returned; telemetry is recorded once per outcome with the label `explain` and no query — S28, S29, S30, S31
- [ ] The MCP tool answers `explain failed` without a config, refuses a missing identity before building anything, keeps its six codes and never echoes a query; `get_http_request` stays a module attribute — S32, S33, S34
- [ ] REST is byte-identical on the wire: both OpenAPI snapshots unchanged and equal, the handler name and docstring kept, REST's 422 body untouched — S44, S54
- [ ] The disconnect path stays covered and its integration test is re-pointed after the aliases go — S36
- [ ] The app-wide `EmbedderNotReadyError` handler is deleted, and the explain 503 with `Retry-After: 30` and code `embedder_not_ready` still comes from the route's own table — S23
- [ ] The schemas and constants live in the shared home with no re-export, `mcp.py` no longer imports `routes_explain`, the boundary, no-`str(exc)`, thinness, registry and field-parity guards pass with the stale entries deleted, and the stale code text listed under Contradictions is fixed — S45, S46, S47, S48, S49
- [ ] Pinning tests are rewritten (gate); docs, [BREAKING.md](../../../BREAKING.md) and the migration rows are written (their review is a Tester manual check); the default suite, ruff and the coverage gate pass (gate) — S50, S56, S58

---

## Tester #tester-role

**Scope:** the tester owns **e2e and manual** tests plus the project close-out. **Unit and integration** tests belong to the implementing dev, in each implementation task's `Tests` block. Harness facts: the smoke lane ([tests/smoke](../../../tests/smoke/conftest.py)) spawns a real `archon-search serve` subprocess with real models and is local and pre-release only (not in PR CI, needs the model cache, one suite at a time); [test_four_interface_parity.py](../../../tests/smoke/test_four_interface_parity.py) is the template for REST, `fastmcp.Client` and CLI `--json` calls and the score tolerance, [test_search_with_context.py](../../../tests/smoke/test_search_with_context.py) for a module-scoped extra collection and nested scores, [test_cli_search.py](../../../tests/smoke/test_cli_search.py) for human output and exit codes, and [test_rest.py](../../../tests/smoke/test_rest.py) holds the only explain smoke test today (REST only). The smoke config does not enable stage timings, so `stage_timings_ms` is compared by shape only there; telemetry is not configured on the smoke server, so telemetry parity is integration-only. The 155 s timeout and the real cold-start notice are not automatable in real time: the timeout is proven by a patched `httpx.post` raising `ReadTimeout` plus a constant pin, and the notice by a patched delay constant, so only the look of the line on a real cold start is manual.

**Allocation** — each scenario at the cheapest level that proves it *(unit + integration are dev-written; e2e + manual are the tester's tasks)*

| Scenario | Cheapest level |
|----------|----------------|
| S12, S13, S14, S15, S16, S17, S18, S19, S26, S27, S32, S33, S34, S35, S53, S54 | unit |
| S37, S38, S39, S40, S41, S42, S43 | unit |
| S44, S45, S46, S47, S48, S49, S51 | unit |
| S3, S5, S6, S7, S8, S9, S10, S11, S20, S21, S22, S23, S25, S28, S29, S30, S31, S36, S52 | integration |
| S1, S2, S4 | e2e (local smoke lane: one query through REST, `fastmcp.Client` and the CLI `--json`, the CLI once in human mode as a subprocess, a second seeded collection for routing, `top_k` 1 for near-misses) |
| S55, S56, S57, S59, S60 | manual |
| S24 | withdrawn (Q5), no test |
| S50, S58 | gate, not a test: S50 is the developer's checklist of rewritten pinning tests, S58 the automated gates (default suite, ruff, coverage) |

**Done when**

- [ ] The cross-interface smoke run sends one query through REST, MCP and the CLI `--json` against a real server and the traces agree; a routed query (second collection) returns `routing`; `top_k` 1 returns near-misses without `text` or `acl_gate`; the CLI runs once in human mode with exit 0 — S1, S2, S4
- [ ] Manual checks pass: the CLI wait notice on a freshly restarted server and, optionally, the stop message against a hung server (S55) and the server cancelling the call the CLI abandoned (S60); `BREAKING.md` and migration rows complete against the full inventory (S56); docs accurate with stale-claim searches (S57); terminal readability, JSON piping and a real MCP agent (S59)
- [ ] The smoke-suite guards stay in step if a shared fixture or module is added ([test_conftest.py](../../../tests/smoke/test_conftest.py), [test_t3_guards_fail_in_real_pytest_run.py](../../../tests/smoke/test_t3_guards_fail_in_real_pytest_run.py)) — S1
- [ ] Close-out: [learnings.md](../../../learnings.md) is updated as the root [CLAUDE.md](../../../CLAUDE.md) (Memory and learning) requires, within its caps — no scenario (close-out)

---

## Documentation update

Docs the feature touches — the tasks file's close-out task works through this list. List only real files. Each file carries a reason: *new feature* / *contradiction with code* / *no change needed*. One rule for every entry: *contradiction with code* = the doc conflicts with the code today; *new feature* = the doc is accurate today and must be created or changed for this feature, which includes a statement that becomes false at cutover; precedence contradiction > new feature > no change needed.

- [ ] [03_explain-brief.md](./03_explain-brief.md) — *contradiction with code* — amend the "fourteen differences" count (twenty-one are found) and the nine MCP changes (the metadata-store change is partial; two more entries exist, eleven in all); the citation of roadmap D5 for "REST is the reference" (that is D10; D5 is only about conflicting defaults and limits); the statements that explain's wait is "up to the cache's 120 s" (the 120 s bounds only a call that waits for another call's lazy `make_embedder`; the weights load on the first embed, which explain does not bound); the `graph_mode` rule (rejected "with several collections" in the brief, with any `collections` list in the code); and the Open Questions section (all answered in this plan). The Team plan back-link already exists in its References
- [ ] [03_explain-team-plan.md](./03_explain-team-plan.md) — *new feature* (this file)
- [ ] [roadmap.md](./roadmap.md) — *new feature* — tick roadmap S3 (line 56) and add its Plan link (and its Tasks link once the tasks file exists), because the S2 row (line 55) carries Brief, Plan and Tasks and the S3 row has the Brief only, in the landing commit
- [ ] [CLAUDE.md](../../../CLAUDE.md) — *new feature* — line 30 (the `services/` list names the search and search-with-context types only) gains `ExplainService`, its command and outcome; the `tsp_contract/` rule (line 88) is applied at close-out
- [ ] [AGENTS.md](../../../AGENTS.md) — *new feature* — line 65 (the `services/` list), line 80 (route and disconnect list), line 86 (the CLI subcommand list gains `explain`); line 82 (the 22-tool list) is unchanged
- [ ] [20_application_service_layer_with_enforced_boundaries_and_interface_parity.md](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) — *new feature* — a new dated Amendment for S3 appended (explain service, the six kinds, the schema move, the deleted allowlist edge, the deleted aliases, the deleted app-wide embedder-not-ready handler, and the rule that explain has no 30 s search budget, which ADR 20 does not state today). Deliberate deviation from CLAUDE.md line 56 (new ADR to supersede): this slice appends a dated Amendment to ADR 20 as S1 and S2 did (2026-11-03 and 2026-11-08; ADR 20 line 65 prescribes Amendments); the owner may overrule at review. Line 99 stays as written (the new entry supersedes it, as the 2026-11-08 entry did for the 2026-11-03 one)
- [ ] [110_component_catalog_and_layer_breakdown.md](../../Architecture/110_component_catalog_and_layer_breakdown.md) — *new feature* — lines 28 (the Services row names the search types only), 54 (the `embedder_cache.py` row says a single `@app.exception_handler` in `app.py` covers every plain HTTP route: that handler is deleted), 73, 133, 134, 148, 149, 153, 154, 167 (the `routes_explain.py` row lists the models that move), 187 (the `cli/main.py` row: CLI subcommands), 220, 266 (the `config.py` row says `max_fanout` and `top_k_max` are enforced by `SearchService` and the explain route and tool), plus new rows for the explain service files and `cli/explain.py`
- [ ] [120_services_and_integration_architecture.md](../../Architecture/120_services_and_integration_architecture.md) — *new feature* — lines 42 (`POST /explain` and MCP `explain` route the fan-out to `SearchPipeline.explain`), 54, 60, 70 and 80 (failure-mapping sources, the `/explain` 404 rule, budget and warm-up parity, the `explain` row)
- [ ] [140_error_handling_strategy.md](../../Architecture/140_error_handling_strategy.md) — *new feature* — rows 108-119 (every `/explain` handler is located in `routes_explain.py`; row 118 also names the app-wide `EmbedderNotReadyError` handler, which is deleted), 120 (the `/search` HyDE row says MCP explain records the failure itself through `_enqueue_internal_error`), 123-124 (MCP explain rows and the `EXPLAIN_FAILED_DETAIL` source), 84 (the `EmbedderNotReadyError` row says the app-wide handler covers `/explain`) and 179 ("Two (and only two) global FastAPI exception handlers": only the shim's `RequestValidationError` handler remains)
- [ ] [520_api_design_and_contracts.md](../../Architecture/520_api_design_and_contracts.md) — *new feature* — line 14 (REST and MCP share services but "neither mirrors the other"), lines 43-46 and 62 (route and tool lists, schema home)
- [ ] [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) — *new feature* — lines 117-118 (limits list the search CLI only), 195, 348-487 (the `routes_explain.py` section: schema home, error table; rows 484-485 and the paragraph at line 487 name the app-wide handler, which is deleted), 543 (MCP `explain` row), 569-574, 718, and a CLI row
- [ ] [990_documentation_index_and_contribution_guide.md](../../Architecture/990_documentation_index_and_contribution_guide.md) — *new feature* — line 56 (the explain page row), line 166 (the interface-parity row lists S0-S2 artefacts; S3's are added), and the `Last reviewed` / `Next review` dates of every doc this slice edits (the file's own rule, line 205)
- [ ] [210_performance_and_scalability.md](../../Architecture/210_performance_and_scalability.md) — *new feature* — lines 130, 132, 140, 158 (explain wraps the stage recorder itself; `max_fanout` enforced "in the handler body")
- [ ] [160_operational_readiness_monitoring_and_reliability.md](../../Architecture/160_operational_readiness_monitoring_and_reliability.md) — *new feature* — lines 70, 111-113 (explain stage timings and the HyDE embedding order); verify against the service
- [ ] [200_testing_strategy.md](../../Architecture/200_testing_strategy.md) — *new feature* — the smoke section gains the explain test and the second-collection fixture
- [ ] [150_security_and_privacy_architecture.md](../../Architecture/150_security_and_privacy_architecture.md) — *no change needed* — lines 139, 212, 218-226 (`acl_gate` always on explain, no query echo, `ExplainStageError` sanitising) stay true; re-check the no-query-in-telemetry wording only
- [ ] [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md) — *new feature* — lines 16, 21, 27, 44 (`explain` validated through `ExplainResponse` "in `routes_explain.py`", "mirrors REST") and 113 (telemetry side effects: explain by the tool); the canonical tool count stays (guarded by [test_mcp_tool_count_docs.py](../../../tests/test_mcp_tool_count_docs.py))
- [ ] [06_error_handling.md](../../DeveloperGuide/06_error_handling.md) — *new feature* — lines 29, 35, 77-80 and the MCP code table 104-125 (`graph_mode_multi_collection_unsupported` "explain-only", `embedder_not_ready`, `timeout`, `metadata_store_error`, `not_found` rows)
- [ ] [07_versioning_and_breaking_changes.md](../../DeveloperGuide/07_versioning_and_breaking_changes.md) — *new feature* — line 15 names `ExplainResponse` in `routes_explain.py`; [01_overview.md](../../DeveloperGuide/01_overview.md) line 26 the same
- [ ] [03_rest_client_python.md](../../DeveloperGuide/03_rest_client_python.md) — *no change needed* — no explain mention
- [ ] [80_explain_and_debugging.md](../../UserManual/80_explain_and_debugging.md) — *new feature* — a CLI section (the brief decides: the CLI docs go in this page, not `60_searching.md`), line 18 (source line cites the route and the tool), lines 32-48 (the request table cites `routes_explain.py`), line 66 (MCP section), line 169 (status-code list), and `Last reviewed` 2026-10-12 / `Next review` bumped
- [ ] [120_telemetry.md](../../UserManual/120_telemetry.md) — *new feature* — line 37 (MCP explain writes no entry for a successful multi-collection call: false after cutover), lines 57, 60, 155
- [ ] [30_configuration.md](../../UserManual/30_configuration.md) — *new feature* — lines 85, 88, 140 (`max_fanout` and `top_k_max` list the search CLI; add `archon-search explain`)
- [ ] [00_index.md](../../UserManual/00_index.md) — *new feature* — line 37 (the page 80 row description gains the CLI)
- [ ] [60_searching.md](../../UserManual/60_searching.md) — *no change needed* — lines 163 and 267 mention explain in passing and stay true; re-check if the MCP explain texts they quote change
- [ ] [40_running_the_server.md](../../UserManual/40_running_the_server.md) — *no change needed* — line 68 route table row already lists `POST /explain`
- [ ] [160_troubleshooting.md](../../UserManual/160_troubleshooting.md) — *no change needed* — line 225 (disconnect log lines) stays true; the explain failure log lines are kept (Q7)
- [ ] [90_incident_runbook.md](../../OperatorGuide/90_incident_runbook.md) — *new feature* — lines 94 (`explain` has no search budget) and 111 (disconnect lines: the CLI's abandon at its limit is one more cause); lines 92 and 102 (the `explain failed for` log grep) stay true because the service keeps REST's explain log lines (Q7)
- [ ] [80_capacity_and_performance.md](../../OperatorGuide/80_capacity_and_performance.md) — *no change needed* — line 55 (HyDE ~30 s cap on every surface including explain) stays true; verify
- [ ] [README.md](../../../README.md) — *new feature* — line 218 ("MCP `explain` mirrors `POST /explain`") stays true; the command list gains `archon-search explain` if the README lists CLI commands (line 61 and 238 stay)
- [ ] [BREAKING.md](../../../BREAKING.md) — *new feature* — newest-first `[next release]` entries for every changed MCP behaviour (the brief's nine plus the error texts, differences 14 and 16-19, and the error telemetry: eleven in all, Q22) and one REST telemetry-only entry (a fan-out timeout recorded `timeout` instead of `internal_error`; `embedder_not_ready` and an embedder-load failure now recorded; Q8); annotations only of the statements that turn false: line 262 ("`explain` and the other tools keep their default-collection fallback"), 313 ("`explain` keeps its own checks and the old texts"), 343 ("`explain` is unchanged") the older entry at line 2473 (the `default_collection` fallback of the new `explain` tool) and the 2026-08-14 entry at line 1639 (it says one `@app.exception_handler` in `create_app()` covers every plain HTTP route; that handler is deleted). These stay true and are not annotated: line 54 (explain keeps its unbounded cache wait), 156 (explain keeps its own `top_k`), 323 ("`explain` is not changed", about the 0.5 s embedder bound), 328 (explain can still answer `embedder_not_ready`), 387 ("still `503`"), 1635 (the heading: every route still answers the uniform 503, each through its own mapping), 1645 (the migration advice for `/explain` pollers: the 503 keeps its `code` and `Retry-After`) and 1141 (the undeclared plain-text 500). The `metadata_store_error` entry states the agent-side cost (Q4): line 364 tells agents to treat `metadata_store_error` as retryable, yet a bad collection name now answers it on MCP `explain` while MCP `search` answers `not_found` for the same name
- [ ] [03_breaking_changes_index.md](../../MigrationGuide/03_breaking_changes_index.md) — *new feature* — new rows from NR-93; the stale statements of NR-71 (row 106: "`explain` and the other tools keep their fallback"), NR-74 (row 109: "`explain` keeps its texts") and NR-76 (row 111: "`explain` is unchanged") annotated; every new level-3 `BREAKING.md` heading needs its index row in the same change ([test_removed_engine_repo_guard.py](../../../tests/test_removed_engine_repo_guard.py) counts the unindexed ones)
- [ ] [CLAUDE.md](../../../tests/CLAUDE.md) (the tests guide) — *new feature* — line 38 (enumerates the smoke test files; the plan adds an explain smoke module), line 67 (enumerates the `tests/services/` contents; the explain service and shared-steps tests are new there), line 68 (field-level parity covers search and search-with-context only) and line 70 (the thinness scan names the search tools and "`explain` keeps its own imports")
- [ ] [tsp_contract](../../../tsp_contract) — *new feature* — the draft `.tsp` files of this slice (this folder and `api-contracts/`) move to `tsp_contract/` with the emitted `.openapi.yaml` beside them, as the root [CLAUDE.md](../../../CLAUDE.md) prescribes (drafting beside the plan until then is the accepted S2 precedent)
- [ ] [learnings.md](../../../learnings.md) — *new feature* — read before the work and updated at close-out as the root [CLAUDE.md](../../../CLAUDE.md) (Memory and learning) requires, within its caps

**Consulted (read-only)**

- [00_service_layer_foundation_brief.md](./00_service_layer_foundation_brief.md), [01_search_brief.md](./01_search_brief.md), [01_search-team-plan.md](./01_search-team-plan.md), [02_search_with_context-brief.md](./02_search_with_context-brief.md), [02_search_with_context-team-plan.md](./02_search_with_context-team-plan.md), [02_search_with_context-tasks.md](./02_search_with_context-tasks.md) — S0-S2 precedent for roles, contracts, the service pattern and the documentation list
- [search-issues-after-refactor.md](./search-issues-after-refactor.md), [A4-explain-endpoint-plan.md](../../Completed/A4-explain-endpoint-plan.md) — background on the explain endpoint and the post-refactor issues
- [CHANGELOG.md](../../../CHANGELOG.md), [65_graph_search.md](../../UserManual/65_graph_search.md), [04_telemetry_privacy.md](../../SecurityGuide/04_telemetry_privacy.md), [100_system_architecture_overview.md](../../Architecture/100_system_architecture_overview.md) — mention explain in passing or record history; no statement to change
- [05_opt_in_local_telemetry_no_raw_query.md](../../ADRs/05_opt_in_local_telemetry_no_raw_query.md), [09_mcp_http_mount_and_namespace_propagation.md](../../ADRs/09_mcp_http_mount_and_namespace_propagation.md), [17_mcp_namespace_via_public_get_http_request.md](../../ADRs/17_mcp_namespace_via_public_get_http_request.md), [19_shared_llm_client_and_provider_based_collection_descriptions.md](../../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md) — constraints recorded under Prior decisions

---

## Open questions

Every question is resolved in this revision, so the status moves `draft → planned`. Q1-Q3 are the brief's Open Questions; Q4 onward are unknowns the investigation found. **Open: None.** Status: `planned`.

No question is left for the owner. Each of the eight that were open (Q1, Q4, Q5, Q6, Q7, Q8, Q15, Q16) was a developer-level or already-decided point: the brief, roadmap D10, an ADR or the code answers it, and the evidence is in the list below.

*Resolved in this revision:*

- *Q1 (routing-vector reuse?) → keep it in the service for both adapters, under three conditions: HyDE produced no vector, `graph_mode` is absent and the chosen collection's model equals the configured model. Checked in code: MCP does this today ([mcp.py](../../../archon_search/server/mcp.py) lines 992-1002, whose comment notes REST does not); REST embeds the plain query twice, once with `pipeline.global_embedder` for routing ([routes_explain.py](../../../archon_search/server/routes_explain.py) line 677) and again inside `pipeline.explain`, which embeds only when no vector is passed: the standard path at [pipeline.py](../../../archon_search/pipeline.py) line 3124, the multi-collection path at line 2348 and the graph-merge helper at lines 2873-2875 (the `graph_mode` case, which the reuse condition already excludes); RAG Fusion embeds all of its queries itself, the original included (line 2543), and its fallbacks pass `query_vector=None` (lines 2532, 2551 and 2586), so it never uses a passed vector. This is the one place where REST does not win: REST embeds twice and the service embeds once under these conditions; the number of embedding calls is not visible on the wire and the results must be equal, so the exception is deliberate. Both calls embed the same text with an embedder of the configured model, so the results should be equal; that is [INFERENCE] until the pinning test runs: a test asserts the results equal the embed-twice results, and if it shows any difference the service embeds twice. A developer-level optimisation, not an owner decision → C3, S52.*
- *Q2 (third field-parity mapping table?) → yes: `EXPLAIN_SURFACES` in [field_parity.py](../../../tests/parity/field_parity.py) and `EXPLAIN_*` tables in [field_registry.py](../../../tests/parity/field_registry.py), as `SEARCH_SURFACES` and `SEARCH_WITH_CONTEXT_SURFACES` are; the MCP response model is the REST `ExplainResponse`; nine request fields, no `filters`/`include_metadata`/`acl_context` waiver needed; service-only response leaves get reasoned waivers → C10, S47.*
- *Q3 (stale exemptions and allowlist entries?) → the complete list from the three guard tests: one boundary allowlist entry ([test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py) line 343, the only explain edge) plus its "eight" count comment; five tuples in [test_no_wire_str_exc.py](../../../tests/test_no_wire_str_exc.py) lines 188-195; the `_SEARCH_TIMEOUT_SECONDS` aliases ([routes_explain.py](../../../archon_search/server/routes_explain.py) line 26, [mcp.py](../../../archon_search/server/mcp.py) line 46, used only at line 833, inside the explain tool); explain-specific fixtures in [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py) (lines 10, 246-251, 336-340 are re-pointed, not deleted). Every ratcheted test fails on a stale entry, so the guards verify the deletion → S45, S48, S49.*
- *Q4 (invalid pinned collection name such as `bad name!`?) → option A: explain's lookup skips the name pre-check that `search` runs first, so REST keeps answering 503 `metadata_store_error` (the store raises `ValueError` and REST reports it as a store outage) and MCP converges to `metadata_store_error` (was `internal_error`). Decided by the brief (REST responses unchanged), roadmap D10 and [BREAKING.md](../../../BREAKING.md) line 387 (`POST /explain` "still `503` for an invalid `collection`"). The 404 option is a REST change and out of scope. The cost falls on MCP agents: [BREAKING.md](../../../BREAKING.md) line 364 tells them to treat `metadata_store_error` as a retryable infrastructure answer, yet a bad collection name now answers it on MCP `explain` while MCP `search` answers `not_found` for the same name (line 359), so an agent that retries on `metadata_store_error` retries a request that can never succeed; the new BREAKING entry says this plainly → C2, C3, S11, S56.*
- *Q5 (`EmbedderNotReadyError` inside the route's try block?) → withdrawn: the case cannot occur. `EmbedderNotReadyError` is raised in one place, the embedder cache's waiter timeout ([embedder_cache.py](../../../archon_search/embedder_cache.py) line 124). REST `/explain` calls `embedder_cache.get_or_load` before its try block ([routes_explain.py](../../../archon_search/server/routes_explain.py) line 708; the try starts at line 713) and its fan-out branch uses `pipeline.global_embedder`, never the cache; the MCP fan-out does the same ([mcp.py](../../../archon_search/server/mcp.py) line 880). So the 500 the question described, and "`embedder_not_ready` on the fan-out path" as an MCP change, do not exist. The service maps the error to `embedder_not_ready` where it can occur (the cache call on the pinned and routed paths), which is the 503 REST answers today through the app-wide handler and, once that handler is deleted (Q27), through the route's own error table → S23, S24 (withdrawn).*
- *Q6 (which fourteen differences does the brief count?) → closed as a duplicate of Q22: the brief's count cannot be reproduced and does not need to be. The full inventory (twenty-one, see Contradictions) is the [BREAKING.md](../../../BREAKING.md) checklist, and the brief's count is amended in the Documentation update list.*
- *Q7 (log wording of the shared failure logs?) → explain failures log with explain-labelled events, so REST's lines survive: `explain failed for %r` ([routes_explain.py](../../../archon_search/server/routes_explain.py) line 746), `multi-collection explain failed` (line 604) and the stage, metadata and routing lines (lines 588-690). Roadmap D10 makes REST the reference, and the runbook ([90_incident_runbook.md](../../OperatorGuide/90_incident_runbook.md) lines 92 and 102) and [140_error_handling_strategy.md](../../Architecture/140_error_handling_strategy.md) keep their text. The shared logging step therefore takes the event text from the caller instead of printing `search pipeline failed` or `search_timeout` → C3.*
- *Q8 (recorded telemetry outcomes?) → (a) decided by the brief ("timeout ... recorded on every interface"): a fan-out timeout is recorded `timeout`/`timeout`; REST recorded `internal_error`/`other` for it ([routes_explain.py](../../../archon_search/server/routes_explain.py) line 595), so this changes only the telemetry status REST records. (b) Two recordings are new on REST, `embedder_not_ready` and an embedder-load failure, because both come from the cache call before the route's try block ([routes_explain.py](../../../archon_search/server/routes_explain.py) line 708) and REST records neither today; REST already records metadata-lookup and routing failures through `_emit_err` (lines 589, 652, 666, 688) and MCP's pinned and routed paths record them through `_enqueue_internal_error` (its generic `except`), so those are not changes; S2 accepted the same recording for `search_with_context`. The embedder-load failure (kind `embedder_load_failed`, S27) is recorded as `internal_error`: new on REST, already recorded by MCP, which also already records a stage failure and an unexpected failure on every path, a fan-out included. MCP additionally starts recording a fan-out metadata failure, a fan-out timeout (status `timeout`) and `embedder_not_ready` (pinned and routed paths). In all: two new REST recordings plus the fan-out timeout status change, which is one REST telemetry-only entry, and one MCP error-telemetry entry in [BREAKING.md](../../../BREAKING.md) → C4, S29.*
- *Q9 (new `ExplainService` class or a method on `SearchService`?) → a new class `ExplainService` with its own container builders: the brief, the registry row and the parity data all say `ExplainService.explain`, and `search_service.py` already carries three flows; the shared steps are extracted to a shared services module (module functions or a collaborator, the developer's choice; `search` behaviour does not change) → C1, C3, S51. The core pipeline and router are classed with Use Cases and Entities because the repo calls them "the core"; this changes no role mapping.*
- *Q10 (home of the shared explain schemas?) → [schemas.py](../../../archon_search/server/schemas.py), the S2 precedent (it already holds `AclGateSchema`, `ExcludedCollectionSchema`, `ErrorDetail`, `SearchResultSchema`, and `mcp.py` already imports from it with no allowlist entry); a non-`routes_` server module satisfies rule 2 either way → C9, S45.*
- *Q11 (extend `ServiceErrorKind` or let the service override details?) → extend, as this plan's own decision. The set is closed in code ([service_error.py](../../../archon_search/services/service_error.py), pinned by [test_service_error.py](../../../tests/services/test_service_error.py)); [ADR 20](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) mentions explain only at lines 12, 38, 97 and 99 and does not say that explain reuses `ServiceError`, extends the set or must avoid the 30 s budget, so those rules come from this plan and the brief and are recorded in the new Amendment. Six kinds (explain failed, explain stage failed, embedder load failed, routing unavailable, graph mode with a `collections` list, no collections available); the existing codes already equal the MCP codes the brief keeps, so MCP needs no per-kind branch; the existing `hyde_failed` and `internal` stay search-worded (fixed detail `search failed`). REST keeps its plain-text 500 for an embedder-load failure through the sixth kind: the service raises `embedder_load_failed`, REST's table renders it as the plain text `Internal Server Error` (as `search` renders its `internal` kind) and MCP shows `internal_error` / `explain failed` as today; this decision is recorded here, not in the withdrawn Q5 → C2, S18, S26, S27.*
- *Q12 (validation order of the service?) → REST's effective order (roadmap D10: REST is the reference; S1 decided "service order is canonical"). REST validates in three phases: the request model's field rules (`query`, `collection`, `collections`, `top_k` at least 1 and the `graph_mode` value, reported together as one framework 422 list, [routes_explain.py](../../../archon_search/server/routes_explain.py) lines 299-338), then its model rules (`collection` with `collections`, `rerank` false with several collections, lines 340-349), then the handler body (lines 496-534: `max_fanout`, `top_k_max`, `scope_filter` syntax, `scope_filter` with `graph_mode`, `[graph]` disabled, `graph_mode` with `collections`). The service runs the same rules in the same sequence and reports the first failure. REST keeps its request model for the first two phases so the framework 422 list and the OpenAPI shape stay, and calls the same normaliser rule so the texts live once; MCP's visible change is that a multi-fault request answers the first rule in this order → C2, S16.*
- *Q13 (is the communities-not-built text the same when rendered from the typed collection?) → yes: `GraphCommunitiesNotBuiltError.__init__` builds its message with `MESSAGE_TEMPLATE.format(collection=...)` ([pipeline.py](../../../archon_search/pipeline.py) lines 227-234), so `str(exc)` and the service's text are identical → S19.*
- *Q14 (`stage_timings_ms` span and shape?) → REST is the reference, so the recorder spans the whole flow (lookup, routing, embedder load, pipeline) with HyDE paused, for single, routed and fan-out calls; the shared helper returns the timings dict instead of only logging it → C1, C3, S30.*
- *Q15 (`--no-rerank` in the field-level parity table?) → answered by the code: [field_parity.py](../../../tests/parity/field_parity.py) `_cli_command_fields` (lines 309-320) takes the longest `--` flag of each Click option and the check compares names only (its docstring, line 33: "Values are not compared"), so `cli_option: "--no-rerank"` on the `rerank` row passes with no waiver → C10, S47.*
- *Q16 (connect timeout?) → a plain float, as every other CLI command passes: no `httpx.Timeout` appears under `archon_search/cli`, and [_helpers.py](../../../archon_search/cli/_helpers.py) line 38 reads a `ConnectTimeout` as "server not running". A stopped server refuses the connection (`ConnectError`, also in `_CONNECT_FAIL`) and the CLI fails at once; only a host that silently drops traffic waits the full value, as it does for the other commands: the CLI then waits the full ~155 s (`search` waits 65 s, [constants.py](../../../archon_search/constants.py) line 28), and the 5 s notice then says "Still working. Explain can take 2 minutes or more on a cold start." although the server was never reached; accepted and recorded under Known limitations, the scope does not change → C7, C8, S41.*
- *Q17 (CLI constant and helper homes; the read-timeout catch?) → the timeout, its margin and the notice delay are named constants in [constants.py](../../../archon_search/constants.py) beside `CLI_SEARCH_REQUEST_TIMEOUT_SECONDS` and `CLI_SEARCH_REQUEST_TIMEOUT_MARGIN_SECONDS`; the 120 s is `EMBED_WAIT_SECONDS` ([constants.py](../../../archon_search/constants.py) line 122), which [test_config.py](../../../tests/test_config.py) line 1442 pins equal to the cache's waiter bound (`EMBED_WAIT_SECONDS == _LOAD_WAIT_TIMEOUT_SECONDS == 120`), so the timeout is `EMBED_WAIT_SECONDS + SEARCH_TIMEOUT_SECONDS` plus a 5 s margin (155 s: the brief's patience limit, not a bound the server enforces, see Known limitations) with no private copy; its pin test fixes the 5 s margin and the resulting 155 s value, because a test that only asserts the constant exceeds `EMBED_WAIT_SECONDS + SEARCH_TIMEOUT_SECONDS` checks only that the margin is above zero ([test_constants_cli_search_timeout.py](../../../tests/test_constants_cli_search_timeout.py) pins real bounds: `2 * SEARCH_TIMEOUT_SECONDS` plus the two warm-up wait constants of `search_budget`); the wait-notice helper lives in [_helpers.py](../../../archon_search/cli/_helpers.py) because rule 3 forbids importing a sibling command; `ReadTimeout` is caught inside `cli/explain.py` before the generic handler, leaving `_send_or_exit` unchanged for the other commands and keeping `ConnectTimeout` as "server not running"; the explain module calls the module-level `httpx.post`, so the `cli_against_app` bridge works. Cold-start mechanism (moved here from Known limitations): the server puts no time limit on a cold embedder; the cache's 120 s ([embedder_cache.py](../../../archon_search/embedder_cache.py) line 23) bounds only a call that waits for another call's `make_embedder`, which builds a lazy embedder without loading weights ([embedder.py](../../../archon_search/embedder.py) lines 243-245; `EmbedderCache.get_or_load` runs it through `asyncio.to_thread`), so it rarely is the cold-start wait [INFERENCE]; the weights, and a possible model download, load on the first embed (`Embedder.embed`, lines 225-231, under the lock of `ModelEmbedder._load`, lines 91-105), which explain does not bound; `WARMUP_TIMEOUT_SECONDS` (300 s, [warmup_coordinator.py](../../../archon_search/warmup_coordinator.py)) applies only where `warmup()` is called, and explain's path does not call it; `[rag_fusion].timeout_seconds` is operator-configurable and no bound was found around the reranker calls in `pipeline.explain`; when the CLI gives up, the server cancels only the waiting request, and the thread that loads the weights cannot be cancelled and keeps running into the cached embedder, so the next run joins that load and no work is wasted → C7, C8, S40, S41, S43.*
- *Q18 (how much does the text output print, how are null parts and zero results shown?) → the brief fixes the content (results with breakdown, routing, near-misses, excluded collections, the RAG Fusion failure reason and the applied flags); `acl_gate`, graph provenance, stage timings and sub-queries are `--json` only (a `--verbose` split is a Future Iteration); near-misses need their own line renderer (no `text`); the null convention, indent width and zero-result wording follow the S2 precedent: the developer's choice, pinned by the unit tests of S38 → C7.*
- *Q19 (who builds `acl_gate`?) → the service, once, for each top-level result (S1 and S2 precedent: adapters only render); the gate builder is generalised from a search hit to a scored candidate → C1, S31.*
- *Q20 (command `top_k`?) → an integer defaulting to 5 (explain's default, never `top_k_return`); the CLI omits the key and the adapters apply 5 when absent → C1, S53.*
- *Q21 (MCP identity and a missing config?) → the tool resolves identity first and refuses before building anything (ADR 09, ADR 17); without a config it answers the fixed `explain failed` / `internal_error` and logs, as `search` does ([mcp.py](../../../archon_search/server/mcp.py) `_shared_search_service` returns no service when the config is None); the brief drops the `default_collection` fallback and the `SearchConfig()` defaults → C6, S32, S33.*
- *Q22 (are the brief's nine MCP changes the whole [BREAKING.md](../../../BREAKING.md) list?) → no; the acceptance rule is that every changed MCP behaviour has an entry, so the list is the nine (the metadata-store entry scoped to the pinned and routed paths, an invalid pinned name included) plus two: the error texts that differ from the service's (four rules that differ from REST's, [mcp.py](../../../archon_search/server/mcp.py) lines 807, 816, 840 and 858 against [routes_explain.py](../../../archon_search/server/routes_explain.py) lines 525, 518, 532 and 335: `graph_disabled`, `scope_filter` with `graph_mode`, `graph_mode` with `collections`, whitespace collection names; and MCP's generic `invalid explain request`, mcp.py line 936, which becomes the failing rule's own text; its `graph_mode must be one of [...]` text, line 799, is the same string as the service's and does not change; [BREAKING.md](../../../BREAKING.md) line 313 says explain kept the old texts) and the error telemetry (a fan-out metadata failure and a fan-out timeout, which MCP never recorded, the `timeout` status, and `embedder_not_ready`). That is eleven MCP entries and one REST telemetry-only entry (Q8). Not extra: the dropped name echo belongs to the brief's not-found text change, and `embedder_not_ready` on the fan-out path cannot occur (Q5) → C6, S56.*
- *Q23 (smoke harness questions?) → the smoke run needs a second collection for routing, excluded collections and fan-out: a module-scoped fixture in the new smoke module, as `swc_collection` does, promoted to `conftest.py` only if a second module needs it (then the guards are kept in step); the smoke config does not enable stage timings, so they are compared by shape or not at all there; telemetry parity and the cold-embedder path are integration tests (stubbed cache or the cold-build helper in [_cold_model_builds.py](../../../tests/_cold_model_builds.py)); a real cold start is a manual check on a restarted server → Tester, S22, S55.*
- *Q24 (docs placement, ADR text, contract move?) → the CLI section goes in [80_explain_and_debugging.md](../../UserManual/80_explain_and_debugging.md) (the brief decides); ADR 20 gets a new dated Amendment, not a new ADR: the root CLAUDE.md says "supersede with a new ADR" (line 56), but ADR 20 itself prescribes dated Amendments (line 65) and S1 and S2 already appended them (2026-11-03 and 2026-11-08). Deliberate deviation from CLAUDE.md line 56 (new ADR to supersede): this slice appends a dated Amendment to ADR 20 as S1 and S2 did; the owner may overrule at review. Line 99 stays as written; the unbounded wait and the 155 s rationale are recorded in that amendment and in [BREAKING.md](../../../BREAKING.md); the root [CLAUDE.md](../../../CLAUDE.md) `services/` line is updated; the contract drafts move to `tsp_contract/` and [learnings.md](../../../learnings.md) is updated at close-out as in S2 → Documentation update.*
- *Q25 (telemetry `collection` value for a fan-out?) → empty, REST's value today, kept on every interface and in the stage-timings log record → C4, S28.*
- *Q26 (is `ExplainMultiCollectionNoRerankError` still reachable?) → only through the pipeline when a reranker exists and the normaliser were bypassed; the service rejects `rerank` false with several collections first, and keeps a defensive mapping of the pipeline error to the validation kind without stringifying it → C2, S13.*
- *Q27 (does any route still rely on the app-wide `EmbedderNotReadyError` handler?) → no, so it is deleted with its registration, its docstring and the imports only it uses (`EmbedderNotReadyError`, `EMBEDDER_NOT_READY_CODE`, `EMBEDDER_NOT_READY_DETAIL`, `RETRY_AFTER_SECONDS`, `JSONResponse` in [app.py](../../../archon_search/server/app.py)). Every caller of `EmbedderCache.get_or_load` under `server/` handles the error itself once `/explain` does: `routes_search.py`, `routes_search_with_context.py` and `routes_openai_shim.py` through `SearchService`'s `embedder_not_ready` kind, `routes_jobs.py` (catches it at lines 434, 497 and 630), `routes_export.py` (line 945), `mcp.py` (its tools catch it; the mounted sub-app never used the handler) and `routes_explain.py` through the new service kind; [description_writer.py](../../../archon_search/description_writer.py) swallows every embed failure. The handler's own docstring names `/explain` as the only route that fell through to it (app.py lines 1511-1517). A route that loads an embedder in future maps the error itself, as every route does today; [BREAKING.md](../../../BREAKING.md) line 1635 ("a uniform, sanitized 503 across every route surface") stays true because each route still answers the 503 itself; its body at line 1639 (one `@app.exception_handler` in `create_app()` covers every plain HTTP route) turns false and is annotated, while line 1645 (advice for `/explain` pollers) stays true → Backend, S23.*

---

## References

- **Brief:** [03_explain-brief.md](./03_explain-brief.md)
