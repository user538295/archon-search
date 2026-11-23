---
feature: Jobs get and list on one shared service across REST, MCP and CLI
plan: 05_jobs_get_and_list-team-plan.md
status: draft         # draft → in-progress → done
---

# 05-JOBS · Jobs get and list on one shared service across REST, MCP and CLI — Task Breakdown

**Story Points:** 20 — estimated 2026-11-11 with /estimate (calculated from 123.0 h)

**How to read this file**

- This is the **order view** for `05_jobs_get_and_list-team-plan.md` — every task is a single-role checkbox in execution order, opening with a dependency graph.
- **Phases are vertical slices**, one per outcome: Phase 1 an MCP agent polls and lists jobs (the walking skeleton: it carries the vocabulary, the new error kind, the service and the render), Phase 2 REST answers from the same service and rejects bad filters, Phase 3 an operator checks one job with `jobs show`, Phase 4 an operator lists and pages jobs and the three interfaces are proven to agree, Phase 5 the Close-out phase. No separate "integrate" phase. Sliced with the `vertical-slicer` skill (behaviour-first order, four-part verticality test and smell check applied). Honest limits: (a) the plan's *Data* section is skipped (no schema, no migration), so the skeleton carries no data foundation, only the vocabulary and the service; (b) Phase 1 is large because both MCP tools, the 25/21 count pins and the registry claims must land in one change (a live tool without a claim fails the parity test, and a count pin cannot be half-updated), and splitting `get_job` from `list_jobs` would edit the same seven count pins and three guarded docs twice; (c) Phase 2 touches one layer (Interface Adapters) because the service it adopts already exists from Phase 1, so its tasks exercise Use Cases and the store through the real routes rather than build them, the same shape as Phase 3 of [04_route-tasks.md](./04_route-tasks.md); (d) Phase 4 closes the field-parity, registry and four-interface proofs because they need the last CLI options; they are the behaviour "the three interfaces return the same jobs" (S1, S2, S31), not a wiring phase.
- Each task carries the **role tag at the end of its title line**, then sub-bullets: **layer · estimate** (decimal hours), **needs · completes**, and a **Tests** block. **needs** = predecessor tasks; **completes** = the scenario `S#` or contract `C#` (from the plan) it makes true or realises. A scenario that spans slices is listed by every task that makes part of it true (S1, S7, S10 and S11 span three interfaces).
- **Tests** are tagged by level. **Unit and integration tests belong to the implementing dev** (test-first); **e2e and manual tests are the tester's tasks**. Kickoff and close-out write no tests. A test that already exists and must stay green is marked `(existing)`; `(existing, rewritten)` marks a test whose assertion, name, import or patch target changes with the task.
- IDs (`BE-#`/`FE-#`/`T-#`/`K#`) are this file's traceability thread; `S#`/`C#`/`Q#` are defined in the plan. New open questions continue the plan's numbering (Q34 onward) and are listed at the end.
- The **Frontend** role is the CLI (Presentation); there is no browser UI. Every server-side layer is **Backend**.
- **Plain terms:** *service* = `JobsService`; *the kind* = the new `ServiceErrorKind` member `JOB_NOT_FOUND`; *the table* = `JOB_CLASS_KINDS` in `jobs/model.py`; *characterization test* = a test written against the old REST handler before it is extracted; *cutover* = the change that turns the new behaviour on and deletes the old.
- **Test-run rule (root `CLAUDE.md` / `tests/CLAUDE.md`):** before any pytest run, check that no pytest worker is alive with `ps -Ao args= | grep -E '[/]bin/pytest|[u]v run pytest'`; one pytest run at a time; the FE and BE tracks may run in parallel as work, not as concurrent test runs. The smoke lane is `uv run pytest tests/smoke/ --no-cov`, local only, never `-n auto`.
- **Ordering rules from the code (not the plan's prose):** (1) the vocabulary (BE-1) and the kind (BE-2) land before the command (BE-3), because the command raises `VALIDATION` with texts built from `JOB_KINDS`, `JOB_STATUSES` and `JOB_SOURCES`, and the service (BE-4) raises the kind; (2) adding the kind turns three pin tests red until the four REST tables, the pin rows and the swc cover check land with it, so they are one change (BE-2); (3) a live MCP tool without a registry claim is `UNCLAIMED_SURFACE` in `test_parity_passes_on_live_surfaces`, so the two claims and the removal of the S5 MCP waiver land with the tools (BE-7); for the same reason `jobs status` is deleted together with its claim (FE-4); (4) both MCP tools must be `async def` (`tests/test_readme_contract.py` finds names by `@app.tool()` then `async def`) and no line before the real gate may contain `if key_store is not None:`; (5) the characterization tests (BE-10) land before anything edits `routes_jobs.py` (BE-12); (6) the `echo` keyword (FE-1) lands before `jobs show --wait --json` (FE-3); (7) the field-parity extension (BE-13) needs the CLI options of FE-5 and both MCP tools, because it reads the live Click tree and the live tool list.
- **Atomic groups (land together):** BE-2 (kind, four tables, pins); BE-7 + BE-8 (the MCP tools, their registry claims and every count pin, about 11 h; develop test-first as several local commits, merge as one change); BE-12 (the REST cutover with both OpenAPI snapshots); FE-4 (delete `jobs status`, its registry claim, its tests). Edit-collision note (merge-conflict risk only, no `needs` edge): `server/schemas.py` (BE-6, BE-11); `tests/parity/registry.py` (BE-7, BE-9, FE-4); `tests/test_adapter_thinness.py` (BE-9 only); `tests/services/test_service_error.py` (BE-2 only); `tests/test_jobs_cmd.py` (FE-3, FE-4, FE-5); `cli/jobs_cmd.py` (FE-3, FE-4, FE-5); `BREAKING.md` and the index (BE-15 only).
- **Rule:** edit your own tasks freely.

---

## References

- **Plan:** [05_jobs_get_and_list-team-plan.md](./05_jobs_get_and_list-team-plan.md) — the full team plan (contracts, scenarios, architecture, allocation). **Always read the plan before you start planning the next task** — it holds the context this file only cites (`S#`/`C#`/`Q#`).
- **Brief:** [05_jobs_get_and_list-brief.md](./05_jobs_get_and_list-brief.md) — the source feature brief behind the plan.
- **Precedent:** [04_route-tasks.md](./04_route-tasks.md) — the S4 task breakdown whose decomposition, atomic groups and close-out split this file reuses.

---

## Task Breakdown

Single-role tasks in execution order, grouped into **vertical slices**. Read **Decisions taken**, **Plan corrections** and **Open questions** at the end first.

### Dependency graph

```mermaid
flowchart LR
  K1([K1 · align])
  subgraph P1["Phase 1 · Poll one job and list jobs from an MCP agent"]
    BE1["BE-1 vocabulary table + guard"]
    BE2["BE-2 JOB_NOT_FOUND + tables"]
    BE3["BE-3 command + normaliser"]
    BE4["BE-4 JobsService"]
    BE5["BE-5 builders"]
    BE6["BE-6 shared render"]
    BE7["BE-7 MCP tools + claims"]
    BE8["BE-8 tool counts + guarded docs"]
    BE9["BE-9 thinness + registry pin"]
    T1["T-1 e2e MCP vs REST"]
    T2["T-2 manual agent flow + large result"]
  end
  subgraph P2["Phase 2 · Read and list jobs over REST from the one service"]
    BE10["BE-10 characterization of REST"]
    BE11["BE-11 jobs 422 declaration"]
    BE12["BE-12 REST cutover + snapshots"]
    T3["T-3 e2e REST rejections"]
  end
  subgraph P3["Phase 3 · Check one job in the terminal with jobs show"]
    FE1["FE-1 echo on poll helper"]
    FE2["FE-2 hint rename"]
    FE3["FE-3 jobs show json + wait json"]
    FE4["FE-4 delete jobs status"]
    T4["T-4 e2e jobs show + rewrites"]
  end
  subgraph P4["Phase 4 · List and page jobs in the terminal; the three agree"]
    FE5["FE-5 jobs list"]
    BE13["BE-13 field parity JOBS_*"]
    BE14["BE-14 four-interface integration"]
    BE15["BE-15 BREAKING + index"]
    T5["T-5 e2e list parity + manual readability"]
    T6["T-6 smoke floor + manual restart"]
  end
  subgraph P5["Phase 5 · Close-out"]
    BE16["BE-16 docs A: architecture + ADR"]
    BE17["BE-17 docs B: guides, manual, repo"]
    BE18["BE-18 tsp move"]
    T7["T-7 manual stale-claim review"]
    T8(["T-8 · close-out & acceptance"])
  end

  K1 --> BE1 & BE2 & BE10 & FE1 & FE2
  BE1 & BE2 --> BE3 --> BE4
  BE4 --> BE5 & BE6
  BE5 & BE6 --> BE7
  BE7 --> BE8 & BE9 & T1 & T2
  BE6 --> BE11
  BE5 & BE10 & BE11 --> BE12
  BE12 & T1 --> T3
  FE1 --> FE3
  FE2 & FE3 --> FE4
  FE4 & T1 --> T4
  FE4 & BE12 --> FE5
  BE7 & BE9 & BE12 & FE5 --> BE13
  BE7 & BE12 & FE5 --> BE14
  BE8 & BE12 & FE5 --> BE15
  FE5 & BE12 & T1 & T3 & T4 --> T5
  T5 & BE12 & FE5 --> T6
  BE8 & BE13 & BE15 --> BE16
  BE8 & BE13 & BE15 & FE5 --> BE17
  BE13 --> BE18
  BE16 & BE17 & BE18 --> T7
  BE13 & BE14 & BE18 & T2 & T6 & T7 --> T8
```

### Phase 0 · Kickoff *(prerequisite; the one cross-cutting step)*

- [x] **K1** — Agree Contracts C1–C9 and the scenario split with the team, and read `learnings.md` in full (root `CLAUDE.md`, "Memory and learning") #team
    - — · 1.0h
    - completes C1, C2, C3, C4, C5, C6, C7, C8, C9
    - Tests

### Phase 1 · Poll one job and list jobs from an MCP agent *(the walking skeleton: an agent that started `export_collection` polls `get_job` until the job ends, lists its jobs with filters and pages, and a bad filter or cursor is rejected with a message; it carries the vocabulary, the new error kind, the service and the shared render)*

- [x] **BE-1** — Put the job vocabulary in `jobs/model.py`: the five names `JOB_CLASS_KINDS` (ordered `(class, kind)` pairs in today's `_job_type` order, base `IngestJob` last), `KIND_FILTER_CLASSES` (`{kind: class}`, exact class), `JOB_KINDS` (C2 message order), `JOB_STATUSES` (from `JobStatus`) and `JOB_SOURCES` (from `VALID_INGEST_SOURCES`), exported in `__all__` and described in the module docstring (line 1); `_job_type` becomes the plain lookup of C3 (first table entry the job is an `isinstance` instance of, else `ingest`); in `types.py` rename the private `_VALID_INGEST_SOURCES` to the public `VALID_INGEST_SOURCES` (used at lines 67 and 69, no other importer); module-level constants only, no import-time assert (`store.py` imports `model.py`). `routes_jobs.py` keeps `_KIND_TYPE_MAP` until BE-12 #backend-role
    - Entities · 4.0h
    - needs K1 · completes C3, S8, S23
    - Tests
        - #unit_test — `test_job_type_for_a_sub_subclass_and_an_unknown_ingest_subclass` — in `tests/test_job_store.py` beside `_archon_job_kinds` (line 1050); written FIRST against today's chain: a sub-subclass of a table class keeps its nearest listed ancestor's kind, an unknown `IngestJob` subclass answers `ingest` (S23)
        - #unit_test — `test_every_archon_job_class_has_exactly_one_table_entry_and_job_type_agrees` — classes from `_archon_job_kinds`; a class missing from the table is a failing test, not an import error; `_job_type(job)` equals the entry of `type(job)`; `KIND_FILTER_CLASSES` is the exact-class reverse (S8, S23)
        - #unit_test — `test_kind_status_and_source_tuples_equal_their_sources` — `set(JOB_KINDS)` equals the table's kinds (ten, with `community_rebuild` and `metadata_reindex`), `JOB_STATUSES` is the eight `JobStatus` values, `set(JOB_SOURCES)` equals `VALID_INGEST_SOURCES` (S8, S23)
        - #integration_test — `test_store_load_and_save_chains_recognise_the_table_strings` — create one job of each class in a `JobStore`, reload from the file, `type(reloaded) is cls`, each persisted `job_type` is in the table; members of `_INGEST_FAMILY_JOB_TYPES` (store.py line 58), `_NOT_STARTED_ON_LOAD_JOB_TYPES` (73) and `_NEVER_SCHEDULED_ON_LOAD_JOB_TYPES` (79) are in the table (S23)
        - #unit_test — `tests/test_description_job.py` (existing) — still imports `_job_type` by name
- [x] **BE-2** — Add `ServiceErrorKind.JOB_NOT_FOUND` (code from `NOT_FOUND_CODE`, fixed text `Job not found` as the new constant `JOB_NOT_FOUND_DETAIL`, no telemetry) to `services/service_error.py` with its entries in `_CODES`, `_FIXED_DETAILS` and `_TELEMETRY` (absent) and the module and class docstrings ("search, explain, route and jobs services"); add one unreachable row (answered like the existing "only another endpoint raises these" rows) to each of the four tables closed with `assert_never`: `routes_search.py` (`_error_response`, lines 105-153), `routes_search_with_context.py` (105-149), `routes_explain.py` (match at line 55) and `routes_route.py` (28-62); `routes_openai_shim.py` ends in `case _` and needs none; add `JOB_NOT_FOUND_DETAIL` to `_DUPLICATED_STRING_CONSTANTS` of the wire-text guard without adding `routes_jobs.py` to `_ADAPTER_SOURCES` (Decisions taken, D3) #backend-role
    - Use Cases · 4.0h
    - needs K1 · completes C2, S22
    - Tests
        - #unit_test — `test_kind_set_is_the_closed_plan_set` — in `tests/services/test_service_error.py` (existing, rewritten, lines 52-74): the exact set holds twenty-one kinds
        - #unit_test — `test_job_not_found_is_fixed_detail_code_not_found_and_records_no_telemetry` — the constants test (line 109) and the fixed-kind table (141-157) gain the kind; the no-telemetry parametrize (229-243) gains it; a caller-supplied detail is refused; the recorded set (112-126) is unchanged (S22)
        - #integration_test — `test_error_table_covers_every_service_error_kind` — in `tests/server/test_routes_search_service_adapter.py` (`_ERROR_TABLE` ends about line 166, check at 170), `tests/server/test_routes_explain_service_adapter.py` (about 135 and 138) and `test_route_rest_error_table_statuses_and_bodies_are_unchanged_set_covers_every_kind` in `tests/server/test_routes_route_service_adapter.py` (rows 76-100, check 102) (existing, rewritten): each gains the row (S22)
        - #integration_test — `test_search_with_context_error_table_covers_every_service_error_kind` — new check in `tests/server/test_routes_search_with_context.py` (`_ERROR_TABLE` lines 178-216) that `{row[0] ...} == set(ServiceErrorKind)`; the file has none today (S22)
        - #unit_test — `test_adapters_keep_no_copy_of_the_wire_text_the_service_owns` (existing, `tests/services/test_service_error.py:259-309`) — stays green with the new constant: `mcp.py`, `schemas.py` and `app.py` carry no `Job not found` copy
- [x] **BE-3** — Add the jobs command in a new `services/jobs_command.py`, modelled on `services/route_command.py`: `JobsListCommand` (`status`, `kind`, `source`, `limit`, `cursor`; frozen, slots) and `JobsGetCommand` (`job_id`), each with its normaliser (status upper-cased, kind and source lower-cased, `limit` default 50); the C2 rules as separate module functions walked in a fixed order (`limit` 1-200 with `limit must be between 1 and 200`, then status, kind, source, each rejecting an empty or unknown value with a text that names the allowed values built from `JOB_STATUSES`, `JOB_KINDS`, `JOB_SOURCES` and echoes nothing); rule 5 (the cursor) needs the filtered list, so it lives in BE-4; texts are `Final[str]` constants #backend-role
    - Use Cases · 4.0h
    - needs BE-1, BE-2 · completes C1, C2, S9, S10, S12, S13, S36
    - Tests
        - #unit_test — `test_normaliser_is_case_insensitive_and_keeps_repeats` — new `tests/services/test_jobs_command.py`; `status=running` and `KIND=Export` normalise; repeated values stay (S9)
        - #unit_test — `test_each_rule_rejects_with_its_text_naming_the_allowed_values` — limit 0, 201 and -1, unknown and blank (`""`) status, kind and source, alone and beside a valid value; the text is built from the tuples and a test pins the final wording to them (S10, S12)
        - #unit_test — `test_the_first_failing_rule_in_the_fixed_order_wins` — limit, then status, kind, source (S13)
        - #unit_test — `test_a_rejected_value_is_never_echoed` — a sentinel string in each filter appears in no `ServiceError` detail (S36)
- [x] **BE-4** — Add `JobsService` in a new `services/jobs_service.py` with `JobsListOutcome` (`items` as domain jobs, `next_cursor`, `total`): plain synchronous `list(command, caller)` and `get(command, caller)`; `list` takes ONE `store.list()` copy and from it keeps the caller's namespace, applies the filters (kind by exact class through `KIND_FILTER_CLASSES`; values OR-ed, filters AND-ed), sorts `created_at` descending (stable), counts `total`, finds the cursor in that filtered list (rule 5: absent, empty, filtered out, another namespace's or finished-while-paging → `ServiceError(VALIDATION, restart text)`; the last item found → empty page, `next_cursor` null, `total` above 0), pages; `get` makes one `store.get` call and answers `JOB_NOT_FOUND` for an unknown id and for another namespace's job alike; only `ServiceError` escapes; no telemetry, no logging of a rejected value; imports no transport (ADR 20 rule 1) and holds only the store #backend-role
    - Use Cases · 7.0h
    - needs BE-3 · completes C1, S3, S5, S6, S7, S8, S11, S14, S35, S36, S38, S39, S40, S42, S43
    - Tests
        - #unit_test — `test_list_is_newest_first_counts_total_before_paging_and_returns_the_next_cursor` — new `tests/services/test_jobs_service.py` on a store fake; `next_cursor` is the last id when more remain (S3, S14)
        - #unit_test — `test_list_scopes_to_the_callers_namespace_and_other_namespaces_never_count` — also a foreign id as cursor (S6, S11)
        - #unit_test — `test_kind_ingest_matches_only_plain_ingest_jobs_and_every_kind_filters` — all ten kinds through the table (S8)
        - #unit_test — `test_cursor_failures_share_one_text_and_the_last_item_cursor_is_found` — unknown, empty, filtered out, foreign and gone all reject with the restart text; last item gives `items` `[]`, `next_cursor` null, `total` above 0; a job leaving `status=RUNNING` between pages makes the cursor stale (S11, S42, S43)
        - #unit_test — `test_get_answers_the_same_job_not_found_for_unknown_and_foreign_ids` — including an empty id (S7)
        - #unit_test — `test_list_reads_the_store_once_and_only_from_that_copy` — a spy store counts `list()` calls and records the copy handed out; `get` calls `store.get` once (S40)
        - #unit_test — `test_service_records_no_telemetry_and_never_logs_a_rejected_value` — sentinel in `status`, `kind`, `source`, `cursor` (S35, S36)
        - #integration_test — `test_stale_cursor_after_a_store_reload_is_rejected_and_survivors_list_the_same` — real `JobStore` file reloaded; a terminal job with `updated_at` older than `_EVICTION_DAYS` (7) is evicted on load (S38)
        - #integration_test — `test_more_than_200_jobs_default_page_is_50_and_limit_200_is_accepted` — a jobs file written directly (each `create*` rewrites the file) and loaded through `JobStore(path)`; `total` tells the caller what it did not read (S39)
- [x] **BE-5** — Add `build_jobs_service(job_store)` and `build_jobs_service_from_state(state)` to `services/container.py` beside the route and explain builders (REST per call from `state.job_store`, no `getattr` default so a missing store fails loudly; MCP lazily from its `job_store` argument; `JobStore` imported under `TYPE_CHECKING`); update the module docstring #backend-role
    - Use Cases · 1.5h
    - needs BE-4 · completes C4
    - Tests
        - #unit_test — `test_container_builds_the_jobs_service_per_call_from_state` — in `tests/services/test_container.py` (existing, rewritten; copy the route test at line 148): two calls, two services over the same store
        - #unit_test — `test_container_jobs_state_without_a_job_store_fails_loudly` — copy of the test at line 170
- [x] **BE-6** — Add the two render functions to `server/schemas.py` beside `render_route_outcome` (line 1445): `render_job_outcome` (a domain job → `JobResponse`, the 18 `job_to_dict` keys) and `render_jobs_list_outcome` (`JobsListOutcome` → `JobListResponse`); `JobsListOutcome` imported under `TYPE_CHECKING`; `schemas.py` gains a module-level import of `jobs/model`; both models stay unchanged and keep no `model_config` #backend-role
    - Interface Adapters · 2.0h
    - needs BE-4 · completes C8, S19
    - Tests
        - #unit_test — `test_render_job_outcome_maps_all_18_fields_field_for_field` — new `tests/server/test_routes_jobs_schemas.py`; `job_type` derived through the table (S19)
        - #unit_test — `test_render_keeps_result_as_a_string_or_an_object_and_progress_as_an_object_or_null` — paths included, nothing trimmed (S19)
        - #unit_test — `test_render_jobs_list_outcome_maps_items_next_cursor_and_total` — an empty list renders `items` `[]`, `next_cursor` null, `total` 0
- [x] **BE-7** — Register the MCP tools `list_jobs` and `get_job` in `server/mcp.py`, both `async def`, before the key-store gate (line 1421), on a lazily built `_shared_jobs_service` over `create_app`'s `job_store`; each resolves the caller first through `_get_request_identity()` (`get_http_request` stays a module attribute) and is refused before anything else; a missing store answers `McpErrorResponse(error=JOB_STORE_NOT_CONFIGURED_DETAIL, code=INTERNAL_ERROR_CODE)` as `export_collection` does (checked after the identity); `ServiceError` becomes `McpErrorResponse(error=error.detail, code=error.code)` with no per-kind branch; the render runs inside `except ValidationError`, logs, and answers a fixed `schema_validation_error` text per tool as `route` does; descriptions say that `kind` matches the response's `job_type` (not its own `kind` field), that the default page is 50 and how to poll; `SEARCH_TOOL_NAMES` (line 175) is unchanged; no helper named `list_jobs` or `get_job` besides the tools; in the same change `tests/parity/registry.py` row S5 claims `list_jobs` and `get_job` and drops the MCP pending waiver (lines 126-134; the `jobs status` claim and `service_method: None` stay) #backend-role
    - Interface Adapters · 6.5h
    - needs BE-5, BE-6 · completes C6, S1, S2, S7, S15, S16, S17, S18, S19, S35, S36
    - Tests
        - #unit_test — `test_mcp_jobs_without_identity_is_refused_before_a_service_is_built` — new `tests/server/test_mcp_jobs_service.py` (`stubbed_fastmcp()`, `get_http_request` patched to raise); both tools (S16)
        - #unit_test — `test_mcp_jobs_without_a_store_answers_job_store_not_configured_and_both_tools_register` — `registered_tools()` builds `create_app` with no `job_store` (S15)
        - #unit_test — `test_mcp_jobs_keep_their_codes_and_never_echo_a_rejected_value` — `validation_error` with the allowed-values and restart texts, `not_found` with `Job not found`, `internal_error`, `schema_validation_error`; sentinel appears nowhere (S10, S11, S36)
        - #unit_test — `test_mcp_jobs_descriptions_say_kind_is_the_job_type_and_how_to_poll` — in `tools/list`, arguments `status`, `kind`, `source`, `limit`, `cursor` and `job_id` (S17)
        - #integration_test — `test_mcp_list_and_get_job_on_a_real_app_two_namespaces_and_all_ten_kinds` — `make_real_app(namespaces=..., mcp_enabled=True)` with `mcp_tool_call`; jobs of all ten kinds through the store, filter each kind, foreign id is `not_found` identical to unknown (S1, S2, S7)
        - #integration_test — `test_mcp_jobs_record_no_telemetry_and_are_not_cancelled_on_disconnect` — telemetry enabled, nothing enqueued; `tests/server/test_mcp_cancel_on_disconnect.py` lines 391-392 (existing) still pin exactly three tools (S18, S35)
        - #unit_test — `test_parity_passes_on_live_surfaces` (existing) — both tools claimed, the pending waiver gone
- [x] **BE-8** — Change every count of MCP tools to 25, and 21 without a key store, in the same change as BE-7: the `mcp.py` docstring (line 467, "19 RAG tools" → 21); `tests/test_readme_contract.py` (lines 37-39 and 42-43); `tests/integration/test_mcp_slice1_be3.py` (docstring lines 3-6, 104-111, 134; the `23` and `19` test names and bodies at 100-152); `tests/integration/test_lcd_be32_mcp_description_tools.py` (`_TOTAL_WITH_KEY_STORE` and `_TOTAL_WITHOUT_KEY_STORE`, lines 32-33, and the test name at 37-44); `tests/test_mcp_export.py` (115-124), `tests/server/test_mcp_explain.py` (109-112), `tests/server/test_mcp_update_collection.py` (83-95), each with comments, docstrings and any test name carrying 19 or 23; a re-grep of `tests/` for other 19 or 23 pins; and the three sentences `tests/test_mcp_tool_count_docs.py` reads: `README.md` line 214 plus the tool-name list, `Documentation/DeveloperGuide/05_mcp_integration.md` (lines 15 and 109) and `Documentation/Architecture/600_api_reference_or_public_interface.md` (line 543 and the tool table) #backend-role
    - Interface Adapters · 4.5h
    - needs BE-7 · completes S17, S33
    - Tests
        - #unit_test — `test_mcp_tool_count_docs.py` (existing) — the heading `25 tools, named exactly as in mcp.py`, exactly one `21 always register`, the `result.tools` array of 25 and `25 tools total — the 21 ... tools always register` read true against the code
        - #unit_test — `test_readme_contract.py` (existing, rewritten) — 25, 21 and every tool name backticked, `list_jobs` and `get_job` included
        - #integration_test — `test_mcp_tools_list_returns_25_with_a_key_store_and_21_without` — `test_mcp_slice1_be3.py` and `test_lcd_be32_mcp_description_tools.py` (existing, rewritten, test names renamed); both new tools in both lists, registered before the key-store gate (S17)
- [x] **BE-9** — Extend the adapter-thinness scan to jobs in `tests/test_adapter_thinness.py`: add `routes_jobs.py` to `_WHOLE_MODULE_ADAPTERS` (it passes today: its resume, delete and ingest handlers import none of the forbidden modules) and `list_jobs` and `get_job` to `_MCP_SCANNED_TOOLS`; the synthetic-tree builder writes the route file; every synthetic MCP source (`_MCP_WITH_OTHER_TOOLS_USING_FORBIDDEN`, the inline helper-tree source, the three "refuses an MCP module without the ..." sources) gains both tool definitions, or `scan_adapters` raises `LookupError`; then add the registry pin `test_registry_s5_row_names_the_jobs_service_methods_and_has_no_waiver` after the S4 pin (`tests/parity/test_parity.py:606-616`) with `service_method` `JobsService.list, JobsService.get` set in the registry row #backend-role
    - Frameworks & Drivers · 3.5h
    - needs BE-7 · completes S21, S32
    - Tests
        - #unit_test — `test_thinness_scan_raises_filenotfound_for_a_missing_routes_jobs_and_lookuperror_for_a_missing_tool` — one per tool and for the route file; the synthetic builder writes `routes_jobs.py` (S32)
        - #unit_test — `test_thinness_scan_flags_a_forbidden_import_in_routes_jobs_or_in_a_tool_body_and_a_tainted_helper` — twins of the existing violation tests (S32)
        - #unit_test — `test_registry_s5_row_names_the_jobs_service_methods_and_has_no_waiver` — pins `service_method` and two MCP claims; the `jobs status` assertion is added by FE-4 (S21)
- [x] **T-1** — Create `tests/smoke/test_jobs.py` (module carries the `smoke_e2e` xdist group; `_run_cli` imported from `test_cli_explain`, `_ESCAPE_CHARACTER` from `test_cli_search`) and prove the MCP tools against a real server: a module fixture that starts at least three jobs of two kinds one at a time (a reindex of `smoke` and a second reindex only after the first ends, a `metadata_reindex` through `POST /collections/smoke/reindex-metadata`, a sync through `POST /sync`, and an `export_collection` through `fastmcp.Client`, whose real-server timing nobody has measured: measure it first, expect QUEUED for up to one 5 s scheduler tick), then waits until no job is non-terminal #tester-role
    - — · 5.0h
    - needs BE-7 · completes S1, S2, S4, S10, S37
    - Tests
        - #e2e_test — `test_e2e_mcp_get_job_equals_rest_for_a_terminal_job` — start an export through MCP, poll `get_job` to a terminal status, then `GET /jobs/{id}` equals the MCP body field for field (S1, S37)
        - #e2e_test — `test_e2e_mcp_list_jobs_filters_and_pages_like_rest` — same `kind` filter on REST and `list_jobs`, `limit` 1 until `next_cursor` is null inside a narrow filter (never the whole shared list: other modules leave jobs behind, so no absolute counts or fixed order); ids, order and `total` equal (S2, S4)
        - #e2e_test — `test_e2e_mcp_list_jobs_rejects_one_bad_value_per_filter_with_the_allowed_values` — `validation_error` in `structured_content` (`raise_on_error=False`), the text names the allowed values (S10)
- [x] **T-2** — Review the agent experience by hand #tester-role
    - — · 2.5h
    - needs BE-7 · completes S1, S37, S39
    - Tests
        - #manual_test — Agent flow — a real MCP agent starts `export_collection`, polls `get_job` until a terminal status, reads `result` or `error`, then lists with a filter and pages with `next_cursor` (non-automatable: an LLM agent's judgement; the shape, the equality with REST and the paging are automated in T-1) (S1, S37)
        - #manual_test — Large result — list 200 jobs with large `result` values in an agent session and confirm the default of 50 keeps the context small and `total` tells the agent what it did not read (non-automatable: an agent's context window, and 200 real jobs take minutes of scheduler ticks; the 200-job count behaviour is proven in BE-4) (S39)

### Phase 2 · Read and list jobs over REST from the one service *(an API client, and the CLI that reads through REST, now gets `community_rebuild` and `metadata_reindex` as filters and a message for a bad `status`, `kind`, `source` or `cursor` instead of an empty list or page 1; the success wire stays identical)*

- [x] **BE-10** — Write the characterization tests for the REST behaviour that stays, against the old handlers and through their HTTP surface, before anything extracts them: new `tests/test_routes_jobs_characterization.py` (precedent `tests/test_routes_route_characterization.py`; fixture copied from `tests/test_jobs_list_resume.py:50-61`: `create_app(config, tmp_store)` with a mock `search_store`). Do not duplicate what `tests/test_jobs_list_resume.py` and `tests/test_routes_jobs.py` already pin (namespace isolation of the list, default limit with `total=60`, cursor paging, `kind=ingest` exact class, source filters, list 401, unknown id status, cross-namespace 404) #backend-role
    - Interface Adapters · 3.5h
    - needs K1 · completes S6, S7, S14, S41
    - Tests
        - #integration_test — `test_get_job_404_body_is_exactly_job_not_found_for_unknown_and_foreign_ids` — `{"detail": "Job not found"}` for both (S7, S41)
        - #integration_test — `test_list_is_newest_first_and_total_counts_before_paging_with_filters_applied` — (S41)
        - #integration_test — `test_list_limit_bounds_1_and_200_are_accepted_and_0_and_201_answer_the_framework_422_list` — (S41)
        - #integration_test — `test_list_filters_are_case_insensitive_or_within_one_filter_and_across_filters` — `QUEUED`, `CANCELLING` and `source=maintenance` accepted (S41)
        - #integration_test — `test_a_job_created_between_two_pages_does_not_shift_or_repeat_the_later_pages` — it sorts first (S14)
- [x] **BE-11** — Add the jobs `422` declaration helper to `server/schemas.py` beside `route_422_response()` (line 659): a fresh dict per call built with `ErrorDetail` plus the framework's `HTTPValidationError` content and a jobs-specific description (the existing helper's text names the graph-communities code); the helper is not yet used #backend-role
    - Interface Adapters · 1.5h
    - needs BE-6 · completes C5
    - Tests
        - #unit_test — `test_jobs_422_response_documents_both_body_shapes_with_a_jobs_description` — in `tests/server/test_routes_jobs_schemas.py`; keeps the `HTTPValidationError` reference
        - #unit_test — `test_jobs_422_response_returns_a_fresh_dict_each_call` — twin of `tests/server/test_search_explain_error_contract.py:234`
- [x] **BE-12** — Cut `GET /jobs` and `GET /jobs/{job_id}` over to the service in `server/routes_jobs.py`, as one atomic task: caller from `caller_identity`; the service built per request with `build_jobs_service_from_state(request.app.state)`; `list_jobs` and `get_job` keep their names, `Query(ge=1, le=200)` for `limit` and no docstring (a docstring would change the OpenAPI `description`); one `_error_response` table over all twenty-one kinds ending in `assert_never` (`VALIDATION` → `422` `{"detail": text}`, `JOB_NOT_FOUND` → `404` `{"detail": "Job not found"}`, every other kind an unreachable row, no `case _`); `GET /jobs` gains `responses={422: ...}` from BE-11, `GET /jobs/{job_id}` gains none; delete `_KIND_TYPE_MAP` (lines 960-969) and the `DeleteJob` import it alone used (line 58, ruff F401); `resume_job`, `delete_job` and every symbol the four importers take stay untouched; regenerate both snapshots together with `uv run pytest tests/server/test_openapi_snapshot.py --update-openapi-snapshot` #backend-role
    - Interface Adapters · 8.0h
    - needs BE-5, BE-10, BE-11 · completes C5, S8, S10, S11, S12, S20, S21, S22, S35, S36, S41
    - Tests
        - #integration_test — `test_jobs_rest_error_table_statuses_and_bodies` — new `tests/server/test_routes_jobs_service_adapter.py` with a stub service (mirror `test_routes_route_service_adapter.py`): `422` `{"detail": text}`, `404`, `401` without a caller; `{row[0] ...} == set(ServiceErrorKind)`; a direct `_error_response` call for the unreachable row (S22)
        - #integration_test — `test_every_server_module_closed_with_assert_never_is_one_of_five` — new discovery test pinning `{routes_search, routes_search_with_context, routes_explain, routes_route, routes_jobs}` (S22)
        - #integration_test — `test_rest_filters_all_ten_kinds_and_rejects_bad_values_and_cursors` — real app and store, jobs of all ten kinds created through the store; `kind=community_rebuild` and `kind=metadata_reindex` filter; bad `status`, `kind`, `source`, blank value and bad `cursor` answer `422` with the allowed-values or restart text, the first failing rule wins; `limit` 0 and 201 keep the framework `422` list (S8, S10, S11, S12)
        - #integration_test — `test_rest_rejection_never_echoes_a_sentinel_in_the_body_or_the_apps_logs` — sentinel in each filter and the cursor; `caplog` has it nowhere; no telemetry entry is enqueued (S35, S36)
        - #integration_test — `test_openapi_spec_matches_snapshot` and `test_openapi_snapshots_regenerated_match` and `tests/integration/test_be18_provider_notes_removal.py::test_both_openapi_snapshots_match` (existing) — the two snapshots differ from before only by the `GET /jobs` `422` declaration; `operationId`s `list_jobs_jobs_get` and `get_job_jobs__job_id__get` unchanged (S20)
        - #integration_test — `tests/test_routes_jobs.py`, `tests/test_jobs_list_resume.py`, `tests/test_routes_jobs_characterization.py`, `tests/integration/test_be33_description_job.py` and `tests/server/test_csp120_be3_sync_route.py` (existing) — stay green unpatched, `DELETE` still answers `{"detail": "Job not found"}` from its own literal (S41)
        - #unit_test — `tests/test_layer_import_boundary.py` and `tests/test_adapter_thinness.py` (existing) — the four `routes_jobs` importers' symbols did not move, so no allowlist entry becomes stale; `routes_jobs.py` imports no forbidden module (S21)
- [x] **T-3** — Prove the REST rejections and the equality with MCP against a real server, added to `tests/smoke/test_jobs.py` #tester-role
    - — · 3.0h
    - needs BE-12, T-1 · completes S8, S10, S11, S12
    - Tests
        - #e2e_test — `test_e2e_rest_rejects_one_bad_value_per_filter_and_a_bad_cursor_with_the_text` — `422` `{"detail": text}` naming the allowed values; a cursor of an unknown id answers the restart text; `limit=0` answers the framework `422` list (S10, S11, S12)
        - #e2e_test — `test_e2e_rest_filters_metadata_reindex_and_returns_the_same_ids_as_list_jobs` — the kind that was not filterable before, started by the T-1 fixture; REST and MCP ids equal (S8)
        - #e2e_test — `test_e2e_rest_unknown_job_id_is_404_job_not_found_like_mcp` — (S7)

### Phase 3 · Check one job in the terminal with `jobs show` *(an operator has one command for one job: `jobs show <id>` with `--json` and `--wait`, every hint that `ingest`, `sync`, `collection`, `backup` and `export` print points to it, and `jobs status` is gone; it runs over REST, which Phase 2 already moved onto the service)*

- [x] **FE-1** — Give `_poll_job_to_end` in `cli/_helpers.py` (lines 289-356) one opt-in keyword-only parameter `echo: Callable[[str], None] | None = None`, resolved inside each call (`None` → `click.echo`; a default of `click.echo` would bind at definition and ignore a later patch), used at exactly two sites, the progress line (line 345) and the interrupt line (line 353); the timeout hint (312-315), connect and HTTP errors stay on stderr; update the docstring (295-300) and the `_clean` docstring (128-134), which lists the "server's words on stderr" exceptions #frontend-role
    - Presentation · 2.0h
    - needs K1 · completes C7, S27
    - Tests
        - #unit_test — `test_poll_job_to_end_default_prints_progress_and_the_interrupt_line_to_stdout` — in `tests/test_poll_job_helper.py` style (`_job_response`, `capsys`); the existing `_poll_job` tests stay green unchanged (S27)
        - #unit_test — `test_poll_job_to_end_sends_progress_and_the_interrupt_line_to_the_recorder_and_the_rest_stays_on_stderr` — a recorder `echo`; timeout and error lines still on stderr (S27)
        - #unit_test — `test_settle_default_echo_leaves_collection_py_output_as_it_was` — beside `tests/test_cli_collection_describe.py:698`; `collection.py` `_settle` calls `_poll_job_to_end` without the parameter and still prints progress and the interrupt line on stdout (S27)
- [x] **FE-2** — Rename the hint everywhere it is built or spelled: `_jobs_status_hint` (`_helpers.py:284-286`, docstring included) becomes `_jobs_show_hint`, the backup constant `_JOBS_STATUS_HINT` (`backup_cmd.py:40`, used at 224 and 230) becomes `_JOBS_SHOW_HINT`, the importers (`backup_cmd.py:29`, `collection.py:20`, `export_cmd.py:14`) follow, and the literal strings the helper does not build say `archon-search jobs show <id>`: `collection.py` lines 110 (`collection list`, empty), 161 (`collection add`) and 722 (`reindex-metadata`), `ingest.py:66`, `sync.py:60`; keep the `<id>. Track progress with:` shape the smoke tests parse and the `Check status:` prefix (D5) #frontend-role
    - Presentation · 3.5h
    - needs K1 · completes S29
    - Tests
        - #unit_test — `test_backup_timeout_hints_say_jobs_show` — `tests/test_cli_backup.py` lines 494-497, 529-532, 566-569, 605-608 (existing, rewritten)
        - #unit_test — `test_export_and_import_timeout_hints_say_jobs_show` — `tests/test_cli_export.py` lines 285-287 and 420-422 (existing, rewritten)
        - #unit_test — `test_ingest_sync_collection_add_reindex_metadata_describe_and_empty_list_hints_say_jobs_show` — none is pinned today; new asserts in `tests/cli/test_ingest_fe5.py`, `tests/test_csp120_fe6_sync_cmd.py`, `tests/cli/test_reindex_metadata_cli.py`, `tests/test_cli_collection.py` (add; the list hint at 891-926 keeps `jobs list`) and `tests/test_cli_collection_describe.py` (S29)
- [x] **FE-3** — Rework `jobs show` in `cli/jobs_cmd.py` (`show_cmd`, about lines 155-223) onto the shared helpers the `route` and `explain` commands use: `_send_or_exit`, `_error_message`, `_json_payload`, `--json` declared as `json_flag` as in `cli/route.py:93` (prints the REST body with `json.dumps(indent=2, sort_keys=True)` and nothing else on stdout); a `404` without `--wait` keeps `Job <id> not found.` on stderr with exit 1, any other non-200 answers one `Error: ...` line; exit 1 for FAILED, FAILED_EXPIRED, CANCELLED in text and `--json` alike; `--wait` text keeps `_poll_job` untouched (module attribute name `_poll_job` stays: tests patch it); `--wait --json` calls `_poll_job_to_end(..., echo=functools.partial(click.echo, err=True))` (module attribute `_poll_job_to_end` imported by name), prints the final body in any terminal status, exits 1 for the three failure statuses, and a returned `{}` (timeout or interrupt) prints nothing on stdout and exits 0 #frontend-role
    - Presentation · 5.0h
    - needs FE-1 · completes C7, S1, S7, S26, S27, S30
    - Tests
        - #unit_test — `test_show_matrix_of_done_failed_failed_expired_cancelled_and_unknown_in_text_and_json` — new `tests/cli/test_jobs_show.py` with real `httpx.Response` objects (a `MagicMock` response makes `_error_message` print a garbage retry note); exit 1 for FAILED, FAILED_EXPIRED, CANCELLED and the unknown id, 0 otherwise, in both modes (S7, S26)
        - #unit_test — `test_show_wait_json_stdout_holds_only_the_body_and_progress_goes_to_stderr` — patches `archon_search.cli.jobs_cmd._poll_job_to_end`; a timeout or interrupt prints nothing on stdout and exits 0; FAILED prints the body and exits 1 (S27)
        - #unit_test — `test_show_wait_text_keeps_poll_job_and_an_unknown_id_prints_the_shared_poll_error` — `Error polling job: server returned 404: ...`, exit 1; the existing `--wait` tests at `tests/test_jobs_cmd.py:637-679` stay (S27)
        - #unit_test — `test_show_prints_one_stderr_message_for_a_401_a_stopped_server_a_422_and_a_non_object_200_body` — no `--wait` (S30)
        - #integration_test — `test_cli_jobs_show_json_equals_get_jobs_id_for_the_same_job_and_a_foreign_namespace_job_is_not_found` — new `tests/integration/test_cli_jobs_real_app.py` (template `test_cli_route_real_app.py`; seed through `client.app.state.job_store` and set seeded jobs terminal; `cli.invoke(main, [...], token=...)` for the second namespace): `--json` stdout equals the REST body; `Job <id> not found.` on stderr exit 1 (S1, S7)
        - #integration_test — `test_cli_jobs_show_wait_json_on_a_seeded_done_job_returns_without_sleeping` — (S27)
- [x] **FE-4** — Delete `jobs status`: `status_cmd` (`jobs_cmd.py:226-285`) and the module docstring entry (lines 11-12); in the same change remove its claim in `tests/parity/registry.py` (lines 145-149) and rewrite its tests; extend the BE-9 registry pin by the assertion that the S5 row has no `jobs status` claim #frontend-role
    - Presentation · 3.0h
    - needs FE-2, FE-3 · completes C7, S28, S29
    - Tests
        - #unit_test — `test_jobs_status_is_an_unknown_command_exit_2_and_help_lists_the_remaining_two` — in `tests/cli/test_main.py`: `jobs status` exits 2 with `No such command`, `main.commands["jobs"]` is the group with `list` and `show` (S28)
        - #unit_test — `test_cli_source_holds_no_jobs_status_text` — scan over `archon_search/cli/*.py` (precedent `tests/test_c1_bug_repros.py:1607`, `Path(cli_pkg.__file__).parent`) (S29)
        - #unit_test — `tests/test_jobs_cmd.py` (existing, rewritten) — `TestJobsStatusDone` (60-108), `TestJobsStatusFailed` (114-156), `TestJobsStatusInProgress` (162-177), `TestJobsStatus404` (183-217), `TestJobsStatusConnectionErrors` (220-250), the once-only test (316), `test_status_output_has_no_control_characters` (719-728, and the class docstring at 688) and `TestJobsStatusFailedNoError` (834-845) are deleted or re-pointed at `jobs show`; `test_show_wait_failed_exits_1` (652-655) stays (S28)
        - #unit_test — `test_parity_passes_on_live_surfaces` (existing) and `test_registry_s5_row_names_the_jobs_service_methods_and_has_no_waiver` (BE-9, extended) — no `CLAIMED_SURFACE_MISSING`, no `UNCLAIMED_SURFACE`, no `jobs status` claim
- [x] **T-4** — Prove `jobs show` and the removed command against a real CLI subprocess and rewrite the smoke tests that pinned `jobs status`: in `tests/smoke/test_cli.py` the section comment (line 472), `test_e2e_collection_add_progress_hint` (596-631, docstring and the assertion at 629-631 say `jobs show`, assert `jobs status` absent) and `test_e2e_jobs_status_after_reindex` (741-811, becomes a `jobs show` test asserting through `--json` or a multiline `^status\s+DONE$`: `jobs show` text has no colon after the key, unlike `jobs status`); in `tests/smoke/docker/test_docker_cli.py` the module docstring (line 22) and `test_jobs_status_reports_status` (738-806, renamed 1:1 so the child-suite count holds) #tester-role
    - — · 4.0h
    - needs FE-4, T-1 · completes S1, S28, S29
    - Tests
        - #e2e_test — `test_e2e_cli_jobs_show_json_equals_rest_and_mcp_for_the_same_job` — added to `tests/smoke/test_jobs.py`; the three bodies equal for a terminal job (S1)
        - #e2e_test — `test_e2e_cli_jobs_status_is_an_unknown_command` — subprocess exit 2 with `No such command` on stderr (S28)
        - #e2e_test — `test_e2e_collection_add_progress_hint` and `test_e2e_jobs_show_after_reindex` (existing, rewritten) — the hint says `jobs show` and never `jobs status`; the reindex job ends DONE and `jobs show --json` says so (S29)

### Phase 4 · List and page jobs in the terminal *(an operator lists jobs with `--kind`, `--source` and `--cursor`, sees full ids it can paste into `jobs show`, and reads the same ids in the same order on REST, MCP and the CLI)*

- [x] **FE-5** — Rework `jobs list` in `cli/jobs_cmd.py` (`list_cmd`, about lines 83-153) onto the same shared helpers: add repeatable `--kind` and `--source`, `--cursor` sent only when given (through `_given`), `--json` as `json_flag`; request `httpx.get(f"{base_url}/jobs", params=[("limit", n), ("status", s)..., ("kind", k)..., ("source", s)..., ("cursor", c)])` (names and order held by C5 and C9; the existing `test_list_forwards_*` read `call_args[1]["params"]` as a list of tuples); the table prints the full 36-character id with the header and the rule widened (compute both from one width constant: the old rule was 94 against a 97-wide header), TYPE, COLLECTION, STATUS, STARTED, ELAPSED, ends with `Showing N of T jobs.` and, when `next_cursor` is not null, one `Next page: --cursor <cleaned value>` line (replacing `use --limit to see more (max: 200)`); `No jobs found.` only in text mode and only when `total` is 0, an empty page with `total` above 0 prints the header, the rule, no rows and `Showing 0 of T jobs.`; `--json` prints the REST body for any list, an empty one included; `--limit` stays Click's `IntRange(1, 200)` (usage error, exit 2, no request); every server string is cleaned; once `_send_or_exit` is used, drop the now unused `_CONNECT_FAIL` and `_server_connect_fail_msg` imports #frontend-role
    - Presentation · 7.0h
    - needs FE-4, BE-12 · completes C7, S2, S4, S5, S10, S11, S12, S24, S25, S30, S42, S43
    - Tests
        - #unit_test — `test_list_sends_kind_source_status_repeated_and_cursor_only_when_given` — new `tests/cli/test_jobs_list.py` with real `httpx.Response` objects (S25)
        - #unit_test — `test_list_table_shows_36_character_ids_footer_and_a_next_page_line_and_cleans_control_characters` — an id copied from the table is the full id; no next-page line when `next_cursor` is null (S24)
        - #unit_test — `test_list_empty_text_rules` — `No jobs found.` only when `total` is 0; an empty page with `total` above 0 prints header, rule and `Showing 0 of T jobs.`; `--json` prints the body and no table text for an empty list (S5, S25, S42)
        - #unit_test — `test_list_json_prints_exactly_the_rest_body_sorted_with_indent_2_and_exit_codes_match_text_mode` — (S25)
        - #unit_test — `test_list_prints_one_stderr_message_for_a_rejected_filter_a_stale_cursor_a_401_a_stopped_server_and_an_unexpected_body_and_limit_outside_1_to_200_is_exit_2` — both `422` shapes (string and list `detail`) read as one message; `post`/`get` not called for the usage error (S10, S11, S12, S30, S43)
        - #integration_test — `test_cli_jobs_list_json_equals_get_jobs_for_filtered_paged_empty_and_cross_namespace_requests_and_an_id_from_the_list_is_accepted_by_show` — in `tests/integration/test_cli_jobs_real_app.py`; after BE-12 also a rejected filter, a rejected cursor and a stale cursor print the server's message, exit 1 (S2, S4, S10, S11, S24, S43)
        - #unit_test — `tests/test_jobs_cmd.py` (existing, rewritten) — `_data_rows` (lines 44-53) also skips `Next page:` lines; `test_list_prints_job_id_truncated` (352) pins the full id; the footer tests (450, 529) pin `Showing N of T jobs.` plus the next-page line; `test_list_server_error_exits_1` (about 398, a `MagicMock` response asserting `500` in the output) uses a real `httpx.Response` and the `Error: <body>` form; `test_list_limit_zero_rejected` and the over-max test assert exit 2, not `!= 0`
        - #unit_test — `tests/test_cli_260_connection_refused_ux.py` (existing, rewritten, lines 320 and 326-331) — drop `jobs_cmd` from the tuple that requires `jm._server_connect_fail_msg is _helpers._server_connect_fail_msg` (D6)
        - #unit_test — `tests/test_layer_import_boundary.py` and `tests/test_cli_startup_latency.py` (existing) — `jobs_cmd.py` imports only `cli/_helpers`, `constants`, click, httpx and the standard library (S21)
- [x] **BE-13** — Add field-level parity for jobs: in `tests/parity/field_parity.py` a separate jobs surfaces type and its own collectors (`FieldParitySurfaces` and its four existing sets stay unchanged): a surface set per operation (list and get), REST query and path parameters read from the live OpenAPI document (`create_app(cfg, JobStore(...)).openapi()` as `tests/server/test_openapi_snapshot.py:55-58` builds it), a nested Click lookup for `jobs list` and `jobs show` (`_cli_command_fields` at line 349 does a top-level lookup only), the render's `job_to_dict` keys as the response source (never the domain `IngestJob`, which carries off-wire fields); in `tests/parity/field_registry.py` the `JOBS_LIST_REQUEST_FIELD_MAPPINGS`, `JOBS_GET_REQUEST_FIELD_MAPPINGS` and two response tables (template: `ROUTE_*`, lines 482-502): five list request concepts and `job_id` across the command, REST, MCP and CLI options (`--status`, `--kind`, `--source`, `--limit`, `--cursor`, `job_id`), 18 response leaves plus `next_cursor` and `total`; own exemption dicts with a stated reason each (`--json`, `--api-url`, `--api-key`, and on `jobs show` `--wait`, `--timeout`), no field-level waiver; the pin on `TRANSPORT_EXEMPTIONS` stays #backend-role
    - Frameworks & Drivers · 6.0h
    - needs BE-7, BE-9, BE-12, FE-5 · completes C9, S31
    - Tests
        - #unit_test — `test_jobs_list_request_fields_map_across_command_rest_mcp_and_cli` — in `tests/parity/test_field_parity.py` (template: the route block at lines 931-1006); no field waiver (S31)
        - #unit_test — `test_jobs_get_request_field_and_response_leaves_match_render_rest_and_mcp_without_waivers` — 18 leaves plus `next_cursor` and `total` (S31)
        - #unit_test — `test_the_jobs_harness_extension_catches_a_missing_option_a_missing_leaf_and_an_unreachable_rest_parameter` — synthetic unit tests of the extension itself
        - #unit_test — `test_the_transport_exemptions_are_exactly_the_three_cli_options` (existing, lines 535-536) and `test_parity_passes_on_live_surfaces` (existing) — still green (S31)
- [x] **BE-14** — Add jobs to the four-interface integration test in `tests/integration/test_be22_four_interface_parity.py` (route trio at lines 251-320 is the template): on one real app, REST, the MCP tools through `mcp_tool_call` and the CLI `--json` through `cli_against_app` (`jobs_cmd.list_cmd` and `show_cmd`) return one shape from one code path #backend-role
    - Frameworks & Drivers · 4.0h
    - needs BE-7, BE-12, FE-5 · completes S1, S2, S10, S11
    - Tests
        - #integration_test — `test_job_returns_one_body_on_rest_mcp_and_cli_json` — the 18 fields equal on all three; the MCP answer has no `code` key (S1)
        - #integration_test — `test_filtered_and_paged_lists_return_the_same_ids_order_and_total_on_all_three` — (S2)
        - #integration_test — `test_a_bad_filter_and_a_bad_cursor_are_rejected_on_every_interface` — REST `422`, MCP `validation_error`, CLI exit 1 with the message (S10, S11)
        - #integration_test — `test_after_a_store_reload_survivors_list_the_same_and_a_stale_cursor_is_rejected_on_all_three` — `make_real_app` entered twice on the same `tmp_path`, so the second app reloads the same job file (`JOBS_FILE_NAME`, `tests/integration/conftest.py` lines 50 and 204); first step: prove the second app really loads that file; between the two apps a terminal job's `updated_at` is back-dated past `_EVICTION_DAYS` (7) in the file; then REST, `list_jobs` and `jobs list --json` list the same survivors in the same order with the same `total`, and a cursor taken before the reload that names the evicted job is rejected with the restart text on each (S38, S11; owner decision Q34, option C)
- [x] **BE-15** — Write the three `[next release]` entries in `BREAKING.md` (newest first, above the `route` entry at line 11, format `### [next release] — <title> (YYYY-MM-DD)` with Surface, What changed, Migration and Announced in), one per change surface: (1) the two new MCP tools and the count change (23 → 25, 19 → 21); (2) the CLI: `jobs status` removed and `jobs show` replaces it, `jobs list` prints full ids and gains `--kind`, `--source`, `--cursor`, `--json`, `jobs show` gains `--json`, every hint says `jobs show`; (3) the three REST list changes (a bad `status`, `kind`, `source` or `cursor`, an empty value included, answers `422`; `community_rebuild` and `metadata_reindex` become filterable; `GET /jobs` declares the `422` body, so both OpenAPI snapshots change); add rows NR-107, NR-108 and NR-109 to `Documentation/MigrationGuide/03_breaking_changes_index.md` in the same change (the source cell quotes the exact heading) and move the prose counts (171 → 174 headings, 106 → 109 indexed rows; line 17 is confirmed, check line 32) #backend-role
    - Frameworks & Drivers · 2.5h
    - needs BE-8, BE-12, FE-5 · completes S34
    - Tests
        - #unit_test — `test_removed_engine_repo_guard.py`, `test_sanitized_wire_text_docs.py`, `test_mcp_tool_count_docs.py` (existing) — every `BREAKING.md` heading has an index row (`test_breaking_md_headings_have_index_rows`), the 65-heading allowlist pin still holds, no old heading is reworded
- [x] **T-5** — Prove the three-way list against a real server, added to `tests/smoke/test_jobs.py`, and review the terminal table by hand #tester-role
    - — · 5.0h
    - needs BE-12, FE-5, T-1, T-3, T-4 · completes S2, S4, S10, S24
    - Tests
        - #e2e_test — `test_e2e_list_same_ids_order_and_total_on_rest_mcp_and_cli_json` — same `kind` filter, `limit` 1 until `next_cursor` is null on all three inside a narrow filter, ids, order and `total` equal (S2, S4)
        - #e2e_test — `test_e2e_cli_jobs_list_text_prints_full_ids_footer_and_no_escape_and_an_id_works_in_jobs_show` — a 36-character id regex, `Showing N of T jobs.`, no `\x1b`, `--limit 1` prints a `Next page: --cursor` value that the next call accepts, an id from the table goes into `jobs show` and exits 0 (S24)
        - #e2e_test — `test_e2e_cli_jobs_list_rejects_a_bad_kind_with_the_server_message_exit_1` — (S10)
        - #manual_test — Terminal readability and `--json | jq` — run `archon-search jobs list` against a server with many jobs in a real terminal: the table with 36-character ids (about 122 columns, wrapping on a narrow terminal is an accepted trade-off) reads well, the next-page line is easy to copy, `--json | jq` works (non-automatable: how the table reads to a person, and pipes are not a TTY; the id regex, footer, escape-free output and JSON parse are automated above) (S24)
- [x] **T-6** — Close the smoke lane and check a real restart by hand: re-measure the smoke floor in `tests/smoke/test_rest.py` once (`_EXPECTED_MIN_PASSED`, 77 today, and its comment at 321-337 keeping a margin of 8 below the measured count; fix the comment's "7 env-dependent skips" against its list of 8; `_CHILD_SUITE_TIMEOUT_S` (520) only if the measured time needs it) and add a positive control by name for each `test_e2e_*` test of `test_jobs.py` after the route loop (about lines 479-490); first check no pytest worker is alive, then run the child command once (`uv run pytest tests/smoke/ --no-cov -o addopts= -v` with `_ARCHON_E2E_SUBPROCESS=1` and `PYTEST_ADDOPTS=""`); re-run `tests/smoke/test_t3_guards_fail_in_real_pytest_run.py` once after the parity changes #tester-role
    - — · 2.5h
    - needs BE-12, FE-5, T-5 · completes S38 (with BE-14)
    - Tests
        - #manual_test — Real service restart — on an installed service (launchd, systemd or the docker image) restart the server with jobs in the store, list, take a cursor, restart again after the job is evicted, confirm the stale cursor is rejected with the restart text (non-automatable: it needs the real service manager and an installed service; a real-process restart is not automated by decision, Q34 option C; the reload across REST, MCP and the CLI is automated in BE-14) (S38)

### Phase 5 · Close-out *(the documentation, the contract files and the stale-claim sweep; nothing here adds behaviour)*

- [x] **BE-16** — Update the architecture and decision docs from the plan's *Documentation update* list: a new dated Amendment in `Documentation/ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md` (jobs service, the one new kind, the jobs render in `schemas.py`, the vocabulary home, the `jobs status` cutover); `Documentation/Architecture/110_component_catalog_and_layer_breakdown.md` (lines 171 and 204 contradict the code; the `services/` table, container and error rows, the `jobs/model.py` row at 238, the `schemas.py` row, 20 → 21 kinds at 135, 169, 172, "14" → 16 tools at 153); `120_services_and_integration_architecture.md` (76, 142, 146, 152); `140_error_handling_strategy.md` (the new kind and its wire texts, 84 and the MCP codes; also line 79, whose "Job not found | 404 | `routes_jobs.py` `get_job`" row goes stale); `520_api_design_and_contracts.md` (14, 43, 44, 46, 98; mirrored pairs gain `list_jobs` ↔ `GET /jobs` and `get_job` ↔ `GET /jobs/{job_id}`); `530_technical_debt_refactoring_roadmap.md` (API-3 line 28, API-4 line 29: 14 → 16 and the `extra='forbid'` exceptions `RouteResponse`, `JobResponse`, `JobListResponse`); `600_api_reference_or_public_interface.md` (the `GET /jobs` and `GET /jobs/{job_id}` rows with the `422`, 493 count, 620-621 hints, 627 the CLI `jobs` row; the 25/21 tool table was done in BE-8); `200_testing_strategy.md` (155: smoke modules, services/parity/thinness lists); `990_documentation_index_and_contribution_guide.md` (the interface-parity row and the review dates of every edited page); `Documentation/SecurityGuide/03_authorization_and_acl.md` line 121 (the 404 is now enforced by the service and the MCP tools; not in the plan's list, D7) #backend-role
    - Frameworks & Drivers · 4.0h
    - needs BE-8, BE-13, BE-15 · completes S34
    - Tests
        - #unit_test — `tests/test_docs.py`, `tests/test_sanitized_wire_text_docs.py`, `tests/test_mcp_tool_count_docs.py` (existing) — still green; every edited page's `Last reviewed` and `Next review` moved as `990` requires
- [x] **BE-17** — Update the user, operator, developer and repo docs from the plan's list: `Documentation/UserManual/100_jobs_and_async_operations.md` (8-character ids at 94-106 and 180 cannot work; line 75 "three subcommands" → two; 87 the ID column and footer; the `jobs status <id>` section at 101 removed; `jobs list` and `jobs show` options; REST table 128-129 with the `422` and the new kinds; a new MCP section for `list_jobs` and `get_job`; it must keep naming `items`, `next_cursor`, `total`, `tests/test_docs.py:8-36`), `50_ingestion_and_collections.md` (153, 159, 213), `90_export_import.md` (10, 78, 160), `140_running_with_docker.md` (326), `160_troubleshooting.md` (254); `Documentation/OperatorGuide/40_backup_restore_disaster_recovery.md` (179); `Documentation/DeveloperGuide/05_mcp_integration.md` (16 "14" → 16 and the `extra='forbid'` exceptions, the per-tool notes), `06_error_handling.md` (the MCP code table, 109 and 132 "14" → 16, and line 34, whose REST `422` row says "FastAPI body validation" and is not in the plan's list, D7), `07_versioning_and_breaking_changes.md` (15), `01_overview.md` (26); `README.md` (the rest of the tool list and prose); `AGENTS.md` (lines 65 and 82) and the root `CLAUDE.md` (the `services/` list: `JobsService`, its command and outcome, `build_jobs_service`); `tests/CLAUDE.md` (lines 38, 68, 69, 71); `Documentation/docker-test-runner.md` (352, the row for the renamed docker test); `Documentation/Backlog/interface-parity/roadmap.md` (tick roadmap S5 at line 61 and add the Tasks link) #backend-role
    - Frameworks & Drivers · 5.0h
    - needs BE-8, BE-13, BE-15, FE-5 · completes S33, S34
    - Tests
        - #unit_test — `tests/test_docs.py` (lines 8-36 and 138), `tests/test_readme_contract.py`, `tests/test_mcp_tool_count_docs.py`, `tests/test_sanitized_wire_text_docs.py` (existing) — still green after the rewrites
- [x] **BE-18** — Move the draft `.tsp` files of this slice (the eight core files `05_jobs_get_and_list-c1..c4`, `c6`, `c7`, `c8`, `c9` beside the plan and the HTTP pair `api-contracts/05_jobs_get_and_list-c5-rest-jobs.tsp` and `.openapi.yaml`) to `tsp_contract/` as the S2–S4 slices did (S1's `01_search-c*` files were never moved); compile the core files with `tsp compile <file> --no-emit` and the REST file with the `@typespec/openapi3` emitter from `api-contracts/` (the only place `node_modules` exists); check the emitted component names against the snapshots, rewrite the `c5` regenerate comment as `tsp_contract/03_explain-c5-rest-explain.tsp` does, and re-point the links in the plan, the brief and this file #backend-role
    - Frameworks & Drivers · 1.5h
    - needs BE-13 · completes C5
    - Tests
- [x] **T-7** — Review the change inventory and sweep the live docs by hand #tester-role
    - — · 2.5h
    - needs BE-16, BE-17, BE-18 · completes S33, S34
    - Tests
        - #manual_test — `BREAKING.md`, its three index rows and the docs against the stale-claim greps — case-insensitive greps over the live docs named in S34 (exempt: the existing BREAKING entries at lines 1403–1405 and 1494–1506, NR-20, `CHANGELOG.md` lines 163 and 252, `Documentation/Completed/*`, `Documentation/Backlog/**`) for `jobs status`, "23 tools", "23 total", "19 tools always register", "REST-only" beside `/jobs`, "8-character", a "14" beside "schema-validated" or "search, ingest, collection, and document", and "20 `ServiceErrorKind`"; plus the patterns those greps miss, read by hand: `status <job_id>` split across table cells (`600:627`, `110:204`), "first 8 chars" and the id `3f2a9c1e` (`100_jobs_and_async_operations.md` 87, 94-96, 106, 180), "no MCP equivalent" and "no MCP mirror" (`520:14`, `530:28`), "20 kinds in all" (`110:135`), and `530:29` (non-automatable: the history files legitimately contain the old text, so a scripted check needs an exclusion list; the heading-to-index count and the tool-count sentences are guarded by existing tests); record the result in the Close-out note (S33, S34)
- [x] **T-8** — Project close-out & acceptance fact-check #tester-role
    - — · 4.0h
    - needs BE-13, BE-14, BE-18, T-2, T-6, T-7 · completes (acceptance gate)
    - Tests
    - Duties
        - Update all documentation per [05_jobs_get_and_list-team-plan.md](./05_jobs_get_and_list-team-plan.md)'s "Documentation update" section — project docs, user manuals, architecture docs, `CLAUDE.md`, `AGENTS.md`, etc.; update `learnings.md` as the root `CLAUDE.md` requires (compact first: the file is at its 30-line cap).
        - Fix all build / compiler / ruff warnings, if any.
        - Run the full test suite (`uv run pytest`, `uvx ruff@0.17.3 check .`, the 85% coverage gate); fix every failing test, including any unrelated to this feature.
        - Validate every Acceptance criterion of the plan one-by-one with a fact check — no assumptions; confirm each is genuinely done.

**Critical path:** K1 → BE-1 → BE-3 → BE-4 → BE-6 → BE-11 → BE-12 → FE-5 → BE-13 → BE-17 → T-7 → T-8. The CLI track (FE-1 → FE-3 → FE-4) and the tester's smoke tasks run alongside their backend dependencies; BE-10 can land any time before BE-12.

---

## Decisions taken

- **D1 — Slicing order.** The vertical-slicer plan-level check puts the agent-polling behaviour first (the brief's headline); both tools land together because of the count pins and registry claims (How to read, limit (b)). REST follows (Phase 2), then the CLI split into two outcomes (`jobs show`, then `jobs list`).
- **D2 — Render names.** The plan names no render function; this file uses `render_job_outcome` and `render_jobs_list_outcome`, following `render_route_outcome` and `render_explain_outcome` in `server/schemas.py`.
- **D3 — Wire-text guard.** `JOB_NOT_FOUND_DETAIL` joins `_DUPLICATED_STRING_CONSTANTS` of `test_adapters_keep_no_copy_of_the_wire_text_the_service_owns`, but `routes_jobs.py` is not added to `_ADAPTER_SOURCES`: `delete_job` and `resume_job` carry the literal (`routes_jobs.py` 1140, 1142, 1169) and are roadmap S6. Alternative: have `delete_job` import the shared constant (a change to S6's handler). Chosen: leave it.
- **D4 — Where the guard test lives.** `_archon_job_kinds` is private to `tests/test_job_store.py` (line 1050), so the vocabulary guard tests (BE-1) live in that file beside it.
- **D5 — Hint wording.** The `Check status:` prefix stays; only `jobs status` → `jobs show` changes, because the backup and export tests quote the whole string.
- **D6 — `_server_connect_fail_msg`.** `tests/test_cli_260_connection_refused_ux.py` requires `jobs_cmd` to expose it; once `jobs_cmd` uses `_send_or_exit` it no longer does, so that test drops `jobs_cmd` from its tuple (FE-5), as `route.py`, `explain.py` and `search.py` are not in it.
- **D7 — Docs beyond the plan's list.** `SecurityGuide/03_authorization_and_acl.md:121`, `Architecture/140_error_handling_strategy.md:79` and `DeveloperGuide/06_error_handling.md:34` go stale and are added to BE-16 and BE-17; the index prose counts (`03_breaking_changes_index.md` lines 17 and 32) are added to BE-15.
- **D8 — Manual results.** The manual results of T-2, T-5, T-6 and T-7 are recorded in the Close-out note below, a section this file adds (`04_route-tasks.md` cites one it does not have; `02_search_with_context-tasks.md` has one).

## Plan corrections

- **PC1** — Plan line 562 says the smoke server cannot reach sync or the two newest kinds without configuration. Checked in the smoke tests: `sync` (`POST /sync`) and `metadata_reindex` (`POST /collections/smoke/reindex-metadata`) are reachable on the shared smoke server (`tests/smoke/test_cli.py` lines 823 and 901); only `community_rebuild` needs `smoke_server_graph_enabled`.
- **PC2** — The plan's wire-text guard is not mentioned: `tests/services/test_service_error.py:259-309` (D3).
- **PC3** — The plan omits the `DeleteJob` import (`routes_jobs.py:58`) that `_KIND_TYPE_MAP` alone used; leaving it is ruff F401 (BE-12).
- **PC4** — The plan's CLI test list omits `tests/test_cli_260_connection_refused_ux.py` (D6), the `MagicMock`-based non-200 tests and the `_data_rows` helper of `tests/test_jobs_cmd.py` (FE-5).
- **PC5** — The plan's thinness item is more than a one-line addition: every synthetic MCP source in `tests/test_adapter_thinness.py` needs both new tool definitions (BE-9).
- **PC6** — The plan's `jobs status` smoke rewrite needs care: `jobs show` text prints `status  DONE` with no colon, `jobs status` printed `status:     DONE` (T-4).
- **PC7** — The table width the plan states (about 122) repeats an old mismatch (rule 94, header 97); FE-5 computes both from one constant.
- **PC8** — The plan's stale-claim greps miss several real stale lines (T-7 lists the patterns).

## Open questions

Numbering continues the plan's (Q1–Q33). Reconcile with the plan before the affected task goes in progress.

- **Q34** — *Resolved (owner, option C).* S38 stays at integration level: BE-14 gains the store-reload test on all three interfaces (second `make_real_app` on the same `tmp_path`), the dedicated-server e2e test and the `_link_model_cache` guard are dropped, and T-6 keeps the smoke-floor re-measure and the manual service restart. Estimates moved by me, not by `/estimate`: BE-14 3.0 h → 4.0 h, T-6 5.0 h → 2.5 h (net −1.5 h of 124.5 h); re-run `/estimate` before relying on the 20 story points.
- **Q35** — `export_collection` has never run on a real smoke server; the plan assumes up to one 5 s scheduler tick in QUEUED. T-1 measures it first; if a smoke export is unreliable, the fixture uses reindex, metadata_reindex and sync only, and the export stays in T-2's manual agent flow.
- **Q36** — D3: leave `routes_jobs.py` out of the wire-text scan, or make `delete_job` import `JOB_NOT_FOUND_DETAIL`. Affects BE-2 and, if the second, S6.
- **Q37** — The "Close-out note" section (D8) is empty until T-2 and T-5 to T-7 fill it; confirm that is where manual results go.

---

## Close-out note

_Filled during the work, checked by T-8: the result of each manual check (T-2, T-5, T-6, T-7), the measured smoke floor and child-suite time (T-6), and the measured export timing on a real server (T-1)._

### T-1

`export_collection` through MCP took 4.11 s, 4.11 s and 3.63 s from call return to the first DONE `get_job` poll in three real-server runs, each seeing QUEUED and then DONE (the plan's Q35 assumption of up to one 5 s scheduler tick holds).

### T-2

**How this was done.** Both manual checks were performed by an LLM subagent driving a real `archon-search serve` subprocess (isolated temp data dir, the smoke fixtures' `_start_server` and `_seed_corpus`, a random bearer key, loopback port, torn down afterwards) through a real `fastmcp.Client` over `StreamableHttpTransport` against `/mcp/`. This was not a human in an agent session and not an LLM agent deciding its own tool calls from the descriptions: the subagent scripted the calls in the order the descriptions suggest. So it proves the real wire behaviour, the tool descriptions and argument schemas as an MCP client receives them, and the response sizes. It does not prove that an independent LLM agent would pick the right tool or arguments from the descriptions, nor how a real agent's context window copes (S1, S37, S39 judgement below is the subagent's reading of the text, not an observed agent run).

**Agent flow (S1, S37).** Tool list: `export_collection`, `get_job`, `list_jobs` carry descriptions; `export_collection` says it returns a QUEUED job dict and to poll `get_job`; `get_job` says to call until `status` is terminal (DONE, FAILED, FAILED_EXPIRED, CANCELLED), then read `result` or `error`, and that `job_type` is not the job's own `kind`; `list_jobs` documents the filters, the default of 50, `items`/`next_cursor`/`total`. Observed run (a single unrepeated run; the script was not kept): `export_collection(smoke)` returned `status=QUEUED` with the full `job_id`; polling `get_job` every 0.5 s saw QUEUED (+0.00 s) then DONE (+0.51 s) with `progress={'processed': 3, 'total': 3, 'phase': 'packaging'}` and `result={'archive_path': ...}`, `error=null`. `get_job("nope")` answered `{error: "Job not found", code: "not_found"}`. `list_jobs(kind=["export"], status=["DONE"], limit=1)` returned the export with `next_cursor=null`, `total=1` (a one-job filter, so no cursor was issued inside a filter here; paging inside a narrow filter is automated in T-1). Paging an unfiltered list with `limit=1` over the two jobs on that server (the seed ingest and the export): page 1 had `next_cursor` = its job id and `total=2`; passing it as `cursor` returned the second job with `next_cursor=null` (one cursor hop). A bad status (`bogus`) answered `validation_error` naming the allowed values; a bad cursor answered `validation_error` with `restart the listing without a cursor`. Result: PASS for the wire flow (start, poll to terminal, read `result`, filtered list, cursor page, both rejections). Judgement on discoverability: not established. The subagent wrote the script with the plan and repo in context, in the order the descriptions suggest, so it shows the flow works when driven in that order and that the descriptions contain every step (the start tool's id is the id `get_job` takes, terminal statuses and where the outcome is read are named, errors say what to do next); whether an independent agent would find it is untested. Findings (minor, nothing changed; for the owner of S37 or a follow-up, T-8 to decide): (1) the status order in the `list_jobs` description (… FAILED_EXPIRED, CANCELLING, CANCELLED) differs from the order in the validation error and in `JobStatus` (… FAILED_EXPIRED, CANCELLED, CANCELLING); (2) the schema of `limit` has no minimum or maximum, so the 1 to 200 range is only in the description and the service error; (3) the export finished at the first poll after QUEUED (0.51 s) here against 3.6 to 4.1 s in T-1; unexplained, [INFERENCE] the phase of the 5 s scheduler tick at the time of the call.

**Large result (S39).** The jobs file of a fresh isolated server was written with 200 DONE `export` jobs in the `default` namespace (ids `job-000` to `job-199`, `created_at` one second apart, newest first), each with a 4,008-character string `result` (a synthetic large result, not a realistic one: real export results are a small `archive_path` object; a realistic large one is an ingest result with per-file results and warnings, which was not tested), then the server started on it. Through `fastmcp.Client` (single unrepeated runs, script not kept): `list_jobs()` with defaults returned 50 items, `total=200`, `next_cursor=job-049`, 221,191 characters (bytes, all ASCII) of structured content; `list_jobs(limit=200)` returned 200 items, `total=200`, `next_cursor=null`, 884,736 characters; `list_jobs(kind=["export"])` with the default limit matched the first (221,191). Default page size is 50 as documented, the default response is about a quarter of the limit-200 one, and `total=200` with a non-null `next_cursor` lets the agent compute that 150 jobs were not read (`total` minus the items it got). Observation: FastMCP also puts the same JSON into the text content block (219,387 and 877,532 characters), so a client that surfaces both blocks to a model sees roughly double these sizes; [INFERENCE] this is framework behaviour common to every tool of this server (not checked on other tools), not specific to jobs. Result: PASS for the numbers (page size 50, `total` and `next_cursor` present and correct, default 4x smaller than limit 200); NOT CONFIRMED for the claim that the default keeps the context small when results are large: 50 jobs with 4 KB results is about 220 KB (about 440 KB if both content blocks are read), so the `list_jobs` description's sentence that 50 "keeps large `result` values out of the context window" is only true relative to 200, not in absolute terms. Finding for the owner of S39 (T-8 to decide): reword that sentence, or lower the default, or state that an agent with large results should pass a smaller `limit`; no code was changed in this task.

### T-7

**How this was done.** An LLM agent ran the case-insensitive greps of the task over the live docs named in S34 (`README.md`, `AGENTS.md`, `CLAUDE.md`, `tests/CLAUDE.md`, `Documentation/Architecture`, `UserManual`, `OperatorGuide`, `DeveloperGuide`, the index `03_breaking_changes_index.md`, `docker-test-runner.md`) and read every hit and the by-hand lines. This was not a human review.

**Result: the greps found no stale claim; the by-hand read and a second, independent reviewer pass found five more, all fixed (they were in `Documentation/` only).** Fixed: (1) `600_api_reference_or_public_interface.md:561`, the MCP `export_collection` row said the client polls `GET /jobs/{job_id}`; it now says `get_job` (or REST `GET /jobs/{job_id}`); (2) `530_technical_debt_refactoring_roadmap.md` DOC-1 (lines 150 and 218) cited a `CLAUDE.md` "MCP tools" section that no longer exists and "the 13 tool names"; it now points at the `AGENTS.md` tool list and says the counts and the README names are pinned by `test_mcp_tool_count_docs.py` and `test_readme_contract.py`, the `AGENTS.md` and API-reference names are not; (3) `UserManual/00_index.md:40` said only resume is REST-only; cancel is too (`100_jobs_and_async_operations.md:168`); (4) `990_documentation_index_and_contribution_guide.md:59` listed job management as CLI and REST without MCP; (5) `110_component_catalog_and_layer_breakdown.md:156` named only `explain` and `route` as validated through `schemas.py`; it now names `get_job` and `list_jobs` too. The edited pages already carried `Last reviewed` 2026-11-23. Greps, all hits read: `jobs status`: every hit is a deliberate statement that the command is removed (110:206, 120:152 and 154, 200:155, 600:630, `tests/CLAUDE.md:38`, index NR-108) or the exempt NR-20 row. "23 tools", "23 total", "19 tools always register", "20 `ServiceErrorKind`", "20 kinds in all", "first 8 chars" and "no MCP mirror": no hit. "8-character": only the NR-108 row, which describes the old id. `3f2a9c1e` appears only as the full 36-character example id in `100_jobs_and_async_operations.md` (102-105, 192-193, 201-202). "REST-only" beside `/jobs`: `520:46` lists only `POST /jobs/{job_id}/resume` and `DELETE /jobs/{job_id}`, which is true and agrees with `100_jobs_and_async_operations.md:168` and `05_mcp_integration.md:47` (cancel and resume stay REST-only; list and get are mirrored). "no MCP equivalent" (`520:14`) is followed by a sentence that excludes `list_jobs` and `get_job`. A "14" beside "schema-validated" or "search, ingest, collection, and document": no hit; `530:29` keeps "13 ... when this was resolved; there are 16 now" as history. The `extra='forbid'` statements next to the 16 (`01_overview.md:26`, `05_mcp_integration.md:16`, `06_error_handling.md:133`, `07_versioning_and_breaking_changes.md:15`, `530:29`) all say "all but" the route and jobs responses, which matches `server/schemas.py`. `status <job_id>` across cells (`600:627`, `110:204`): those are the `maintenance status` and `sync` rows, not jobs. `530:28` says `GET /jobs` and `GET /jobs/{job_id}` now have an MCP mirror. README 214 and 600:543 say 21 and 25; 110:135 says 21 kinds. BREAKING.md has three new `[next release]` entries (lines 11, 27, 44) and the index has rows NR-107 to NR-109 (lines 142-144). Kept as history: the older `route` entry (`BREAKING.md:61`, "the tool count is 23 (19 without a key store)") and index row NR-106 ("expect 23 / 19 tools"), and the 110:156 count of 12 `mcp_schemas.py` schemas (correct). Not checked: the exempt files, and a rendered view of the pages.
