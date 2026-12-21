---
feature: Keys (create, list, revoke, rotate) on one shared service across REST, MCP and CLI
plan: 07_keys-team-plan.md
status: done           # draft → in-progress → done
---

# 07-KEYS · Keys (create, list, revoke, rotate) on one shared service across REST, MCP and CLI — Task Breakdown

**Story Points:** 20 — estimated 2026-12-19 with /estimate (calculated from 151.5 h); the plan and the brief hold 8, sized before the task hours existed, and the estimate record under `.harness-goodies/estimations/` holds the latest figure

**How to read this file**

- This is the **order view** for `07_keys-team-plan.md` — every task is a single-role checkbox in execution order, opening with a dependency graph.
- **Phases are vertical slices**, one per outcome: Phase 1 an agent or API client revokes a key, the old token is refused on the next request and the current default key cannot be revoked (the walking skeleton: it carries the five new error kinds, the service, the default-key guard, the builders, the revoke render and both revoke adapters), Phase 2 the same clients create and list keys with one set of fields and fixed texts, Phase 3 an admin rotates the default key and all four operations run on one service, Phase 4 an operator issues an admin key from the CLI and lists it, Phase 5 an operator revokes and rotates from the CLI and the rule is proven the same on all three interfaces and on a real server, Phase 6 the Close-out phase. No separate "integrate" phase. Sliced with the `vertical-slicer` skill (behaviour-first order, four-part verticality test and smell check applied). Honest limits: (a) the plan's *Data* section is skipped (no schema, no migration), so the skeleton carries no data foundation; (b) the five kinds, the closed-set pins and every REST error table are one atomic change (BE-2), so Phase 1 is heavy; (c) Phases 4 and 5 serve the same intended user (the operator at a terminal) and split on outcome (issue and list, then revoke and rotate), not on layer, because `key_cmd.py` is one module and the old tests patch `httpx.Client` per command.
- Each task carries the **role tag at the end of its title line**, then sub-bullets: **layer · estimate** (decimal hours), **needs · completes**, and a **Tests** block. **needs** = predecessor tasks; **completes** = the scenario `S#` or contract `C#` (from the plan) it makes true or realises. A scenario that spans slices or interfaces is listed by every task that makes part of it true.
- **Tests** are tagged by level. **Unit and integration tests belong to the implementing dev** (test-first); **e2e and manual tests are the tester's tasks**. Kickoff and close-out write no tests. A test that already exists and must stay green is marked `(existing)`; `(existing, rewritten)` marks a test whose assertion, name, import or patch target changes with the task. A `#manual_test` carries a companion `#e2e_test` in its task unless it is annotated `(non-automatable: <reason>)`.
- IDs (`BE-#`/`FE-#`/`T-#`/`K#`) are this file's traceability thread; `S#`/`C#`/`Q#` are defined in the plan. New open questions continue the plan's numbering (Q24 onward) and are listed at the end.
- The **Frontend** role is the CLI (Presentation); there is no browser UI. Every server-side layer is **Backend**.
- **Plain terms:** *service* = `KeysService`; *the five kinds* = `key_forbidden`, `key_not_found`, `key_conflict`, `key_store_unreadable`, `key_operation_failed` (C2); *the guard* = the refusal to revoke the current default key's record (C3); *characterization test* = a test written against the old REST handler before it is replaced; *cutover* = the change that turns the new behaviour on and deletes the old; *the smoke lane* = `tests/smoke/`, a real `archon-search serve` process, local only.
- **Test-run rule (root `CLAUDE.md` / `tests/CLAUDE.md`):** read [learnings.md](../../../learnings.md) in full before the first task and apply it; before any pytest run check that no pytest worker is alive; one pytest run at a time; `-n 8` is the default, never `-n auto`; iterate with `--no-cov`; never run pytest on a `tests/eval/corpus` path. The smoke lane is `uv run pytest tests/smoke/ --no-cov`, local only.
- **Ordering rules from the code (not the plan's prose):** (1) a new `ServiceErrorKind` member without a row in all five existing `assert_never` tables (`routes_search`, `routes_search_with_context`, `routes_explain`, `routes_route`, `routes_jobs`) leaves `assert_never(kind)` reachable at run time for that kind and fails the `_ERROR_TABLE` `set(ServiceErrorKind)` pins and the closed-set pins, so the kinds are one change (BE-2); (2) the kinds (BE-2) land before the service (BE-3), the service before the guard (BE-4), the guard before the REST and MCP revoke adapters (BE-5, BE-7); (3) `test_no_wire_str_exc.py` allowlist entries must still match: each entry is removed in the same change that removes its `str(exc)` site (BE-10: the `routes_keys.py` `create_key` and `list_keys` entries; BE-11: the `mcp.py` `create_key` entries; BE-14: the `routes_keys.py` `rotate_key` entry; BE-15: the `mcp.py` `rotate_key` entries); (4) the `httpx.Client` patches of the old key CLI tests break the moment a command moves to module-level calls, so each command's tests move in the task that moves the command (FE-2, FE-4); (5) a live registry surface without a claim is `UNCLAIMED_SURFACE`: the registry already claims all twelve S7 surfaces, so only the `service_method` set and the waiver reason change (BE-16); (6) both OpenAPI snapshots change as soon as one key route declares its error statuses, so BE-6 declares them on all four routes at once and regenerates both snapshots once.
- **Atomic groups (land together):** BE-2 (kinds, five tables, pins); BE-10 (REST create and list cutover with its allowlist entries and the importer updates); BE-14 (REST rotate cutover with its allowlist entry and the removal of the last duplicated texts); BE-11 and BE-15 (MCP cutovers with their allowlist entries). Edit-collision note (merge-conflict risk only, no `needs` edge): `routes_keys.py` (BE-5, BE-10, BE-14); `server/mcp.py` (BE-7, BE-11, BE-15); `server/schemas.py` (BE-5, BE-10, BE-14); `tests/test_no_wire_str_exc.py` (BE-10, BE-11, BE-14, BE-15); `cli/key_cmd.py` (FE-2, FE-4); `tests/integration/test_cli_keys_real_app.py` (FE-3, FE-5); `tests/integration/test_keys_revocation_e2e.py` (T-1, T-2, T-4, T-5); `tests/smoke/test_keys.py` (T-3, T-6); `tests/parity/registry.py` (BE-16 only).
- **Rule:** edit your own tasks freely.

---

## References

- **Plan:** [07_keys-team-plan.md](./07_keys-team-plan.md) — the full team plan (contracts, scenarios, architecture, allocation). **Always read the plan before you start planning the next task** — it holds the context this file only cites (`S#`/`C#`/`Q#`).
- **Brief:** [07_keys-brief.md](./07_keys-brief.md) — the source feature brief behind the plan.
- **Precedent:** [06_job_resume_and_cancel-tasks.md](./06_job_resume_and_cancel-tasks.md) — the S6 task breakdown whose decomposition, atomic groups and close-out split this file reuses.

---

## Task Breakdown

Single-role tasks in execution order, grouped into **vertical slices**.

### Dependency graph

The edges into the close-out task T-10 are reduced to its terminal predecessors; T-10 needs every task.

```mermaid
flowchart LR
  K1([K1 · align])
  subgraph P1["Phase 1 · Revoke a key, default key refused"]
    BE1["BE-1 characterization"]
    BE2["BE-2 five kinds + tables"]
    BE3["BE-3 service + revoke"]
    BE4["BE-4 default-key guard"]
    BE5["BE-5 builders + REST revoke"]
    BE6["BE-6 OpenAPI errors + snapshots"]
    BE7["BE-7 MCP revoke_key"]
    BE8["BE-8 real-app revoke integration"]
    T1["T-1 revocation e2e REST + MCP"]
  end
  subgraph P2["Phase 2 · Create and list"]
    BE9["BE-9 create + list service"]
    BE10["BE-10 REST create + list"]
    BE11["BE-11 MCP create_key + list_keys"]
    BE12["BE-12 real-app create + list"]
  end
  subgraph P3["Phase 3 · Rotate, one service"]
    BE13["BE-13 rotate service"]
    BE14["BE-14 REST rotate"]
    BE15["BE-15 MCP rotate_key"]
    BE16["BE-16 thinness + registry"]
    BE17["BE-17 real-app rotate"]
    T2["T-2 admin key lifecycle e2e"]
  end
  subgraph P4["Phase 4 · Admin key from the CLI"]
    FE1["FE-1 bridge use_env_key"]
    FE2["FE-2 key create + list CLI"]
    FE3["FE-3 create + list via bridge"]
    T3["T-3 smoke module + admin leg"]
  end
  subgraph P5["Phase 5 · Revoke and rotate from the CLI"]
    FE4["FE-4 key revoke + rotate CLI"]
    FE5["FE-5 revoke + rotate via bridge"]
    BE18["BE-18 field parity"]
    T4["T-4 CLI revoke matrix e2e"]
    T5["T-5 default-key refusal e2e"]
    T6["T-6 smoke revoke + rotate"]
    T7["T-7 manual real agent"]
  end
  subgraph P6["Phase 6 · Close-out"]
    BE19["BE-19 BREAKING + index"]
    BE20["BE-20 docs A"]
    BE21["BE-21 docs B"]
    BE22["BE-22 C5 contract check"]
    T8["T-8 smoke floor"]
    T9["T-9 manual doc review"]
  end
  T10([T-10 · close-out & acceptance])

  BE5 --> BE6
  BE6 --> BE10
  FE1 --> T3
  K1 --> BE1 & BE2 & FE1 & FE2
  BE2 --> BE3
  BE3 --> BE4
  BE1 --> BE5
  BE2 --> BE5
  BE4 --> BE5
  BE5 --> BE7
  BE1 --> BE8
  BE5 --> BE8
  BE7 --> BE8
  BE5 --> T1
  BE7 --> T1
  BE2 --> BE9
  BE3 --> BE9
  BE5 --> BE10
  BE9 --> BE10
  BE7 --> BE11
  BE9 --> BE11
  BE8 --> BE12
  BE10 --> BE12
  BE11 --> BE12
  BE4 --> BE13
  BE9 --> BE13
  BE10 --> BE14
  BE13 --> BE14
  BE11 --> BE15
  BE13 --> BE15
  BE14 --> BE16
  BE15 --> BE16
  BE12 --> BE17
  BE14 --> BE17
  BE15 --> BE17
  BE10 --> T2
  BE11 --> T2
  BE14 --> T2
  BE15 --> T2
  T1 --> T2
  FE1 --> FE3
  FE2 --> FE3
  FE2 --> T3
  BE10 --> T3
  FE2 --> FE4
  FE1 --> FE5
  FE3 --> FE5
  FE4 --> FE5
  BE5 --> FE5
  BE14 --> FE5
  FE4 --> BE18
  BE16 --> BE18
  FE1 --> T4
  FE4 --> T4
  T1 --> T4
  FE5 --> T5
  BE8 --> T5
  BE15 --> T5
  T3 --> T6
  FE4 --> T6
  BE15 --> T6
  T6 --> T7
  FE4 --> T7
  BE14 --> BE19
  BE15 --> BE19
  BE16 --> BE19
  FE4 --> BE19
  BE18 --> BE20
  BE19 --> BE20
  BE20 --> BE21
  FE4 --> BE21
  BE14 --> BE22
  T6 --> T8
  BE19 --> T9
  BE20 --> T9
  BE21 --> T9
  BE22 --> T9
  BE17 --> T10
  T2 --> T10
  FE5 --> T10
  T4 --> T10
  T5 --> T10
  T7 --> T10
  T8 --> T10
  T9 --> T10
```

### Phase 0 · Kickoff *(prerequisite; the one cross-cutting step)*

- [x] **K1** — Agree the Contracts C1–C10 and the Scenarios with the team, read [learnings.md](../../../learnings.md) in full, and read the implementer-decides questions Q24–Q28 below (no owner decision needed; each carries its default) #team
    - — · 1.0h
    - completes C1, C2, C3, C4, C5, C6, C7, C8, C9, C10
    - Tests

### Phase 1 · An agent or API client revokes a key, the old token is refused on the next request, and the current default key cannot be revoked *(the walking skeleton: the thinnest end-to-end path through the entities, the service and both server adapters; it carries the five kinds, the guard and the builders)*

- [x] **BE-1** — Pin the REST behaviour that stays with characterization tests before any handler changes, in a new `tests/test_routes_keys_characterization.py` (mirrors `tests/test_routes_jobs_characterization.py`): the four routes' statuses, bodies and field names, the `404` texts, the `403` texts, the rotate `409` and `403`, and a `keys.json` written before the `admin` field #backend-role
    - Interface Adapter · 3.0h
    - needs K1 · completes S45, S48
    - Tests
        - #integration_test — `test_post_keys_201_body_fields_and_token_only_in_the_create_answer` — id, token, namespace, label, created_at, expires_at, status, admin; the list never carries a token (S45)
        - #integration_test — `test_get_keys_default_filter_hidden_revoked_count_and_toml_token_with_null_id` — status `active` by default, count scoped to the namespace (S45)
        - #integration_test — `test_delete_key_200_idempotent_and_404_for_unknown_and_foreign_ids` — the existing `Key not found: '<id>'` text and the TOML hint for `null` (S45)
        - #integration_test — `test_rotate_200_body_the_403_for_a_non_admin_and_409_with_the_env_key_set` — success under `delenv` (S45)
        - #integration_test — `test_keys_json_without_the_admin_field_parses_as_today_and_a_read_never_rewrites_it` — a managed key in the default namespace resolves to admin; file bytes and mtime unchanged after a list (S48)
- [x] **BE-2** — Add the five `ServiceErrorKind` members (26 → 31) with their codes, statuses and caller or fixed texts of C2 and the one new `CONFLICT_CODE` in [service_error.py](../../../archon_search/services/service_error.py); add one row per kind to the five existing `assert_never` tables (`routes_search.py`, `routes_search_with_context.py`, `routes_explain.py`, `routes_route.py`, `routes_jobs.py`: each puts the foreign kinds in its one `500` row); update the closed-set pins — **atomic**, because a member without a row in every table leaves `assert_never(kind)` reachable and fails the table pins #backend-role
    - Use Case · 6.0h
    - needs K1 · completes C2, S51
    - Tests
        - #unit_test — `test_kind_set_is_the_closed_plan_set` (existing, rewritten) — the closed set is 31 members, in `tests/services/test_service_error.py`
        - #unit_test — `test_fixed_detail_kinds_refuse_a_caller_supplied_detail` and `test_supplied_detail_kinds_carry_the_callers_built_text_and_need_one` (existing, rewritten) — `key_store_unreadable` is fixed text; `key_forbidden`, `key_not_found`, `key_conflict` and `key_operation_failed` join `_SUPPLIED_DETAIL_KINDS` and need a caller text
        - #unit_test — `test_every_kind_has_a_code_and_a_telemetry_decision` (existing, rewritten) — codes `forbidden`, `not_found`, `conflict`, `internal_error`, `internal_error` and no telemetry row for the five
        - #integration_test — the five `_ERROR_TABLE` pins in `tests/server/test_routes_search_service_adapter.py`, `test_routes_search_with_context.py`, `test_routes_explain_service_adapter.py`, `test_routes_route_service_adapter.py` and `test_routes_jobs_service_adapter.py` (existing, rewritten) — `set(row[0]) == set(ServiceErrorKind)` with the five new rows in the `500` row
- [x] **BE-3** — Add the new `services/keys_command.py` with `KeysRevokeCommand` and its outcome, and the new `services/keys_service.py` with `KeysService` (constructor of C4: the one `KeyStore`, the default grace, `read_current_token`, `peek_current_token`, `publish_new_token`) and `KeysService.revoke`: the literal `null` hint (`TOML_KEY_HINT_DETAIL`), `caller_may_revoke`, `KeyError` → `key_not_found` (`key_not_found_detail`), `KeyStoreUnreadableError`, any other exception → `key_operation_failed` with the new `REVOKE_KEY_FAILED_DETAIL` logged with its traceback; the guard is added in BE-4 #backend-role
    - Use Case · 5.0h
    - needs BE-2 · completes C1, S14, S15, S16, S17, S34, S53
    - Tests
        - #unit_test — `test_revoke_active_key_returns_the_outcome_and_a_second_revoke_writes_nothing` (S14)
        - #unit_test — `test_revoke_unknown_and_non_string_ids_are_not_found_with_the_id_text` (S15)
        - #unit_test — `test_revoke_literal_null_answers_the_toml_hint` (S16)
        - #unit_test — `test_non_admin_revoking_a_foreign_namespace_or_an_admin_key_is_not_found_and_writes_nothing` — the same text as an unknown id (S17)
        - #unit_test — `test_revoke_unreadable_store_answers_the_fixed_text_never_the_exception_text` (S34 revoke leg)
        - #unit_test — `test_revoke_unexpected_failure_answers_revoke_key_failed_detail_with_the_cause_only_in_the_log` — the injected exception text holds a path; the response does not (S53)
        - #integration_test — `test_layer_import_boundary` (existing) — `services/keys_service.py` imports no `fastapi`, `starlette`, `fastmcp`, `click`, `httpx`, `uvicorn`, `server` or `cli`
- [x] **BE-4** — Add the default-key guard to `KeysService.revoke` inside `key_store.rotation_lock` (lock order: rotation lock, then the store's lock): the record has an id, is active and its `token_hash` equals `hash_token` of the token from `peek_current_token` (constant-time compare; `None` skips the guard; a revoked record is never guarded); refuse with `key_conflict` and `DEFAULT_KEY_REVOKE_REFUSED_DETAIL` or, when `ARCHON_SEARCH_API_KEY` is set at call time, `DEFAULT_KEY_REVOKE_REFUSED_ENV_DETAIL` (both live in `services/keys_service.py`, C2 and C3) #backend-role
    - Use Case · 4.0h
    - needs BE-3 · completes C3, S20, S52
    - Tests
        - #unit_test — `test_guard_refuses_the_current_default_records_revoke_and_writes_nothing` — fixed text pointing to `key rotate` (S19 service leg)
        - #unit_test — `test_guard_with_the_env_variable_set_answers_the_second_text` — unset the variable, restart, then `key rotate` (S52)
        - #unit_test — `test_guard_leaves_old_in_grace_revoked_and_record_less_keys_alone` — an old default record in a grace period stays revocable, a revoked record stays idempotent (S20)
        - #unit_test — `test_peek_none_skips_the_guard_and_the_revoke_goes_on` (C3)
        - #unit_test — `test_guard_reads_through_peek_current_token_never_the_rotation_reader` — the read callable is not called (C3)
        - #integration_test — `test_revoke_of_a_rotated_default_record_is_refused_and_an_env_set_variant_answers_the_second_text` — a real `KeyStore`, a setup rotation through `rotate_and_persist_default_key` with grace 0 under `delenv`, then the variable set again (S52)
- [x] **BE-5** — Add `build_keys_service` and `build_keys_service_from_state` to [container.py](../../../archon_search/services/container.py) (C4: REST builds the callables over `request.app.state.api_key`, a stand-alone MCP app falls back to the files, and `peek_current_token` wraps `load_key()`), `render_key_revoke_outcome` to [schemas.py](../../../archon_search/server/schemas.py), and turn `revoke_key` in [routes_keys.py](../../../archon_search/server/routes_keys.py) into an adapter with one `_error_response` table closed with `assert_never` over the 31 kinds (the five key kinds to `403`, `404`, `409`, `500`, `500`, the foreign kinds to one `500` row) #backend-role
    - Interface Adapter · 5.0h
    - needs BE-1, BE-2, BE-4 · completes C4, C8, S51
    - Tests
        - #unit_test — `test_render_key_revoke_outcome_builds_the_revoke_model` — id and status `revoked` (C8)
        - #unit_test — `test_build_keys_service_from_state_wires_the_store_the_grace_and_the_three_callables` — in `tests/services/test_container.py`; no `config` means grace `0` (C4)
        - #integration_test — `test_revoke_error_rows_per_kind_and_the_exhaustive_table` — a new `tests/server/test_routes_keys_service_adapter.py` pins the keys `_ERROR_TABLE` over all 31 kinds, `403`, `404`, `409`, `500`, `500` for the key kinds (S51)
        - #integration_test — `test_every_server_module_closed_with_assert_never_is_one_of_five` (existing, rewritten) — six modules, `routes_keys` added deliberately, in `tests/server/test_routes_jobs_service_adapter.py`
        - #integration_test — `test_delete_of_the_current_default_keys_record_answers_409_with_the_fixed_text` (S19 REST leg)
        - #integration_test — `test_openapi_snapshots_regenerated_match` and `test_both_openapi_snapshots_match` (existing) — still green: this task declares no response in OpenAPI
        - #integration_test — the BE-1 characterization tests (existing) — still green: the revoke answer for an ordinary key is unchanged and the new `409` is not in them
- [x] **BE-6** — Declare the error statuses of the unified table (`403`, `404`, `409`, `422`, `500`) on all four routes in [routes_keys.py](../../../archon_search/server/routes_keys.py) and regenerate both OpenAPI snapshots **once** (`tests/server/openapi_snapshot.json`, `tests/contract/openapi_snapshot.json`), checking the diff against the C5 deltas; later REST cutovers must leave the snapshots unchanged #backend-role
    - Interface Adapter · 3.0h
    - needs BE-5 · completes C5, S45
    - Tests
        - #integration_test — `test_openapi_snapshots_regenerated_match` and `test_both_openapi_snapshots_match` (existing, rewritten) — both documents differ from today only by the declared key error statuses and the new `409` on `DELETE`
        - #integration_test — `test_key_routes_declare_their_error_statuses_in_openapi` — `DELETE /keys/{key_id}` declares `409`, all four routes declare `403` or `404` as the table maps them
- [x] **BE-7** — Rewrite the MCP `revoke_key` tool in [mcp.py](../../../archon_search/server/mcp.py) as an adapter: identity first from `_get_request_identity()`, one lazy service, `ServiceError` → `{error, code}` with no per-kind branch, the render inside `except ValidationError` with the fixed text `revoke_key response failed schema validation` (one constant, code `schema_validation_error`, logged); the tool keeps its name, its argument and its registration only with a key store #backend-role
    - Interface Adapter · 4.0h
    - needs BE-5 · completes C6, S36, S38, S47
    - Tests
        - #unit_test — `test_revoke_key_without_identity_fails_closed_and_builds_no_service` (S38)
        - #unit_test — `test_revoke_key_maps_not_found_conflict_and_internal_error_without_a_per_kind_branch` — codes `not_found`, `conflict`, `internal_error` (C6)
        - #unit_test — `test_revoke_key_failed_render_answers_the_fixed_text_with_schema_validation_error_and_logs` (S36)
        - #unit_test — `test_revoke_key_render_failure_log_line_holds_no_token_or_hash` (S47)
        - #integration_test — `test_revoke_key_write_failure_does_not_echo_key_file_path` in `tests/server/test_no_internal_error_leak_mcp.py` (existing, rewritten) — the answer is `REVOKE_KEY_FAILED_DETAIL`, no longer `INTERNAL_ERROR_DETAIL`; the path stays out of the response and in the log
        - #integration_test — `test_mcp_tools_list_returns_27_with_a_key_store_and_23_without` in `tests/integration/test_lcd_be32_mcp_description_tools.py` (existing) — tool names and count unchanged
- [x] **BE-8** — Prove revoke on a real app and store over REST and MCP, one key per interface: the same body, the same refusal and not-found texts, nothing written on refusals, the revoke through a second `KeyStore` instance on the same `keys.json` rejected on the very next request (new `tests/integration/test_keys_revoke_real_app.py`, `make_real_app`) #backend-role
    - Framework & Driver · 5.0h
    - needs BE-1, BE-5, BE-7 · completes C10, S14, S15, S16, S17, S27, S34, S52, S53
    - Tests
        - #integration_test — `test_revoke_returns_one_body_on_rest_and_mcp_and_a_repeat_succeeds_with_no_write` (S14)
        - #integration_test — `test_unknown_null_and_foreign_ids_answer_the_same_texts_on_rest_and_mcp` — nothing written (S15, S16, S17)
        - #integration_test — `test_revoke_through_a_second_keystore_instance_is_rejected_on_the_very_next_request` — the middleware's cache is warmed first by one authenticated request, no sleep (S27)
        - #integration_test — `test_revoking_the_default_record_after_a_rotation_is_refused_on_rest_and_mcp_with_the_env_variant_when_set` — `delenv` for the setup rotation, the variable set again for the second text (S52)
        - #integration_test — `test_unreadable_keys_json_revoke_answers_the_fixed_text_on_rest_and_mcp` (S34)
        - #integration_test — `test_unexpected_revoke_failure_answers_the_fixed_500_text_on_rest_and_mcp_and_leaks_no_path` (S53)
- [x] **T-1** — Prove the revocation rule in-process through REST and the MCP tool on the real app: revoke, then call REST and `/mcp` with the old token, an MCP session opened before the revoke, and a key revoking itself (new `tests/integration/test_keys_revocation_e2e.py`; the in-process `_mcp_initialize` and `_mcp_call_tool` helpers of `tests/integration/test_mcp_smoke_t1.py`) #tester-role
    - — · 4.0h
    - needs BE-5, BE-7 · completes C10, S18, S22, S23, S25
    - Tests
        - #e2e_test — `test_e2e_revoke_through_rest_then_the_old_token_is_401_on_rest_and_mcp` (S22)
        - #e2e_test — `test_e2e_revoke_through_the_mcp_tool_then_the_old_token_is_401_on_rest_and_mcp` (S23)
        - #e2e_test — `test_e2e_an_mcp_session_opened_before_the_revoke_answers_401_on_its_next_request` — the same session id with the old token; the session-to-credential binding is unchanged (S25)
        - #e2e_test — `test_e2e_a_key_revokes_itself_and_its_next_request_is_401` — a managed key that is not the default key (S18)

### Phase 2 · An agent or API client creates a key and lists keys, and REST and MCP answer the same fields and the same texts *(MCP dates become ISO 8601, responses become schema-validated, invalid input answers one fixed text)*

- [x] **BE-9** — Add `KeysCreateCommand` and `KeysListCommand` with their normalisers and validators (`INVALID_STATUS_DETAIL`, `INVALID_EXPIRES_AT_DETAIL`, `INVALID_NAMESPACE_DETAIL` in `services/keys_command.py`), the outcomes, and `KeysService.create` and `KeysService.list` in the C1 order (authorization, namespace validity, `expires_at` parse and timezone check, store call; status validity, listing authorization, the manageable-keys filter, the hidden-revoked count); move `CREATE_KEY_FAILED_DETAIL` from [mcp.py](../../../archon_search/server/mcp.py) to `services/keys_service.py` and migrate its importers (`tests/server/test_no_internal_error_leak_mcp.py` and every other importer: grep first, Q27) #backend-role
    - Use Case · 7.0h
    - needs BE-2, BE-3 · completes C1, C2, S5, S6, S7, S8, S9, S10, S11, S12, S13, S34, S53
    - Tests
        - #unit_test — `test_create_non_admin_asking_admin_is_key_forbidden_with_the_admin_grant_text_and_writes_nothing` (S5)
        - #unit_test — `test_create_foreign_namespace_non_admin_is_forbidden_before_the_namespace_is_validated` — a bad namespace from a non-admin is `403`, never `422` (S6)
        - #unit_test — `test_create_invalid_namespace_is_the_fixed_validation_text_that_does_not_quote_the_name` (S7)
        - #unit_test — `test_create_unparsable_or_naive_expires_at_is_the_fixed_text_after_authorization` — a non-admin asking `admin: true` with a bad value gets the `403` first (S8)
        - #unit_test — `test_create_past_expires_at_is_accepted_and_the_key_is_never_active` (S9)
        - #unit_test — `test_list_default_shows_active_keys_toml_null_id_and_the_namespace_scoped_hidden_revoked_count` (S10)
        - #unit_test — `test_list_revoked_and_all_have_no_hidden_count_and_an_unknown_status_is_the_validation_outcome` (S11)
        - #unit_test — `test_list_non_admin_sees_own_non_admin_keys_foreign_namespace_is_forbidden_admin_sees_all` (S12)
        - #unit_test — `test_list_of_an_unreadable_keys_json_is_the_empty_list_while_create_fails_closed` — `KEY_STORE_UNREADABLE_DETAIL` on create (S13, S34 create leg)
        - #unit_test — `test_create_unexpected_failure_answers_create_key_failed_detail_with_the_cause_only_in_the_log` (S53 create leg)
        - #unit_test — `test_commands_are_frozen_and_the_validators_never_echo_input` (C2)
- [x] **BE-10** — Add `render_key_create_outcome` and `render_key_list_outcome` to [schemas.py](../../../archon_search/server/schemas.py) and turn `create_key` and `list_keys` in [routes_keys.py](../../../archon_search/server/routes_keys.py) into adapters over the one `_error_response` table; delete `_key_record_to_response` and the duplicated texts; remove the `create_key` and `list_keys` entries from the allowlist in [test_no_wire_str_exc.py](../../../tests/test_no_wire_str_exc.py) (they must still match, so it is the same change); update the tests that pin the quoted-namespace message — **atomic** #backend-role
    - Interface Adapter · 5.0h
    - needs BE-5, BE-6, BE-9 · completes C5, C8, S1, S7, S13, S45
    - Tests
        - #unit_test — `test_render_key_create_and_list_outcomes_build_the_models_with_iso_dates_and_the_hidden_count` (C8)
        - #integration_test — create and list rows of `tests/server/test_routes_keys_service_adapter.py` (existing from BE-5, extended) — `201` and `200`, the `403` fixed texts, the invalid-namespace `422` with the fixed text, the framework `422` for a naive `expires_at` and a bad `status`, `GET /keys` degrading to `[]` (S7, S13)
        - #integration_test — the tests pinning the old quoted-namespace `422` message (existing, rewritten) — found by grepping `tests/` for the old text; they assert the fixed text
        - #integration_test — `test_no_wire_str_exc` allowlist (existing, rewritten) — the `routes_keys.py` `create_key` and `list_keys` entries removed
        - #integration_test — the BE-1 characterization tests (existing, rewritten where a documented delta reaches a pin: the invalid-namespace `422` text) — otherwise still green; both OpenAPI snapshots stay unchanged
- [x] **BE-11** — Rewrite the MCP `create_key` and `list_keys` tools as adapters (identity first, one lazy service, `expires_at` passed raw to the service, `ServiceError` → `{error, code}`, render inside `except ValidationError` with the fixed texts `create_key response failed schema validation` and `list_keys response failed schema validation`, one constant per tool); remove the `mcp.py` entries these tools held in `test_no_wire_str_exc.py`; update `tests/test_keystore_be9.py` and the MCP leak tests to the ISO dates and fixed texts — **atomic** with its allowlist and test updates #backend-role
    - Interface Adapter · 5.0h
    - needs BE-7, BE-9 · completes C6, S8, S35, S36, S37, S38, S47
    - Tests
        - #unit_test — `test_create_and_list_without_identity_fail_closed_and_build_no_service` (S38)
        - #unit_test — `test_create_key_passes_expires_at_raw_and_a_non_admin_with_a_bad_value_gets_the_forbidden_first` (S8)
        - #unit_test — `test_create_and_list_map_forbidden_validation_error_and_internal_error_without_a_per_kind_branch` — codes `forbidden`, `validation_error`, `internal_error` (C6)
        - #unit_test — `test_failed_render_answers_the_fixed_text_per_tool_with_schema_validation_error_and_logs` (S36)
        - #unit_test — `test_create_and_list_dates_are_iso_8601_and_the_str_datetime_form_is_gone` — no `2030-01-01 00:00:00+00:00` (S35)
        - #unit_test — `test_create_and_list_render_failure_log_lines_hold_no_token_or_hash` (S47)
        - #integration_test — `test_mcp_tools_list_returns_27_with_a_key_store_and_23_without` in `tests/integration/test_lcd_be32_mcp_description_tools.py` and the key-tool registration pins (existing) — the four tools only with a key store (S37)
        - #integration_test — `tests/test_keystore_be9.py` and the MCP leak tests (existing, rewritten) — the changed dates and texts are asserted, not re-pinned
- [x] **BE-12** — Prove create and list on a real app and store over REST and MCP: the same fields, the same ISO dates, the same fixed texts, nothing written on refusals (new `tests/integration/test_keys_create_list_real_app.py`) #backend-role
    - Framework & Driver · 5.0h
    - needs BE-8, BE-10, BE-11 · completes S1, S5, S6, S7, S8, S9, S10, S11, S12, S13, S34, S35, S53
    - Tests
        - #integration_test — `test_create_returns_the_same_fields_and_iso_dates_on_rest_and_mcp_and_the_token_only_in_the_create_answer` (S1, S35)
        - #integration_test — `test_non_admin_cannot_create_an_admin_key_or_a_foreign_namespace_key_on_rest_and_mcp` — nothing written (S5, S6)
        - #integration_test — `test_invalid_namespace_is_one_fixed_validation_text_on_rest_and_mcp` (S7)
        - #integration_test — `test_naive_expires_at_is_the_fixed_text_on_mcp_and_the_framework_422_on_rest_and_a_past_one_is_accepted` (S8, S9)
        - #integration_test — `test_list_default_revoked_all_and_unknown_status_on_rest_and_mcp` (S10, S11)
        - #integration_test — `test_non_admin_list_scope_foreign_namespace_forbidden_and_unreadable_store_is_empty` (S12, S13)
        - #integration_test — `test_create_unreadable_store_and_unexpected_failure_answer_the_fixed_texts_on_rest_and_mcp` (S34, S53)

### Phase 3 · An admin rotates the default key and all four operations run on one service *(the last two adapters go thin, the guards and the registry pin it)*

- [x] **BE-13** — Add the new `BLANK_CURRENT_KEY_DETAIL` beside `BlankCurrentKeyError` in [key_manager.py](../../../archon_search/key_manager.py), `KeysRotateCommand` with the grace validator (`INVALID_GRACE_DETAIL`, built from `MAX_ROTATE_GRACE_SECONDS`) and `KeysService.rotate`: admin check, the `ARCHON_SEARCH_API_KEY` conflict (`ENV_KEY_ROTATE_CONFLICT_DETAIL`), grace resolution (argument, else the configured default, else `0` when the app has no config), `rotate_and_persist_default_key` with `key_file` from `resolve_rotation_key_file()` inside its `try`, one fixed text per failing exception, the new `ROTATE_KEY_FAILED_DETAIL`, one audit log line of ids and grace #backend-role
    - Use Case · 6.0h
    - needs BE-4, BE-9 · completes C1, C2, S21, S28, S29, S30, S31, S32, S33, S34, S47
    - Tests
        - #unit_test — `test_rotate_non_admin_is_key_forbidden_with_the_admin_required_text` (S30)
        - #unit_test — `test_rotate_with_the_env_key_set_is_the_key_conflict` — nothing rotated (S31)
        - #unit_test — `test_grace_argument_is_validated_else_the_configured_default_else_zero` — an out-of-range argument is the fixed validation text without the value (S29, S32)
        - #unit_test — `test_each_rotation_exception_answers_its_own_fixed_text_never_str_exc` — `KeyFileWriteError`, `RotationIncompleteError`, `BlankCurrentKeyError`, `KeyStoreUnreadableError`, any other exception; `delenv`, no `.search.env` written (S33, S34)
        - #unit_test — `test_one_rotation_takes_the_rotation_lock_once_and_logs_one_audit_line_without_a_token` (S33)
        - #unit_test — `test_no_log_message_or_argument_of_any_service_operation_holds_a_raw_token_or_a_hash` — success paths and injected exceptions whose text holds neither, all four operations (S47)
        - #integration_test — `test_revoke_of_the_default_record_racing_a_rotation_in_both_orders` — event hooks in `read_current_token` and `peek_current_token`, `delenv`; the second operation waits for the first and sees its result (S21)
- [x] **BE-14** — Add `render_key_rotate_outcome` to [schemas.py](../../../archon_search/server/schemas.py) and turn `rotate_key` in [routes_keys.py](../../../archon_search/server/routes_keys.py) into an adapter that keeps `require_admin_dependency` (so a non-admin gets `403` before the body is validated and a malformed JSON body still gets the framework `422`); the file ends with no `_key_record_to_response`, no duplicated text and no store or policy call; remove the `rotate_key` `str(exc)` entry from [test_no_wire_str_exc.py](../../../tests/test_no_wire_str_exc.py) in the same change — **atomic**; `FOREIGN_NAMESPACE_DETAIL` stays imported from `services/authz.py` for the `403` OpenAPI description #backend-role
    - Interface Adapter · 3.0h
    - needs BE-10, BE-13 · completes C5, C8, S30, S33, S45
    - Tests
        - #unit_test — `test_render_key_rotate_outcome_builds_the_rotate_model_with_the_old_key_fields` (C8)
        - #integration_test — rotate rows of `tests/server/test_routes_keys_service_adapter.py` (existing, extended) — `403` before the body, malformed JSON `422`, `409`, the blank-current-key `500` fixed text instead of `str(exc)`, the failed-rotation `500` fixed texts (S30, S33)
        - #integration_test — `tests/server/test_no_internal_error_leak_rest.py` (the `/keys/rotate` tests, lines 411-507), `tests/integration/test_d7_rotate_toml_corruption_e2e.py` and `tests/test_s186_keys_rotate_409_env_set.py` (existing, rewritten only where a text changed)
        - #integration_test — the BE-1 characterization tests (existing, rewritten for the blank-current-key `500` text, the one documented delta that reaches a pin) — otherwise still green; both OpenAPI snapshots unchanged by this task
- [x] **BE-15** — Rewrite the MCP `rotate_key` tool as an adapter (identity, one lazy service, no `require_admin` in the body, `ServiceError` → `{error, code}`, render with the fixed text `rotate_key response failed schema validation`); the tool answers the blank-current-key and grace texts from the service; remove its `mcp.py` `str(exc)` entries from `test_no_wire_str_exc.py` and update the MCP rotate leak tests — **atomic** #backend-role
    - Interface Adapter · 3.0h
    - needs BE-11, BE-13 · completes C6, S30, S33, S35, S36, S37, S38, S47
    - Tests
        - #unit_test — `test_rotate_key_without_identity_fails_closed_and_makes_no_service_call` (S38)
        - #unit_test — `test_rotate_key_blank_current_key_answers_blank_current_key_detail_with_internal_error_never_the_exception_text` (S33)
        - #unit_test — `test_rotate_key_env_conflict_and_non_admin_answer_conflict_and_forbidden` (S30)
        - #unit_test — `test_rotate_key_failed_render_answers_the_fixed_text_with_schema_validation_error` (S36)
        - #unit_test — `test_rotate_key_render_failure_log_line_holds_no_token_or_hash` (S47)
        - #integration_test — `tests/test_keystore_be9.py` (existing, rewritten) — the grace texts `grace_seconds must be >= 0, got -1` and `grace_seconds must be <= <max>, got <n>` (lines 491 and 508) become the fixed grace text without the value
        - #integration_test — `tests/integration/test_key_rotation_transports_e2e.py`, `tests/server/test_no_internal_error_leak_mcp.py` (existing, rewritten only where a text changed) — the tool count stays 27 and 23 (S37)
- [x] **BE-16** — Extend [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py) with a by-name keys scan of the four handlers of `routes_keys.py` and the four tool bodies (no helper-taint walk, no import ban on `services/authz`: `_get_request_identity` and `FOREIGN_NAMESPACE_DETAIL` stay allowed), re-check the layer-boundary allowlist in `tests/test_layer_import_boundary.py`, and set the S7 `service_method` set and reword the admin-toggle waiver reason in [registry.py](../../../tests/parity/registry.py) (the twelve claims stay) #backend-role
    - Framework & Driver · 4.0h
    - needs BE-14, BE-15 · completes C9, S43, S44, S51
    - Tests
        - #unit_test — `test_scan_flags_a_key_store_name_in_a_keys_handler_or_tool_body` — synthetic twins that must fail (S43)
        - #unit_test — `test_scan_flags_a_policy_function_name_in_a_keys_handler_or_tool_body` — `authorize_key_create`, `can_manage_key`, `caller_may_revoke`, `require_admin` (S43)
        - #unit_test — `test_scan_ignores_the_identity_helper_and_the_kept_require_admin_dependency_of_the_rotate_route` (S43)
        - #unit_test — `test_registry_s7_row_names_the_four_keys_methods_and_the_admin_toggle_waiver_stays_without_the_time_boxed_wording` — in `tests/parity/test_parity.py` (existing, extended) (S44)
        - #integration_test — `test_every_server_module_closed_with_assert_never_is_one_of_five` (existing, rewritten in BE-5: six modules), the `_ERROR_TABLE` pins of the six adapters and `test_parity_passes_on_live_surfaces` (existing) — all six tables exhaustive over the 31 kinds (S51)
        - #integration_test — `test_layer_import_boundary` (existing) — no new edge
- [x] **BE-17** — Prove rotate on a real app and store over REST and MCP: the same body, the old key rejected on the next request or after the grace period, the same refusals and fixed texts (new `tests/integration/test_keys_rotate_real_app.py`, `delenv` for every success path) #backend-role
    - Framework & Driver · 5.0h
    - needs BE-12, BE-14, BE-15 · completes S28, S29, S30, S31, S32, S33, S34, S35, S45
    - Tests
        - #integration_test — `test_rotate_returns_one_body_on_rest_and_mcp_and_the_old_default_key_is_rejected_on_the_next_request` (S28, S35)
        - #integration_test — `test_rotate_with_grace_the_old_key_works_before_and_is_rejected_after_and_the_argument_overrides_the_default` (S29)
        - #integration_test — `test_non_admin_rotate_is_403_on_rest_and_mcp_and_rest_answers_it_before_the_body_is_validated` (S30)
        - #integration_test — `test_rotate_with_the_env_key_set_is_the_same_conflict_on_rest_and_mcp` — the variable left set (S31)
        - #integration_test — `test_grace_out_of_range_is_the_fixed_text_on_mcp_and_the_framework_422_on_rest` (S32)
        - #integration_test — `test_rotate_failures_answer_the_fixed_texts_on_rest_and_mcp_and_an_unreadable_store_is_the_fixed_text` — write failure, incomplete rotation, blank key (S33, S34)
        - #integration_test — `test_rotate_rest_body_equals_the_characterization_pin` (S45)
- [x] **T-2** — Prove the admin-key lifecycle on the real app through REST and MCP (in `tests/integration/test_keys_revocation_e2e.py`): an admin key made for a short job reaches the admin routes and tools (`POST /keys/rotate` and `rotate_key` answer the env conflict, not `403`, with `ARCHON_SEARCH_API_KEY` left set), is revoked, and answers `401` after it #tester-role
    - — · 3.0h
    - needs BE-10, BE-11, BE-14, BE-15, T-1 · completes S4
    - Tests
        - #e2e_test — `test_e2e_an_admin_key_gets_the_env_conflict_on_rest_and_mcp_before_the_revoke_and_401_after` — nothing rotates (S4)

### Phase 4 · An operator issues an admin key from the CLI and lists it with its admin flag *(`key create --admin`, the server-wide note, the no-expiry warning, `--json`)*

- [x] **FE-1** — Give `CliBridge.invoke` in [_cli_testclient_bridge.py](../../../tests/_cli_testclient_bridge.py) the keyword `use_env_key: bool = True`; with `False` it passes `{ARCHON_SEARCH_API_KEY: None}` so the variable is removed for that call and the token goes through `--api-key` (the shim already swaps `httpx` in every `archon_search.cli` module, so no registration is needed once the key commands use module-level calls; the docstring line that says `key_cmd` is not bridged is fixed in FE-4, when the last command moves) #frontend-role
    - Presentation · 2.0h
    - needs K1 · completes (harness enabler; the CLI legs of S19, S28, S29, S40 run in FE-5)
    - Tests
        - #unit_test — `test_invoke_with_use_env_key_false_runs_the_command_without_the_variable_and_with_the_token_option` — in the bridge's own test file (locate it, Q25)
        - #unit_test — `test_the_variable_is_back_after_the_call_and_the_default_invoke_still_sets_it` — a test's `monkeypatch.delenv` survives the call
- [x] **FE-2** — Move `key create` and `key list` in [key_cmd.py](../../../archon_search/cli/key_cmd.py) onto module-level `httpx` calls through `_send_or_exit`, `_error_message`, `_json_payload`, `_given` and `_clean` of [_helpers.py](../../../archon_search/cli/_helpers.py); `key create` gains `--admin` (sends `admin: true`), `--json`, the stderr server-wide note (printed whenever `--admin` is given) and the stderr no-expiry warning naming `key revoke <id>` (only with `--admin` and no `--expires`); `key list` prints `admin: true|false` in each row and gains `--json`; stdout stays the raw token alone for create; update the old tests that patched `httpx.Client` for these two commands (Q24); the module imports nothing from `services/` or `server/` and no other `cli/` module except `_helpers` #frontend-role
    - Presentation · 6.0h
    - needs K1 · completes C7, S2, S3, S10, S39, S40, S41
    - Tests
        - #unit_test — `test_create_admin_sends_admin_true_prints_the_token_alone_on_stdout_and_the_metadata_with_admin_on_stderr` (S2)
        - #unit_test — `test_create_admin_prints_the_server_wide_note_always_and_the_no_expiry_warning_only_without_expires` — `$(archon-search key create ...)` yields the token only (S3)
        - #unit_test — `test_create_without_admin_prints_neither_note_nor_warning` (S3)
        - #unit_test — `test_create_json_prints_only_the_rest_body_with_the_token_inside_and_the_banner_on_stderr` (S40)
        - #unit_test — `test_list_shows_the_admin_flag_status_expiry_the_hidden_revoked_hint_and_no_keys_found` (S10)
        - #unit_test — `test_list_json_prints_only_the_rest_body_indent_2_sorted_keys` (S39)
        - #unit_test — `test_list_cleans_control_characters_in_label_and_namespace` (S10)
        - #unit_test — `test_create_and_list_server_errors_and_a_refused_connection_print_error_detail_exit_1` — bare `401`, `403`, `404`, `500` (S41)
        - #unit_test — `test_client_commands_report_weak_key_in_one_line` (existing, `tests/test_cli_weak_api_key.py`) — patches nothing, stays green
        - #unit_test — the create and list tests of `tests/test_keystore_fe1.py`, `test_keystore_fe2.py`, `test_keystore_fe3.py` and `tests/test_cli_260_connection_refused_ux.py` (existing, rewritten) — moved to the module-level call style, never re-pinned
        - #integration_test — `test_cli_startup_latency` and `test_layer_import_boundary` (existing) — lazy imports kept, no forbidden import
- [x] **FE-3** — Prove `key create` and `key list` against the real app through the REST bridge (new `tests/integration/test_cli_keys_real_app.py`, `cli_against_app`, the pattern of `tests/integration/test_cli_jobs_real_app.py`) #frontend-role
    - Presentation · 3.0h
    - needs FE-1, FE-2 · completes S2, S3, S5, S8, S10, S11, S12, S13, S39, S40, S41
    - Tests
        - #integration_test — `test_cli_key_create_admin_makes_an_admin_key_that_list_shows_with_admin_true` — stdout is the token alone (S2, S10)
        - #integration_test — `test_cli_key_create_and_list_json_equal_the_rest_bodies` (S39, S40)
        - #integration_test — `test_cli_key_create_admin_with_a_non_admin_token_prints_the_403_detail_exit_1` (S5)
        - #integration_test — `test_cli_key_create_naive_expires_is_rejected_locally_and_an_unknown_list_status_by_the_choice_list` (S8, S11)
        - #integration_test — `test_cli_key_list_non_admin_other_namespace_is_403_and_an_unreadable_store_prints_no_keys_found` (S12, S13)
        - #integration_test — `test_cli_key_create_with_a_wrong_token_prints_error_detail_exit_1` — bare `401` (S41)
- [x] **T-3** — Create the smoke module `tests/smoke/test_keys.py` (`pytestmark = pytest.mark.xdist_group("smoke_e2e")`, the `_run_cli` helper of `tests/smoke/test_cli_explain.py`, unique labels, never the default key) with the real-process `--admin` leg: the admin key is server-wide on the shared smoke server, so a `finally` teardown revokes it through REST with the smoke default key and checks that its token then answers `401` #tester-role
    - — · 4.0h
    - needs FE-1, FE-2, BE-10 · completes S2, S3
    - Tests
        - #e2e_test — `test_e2e_in_process_cli_key_create_admin_streams_the_token_alone_on_stdout_and_the_metadata_on_stderr` — a new `tests/integration/test_keys_cli_e2e.py` through `cli_against_app`; `$(archon-search key create ...)` yields the token only (S2)
        - #e2e_test — `test_e2e_cli_key_create_admin_streams_the_token_alone_on_stdout_and_its_teardown_revoke_makes_the_token_401` — real subprocess; stderr holds `admin: true` and the note (S2)
        - #e2e_test — `test_e2e_cli_key_create_admin_with_and_without_expires_prints_the_warning_only_without_it` (S3)

### Phase 5 · An operator revokes and rotates from the CLI, and the rule is the same on all three interfaces and on a real server *(`--json`, the one-segment key id, the proofs and the field parity)*

- [x] **FE-4** — Move `key revoke` and `key rotate` (and `_lookup_key_label`) in [key_cmd.py](../../../archon_search/cli/key_cmd.py) onto module-level `httpx` calls through the shared helpers, and fix the docstring line of the bridge that says `key_cmd` is not bridged; both gain `--json` (the REST body on stdout, the token inside it for rotate; the revoke prompt and `Aborted.` go to stderr under `--json` and stay on stdout without it); `key revoke` percent-encodes the id as one path segment with its own `_key_segment` (`quote(key_id, safe="")` with `.` as `%2E`, the rule of `_collection_segment` in `collection.py`, which ADR 20 bars from import; an empty id exits 1), still prompts, fails closed without a terminal and without `--yes`, and prints `Key <id> revoked.`; update the old tests that patched `httpx.Client` for these commands (Q24) #frontend-role
    - Presentation · 6.0h
    - needs FE-2 · completes C7, S39, S40, S41, S42, S50
    - Tests
        - #unit_test — `test_revoke_prompts_and_prints_key_revoked_after_yes_and_aborts_on_no_with_exit_0` (S42)
        - #unit_test — `test_revoke_without_a_terminal_and_without_yes_fails_exit_1_and_revokes_nothing` (S42)
        - #unit_test — `test_revoke_json_prints_the_body_only_and_the_prompt_and_aborted_go_to_stderr` (S39)
        - #unit_test — `test_revoke_key_id_is_one_percent_encoded_segment_for_slash_question_hash_and_dots_only_ids` — `../collections/x`, `a/b`, `a?b#c`, `..`, `.`; a patched module-level `httpx` call records `DELETE /keys/<encoded>` (S50)
        - #unit_test — `test_revoke_empty_id_exits_1_with_a_message` (S50)
        - #unit_test — `test_revoke_and_rotate_server_errors_print_error_detail_exit_1` — the default-key `409`, `404`, `403`, bare `401` (S41)
        - #unit_test — `test_rotate_json_prints_the_body_only_and_the_grace_option_is_parsed` — banner on stderr (S40)
        - #unit_test — `test_revoke_prompts_with_label_and_accepts` and `test_revoke_fallback_when_key_has_no_label` in `tests/test_key_revoke_confirm.py` (existing, rewritten) — the `_lookup_key_label` fallback stays silent on a server error and a missing label
        - #unit_test — the 12 tests of `tests/test_key_revoke_confirm.py`, the revoke and rotate tests of `tests/test_keystore_fe1.py` to `test_keystore_fe3.py` and of `tests/test_cli_260_connection_refused_ux.py` (existing, rewritten) — the module-level call style
        - #integration_test — `tests/integration/test_key_revoke_confirm_e2e.py` (existing, rewritten) — the module-level call style
        - #integration_test — `test_cli_startup_latency` and `test_layer_import_boundary` (existing) — `key_cmd` imports only `_helpers` among `cli/` modules
- [x] **FE-5** — Prove `key revoke` and `key rotate` against the real app through the REST bridge: revoke outcomes, the default-key refusal, rotate with `use_env_key=False` after `delenv`, the env conflict, and the id that must never reach another route (extends `tests/integration/test_cli_keys_real_app.py`) #frontend-role
    - Presentation · 5.0h
    - needs FE-1, FE-3, FE-4, BE-5, BE-14 · completes S14, S15, S16, S17, S19, S28, S29, S31, S40, S42, S50, S52
    - Tests
        - #integration_test — `test_cli_key_revoke_yes_revokes_prints_key_revoked_and_a_second_revoke_succeeds` (S14, S42)
        - #integration_test — `test_cli_key_revoke_unknown_null_and_foreign_ids_print_the_not_found_text_exit_1` (S15, S16, S17)
        - #integration_test — `test_cli_key_revoke_of_a_traversal_id_is_a_not_found_and_the_collection_is_untouched` — `../collections/x` (S50)
        - #integration_test — `test_cli_key_revoke_of_the_default_record_prints_the_refusal_exit_1_and_the_key_still_works` — after a setup rotation under `delenv`, `use_env_key=False` (S19)
        - #integration_test — `test_cli_key_revoke_with_the_env_variable_set_prints_the_second_refusal_text` — the setup rotation retired the bridge's token, so the leg uses `invoke(token=<the rotated token>)` (S52)
        - #integration_test — `test_cli_key_rotate_json_equals_the_rest_body_and_the_old_token_is_rejected` — `delenv`, `use_env_key=False` (S28, S40)
        - #integration_test — `test_cli_key_rotate_with_grace_keeps_the_old_key_until_expiry` (S29)
        - #integration_test — `test_cli_key_rotate_with_the_env_key_set_prints_the_conflict_exit_1` — the variable left set (S31)
- [x] **BE-18** — Add field-level parity for the four key operations: `KEYS_CREATE_SURFACES`, `KEYS_LIST_SURFACES`, `KEYS_REVOKE_SURFACES` and `KEYS_ROTATE_SURFACES` in `tests/parity/field_parity.py`, the request and response mapping tables (create: `namespace`, `label`, `expires_at` ↔ `--expires`, `admin` ↔ `--admin`; list: `status`, `namespace`; revoke: `key_id`; rotate: `grace_seconds` ↔ `--grace`; the key response leaves) and the CLI-option exemptions (`--json`, `--api-url`, `--api-key`, `--yes`, a stated reason each) in `tests/parity/field_registry.py`, the real-tree run in `tests/parity/test_field_parity.py`; no field waiver #backend-role
    - Framework & Driver · 4.0h
    - needs FE-4, BE-16 · completes C9, S44
    - Tests
        - #integration_test — `test_keys_field_parity_on_the_real_tree` — `admin` ↔ `--admin`, `expires_at` ↔ `--expires`, `grace_seconds` ↔ `--grace`, `key_id`, the response leaves, no field waiver (S44)
        - #unit_test — `test_field_parity_flags_a_missing_cli_option_for_keys` — a synthetic twin that must fail
        - #unit_test — `test_cli_option_exemptions_for_keys_each_state_a_reason` — only `--json`, `--api-url`, `--api-key`, `--yes` are exempt
- [x] **T-4** — Add the CLI revoke leg of the revocation matrix to `tests/integration/test_keys_revocation_e2e.py` (`cli_against_app`): revoke through the CLI, then call REST and `/mcp` with the old token #tester-role
    - — · 3.0h
    - needs FE-1, FE-4, T-1 · completes C10, S24
    - Tests
        - #e2e_test — `test_e2e_revoke_through_the_cli_then_the_old_token_is_401_on_rest_and_mcp` (S24)
- [x] **T-5** — Prove the default-key refusal on all three interfaces after a rotation, and that the key keeps working (in `tests/integration/test_keys_revocation_e2e.py`; `delenv` before the rotate; the CLI leg through `use_env_key=False`) #tester-role
    - — · 4.0h
    - needs BE-8, BE-15, FE-5 · completes S19
    - Tests
        - #e2e_test — `test_e2e_after_a_rotation_revoking_the_default_key_is_refused_on_rest_mcp_and_cli_and_the_key_still_works` — one refusal text, nothing written, the key still answers on REST, `/mcp` and the CLI (S19)
- [x] **T-6** — Add the real-process legs to the smoke module: the CLI revokes a throwaway key and a REST call with its token answers `401`; a rotate on REST, MCP and the CLI answers the env conflict (the smoke server starts with `ARCHON_SEARCH_API_KEY` set, so nothing is ever rotated or revoked on the default key) #tester-role
    - — · 4.0h
    - needs T-3, FE-4, BE-15 · completes C10, S26, S31
    - Tests
        - #e2e_test — `test_e2e_cli_key_revoke_then_a_rest_call_with_the_revoked_token_is_401` — throwaway key, unique label (S26)
        - #e2e_test — `test_e2e_rotate_with_the_env_key_set_answers_the_conflict_on_rest_mcp_and_the_cli` — real process and socket (S31)
- [x] **T-7** — Check by hand what no automated lane holds: a real MCP agent on an installed launchd or systemd service, plus the terminal wording of the server-wide note and the no-expiry warning; write the checklist as `tests/integration/test_keys_manual_checklist.md` #tester-role
    - — · 2.5h
    - needs FE-4, T-6 · completes S49
    - Tests
        - #manual_test — Real agent — an operator creates an admin key with the CLI, uses it from a real MCP agent client, revokes it and watches the client and the server log: the agent's next call is rejected with `401`, the default key keeps working, and the note and the warning read well on a terminal (S49) (non-automatable: launchd or systemd registration and a real agent client are not exercised by the smoke lane; the revoke-then-`401` wire is automated in T-1, T-4 and T-6)

### Phase 6 · Close-out *(the release record, the documentation, the contract check and the stale-claim sweep; nothing here adds behaviour)*

- [x] **BE-19** — Write three [BREAKING.md](../../../BREAKING.md) entries (MCP, REST, CLI: the changes listed in the plan's *Documentation update* section) and one NR row each in [03_breaking_changes_index.md](../../MigrationGuide/03_breaking_changes_index.md) (NR-112 is the last), entry and row in one commit; counts agree with the code (22 schema-validated tools, 31 kinds, 27 and 23 tools) #backend-role
    - — · 2.5h
    - needs BE-14, BE-15, BE-16, FE-4 · completes S46
    - Tests
        - #unit_test — `test_breaking_md_headings_have_index_rows` and `test_s52_allowlist_is_pinned_and_self_tightening` in `tests/test_removed_engine_repo_guard.py` (existing) — three new headings, three new rows
        - #unit_test — `tests/test_sanitized_wire_text_docs.py` and `tests/test_mcp_tool_count_docs.py` (existing) — still green
- [x] **BE-20** — Update the architecture and decision docs of the plan's *Documentation update* list: an append-only S7 Amendment to ADR 20 (31 kinds, 22 validated tools) and the Architecture pages `110`, `120`, `140`, `150`, `530` and `600`, with the review dates [990_documentation_index_and_contribution_guide.md](../../Architecture/990_documentation_index_and_contribution_guide.md) requires #backend-role
    - — · 4.0h
    - needs BE-18, BE-19 · completes S46
    - Tests
        - #unit_test — `tests/test_docs.py`, `tests/test_sanitized_wire_text_docs.py`, `tests/test_mcp_tool_count_docs.py` (existing) — still green; every edited page's `Last reviewed` and `Next review` moved as `990` requires
- [x] **BE-21** — Update the guides, the test docs and the repo docs of the plan's *Documentation update* list: [70_key_management_and_rotation.md](../../OperatorGuide/70_key_management_and_rotation.md), the SecurityGuide pages `02` and `06`, the DeveloperGuide pages `01`, `05`, `06` and `07` ("18 schema-validated" → 22), [tests/CLAUDE.md](../../../tests/CLAUDE.md), [200_testing_strategy.md](../../Architecture/200_testing_strategy.md), the root [CLAUDE.md](../../../CLAUDE.md) (names `KeysService` and `build_keys_service`, corrects the admin rule) and the D3 wording of [roadmap.md](./roadmap.md) #backend-role
    - — · 5.0h
    - needs BE-20, FE-4 · completes S46
    - Tests
        - #unit_test — `tests/test_docs.py`, `tests/test_readme_contract.py`, `tests/test_mcp_tool_count_docs.py`, `tests/test_sanitized_wire_text_docs.py` (existing) — still green after the rewrites
- [x] **BE-22** — Check the C5 contract pair against the shipped REST: compile the ten `07_keys-c*.tsp` files in [tsp_contract](../../../tsp_contract) with `tsp compile <file> --no-emit` and the REST file with the `@typespec/openapi3` emitter from [api-contracts](./api-contracts) (the contracts already sit in `tsp_contract/`, so nothing moves); compare the emitted component names and the declared statuses with both snapshots and the regenerate comment, and regenerate `07_keys-c5-rest-keys.openapi.yaml` only if the shipped routes differ — a check, no test code #backend-role
    - Framework & Driver · 1.5h
    - needs BE-14 · completes C5
    - Tests
- [x] **T-8** — Re-measure the smoke floor once, after the smoke module's last test landed: run the smoke child suite, update `_EXPECTED_MIN_PASSED` (109 today) and its comment in `tests/smoke/test_rest.py`, add a PASSED assertion for the `test_e2e_*` tests of `tests/smoke/test_keys.py` beside the per-module lists, re-measure the wall-clock behind `_CHILD_SUITE_TIMEOUT_S` (580 today) #tester-role
    - — · 2.5h
    - needs T-6 · completes (acceptance gate)
    - Tests
        - #e2e_test — `tests/smoke/test_rest.py` child-suite run (existing) — `_ARCHON_E2E_SUBPROCESS=1 PYTEST_ADDOPTS="" uv run pytest tests/smoke/ --no-cov -o addopts= -v` after checking no pytest worker is alive; the passed count is at or above the new floor
- [x] **T-9** — Review the change inventory and sweep the live docs by hand #tester-role
    - — · 2.5h
    - needs BE-19, BE-20, BE-21, BE-22 · completes S46
    - Tests
        - #manual_test — [BREAKING.md](../../../BREAKING.md) and its index rows read against the change list: the MCP, REST and CLI entries, one row each (S46) (non-automatable: completeness against a prose list is judgement; the heading-to-row pin is automated in BE-19)
        - #manual_test — Stale-claim greps — case-insensitive over the live docs (exempt: existing `BREAKING.md` entries, [CHANGELOG.md](../../../CHANGELOG.md), `Documentation/Completed/*`, `Documentation/Backlog/**`, earlier ADR 20 Amendments) for the old MCP date form, "18 schema-validated", "the 26 `ServiceErrorKind`s", "plain-text `500`" next to a failed key write, "return plain dicts" for the key tools, "time-boxed admin key"; plus the places greps miss, read by hand (S46) (non-automatable: stale-claim judgement over history-bearing docs; the counts themselves are pinned by tests)

- [x] **T-10** — Project close-out & acceptance fact-check #tester-role
    - — · 4.0h
    - needs all prior tasks · completes (acceptance gate)
    - Tests
    - Duties
        - Update all documentation per [07_keys-team-plan.md](./07_keys-team-plan.md)'s "Documentation update" section — project docs, user manuals, architecture docs, `CLAUDE.md`, `AGENTS.md`, etc.; tick roadmap S7 in [roadmap.md](./roadmap.md) with the Plan and Tasks links; update [learnings.md](../../../learnings.md) as the root `CLAUDE.md` requires (compact first, the file is at its 29-line cap; every line under 256 characters); write the manual results of T-7 and T-9 into a `## Close-out note` section of this file.
        - Fix all build / compiler / ruff warnings, if any.
        - Run the full test suite (`uv run pytest`, `uvx ruff@0.17.3 check .`, the 85% coverage gate); fix every failing test, including any unrelated to this feature.
        - Validate every Acceptance criterion of the plan one-by-one with a fact check — no assumptions; confirm each is genuinely done.

**Critical path (56.5 h):** K1 → BE-2 → BE-3 → BE-4 → BE-5 → BE-7 → BE-11 → BE-15 → BE-16 → BE-18 → BE-20 → BE-21 → T-9 → T-10 (the MCP adapters BE-7, BE-11 and BE-15 are chained through `server/mcp.py`; the REST track BE-5 → BE-6 → BE-10 → BE-14 is shorter). The CLI track (FE-1, FE-2 → FE-4) starts at once and runs beside the backend; the smoke tasks T-3 → T-6 → T-8 run alongside their dev dependencies.

---

## Decisions taken

- **D1 — Slicing order.** The vertical-slicer plan-level check puts revoke first: it is the lifecycle step the brief pins (a revoked token is refused on the next request) and the one new behaviour (the default key cannot be revoked), and it is the thinnest operation that crosses every layer. Create and list follow (the visible MCP wire change), then rotate (the last service method and the last two adapters), then the CLI as two outcomes.
- **D2 — Snapshots once.** BE-6 declares the error statuses on all four REST routes and regenerates both OpenAPI snapshots once; BE-10 and BE-14 must leave them unchanged.
- **D3 — Registry split.** The registry row (`service_method`, waiver wording) changes in BE-16 when all four operations exist; the field-level tables need the `--admin` option and the CLI commands, so they land in BE-18.
- **D4 — S21 with rotate.** The revoke-versus-rotation interleaving needs `KeysService.rotate`, so it is tested in BE-13; S20 and S52 need only the use case and are tested in BE-4.
- **D5 — S27 is dev-owned.** The revoke through a second `KeyStore` instance on the same file is an integration test in BE-8, as the plan's Backend section says; the in-process matrix S18, S22, S23, S24, S25 is the tester's (T-1, T-4).
- **D6 — Manual results.** The manual results of T-7 and T-9 are recorded in a `## Close-out note` section this file gains at T-10.
- **D7 — No contract move.** The ten `07_keys-c*.tsp` files and `07_keys-c5-rest-keys.openapi.yaml` already sit in `tsp_contract/`; BE-22 only checks them against the shipped code.

## Plan corrections

- **PC1** — The plan's Backend section implies the contracts still have to be placed; they already are in `tsp_contract/` (ten `.tsp` files and the `.openapi.yaml`). BE-22 is a check, not a move.
- **PC2** — `tests/parity/test_parity.py` line 546 asserts that the `key` group is not itself a surface (`{"collection", "graph", "jobs", "key", "config", "maintenance"} & commands` is empty); that stays true, so claiming the key commands needs no edit there.
- **PC3** — `tests/test_adapter_thinness.py` has no keys entry today (`_MCP_SCANNED_TOOLS` holds only jobs and search tools, `_WHOLE_MODULE_ADAPTERS` has `routes_jobs.py` but not `routes_keys.py`); BE-16 adds the new by-name keys scan, as the plan's S43 says.
- **PC4** — The `str(exc)` sites are `routes_keys.py` lines 112, 118, 174 and 311 and the `mcp.py` `create_key` and `rotate_key` returns; `tests/test_no_wire_str_exc.py` allowlists them (`routes_keys.py` `create_key` `ForbiddenError` and `ValueError`, `list_keys` `ForbiddenError`, `rotate_key`; `mcp.py` `create_key` `ValueError` twice, `rotate_key` twice). Allowlist entries must still match, so each goes in the task that removes its site (BE-10, BE-11, BE-14, BE-15).
- **PC5** — `tests/server/test_routes_jobs_service_adapter.py` holds `test_every_server_module_closed_with_assert_never_is_one_of_five`; the keys table makes it six (BE-5).
- **PC6** — The smoke child-suite floor is 109 and the timeout 580 s in `tests/smoke/test_rest.py` today (the S6 file recorded 91 and 520); T-8 re-measures both.
- **PC7** — `_cli_testclient_bridge.py` swaps `httpx` in every `archon_search.cli` module, so `key_cmd` joins the bridge by moving to module-level calls (FE-2, FE-4); FE-1 only adds `use_env_key` and fixes the docstring.
- **PC8** — The BREAKING index ends at NR-112 (S6); the keys rows are NR-113 onward.
- **PC9** — The plan lists "one entry per change surface"; this file reads that as three entries (MCP, REST, CLI), each with its index row (BE-19).

## Open questions

Numbering continues the plan's (Q1–Q23). Each is **Implementer decides** and carries its default; none blocks a task.

- **Q24** — *Before FE-2 and FE-4.* The old key CLI tests mix commands in one file (`tests/test_keystore_fe1.py` to `fe3.py`, `tests/test_cli_260_connection_refused_ux.py`), and the grep of the grounding was capped per file. Default: grep `httpx.Client` in `tests/` once, move each test with the command it exercises, FE-2 first for create and list, FE-4 for revoke and rotate; `tests/test_cli_weak_api_key.py` patches nothing and stays.
- **Q25** — *Before FE-1.* `click/testing.py` deletes the variable for `env={X: None}` (verified), but the restore after the call was not re-read. Default: assert the restore in `test_the_variable_is_back_after_the_call_and_the_default_invoke_still_sets_it`; locate the bridge's own test file first.
- **Q26** — *Before BE-5.* Whether the declared error statuses on all four routes change the snapshots in one regeneration with no later change. Default: regenerate once with `--update-openapi-snapshot` and read the diff against the C5 deltas; BE-10 and BE-14 leave the snapshots unchanged.
- **Q27** — *Before BE-9.* Importers of `CREATE_KEY_FAILED_DETAIL` beyond `tests/server/test_no_internal_error_leak_mcp.py`. Default: grep `archon_search/` and `tests/` for the name, migrate every importer in BE-9, leave no alias.
- **Q28** — *Before T-3.* The plan does not state that `tests/smoke/test_keys.py` runs under `xdist_group("smoke_e2e")`; every other smoke module does and the server is shared. Default: carry the `pytestmark`, as `tests/smoke/test_job_resume_cancel.py` does.

---

## Close-out note

Manual results of T-7 and T-9, written at close-out (D6). The full T-7 record, with the commands, is in [test_keys_manual_checklist.md](../../../tests/integration/test_keys_manual_checklist.md).

### T-7 · real agent on a launchd-managed server (S49)

- Run on 2026-12-21 as a real launchd job (`uv run archon-search serve`, throwaway data directory, port 18741). The machine's own `com.archon.search` registration is broken (its `run-server.sh` is missing), predates this slice and was left alone.
- The operator created an admin key with `key create --admin`: stdout was the 64-character token alone, stderr held the store warning, the metadata with `admin: true`, the server-wide note and the no-expiry warning.
- A library MCP client (fastmcp) and a real agent (Claude Code 2.1.345) each made a first `list_keys` call that worked. The operator then revoked the key through the CLI while the session was open. The next call of both was refused: the server log shows `DELETE /keys/<id> 200` followed by `POST /mcp 401 Unauthorized`; Claude Code reported "MCP server archon rejected the Authorization header". A new session with the revoked token was refused too. The default key kept working over MCP and the CLI. No token reached the log.
- Scope limit: the service was registered by a hand-written launchd plist running `archon-search serve`, not by `archon-search wizard` and `archon-search install`; those would rewrite the operator's own `com.archon.search` registration and install packages. The checklist says how to repeat the run through the product installer.
- The terminal wording was read: the order is token on stdout, then the warning, the metadata, the note and the no-expiry warning on stderr; both long lines wrap on an 80-column terminal and stay readable. No change was made.

### T-9 · change inventory and stale-claim sweep (S46)

- BREAKING.md and its index rows were read against the change list: three entries (MCP, REST, CLI), rows NR-113 to NR-115, one each. The counts agree with the code: 31 service error kinds, 22 schema-validated MCP tools, 27 tools with a key store and 23 without. The documented deltas are: MCP ISO 8601 dates including `old_key_expires_at`, validated responses, fixed failure texts, the `conflict` refusal of the default key; REST `409` on `DELETE`, the fixed invalid-namespace `422`, the fixed `500` texts, the non-admin unreadable-store revoke; CLI `--admin`, `--json`, the fail-closed revoke, the one-segment key id, `Error: <detail>`.
- Stale-claim greps (case-insensitive, over `*.md` and `*.py`, excluding BREAKING.md entries, CHANGELOG.md, `Documentation/Completed/` and `Documentation/Backlog/`): the old MCP date form, "18 schema-validated", "26 ServiceErrorKinds", "plain-text 500" beside a failed key write, "return plain dicts" for the key tools, "time-boxed admin key", and the removed blank-key text `current_token must not be empty`. Every remaining hit is a different subject or a "was" clause: the plain-text `500` of `/search` and `/explain` (`Internal Server Error`), the export/import and graph tools that do return plain dicts, ADR 20's earlier append-only Amendments, the NR-113 to NR-115 "it was" clauses, and tests asserting the absence of "time-boxed". The blank-key text survives only in `key_manager.py` (the exception message, logged, never sent) and tests that read the log.
- Read by hand where greps miss: the BREAKING entries against the code (the namespace texts, the unreadable-store revoke change, the grace texts), the operator and security guides, and the Architecture pages edited by BE-20 and BE-21.

### T-10 · acceptance fact-check

Each of the plan's 17 acceptance bullets was checked against the code and a named test by a separate read-only reviewer, then the open points were closed:

- All 17 bullets are met. The evidence is the code at `services/keys_service.py`, `server/routes_keys.py`, `server/mcp.py` and `cli/key_cmd.py`, and the planned tests, all of which exist under their planned names (a grep of every `test_*` name in this file found none missing).
- A past `expires_at` is accepted and the key never authenticates (S9); the create and list bodies still show `status: "active"` for it, as before this slice, and a test pins that.
- The smoke lane ran: the child suite passed 121 tests in about 340 s (floor 113, timeout 580 s kept) and the outer gate `tests/smoke/test_rest.py::test_full_smoke_suite_passes` passed in 337 s with the four keys smoke tests asserted as PASSED.
- Review follow-ups closed at close-out: a real-transport test for the dots-only ids `..` and `.` (S50); `tests/parity/field_parity.py::_live_openapi_document` no longer generates `~/.archon-search/.search.env` on the developer's machine when `ARCHON_SEARCH_API_KEY` is unset (found while running the suite: it built a real app under the real data directory; it now builds it under a temporary data directory with a generated key).
- The default suite, `uvx ruff@0.17.3 check .` and the 85% coverage gate pass (18590 tests, coverage above 96%).
- Not exercised: the product's own `archon-search wizard` and `archon-search install` (see the T-7 scope limit).
