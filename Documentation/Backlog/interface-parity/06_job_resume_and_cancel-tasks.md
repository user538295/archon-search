---
feature: Job resume and cancel on one shared service across REST, MCP and CLI
plan: 06_job_resume_and_cancel-team-plan.md
status: done          # draft → in-progress → done
---

# 06-JOBCTL · Job resume and cancel on one shared service across REST, MCP and CLI — Task Breakdown

**Story Points:** 20 — estimated 2026-12-15 with /estimate (calculated from 132.0 h)

**How to read this file**

- This is the **order view** for `06_job_resume_and_cancel-team-plan.md` — every task is a single-role checkbox in execution order, opening with a dependency graph.
- **Phases are vertical slices**, one per outcome: Phase 1 an MCP agent restarts a failed job and stops an unwanted one (the walking skeleton: it carries the job-kind rules, the five new error kinds, the service, the export-writer fix and both tools), Phase 2 an API client does the same over REST from the same service, Phase 3 an operator restarts a failed job with `jobs resume`, Phase 4 an operator stops a job with `jobs cancel` and the three interfaces are proven to agree, Phase 5 the Close-out phase. No separate "integrate" phase. Sliced with the `vertical-slicer` skill (behaviour-first order, four-part verticality test and smell check applied). Honest limits: (a) the plan's *Data* section is skipped (no schema, no migration), so the skeleton carries no data foundation, only the rules, the kinds and the service; (b) Phase 1 is large because both MCP tools must register together (the registry claim and the six tool-count pins read both, so one tool alone would mean editing the same pins and pages twice), the same trade-off as the S5 slice; (c) the service holds both operations, so BE-3 (resume) and BE-4 (cancel) are split by operation, not by layer.
- Each task carries the **role tag at the end of its title line**, then sub-bullets: **layer · estimate** (decimal hours), **needs · completes**, and a **Tests** block. **needs** = predecessor tasks; **completes** = the scenario `S#` or contract `C#` (from the plan) it makes true or realises. A scenario that spans slices is listed by every task that makes part of it true (S1, S4, S7, S14–S19 span three interfaces).
- **Tests** are tagged by level. **Unit and integration tests belong to the implementing dev** (test-first); **e2e and manual tests are the tester's tasks**. Kickoff and close-out write no tests. A test that already exists and must stay green is marked `(existing)`; `(existing, rewritten)` marks a test whose assertion, name, import or patch target changes with the task. A `#manual_test` carries a companion `#e2e_test` in its task unless it is annotated `(non-automatable: <reason>)`; the reasons come from the tester grounding (a running job cannot be held in the smoke lane, a real restart is not automated, doc review is judgement).
- IDs (`BE-#`/`FE-#`/`T-#`/`K#`) are this file's traceability thread; `S#`/`C#`/`Q#` are defined in the plan. New open questions continue the plan's numbering (Q32 onward) and are listed at the end.
- The **Frontend** role is the CLI (Presentation); there is no browser UI. Every server-side layer is **Backend**.
- **Plain terms:** *service* = `JobsService`; *the five kinds* = the five new `ServiceErrorKind` members of C2 (not resumable, not `FAILED`, source missing, not cancellable, store write failed); *the rules* = the resumable class set and the not-cancellable rules of C3 in `jobs/model.py`; *characterization test* = a test written against the old REST handler before it is replaced; *cutover* = the change that turns the new behaviour on and deletes the old; *the smoke lane* = `tests/smoke/`, a real `archon-search serve` process with a fixed 5 s scheduler tick.
- **Test-run rule (root `CLAUDE.md` / `tests/CLAUDE.md`):** before any pytest run, check that no pytest worker is alive with `ps -Ao args= | grep -E '[/]bin/pytest|[u]v run pytest'`; one pytest run at a time; `-n 8` is the default, never `-n auto`; iterate with `--no-cov`; the FE and BE tracks may run in parallel as work, not as concurrent test runs. The smoke lane is `uv run pytest tests/smoke/ --no-cov`, local only.
- **Ordering rules from the code (not the plan's prose):** (1) adding the five kinds without a row in all five `assert_never` tables, the closed-set pins and the moved wire-text constants with their importers breaks import time for every server module, so they are one change (BE-2); (2) the rules (BE-1) and the kinds (BE-2) land before the service (BE-3, BE-4); (3) a live MCP tool without a registry claim is `UNCLAIMED_SURFACE` and a claim without a tool is `CLAIMED_SURFACE_MISSING`, so the MCP claims land with the tools (BE-6) and the CLI claims land with each command (FE-2, FE-4); (4) the tools, the count pins, the widened `@app.tool(` scan and the three docs that tests read land together (BE-6 + BE-7); (5) removing the private status sets and the two `_..._DETAIL` constants from `routes_jobs.py` breaks their importers, so the REST cutover (BE-9) migrates them in the same change and regenerates both OpenAPI snapshots; (6) the export writer truncates (BE-5) before any test or doc claims a resumed export is correct.
- **Atomic groups (land together):** BE-2 (kinds, five tables, pins, moved constants and their importers); BE-6 + BE-7 (the tools, the MCP claims and every count pin and guarded doc; develop test-first as several local commits, merge as one change); BE-9 (the REST cutover with both snapshots, the importer migrations and the rewritten old tests). Edit-collision note (merge-conflict risk only, no `needs` edge): `tests/parity/registry.py` (BE-6, FE-2, FE-4); `tests/test_adapter_thinness.py` (BE-10 only); `tests/services/test_service_error.py` (BE-2 only); `tests/services/test_jobs_service.py` (BE-3, BE-4); `cli/jobs_cmd.py` and `tests/cli/test_main.py` (FE-1, FE-2, FE-4); `tests/integration/test_cli_jobs_real_app.py` (FE-3, FE-5); `tests/smoke/test_job_resume_cancel.py` (T-1 to T-5); `BREAKING.md` and its index (BE-15 only).
- **Rule:** edit your own tasks freely.

---

## References

- **Plan:** [06_job_resume_and_cancel-team-plan.md](./06_job_resume_and_cancel-team-plan.md) — the full team plan (contracts, scenarios, architecture, allocation). **Always read the plan before you start planning the next task** — it holds the context this file only cites (`S#`/`C#`/`Q#`).
- **Brief:** [06_job_resume_and_cancel-brief.md](./06_job_resume_and_cancel-brief.md) — the source feature brief behind the plan.
- **Precedent:** [05_jobs_get_and_list-tasks.md](./05_jobs_get_and_list-tasks.md) — the S5 task breakdown whose decomposition, atomic groups and close-out split this file reuses.

---

## Task Breakdown

Single-role tasks in execution order, grouped into **vertical slices**.

### Dependency graph

```mermaid
flowchart LR
  K1([K1 · align])
  subgraph P1["Phase 1 · MCP agent resumes and cancels"]
    BE1["BE-1 kind rules + guard"]
    BE2["BE-2 five kinds + tables + constants"]
    BE3["BE-3 commands + resume"]
    BE4["BE-4 cancel"]
    BE5["BE-5 export temp file empty"]
    BE6["BE-6 MCP tools + claims"]
    BE7["BE-7 count pins + guarded docs"]
    T1["T-1 smoke module + MCP legs"]
    T2["T-2 agent flow + e2e"]
  end
  subgraph P2["Phase 2 · REST from the same service"]
    BE8["BE-8 characterization"]
    BE9["BE-9 REST cutover + snapshots"]
    BE10["BE-10 thinness + layer"]
    BE11["BE-11 real app REST+MCP"]
    BE12["BE-12 real app service behaviour"]
    T3["T-3 smoke REST legs"]
  end
  subgraph P3["Phase 3 · jobs resume"]
    FE1["FE-1 helper + jobs resume"]
    FE2["FE-2 resume claim + main pin"]
    FE3["FE-3 resume via bridge"]
    T4["T-4 smoke CLI resume"]
  end
  subgraph P4["Phase 4 · jobs cancel; the three agree"]
    FE4["FE-4 jobs cancel + claim"]
    FE5["FE-5 cancel via bridge"]
    BE13["BE-13 field parity"]
    BE14["BE-14 four-interface CLI legs"]
    T5["T-5 smoke cancel + terminal"]
    T6["T-6 manual real cancel/restart"]
  end
  subgraph P5["Phase 5 · Close-out"]
    BE15["BE-15 BREAKING + index"]
    BE16["BE-16 docs A: architecture + ADR"]
    BE17["BE-17 docs B: guides, manual, repo"]
    BE18["BE-18 tsp move"]
    T7["T-7 smoke floor"]
    T8["T-8 manual doc review"]
  end
  T9([T-9 · close-out & acceptance])

  K1 --> BE1 & BE2 & BE5 & BE8 & FE1
  BE1 --> BE3
  BE2 --> BE3
  BE3 --> BE4
  BE3 --> BE6
  BE4 --> BE6
  BE6 --> BE7
  BE5 --> T1
  BE6 --> T1
  BE7 --> T1
  T1 --> T2
  BE2 --> BE9
  BE4 --> BE9
  BE5 --> BE9
  BE8 --> BE9
  BE6 --> BE10
  BE9 --> BE10
  BE6 --> BE11
  BE9 --> BE11
  BE5 --> BE12
  BE9 --> BE12
  BE9 --> T3
  T1 --> T3
  FE1 --> FE2
  BE6 --> FE2
  FE1 --> FE3
  BE9 --> FE3
  FE2 --> T4
  T3 --> T4
  FE1 --> FE4
  FE2 --> FE4
  FE3 --> FE5
  FE4 --> FE5
  BE9 --> FE5
  FE4 --> BE13
  BE6 --> BE13
  BE9 --> BE13
  FE4 --> BE14
  BE11 --> BE14
  BE12 --> BE14
  FE4 --> T5
  T4 --> T5
  T2 --> T5
  FE4 --> T6
  BE12 --> T6
  BE14 --> T6
  BE7 --> BE15
  BE9 --> BE15
  FE4 --> BE15
  BE15 --> BE16
  BE13 --> BE16
  BE10 --> BE16
  BE16 --> BE17
  FE4 --> BE17
  BE9 --> BE18
  T5 --> T7
  BE15 --> T8
  BE16 --> T8
  BE17 --> T8
  BE18 --> T8
  BE17 --> T9
  BE18 --> T9
  FE5 --> T9
  T6 --> T9
  T7 --> T9
  T8 --> T9
```

### Phase 0 · Kickoff *(prerequisite; the one cross-cutting step)*

- [x] **K1** — Agree the Contracts C1–C9 and the Scenarios with the team, and read the implementer-decides questions Q32–Q41 below (no owner decision needed; each carries its default) #team
    - — · 1.0h
    - completes C1, C2, C3, C4, C5, C6, C7, C8, C9
    - Tests

### Phase 1 · An MCP agent resumes a failed job and cancels a waiting or running one *(the walking skeleton: the thinnest end-to-end path through the entities, the service and the MCP adapter; it carries the rules, the five kinds and the export-writer fix)*

- [x] **BE-1** — Put the resumable class set and the not-cancellable rules into [jobs/model.py](../../../archon_search/jobs/model.py) beside `KIND_FILTER_CLASSES`, with a guard test over every job class; module-level constants only, no import-time assert (see Q32 for where the refusal texts live) #backend-role
    - Entity · 2.5h
    - needs K1 · completes C3, S42
    - Tests
        - #unit_test — `test_every_job_class_is_classified_for_resume_and_cancel` — each class from `_archon_job_kinds()` in `tests/test_job_store.py` is in the resumable set or the test's explicit not-resumable list, and under a not-cancellable rule or the explicit cancellable list; a new unclassified class fails (a failing test, never an import error)
        - #unit_test — `test_not_cancellable_rule_statuses` — sync, description, community rebuild and metadata reindex refuse every non-terminal status; migration refuses only `RUNNING` and `CANCELLING`, a `QUEUED` migration stays cancellable
        - #unit_test — `test_rule_sets_are_subsets_of_the_kind_table` — both sets contain only classes of `JOB_CLASS_KINDS`
- [x] **BE-2** — Add the five `ServiceErrorKind` members (21 → 26) with codes, statuses and texts of C2; move the sync, description and internal-error wire texts into `services/service_error.py` (`SYNC_JOB_NOT_CANCELLABLE_DETAIL`, `DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL`, `REST_INTERNAL_ERROR_DETAIL`; the alias `JOB_STORE_WRITE_FAILED_DETAIL` goes); add one row per kind to the five `assert_never` tables (`routes_jobs.py` real rows; `routes_search.py`, `routes_search_with_context.py`, `routes_explain.py`, `routes_route.py` unreachable rows); migrate every importer; update the closed-set pins — **atomic**, because a member without all five rows, or a removed constant with a live importer, fails at import time for every server module #backend-role
    - Use Case · 8.0h
    - needs K1 · completes C2, S41
    - Tests
        - #unit_test — `test_kind_set_is_the_closed_plan_set` (existing, rewritten) — the closed set is 26 members
        - #unit_test — `test_fixed_detail_kinds_refuse_a_caller_text_and_supplied_detail_kinds_require_one` (existing, rewritten) — the not-resumable, source-missing and store-write-failed kinds are fixed text; the not-`FAILED` and not-cancellable kinds require a caller text
        - #unit_test — `test_every_kind_has_a_code_and_a_telemetry_decision` (existing, rewritten) — the five codes (`job_not_resumable`, `job_not_failed`, `source_not_found`, `job_not_cancellable`, `internal_error`) and no telemetry row for the five
        - #unit_test — `test_the_jobs_wire_constants_have_their_published_values` (existing, rewritten) — the moved constants keep their published text, and `_DUPLICATED_STRING_CONSTANTS` guards the new texts in the adapters
        - #integration_test — the five `_ERROR_TABLE` pins in `tests/server/test_routes_search_service_adapter.py`, `test_routes_search_with_context.py`, `test_routes_explain_service_adapter.py`, `test_routes_route_service_adapter.py` and `test_routes_jobs_service_adapter.py` (existing, rewritten) — `set(row[0]) == set(ServiceErrorKind)` holds with the five new rows (jobs file: real statuses 409/422/500 and `{"detail": text}` bodies; the other four: unreachable 500 rows)
        - #integration_test — `test_every_server_module_closed_with_assert_never_is_one_of_five` (existing) — still five modules, still green
- [x] **BE-3** — Add `JobsResumeCommand` with its normaliser to [jobs_command.py](../../../archon_search/services/jobs_command.py) and the synchronous `JobsService.resume` to [jobs_service.py](../../../archon_search/services/jobs_service.py): the C1 rule order (not found, kind, status naming the current one, import archive missing, one compare-and-set `FAILED` → `QUEUED` touching no other field), the single log line for a store write failure, the module docstring no longer saying it logs nothing; `JobsCancelCommand` and its normaliser are added in BE-4 #backend-role
    - Use Case · 5.0h
    - needs BE-1, BE-2 · completes C1, C4, S2, S3, S5, S6, S8, S9, S10, S12, S13, S48
    - Tests
        - #unit_test — `test_resume_failed_export_with_and_without_progress_and_no_tmp_file_is_queued` — an export is never refused for a file (S2); a failed migration is queued without a file check (S3)
        - #unit_test — `test_resume_kind_check_runs_before_status_check` — a `RUNNING` ingest answers not-resumable, and every non-resumable kind answers the fixed text (S5)
        - #unit_test — `test_resume_every_non_failed_status_names_the_status_and_leaves_the_job_unchanged` — export, import and migration in each of the seven other statuses (S6)
        - #unit_test — `test_resume_reports_the_first_failing_rule` — foreign namespace, non-resumable kind, not `FAILED` and source missing at once: not found wins, then kind, status, source (S8)
        - #unit_test — `test_second_resume_sees_queued_after_a_compare_and_set_miss` — a store whose compare-and-set misses once: one caller gets the `QUEUED` job, the other the not-`FAILED` conflict naming `QUEUED` (S9)
        - #unit_test — `test_resume_write_failure_keeps_status_logs_once_and_raises_the_fixed_text` — `OSError` and `TypeError` from `JOB_WRITE_FAILURES`; status unchanged, fixed `internal error`, cause on `__cause__`, one log line with traceback and nothing else logged, no telemetry (S10, S48)
        - #unit_test — `test_resume_keeps_error_progress_result_and_flags` — only status and `updated_at` change (S12)
        - #unit_test — `test_resume_of_an_evicted_job_is_not_found` — the job vanishes between read and write (S13)
        - #integration_test — `test_resume_on_a_real_job_store_reloaded_from_file` — a real `JobStore(path=tmp)`: a `FAILED` export and migration resume to `QUEUED` and survive a reload
- [x] **BE-4** — Add `JobsCancelCommand` and `JobsService.cancel`: not found, terminal returned unchanged for every kind (before the refusal rules), the not-cancellable rules with their matching text, `QUEUED` → `CANCELLED` with `cancel_requested` set and `cancelled_before_start` not set, `PENDING`/`RUNNING` → `CANCELLING`, one re-read after a compare-and-set miss and then the re-read job as it is, the store-write-failure log #backend-role
    - Use Case · 5.0h
    - needs BE-3 · completes S13, S14, S15, S17, S18, S20, S21, S22, S23, S25, S54
    - Tests
        - #unit_test — `test_cancel_pending_and_running_become_cancelling_and_only_pending_sets_cancelled_before_start` (S14)
        - #unit_test — `test_cancel_queued_export_import_migration_ends_cancelled_without_cancelled_before_start` — `cancel_requested` set (S15, S23)
        - #unit_test — `test_cancel_terminal_job_of_any_kind_is_returned_unchanged_and_writes_nothing` — sync, description, migration, community rebuild and metadata reindex included, checked before the refusal rules (S17)
        - #unit_test — `test_cancel_unfinished_sync_and_description_answer_their_conflict_text` (S18)
        - #unit_test — `test_cancel_running_and_cancelling_migration_is_refused_but_queued_is_cancelled` (S25)
        - #unit_test — `test_cancel_unfinished_community_rebuild_and_metadata_reindex_refused_each_with_its_own_text_in_each_status` — terminal-first order kept (S54)
        - #unit_test — `test_cancel_promoted_between_read_and_write_is_handled_as_running_after_one_reread` — a promoted migration answers the S25 conflict instead; a second miss returns the re-read job (S20)
        - #unit_test — `test_cancel_of_a_job_that_ended_between_read_and_write_returns_it_as_it_is` (S21)
        - #unit_test — `test_cancel_write_failure_keeps_status_logs_once_and_raises_the_fixed_text` — `OSError` and `TypeError` over `PENDING`, `RUNNING`, `QUEUED` (S22)
        - #unit_test — `test_cancel_of_an_evicted_job_is_not_found` (S13)
        - #unit_test — `test_command_normalisers_are_identity_and_the_commands_are_frozen` — resume and cancel commands; an empty id is a service not-found
        - #integration_test — `test_cancel_on_a_real_job_store_reloaded_from_file` — a `QUEUED` export, import and migration survive a reload and cancel; a `PENDING`+`CANCELLING` ingest job with `cancelled_before_start` loads `CANCELLED`
- [x] **BE-5** — Make `ExportArchiveWriter` open its temp file truncating in [export_archive.py](../../../archon_search/jobs/export_archive.py) so a fresh or resumed export run starts from an empty file, and update the class and `_export_task` docstrings in [routes_export.py](../../../archon_search/server/routes_export.py); `_export_task` flow and `_import_task` are untouched (Q16) #backend-role
    - Framework & Driver · 3.0h
    - needs K1 · completes S51
    - Tests
        - #unit_test — `test_writer_over_a_stale_tmp_file_starts_empty` — junk bytes pre-written, two documents written and finalized: `documents.jsonl` has exactly two lines and `lines_written == 2` (in `tests/test_export_archive.py`)
        - #unit_test — `test_writer_creates_the_tmp_file_owner_only_when_truncating` — the mode stays private; `test_open_private_closes_the_fd_when_restricting_it_fails` (existing) stays green
        - #integration_test — `test_export_task_over_a_stale_tmp_file_exports_each_document_once` — in `tests/test_export_worker.py`: `doc_count` equals the collection's chunk count and the lines of `documents.jsonl`, no temp file left
        - #integration_test — `test_export_task_after_an_ordinary_failure_then_resume_exports_each_document_once` — fail, transition `FAILED` → `QUEUED` → `RUNNING`, rerun: archive complete, progress restarted from zero; `test_export_task_cancellation`, `_store_error` and `_checkpoint_progress` (existing) stay green
- [x] **BE-6** — Register the async MCP tools `resume_job` and `cancel_job` in [mcp.py](../../../archon_search/server/mcp.py) after `get_job`, before the key-store gate, on the shared lazy service (identity first, missing store answers `job store not configured`, `ServiceError` → `{error, code}` with no per-kind branch, render inside `except ValidationError` with a fixed per-tool text); `ToolAnnotations` per Q6 (`cancel_job` destructive and idempotent; see Q33 for the import); descriptions carry the polling guidance and the cancel warnings; neither tool on `SEARCH_TOOL_NAMES` or the disconnect-cancel list; update the comments and the `create_app` docstring; replace the MCP waiver of the S6 registry row with the `resume_job` and `cancel_job` claims and set `service_method` in [registry.py](../../../tests/parity/registry.py) — **atomic with BE-7** #backend-role
    - Interface Adapter · 6.0h
    - needs BE-3, BE-4 · completes C6, C8, S27, S28, S29, S30, S38
    - Tests
        - #unit_test — `test_resume_and_cancel_refuse_without_identity_before_any_service_is_built` — never served as the default namespace (S29)
        - #unit_test — `test_both_tools_answer_job_store_not_configured_and_are_registered_without_a_store` (S28)
        - #unit_test — `test_every_service_error_kind_maps_to_error_and_code_without_a_per_kind_branch` — `not_found`, `job_not_resumable`, `job_not_failed`, `source_not_found`, `job_not_cancellable`, `internal_error` (S30)
        - #unit_test — `test_a_failed_render_answers_the_fixed_schema_validation_text_logged_and_never_echoed` — per tool, code `schema_validation_error` (S30)
        - #unit_test — `test_both_tools_are_async_annotated_described_and_off_the_search_and_disconnect_lists` — annotations read through `registered_tools(None)[name].annotations`; the descriptions hold the required phrases (S27)
        - #integration_test — `test_tools_list_returns_both_tools_with_job_id_and_the_new_counts` — JSON-RPC `tools/list`: 27 with a key store, 23 without (S27)
        - #integration_test — `test_registry_s6_row_names_the_jobs_resume_and_cancel_methods_and_has_no_mcp_waiver` — in `tests/parity/test_parity.py` beside the S5 pin; the CLI waiver stays pending until FE-4 (S38)
        - #integration_test — `test_parity_passes_on_live_surfaces` (existing) — both tools are claimed, REST routes already claimed
- [x] **BE-7** — Change every pinned tool count from 25/21 to 27/23 in the same change as BE-6: `tests/test_readme_contract.py` (literals, and the scan and name regex widened from `@app.tool()` to `@app.tool(` so a multi-line annotated decorator is counted), `tests/integration/test_mcp_slice1_be3.py` (docstrings, both literals, test names, tool-name tuples, arithmetic comment), `tests/server/test_mcp_explain.py`, `tests/server/test_mcp_update_collection.py`, `tests/test_mcp_export.py` and **`tests/integration/test_lcd_be32_mcp_description_tools.py`** (`_TOTAL_WITH_KEY_STORE`, `_TOTAL_WITHOUT_KEY_STORE` and its test name — the sixth pin the plan's Q24 list misses, PC1); update the three pages those tests read — [README.md](../../../README.md), [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md), [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) (digits only, both new names backticked); a re-grep of `tests/` for other 21 or 25 pins is this task's exit check #backend-role
    - Framework & Driver · 4.0h
    - needs BE-6 · completes S45
    - Tests
        - #unit_test — `test_readme_contract` family (existing, rewritten) — totals 27, 23 unconditional and 4 gated; the README names both new tools; the widened scan counts annotated decorators
        - #unit_test — `test_scan_counts_a_multiline_annotated_tool_decorator` — a synthetic source with `@app.tool(` over several lines is counted and its name extracted
        - #integration_test — `test_mcp_tools_list_returns_27_with_a_key_store_and_23_without` — the renamed pins in `test_mcp_slice1_be3.py` and `test_lcd_be32_mcp_description_tools.py` (existing, rewritten)
        - #unit_test — `tests/test_mcp_tool_count_docs.py` (existing, derives its counts from code) — green against the three edited pages
- [x] **T-1** — Create the smoke module `tests/smoke/test_job_resume_cancel.py` with its fixture and the MCP legs; first measure the real timing of a failed import and of a resumed one (Q38, Q40) #tester-role
    - — · 5.0h
    - needs BE-5, BE-6, BE-7 · completes S27
    - Tests
        - #e2e_test — `test_e2e_mcp_resume_of_a_failed_import_answers_queued` — a failed-import factory (export `smoke` through the real server, copy the archive under `<data_dir>/exports/default/`, append one `NOT_JSON` line to `documents.jsonl`, import into a unique name with `on_error` fail, wait for `FAILED` with the archive present); `resume_job` returns `QUEUED` with the same `job_id` (S1 MCP leg)
        - #e2e_test — `test_e2e_mcp_resume_with_the_archive_unlinked_answers_source_not_found` — S4 MCP leg, job still `FAILED`
        - #e2e_test — `test_e2e_mcp_resume_of_a_done_export_names_done` — the conflict text from `started_jobs` export (S6 MCP leg)
        - #e2e_test — `test_e2e_mcp_resume_and_cancel_of_an_unknown_id_answer_not_found` — S7, S19 MCP legs
        - #e2e_test — `test_e2e_mcp_cancel_of_a_done_export_returns_it_unchanged` — S17 MCP leg
        - #e2e_test — `test_e2e_mcp_tools_list_names_resume_job_and_cancel_job_with_27_tools` — S27 on the real server (the key store is configured)
- [x] **T-2** — Walk the agent flow by hand and prove the same path as one best-effort e2e: a real MCP agent starts an import, sees it fail, calls `resume_job`, then `cancel_job`, and reads the result with `get_job` #tester-role
    - — · 2.5h
    - needs T-1 · completes S16
    - Tests
        - #manual_test — Agent flow — an agent client (or an LLM subagent, recorded honestly as such in the Close-out note) fails an import, resumes it, cancels it and polls `get_job`; checks that the tool descriptions alone make the agent warn about the kept batches and the unresumable `CANCELLED` job (S1, S16, S49 MCP leg)
        - #e2e_test — `test_e2e_mcp_resume_then_cancel_straight_away_ends_cancelled` — bounded retry of at most three fresh failed jobs when the 5 s tick promoted the job first; allowed outcomes `CANCELLED`, else `CANCELLING` then the task's end status (retry); the deterministic proof is BE-11 (Q22, Q40)

### Phase 2 · An API client resumes and cancels over REST from the same service *(REST answers with the same rules, errors in `{"detail": text}`, a `QUEUED` cancel stops being a 500)*

- [x] **BE-8** — Extend the REST characterization tests in `tests/test_routes_jobs_characterization.py` (GET-only today) with the resume and cancel behaviour that stays, before any handler changes; only the gaps, since most is pinned already in `tests/test_routes_jobs.py` and `tests/test_jobs_list_resume.py` (PC3) #backend-role
    - Interface Adapter · 3.0h
    - needs K1 · completes S44
    - Tests
        - #integration_test — `test_delete_unknown_and_foreign_job_answer_404_with_the_exact_body` — `{"detail": "Job not found"}` for both (S7, S19)
        - #integration_test — `test_delete_terminal_job_body_equals_job_to_dict_and_writes_nothing` — 18 keys, status unchanged, `recording_job_writes` empty (S17)
        - #integration_test — `test_resume_202_body_keeps_the_18_job_keys_and_error_progress_result` — only the status was asserted before (S12)
        - #integration_test — `test_resume_and_delete_without_a_key_answer_401` (S31)
        - #integration_test — `test_delete_of_a_legacy_queued_sync_or_description_job_still_answers_the_conflict` — sync and description `409` texts stay (S18)
- [x] **BE-9** — Turn `resume_job` and `delete_job` in [routes_jobs.py](../../../archon_search/server/routes_jobs.py) into adapters (`caller_identity`, `build_jobs_service_from_state`, `except ServiceError` → `_error_response`, `render_job_outcome`; resume always `202`; delete `202` only for `CANCELLING`, else `200`); delete `_TERMINAL_STATUSES`, `_ACTIVE_STATUSES`, the two private `_..._DETAIL` constants, the `Job not found` literals and the `Unknown job status` branch; update the two DELETE `responses` descriptions; migrate the status-set importers (`tests/integration/conftest.py::wait_for_job_done`, `test_s930_export_of_foreign_collection_refused.py`, `test_secfix_cross_namespace_write.py`, `tests/test_no_internal_error_leak_sync.py`, `tests/test_import_worker.py`, `tests/test_types_failed_expired.py`); rewrite the old tests that pin removed behaviour; regenerate both OpenAPI snapshots together with `--update-openapi-snapshot` — **atomic** #backend-role
    - Interface Adapter · 8.0h
    - needs BE-2, BE-4, BE-5, BE-8 · completes C5, C8, S1, S11, S12, S15, S16, S31, S43
    - Tests
        - #unit_test — `test_resume_error_bodies_have_no_error_reason_current_status_keys` — every resume error is `{"detail": text}` (S11)
        - #integration_test — `tests/server/test_routes_jobs_service_adapter.py` resume and delete rows (existing, rewritten) — status per kind (404/409/422/500), `delete` `200` versus `202` derived from the returned status, `401` without a caller, handler names and `operationId`s unchanged (S31)
        - #integration_test — `test_delete_of_a_queued_export_import_migration_job_answers_200_cancelled` — the old `500` is gone (S15)
        - #integration_test — `test_jobs_list_resume.py` resume tests (existing, rewritten) — `test_resume_non_failed_job`, `test_resume_missing_archive`, `test_resume_ingest_job_not_resumable`, `test_resume_wrong_namespace`, the three migration `409` tests assert `detail` with no `error`/`reason`/`current_status`; the persist-failure test asserts the service logger
        - #integration_test — `tests/test_routes_jobs.py` delete tests (existing, rewritten) — `test_delete_job_in_unhandled_status_names_the_status_value` deleted with the branch; the persist-failure tests at `test_delete_job_transition_oserror_returns_500_envelope` and the non-`OSError` twin read the service logger; `test_delete_job_transition_write_failure_keeps_job_running` stays; `tests/integration/test_be33_description_job.py` resume assertion reads `detail` (PC2)
        - #integration_test — `test_openapi_snapshots_regenerated_match` and `test_both_openapi_snapshots_match` (existing) — both documents differ from today only in the two DELETE descriptions (S43)
- [x] **BE-10** — Extend [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py): `_MCP_SCANNED_TOOLS` gains both tools, every synthetic MCP source gains both definitions (or `scan_adapters` raises `LookupError`), and a new store-call detector scans only the bodies of `resume_job`, `delete_job` and the two tool bodies (the module keeps its ingest and reindex store writes), each with a synthetic-tree twin; re-check the layer-boundary allowlist in `tests/test_layer_import_boundary.py` (Q27) #backend-role
    - Framework & Driver · 3.0h
    - needs BE-6, BE-9 · completes S40
    - Tests
        - #unit_test — `test_scan_flags_a_store_call_in_the_resume_or_delete_handler_body` — synthetic twin that must fail
        - #unit_test — `test_scan_flags_a_store_call_in_a_new_mcp_tool_body` — synthetic twin that must fail
        - #unit_test — `test_scan_ignores_store_writes_outside_the_four_bodies` — `_ingest_task` and `_reindex_task` stay allowed
        - #integration_test — `test_layer_import_boundary` (existing) — `routes_jobs.py` holds no forbidden import; the four importer edges are gone with BE-2, no new edge
- [x] **BE-11** — Prove resume and cancel on a real app and store over REST and MCP, one job per interface: bodies equal minus `updated_at`, same conflict or not-found text, nothing written on refusals; two namespaces; the scheduler paused with `patch.object(JobScheduler, "_tick", ...)` as `tests/integration/test_migrate_crash_resume_e2e.py` does (CLI legs are added in BE-14) #backend-role
    - Framework & Driver · 6.0h
    - needs BE-6, BE-9 · completes S1, S4, S7, S14, S15, S16, S18, S19, S25, S47, S54
    - Tests
        - #integration_test — `test_resume_returns_one_body_on_rest_and_mcp` — a `FAILED` import with its archive: `QUEUED`, REST `202` (S1)
        - #integration_test — `test_resume_with_the_archive_unlinked_answers_source_missing_on_rest_and_mcp` — `422`/`source_not_found`, job still `FAILED` (S4)
        - #integration_test — `test_foreign_and_unknown_ids_answer_identically_for_resume_and_cancel` — two keys; `persisted_statuses` unchanged (S7, S19, S47)
        - #integration_test — `test_cancel_pending_running_and_queued_give_the_same_body_on_rest_and_mcp` — `CANCELLING` with and without `cancelled_before_start`, `CANCELLED` for `QUEUED`, REST `202`/`200` (S14, S15)
        - #integration_test — `test_resume_then_cancel_with_a_paused_scheduler_ends_cancelled_and_a_later_resume_names_cancelled` (S16)
        - #integration_test — `test_unfinished_sync_and_description_jobs_answer_their_conflict_on_rest_and_mcp` (S18)
        - #integration_test — `test_running_migration_and_unfinished_rebuild_and_reindex_are_refused_and_nothing_is_written` — migration created `RUNNING`, a metadata-reindex job created by its route with `_reindex_metadata_task` held, a community-rebuild job per Q36; a `QUEUED` migration cancels; the three tasks' modules are not edited (S25, S54)
- [x] **BE-12** — Prove the service behaviour on a real app and store that the interface tests cannot: persist failures, the cancel-versus-promotion race, a held import, a reloaded store, a backup export, and the two accepted leftovers #backend-role
    - Framework & Driver · 6.0h
    - needs BE-5, BE-9 · completes S10, S20, S22, S24, S26, S48, S50, S52, S53
    - Tests
        - #integration_test — `test_store_write_failure_answers_internal_error_on_rest_and_mcp_with_the_job_unchanged` — `failing_job_writes` over `JOB_WRITE_FAILURES` for resume and cancel; unchanged in memory and on disk; cause in the log of `archon_search.services.jobs_service` only (S10, S22)
        - #integration_test — `test_telemetry_enabled_enqueues_nothing_for_resume_or_cancel` (S48)
        - #integration_test — `test_cancel_after_the_job_was_promoted_between_read_and_write_is_handled_as_running` — a wrapped `job_store.transition` moves the job once first (S20)
        - #integration_test — `test_held_import_cancelled_ends_cancelled_with_batches_kept_and_resume_names_cancelled` — an `ingest_chunks` wrapper as `tests/test_s798_import_rerun_after_ingesting_cancel.py` (S24)
        - #integration_test — `test_store_reload_turns_cancelling_bulk_jobs_failed_and_keeps_queued_ones` — a second `make_real_app` on the same `tmp_path`: `process_restart` jobs resume, `QUEUED` export, import and migration cancel (S26)
        - #integration_test — `test_queued_backup_sourced_export_cancelled_is_dropped_by_the_backup_loop` — locate the existing `BackupLoop` fixture first (Q35) (S50)
        - #integration_test — `test_resumed_then_cancelled_ingesting_import_lets_a_same_name_import_through_to_already_exists` — REST `POST /import` and MCP `import_collection` (S52)
        - #integration_test — `test_queued_export_with_a_stale_tmp_file_cancelled_leaves_the_file` — asserted as the accepted leak (S53)
- [x] **T-3** — Add the REST legs to the smoke module with a status-agnostic REST helper (the existing `_rest_post` asserts `202`) and the two-way REST and MCP body comparison #tester-role
    - — · 3.0h
    - needs BE-9, T-1 · completes S4, S6, S7, S11, S17, S19
    - Tests
        - #e2e_test — `test_e2e_rest_resume_of_a_failed_import_equals_the_mcp_body_minus_updated_at` — one failed job per interface, status `QUEUED`, REST `202` (S1)
        - #e2e_test — `test_e2e_rest_resume_errors_are_detail_bodies` — archive unlinked `422`, `DONE` export `409` naming `DONE`, unknown id `404`; no `error`, `reason` or `current_status` key (S4, S6, S7, S11)
        - #e2e_test — `test_e2e_rest_cancel_of_a_done_export_answers_200_unchanged_and_unknown_id_404` (S17, S19)

### Phase 3 · An operator restarts a failed job from the terminal with `jobs resume` *(one command, `--json` and `--wait`, the same body as REST and MCP)*

- [x] **FE-1** — Add one private unexpected-body helper (not JSON, not an object, no text `status`; the same three texts as `show_cmd`, Q20) and the command `jobs resume JOB_ID` to [jobs_cmd.py](../../../archon_search/cli/jobs_cmd.py): the `show` option block (`--wait/--no-wait`, `--timeout` default 600 minimum 1, `--json`, `--api-url`, `--api-key`), `httpx.post` to `/jobs/{id}/resume`, success on `200` and `202`, `404` → `Job <id> not found.`, other errors through `_error_message`, text via `_print_job_detail`, `--json` via `_echo_json`; `--wait` polls with `_poll_job_to_end` in both modes (`--json` progress to stderr) and exits 0 for `DONE`, 1 for `FAILED`, `FAILED_EXPIRED` and `CANCELLED`, 0 for timeout and interrupt; module docstring lists the commands; no new import beyond click, httpx and `cli._helpers` (see Q37 for the `--wait` details) #frontend-role
    - Presentation · 5.0h
    - needs K1 · completes C7, S32, S34, S36, S37
    - Tests
        - #unit_test — `test_resume_text_and_json_output_on_202_and_200` — exact `json.dumps(indent=2, sort_keys=True)` bytes on stdout only, stderr empty; text mode prints the detail (S32)
        - #unit_test — `test_resume_404_prints_job_not_found_and_409_422_500_print_the_server_detail_exit_1` (S32, S36)
        - #unit_test — `test_resume_bare_401_stopped_server_missing_key_and_unexpected_bodies_exit_1_with_one_message` — a real `httpx.Response`, not a `MagicMock`; a missing key makes no HTTP call (S36)
        - #unit_test — `test_resume_cleans_control_characters_in_text_mode_but_not_in_json` — id, status, error, result (S37)
        - #unit_test — `test_resume_wait_exit_codes_done_0_failed_failed_expired_cancelled_1` (S34)
        - #unit_test — `test_resume_wait_timeout_and_interrupt_exit_0_with_nothing_on_stdout` — and `--json --wait` progress on stderr only (S34)
        - #unit_test — `test_resume_timeout_zero_is_a_usage_error_exit_2` — `--timeout` default 600 passed through
- [x] **FE-2** — Claim `jobs resume` in the S6 registry row of [registry.py](../../../tests/parity/registry.py) in the same change as the command (a live command without a claim is `UNCLAIMED_SURFACE`) and update the command-list pin in `tests/cli/test_main.py` (`["list","show"]` → three commands; PC4); if the registry shape cannot hold a claim next to the pending waiver for `jobs cancel`, FE-2 and FE-4 land as one change (Q34) #frontend-role
    - Presentation · 1.5h
    - needs FE-1, BE-6 · completes S38
    - Tests
        - #unit_test — `test_jobs_status_is_an_unknown_command_exit_2_and_help_lists_the_remaining_commands` (existing, rewritten) — the group lists `list`, `resume`, `show`; the old text guard on `jobs status` stays
        - #integration_test — `test_parity_passes_on_live_surfaces` (existing) — `jobs resume` is claimed, nothing unclaimed
        - #unit_test — `test_cli_weak_api_key_hits_the_key_check_before_any_http_for_jobs_resume` — one more argv row in `tests/test_cli_weak_api_key.py`
- [x] **FE-3** — Prove `jobs resume` against the real app through the REST bridge in `tests/integration/test_cli_jobs_real_app.py` (`cli_against_app`); seed with the scheduler paused (`_tick` patched) so a `QUEUED` job stays `QUEUED`, and monkeypatch `_POLL_INTERVAL_SECONDS` for `--wait` #frontend-role
    - Presentation · 3.0h
    - needs FE-1, BE-9 · completes S1, S4, S6, S7, S47
    - Tests
        - #integration_test — `test_cli_jobs_resume_json_equals_the_rest_body` — a `FAILED` import with its archive: stdout equals `POST /jobs/{id}/resume` field for field, `QUEUED` (S1)
        - #integration_test — `test_cli_jobs_resume_foreign_and_unknown_id_print_job_not_found_exit_1` — two namespaces (S7, S47)
        - #integration_test — `test_cli_jobs_resume_not_failed_and_source_missing_print_the_server_text_exit_1` — `409` naming the status, `422` text; job unchanged (S4, S6)
        - #integration_test — `test_cli_jobs_resume_wait_prints_the_final_job_and_exits_with_the_status_rule` (S34)
- [x] **T-4** — Add the CLI resume legs to the smoke module (`uv run archon-search jobs resume ... --api-url --api-key`) and the three-way body comparison #tester-role
    - — · 4.0h
    - needs FE-2, T-3 · completes S1, S32, S34, S36
    - Tests
        - #e2e_test — `test_e2e_cli_jobs_resume_json_equals_rest_and_mcp_for_one_failed_job_each` — bodies equal minus `updated_at`, status `QUEUED` (S1)
        - #e2e_test — `test_e2e_cli_jobs_resume_text_mode_prints_the_detail_exit_0` (S32)
        - #e2e_test — `test_e2e_cli_jobs_resume_errors_print_server_text_exit_1` — unknown id `Job <id> not found.`, archive gone `422` text, `DONE` export `409` text, missing `--api-key` (S36)
        - #e2e_test — `test_e2e_cli_jobs_resume_wait_on_a_job_that_fails_again_exits_1` — and `--wait --json` stdout holds only the body (S34)

### Phase 4 · An operator stops a job with `jobs cancel`, and the three interfaces agree *(one command, finished jobs exit 0, parity and four-interface proofs)*

- [x] **FE-4** — Add `jobs cancel JOB_ID` to [jobs_cmd.py](../../../archon_search/cli/jobs_cmd.py) with the same option block and the shared body helper: `httpx.delete`, success `200` and `202`, never a prompt; text mode prints `Job <id> already <STATUS>.` and then the detail for `DONE`, `FAILED` and `FAILED_EXPIRED`, the detail alone for `CANCELLED` and `CANCELLING` (Q30), `--json` prints the body only; exit 0 for every success (its own rule, not `_exit_for_failure_status`, which counts `CANCELLED` as a failure); `--wait` polls with `_poll_job_to_end`, prints the final job and exits 0 for every end including timeout and interrupt; in the same change claim `jobs cancel` in the registry row, remove the CLI waiver and set the command-list pin to four commands #frontend-role
    - Presentation · 5.5h
    - needs FE-1, FE-2 · completes C7, S33, S35, S36, S37, S38
    - Tests
        - #unit_test — `test_cancel_prints_the_detail_alone_for_running_queued_cancelled_and_cancelling` — `202` `CANCELLING` and `200` `CANCELLED` (S33)
        - #unit_test — `test_cancel_prints_the_already_line_first_for_done_failed_and_failed_expired` — stdout, then the detail, exit 0 (S33)
        - #unit_test — `test_cancel_json_prints_the_body_only_never_the_already_line` — indent 2, sorted keys, stderr empty (S33)
        - #unit_test — `test_cancel_never_prompts` — no input given, exit 0 for a finished job (S33)
        - #unit_test — `test_cancel_409_404_422_500_401_and_unexpected_bodies_exit_1_with_one_stderr_message` — the five conflict texts are the server's (S36)
        - #unit_test — `test_cancel_wait_exits_0_for_every_terminal_status_timeout_and_interrupt` — `--json` progress on stderr (S35)
        - #unit_test — `test_cancel_cleans_control_characters_in_text_mode_only` (S37)
        - #unit_test — `test_registry_s6_row_has_no_pending_waiver_and_claims_both_cli_commands` — in `tests/parity/test_parity.py` (S38)
        - #unit_test — `test_jobs_group_lists_cancel_list_resume_show` — `tests/cli/test_main.py` (existing, rewritten); `test_layer_import_boundary` and `test_cli_startup_latency` (existing) stay green
- [x] **FE-5** — Prove `jobs cancel` against the real app through the REST bridge (paused scheduler) #frontend-role
    - Presentation · 3.0h
    - needs FE-3, FE-4, BE-9 · completes S14, S15, S16, S17, S18, S19, S25, S54
    - Tests
        - #integration_test — `test_cli_jobs_cancel_json_equals_the_delete_body_for_running_pending_and_queued` — one job per state (S14, S15)
        - #integration_test — `test_cli_jobs_cancel_of_a_finished_job_prints_already_done_exit_0` (S17)
        - #integration_test — `test_cli_jobs_cancel_refusals_print_the_conflict_text_exit_1` — running migration, running community-rebuild and metadata-reindex jobs seeded directly, sync and description; a `QUEUED` migration exits 0 `CANCELLED` (S18, S25, S54)
        - #integration_test — `test_cli_jobs_cancel_foreign_and_unknown_id_not_found` (S19)
        - #integration_test — `test_cli_resume_then_cancel_ends_cancelled` (S16)
- [x] **BE-13** — Add field-level parity for the two operations: `JOBS_RESUME_SURFACES` and `JOBS_CANCEL_SURFACES` in `tests/parity/field_parity.py`, the request and response mapping tables and the per-operation CLI-option exemptions (`--json`, `--api-url`, `--api-key`, `--wait`, `--timeout`, a stated reason each) in `tests/parity/field_registry.py`, the real-tree run in `tests/parity/test_field_parity.py`; owned by the backend, as the plan's Backend section says (D3) #backend-role
    - Framework & Driver · 4.0h
    - needs FE-4, BE-6, BE-9 · completes C9, S39
    - Tests
        - #integration_test — `test_resume_and_cancel_field_parity_on_the_real_tree` — `job_id` across command, REST path parameter, MCP input and CLI argument, plus the 18 response leaves, no field waiver (S39)
        - #unit_test — `test_field_parity_flags_a_missing_cli_argument_for_resume_and_cancel` — a synthetic twin that must fail
        - #unit_test — `test_cli_option_exemptions_each_state_a_reason` — only the five stated options are exempt
- [x] **BE-14** — Add the CLI legs to the four-interface integration on one real app (the pattern of `tests/integration/test_be22_four_interface_parity.py`, in a sibling file to keep it short): one job per interface, same body or same conflict text on REST, MCP and the CLI bridge #backend-role
    - Framework & Driver · 4.0h
    - needs FE-4, BE-11, BE-12 · completes S1, S14, S15, S16, S18, S25, S26, S54
    - Tests
        - #integration_test — `test_resume_returns_one_body_on_rest_mcp_and_cli_json` (S1)
        - #integration_test — `test_cancel_returns_one_body_on_rest_mcp_and_cli_json_for_pending_running_and_queued` (S14, S15)
        - #integration_test — `test_unfinished_sync_description_migration_rebuild_reindex_cancel_answers_one_conflict_text_on_all_three` (S18, S25, S54)
        - #integration_test — `test_after_a_store_reload_the_process_restart_job_resumes_on_all_three_and_queued_jobs_cancel` (S26)
- [x] **T-5** — Add the CLI cancel legs, the terminal checks and the whole-flow run to the smoke module #tester-role
    - — · 5.0h
    - needs FE-4, T-2, T-4 · completes S16, S17, S33, S35, S49
    - Tests
        - #e2e_test — `test_e2e_cli_jobs_cancel_of_a_done_export_prints_already_done_exit_0_and_repeat_cancel_has_no_already_line` — and `--json` mode, REST and MCP agree; stdin closed, a prompt would hang into the timeout (S17, S33)
        - #e2e_test — `test_e2e_resume_then_cancel_on_each_interface_agree_with_get_job_and_jobs_show` — a fresh failed job per interface, bounded retry of at most three, allowed outcomes as in T-2 (S16, S49)
        - #e2e_test — `test_e2e_cli_jobs_cancel_wait_on_a_just_resumed_job_exits_0` — ends `CANCELLED`, or `FAILED` again when promoted first (S35)
        - #manual_test — Terminal — `jobs cancel` in a real terminal: no prompt, `already <STATUS>` on a finished job, `echo $?` is 0, `--wait` progress on stderr with `--json | jq` (S33, S35); companion e2e above covers the wire; the TTY residue is the only manual part
- [x] **T-6** — Check by hand what the smoke lane cannot hold: a real cancel, the refusals on running jobs, and a real restart #tester-role
    - — · 4.0h
    - needs FE-4, BE-12, BE-14 · completes S24, S25, S26, S51, S54
    - Tests
        - #manual_test — Real cancel — cancel a long import on a big collection: `CANCELLING` lag, the partial collection stays, `jobs cancel --wait` progress, `jobs resume` of the `CANCELLED` job refused (S24) (non-automatable: a smoke import ends in milliseconds and cannot be held; automated elsewhere: BE-12 held-import integration test)
        - #manual_test — Running-job refusals — `jobs cancel` on a running migration, community rebuild and metadata reindex, read the three conflict texts (S25, S54) (non-automatable: these jobs are created `RUNNING` and end in milliseconds, a failed migration cannot be made in smoke, a community rebuild needs the graph server; automated elsewhere: BE-11 and BE-14 integration tests, terminal-first leg in T-3 and T-5)
        - #manual_test — Restart — kill a server with a long export or import running, restart, `jobs show` the `FAILED` `process_restart` job, `jobs resume` it; an import continues after the consumed lines, an export starts over and the archive holds each document once (S26, S51) (non-automatable: a real kill and restart boots a second server and is not deterministic, as decided for the S5 slice (its Q34, option C); automated elsewhere: BE-12 reload test, BE-5 writer and `_export_task` tests)

### Phase 5 · Close-out *(the release record, the documentation, the contract files and the stale-claim sweep; nothing here adds behaviour)*

- [x] **BE-15** — Write the [BREAKING.md](../../../BREAKING.md) entries, one per change surface — (1) the two new MCP tools and the count 25 → 27 and 21 → 23, (2) the two new CLI commands, (3) the REST changes: the resume error body, `DELETE` of a `QUEUED` job `500` → `200`, `DELETE` of a running or cancelling migration and of an unfinished community-rebuild or metadata-reindex job `202` → `409`, the export resume `422` → `202` that starts over, with the S52 note — and one NR row each in [03_breaking_changes_index.md](../../MigrationGuide/03_breaking_changes_index.md) (NR-109 is the last; the totals in prose at lines 17 and 32 move); the entry and its row land in one commit #backend-role
    - Framework & Driver · 2.5h
    - needs BE-7, BE-9, FE-4 · completes S46
    - Tests
        - #unit_test — `test_breaking_md_headings_have_index_rows` and `test_s52_allowlist_is_pinned_and_self_tightening` in `tests/test_removed_engine_repo_guard.py` (existing) — three new headings, three new rows, the heading text holds an index-row substring
        - #unit_test — `tests/test_sanitized_wire_text_docs.py` and `tests/test_mcp_tool_count_docs.py` (existing) — still green
- [x] **BE-16** — Update the architecture and decision docs from the plan's *Documentation update* list: a new dated Amendment in the ADR `20_application_service_layer_with_enforced_boundaries_and_interface_parity.md`; `110_component_catalog_and_layer_breakdown.md`, `120_services_and_integration_architecture.md`, `130_data_architecture_and_persistence.md`, `140_error_handling_strategy.md` (21 → 26 kinds, the `{"error": "not_found"}` claim, the `Unknown job status` row), `200_testing_strategy.md`, `520_api_design_and_contracts.md`, `530_technical_debt_refactoring_roadmap.md`, and `990_documentation_index_and_contribution_guide.md` with the review dates of every edited page; the 05_mcp, 600 and README counts already landed with BE-7 #backend-role
    - Framework & Driver · 4.0h
    - needs BE-10, BE-13, BE-15 · completes S45
    - Tests
        - #unit_test — `tests/test_docs.py`, `tests/test_sanitized_wire_text_docs.py`, `tests/test_mcp_tool_count_docs.py` (existing) — still green; every edited page's `Last reviewed` and `Next review` moved as `990` requires
- [x] **BE-17** — Update the user, operator, developer and repo docs from the plan's list: `UserManual/100_jobs_and_async_operations.md` (must keep naming `items`, `next_cursor`, `total`), `90_export_import.md` (a resumed export starts over; S52 and S53 stated), `00_index.md`, `DeveloperGuide/05_mcp_integration.md` (the remaining sections), `06_error_handling.md`, `07_versioning_and_breaking_changes.md`, `01_overview.md`, `OperatorGuide/90_incident_runbook.md`, [AGENTS.md](../../../AGENTS.md), [tests/CLAUDE.md](../../../tests/CLAUDE.md) (smoke module, parity and thinness entries); "16 schema-validated" → 18 everywhere it is stated #backend-role
    - Framework & Driver · 5.0h
    - needs BE-16, FE-4 · completes S45
    - Tests
        - #unit_test — `tests/test_docs.py` (lines 8-36 and 138), `tests/test_readme_contract.py`, `tests/test_mcp_tool_count_docs.py`, `tests/test_sanitized_wire_text_docs.py` (existing) — still green after the rewrites
- [x] **BE-18** — Move the C5 pair `api-contracts/06_job_resume_and_cancel-c5-rest-resume-cancel.tsp` and `.openapi.yaml` to [tsp_contract](../../../tsp_contract) as the S2–S5 slices did (the eight core files are already there); compile the core files with `tsp compile <file> --no-emit` and the REST file with the `@typespec/openapi3` emitter from `api-contracts/`; check the emitted component names against the snapshots, rewrite the regenerate comment as `tsp_contract/03_explain-c5-rest-explain.tsp` does, and re-point the C5 links in the plan, the brief and this file #backend-role
    - Framework & Driver · 1.5h
    - needs BE-9 · completes C5
    - Tests
- [x] **T-7** — Re-measure the smoke floor once, after the smoke module's last test landed: run the smoke child suite, update `_EXPECTED_MIN_PASSED` (91 today) and its comment in `tests/smoke/test_rest.py`, re-check `_CHILD_SUITE_TIMEOUT_S` (520 s against about 213 s measured before this module) and re-run `tests/smoke/test_t3_guards_fail_in_real_pytest_run.py` once (Q39) #tester-role
    - — · 2.5h
    - needs T-5
    - Tests
        - #e2e_test — `tests/smoke/test_rest.py` child-suite run (existing) — `_ARCHON_E2E_SUBPROCESS=1 PYTEST_ADDOPTS="" uv run pytest tests/smoke/ --no-cov -o addopts= -v` after checking no pytest worker is alive; the passed count is at or above the new floor
- [x] **T-8** — Review the change inventory and sweep the live docs by hand #tester-role
    - — · 2.5h
    - needs BE-15, BE-16, BE-17, BE-18 · completes S45, S46
    - Tests
        - #manual_test — [BREAKING.md](../../../BREAKING.md) and its index rows read against the change list: two tools, two commands, the four REST changes, one entry per surface with its row (S46) (non-automatable: completeness against a prose list is judgement; the heading-to-row pin is automated in BE-15)
        - #manual_test — Stale-claim greps — case-insensitive over the live docs (exempt: existing `BREAKING.md` entries, `CHANGELOG.md`, `Documentation/Completed/*`, `Documentation/Backlog/**`, ADR history) for "25 tools", "25 total", "21 tools always register", "16 schema-validated", "21 `ServiceErrorKind`", "REST-only" next to resume or cancel, `Unknown job status`, `current_status`, the resume `error`/`reason` bodies, "cancel and resume are REST-only"; plus the places greps miss, read by hand (S45) (non-automatable: stale-claim judgement over history-bearing docs; the counts themselves are pinned in BE-7)
        - #manual_test — User-manual text for S52 and S53 — the manual states that a cancelled resumed import can reopen the name and that a cancelled `QUEUED` export leaves its temp file (S52, S53) (non-automatable: this is a doc-text review, no runtime; the behaviour is automated in BE-12; D8)

- [x] **T-9** — Project close-out & acceptance fact-check #tester-role
    - — · 4.0h
    - needs all prior tasks · completes (acceptance gate)
    - Tests
    - Duties
        - Update all documentation per [06_job_resume_and_cancel-team-plan.md](./06_job_resume_and_cancel-team-plan.md)'s "Documentation update" section — project docs, user manuals, architecture docs, `CLAUDE.md`, `AGENTS.md`, etc.; tick roadmap S6 in [roadmap.md](./roadmap.md) with the Plan and Tasks links; update [learnings.md](../../../learnings.md) as the root `CLAUDE.md` requires (compact first if it is at its cap); write the manual results of T-2, T-5, T-6 and T-8 into a `## Close-out note` section of this file.
        - Fix all build / compiler / ruff warnings, if any.
        - Run the full test suite (`uv run pytest`, `uvx ruff@0.17.3 check .`, the 85% coverage gate); fix every failing test, including any unrelated to this feature.
        - Validate every Acceptance criterion of the plan one-by-one with a fact check — no assumptions; confirm each is genuinely done.

**Critical path:** K1 → BE-1 → BE-3 → BE-4 → BE-6 → FE-2 → FE-4 → BE-13 → BE-16 → BE-17 → T-8 → T-9. The CLI track (FE-1 → FE-2) starts at once and runs beside the backend; BE-5 can land any time before BE-9; the smoke tasks T-1 → T-3 → T-4 → T-5 → T-7 run alongside their dev dependencies.

---

## Decisions taken

- **D1 — Slicing order.** The vertical-slicer plan-level check puts the agent behaviour first (the brief's headline is the MCP tools the agents lack); both tools land together because of the count pins and registry claims (How to read, limit (b)). REST follows (Phase 2: the `QUEUED` cancel stops being a `500`), then the CLI split into two outcomes (`jobs resume`, then `jobs cancel`).
- **D2 — Where the CLI claims land.** The backend grounding proposed dropping the MCP waiver with the tools and the CLI waiver with the commands; this file does that: BE-6 claims the MCP surface, FE-2 claims `jobs resume`, FE-4 claims `jobs cancel` and removes the last waiver. The plan's single "registry row" edit is therefore split over three tasks (PC8).
- **D3 — Field parity ownership.** The surface constants and the collector extension are backend work (BE-13), as the plan's Backend section says; it needs the CLI commands, so it sits in Phase 4.
- **D4 — Pausing the scheduler.** Integration tests that need a job to stay `QUEUED` patch `JobScheduler._tick` (the precedent of `tests/integration/test_migrate_crash_resume_e2e.py`); the real app ticks every 0.1 s.
- **D5 — The failed import in the smoke lane.** The plan's Q21 helper `_make_archive` is private to `tests/test_import_worker.py` and builds dimension-4 vectors; the real smoke embedder has another dimension. T-1 exports `smoke` through the real server and corrupts a copy instead (PC6).
- **D6 — Weak-key test.** `tests/test_cli_weak_api_key.py` gets one argv row per new command (FE-2, FE-4): the weak key must be refused before any HTTP call.
- **D7 — Manual results.** The manual results of T-2, T-5, T-6 and T-8 are recorded in a `## Close-out note` section this file gains at T-9, as the S5 file did.
- **D8 — S52 and S53 "manual".** The plan's "manual (the manual text states both)" is read as a doc-text review (T-8), not a runtime check; the behaviour is proven by integration tests (BE-12).
- **D9 — S1 CLI proof.** The CLI leg of S1 and S4 is proven twice cheaply: through the bridge (FE-3) and through the real process (T-4); the four-way comparison with REST and MCP on one app is BE-14.

## Plan corrections

- **PC1** — The plan's Q24 and Done-when list five test files pinning the tool count; there are six: `tests/integration/test_lcd_be32_mcp_description_tools.py` pins `_TOTAL_WITH_KEY_STORE = 25` and `_TOTAL_WITHOUT_KEY_STORE = 21` and a test named `..._returns_25_with_a_key_store_and_21_without`. BE-7 edits it; its exit check is a re-grep of `tests/`.
- **PC2** — The delete persist-failure logger assertions in `tests/test_routes_jobs.py` span the two tests around lines 664-690 and 717-741, not only line 741; the test at 691 has no logger assertion. BE-9 rewrites exactly those.
- **PC3** — Most of what plan S44 lists is pinned already (`tests/test_routes_jobs.py` 151-235 and 404-430, `tests/test_jobs_list_resume.py` 296-520, `tests/server/test_csp120_be3_sync_route.py`, `tests/integration/test_be33_description_job.py`); `tests/test_routes_jobs_characterization.py` exists and is GET-only. BE-8 extends it with the gaps only.
- **PC4** — The plan's CLI test list omits `tests/cli/test_main.py`, which asserts the `jobs` group lists exactly `list` and `show`; FE-2 and FE-4 update it.
- **PC5** — `tests/test_export_archive.py` has no writer-over-a-stale-file test (confirmed), and `tests/test_export_worker.py` is the existing home of `_export_task` integration tests; BE-5 uses both rather than a new file.
- **PC6** — The plan's Q21 names `_make_archive` of `tests/test_import_worker.py` as the archive helper for the smoke run; its vectors have dimension 4, so a hand-built archive would fail for another reason and a repaired one would never reach `DONE`. T-1 exports `smoke` and corrupts a copy (D5).
- **PC7** — S52 cannot be reached in the smoke lane: it needs a failed import that kept its `ingesting` phase, which needs more than `checkpoint_interval` (100) valid documents before the corrupt line. S52 is integration only (BE-12) plus the manual-text review (T-8).
- **PC8** — The plan's single "registry row" edit is three edits in three tasks (D2), because a claim for a surface that does not exist yet is `CLAIMED_SURFACE_MISSING`.
- **PC9** — `INTERNAL_ERROR_DETAIL`, `_SYNC_JOB_NOT_CANCELLABLE_DETAIL` and `_DESCRIPTION_JOB_NOT_CANCELLABLE_DETAIL` live in `routes_jobs.py` today (lines 88, 93, 100) under underscored or different names than the plan's `REST_INTERNAL_ERROR_DETAIL`; moving them also renames them, and four server modules plus six test modules import them (BE-2 lists the migration).
- **PC10** — The plan says "one BREAKING entry per change surface" and its acceptance counts "four REST changes": that is three entries, the third holding the four REST changes (BE-15).
- **PC11** — The smoke lane cannot make an export or a migration job `FAILED`, nor hold a job `RUNNING` (jobs end in milliseconds, the tick is a fixed 5 s): S2, S3, S5, S9, S14, S18 and the migration, rebuild and reindex refusals have no e2e; FAILED plus resumable in smoke means an import only. The plan's allocation already puts them at unit and integration level; the tasks follow it.
- **PC12** — A `PC-D` quirk the service inherits: `Path("").exists()` is `True`, so an import job with an empty `archive_path` passes the source check today. Not a regression; see Q41.

## Open questions

Numbering continues the plan's (Q1–Q31). **Owner review, 2026-12-15: none of Q32–Q41 needs an owner decision.** Each is marked **Implementer decides** and carries its default; the implementer settles it in the code or the first test run of the task it precedes, uses the default when the code allows it, and records any deviation under the task. No question blocks a task.

- **Q32** — **Implementer decides.** *Before BE-1 and BE-2.* Where the not-cancellable refusal texts live. The plan puts the class rules in `jobs/model.py` (C3) and the five caller texts in `services/service_error.py` (C2); `model.py` is an Entities module that `store.py` imports and must not import `services/`. Proposal: `model.py` holds the classification (resumable classes; per class, the refused statuses) and the service owns the text per class; the C3 `.tsp` field `NotCancellableRule.text` then needs rewording. Default: the proposal above.
- **Q33** — **Implementer decides.** *Before BE-6.* `ToolAnnotations` is `mcp.types.ToolAnnotations`; `mcp.py` imports only `fastmcp` names today. Confirm importing `mcp.types` (a transitive dependency) passes the dependency and layer tests, or use a `fastmcp` re-export if one exists (not checked). Default: use a fastmcp re-export if one exists, else import from mcp.types if the dependency and layer tests pass.
- **Q34** — **Implementer decides.** *Before FE-2.* Can the S6 registry row hold a CLI claim for `jobs resume` next to a pending waiver for `jobs cancel`? If not, FE-2 and FE-4 become one change and Phase 3 loses its parity step. Default: each claim carries its own waiver in the registry data, so split the claim; merge FE-2 and FE-4 only if the parity test refuses it.
- **Q35** — **Implementer decides.** *Before BE-12.* The `BackupLoop._drain_completed` test fixtures (`tests/test_backup_loop*.py`, `archon_search/jobs/backup_loop.py`) were not read; the task locates the fixture first. Default: locate the fixture and extend it.
- **Q36** — **Implementer decides.** *Before BE-11.* Plan Done-when asks for "a job of each other kind created by its route". A community-rebuild job through its route needs the graph stub (`install_graph_stub`, gliner patched before `create_app`; precedent `tests/integration/test_be2_rebuild_route.py`). If too heavy, `job_store.create_community_rebuild` (what the route calls) must be accepted for that kind. Default: use the route with the graph stub; accept the store-created job for that kind only if the stub proves too heavy.
- **Q37** — **Implementer decides.** *Before FE-1 and FE-4.* Plan silent on: (a) whether text-mode `--wait` prints the initial job before polling (read: no, final only); (b) whether `jobs cancel --wait` prints the `already <STATUS>` line before the final detail when the polled end is `DONE`/`FAILED`/`FAILED_EXPIRED` (read: the line belongs to the initial answer only, so no); (c) whether `jobs cancel --wait` polls once more when the initial answer is already terminal (read: poll, one extra `GET`, nothing else); (d) `--timeout` without `--wait` is accepted silently, as `jobs show` does. Default: the reads (a)-(d) as written.
- **Q38** — **Implementer decides.** *Before T-1.* Does a failed smoke import leave a partially created target collection (a claim)? With an archive under 100 chunks probably not, but unverified; it decides the fixture's teardown and whether other smoke modules that list collections stay correct (use unique names, no absolute counts). Default: unique collection names, no absolute counts; confirm by the first run.
- **Q39** — **Implementer decides.** *Before T-7.* Re-check `_CHILD_SUITE_TIMEOUT_S` (520 s) against the new module, and decide whether to add a positive control by name per `test_e2e_*` as S5's T-6 did (the plan mentions only the floor, Q23). Default: re-check the timeout and add the positive control by name, as S5's T-6 did.
- **Q40** — **Implementer decides.** *Before T-1 and T-2.* The resume-then-cancel e2e is flaky by design (the 5 s tick may promote the job first, most likely on the CLI leg with its multi-second start); is a bounded retry of three acceptable, or drop the CLI leg from the cancel-while-`QUEUED` proof (REST and MCP only; CLI cancel stays covered by FE-5, BE-14 and the finished-job e2e)? Also unmeasured: the real time of failed import → resume → promoted → failed again (T-1 measures first). Default: bounded retry of three, as the plan's Q22 already decided; drop the CLI leg only if T-1 measures the CLI promotion race as unworkable.
- **Q41** — **Implementer decides.** *Owner choice, no task blocked.* Pin the empty-`archive_path` quirk (PC12) with a one-line unit test in BE-3, or leave it. Default: leave it, no test (not a change of this slice; PC12 already records it).

---

## Close-out note

Written by T-9 (2026-12-17). It records the manual results of T-2, T-5, T-6 and T-8, the full-suite result and the acceptance fact-check. Raw evidence: the T-6 report (`/tmp/t6/evidence-*.txt`, kept outside the repo) and the T-8 and smoke agents' reports.

### T-2 — agent flow (S1, S16, S49)

**How this was done: a scripted `mcp` Python client, not an LLM agent.** It spoke streamable-HTTP JSON-RPC with a Bearer key to the real `/mcp` of a real `archon-search serve` (4.1.4, protocol 2025-11-25). Flow observed: `tools/list` returned 27 tools including `resume_job` and `cancel_job`; `import_collection` of an archive with a corrupt line, `get_job` polls `QUEUED` → `RUNNING` → `FAILED` (`Corrupt line 301: not valid UTF-8 JSON`); `resume_job` → `QUEUED`; `cancel_job` → `CANCELLED`; `get_job` → `CANCELLED`; a second `resume_job` → `{"error": "job is CANCELLED; only a FAILED job can be resumed", "code": "job_not_failed"}`; `cancel_job` of an unknown id → `{"error": "Job not found", "code": "not_found"}`. Both descriptions were read: they give the polling guidance, `cancel_job` warns that an import keeps its written batches and that a `CANCELLED` job cannot be resumed. **Not tested:** whether an LLM agent acts on those descriptions; no LLM was used. The e2e `test_e2e_mcp_resume_then_cancel_straight_away_ends_cancelled` (18 smoke tests in `tests/smoke/test_job_resume_cancel.py`, all green on their own run) covers the wire.

### T-5 — terminal check (S33, S35)

Performed in a real pseudo-terminal made with Python `pty.fork()` (the bash tool's own pty was unavailable); stdin never fed, so a prompt would have hung the run, and none appeared. A finished `DONE` export printed `Job <id> already DONE.` then the detail, exit 0. A failed import resumed (`QUEUED`, exit 0) and cancelled at once printed the detail with `CANCELLED` and no `already` line, exit 0. `jobs cancel <id> --wait --json 2>err | jq . >out` on a running 20 000-document import: both exit codes 0, `out` the pretty 18-key body with `CANCELLED`, `err` held only the progress line (`ingesting: 80/20000`).

### T-6 — real cancel, refusals, restart (S24, S25, S26, S51, S54)

Run on darwin/arm64 against a real `archon-search serve` on an isolated data directory (the models directory symlinked to the shared weights cache, as the smoke fixture does), with 3000 real documents and a synthetic 20 000-document archive built from them. No repository file was edited.

- **Real cancel (S24): pass.** A 20 000-document import was cancelled at `2380/20000`; `jobs cancel --wait` settled `CANCELLED` at 2445 (a lag of about 65 documents, 13 checkpoint batches of 5) within a second; the partial collection stayed (`doc_count 2445`); `jobs resume` of the `CANCELLED` job answered `job is CANCELLED; only a FAILED job can be resumed`, exit 1.
- **Refusals (S25, S54): pass, with one caveat.** Each job was `RUNNING` when refused; the texts matched on the CLI (exit 1), REST (`409` with `{"detail": ...}`) and, where run, MCP (`job_not_cancellable`). Community rebuild: held by pointing `[graph] provider` at a loopback `FakeModelServer(hold_chat=True)` run from a script outside the repo; it then ended `DONE`. Metadata reindex: refused while running. **Caveat, migration leg:** the shipped migration catalog (`SearchStore._all_migrations`) has only in-place specs, so `POST /collections/{name}/migrate` cannot create a `RUNNING` migration job on an unpatched server. The leg ran through a launcher outside the repo (`/tmp/t6/launch.py`) that adds one rewrite spec (`migrate_t6_identity`, identity transform) and then calls the real `archon-search serve`; everything else (route, `MigrationJob`, `_migration_task`, the service refusal, the CLI, REST and MCP) was the real code. The job was refused at `500/20000 rewrite` and then ended `DONE`.
- **Restart (S26, S51): pass.** Server killed with `kill -9` and restarted. Import killed at `4010/20000 ingesting`: after restart `FAILED` with `process_restart`; `jobs resume --wait` continued from 4010 (not from 0) and ended `DONE`, 20 000 chunks, no duplicates from the 5 overlap chunks. Export killed at `2425/20000 writing` with a stale 8 MB temp file on disk: after restart `FAILED`, temp file still there; `jobs resume --wait` ended `DONE`, temp file gone, archive audit `doc_count 20000`, 20 000 lines, 20 000 unique chunk ids, no duplicate (the export started over).
- **Observations, no defect in the feature:** (1) `POST /collections/{name}/reindex-metadata` on the 20 000-row imported collection ran for more than 7 minutes at about 230 % CPU without finishing (it stayed `RUNNING` until the server was stopped, then `FAILED process_restart`); it also blocks a migration of the same collection through the collection lock. (2) A resumed job keeps its old `error: process_restart` text after it ends `DONE` (documented in the plan's Known limitations; resume changes the status only, Q10). (3) The natural reindex and migrate routes answer `404` unless the collection is in `config.collections`.

### T-8 — doc review (S45, S46, S52, S53)

`BREAKING.md` holds three `[next release]` entries (lines 11, 27, 43: the two tools and the 27/23 count, the two commands, the REST entry with the four REST changes and the S52 note) and the index has NR-110 to NR-112, one per entry; 177 headings, 112 indexed rows, matching the prose totals. Case-insensitive stale-claim greps ran over the live docs (exempt: existing `BREAKING.md` entries, `CHANGELOG.md`, `Documentation/Completed/*`, `Documentation/Backlog/**`, ADR history). Fixed in c57bb8ff: `600_api_reference_or_public_interface.md` (21 → 26 kinds, the DELETE and resume rows, the CLI table), `90_export_import.md`, `130_data_architecture_and_persistence.md`, `03_rest_client_python.md`, `04_rest_client_typescript.md`, `100_upgrading.md`, `01_overview.md` and the root `CLAUDE.md` services line; the export temp file name is `.export-<uuid>.jsonl.tmp` with a UUID separate from the job id, now stated that way. S52 and S53 are stated in `90_export_import.md` lines 157-160 and match `is_ingesting_cancel_leftover`. Left alone: the comment at `archon_search/types.py:93` (`# .export-<job_id>.jsonl.tmp path`) still names the job id wrongly; it is a code comment outside the docs sweep.

### Review caveat

The per-phase reviews (ReviewPhase1 to ReviewPhase5) ran inline in agents that had no subagent tool, so they were **not independent**: the da-review, clean-code, brooks and open-code-review checks were applied by the same agent that read the code, not by separate reviewers. They found and fixed, among others, a `Path.exists()` that could raise past the `ServiceError` contract (now `os.path.isfile`, commit 8a170693) and stale review dates and wording (26929bda). Minor items left open: terminal-status sets are still duplicated in `jobs_service._TERMINAL`, `jobs/store.py` and `routes_jobs.py`; markdownlint style findings of kinds that already exist across the repo; `ocr` findings in `export_archive.py` code that predates this feature (non-atomic final-path publish with `O_TRUNC`, a path reopened between validation and ingest, a blocking `getmembers` scan).

### T-9 — full-suite run (2026-12-17)

`uv run pytest` (default addopts, `-n 8`): **18079 passed, 23 skipped in 190.39 s, coverage 96.79 %** (gate 85 %), no warnings in the log. `uvx ruff@0.17.3 check .`: all checks passed. No test failed, so none was fixed. T-9's own edits: the stale class docstring of `JobsService` ("Reads and resumes jobs", now "Reads, resumes and cancels jobs"), roadmap S6 ticked with its three links, `learnings.md` counters bumped (no new entry: nothing genuinely new beyond existing entries; the file stays at 29 lines, none over 255 characters), plan and tasks `status` set to `done`. The remaining items of the plan's *Documentation update* list were checked and are done: AGENTS.md (lines 65, 80, 82), README.md (line 231 and the 27 total), ADR 20 amendment, 110, 120, 130, 140, 200, 520, 530, 600, 990 (S6 row), the user manual, developer and operator guides, `tests/CLAUDE.md` (lines 68-71), `BREAKING.md` and the index, and the C5 `.tsp` and `.openapi.yaml` in `tsp_contract/`.

### Acceptance fact-check

| # | Criterion | Result | Evidence |
|---|-----------|--------|----------|
| 1 | One `FAILED` job per interface resumes to the same body, `QUEUED`; likewise cancel; a second resume answers the not-`FAILED` conflict | PASS | `tests/integration/test_jobs_resume_cancel_four_interface_parity.py` `test_resume_returns_one_body_on_rest_mcp_and_cli_json` (:215) and `test_cancel_returns_one_body_on_rest_mcp_and_cli_json_for_pending_running_and_queued` (:259); smoke `test_e2e_cli_jobs_resume_json_equals_rest_and_mcp_for_one_failed_job_each`; second resume: `JobsService.resume` raises `_not_failed` after the compare-and-set miss (`jobs_service.py:127-154`), `tests/services/test_jobs_service.py::test_second_resume_sees_queued_after_a_compare_and_set_miss` (:546) |
| 2 | Another namespace's job is "not found" on all three with the same text; unfinished sync and description conflict on all three; a resumed `QUEUED` job cancels to `CANCELLED` on all three | PASS | `_get_scoped` (`jobs_service.py:182-186`); `tests/integration/test_jobs_resume_cancel_real_app.py::test_foreign_and_unknown_ids_answer_identically_for_resume_and_cancel` (:252), `...::test_resume_then_cancel_with_a_paused_scheduler_ends_cancelled_and_a_later_resume_names_cancelled` (:335); four-interface `test_unfinished_sync_description_migration_rebuild_reindex_cancel_answers_one_conflict_text_on_all_three` (:305); `tests/integration/test_cli_jobs_real_app.py::test_cli_resume_then_cancel_ends_cancelled` (:630) |
| 3 | A running or cancelling migration cancel is refused with `a running migration cannot be cancelled; it cannot stop safely` on all three; a `QUEUED` one ends `CANCELLED`; unfinished rebuild and reindex refused with their own texts | PASS | `NOT_CANCELLABLE_WHILE` (`jobs/model.py:78`), texts at `services/service_error.py:78-83`; `tests/services/test_jobs_service.py::test_cancel_running_and_cancelling_migration_is_refused_but_queued_is_cancelled` (:790) and `...community_rebuild_and_metadata_reindex_refused_each_with_its_own_text_in_each_status` (:815); `test_running_migration_and_unfinished_rebuild_and_reindex_are_refused_and_nothing_is_written` (real app, :404); the four-interface test above; T-6 manual run |
| 4 | A resumed export, after an ordinary failure or a restart, holds each document once; a failed export always resumes; source-missing is for imports only | PASS | `ExportArchiveWriter` opens its temp file with `os.O_TRUNC` (`jobs/export_archive.py:247`); `JobsService.resume` checks the archive for `ImportJob` only (`jobs_service.py:145`); `tests/test_export_archive.py::...test_writer_over_a_stale_tmp_file_starts_empty` (:144), `tests/test_export_worker.py::test_export_task_over_a_stale_tmp_file_exports_each_document_once` (:286) and `...after_an_ordinary_failure_then_resume_exports_each_document_once` (:315); T-6 manual restart audit (20 000 lines, 20 000 unique ids) |
| 5 | Every resume error on REST is `{"detail": text}`; the not-`FAILED` text names the current status | PASS | `_error_response` returns `JSONResponse({"detail": error.detail}, ...)` for every kind (`server/routes_jobs.py:962-972`); `tests/server/test_routes_jobs_service_adapter.py::test_resume_error_bodies_have_no_error_reason_current_status_keys` (:372); `test_resume_every_non_failed_status_names_the_status_and_leaves_the_job_unchanged` (`tests/services/test_jobs_service.py:481`); smoke `test_e2e_rest_resume_errors_are_detail_bodies` |
| 6 | `jobs cancel` on a finished job exits 0 and prints `Job <id> already <STATUS>.` then the detail for `DONE`, `FAILED`, `FAILED_EXPIRED`, the detail alone for `CANCELLED`; never prompts | PASS | `cli/jobs_cmd.py:452-479` (no prompt call in the module; the `already` line at :479); `tests/cli/test_jobs_cancel.py` `test_cancel_prints_the_already_line_first_for_done_failed_and_failed_expired` (:70), `test_cancel_prints_the_detail_alone_for_running_queued_cancelled_and_cancelling` (:57), `test_cancel_never_prompts` (:91); smoke `test_e2e_cli_jobs_cancel_of_a_done_export_prints_already_done_exit_0_and_repeat_cancel_has_no_already_line` (:632); T-5 pty run |
| 7 | Tool count 27 (23 without a key store) everywhere stated; BREAKING records tools, commands and the four REST changes; parity marks S6 covered on all three with no pending waiver and no field waiver; default suite, ruff and the 85 % gate pass | PASS | `tests/test_readme_contract.py:48-55` (27 total), `tests/integration/test_mcp_slice1_be3.py::test_mcp_tools_list_returns_27_with_a_key_store` (:100), `tests/integration/test_lcd_be32_mcp_description_tools.py::test_mcp_tools_list_returns_27_with_a_key_store_and_23_without` (:37), `tests/test_mcp_tool_count_docs.py`; `BREAKING.md:11,27,43` with NR-110..112, `tests/test_removed_engine_repo_guard.py::test_breaking_md_headings_have_index_rows` (:348); registry row `tests/parity/registry.py:149-174`, `tests/parity/test_parity.py::test_registry_s6_row_has_no_pending_waiver_and_claims_both_cli_commands` (:642), `JOBS_RESUME_SURFACES` and `JOBS_CANCEL_SURFACES` (`tests/parity/field_parity.py:464,474`), `tests/parity/test_field_parity.py::test_resume_and_cancel_field_parity_on_the_real_tree` (:1242); this run: 18079 passed, 23 skipped, 96.79 % coverage, ruff clean |
| 8 | A store write failure leaves the job unchanged and answers `internal error` on every interface, the cause only in the log | PASS | `logger.exception` then `ServiceError(JOB_STORE_WRITE_FAILED)` from the exception (`jobs_service.py:149-151`, `:177-179`), fixed text `REST_INTERNAL_ERROR_DETAIL` (`service_error.py:210`); `tests/services/test_jobs_service.py::test_resume_write_failure_keeps_status_logs_once_and_raises_the_fixed_text` (:570) and `test_cancel_write_failure_keeps_status_logs_once_and_raises_the_fixed_text` (:915); `tests/integration/test_jobs_resume_cancel_service_real_app.py::test_store_write_failure_answers_internal_error_on_rest_and_mcp_with_the_job_unchanged` (:177) |
| 9 | Resume and cancel enqueue no telemetry | PASS | `jobs_service.py` imports no telemetry module (module docstring line 7: records no telemetry; the adapter-thinness scan keeps it that way); `tests/integration/test_jobs_resume_cancel_service_real_app.py::test_telemetry_enabled_enqueues_nothing_for_resume_or_cancel` (:220) |
