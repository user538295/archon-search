# Feature Brief: Explain on one shared service (REST, MCP, CLI)

**Story Points:** 20 — estimated 2026-11-09 with /estimate

Slice S3 of the [interface parity roadmap](./roadmap.md). It follows the rules C1-C14 of [Brief 00](./00_service_layer_foundation_brief.md) and reuses the pieces slices S1 ([brief](./01_search_brief.md)) and S2 ([brief](./02_search_with_context-brief.md)) put into `archon_search/services/`. The roadmap line said "CLI new"; the scope was widened on 2026-11-09 to include the convergence of REST and MCP onto one service, because no later slice would otherwise pay that debt.

## Problem

`explain` (the per-stage retrieval and reranking trace: why each hit ranked where it did, which near-misses were cut, which collection routing chose) has no terminal command, and its logic is written twice: once in `POST /explain` (`server/routes_explain.py`) and once in the MCP tool (`server/mcp.py`). The two copies differ in twenty-one ways (the first count was fourteen; the code audit found twenty-one): MCP returns an empty `embedding_model`, MCP multi-collection answers carry no `stage_timings_ms` and record no telemetry on success, MCP skips the blank-query check on multi-collection calls, a metadata-store or routing failure is `503` on REST but a generic `internal_error` on MCP, the not-found texts differ, and more.

## Goal

The same query returns the same trace, the same derived fields and the same errors on REST, MCP and the CLI, from one `ExplainService` code path. The parity registry reports Explain as covered on all three interfaces and the `mcp.py → routes_explain` boundary allowlist entry is gone.

## Users & Context

- Operators and developers who ask "why did this document rank third, and why is that other one missing?" and want the answer in a terminal, next to `search`.
- Agents (MCP) that debug retrieval and today get a trace that differs from the REST one.
- API clients (REST): unchanged behaviour, with one exception: an invalid `collection` name answers `404 collection not found` (it was `503`), and some telemetry statuses change.

## Core Flow

1. The caller sends a query and optionally one or several collections (none means centroid routing), `top_k` (default 5), `rerank` (default on), `hyde`, `rag_fusion`, `graph_mode` and `scope_filter`.
2. The service validates and normalises the request once (blank query or collection, duplicate collection names, fan-out and `top_k` maxima, `scope_filter` syntax, `graph_mode` rules, multi-collection with `rerank=false`).
3. The service picks the collection (pinned, fan-out, or routed), resolves the embedder and HyDE, runs the pipeline's `explain`, and builds the response. Explain keeps its unbounded embedder wait; it has no 30-second search budget.
4. The response carries `results` (with the score breakdown and `acl_gate`), `near_misses`, `routing`, `excluded_collections`, `embedding_model`, the `hyde_*`, `rag_fusion_*` and `graph_*` fields, and `stage_timings_ms` when enabled. The query is never echoed in a successful response or recorded in telemetry (REST's default 422 echoes it for a model-level error until slice X1).
5. CLI: `archon-search explain "<query>" [--collection NAME]... [--top-k N] [--no-rerank] [--hyde] [--rag-fusion] [--graph-mode MODE] [--scope-filter EXPR] [--json]` prints each result as `search` does with its score breakdown indented below, then sections for routing, near-misses and excluded collections; `--json` prints the REST body in the repo's `--json` format.
6. If no answer arrives within about 5 seconds, the CLI prints one line to stderr ("Still working. Explain can take 2 minutes or more on a cold start.") and keeps waiting. After about 155 seconds without an answer it stops with exit code 1 and the message "No answer after 155 s. The server may still be loading models. Run again."

## In Scope

- `ExplainService.explain` with its own command and outcome types; steps shared with `search` (normalisation, collection lookup, embedder selection, HyDE resolution, error translation, stage timings) are reused rather than copied, except embedder selection, which explain implements itself (`_select_embedder` in `explain_service.py`: no bound on the wait, no keyword-only fallback). Telemetry label stays `explain`.
- `POST /explain` rewritten as an adapter. Request and response schemas, `Retry-After` and the OpenAPI shape do not change; the one status change is an invalid `collection` name, now `404 collection not found` (was `503`).
- MCP `explain` rewritten as an adapter, converging on REST's behaviour for everything except the codes listed under Key Decisions.
- New CLI command `explain` in its own module, an HTTP client of `POST /explain`, with the stderr wait notice, its own request-timeout constant (about 155 s) and its own message for a read timeout.
- Moving the explain schemas and constants out of `routes_explain.py` into a shared home, so MCP no longer imports a route module; deleting the explain copies in both adapters and the `_SEARCH_TIMEOUT_SECONDS` alias that S2 left for explain.
- Parity registry row (service method set, CLI waiver removed), field-level parity mapping for the new command, adapter-thinness test extended to `explain`, stale exemptions removed from `test_no_wire_str_exc.py`, docs (`UserManual/80_explain_and_debugging.md` gets a CLI section; `600_api_reference_or_public_interface.md`, `AGENTS.md` and the other pages the scout listed), `BREAKING.md`, a smoke run through the real server on all three interfaces.

## Out of Scope

- A search budget for explain (a 30-second limit): explain is a debugging tool; a slow answer beats a failure, and `BREAKING.md` already records the unbounded wait.
- A waiting notice for the other CLI commands: not asked for; the helper may be reused later.
- Changing REST behaviour beyond the invalid-collection-name `404` and the telemetry statuses (see Key Decisions), or REST's own 422 text format: REST is the reference. Its default 422 handler echoes the query in `input` for model-level errors (verified 2026-11-09 for `ExplainRequest` with `collection` plus `collections`); that is fixed for every route in roadmap slice X1, not here.
- Retrieval, reranking, fusion and graph algorithms: unchanged.
- `include_metadata`, `filters` and `acl_context` on explain: explain always returns metadata and `acl_gate`, as today.

## Key Decisions

- **Full convergence, not CLI only** (chosen over a CLI-only slice and over a follow-up slice): Principle 1 and the Definition of Done require one implementation, and no later roadmap slice covers it; the cost is a larger slice with a `BREAKING.md` section for MCP.
- **REST behaviour wins on every REST/MCP difference** (roadmap D10): one rule; REST changes only in the invalid-collection-name `404` (was `503`) and in three telemetry statuses.
- **MCP keeps its specific error codes** (`invalid_graph_mode`, `graph_disabled`, `scope_filter_graph_mode_incompatible`, `graph_mode_multi_collection_unsupported`, `timeout`, `embedder_not_ready`) and its rule that a rejected query is never echoed (not a plain "REST wins"): agents branch on these codes. The service raises errors that carry a code; MCP shows the code, REST shows the status. REST callers see no change except an invalid `collection` name, now `404 collection not found`; REST's own query echo in some 422 bodies is left to slice X1.
- **Explain keeps the unbounded embedder wait; the CLI stops at about 155 s and the notice makes no promise** (chosen over the 30 s budget, over reusing the 65 s search constant, and over no client timeout): 155 s is 120 s (the cache's wait for another call's lazy `make_embedder`, `embedder_cache.py:23`; the weight load on the first embed is not bounded) plus the 30 s HyDE cap plus margin, not a proven ceiling, because `[rag_fusion].timeout_seconds` is operator-configurable and no bound was found around the reranker calls in `pipeline.explain`. So the notice says "2 minutes or more", and a timeout tells the user to run again.
- **CLI wait notice appears only after about 5 s, on stderr** (chosen over a notice on every call and over help text only): shown only when needed, and `--json` stdout stays clean.
- **CLI text output includes breakdown, routing, near-misses and excluded collections** (chosen over result lines only): otherwise the command adds nothing a human can see over `search`.
- **`--collection` is optional and repeatable; none means routing**, as on REST. `--top-k` omitted sends nothing, so the server default (5) applies, not `top_k_return`.
- **Separate module and command**, flags in the REST field names in kebab-case, `--json`, `--api-url`, `--api-key`, no range checks in the CLI (the server answers), exit code 1 for every failure.

## Edge Cases & Constraints

- **Cold embedder**: the request waits (the cache's 120 s bounds only a call that waits for another call's lazy `make_embedder`; the weights load on the first embed, which explain does not bound). `EmbedderNotReadyError` is `503` with `Retry-After: 30` on REST, `embedder_not_ready` on MCP, `Error: ... (retry after 30s)` on the CLI.
- **No answer after about 155 s**: the CLI stops with exit code 1 and the message above. Closing the connection makes the server cancel the abandoned call (`CancelOnDisconnectMiddleware` lists `/explain`, `app.py:1303`).
- **Several collections, one unknown**: the unknown name goes into `excluded_collections`; all unknown is `404`. On every interface.
- **Multi-collection with `--no-rerank`**: validation error from the service, on every interface.
- **`graph_mode`**: rejected with `scope_filter`, with any `collections` list (one name included), with `[graph]` disabled, and when communities are not built; the codes above are kept on MCP.
- **Blank query**: now rejected on MCP multi-collection calls as well (the query is stripped first).
- **No-rerank response shape, `acl_gate` on results only, no `text` on near-misses**: unchanged.
- **Telemetry**: success, timeout and internal error recorded on every interface (MCP recorded no multi-collection success). REST telemetry statuses change: a fan-out timeout is now recorded `timeout` (was `internal_error`), and `embedder_not_ready` and an embedder-load failure are now recorded as `internal_error`. The structural no-raw-query invariant is untouched.
- **MCP behaviour changes to list in `BREAKING.md`** (eleven; derived from comparing today's tool with REST, the plan's Q22): `embedding_model` filled; `stage_timings_ms` on multi-collection calls when enabled; telemetry on multi-collection success; blank query rejected on multi-collection calls; metadata-store failure on the pinned and routed paths answers `metadata_store_error` (the fan-out path already did); routing failure answers `service_unavailable`; not-found text becomes `collection not found`; the `default_collection` fallback without a config is gone (the tool answers the fixed `explain failed` / `internal_error` as `search` does); validation order follows the service; the error texts follow the service (differences 14 and 16-19); error telemetry is recorded for every failure kind in `_TELEMETRY` (`services/service_error.py`), which excludes `not_found`, `no_collections_available`, the validation kinds and `graph_communities_not_built`.
- **Old characterization tests** that pin the MCP-only behaviour are rewritten, not re-pinned; the explain-specific fixtures in `tests/test_adapter_thinness.py` and the exemptions in `tests/test_no_wire_str_exc.py` are re-pointed.
- **CLI `_echo_notes`** reads `expansion_warning`, which explain responses do not have; the CLI renders the `rag_fusion_failure_reason` and the applied flags itself.

## Open Questions

None. The three questions are answered in the team plan's *Resolved in this revision* block (plan Q1-Q3); the decisions are recorded here:

- **Routing-vector reuse:** kept in the service for both adapters, under three conditions (plan Q1); the number of embedding calls is not visible on the wire.
- **Field-level parity:** a third mapping table is added, `EXPLAIN_SURFACES` in `tests/parity/field_parity.py`, next to `SEARCH_SURFACES` and `SEARCH_WITH_CONTEXT_SURFACES` (plan Q2).
- **Stale exemption and allowlist entries:** the plan lists the complete set from the guard tests and removes them (plan Q3).

## Future Iterations

- A search budget for explain, if cold starts turn out to hurt in real use.
- The wait notice on other long CLI commands.
- Hiding `--json` details behind a `--verbose` text mode if the default text output proves too long.

## Recommendation

Build it, right after S2 while the pattern is fresh. The CLI is the small part; the real work is the service extraction and the MCP convergence, eleven MCP behaviour changes (the metadata-store change is partial; error texts and error telemetry are two more entries) each pinned by tests and docs that must be rewritten deliberately. Do not compromise on one implementation per behaviour (no copy of the explain logic in either adapter), on MCP keeping its specific error codes and the no-echo rule, or on the smoke run that sends one query through REST, MCP and the CLI and compares the traces.

## Acceptance (observable)

- The same query returns the same trace and derived fields through REST, MCP and `archon-search explain --json` against a running server.
- `archon-search explain` text output shows each result with its score breakdown, plus routing, near-miss and excluded-collection sections.
- With a cold embedder the CLI prints the stderr wait notice after about 5 s and returns the answer if it arrives; with no answer after about 155 s it exits with code 1 and the "No answer after 155 s" message.
- MCP error codes `invalid_graph_mode`, `graph_disabled`, `scope_filter_graph_mode_incompatible`, `graph_mode_multi_collection_unsupported`, `timeout` and `embedder_not_ready` are unchanged; the OpenAPI snapshot is unchanged and REST responses are unchanged except the invalid-collection `404`.
- Every changed MCP behaviour has a `BREAKING.md` entry; the parity registry marks Explain as covered on all three interfaces; the `mcp.py → routes_explain` allowlist entry is deleted; the default suite, `uvx ruff@0.17.3 check .` and the 85% coverage gate pass.

---

## References

- **Team plan:** [03_explain-team-plan.md](./03_explain-team-plan.md)
