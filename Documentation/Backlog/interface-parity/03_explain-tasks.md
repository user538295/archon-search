---
feature: Explain on one shared service across REST, MCP and CLI
plan: 03_explain-team-plan.md
status: draft        # draft → in-progress → done
---

# 03-EXPL · Explain on one shared service across REST, MCP and CLI — Task Breakdown

**Story Points:** 20 — estimated 2026-11-09 with /estimate

**How to read this file**

- This is the **order view** for `03_explain-team-plan.md` — every task is a single-role checkbox in execution order, opening with a dependency graph.
- **Phases are vertical slices**, one per outcome: Phase 1 the CLI over the unchanged REST route (the walking skeleton), Phase 2 the cold-start wait on the CLI, Phase 3 REST answered by the one service, Phase 4 the MCP cutover with its guards and the cross-interface proof, Phase 5 the Close-out phase. No separate "integrate" phase. Sliced with the `vertical-slicer` skill (behaviour-first order, verticality test and smell check applied). Honest limits: (a) there is no data or migration foundation (plan *Data* is skipped), so the skeleton carries none; (b) the CLI is the one new user-visible capability and `POST /explain` already works for pinned, routed and fan-out calls, so it ships first with no service behind it (the frontend investigation found no coupling to the refactor); (c) Phase 3 is thick: the REST cutover cannot be split by path or by error kind (one `assert_never` table, one validation block, one recorder envelope span every branch), so its enabling work is split into small tasks that land green and unwired (BE-1 to BE-9) and the cutover itself is one atomic task (BE-10); its REST-visible outcomes are an invalid collection name answered `404` and failed explain calls recorded in telemetry, and "the wire stays identical" is itself the acceptance (S44).
- Each task carries the **role tag at the end of its title line**, then sub-bullets: **layer · estimate** (decimal hours), **needs · completes**, and a **Tests** block. **needs** = predecessor tasks; **completes** = the scenario `S#` or contract `C#` (from the plan) it makes true or realises. A scenario that spans slices is listed by every task that makes part of it true. `S24` is withdrawn in the plan (Q5): no task completes it.
- **Tests** are tagged by level. **Unit and integration tests belong to the implementing dev** (test-first); **e2e and manual tests are the tester's tasks**. Kickoff and close-out write no tests. A test that already exists and must stay green is marked `(existing)`; `(existing, rewritten)` marks a test whose assertion or import changes with the task.
- IDs (`BE-#`/`FE-#`/`T-#`/`K#`) are this file's traceability thread; `S#`/`C#`/`Q#` are defined in the plan. `Q28`–`Q30` are new, raised by the code investigation behind this file (see **Open questions**); reconcile them with the plan before the affected task starts.
- The **Frontend** role is the CLI (Presentation); there is no browser UI. Every server-side layer is **Backend**.
- **Plain terms:** *service* = `ExplainService`; *shared steps* = the private steps `SearchService` runs that explain also needs (collection lookup, HyDE resolution, failure mapping and logging, timings, ACL gate, telemetry enqueue); *pin* = an existing test that asserts today's behaviour; *cutover* = the change that turns the new behaviour on and deletes the old.
- **Test-run rule (root `CLAUDE.md`/`tests/CLAUDE.md`):** before any pytest run, check that no pytest worker is alive with `ps -Ao args= | grep -E '[/]bin/pytest|[u]v run pytest'`; one pytest run at a time; the FE and BE tracks may run in parallel as work, not as concurrent test runs. The smoke lane is `uv run pytest tests/smoke/ --no-cov`, local only, never `-n auto`.
- **Ordering rules from the code (not the plan's prose):** (1) the six new kinds (BE-1) land before the command normaliser (BE-4), because rule 12 raises one of them; (2) the constants `EXPLAIN_FAILED_DETAIL`, `ROUTING_UNAVAILABLE_DETAIL` and `ROUTING_UNAVAILABLE_CODE` move in BE-1, no later than the schema move (BE-2), because `mcp.py` still imports them from `routes_explain.py` and its allowlist edge cannot go while one import remains; (3) the shared-step extraction (BE-3) keeps `_select_embedder` and `_prepare_embedding` on `search_service.py`, because about ten existing tests patch `_EMBEDDER_LOAD_WAIT_TIMEOUT_SECONDS` and `_SEARCH_TIMEOUT_SECONDS` there; (4) the new CLI command registers only together with its registry claim (FE-3), because `test_parity_passes_on_live_surfaces` fails on a live command no row claims; (5) the old `from_pipeline_result`, `from_candidate` and `from_breakdown` constructors stay until BE-13, because MCP still calls them after REST adopts the shared render (BE-10): a staged migration, not a shim; (6) every task that moves a name or deletes a parameter lands with all its importers (no re-export).
- **Atomic groups (land together):** BE-10 (the REST route, its alias deletion with the re-pointed patches, the two `test_no_wire_str_exc.py` entries, the thinness whole-module entry, the registry `service_method` and the rewritten pins; develop test-first as several local commits, merge as one change); BE-12 + BE-13 (the tool rewrite and every pin of the old tool; about 12 h). Edit-collision note (merge-conflict risk only, no `needs` edge): `services/search_service.py` (BE-3); `services/service_error.py` (BE-1, BE-8); `services/explain_service.py` (BE-5, BE-6, BE-7, BE-8); `server/schemas.py` (BE-2, BE-9); `server/app.py` (BE-11); `tests/test_adapter_thinness.py` (BE-10, BE-12); `tests/test_no_wire_str_exc.py` (BE-10, BE-12); `tests/parity/registry.py` (FE-3, BE-10).
- **Rule:** edit your own tasks freely.

---

## References

- **Plan:** [03_explain-team-plan.md](./03_explain-team-plan.md) — the full team plan (contracts, scenarios, architecture, allocation). **Always read the plan before you start planning the next task** — it holds the context this file only cites (`S#`/`C#`/`Q#`).
- **Brief:** [03_explain-brief.md](./03_explain-brief.md) — the source feature brief behind the plan.
- **Precedent:** [02_search_with_context-tasks.md](./02_search_with_context-tasks.md) — the S2 task breakdown whose decomposition, atomic groups and close-out split this file reuses.

---

## Task Breakdown

Single-role tasks in execution order, grouped into **vertical slices**. Read **Decisions taken**, **Plan corrections** and **Open questions** at the end first.

### Dependency graph

```mermaid
flowchart LR
  K1([K1 · align])
  subgraph P1["Phase 1 · Explain a query from the terminal"]
    FE1["FE-1 command core + 155 s constant"]
    FE2["FE-2 human render"]
    FE3["FE-3 register + registry + real-app"]
  end
  subgraph P2["Phase 2 · Wait out a cold start from the terminal"]
    FE4["FE-4 wait notice + stop message"]
    T1["T-1 e2e + manual wait and abandon"]
  end
  subgraph P3["Phase 3 · Answer REST explain from the one service"]
    BE1["BE-1 six kinds + constants"]
    BE2["BE-2 schemas move"]
    BE3["BE-3 extract shared steps"]
    BE4["BE-4 command + normaliser"]
    BE5["BE-5 service: pinned path"]
    BE6["BE-6 service: fan-out"]
    BE7["BE-7 service: routing"]
    BE8["BE-8 telemetry"]
    BE9["BE-9 shared render"]
    BE10["BE-10 REST cutover"]
    BE11["BE-11 delete app handler"]
  end
  subgraph P4["Phase 4 · Ask the same explain question from an MCP agent"]
    BE12["BE-12 MCP tool rewrite"]
    BE13["BE-13 migrate MCP pins"]
    BE14["BE-14 BREAKING + index"]
    BE15["BE-15 field parity"]
    T2["T-2 e2e cross-interface"]
    T3["T-3 manual BREAKING + agent"]
  end
  subgraph P5["Phase 5 · Close-out"]
    BE16["BE-16 docs A"]
    BE17["BE-17 docs B"]
    BE18["BE-18 tsp move"]
    T4["T-4 manual docs review"]
    T5(["T-5 · close-out & acceptance"])
  end

  K1 --> FE1 & BE1 & BE3
  FE1 --> FE2 --> FE3 --> FE4 --> T1
  BE1 --> BE2 & BE4
  BE1 & BE3 & BE4 --> BE5
  BE5 --> BE6 --> BE7 --> BE8
  BE2 & BE8 --> BE9
  BE9 --> BE10
  BE10 --> BE11
  BE10 --> BE12 --> BE13
  BE12 --> BE14
  BE8 & BE12 & FE3 --> BE15
  BE12 & BE13 & FE3 & T1 --> T2
  BE14 & T2 --> T3
  BE11 & BE13 & BE14 & BE15 & FE4 --> BE16 & BE17
  BE13 --> BE18
  BE16 & BE17 & BE18 --> T4
  BE15 & BE18 & T2 & T3 & T4 --> T5
```

### Phase 0 · Kickoff *(prerequisite; the one cross-cutting step)*

- [x] **K1** — Agree Contracts C1–C10 and the scenario split with the team, settle open questions Q28–Q30, and read `learnings.md` in full (root `CLAUDE.md`, "Memory and learning") #team
    - — · 1.5h
    - completes C1, C2, C3, C4, C5, C6, C7, C8, C9, C10
    - Tests

### Phase 1 · Explain a query from the terminal *(the walking skeleton: an operator runs `archon-search explain` and reads the trace; the CLI is the one new capability and it works over the unchanged `POST /explain`)*

- [x] **FE-1** — Add the command module `cli/explain.py` (not yet registered) modelled on `cli/search.py`: query argument; optional repeatable `--collection` (none sends neither key, one sends `collection`, several send `collections`); `--top-k` sent only when given; `--no-rerank` declared as a plain flag (not `--rerank/--no-rerank`, or the parity check reads the wrong option); `--hyde`, `--rag-fusion`, `--graph-mode`, `--scope-filter` sent only when set; `--json`, `--api-url`, `--api-key`; no range check; module-level `httpx.post` through `_send_or_exit`; every REST error through `_error_message`; its own `_shape_problem`; `--json` is checked before the shape check. Add the request timeout constant in `constants.py` after `EMBED_WAIT_SECONDS` (`EMBED_WAIT_SECONDS` + `SEARCH_TIMEOUT_SECONDS` + a named 5 s margin = 155 s, a plain float) with its pin test, so the first CLI task does not inherit the 65 s search limit #frontend-role
    - Presentation · 4.0h
    - needs K1 · completes C7, S37, S39, S42, S53
    - Tests
        - #unit_test — `test_explain_body_collection_keys_follow_the_number_of_collection_flags` — none sends neither key, one sends `collection`, several send `collections` (S37)
        - #unit_test — `test_explain_sends_top_k_rerank_and_flags_only_when_given` — `top_k` omitted by default (S53), `rerank: false` only with `--no-rerank`, the other flags only when set, no range check
        - #unit_test — `test_explain_json_prints_the_rest_body_sorted_with_clean_stderr` — indent 2, sorted keys; a malformed body still prints under `--json` (S39)
        - #unit_test — `test_explain_prints_a_clear_error_for_every_rest_shape_and_honours_url_and_key` — 422 list, coded 422, plain 422, coded 400, 404, 503 with `(retry after 30s)`, 504, JSON 500, plain-text 500, bare 401, unexpected shape; exit 1; `--api-url` and `--api-key` reach the request (S42); no assertion pins the invalid-name `503` text, which changes in BE-10
        - #unit_test — `test_explain_timeout_is_120_plus_30_plus_a_five_second_margin` — in `tests/test_constants_cli_explain_timeout.py`: pins the 5.0 margin and the 155.0 value, so it cannot pass on any positive margin
- [x] **FE-2** — Render the human output in `cli/explain.py`: each result through `_result_line` with its score breakdown indented below (one null convention), a new near-miss line renderer (`ExplainNearMiss` has no `text`, so `_result_line` is not safe for it), then routing, near-miss and excluded-collection sections on stdout, the RAG Fusion failure reason and the applied flags; `No results found.` with the sections still printed; every server string through `_clean`; `_echo_notes` is not used (it would print each excluded collection a second time on stderr); `acl_gate`, graph provenance and stage timings stay `--json` only; extend the `_clean` docstring in `cli/_helpers.py` to name explain #frontend-role
    - Presentation · 4.0h
    - needs FE-1 · completes C7, S38
    - Tests
        - #unit_test — `test_explain_human_prints_each_result_with_an_indented_breakdown` — the null parts follow one pinned convention (S38)
        - #unit_test — `test_explain_human_renders_near_misses_without_text` — one line each, no trailing empty excerpt
        - #unit_test — `test_explain_human_prints_routing_and_excluded_sections_on_stdout_only` — nothing is echoed to stderr, guarding the `_echo_notes` double print
        - #unit_test — `test_explain_human_prints_no_results_found_and_still_prints_the_sections` — zero results, routing and excluded sections remain
        - #unit_test — `test_explain_human_cleans_control_characters_in_every_server_string` — including routing and candidate names; an ill-shaped nested body exits 1
- [x] **FE-3** — Register `explain` in `cli/main.py` and, in the same task, flip the registry row "S3 Explain" in `tests/parity/registry.py`: CLI claim `identifier: "explain"`, drop the `pending S3` waiver (the REST claim is already live; `service_method` is set in BE-10). Prove the command against the real app for pinned, routed (two collections) and fan-out requests with `cli_against_app` #frontend-role
    - Presentation · 3.0h
    - needs FE-2 · completes C7, S43, S46
    - Tests
        - #unit_test — `test_main_registers_explain_and_help_lists_its_options` — in `tests/cli/test_main.py`; `main.commands["explain"]` exists
        - #integration_test — `test_cli_explain_json_equals_post_explain_pinned_routed_and_fanout` — new `tests/integration/test_cli_explain_real_app.py`; the `--json` stdout equals the REST body (the bridge drops `timeout=`, so this file proves no timeout)
        - #integration_test — `test_cli_explain_human_mode_against_the_real_app_exits_zero` — results and sections print, stderr empty
        - #unit_test — `test_parity_passes_on_live_surfaces` (existing) — the live CLI command is claimed; `test_layer_import_boundary.py` and the CLI startup-latency guard (existing) — `cli/explain.py` imports only `cli/_helpers`, `constants`, `click`, `httpx` and the standard library

### Phase 2 · Wait out a cold start from the terminal *(an operator who runs `explain` right after a server start is told to keep waiting, and told plainly when the CLI gives up)*

- [x] **FE-4** — Add the wait-notice context manager to `cli/_helpers.py` (an `Event` and `join`, not `threading.Timer.cancel()`, so the notice can never appear after the call ended; the delay is a named constant in `constants.py` read at call time, so a test can patch it), wire it into `cli/explain.py`, and add the read-timeout message `No answer after 155 s. The server may still be loading models. Run again.` formatted from the constant (`:g` or `int()`, not `155.0`); a connect timeout still means the server is not running; one stderr line `Still working. Explain can take 2 minutes or more on a cold start.` after about 5 s #frontend-role
    - Presentation · 4.0h
    - needs FE-3 · completes C8, S40, S41
    - Tests
        - #unit_test — `test_wait_notice_prints_once_after_the_delay_and_not_on_a_fast_answer` — the delay constant is patched small (S40)
        - #unit_test — `test_wait_notice_never_prints_after_exit_on_every_path` — normal return, `SystemExit`, `KeyboardInterrupt` and an exception
        - #unit_test — `test_explain_read_timeout_prints_the_stop_message_from_the_constant_and_exits_one` — and a `ConnectTimeout` still prints the not-running text (S41)
        - #integration_test — `test_cli_explain_read_timeout_over_a_real_socket` — `serve_real_app` with a held route and the timeout constant patched small, because the test bridge cannot raise `ReadTimeout`
- [x] **T-1** — Prove the wait notice and the abandon path against a real CLI subprocess in the smoke lane: a purpose-built fake `/explain` server on `serving_in_thread` (a slow answer and a never-answering one), and the `smoke_server` with `smoke_fake_llm.hold()` for the abandoned call. Add the test module under `tests/smoke/` #tester-role
    - — · 4.5h
    - needs FE-4 · completes S40, S41, S55, S60
    - Tests
        - #e2e_test — `test_e2e_explain_cli_prints_the_wait_notice_for_a_slow_answer` — about 7 s; the notice on stderr, the answer on stdout, exit 0 (S55, S40)
        - #e2e_test — `test_e2e_explain_cli_stop_message_against_a_hung_server` — a real 155 s wait, gated by an opt-in env var in the style of `ARCHON_SEARCH_RUN_DOCKER_SMOKE` (the constant is a plain float, so a subprocess cannot shorten it); the shorter proof is FE-4's integration test (S41, S55)
        - #e2e_test — `test_e2e_explain_server_logs_the_disconnect_when_the_cli_is_killed` — `hold()` the fake LLM, start `explain --hyde`, wait until `/api/chat` is requested, kill the CLI, poll `{data_dir}/logs/archon-search.log` for `client disconnected from POST /explain: cancelling the request`; `release()` in a `finally`, because the fake LLM is session-scoped (S60)
        - #manual_test — Cold start on a freshly restarted real server — restart the server, run `archon-search explain` at once in a real terminal: the notice appears after about 5 s and the answer arrives (non-automatable: a real cold weight load has a host- and cache-dependent duration, so it cannot be made to cross 5 s deterministically) (S55)
        - #manual_test — Re-run joins the load still in flight — abandon the CLI mid-load, run it again: the second call joins the weight load, no work is repeated (non-automatable: needs a cold real weight load racing the abandon) (S60)

### Phase 3 · Answer REST explain from the one service *(an API client asking about a mistyped collection name gets `404` and an operator sees every failed explain recorded; the wire stays identical. Enabling tasks BE-1 to BE-9 each land green and unwired; BE-10 is the atomic cutover)*

- [x] **BE-1** — Add the six `ServiceErrorKind` members to `services/service_error.py` (`explain_failed`, `explain_stage_failed`, `embedder_load_failed`, `routing_unavailable`, `graph_mode_multi_collection_unsupported`, `no_collections_available`) with their codes, fixed details (`explain_stage_failed` is the only supplied-detail kind, `<stage> error: <Type>`) and telemetry; move `EXPLAIN_FAILED_DETAIL`, `ROUTING_UNAVAILABLE_DETAIL` and `ROUTING_UNAVAILABLE_CODE` from `server/routes_explain.py` beside the existing constants and re-point every importer (`server/mcp.py`, `server/routes_explain.py`, the tests); add a row per new kind to the two exhaustive tables in `server/routes_search.py` and `server/routes_search_with_context.py` (answer per Q28) #backend-role
    - Use Cases · 3.5h
    - needs K1 · completes C2
    - Tests
        - #unit_test — `test_kind_set_is_the_closed_plan_set` — in `tests/services/test_service_error.py`: the exact set now holds eighteen kinds; `explain_stage_failed` joins the supplied-detail list
        - #unit_test — `test_every_new_kind_has_a_code_a_fixed_detail_and_a_telemetry_status` — the telemetry parametrisation and the kinds loops gain the six; `"explain failed"` and the routing detail join the duplicated-constant guard
        - #integration_test — `test_error_table_covers_every_service_error_kind` — `tests/server/test_routes_search_service_adapter.py` (existing, rewritten): its table gains six rows with the answers decided in Q28
        - #integration_test — `test_routes_search_with_context_error_table` (existing, rewritten) — rows added for the six kinds; the file has no kind-coverage assertion, so the rows are for `assert_never` only
- [x] **BE-2** — Move the explain request and response models and `_final_score` verbatim from `server/routes_explain.py` to `server/schemas.py` (names, docstrings, field order and defaults unchanged, no re-export; `from_pipeline_result`, `from_candidate` and `from_breakdown` move with them for now, because MCP still calls them; `_EXPLAIN_500_DESCRIPTION` stays in the route module). Re-point every importer in code and tests, delete the `mcp.py` → `routes_explain` edge in `tests/test_layer_import_boundary.py` and change its count comment from eight to seven, fix the stale docstring in `_diagnostics.py` (lines 22-23). Place `ExplainRequest` per Q30 #backend-role
    - Interface Adapters · 4.0h
    - needs BE-1 · completes C9, S44, S45
    - Tests
        - #integration_test — `test_openapi_snapshot_matches` (existing) — both snapshots byte-identical after the move; the snapshot embeds the `GraphProvenanceResponse` docstring
        - #unit_test — `test_layer_import_boundary` (existing, rewritten) — the edge is gone, the count comment reads seven, and a stale entry would fail the build
        - #unit_test — the re-pointed importers (existing, rewritten): `tests/test_e1c_be1_diagnostics_graph_provenance.py`, `tests/test_e1c_be2_explain_schema_graph_mode.py`, `tests/test_e1c_be3_pipeline_explain_graph_mode.py`, `tests/test_e1c_be4_routes_explain_wiring.py`, `tests/test_e2h_be7_ppr_explain.py`, `tests/test_routes_explain.py`, `tests/test_sanitized_wire_text_docs.py`, `tests/server/test_be1_shared_constants.py`, `tests/server/test_be2_ppr_schemas.py`, `tests/server/test_no_internal_error_leak_mcp.py`, `tests/server/test_no_internal_error_leak_rest.py`, `tests/server/test_routes_explain.py`, `tests/server/test_routes_explain_schemas.py`, `tests/integration/test_e0c_be3_validation.py` stay green
- [x] **BE-3** — Extract the steps `SearchService` shares with explain into a shared-steps module under `services/` (module functions or a collaborator, the developer's choice, plan C3): `_lookup_collection`, `_map_failures` (the fallback kind becomes a parameter: search keeps `INTERNAL`), `_resolve_hyde` (the kind raised on failure becomes a parameter, S21 needs `explain failed`; the timeout is passed from each service's own module global at call time), `_log_failure` (the event text and `event_type` come from the caller, Q7), `_report_failure`, `_enqueue`, `_elapsed_ms`, `_log_stage_timings`, the stage-timing wrapper (it returns the recorded timings; whether it logs on failure follows Q29) and `_build_acl_gate` (built from a scored candidate as well as a search hit). `_select_embedder` and `_prepare_embedding` stay in `services/search_service.py`. No change to `search` or `search_with_context` #backend-role
    - Use Cases · 5.0h
    - needs K1 · completes C3, S51
    - Tests
        - #unit_test — `test_map_failures_uses_the_callers_fallback_kind` — search still falls back to `INTERNAL`, a caller can pass another kind
        - #unit_test — `test_resolve_hyde_raises_the_callers_failure_kind_and_reads_the_timeout_at_call_time` — patching `search_service_module._SEARCH_TIMEOUT_SECONDS` still takes effect
        - #unit_test — `test_log_failure_uses_the_callers_event_text_and_event_type` — search's log texts and `event_type` stay byte-identical (`search_pipeline_failure`, `search_timeout`, `search: embedder not ready`)
        - #unit_test — `test_stage_timing_helper_returns_the_recorded_timings` and `test_acl_gate_is_built_from_a_scored_candidate` — the new shapes
        - #unit_test — `tests/services/test_search_service.py`, `tests/services/test_search_service_multi.py`, `tests/services/test_search_with_context_service.py`, `tests/test_s391_mcp_search_reranker_score_doc_gap.py` (existing) — stay green; `test_search_service.py` lines 456-466 and `tests/server/test_be1_shared_constants.py` line 56 (`search_service._build_acl_gate`) are re-pointed (existing, rewritten)
- [x] **BE-4** — Add `ExplainCommand` and its normaliser in a new `services/explain_command.py`, modelled on `services/search_command.py` and reusing `normalize_query` and `normalize_collection`: the nine REST field names (no `filters`, `include_metadata`, `acl_context`); neither `collection` nor `collections` is valid and means routing (an explain variant of the collection selection, because `select_collections` rejects "neither"); duplicates removed keeping order; blank name, empty list and both-given rejected; `top_k` default 5, bounds and `top_k_max`; `max_fanout`; `rerank` false with several collections; `scope_filter` syntax; `graph_mode` rules including rule 12 (`graph_mode` with any `collections` list, one name included, raises the new kind); REST's effective validation order #backend-role
    - Use Cases · 4.0h
    - needs BE-1 · completes C1, C2, S12, S13, S14, S15, S16, S17, S18, S53
    - Tests
        - #unit_test — `test_explain_normaliser_validation_order_is_rest_effective_order` — field rules, then model rules, then handler-body rules; the first failing rule wins (S16)
        - #unit_test — `test_explain_normaliser_rejects_blank_query_empty_list_blank_name_and_both_collection_keys` — and strips the query (S12, S14)
        - #unit_test — `test_explain_normaliser_dedupes_names_and_applies_top_k_default_five_and_the_shared_limit_texts` — `top_k must be at least 1`, `top_k_exceeded_detail`, `fanout_exceeded_detail` (S14, S15, S53)
        - #unit_test — `test_explain_normaliser_rejects_no_rerank_with_several_collections_and_every_graph_mode_rule` — the S13 text, then `scope_filter_graph_mode_incompatible`, `invalid_graph_mode`, `graph_disabled`, and rule 12 for a one-name list; an invalid `scope_filter` is the coded kind (S13, S17, S18)
- [x] **BE-5** — Add `ExplainService.explain` and `ExplainOutcome` in a new `services/explain_service.py`, pinned-collection path, plus `build_explain_service` and `build_explain_service_from_state` in `services/container.py`: collection lookup through the shared step (search's name check included, so an invalid name is `not_found` before any store call, Q4); embedder through `EmbedderCache.get_or_load` with no search budget and no keyword-only degrade, falling back to `pipeline.global_embedder` with one warning when `app.state` has no cache; `EmbedderNotReadyError` is the `embedder_not_ready` kind, any other load failure `embedder_load_failed`; HyDE with `embedder_warm=True`, capped at 30 s; `SearchPipeline.explain` with `collection`, `top_k`, `rerank`; the outcome carries results each with a service-built `acl_gate`, near-misses as raw candidates, `collection`, `embedding_model` (never empty), the derived `hyde_*`, `rag_fusion_*` and `graph_*` fields and the returned `stage_timings_ms`; `GraphCommunitiesNotBuiltError` is rendered from its typed collection, never `str(exc)`; failures are `ServiceError` only, `CancelledError` and every `BaseException` pass through; explain keeps REST's log lines (`explain failed for ...`, `explain stage ... failed`, Q7) #backend-role
    - Use Cases · 6.0h
    - needs BE-1, BE-3, BE-4 · completes C1, C3, S4, S7, S9, S11, S19, S20, S21, S22, S23, S26, S27, S30, S31, S35
    - Tests
        - #unit_test — `test_explain_service_pinned_returns_outcome_with_filled_embedding_model_and_acl_gate_on_results_only` — near-misses carry no gate (S4, S31)
        - #unit_test — `test_explain_service_waits_for_the_embedder_with_no_budget_and_runs_hyde_warm` — and `test_explain_service_without_an_embedder_cache_uses_the_global_embedder_and_warns` (S22)
        - #unit_test — `test_explain_service_maps_every_pinned_path_failure_to_its_kind` — unknown and invalid name `not_found` with no store call (S7, S11), metadata failure, communities not built (S19), `embedder_not_ready` (S23), `embedder_load_failed`, stage error (S26), unexpected `explain failed`, HyDE failure `explain failed` not `search failed` (S21, S27)
        - #unit_test — `test_explain_service_rerank_false_echoes_false_with_null_reranker_scores` (S35) and `test_explain_service_does_not_swallow_cancelled_error`
        - #unit_test — `test_container_builds_the_explain_service_per_call_from_state` — in `tests/services/test_container.py` (existing, rewritten): per-call state, missing attributes
        - #integration_test — `test_explain_service_real_app_pinned_graph_hyde_and_stage_timings` — new `tests/integration/test_explain_service_real_app.py` (pattern of `test_swc_service_real_app.py`): graph mode with built communities suppresses HyDE and bypasses RAG Fusion (S20), a failing generator (S21), a cold embedder with `install_cold_embedder_build` (S22), the cache raising `EmbedderNotReadyError` (S23), stage timings span the whole flow and are omitted when the feature is off (S30), ACL provenance including an unrecognised source (S31)
- [x] **BE-6** — Add the fan-out path to `ExplainService.explain` (the `collections` list): HyDE with `embedder_warm` on `pipeline.global_embedder` (a fan-out never uses the embedder cache); `SearchPipeline.explain` with the collections and no embedder; unusable names come back as `excluded_collections` (`not_found`, `embedding_model_mismatch`); every name unknown is `not_found`; `FanoutTimeoutError` is the `timeout` kind; `collection` empty and `routing` null; `embedding_model` is the configured model; `stage_timings_ms` present when enabled #backend-role
    - Use Cases · 3.0h
    - needs BE-5 · completes S3, S5, S6, S25
    - Tests
        - #unit_test — `test_explain_service_fanout_returns_empty_collection_null_routing_and_configured_model` (S3)
        - #unit_test — `test_explain_service_fanout_excludes_unusable_names_and_serves_the_rest` — and all names unknown is `not_found` with nothing echoed (S5, S6)
        - #unit_test — `test_explain_service_fanout_timeout_is_the_timeout_kind` (S25)
        - #integration_test — `test_explain_service_real_app_fanout_two_collections_one_on_another_model` — a second `active_embedding_model` as in `test_hyde_per_collection_embedder.py`; a tiny `fanout_timeout_seconds` for the timeout (S3, S5, S25)
- [x] **BE-7** — Add the routed path (no collection given) to `ExplainService.explain`, moved from the two adapters: list the namespace collections, embed the query with the public `pipeline.global_embedder`, rank with `MultiCollectionRouter.rank_with_scores` inside the timing envelope; the typed routing record is built once; routing failure is `routing_unavailable`, an empty namespace is `no_collections_available`; the chosen collection's embedder goes through the same step as BE-5; the routing vector is reused as `query_vector` only when HyDE produced no vector, `graph_mode` is absent and the chosen collection's model equals the configured model (Q1) #backend-role
    - Use Cases · 4.0h
    - needs BE-6 · completes S2, S8, S10, S52
    - Tests
        - #unit_test — `test_explain_service_routed_returns_routing_with_chosen_threshold_and_nullable_centroids` — and `collection` and `embedding_model` are the chosen collection's (S2)
        - #unit_test — `test_explain_service_routing_failure_and_empty_namespace_are_their_kinds` (S8, S10)
        - #unit_test — `test_explain_service_embeds_once_only_under_the_three_reuse_conditions` — a spy on `embed_one` and on the `query_vector` passed to `pipeline.explain`; embeds twice when HyDE gave a vector, `graph_mode` is set or the model differs (S52)
        - #integration_test — `test_explain_service_real_app_routed_results_equal_the_embed_twice_path` — equal results (S52); the stub embedders return zero vectors, so this equality is weak and the unit spy carries the proof
- [x] **BE-8** — Record explain telemetry in the service with the label `explain`, once per outcome, through the existing `TelemetryEntry.from_explain_result` and `TelemetryEntry.from_error(endpoint=EndpointKind.explain, ...)` (no `query` parameter, no doc ids, `collection` empty for a fan-out); statuses per Q8: a fan-out timeout is `timeout`, every other recorded failure is `internal_error` (`explain_failed`, `explain_stage_failed`, `routing_unavailable`, metadata-store failure, `embedder_not_ready`, `embedder_load_failed`); a validation error, `not_found` and communities-not-built are never recorded; a writer failure never aborts the response #backend-role
    - Use Cases · 3.5h
    - needs BE-7 · completes C4, S28, S29
    - Tests
        - #unit_test — `test_explain_service_records_one_entry_per_success_with_label_explain_and_no_query` — single, routed and fan-out; empty `collection` for a fan-out (S28)
        - #unit_test — `test_explain_service_records_the_status_of_each_failure_kind` — `timeout` for the fan-out timeout, `internal_error` for the others, nothing for validation, `not_found` and communities-not-built (S29)
        - #unit_test — `test_explain_service_telemetry_writer_failure_never_aborts_the_response` (S28)
        - #integration_test — `test_explain_service_real_app_writes_one_jsonl_entry_without_the_query` — `telemetry_enabled=True`; the entry holds no query text (S28, S29)
- [x] **BE-9** — Add the one render from `ExplainOutcome` to the explain response in `server/schemas.py` (C9), which REST and MCP will both call (`stage_timings_ms` stays `None` when off; the REST route drops the key, as today), and make the request model's validators call the service normaliser rules so each text lives once. The old constructors stay beside it until BE-13 #backend-role
    - Interface Adapters · 3.5h
    - needs BE-2, BE-8 · completes C9
    - Tests
        - #unit_test — `test_render_maps_every_outcome_field_to_the_response` — results with `acl_gate`, near-misses without `text` or `acl_gate`, routing, excluded collections, derived fields
        - #unit_test — `test_render_keeps_nulls_and_leaves_stage_timings_none_when_off`
        - #unit_test — `test_request_validators_use_the_normaliser_texts_and_keep_the_framework_422_list` — a model-level 422 body is unchanged (S54)
- [x] **BE-10** — Cut `POST /explain` over to the service in `server/routes_explain.py`, as one atomic task: caller from `caller_identity`; service built per request; one `_error_response` table over all eighteen kinds with `assert_never` (`embedder_not_ready` with `Retry-After: 30` and its code, `embedder_load_failed` as the plain-text 500 it gets today, an invalid collection name `404 collection not found`); `_render_outcome` (`model_dump(mode="json")`, `stage_timings_ms` dropped when `None`); `_call_normaliser` written out in the module (boundary rule 2); the handler keeps the name `explain_endpoint` and its docstring verbatim; delete the old logic, the `_SEARCH_TIMEOUT_SECONDS` alias and the comment above `_EXPLAIN_500_DESCRIPTION` that names the app-wide handler (the description string stays). Same change: re-point the alias patches in `tests/integration/test_disconnect_cancels_provider_call_e2e.py` (lines 88-96, to the explain service module) and `tests/test_routes_explain.py` (line 723); delete the two `routes_explain` entries in `tests/test_no_wire_str_exc.py`; add `routes_explain.py` to the whole-module list in `tests/test_adapter_thinness.py`; set `service_method` in the registry row #backend-role
    - Interface Adapters · 7.0h
    - needs BE-9 · completes C5, S11, S29, S36, S44, S46, S48, S49, S54
    - Tests
        - #integration_test — `test_explain_invalid_collection_name_is_404_with_no_store_call` — `bad name!` answers `404 collection not found`, `lookup.assert_not_called()`, not logged or recorded as a failure (S11)
        - #integration_test — `test_explain_rest_failure_statuses_and_bodies_are_unchanged` — 400 coded `invalid_scope_filter`, `404 no collections available`, `503 metadata_store_error` and `service_unavailable` without `Retry-After`, 504 `Search timed out`, JSON 500 `<stage> error: <Type>` and `explain failed`, `422 graph_communities_not_built`, `503 embedder_not_ready` with `Retry-After: 30` from the route's own table (S23, S25, S26, S27)
        - #integration_test — `test_explain_rest_records_the_new_telemetry_statuses` — a fan-out timeout is `timeout`; `embedder_not_ready` and `embedder_load_failed` are now recorded (S29)
        - #unit_test — `test_openapi_snapshot_matches` (existing) — both snapshots still byte-identical and equal; REST's own 422 body, query echo included, unchanged (S44, S54)
        - #unit_test — `test_no_wire_str_exc`, `test_adapter_thinness` (existing, rewritten) — the entries are deleted, no stale entry remains, the route imports none of the forbidden service modules (S48, S49)
        - #unit_test — `tests/server/test_no_internal_error_leak_rest.py` lines 297-312 (existing, rewritten) — the embedder-load failure still answers the plain-text 500, and one `internal_error` entry is now recorded; `tests/server/test_routes_explain.py`, `tests/server/test_search_explain_error_contract.py`, the real-app e1c, e2h, `acl_gate` and observability tests (existing) stay green; `tests/integration/test_disconnect_cancels_provider_call_e2e.py` still cancels the provider call (S36)
- [x] **BE-11** — Delete the app-wide `EmbedderNotReadyError` handler in `server/app.py` (lines 1509-1536) with its registration, its docstring and the imports only it uses (`EmbedderNotReadyError`, `EMBEDDER_NOT_READY_CODE`, `EMBEDDER_NOT_READY_DETAIL`, `RETRY_AFTER_SECONDS`, `JSONResponse`); every other `get_or_load` caller already handles the error (`routes_jobs.py`, `routes_export.py`, `description_writer.py`, the search routes through the service, MCP). Reword the two tests that credit `/explain` to the handler #backend-role
    - Interface Adapters · 1.5h
    - needs BE-10 · completes S23
    - Tests
        - #integration_test — `test_embedder_not_ready_retry_after` (existing, rewritten) — `tests/server/test_embedder_not_ready_retry_after.py` lines 37-41: the explain `503` with `Retry-After: 30` and code `embedder_not_ready` now comes from the route's own table, the expectation holds
        - #integration_test — `tests/test_c1_bug_repros.py` lines 876-921 (existing, rewritten) — wording only; the ingest and export routes still answer their own `embedder_not_ready`

### Phase 4 · Ask the same explain question from an MCP agent *(the same query on REST, MCP and the CLI returns the same trace; the MCP agent gets `embedding_model` and `stage_timings_ms`)*

- [x] **BE-12** — Rewrite the MCP `explain` tool in `server/mcp.py` as an adapter on a lazily built service shared with `search`: identity resolved first and refused before anything is built (`get_http_request` stays a module attribute); no config answers the fixed `explain failed` with `internal_error` and a log line modelled on `search_service_unavailable`, with no `default_collection` fallback and no default config; `McpErrorResponse(error=detail, code=code)` with no per-kind branch; the shared render from BE-9; the six codes unchanged and a rejected query never echoed; a response that fails its own schema still answers `schema_validation_error`. Delete the tool's own validation, routing, embedder, HyDE, timings and telemetry and the helpers only explain used (`_enqueue_internal_error`, `_validate_scope_filter` with the `_check_scope_filter` import, `_resolve_embedder_by_model`, the `_SEARCH_TIMEOUT_SECONDS` alias); keep `_INVALID_EXPLAIN_RESPONSE_DETAIL`, `_ERR_SCHEMA` and the `EMBEDDER_NOT_READY_*` names the ingest tools use. Fix the `create_app` docstring (lines 525-526) and the comment at line 247. Same change as BE-13: delete the three `mcp.py` entries in `tests/test_no_wire_str_exc.py`, add `explain` to the scanned tools in `tests/test_adapter_thinness.py` and switch its "other tool" fixtures, drop `mcp` from the disconnect fixture, delete the stale-alias guard in `tests/server/test_mcp_search_service.py` (line 329) #backend-role
    - Interface Adapters · 6.0h
    - needs BE-10 · completes C6, S3, S32, S33, S34, S36, S48, S49
    - Tests
        - #unit_test — `test_mcp_explain_without_config_answers_explain_failed_and_logs` — no `default_collection` fallback (S32); `test_mcp_explain_without_identity_is_refused_before_a_service_is_built` (S33)
        - #unit_test — `test_mcp_explain_keeps_its_six_codes_and_never_echoes_the_query` — `invalid_graph_mode`, `graph_disabled`, `scope_filter_graph_mode_incompatible`, `graph_mode_multi_collection_unsupported`, `timeout`, `embedder_not_ready`; the other three graph texts are now REST's; a schema-failing response answers `schema_validation_error` (S34)
        - #integration_test — `test_mcp_explain_fanout_has_embedding_model_stage_timings_and_telemetry` — all three new on the fan-out path (S3, S28, S30)
        - #unit_test — `test_no_wire_str_exc`, `test_adapter_thinness` (existing, rewritten) — the tool body imports none of the forbidden service modules (S48, S49)
- [ ] **BE-13** — Migrate every test that pins the old MCP explain, rewriting each against the new behaviour and not re-pinning it; first write the characterization tests the plan asks for (S50), each asserting what the old tool does today — a fan-out success that writes no telemetry, a fan-out answer with no `stage_timings_ms`, an unchecked blank query on fan-out, the `default_collection` fallback, the `Collection 'x' not found` echo — then flip each to the new behaviour. Delete `from_pipeline_result`, `from_candidate` and `from_breakdown` once no caller remains. Files: `tests/server/test_mcp_explain.py` (builds the app with no config; the parity checks there drop their `embedding_model` exclusion), `tests/test_mcp.py` (lines 577, 710, 1471, 1501), `tests/server/test_no_internal_error_leak_mcp.py` (lines 380-381), `tests/test_e1c_be6_mcp_explain_graph_mode.py`, `tests/test_e2a_be12_mcp_scope_filter.py`, `tests/server/test_mcp_embedder_dispatch.py`, `tests/server/test_mcp_namespace_propagation_be5.py`, `tests/server/test_mcp_telemetry.py`, `tests/integration/test_mcp_error_paths.py`, `tests/integration/test_mcp_slice2_be7.py`, `tests/integration/test_mcp_smoke_t1.py`, `tests/integration/test_e0c_be3_validation.py` (lines 236-258), and the MCP explain tests inside `tests/server/test_routes_explain.py` (lines 1802, 1927); every test calling the old constructors moves to the shared render. Mocked pipelines need `pipeline.global_embedder.embed_one` as an `AsyncMock` (MCP used the private `_global_embedder`) #backend-role
    - Interface Adapters · 6.0h
    - needs BE-12 · completes S50
    - Tests
        - #unit_test — `test_mcp_explain_parity_with_rest_includes_embedding_model` — `tests/server/test_mcp_explain.py` (existing, rewritten): REST and MCP answers equal, one embedding call under the Q1 conditions
        - #unit_test — `test_mcp_explain_rejects_blank_query_on_fanout_with_the_rules_own_text` — replaces the generic `invalid explain request`, now also on fan-out, never echoed (S12)
        - #integration_test — `test_mcp_explain_not_found_text_is_the_fixed_one` — `collection not found`, no caller name echoed, for an invalid name too (S7, S11)
        - #integration_test — `test_mcp_explain_metadata_and_routing_failures_are_their_own_codes` — `metadata_store_error` and `service_unavailable`, no longer `internal_error` (S9, S10)
- [ ] **BE-14** — Write the `BREAKING.md` entries newest-first under `[next release]`: eleven MCP behaviour changes (the brief's nine, the error texts, the error telemetry, Q22) and two REST entries (the invalid-`collection` `404`, Q4, and the telemetry-status change, Q8); annotate the statements that turn false (lines 262, 313, 343, 387 and the older entry near line 2473). Add the migration-index rows from NR-93 in `Documentation/MigrationGuide/03_breaking_changes_index.md` and annotate NR-71, NR-74 and NR-76; every new level-3 heading needs its index row in the same change #backend-role
    - Use Cases · 4.0h
    - needs BE-12 · completes S56
    - Tests
        - #unit_test — `test_removed_engine_repo_guard.py`, `test_sanitized_wire_text_docs.py`, `test_mcp_tool_count_docs.py` (existing) — no unindexed `BREAKING.md` heading, the 65-heading allowlist pin still holds (rewording an annotated heading in place breaks it, so annotate by adding text), the routing detail is still quoted
- [ ] **BE-15** — Add the third field-parity surface set in `tests/parity/field_parity.py` (`EXPLAIN_SURFACES`) with the `EXPLAIN_*` tables in `tests/parity/field_registry.py`: nine request fields across the command, REST, MCP and the CLI (`rerank` maps with `cli_option: "--no-rerank"`, accepted with no waiver, Q15); response leaves across the outcome, REST and MCP with a reasoned waiver for each service-only leaf; the MCP response model is the REST `ExplainResponse` #backend-role
    - Frameworks & Drivers · 4.0h
    - needs BE-8, BE-12, FE-3 · completes C10, S46, S47
    - Tests
        - #unit_test — `test_explain_request_fields_map_across_command_rest_mcp_and_cli` — in `tests/parity/test_field_parity.py`; no unexplained waiver (S47)
        - #unit_test — `test_explain_response_leaves_match_outcome_rest_and_mcp_with_reasoned_waivers`
        - #unit_test — `test_parity_passes_on_live_surfaces` (existing) — the Explain row claims `POST /explain`, MCP `explain` and CLI `explain` with no waiver (S46)
- [ ] **T-2** — Prove one query through REST, `fastmcp.Client` and the CLI `--json` against a real server, in a new `tests/smoke/test_explain.py` (templates: `test_four_interface_parity.py`, `test_search_with_context.py`, the REST-only `test_e2e_explain_acl_gate_always_present` in `test_rest.py`): a module-scoped second collection (pattern of `swc_collection`) for routing; `smoke_topk` or a dedicated collection with `top_k` 1 for near-misses. Then re-measure the smoke floor once in `test_rest.py` (`_EXPECTED_MIN_PASSED`, its comment and `_CHILD_SUITE_TIMEOUT_S`, covering this module and T-1's) and add a positive control by name; extend `tests/smoke/test_conftest.py` and `test_t3_guards_fail_in_real_pytest_run.py` only if a shared fixture moves to `conftest.py` #tester-role
    - — · 6.0h
    - needs BE-12, BE-13, FE-3, T-1 · completes S1, S2, S3, S4
    - Tests
        - #e2e_test — `test_e2e_explain_pinned_same_answer_on_rest_mcp_and_cli_json` — after a warm-up call; the CLI stdout equals the REST body, MCP within the 1e-3 score tolerance, `stage_timings_ms` compared by key shape, `embedding_model` filled on MCP (S1)
        - #e2e_test — `test_e2e_explain_routed_returns_routing_on_every_interface` — structural assertions, not a fixed winner, because other smoke modules leave collections in the namespace (S2)
        - #e2e_test — `test_e2e_explain_fanout_has_empty_collection_null_routing_and_stage_timings` (S3)
        - #e2e_test — `test_e2e_explain_top_k_one_returns_near_misses_without_text_or_acl_gate_on_every_interface` (S4)
        - #e2e_test — `test_e2e_explain_cli_human_mode_exits_zero_with_clean_output` — result lines match `_RESULT_LINE`, no escape characters, empty stderr, and the `--json` stdout parses with `json.loads`
- [ ] **T-3** — Review the change inventory and the agent experience by hand #tester-role
    - — · 2.0h
    - needs BE-14, T-2 · completes S56, S59
    - Tests
        - #manual_test — `BREAKING.md` and migration index against the full inventory — every one of the eleven MCP changes and the two REST changes has an entry and an index row, the "explain is unchanged" lines are annotated, the not-found entries say an invalid collection name is `not_found` on MCP and `404` on REST; record the result in the Close-out note (non-automatable: completeness against a prose inventory; the heading-to-index count is already guarded by `test_removed_engine_repo_guard.py`) (S56)
        - #manual_test — Terminal text, `jq` piping and a real MCP agent — read the CLI text, pipe `--json` through `jq`, call `explain` from a real agent and check it uses the filled `embedding_model` and `stage_timings_ms` (non-automatable: human readability and an LLM agent; the parse of the JSON and the human-mode output are automated in T-2) (S59)

### Phase 5 · Close-out *(documentation is split into three tasks so each can be reviewed; create-tasks rule 7 allows only Kickoff and Close-out as non-slice phases)*

- [ ] **BE-16** — Update the architecture and ADR docs per the plan's Documentation update list: ADR 20 (a new dated Amendment: the explain service, the six kinds, the schema move, the deleted allowlist edge, the deleted aliases, the deleted app-wide handler, and that explain has no 30 s search budget; line 99 stays), `Documentation/Architecture/` 110, 120, 140, 520, 600, 990 (the explain-page row, the interface-parity row, and the `Last reviewed` and `Next review` dates of every doc this slice edits), 210, 160, 200, and a re-check of 150 #backend-role
    - Use Cases · 4.0h
    - needs BE-11, BE-13, BE-14, BE-15, FE-4 · completes S57
    - Tests
- [ ] **BE-17** — Update the guides, manual and repo docs per the plan's Documentation update list: `Documentation/DeveloperGuide/` 05, 06, 07, 01; `Documentation/UserManual/` 80 (a CLI section, the request table, the MCP section, the status codes, `Last reviewed` and `Next review`), 120, 30, 00; `Documentation/OperatorGuide/90_incident_runbook.md`; `README.md`; root `CLAUDE.md`, `AGENTS.md` and `tests/CLAUDE.md`; amend the brief ([03_explain-brief.md](./03_explain-brief.md): the difference count, the nine MCP changes, "REST is unchanged", D5 → D10, the 120 s wording, the `graph_mode` rule); tick roadmap S3 in `roadmap.md` and add its Plan and Tasks links #backend-role
    - Use Cases · 5.0h
    - needs BE-11, BE-13, BE-14, BE-15, FE-4 · completes S57
    - Tests
- [ ] **BE-18** — Move the draft contract files of this slice (`03_explain-c*.tsp` in this folder and the one in `api-contracts/`) to `tsp_contract/` with the emitted `.openapi.yaml` beside them, as root `CLAUDE.md` prescribes; compile the core files with `tsp compile --no-emit` and the REST file with the `@typespec/openapi3` emitter (TypeSpec 1.17.0); check the emitted component names against the real snapshots (the S2 draft had mismatched names) #backend-role
    - Frameworks & Drivers · 2.5h
    - needs BE-13 · completes C1, C2, C3, C4, C5, C6, C7, C8, C9, C10
    - Tests
- [ ] **T-4** — Review the docs for stale claims by hand #tester-role
    - — · 2.0h
    - needs BE-16, BE-17, BE-18 · completes S57
    - Tests
        - #manual_test — Stale-claim searches — case-insensitive greps over `Documentation/`, `README.md` and `archon-search.toml.example` (excluding `BREAKING.md`, the ADRs, `Backlog/` and `Completed/`, which legitimately hold the old text): "explain" with no CLI command, MCP "no entry" for a successful multi-collection explain (`UserManual/120_telemetry.md` line 37), `routes_explain` as the schema home, "explain is unchanged", "keeps its default-collection fallback", "still 503 for an invalid collection"; record the result in the Close-out note (non-automatable: the history files legitimately contain the old text, so a scripted check would need an exclusion list) (S57)
- [ ] **T-5** — Project close-out & acceptance fact-check #tester-role
    - — · 4.0h
    - needs BE-15, BE-18, T-2, T-3, T-4 · completes (acceptance gate), S58
    - Tests
    - Duties
        - Update all documentation per [03_explain-team-plan.md](./03_explain-team-plan.md)'s "Documentation update" section — project docs, user manuals, architecture docs, `CLAUDE.md`, `AGENTS.md`, etc. — and update `learnings.md` as root `CLAUDE.md` requires (read first; it holds 29 of its 30 lines, so merge or compress before adding; each line under 256 characters).
        - Fix all build / compiler warnings, if any.
        - Run the full test suite (`uv run pytest`, `uvx ruff@0.17.3 check .`, the 85% coverage gate); fix every failing test, including any unrelated to this feature.
        - Validate every Acceptance criterion of the plan one-by-one with a fact check — no assumptions; confirm each is genuinely done.

**Critical path:** K1 → BE-1 → BE-4 → BE-5 → BE-6 → BE-7 → BE-8 → BE-9 → BE-10 → BE-12 → BE-13 → T-2 → T-3 → T-5.

---

## Decisions taken

- **The CLI ships first, against the unchanged REST route (Phase 1).** `POST /explain` already serves pinned, routed and fan-out calls and the plan freezes its wire, so the CLI has no coupling to the service refactor; the one REST change that reaches it (`503` → `404` for an invalid name) prints as `Error: ...` either way, so no CLI test pins it.
- **The 155 s constant and its pin test land in FE-1, not FE-4.** Reusing `CLI_SEARCH_REQUEST_TIMEOUT_SECONDS` would cut a cold start at 65 s. The notice and the stop message follow in Phase 2.
- **REST is cut over before MCP, as two atomic groups (BE-10, then BE-12 + BE-13).** The plan's step list and the code show one `assert_never` table, one validation block and one recorder envelope spanning every branch, so a path-by-path or kind-by-kind cutover would need dual validation and could not delete the alias, the thinness exemptions or the handler until the last branch moved. REST first keeps the large REST suite as the characterization net.
- **The app-wide handler deletion is its own task (BE-11),** not part of BE-10: it is independent once the route maps the error itself, and it shrinks the atomic group.
- **No tester task sits in Phase 3.** The cross-interface proof (T-2) cannot go green before BE-12, because MCP explain returns an empty `embedding_model` until then; Phase 3's behaviour is proved by BE-5 to BE-10's integration tests and the unchanged snapshots.
- **The smoke floor in `test_rest.py` is re-measured once, in T-2,** after T-1 and T-2 have both added tests (the floor is a minimum, so T-1 alone does not break it).
- **S60 and S55 are partly automated.** The notice, the abandon log line and the stop message are e2e tests (the 155 s run is opt-in); only the real cold weight load and the "re-run joins the load" check stay manual.

## Plan corrections

Found while grounding this file in the code; none changes a decision, all change a task.

- **C3 says the lookup, failure mapping and HyDE steps are "reused as they are".** They are not: `_map_failures` falls back to `INTERNAL` ("search failed"), `_resolve_hyde` raises `HYDE_FAILED` ("search failed", while S21 needs `explain failed`), and `_log_failure` hard-codes search's event texts. BE-3 parameterises all three; with the five variants the plan names, seven steps differ.
- **`SearchService` has more private steps than the plan lists** (`_prepare_embedding`, `_FailureTarget`, `_single_target`, `_multi_target`, `_discard_abandoned_load`, `_top_k_kwargs`). They stay in `search_service.py`.
- **The plan's kind-coverage test in `tests/server/test_routes_search_with_context.py` (line 176) does not exist:** its `_ERROR_TABLE` already omits four kinds. Only `tests/server/test_routes_search_service_adapter.py` (line 157) asserts `{row[0] ...} == set(ServiceErrorKind)`.
- **Tests the plan's rewrite list misses:** `tests/server/test_be1_shared_constants.py` line 56 (calls `search_service._build_acl_gate`), `tests/test_sanitized_wire_text_docs.py` line 253 (reads `routes_explain._EXPLAIN_500_DESCRIPTION`), and the MCP explain tests named in BE-13 beyond `test_mcp.py`, `test_mcp_explain.py`, `test_mcp_search_service.py` and `test_no_internal_error_leak_mcp.py`.
- **Explain uses the public `pipeline.global_embedder`; MCP used the private `_global_embedder`.** Mocked pipelines in the rewritten MCP tests must set the public one, as an `AsyncMock` for `embed_one`, or routing fails as `routing_unavailable`.
- **`assert_never` is not enforced by a type checker** (`pyproject.toml` has no mypy or pyright; CI runs ruff only); the runtime kind-coverage test is the only guard.

## Open questions

Numbering continues from the plan (Q1–Q27). Reconcile with the plan before the affected task starts.

- **Q28 — What do `POST /search` and `POST /search-with-context` answer for the six explain-only kinds?** Both tables end with `assert_never` and must be exhaustive, but neither flow can raise these kinds. Proposed default, to confirm before BE-1: each unreachable row answers as the existing `internal` row does (a JSON 500 with the kind's fixed detail); the plan does not say.
- **Q29 — Does the shared stage-timing wrapper log an INFO "stage timings" record on a failed explain call?** The wrapper logs on failure as well as on success (`search_service.py` lines 318-321); REST explain logs only on success today (`routes_explain.py` lines 750-760). Sharing it adds a log-only record on explain failures when the feature is on. Proposed default for BE-3: keep REST's behaviour (success only) through a parameter.
- **Q30 — Where do `ExplainRequest` and the normaliser rules its validators call live?** The plan puts `ExplainRequest` in `server/schemas.py` and `_call_normaliser` in `routes_explain.py`, and says the request model's validators call the service normaliser rules. The backend investigation flags that the boundary rule on route imports may bar this split; the alternative is to keep `ExplainRequest` in the route module, as `SearchRequest` is, or to place the helper in `server/schemas.py`. Settle in BE-2 and BE-9.
