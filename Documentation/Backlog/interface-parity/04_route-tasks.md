---
feature: Route on one shared service across REST, MCP and CLI
plan: 04_route-team-plan.md
status: draft        # draft → in-progress → done
---

# 04-ROUTE · Route on one shared service across REST, MCP and CLI — Task Breakdown

**Story Points:** 20 — estimated 2026-11-10 with /estimate

**How to read this file**

- This is the **order view** for `04_route-team-plan.md` — every task is a single-role checkbox in execution order, opening with a dependency graph.
- **Phases are vertical slices**, one per outcome: Phase 1 the CLI over the unchanged REST route (the walking skeleton), Phase 2 a slow or cold-start routing call handled on the CLI, Phase 3 REST answered by the one service, Phase 4 the MCP cutover with its guards and the cross-interface proof, Phase 5 the Close-out phase. No separate "integrate" phase. Sliced with the `vertical-slicer` skill (behaviour-first order, four-part verticality test and smell check applied). Honest limits: (a) there is no data or migration foundation (plan *Data* is skipped), so the skeleton carries none; (b) the CLI is the one new capability for an operator and `POST /route` already works for every case the CLI needs, so it ships first with no service behind it (the frontend investigation found no coupling to the refactor); (c) Phase 3 is a behaviour-preserving cutover whose only caller-visible changes are the request-id and CORS headers on the plain-text `500` (plan Q25), the logged traceback and a service that records telemetry on every outcome — it is a slice because those are real, testable changes for an API client and an operator, not because it adds a new capability.
- Each task carries the **role tag at the end of its title line**, then sub-bullets: **layer · estimate** (decimal hours), **needs · completes**, and a **Tests** block. **needs** = predecessor tasks; **completes** = the scenario `S#` or contract `C#` (from the plan) it makes true or realises. A scenario that spans slices is listed by every task that makes part of it true (for example S7 and S8: the CLI in Phase 1, the service in Phase 3, MCP in Phase 4).
- **Tests** are tagged by level. **Unit and integration tests belong to the implementing dev** (test-first); **e2e and manual tests are the tester's tasks**. Kickoff and close-out write no tests. A test that already exists and must stay green is marked `(existing)`; `(existing, rewritten)` marks a test whose assertion, import or patch target changes with the task.
- IDs (`BE-#`/`FE-#`/`T-#`/`K#`) are this file's traceability thread; `S#`/`C#`/`Q#` are defined in the plan. This file raises no new open question (see **Open questions**).
- The **Frontend** role is the CLI (Presentation); there is no browser UI. Every server-side layer is **Backend**.
- **Plain terms:** *service* = `RouteService`; *seam* = the module-level name a test patches (`_build_router` in the service module); *pin* = an existing test that asserts today's behaviour; *characterization test* = a pin written against the old handler before it is extracted; *cutover* = the change that turns the new behaviour on and deletes the old.
- **Test-run rule (root `CLAUDE.md`/`tests/CLAUDE.md`):** before any pytest run, check that no pytest worker is alive with `ps -Ao args= | grep -E '[/]bin/pytest|[u]v run pytest'`; one pytest run at a time; the FE and BE tracks may run in parallel as work, not as concurrent test runs. The smoke lane is `uv run pytest tests/smoke/ --no-cov`, local only, never `-n auto`.
- **Ordering rules from the code (not the plan's prose):** (1) the two new kinds (BE-2) land before the command normaliser (BE-5) and the service (BE-6), because `route_command.py` raises `VALIDATION` and the service raises both new kinds; (2) the routing constants land in FE-1 with the CLI timeout, because the CLI constant is derived from `ROUTING_TIMEOUT_SECONDS` and the service (BE-6) reads it; (3) the CLI command registers only together with its registry claim (FE-3), because `tests/parity/test_parity.py::test_parity_passes_on_live_surfaces` reports a live CLI command no claim names as `UNCLAIMED_SURFACE`; for the same reason the MCP claim lands with the tool (BE-10); (4) the characterization tests (BE-1) land before anything edits `routes_route.py` (BE-4 onwards); (5) the six old test files re-point in BE-9 together with the rewrite, because without it they fail with `AttributeError` on the deleted `_build_router`; (6) `RouteService` imports `path_to_collection_name` and `asyncio` as module names (BE-6), because `tests/server/test_routes_route_telemetry.py` line 98 and `tests/test_routes_e2e.py` `test_E3_5b_timeout_returns_504` patch them on the module that uses them; (7) the tool count changes (BE-11) land in the same change as the tool (BE-10), because `tests/test_mcp_tool_count_docs.py` and `tests/test_readme_contract.py` derive the counts from code and the docs together.
- **Atomic groups (land together):** BE-9 (the REST route rewrite, the six re-pointed test files, the two deleted tests, the guard-test entries and the registry `service_method`; develop test-first as several local commits, merge as one change); BE-10 + BE-11 (the MCP tool and every pin of the tool count; about 9.5 h). Edit-collision note (merge-conflict risk only, no `needs` edge): `services/service_error.py` (BE-2); `server/schemas.py` (BE-4, BE-8); `tests/services/test_service_error.py` (BE-2, BE-9); `tests/test_adapter_thinness.py` (BE-9, BE-10); `tests/parity/registry.py` (FE-3, BE-9, BE-10, BE-13); `server/mcp.py` (BE-10, BE-11); `README.md`, `Documentation/DeveloperGuide/05_mcp_integration.md` and `Documentation/Architecture/600_api_reference_or_public_interface.md` (BE-11, then BE-15 and BE-16).
- **Rule:** edit your own tasks freely.

---

## References

- **Plan:** [04_route-team-plan.md](./04_route-team-plan.md) — the full team plan (contracts, scenarios, architecture, allocation). **Always read the plan before you start planning the next task** — it holds the context this file only cites (`S#`/`C#`/`Q#`).
- **Brief:** [04_route-brief.md](./04_route-brief.md) — the source feature brief behind the plan.
- **Precedent:** [03_explain-tasks.md](./03_explain-tasks.md) — the S3 task breakdown whose decomposition, atomic groups and close-out split this file reuses.

---

## Task Breakdown

Single-role tasks in execution order, grouped into **vertical slices**. Read **Decisions taken**, **Plan corrections** and **Open questions** at the end first.

### Dependency graph

```mermaid
flowchart LR
  K1([K1 · align])
  subgraph P1["Phase 1 · Route a query from the terminal"]
    FE1["FE-1 constants + command core"]
    FE2["FE-2 shape check + human render"]
    FE3["FE-3 register + registry + real-app"]
    T1["T-1 e2e human + json + manual readability"]
  end
  subgraph P2["Phase 2 · Handle a slow or cold routing call from the terminal"]
    FE4["FE-4 read timeout + run-again hint"]
    T2["T-2 e2e hung server + manual cold start"]
  end
  subgraph P3["Phase 3 · Answer REST route from the one service"]
    BE1["BE-1 characterization of REST"]
    BE2["BE-2 two kinds + tables"]
    BE3["BE-3 null stage-timing label"]
    BE4["BE-4 schemas move + dataclass delete"]
    BE5["BE-5 command + normaliser"]
    BE6["BE-6 service core"]
    BE7["BE-7 telemetry + timings + log"]
    BE8["BE-8 shared render"]
    BE9["BE-9 REST cutover"]
  end
  subgraph P4["Phase 4 · Route from an MCP agent"]
    BE10["BE-10 MCP tool"]
    BE11["BE-11 tool counts"]
    BE12["BE-12 BREAKING + index"]
    BE13["BE-13 field parity + registry row"]
    BE14["BE-14 four-interface integration"]
    T3["T-3 e2e cross-interface + floor"]
    T4["T-4 manual BREAKING + agent flow"]
  end
  subgraph P5["Phase 5 · Close-out"]
    BE15["BE-15 docs A: architecture + ADR"]
    BE16["BE-16 docs B: guides, manual, repo"]
    BE17["BE-17 tsp move"]
    T5["T-5 manual stale-claim review"]
    T6(["T-6 · close-out & acceptance"])
  end

  K1 --> FE1 & BE1 & BE2 & BE3
  FE1 --> FE2 --> FE3 --> FE4
  FE3 --> T1
  FE4 & T1 --> T2
  BE1 --> BE4
  BE2 --> BE5
  BE2 & BE3 & BE5 & FE1 --> BE6
  BE6 --> BE7
  BE4 & BE6 --> BE8
  BE1 & BE7 & BE8 --> BE9
  BE9 --> BE10 --> BE11
  BE10 --> BE12
  BE6 & BE10 & FE3 --> BE13
  BE9 & BE10 & FE3 --> BE14
  BE10 & BE11 & FE3 & T2 --> T3
  BE12 & T3 --> T4
  BE11 & BE12 & BE13 & FE4 --> BE15 & BE16
  BE13 --> BE17
  BE15 & BE16 & BE17 --> T5
  BE13 & BE14 & BE17 & T3 & T4 & T5 --> T6
```

### Phase 0 · Kickoff *(prerequisite; the one cross-cutting step)*

- [x] **K1** — Agree Contracts C1–C10 and the scenario split with the team, and read `learnings.md` in full (root `CLAUDE.md`, "Memory and learning") #team
    - — · 1.5h
    - completes C1, C2, C3, C4, C5, C6, C7, C8, C9, C10
    - Tests

### Phase 1 · Route a query from the terminal *(the walking skeleton: an operator runs `archon-search route "<query>"` and reads the pinned and routable names; the CLI is the one new capability and it works over the unchanged `POST /route`)*

- [x] **FE-1** — Add the routing constants and the command module `cli/route.py` (not yet registered), modelled on `cli/explain.py`. Constants in `constants.py`: `ROUTING_TIMEOUT_SECONDS` (30.0), `CLI_ROUTE_REQUEST_TIMEOUT_MARGIN_SECONDS` (5.0) and `CLI_ROUTE_REQUEST_TIMEOUT_SECONDS` (their sum, 35.0), each a plain `Final[float]` with a comment; rewrite the TODO above `SEARCH_TIMEOUT_SECONDS` (lines 18-19) to name `ROUTING_TIMEOUT_SECONDS`; the handler's `timeout=30.0` literal stays until BE-9. Command: `@click.command("route")`, positional `query`, `--slots` declared as an integer and sent only when given (through `_given`, so `--slots 0` is sent and the server rejects it), `--json`, `--api-url`, `--api-key`; no range check; module-level `import httpx` and `httpx.post(..., timeout=CLI_ROUTE_REQUEST_TIMEOUT_SECONDS)` wrapped in `_send_or_exit`, with the constant imported by name so tests can patch it on the module; every non-200 answer through `_error_message` to stderr, exit 1; a 200 body that is not JSON or not a JSON object exits 1 in both modes; `--json` prints `json.dumps(payload, indent=2, sort_keys=True)` and returns before any shape check; imports only `click`, `httpx`, the standard library, `cli/_helpers` and `constants` #frontend-role
    - Presentation · 5.0h
    - needs K1 · completes C7, C8, S30, S31, S35
    - Tests
        - #unit_test — `test_route_timeout_is_30_plus_a_five_second_margin` — new `tests/test_constants_cli_route_timeout.py` (template `test_constants_cli_explain_timeout.py`): pins 30.0, 5.0 and 35.0 and that the CLI value is a float, so it cannot pass on any positive margin (C8)
        - #unit_test — `test_route_sends_slots_only_when_given` — new `tests/cli/test_route_fe1.py`, patching `archon_search.cli.route.httpx.post`; omitted by default, `--slots 3` sent, `--slots 0` sent (S8, S31)
        - #unit_test — `test_route_request_goes_to_route_with_bearer_key_and_the_cli_timeout_constant` — URL with a trailing `/` on `--api-url`, `Authorization` header from `--api-key`, `timeout` equals the constant (S35)
        - #unit_test — `test_route_json_prints_the_rest_body_sorted_with_clean_stderr` — indent 2, sorted keys, nothing else on stdout; a body with wrong field types still prints under `--json` (S30)
        - #unit_test — `test_route_prints_a_clear_error_for_every_rest_shape` — 400 `query must not be empty`, 400 `slots must be >= 1`, 422 list, 504 `routing timed out`, JSON 500, plain-text 500, bare 401; each `Error: ...` on stderr, exit 1 (S7, S8)
        - #unit_test — `test_route_a_200_that_is_not_a_json_object_exits_1_in_both_modes` — and a stopped server and a missing key print the shared messages, exit 1 (S33)
        - #unit_test — `test_route_non_integer_slots_is_a_usage_error_exit_2` — `post.assert_not_called()` (S31)
- [x] **FE-2** — Render the human output in `cli/route.py`: a module-local `_shape_problem` over the four fields, following the rule of `_shape_problem` in `cli/explain.py` (`pre_context` text or null, `pinned_names` and `routable_names` lists of text where a missing or null list is empty, `decomposer_invoked` bool or null; same message text and exit 1 as the siblings); pinned names then routable names, one per line, the two groups visibly separate (a heading per group; the wording is the implementer's); when `pre_context` is null one note line in its two cases (routable names filled: few collections, 3 or fewer, search them all; routable names empty: nothing matched, nothing exists, or every collection is pinned); the `pre_context` block is never printed; every server string through `_clean`; extend the `_clean` docstring in `cli/_helpers.py` to name `route` #frontend-role
    - Presentation · 4.0h
    - needs FE-1 · completes C7, S29, S33, S34
    - Tests
        - #unit_test — `test_route_human_prints_pinned_then_routable_one_per_line_in_two_groups` — new `tests/cli/test_route_fe2.py` (S29)
        - #unit_test — `test_route_human_null_pre_context_adds_one_note_for_filled_and_for_empty_routable_names` — both cases, and the note does not appear for a non-null block (S29)
        - #unit_test — `test_route_human_never_prints_the_pre_context_block` — a `<search_collections>` fixture, and `--json` carries it (S29, S30)
        - #unit_test — `test_route_human_cleans_control_characters_in_every_name` — `--json` keeps them as sent (S34)
        - #unit_test — `test_route_human_treats_a_missing_or_null_list_as_empty_and_exits_one_for_a_wrong_type_but_json_does_not` — the rule of `_shape_problem` in `cli/explain.py` (a missing or null list is empty, a null text field is allowed, any other wrong type is a problem), applied to the four fields; `--json` bypasses it (S33)
- [x] **FE-3** — Register `route` in `cli/main.py` and, in the same task, flip only the CLI claim of the registry row "S4 Route" in `tests/parity/registry.py` (`identifier: "route"`, waiver gone; the MCP waiver stays for BE-10). Prove the command against the real app with `cli_against_app` #frontend-role
    - Presentation · 3.5h
    - needs FE-2 · completes C7, S29, S36
    - Tests
        - #unit_test — `test_main_registers_route_and_help_lists_its_options` — in `tests/cli/test_main.py`; `main.commands["route"]` exists and `--slots`, `--json`, `--api-url`, `--api-key` are listed
        - #integration_test — `test_cli_route_json_equals_post_route_for_the_same_query` — new `tests/integration/test_cli_route_real_app.py` with `make_real_app` and `routing_confidence_threshold = 0.0` (the stub embedder returns zero vectors); the `--json` stdout equals the REST body (the bridge drops `timeout=`, so this file proves no timeout)
        - #integration_test — `test_cli_route_human_mode_against_the_real_app_exits_zero` — names print, stderr empty; an empty namespace prints the null note
        - #integration_test — `test_cli_route_four_collections_json_has_the_block_and_human_mode_does_not` — more than 3 routable collections give a non-null `pre_context` under `--json` and no block in the human output (S29)
        - #unit_test — `test_parity_passes_on_live_surfaces` (existing) — the live CLI command is claimed; `tests/test_layer_import_boundary.py` and `tests/test_cli_startup_latency.py` (existing) — `cli/route.py` imports only `cli/_helpers`, `constants`, `click`, `httpx` and the standard library
- [x] **T-1** — Prove the command against a real server in the smoke lane: create `tests/smoke/test_route.py` (module carries the `smoke_e2e` xdist group) with the CLI human-mode and `--json` tests on `smoke_server`, and review the terminal output by hand #tester-role
    - — · 3.0h
    - needs FE-3 · completes S29, S30
    - Tests
        - #e2e_test — `test_e2e_route_cli_human_mode_exits_zero_with_clean_output` — after a REST warm-up call; exit 0, empty stderr, no ANSI escape (`_ESCAPE_CHARACTER` from `test_cli_search`), every name line derived from the `--json` run, and the null note present exactly when `pre_context` is null (S29)
        - #e2e_test — `test_e2e_route_cli_json_stdout_parses_and_has_the_four_fields` — `json.loads(stdout)`, exactly four keys, `pinned_names == []` because the smoke config has no pins (S30)
        - #manual_test — Terminal readability and `--json | jq` — run `archon-search route "<query>"` in a real terminal and pipe `--json` through `jq` (non-automatable: how the grouped output reads to a person; the exit code, the clean output and the JSON parse are automated above) (S29)

### Phase 2 · Handle a slow or cold routing call from the terminal *(an operator whose call hits the 30 s routing limit, or a cold start, is told to run it again, and told plainly when the CLI gives up waiting)*

- [x] **FE-4** — Add to `cli/route.py` a `_post_route` wrapper that catches only `httpx.ReadTimeout` (so a `ConnectTimeout` still reaches `_send_or_exit` as "server not running"), one private run-again hint constant used by both messages, the read-timeout line formatted from `CLI_ROUTE_REQUEST_TIMEOUT_SECONDS` with `:g` (prints `35`, not `35.0`) and the hint appended after the server's message for any 504 answer (S32: "a 504 body prints the server's message followed by the run-again hint"). No wait notice: the longest wait is 35 s #frontend-role
    - Presentation · 3.0h
    - needs FE-3 · completes C7, C8, S16, S32
    - Tests
        - #unit_test — `test_route_read_timeout_prints_the_stop_line_from_the_constant_and_exits_one` — new `tests/cli/test_route_fe4.py`; patches `archon_search.cli.route.CLI_ROUTE_REQUEST_TIMEOUT_SECONDS` to 90.0 and asserts the line says 90 (template `test_explain_fe4.py`) (S32)
        - #unit_test — `test_route_504_prints_the_server_message_then_the_run_again_hint` — `Error: routing timed out` first, the same hint text as the read-timeout line second, exit 1 (S16, S32)
        - #unit_test — `test_route_connect_timeout_still_means_the_server_is_not_running` — the `/ready` probe fails, the shared not-running text prints
        - #integration_test — `test_cli_route_read_timeout_over_a_real_socket` — new `tests/integration/test_cli_route_read_timeout_socket.py`; `tests._uvicorn_server.serving` on a bare `FastAPI` whose `POST /route` sleeps, `keep_loopback_out_of_proxies`, the constant patched to 0.3 (the bridge cannot raise `ReadTimeout`)
- [x] **T-2** — Prove the slow-server path against a real CLI subprocess and the cold start by hand: a purpose-built fake `/route` server on `serving_in_thread` (a copy of the `/explain` fake of `tests/smoke/test_cli_explain.py` with the path changed; `_run_cli` is imported unchanged), added to `tests/smoke/test_route.py` #tester-role
    - — · 4.0h
    - needs FE-4, T-1 · completes S16, S17, S32
    - Tests
        - #e2e_test — `test_e2e_route_cli_prints_the_read_timeout_line_against_a_hung_server` — the handler waits past 35 s on a `stop` event; the subprocess timeout and the handler's wait derive from `CLI_ROUTE_REQUEST_TIMEOUT_SECONDS` plus slack, not literals; stderr is the read-timeout line with the hint, exit 1; ungated, about 35 s of wall time (plan Q4), so the child run of `test_rest.py` can name it as a positive control (S32)
        - #e2e_test — `test_e2e_route_cli_prints_the_server_504_message_and_the_hint` — the fake answers 504 `{"detail": "routing timed out"}` at once; stderr is the server's message followed by the hint, exit 1 (S16, S32)
        - #manual_test — Cold start on a freshly restarted real server — restart the server, run `archon-search route "<query>"` at once, expect the 504 message with the run-again hint (or the CLI's own read-timeout line) if the model warm-up has not finished, then run it again and expect success (non-automatable: `smoke_server` blocks until `/ready`, a real cold weight load has a host- and cache-dependent duration, and a failed warm-up cannot be forced, so an `or` assertion would be vacuous) (S17)

### Phase 3 · Answer REST route from the one service *(an API client's failing route call now carries the request-id and CORS headers, an operator sees the traceback of an unexpected failure and one telemetry entry for every outcome; the wire stays identical. Enabling tasks BE-2 to BE-8 each land green and unwired; BE-9 is the atomic cutover)*

- [x] **BE-1** — Write the characterization tests for the REST behaviour that stays, against the old handler and through its HTTP surface, before anything extracts it: today's tests assert statuses only. New `tests/test_routes_route_characterization.py` (the file moves to the service seam in BE-9 only where a patch target changes) #backend-role
    - Interface Adapters · 3.5h
    - needs K1 · completes S7, S8, S13, S14, S16, S18, S20, S21, S23, S24
    - Tests
        - #integration_test — `test_route_400_bodies_and_validation_order` — `{"detail": "query must not be empty"}` and `{"detail": "slots must be >= 1"}`; a blank query with `slots` 0 answers the query text (S7, S8)
        - #integration_test — `test_route_504_body_is_exactly_routing_timed_out` — today only a substring check exists at `tests/test_routes_e2e.py` line 242 (S16)
        - #integration_test — `test_route_plain_text_500_status_content_type_length_and_body` — `500`, `text/plain; charset=utf-8`, `content-length: 21`, body `Internal Server Error` (S18)
        - #integration_test — `test_route_response_has_exactly_four_keys_and_the_router_gets_the_query_unstripped` — and a missing or non-string `query` still answers FastAPI's `422` and an unauthenticated call `401` (S13, S14, S24)
        - #integration_test — `test_route_builds_one_router_seeded_with_the_namespace_meta_and_keeps_pinned_config_order` — an empty namespace seeds `[]` and makes no self-HTTP fetch (S23)
        - #integration_test — `test_route_internal_error_logs_a_stage_timings_record_with_a_null_collection_and_a_total_key` — no test covers this path today (S21)
        - #integration_test — `test_route_telemetry_error_kinds_and_the_internal_error_log_name_the_exception_type` — `empty_query` and `slot_out_of_range` entries, the log line `route handler failed: %s` holds the exception type (S18, S20)
- [x] **BE-2** — Add `ROUTING_TIMED_OUT` (code `timeout`, fixed text `routing timed out`, telemetry `timeout`) and `ROUTE_FAILED` (code `internal_error`, fixed text `route failed`, telemetry `internal_error`) to `services/service_error.py` with their entries in `_CODES`, `_FIXED_DETAILS` and `_TELEMETRY` and the two new text constants; `VALIDATION` keeps an empty telemetry. Add one unreachable row per kind to each of the three exhaustive tables in `server/routes_search.py`, `server/routes_search_with_context.py` and `server/routes_explain.py` (each ends in `assert_never`; each row answers as the existing "only another endpoint raises these" row of `routes_search.py` lines 140-149 does: a JSON 500 with the kind's fixed detail); `server/routes_openai_shim.py` ends in `case _` and needs none #backend-role
    - Use Cases · 3.0h
    - needs K1 · completes C2, S39
    - Tests
        - #unit_test — `test_kind_set_is_the_closed_plan_set` — in `tests/services/test_service_error.py` (existing, rewritten): the exact set holds twenty kinds
        - #unit_test — `test_every_kind_has_a_code_and_a_telemetry_decision` — (existing, rewritten): both new kinds record telemetry; the parametrised wire-text and telemetry-mapping rows gain the two kinds; fixed-detail kinds refuse a caller-supplied detail (derived automatically)
        - #unit_test — `test_the_route_wire_constants_have_their_published_values` — beside `test_the_explain_wire_constants_have_their_published_values`
        - #integration_test — `test_error_table_covers_every_service_error_kind` — in `tests/server/test_routes_search_service_adapter.py` line 168 and `tests/server/test_routes_explain_service_adapter.py` line 136 (existing, rewritten): the `{row[0] ...} == set(ServiceErrorKind)` checks gain two rows each
        - #integration_test — `test_routes_search_with_context_error_table` (existing, rewritten) — two rows added for `assert_never`; the file has no kind-coverage assertion
- [x] **BE-3** — Let the shared stage-timing helpers in `services/service_steps.py` admit a null label: `log_stage_timings` and `run_with_stage_timings` take `str | None`, and the failure-path check at line 306 `isinstance(collection, str)` becomes `not callable(collection)` so a null label still logs the partial timings of a failed run (the guard at line 298 for a callable label is unchanged) #backend-role
    - Use Cases · 1.5h
    - needs K1 · completes C3, S21
    - Tests
        - #unit_test — `test_stage_timing_wrapper_logs_a_null_label_on_success_and_on_a_failed_run` — in `tests/services/test_service_steps.py`; `collection` is `None` in the record, `log_on_failure=True` writes the partial timings (S21)
        - #unit_test — `test_stage_timing_wrapper_still_refuses_a_result_derived_label_with_failure_logging` (existing) — the callable guard stays
- [x] **BE-4** — Move `RouteRequest` and `RouteResponse` verbatim from `server/routes_route.py` to `server/schemas.py` (names, field order and defaults unchanged, no docstring, no validators, no `extra="forbid"`; placed beside the explain models); re-point every importer in code and tests (found by grep); delete the duplicate dataclass `RouteResponse` from `types.py` (lines 183-187) with its import, its two tests and its list entry in `tests/test_types.py` (`Query` and its tests stay) #backend-role
    - Interface Adapters · 2.0h
    - needs BE-1 · completes C9, S24, S40
    - Tests
        - #integration_test — `test_openapi_spec_matches_snapshot` and `test_openapi_snapshots_regenerated_match` (existing) — `tests/contract/openapi_snapshot.json` and `tests/server/openapi_snapshot.json` byte-identical after the move
        - #unit_test — `test_all_types_json_serializable` (existing, rewritten) — the dataclass entry is gone; `test_route_response_instantiation` and `test_route_response_pre_context_none` are deleted (S40)
        - #unit_test — `test_layer_import_boundary` (existing) — no new edge: `schemas.py` imports no route module
- [x] **BE-5** — Add `RouteCommand` (`query`, `slots`; frozen, slots) and its normaliser in a new `services/route_command.py`, modelled on `services/explain_command.py`: blank query first, then `slots < 1`, each raising `ServiceError(VALIDATION, text)` with REST's texts; the query is returned exactly as sent (no strip, Q14); `slots` omitted stays `None`. The two checks are separate module functions the service can call one by one, so it records `empty_query` or `slot_out_of_range` by the rule that failed (plan Q7); make the blank-query text of `services/search_command.py` public and import it (it is module-private today, line 37, and no test imports it) #backend-role
    - Use Cases · 2.0h
    - needs BE-2 · completes C1, S7, S8, S14
    - Tests
        - #unit_test — `test_route_normaliser_rejects_a_blank_query_before_bad_slots_with_rests_texts` — new `tests/services/test_route_command.py` (S7)
        - #unit_test — `test_route_normaliser_rejects_slots_below_one_and_accepts_none_and_very_large` — no upper bound (S6, S8)
        - #unit_test — `test_route_normaliser_returns_the_query_unstripped` — leading and trailing whitespace kept (S14)
        - #unit_test — `test_route_rule_checks_report_which_rule_failed` — each function raises its own text, so the service can record `empty_query` or `slot_out_of_range`
- [x] **BE-6** — Add `RouteService.route`, `RouteOutcome` and the module-level `_build_router` seam in a new `services/route_service.py`, plus `build_route_service` and `build_route_service_from_state` in `services/container.py`: the namespace collections from `pipeline.get_all_collections_meta(namespace)` and the embedder from `pipeline.global_embedder` (never the embedder cache); pinned names from `config.pinned_collections` through `path_to_collection_name`, filtered to the namespace in config order; one router per call, seeded with the namespace collections (an empty list included) and today's keyword arguments (`config`, `shortlist_size`, `embedder`, `initial_metadata`), then `get_pre_context(query=, pinned_names=, available_slots=)` by keyword under `asyncio.wait_for` and `ROUTING_TIMEOUT_SECONDS` read from the service module's own alias at call time; the listing, the router build and the wait run as one timed run; `TimeoutError` anywhere in it is `ROUTING_TIMED_OUT`, any other exception `ROUTE_FAILED` (no `map_failures`); `asyncio` and `path_to_collection_name` are module-level names. Telemetry and timings come in BE-7 #backend-role
    - Use Cases · 6.5h
    - needs BE-2, BE-3, BE-5, FE-1 · completes C1, C3, S2, S3, S4, S5, S6, S9, S10, S11, S12, S13, S14, S16, S18, S23, S42
    - Tests
        - #unit_test — `test_route_service_returns_the_four_field_outcome_for_each_router_answer` — new `tests/services/test_route_service.py`; few collections (null block, names filled), none, below the gate, more than 3 (block, flag true), `slots` cut (S2, S3, S4, S5, S6, S13)
        - #unit_test — `test_route_service_pinned_names_follow_config_order_stay_in_the_namespace_and_are_never_scored` — and all-pinned gives empty routable names (S9, S10)
        - #unit_test — `test_route_service_passes_strategy_weight_threshold_and_shortlist_size_to_one_seeded_router_per_call` — two calls, two routers; the old `test_build_router_passes_strategy` and default-weight checks move here (S12, S23)
        - #unit_test — `test_route_service_maps_timeout_and_every_other_failure_to_the_two_kinds` — a `TimeoutError` from the router, from the listing (a store `ETIMEDOUT`) and from the wait is `ROUTING_TIMED_OUT`; a listing failure, a router build failure and an embedder load failure are `ROUTE_FAILED`; `CancelledError` is not swallowed (S16, S18)
        - #unit_test — `test_container_builds_the_route_service_per_call_from_state` — in `tests/services/test_container.py` (existing, rewritten): per-call state, missing attributes
        - #integration_test — `test_route_service_real_app_pinned_namespace_hybrid_and_two_routers` — new `tests/integration/test_route_service_real_app.py` (pattern of `test_explain_service_real_app.py`, `client.portal.call`): pinned and cross-namespace names (S9, S10), unscored collections after scored by name (S11), hybrid strategy kwargs (S12), one router per call with an empty seed and no self-HTTP fetch (S23)
- [x] **BE-7** — Record telemetry, stage timings and the failure log in `RouteService.route` with the label `route`: one entry per outcome through `TelemetryEntry.from_route_response` and `TelemetryEntry.from_error(endpoint=EndpointKind.route, ...)` and the shared `report_failure` and `enqueue` steps (never a `query` argument); a validation error is recorded by the service itself with `status` `validation_error` and `error_kind` `empty_query` or `slot_out_of_range`, chosen by which rule failed, and emits no stage timings; stage timings (`collection` null) on success, timeout and internal error only; the failure log line `route handler failed: %s` at ERROR keeps the exception type in its message and now carries the traceback; a writer failure logs one warning `telemetry enqueue failed: <ExceptionType>` and never breaks the call; no writer means nothing enqueued #backend-role
    - Use Cases · 3.5h
    - needs BE-6 · completes C4, S15, S19, S20, S21, S22
    - Tests
        - #unit_test — `test_route_service_records_one_route_entry_per_success_with_pinned_then_routable_names_and_no_query` — and the `decomposer_invoked` flag (S19)
        - #unit_test — `test_route_service_records_validation_timeout_and_internal_error_with_their_statuses` — `empty_query` versus `slot_out_of_range` by rule, `timeout`, `internal_error`; validation emits no stage timings (S20)
        - #unit_test — `test_route_service_stage_timings_cover_listing_router_build_and_wait_with_a_null_collection` — success, timeout, internal error; none when the feature is off (S21)
        - #unit_test — `test_route_service_telemetry_writer_failure_never_breaks_the_call_and_none_records_nothing` — one warning with the exception type, no error log (S22)
        - #unit_test — `test_route_service_never_puts_a_sentinel_query_in_an_entry_or_a_log_line` — success, validation, timeout and failure (S15)
        - #integration_test — `test_route_service_real_app_writes_one_jsonl_entry_without_the_query` — `telemetry_enabled=True` (S19)
- [x] **BE-8** — Add `render_route_outcome` to `server/schemas.py` beside `render_explain_outcome` (C9): one render from `RouteOutcome` to `RouteResponse` that REST and MCP both call; `RouteOutcome` imported under `TYPE_CHECKING` as `ExplainOutcome` is #backend-role
    - Interface Adapters · 1.0h
    - needs BE-4, BE-6 · completes C9
    - Tests
        - #unit_test — `test_render_maps_all_four_outcome_fields_to_the_response` — new `tests/server/test_routes_route_schemas.py`
        - #unit_test — `test_render_keeps_a_null_pre_context_and_adds_no_other_field` — exactly four fields, no scores (S13)
- [x] **BE-9** — Cut `POST /route` over to the service in `server/routes_route.py`, as one atomic task: caller from `caller_identity`; the service built per request with `build_route_service_from_state(request.app.state)`; one `_error_response` table over all twenty kinds ending in `assert_never` (`VALIDATION` → 400 `{"detail": ...}`, `ROUTING_TIMED_OUT` → 504, `ROUTE_FAILED` → a `PlainTextResponse` 500 with `Internal Server Error`, every other kind an unreachable row; no `case _`); the function keeps the name `route`, its docstring verbatim, the decorator and `response_model=RouteResponse` and gains no `responses=`; `_build_router`, `_redact_validation`, inline telemetry, timings and the 30 s literal leave the module. Re-point the six old test files to the service seam; add `routes_route.py` to `_ADAPTER_SOURCES` and the four route texts to `_DUPLICATED_STRING_CONSTANTS` with a bare-`"route failed"` regex in `tests/services/test_service_error.py`, `routes_route.py` to the whole-module thinness list; set the registry row's `service_method` to `RouteService.route` #backend-role
    - Interface Adapters · 8.0h
    - needs BE-1, BE-7, BE-8 · completes C5, S15, S16, S18, S24, S38, S39, S42
    - Tests
        - #integration_test — `test_route_rest_error_table_statuses_and_bodies_are_unchanged` — new `tests/server/test_routes_route_service_adapter.py` with a stub service: 400, 504, plain-text 500, 401 without a caller; `{row[0] ...} == set(ServiceErrorKind)` (S16, S39)
        - #integration_test — `test_route_failing_stack_carries_request_id_and_cors_headers_on_the_plain_500` — a `create_app` stack with `cors_origins` set (helper `_client` of `tests/server/test_request_hardening.py`): `500`, `text/plain`, body `Internal Server Error`, the configured request-id header and, for a request with an `Origin`, the CORS headers (they exist only on that stack, Q25) (S18)
        - #integration_test — `tests/test_routes_route.py`, `tests/test_routes_e2e.py`, `tests/server/test_routes_route_telemetry.py`, `tests/server/test_stage_timings_handlers.py`, `tests/server/test_telemetry_e2e.py`, `tests/integration/test_http_multi_collection.py` (existing, rewritten) — patch targets move from `routes_route._build_router`, `routes_route.asyncio.wait_for` and `routes_route.path_to_collection_name` to the service module; the bare-`FastAPI` fakes supply `pipeline` (namespace-filtered `get_all_collections_meta`, `global_embedder`) and `config` instead of `search_store` and `embedder`; `_make_client` of `test_routes_e2e.py` is shared with non-route tests, so scope its `pipeline.store` override to the route tests; `test_build_router_called_once_per_request` and `test_app_state_has_no_router_attribute` keep their assertions and change only the patch target (S42)
        - #unit_test — `test_build_router_passes_strategy` and `test_build_router_default_weight_matches_constant` (existing, rewritten) — now in BE-6's service tests; `test_redact_validation_fallback_returns_validation_error` and `test_route_handler_non_400_http_exception_produces_no_telemetry` are deleted (an unexpected failure is now `ROUTE_FAILED`)
        - #unit_test — `test_openapi_spec_matches_snapshot` and `test_openapi_snapshots_regenerated_match` (existing) — both snapshots byte-identical, including `operationId` `route_route_post` and the operation `description` (S24)
        - #unit_test — `test_no_wire_str_exc`, `test_adapter_thinness`, `test_service_error` guards (existing, rewritten) — `routes_route.py` imports none of the forbidden service modules and keeps no copy of the route wire text; no stale entry (S38)
        - #integration_test — `tests/integration/test_s18_route_returns_routable_names.py` and `tests/integration/test_lcd_t13_export_import_e2e.py` (existing) — real-app `/route` callers stay green unpatched

### Phase 4 · Route from an MCP agent *(the same query on REST, MCP and the CLI returns the same four fields; agents gain the `route` tool that only REST had)*

- [x] **BE-10** — Register the MCP `route` tool in `server/mcp.py` beside `explain` (before the key-store gate), as an adapter on a lazily built service (`_shared_route_service`, built like the explain one, one service for all calls, one router per call): identity resolved first and refused before anything is built (`get_http_request` stays a module attribute); no configuration answers `McpErrorResponse(error=ROUTE_FAILED_DETAIL, code=INTERNAL_ERROR_CODE)` with a log line `route is unavailable: ...` and `event_type` `route_service_unavailable`, with no telemetry; `McpErrorResponse(error=error.detail, code=error.code)` for every `ServiceError`, no per-kind branch; the shared `render_route_outcome`; a response that fails its own schema answers `route response failed schema validation` with `schema_validation_error` and is logged; arguments `query` and optional `slots`; the tool description says what `pre_context` is, when it is null and to treat it as data; add `route` and `route_service_unavailable` to the `config` sentence of the app docstring (lines 458-461); `SEARCH_TOOL_NAMES` and the disconnect middleware stay unchanged. Add `route` to `_MCP_SCANNED_TOOLS` in `tests/test_adapter_thinness.py` with its fixture trees and twins, and flip the MCP claim of the registry row (waiver gone) #backend-role
    - Interface Adapters · 5.5h
    - needs BE-9 · completes C6, S15, S16, S18, S19, S22, S25, S26, S27, S28, S38, S42
    - Tests
        - #unit_test — `test_mcp_route_without_identity_is_refused_before_a_service_is_built` — new `tests/server/test_mcp_route_service.py` (`stubbed_fastmcp`, `_patch_identity`); nothing recorded (S25)
        - #unit_test — `test_mcp_route_without_config_answers_route_failed_and_logs_without_telemetry` — also with a `ToolError` (S27)
        - #unit_test — `test_mcp_route_keeps_its_four_codes_and_never_echoes_the_query` — `validation_error` for a blank query and `slots` 0, `timeout` with `routing timed out`, `internal_error` with `route failed`, `schema_validation_error`; a sentinel query appears nowhere (S15, S16, S18, S27)
        - #unit_test — `test_mcp_route_description_says_what_pre_context_is_and_when_it_is_null` — in `tools/list`, with `query` and optional `slots` (S26)
        - #integration_test — `test_mcp_route_two_calls_in_two_namespaces_build_two_routers_and_each_answers_its_own_names` — one after the other and concurrent; no router kept on `app.state` (S42)
        - #integration_test — `test_mcp_route_records_one_route_entry_and_a_writer_failure_or_no_writer_changes_nothing` — through `mcp_tool_call` (S19, S22)
        - #unit_test — `test_adapter_thinness` (existing, rewritten) — `async def route` in the base tree (lines 231-258) and the `explain(q)` helper tree (lines 296-303), route twins of the forbidden-import-in-the-tool-body test (line 288) and the missing-tool `LookupError` test (line 412) (S38)
        - #unit_test — `tests/server/test_mcp_cancel_on_disconnect.py` lines 391-392 (existing) — `SEARCH_TOOL_NAMES` is still exactly three tools; `tests/test_app.py` lines 1101-1120 still keep `/route` off the disconnect middleware (S28); `test_parity_passes_on_live_surfaces` (existing) — the MCP claim is live
- [x] **BE-11** — Change every count of MCP tools to 23, and 19 without a key store, in code, tests and the three guarded docs, in the same change as BE-10: the `mcp.py` docstring (line 456, "18 RAG tools" → 19); `tests/test_readme_contract.py` (lines 37-39, 42-43); `tests/integration/test_mcp_slice1_be3.py` (docstring lines 4-6, the 22 and 18 test names and bodies, lines 100-152); `tests/integration/test_lcd_be32_mcp_description_tools.py` (lines 32-45, with the function name that carries the counts); `tests/test_mcp_export.py` (lines 119-124); `tests/server/test_mcp_explain.py` (line 112); `tests/server/test_mcp_update_collection.py` (lines 87-95); and the sentences `tests/test_mcp_tool_count_docs.py` reads in [README.md](../../../README.md) line 214 (plus a backticked `route` bullet in its tool list, which `test_readme_contract.py` requires), `Documentation/DeveloperGuide/05_mcp_integration.md` (lines 15 and 107) and `Documentation/Architecture/600_api_reference_or_public_interface.md` (line 541) #backend-role
    - Interface Adapters · 4.0h
    - needs BE-10 · completes S26, S41
    - Tests
        - #unit_test — `test_mcp_tool_count_docs.py` (existing) — the heading `23 tools, named exactly as in mcp.py`, exactly one `19 always register`, the `result.tools` array of 23 entries and `23 tools total — the 19 ... tools always register` all read true against the code
        - #unit_test — `test_readme_contract.py` (existing, rewritten) — 23, 19 and every tool name backticked, `route` included
        - #integration_test — `test_mcp_tools_list_returns_23_with_a_key_store_and_19_without` — `test_mcp_slice1_be3.py` and `test_lcd_be32_mcp_description_tools.py` (existing, rewritten); `route` is present in both lists (S26)
- [x] **BE-12** — Write the `[next release]` entry in `BREAKING.md` (newest first, after `## Changelog`): the new MCP `route` tool, the count change (22 → 23, 18 → 19) and the four codes, in the format `### [next release] — <title> (YYYY-MM-DD)` with Surface, What changed, Migration and Announced in; add row NR-106 to `Documentation/MigrationGuide/03_breaking_changes_index.md` in the same change (its source cell quotes the exact heading) and move the prose counts (170 → 171 headings, 105 → 106 indexed rows, lines 17 and 32) #backend-role
    - Frameworks & Drivers · 2.0h
    - needs BE-10 · completes S41
    - Tests
        - #unit_test — `test_removed_engine_repo_guard.py`, `test_sanitized_wire_text_docs.py`, `test_mcp_tool_count_docs.py` (existing) — every `BREAKING.md` heading has an index row (`test_breaking_md_headings_have_index_rows`), the 65-heading allowlist pin still holds, no old heading is reworded
- [x] **BE-13** — Add the fourth field-parity surface set in `tests/parity/field_parity.py` (`ROUTE_SURFACES`: command `RouteCommand`, outcome `RouteOutcome`, REST models, MCP tool `route` with the REST `RouteResponse`, CLI command `route`) and the `ROUTE_REQUEST_FIELD_MAPPINGS` and `ROUTE_RESPONSE_FIELD_MAPPINGS` tables in `tests/parity/field_registry.py` (`query` and `slots` with `--slots` on the CLI; four response leaves; no waiver); finalise the registry row test so "S4 Route" names `RouteService.route`, claims `POST /route`, MCP `route` and CLI `route` with both waivers gone #backend-role
    - Frameworks & Drivers · 3.5h
    - needs BE-6, BE-10, FE-3 · completes C10, S36, S37
    - Tests
        - #unit_test — `test_route_request_fields_map_across_command_rest_mcp_and_cli` — in `tests/parity/test_field_parity.py` (copy the explain block, lines 792-920); `RouteOutcome` annotations resolve through `typing.get_type_hints`; no unexplained waiver (S37)
        - #unit_test — `test_route_response_leaves_match_outcome_rest_and_mcp_without_waivers` — four leaves (S37)
        - #unit_test — `test_registry_s4_row_names_the_route_service_method_and_has_no_waiver` — in `tests/parity/test_parity.py` beside `test_registry_s3_row_names_the_explain_service_method…`; `test_parity_passes_on_live_surfaces` (existing) (S36)
- [x] **BE-14** — Add route to the four-interface integration test in `tests/integration/test_be22_four_interface_parity.py`: on one real app with stubbed models (and `routing_confidence_threshold = 0.0` through `toml_content`), REST, the MCP `route` tool through `mcp_tool_call` and the CLI `--json` through `cli_against_app` return one shape from one code path (not the ranking: stubbed vectors are zero) #backend-role
    - Frameworks & Drivers · 2.5h
    - needs BE-9, BE-10, FE-3 · completes S1
    - Tests
        - #integration_test — `test_route_returns_one_shape_on_rest_mcp_and_cli_json` — the four fields equal on all three; the MCP answer has no `code` key (S1)
        - #integration_test — `test_route_blank_query_is_rejected_on_every_interface` — REST 400, MCP `validation_error`, CLI exit 1 with the message (S7)
- [x] **T-3** — Prove one query through REST, `fastmcp.Client` and the CLI `--json` against a real server in `tests/smoke/test_route.py` (templates `test_four_interface_parity.py`, `test_explain.py`): a module-scoped second collection (pattern of `second_collection` in `test_explain.py`, collection `smoke_route`). Then re-measure the smoke floor once in `tests/smoke/test_rest.py` (`_EXPECTED_MIN_PASSED` and its comment, keeping a margin of 8 below the measured count; `_CHILD_SUITE_TIMEOUT_S`, about 40 s more for the 35 s test of T-2) and add a positive control by name for each test of the module; re-run `tests/smoke/test_t3_guards_fail_in_real_pytest_run.py` once after the parity changes #tester-role
    - — · 6.0h
    - needs BE-10, BE-11, FE-3, T-2 · completes S1, S7, S8
    - Tests
        - #e2e_test — `test_e2e_route_same_four_fields_on_rest_mcp_and_cli_json` — after a REST warm-up call; `rest == mcp == cli`, `pinned_names == []`, field types, `(pre_context is None) == (not decomposer_invoked)`; no fixed winner, order or null-versus-block, because the number of collections depends on which smoke modules ran before; measure once that the query (taken from the seeded text) clears the 0.30 confidence threshold before asserting anything about the seeded name (S1)
        - #e2e_test — `test_e2e_route_blank_query_and_slots_zero_are_rejected_on_every_interface` — REST 400 with both texts, MCP `validation_error` in `structured_content`, CLI exit 1 with the server's message on stderr (S7, S8)
- [x] **T-4** — Review the change inventory and the agent experience by hand #tester-role
    - — · 2.0h
    - needs BE-12, T-3 · completes S26, S41
    - Tests
        - #manual_test — `BREAKING.md` and its index row — one entry, the new tool, 22 → 23 and 18 → 19, the four codes, and the row reads correctly; record the result in the Close-out note (non-automatable: completeness against a prose inventory; the heading-to-index count is already guarded by `test_removed_engine_repo_guard.py`) (S41)
        - #manual_test — A real MCP agent calls `route`, then `search` once per returned name, and treats `pre_context` as data (non-automatable: an LLM agent's judgement; the shape and the three-way equality are automated in BE-14 and T-3) (S26)

### Phase 5 · Close-out *(documentation is split into two tasks so each can be reviewed; create-tasks rule 7 allows only Kickoff and Close-out as non-slice phases)*

- [x] **BE-15** — Update the architecture and ADR docs per the plan's Documentation update list: ADR 20 (a new dated Amendment, format `- **<Title> (YYYY-MM-DD, roadmap slice S4).** ...`, appended after the explain entries: the route service, the two kinds, validation telemetry recorded by the service, the schema move, the null stage-timing label, the routing-limit constant, route kept off the disconnect lists, the no-embedder-cache rule), `Documentation/Architecture/` 110, 120, 140, 160, 200, 210, 520, 530, 600 (the rest beyond BE-11's count line), 990 (the searching-page row, the interface-parity row and the `Last reviewed` and `Next review` dates of every doc this slice edits) #backend-role
    - Frameworks & Drivers · 5.0h
    - needs BE-11, BE-12, BE-13, FE-4 · completes S41
    - Tests
- [x] **BE-16** — Update the guides, manual and repo docs per the plan's Documentation update list: `Documentation/DeveloperGuide/` 01, 03_rest_client_python, 05 (the tool table, the "Difference vs REST" bullets, line 113), 06 (the code table and the "14 schema-validated tools" sentences), 07; `Documentation/UserManual/` 00, 60_searching (the `500` row, the MCP and CLI sections, the moved `RouteRequest` citation), 120_telemetry (line 38), 160_troubleshooting (lines 76-78); `Documentation/OperatorGuide/80_capacity_and_performance.md`; `Documentation/SecurityGuide/03_authorization_and_acl.md`; `Documentation/quick_start.md`; the rest of `README.md`; root `CLAUDE.md`, `AGENTS.md` (lines 65, 80, 82, 86) and `tests/CLAUDE.md` (lines 38, 68, 69, 71); amend the brief ([04_route-brief.md](./04_route-brief.md): the shared-pieces sentence, "exit code 1 for every failure", the tool-count statements); tick roadmap S4 in [roadmap.md](./roadmap.md) and add its Plan and Tasks links #backend-role
    - Frameworks & Drivers · 5.0h
    - needs BE-11, BE-12, BE-13, FE-4 · completes S41
    - Tests
- [ ] **BE-17** — Move the draft contract files of this slice (the nine `04_route-c*.tsp` in this folder and `04_route-c5-rest-route.tsp` with its `.openapi.yaml` in `api-contracts/`) to `tsp_contract/`, as root `CLAUDE.md` prescribes; compile the core files with `tsp compile --no-emit` and the REST file with the `@typespec/openapi3` emitter (TypeSpec 1.17.0, from `api-contracts/`, the only place with `node_modules`); check the emitted component names against the real snapshots; rewrite the `c5` regenerate comment as `tsp_contract/03_explain-c5-rest-explain.tsp` does; re-point every link to the moved files in the plan, the brief and this file #backend-role
    - Frameworks & Drivers · 2.5h
    - needs BE-13 · completes C1, C2, C3, C4, C5, C6, C7, C8, C9, C10
    - Tests
- [ ] **T-5** — Review the docs for stale claims by hand #tester-role
    - — · 2.0h
    - needs BE-15, BE-16, BE-17 · completes S41
    - Tests
        - #manual_test — Stale-claim searches — case-insensitive greps over `Documentation/`, `README.md`, `AGENTS.md`, `tests/` and `archon-search.toml.example`, excluding `BREAKING.md`, the ADRs, `Backlog/`, `Completed/` and `MigrationGuide/`, which legitimately hold the old text: `REST-only` near `/route`, "22 tools", "22 total", "18 tools always register", "13 search, ingest, collection, and document", "13 schema-validated", "18 `ServiceErrorKind`" (the baseline before this slice is in the **Decisions taken** section); read by hand the two wordings no pattern matches (`Architecture/530_technical_debt_refactoring_roadmap.md` line 28 and `Architecture/140_error_handling_strategy.md` line 83); record the result in the Close-out note (non-automatable: the history files legitimately contain the old text, so a scripted check would need an exclusion list) (S41)
- [ ] **T-6** — Project close-out & acceptance fact-check #tester-role
    - — · 4.0h
    - needs BE-13, BE-14, BE-17, T-3, T-4, T-5 · completes (acceptance gate)
    - Tests
    - Duties
        - Update all documentation per [04_route-team-plan.md](./04_route-team-plan.md)'s "Documentation update" section — project docs, user manuals, architecture docs, `CLAUDE.md`, `AGENTS.md`, etc. — and update `learnings.md` as root `CLAUDE.md` requires (read first; it holds 29 of its 30 lines, so merge or compress before adding; each line under 256 characters).
        - Fix all build / compiler warnings, if any.
        - Run the full test suite (`uv run pytest`, `uvx ruff@0.17.3 check .`, the 85% coverage gate); fix every failing test, including any unrelated to this feature.
        - Validate every Acceptance criterion of the plan one-by-one with a fact check — no assumptions; confirm each is genuinely done.

**Critical path:** K1 → BE-2 → BE-5 → BE-6 → BE-7 → BE-8 → BE-9 → BE-10 → BE-11 → T-3 → T-4 → T-6 (FE-1 → BE-6 is an equal-length alternative into BE-6).

---

## Decisions taken

- **The CLI ships first, against the unchanged REST route (Phase 1).** `POST /route` already answers every case the CLI needs and the plan freezes its wire, so the CLI has no coupling to the service refactor; the one REST change that reaches it (the request-id header on the plain-text `500`) prints as `Error: Internal Server Error` either way.
- **A slow or cold call is its own slice (Phase 2).** The run-again hint and the read-timeout line work on the unchanged route (a call during model warm-up already answers `504`), so they ship before the service exists; S17 and S32 are provable there.
- **The routing constants land in FE-1, not in a backend task.** The CLI cannot ship without `CLI_ROUTE_REQUEST_TIMEOUT_SECONDS`, which is derived from `ROUTING_TIMEOUT_SECONDS`; the explain slice landed its CLI constant in its first CLI task for the same reason. The handler's `30.0` literal is replaced by BE-9 when the handler is rewritten, not earlier (one edit, no dead intermediate state).
- **The CLI margin has its own constant** (`CLI_ROUTE_REQUEST_TIMEOUT_MARGIN_SECONDS`, C8), not `CLI_SEARCH_REQUEST_TIMEOUT_MARGIN_SECONDS`: the search constant's comment ties it to the warm-up bounds, so reusing it would couple two unrelated limits (plan Q4 says "as" the search margin; C8 and the code win).
- **The run-again hint is a private constant of `cli/route.py`**, used by both the 504 branch and the read-timeout line (explain's `_STOP_MESSAGE` precedent), not a shared constant.
- **The characterization tests (BE-1) come first** and the old tests re-point in BE-9 (not re-pinned), as the plan's Q20 requires.
- **REST is cut over before MCP, as two atomic groups (BE-9, then BE-10 + BE-11).** The plan's single `assert_never` table and one recorder envelope make a path-by-path cutover impossible; REST first keeps the large REST suite as the net. BE-10 `needs` BE-9 although the code would allow either order: both edit the same guard files and an explicit sequence beats merge conflicts.
- **The registry row is edited by four tasks:** FE-3 (CLI claim), BE-9 (`service_method`), BE-10 (MCP claim) and BE-13 (the finalising test); each claim lands with the surface it names, because `UNCLAIMED_SURFACE` fails the parity test otherwise.
- **No tester task sits in Phase 3.** Its behaviour is proved by BE-1 and BE-9's integration tests and the byte-identical snapshots; the cross-interface proof cannot go green before BE-10.
- **One smoke module, one floor re-measure.** `tests/smoke/test_route.py` is created in T-1 and extended in T-2 and T-3; the floor in `test_rest.py` is re-measured once, in T-3, after every route test exists (the floor is a minimum, so earlier additions do not break it).
- **S32 stays ungated** (plan Q4: about 35 s of wall time), so the child run of `test_rest.py` can name it as a positive control; the gated alternative would add a second opt-in skip to the floor comment.
- **S17, the agent flow and terminal readability stay manual**, with the reasons in the task; the shape, the equality and the human-mode output are automated.
- **Baseline for the T-5 greps** (measured read-only before this slice, same exclusions plus code): `REST-only` near `/route` 2 lines in `520_api_design_and_contracts.md` (lines 46, 100); "22 total" 5 files (`AGENTS.md:82`, `README.md:214`, `120_services_and_integration_architecture.md:75`, `520_api_design_and_contracts.md:43`, `tests/test_readme_contract.py:43`); "22 tools" `600_api_reference_or_public_interface.md:541`, `05_mcp_integration.md:15`, `tests/integration/test_mcp_slice1_be3.py`; "13 search, ingest, collection, and document" 6 doc files; "13 schema-validated" `06_error_handling.md:109`; "18 `ServiceErrorKind`" 3 doc lines (`140:84`, `110:170`, `600:491`). `eighteen` in `tests/test_mcp_tool_count_docs.py` line 35 is a number-word table, not a stale claim.

## Plan corrections

Found while grounding this file in the code; none changes a decision, all change a task.

- **The registry's CLI claim belongs to the CLI task, not to Backend.** The plan assigns the Route registry row to Backend (S36); registering `route` without its claim fails `test_parity_passes_on_live_surfaces`, so FE-3 flips it (the explain FE-3 precedent) and BE-10 flips the MCP claim.
- **The routing constants are on the plan's Backend Done-when but the CLI needs them first** (FE-1).
- **The held-route integration test uses `tests._uvicorn_server.serving` on a bare `FastAPI`**, not `serve_real_app` (the explain tasks file said the latter); `serving_in_thread` is used only by the smoke fake server.
- **`_FakeExplainServer` and `_ExplainHandler` in `tests/smoke/test_cli_explain.py` hard-code `/explain`**: T-2 needs its own `/route` handler or a parametrised copy; `_run_cli` is reusable.
- **The gate variable the plan names is wrong:** `ARCHON_SEARCH_RUN_DOCKER_SMOKE` gates Docker lanes only; explain's gated test uses `ARCHON_SEARCH_RUN_EXPLAIN_STOP_SMOKE`. Moot while S32 stays ungated.
- **"`-n 8` fixed" is the ini default, not smoke parallelism:** every smoke module carries the `smoke_e2e` xdist group, so the lane runs serially on one worker, and the child run of `test_rest.py` uses `-o addopts=`.
- **Only two synthetic MCP trees in `tests/test_adapter_thinness.py` feed `scan_adapters`** (the base tree at lines 231-258 and the `explain(q)` helper tree at lines 296-303), not three; the tree "at line 351" calls `function_body_violations` directly and needs no `route` function.
- **`tests/server/test_routes_route_telemetry.py` line 98 also patches `routes_route.path_to_collection_name`**; that seam moves to the service module (BE-6 imports it by that name).
- **`tests/test_routes_e2e.py`: only the `_make_client` site at line 79 reaches `/route`** (lines 681 and 896 do not; 763 already sets `pipeline.store`), and `_make_client` is shared with non-route tests, so BE-9 scopes the override.
- **Two real-app `/route` callers the plan does not name** stay green unpatched: `tests/integration/test_s18_route_returns_routable_names.py` and `tests/integration/test_lcd_t13_export_import_e2e.py`.
- **`tests/integration/test_lcd_be32_mcp_description_tools.py` has the counts in a function name** (`..._is_22_with_key_store_and_18_without`): rename with BE-11.
- **`_QUERY_EMPTY_DETAIL` in `services/search_command.py` (line 37) is module-private**, so the shared text needs a public name (BE-5).
- **The failure log text `route handler failed: %s` must keep the exception type in its message:** `tests/server/test_routes_route_telemetry.py` line 211 asserts `"RuntimeError" in r.message`; the plan's added traceback does not change `message`.
- **C7 cites `router.py` lines 270-288 for the empty-names branches; they are at 274-291** (line 296, the `n_routable <= 3` branch, is right).
- **No `tests/test_constants_cli_*` pin exists for the search constants**, only for explain's; the route pin copies explain's.

## Open questions

None. The plan's Q1–Q25 are all resolved. The grounding raised five candidates; each is already answered by the plan, a sibling's code or a measurement, so none is a decision for the owner:

- **Which 504 gets the run-again hint?** Answered by the plan: S32 and its acceptance criterion say "a 504 body prints the server's message followed by the run-again hint"; FE-4 keys it on the 504 status.
- **What is a malformed body in human mode?** Answered by the siblings: `_shape_problem` in `cli/explain.py` treats a missing or null list as empty and flags any other wrong type; FE-2 repeats that rule.
- **How does the service learn which validation rule failed, and what do the new kinds answer in the search tables?** The first is plan Q7 (the rule decides, not the text), left to the implementer; the second is answered by the existing row of `routes_search.py` lines 140-149 (a JSON 500 with the fixed detail), which BE-2 repeats.
- **Do the S32 smoke subprocess and its fake server stay out of proxies?** A test-setup detail for the tester inside T-2, with a ready helper (`keep_loopback_out_of_proxies` in `tests/_fake_model_server.py`).
- **Does the smoke query clear the 0.30 confidence threshold?** A measurement the tester makes inside T-3, not a decision.
