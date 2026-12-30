---
feature: Collection info on one shared service (REST, MCP, CLI)
plan: 09_collection_info-team-plan.md
status: draft
---

# 09-INFO · Collection info on one shared service (REST, MCP, CLI) — Task Breakdown

**Story Points:** 13 — estimated 2026-12-30 with /estimate

**How to read this file**

- This is the **order view** for the team plan: every task is a single-role checkbox in execution order, opening with a dependency graph.
- **Phases are vertical slices**: each delivers a working end-to-end increment, not a horizontal layer. No separate "integrate" phase. Sliced with the `vertical-slicer` skill.
- Each task carries the **role tag at the end of its title line**, then sub-bullets: **layer · estimate** (decimal hours), **needs · completes**, and a **Tests** block. **needs** = predecessor tasks; **completes** = the scenario `S#` (from the plan) it makes true or contributes to, or the contract `C#` it realises.
- **Tests** are tagged by level. **Unit and integration tests belong to the implementing dev** (test-first); **e2e and manual tests are the tester's tasks**. The close-out task writes no tests.
- Every task leaves the default test suite green: it updates or deletes the existing tests its own change breaks. The test files named in a task are the known ones, not a promise that no other breaks.
- **Tag no release before T-5 is done:** the [BREAKING.md](../../../BREAKING.md) entry is written there.
- Read [learnings.md](../../../learnings.md) before starting a task and note the entries you act on; update it after each task, as [CLAUDE.md](../../../CLAUDE.md) requires.
- IDs (`BE-#`/`FE-#`/`T-#`/`K#`) are this file's traceability thread; `S#`/`C#` are defined in the plan.
- **Rule:** edit your own tasks freely.

---

## References

- **Plan:** [09_collection_info-team-plan.md](./09_collection_info-team-plan.md) — contracts, scenarios, architecture, allocation. **Always read the plan before you start planning the next task** — it holds the context this file only cites (`S#`/`C#`).
- **Brief:** [09_collection_info-brief.md](./09_collection_info-brief.md) — the source feature brief behind the plan.

---

## Task Breakdown

Single-role tasks in execution order, grouped into **vertical slices**.

### Dependency graph

```mermaid
flowchart LR
  K1([K1 · align])
  subgraph P1["Phase 1 · Read one detail"]
    BE1["BE-1 service detail"]
    BE2["BE-2 REST switch"]
    BE3["BE-3 MCP get"]
    BE4["BE-4 guards"]
    FE1["FE-1 info --json"]
    T1["T-1 e2e read"]
  end
  subgraph P2["Phase 2 · Edit and read back"]
    BE5["BE-5 MCP edits"]
    T2["T-2 e2e edit"]
  end
  subgraph P3["Phase 3 · Diagnose from CLI"]
    FE2["FE-2 rows"]
    FE3["FE-3 names and errors"]
    T3["T-3 e2e CLI"]
  end
  subgraph P4["Phase 4 · One list"]
    BE6["BE-6 router"]
    BE7["BE-7 remove tool"]
    T4["T-4 e2e surface"]
  end
  T5([T-5 · close-out])

  K1 --> BE1 & FE1 & BE6
  BE1 --> BE2 & BE3
  BE2 --> BE3 & BE5
  BE3 --> BE4 & BE5 & T1
  FE1 --> T1 & FE2 & FE3
  BE5 --> T2 & BE7
  FE2 --> T3
  FE3 --> T3
  BE4 --> BE7
  BE6 --> BE7
  BE7 --> T4
  T1 --> T5
  T2 --> T5
  T3 --> T5
  T4 --> T5
```

### Phase 0 · Kickoff *(prerequisite; the one cross-cutting step)*

- [x] **K1** — Agree the contracts and scenarios with the team #team
    - — · 1.0h
    - completes C1, C2, C3, C4, C5
    - Tests

### Phase 1 · Read one collection with the same fields on REST, MCP and `--json` *(walking skeleton: one service lookup, three interfaces)*

- [x] **BE-1** — `CollectionsService.detail` and `detail_of` in [collections_service.py](../../../archon_search/services/collections_service.py), returning a transport-free detail record built on `build_collection_record`: visibility through `lookup_visible` with the configured folder, `ServiceError` `METADATA_STORE_ERROR` (logged) on a metadata read failure, best-effort counts, ACL counts and indexing state, `lifecycle_overlay` chosen per call; the shared count reports `CollectionOwnershipError`, and then `get_acl_stats` is not called and both ACL counts are 0 #backend-role
    - Use Case · 6.0h
    - needs K1 · completes C1, C2, S6, S9, S10, S12, S26, S27
    - Tests
        - #unit_test — `test_detail_visibility_followsListRule` — stored, configured-only, other namespace, unknown; an invalid name makes no store call; a metadata read failure raises the store error
        - #unit_test — `test_detail_countAclStateFailures_fallBack` — each failure gives 0 for its value and no error; after a chunk-count failure a row with saved signals is not `not_yet_indexed`
        - #unit_test — `test_detail_ownershipError_skipsAclStats` — all counts 0, `get_acl_stats` not called
        - #unit_test — `test_detail_countsOneCollection_readsStateOnce` — no count for any other name
        - #unit_test — `test_detailOf_noVisibilityCheck_overlayPerCall` — pending and failed only with the overlay; a manual description keeps its stored status
        - #integration_test — `test_detail_realStore_namespacesAndLiveCounts` — two namespaces with one name, as injected meta rows (ingest raises `CollectionOwnershipError`), each answering its own row fields (namespace, description); counts follow a document delete; a failed count and an unreadable indexing state still answer
- [x] **BE-2** — One render of the record into the unchanged `CollectionDetail` in [schemas.py](../../../archon_search/server/schemas.py); in [routes_collections.py](../../../archon_search/server/routes_collections.py) `GET /collections/{name}` calls `detail` with the request identity, building the service with `build_collections_service_from_state`, and keeps its `404` and `503` texts and its docstring; `PATCH` and the `PUT`/`DELETE` description answers build through `detail_of`; delete `_build_collection_detail`, `CollectionsService.entry` and the `GET` config-membership fallback with `test_detail_reads_null_source_and_status_without_a_store` in [test_be26_description_read_exposure.py](../../../tests/test_be26_description_read_exposure.py) (the `503` `service not ready` paths stay); update the [collections_service.py](../../../archon_search/services/collections_service.py) module docstring that names `entry`; write the characterization tests of today's REST detail values before the switch; no OpenAPI file changes #backend-role
    - Interface Adapter · 5.0h
    - needs BE-1 · completes C3, S4, S5, S7, S11, S24
    - Tests
        - #integration_test — `test_restDetail_answersUnchanged` — stored, configured-only, invalid-named configured folder, foreign and unknown names; same bodies, codes and texts as before the switch
        - #integration_test — `test_restDetail_metadataFailure_503` — `metadata_store_error`, never an unhandled `500`
        - #integration_test — `test_patchAndDescription_equalFollowingGet` — same detail, overlay on for `PATCH` and off for set and clear
- [x] **BE-3** — MCP `get_collection_meta` in [mcp.py](../../../archon_search/server/mcp.py) calls `detail` with `_get_request_identity` through `_shared_collections_service`, renders REST's model and maps `not_found`, `metadata_store_error`, `schema_validation_error` and `internal_error` as C4; the tool description keeps the data-not-instruction warning; rewrite the tests that mock `pipeline.get_collection_meta` for this tool or assert the old shape (`embedding_model`, `null` description): [test_mcp.py](../../../tests/test_mcp.py), [test_mcp_error_responses.py](../../../tests/server/test_mcp_error_responses.py), [test_mcp_namespace_propagation_be5.py](../../../tests/server/test_mcp_namespace_propagation_be5.py), [test_mcp_fail_closed.py](../../../tests/server/test_mcp_fail_closed.py), [test_no_internal_error_leak_mcp.py](../../../tests/server/test_no_internal_error_leak_mcp.py), [test_be26_description_read_exposure.py](../../../tests/test_be26_description_read_exposure.py), [test_be26_mcp_description_fields.py](../../../tests/integration/test_be26_mcp_description_fields.py), [test_lcd_t5_first_description_e2e.py](../../../tests/integration/test_lcd_t5_first_description_e2e.py), and the cleared description now `""` in [test_lcd_t9_manual_description_e2e.py](../../../tests/integration/test_lcd_t9_manual_description_e2e.py) #backend-role
    - Interface Adapter · 5.0h
    - needs BE-1, BE-2 · completes C4, S1, S3, S4, S5, S6, S7, S11, S16, S25
    - Tests
        - #integration_test — `test_mcpDetail_equalsRestBody` — 21 fields and values for synced, configured-only, direct-ingest, pending and failed-description collections
        - #integration_test — `test_mcpDetail_codedErrors` — unknown, foreign, invalid and over-long names `not_found` (the last two are `internal_error` today), metadata failure `metadata_store_error`, no internal text
        - #integration_test — `test_mcpDetail_invalidNamedConfiguredFolder_returned` — a default-namespace configured folder with an invalid or over-long derived name is returned
        - #integration_test — `test_mcpDetail_unidentifiedCall_nothingRead` — refused before any store call
- [x] **BE-4** — Detail guards: set the "S9 Collection info" row of [registry.py](../../../tests/parity/registry.py) to `CollectionsService.detail, CollectionsService.detail_of`, drop its pending REST claim and pin both in [test_parity.py](../../../tests/parity/test_parity.py); add detail field tables to [field_registry.py](../../../tests/parity/field_registry.py) and [field_parity.py](../../../tests/parity/field_parity.py), checked in [test_field_parity.py](../../../tests/parity/test_field_parity.py); extend [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py) to `get_collection_info` and `get_collection_meta`, banning `lookup_visible`, `get_acl_stats`, `is_valid_collection_name` and the list scope's names, with a new allowance for the tool's own-name string (the helper allowlist does not cover a scanned body), and add `get_collection_info` and `get_collection_meta` bodies to its fake-tree fixtures; [test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py) stays green with no new allowlist entry #backend-role
    - Interface Adapter · 3.0h
    - needs BE-3 · completes S1
    - Tests
        - #unit_test — `test_detailRow_namesBothServiceMethods` — registry pin
        - #unit_test — `test_detailFields_matchAcrossRestMcp` — every field claimed on REST and MCP, no waiver
        - #unit_test — `test_detailAdapters_areThin` — a banned name in either body fails the guard
- [x] **FE-1** — `collection info --json` in [collection.py](../../../archon_search/cli/collection.py): send through `_send_or_exit`, check the shape with `_object_body_or_exit`, print with `_echo_json`; stdout is only the REST body; same exit codes as text mode; existing `info` tests stay green #frontend-role
    - Presentation · 2.0h
    - needs K1 · completes C5, S22
    - Tests
        - #unit_test — `test_infoJson_printsRestBody` — indent 2, sorted keys, nothing else on stdout
        - #unit_test — `test_infoJson_failure_stderrExit1` — 401, 404, 503 and a non-object body
        - #integration_test — `test_infoJson_throughApp_matchesRest` — through `cli_against_app`
- [x] **T-1** — e2e: one detail, three interfaces, in the slice's one new e2e file `test_collection_info_e2e.py` under [tests/integration](../../../tests/integration), reusing `make_real_app`, `cli_against_app`, the MCP helpers of [test_mcp_roundtrip_t2.py](../../../tests/integration/test_mcp_roundtrip_t2.py), the builders of [test_list_collections_e2e.py](../../../tests/integration/test_list_collections_e2e.py), and `_folder`, `_store_row`, `_by_name` and `_auth` of [test_collections_rest_list.py](../../../tests/integration/test_collections_rest_list.py) #tester-role
    - — · 5.0h
    - needs BE-3, FE-1 · completes S1, S2, S3, S4, S9
    - Tests
        - #e2e_test — `test_e2e_detailEqualOnAllThreeInterfaces` — synced, added, direct-ingest, configured-only and failed collections; the 15 list fields equal the list entry
        - #e2e_test — `test_e2e_neverSyncedAndForeignNamespace` — never-synced folder answered in `default` only; a same-named collection of another namespace (an injected meta row; assert its namespace and description, not counts) stays its own
        - #e2e_test — `test_e2e_detailLiveCounts` — after a delete and after the expiry sweep

### Phase 2 · Edit a collection and read back the same detail

- [x] **BE-5** — MCP `update_collection`, `set_collection_description` and `clear_collection_description` answer through `detail_of` (overlay on for update, off for set and clear), with gates, writes and refusal texts untouched; delete `CollectionDetailSchema` from [mcp_schemas.py](../../../archon_search/server/mcp_schemas.py); update [test_mcp_update_collection.py](../../../tests/server/test_mcp_update_collection.py) (`active_embedding_model`, `needs_reindex` now present), [test_mcp_description_tools.py](../../../tests/server/test_mcp_description_tools.py) (patch target), [test_mcp.py](../../../tests/test_mcp.py), [test_mcp_schemas.py](../../../tests/test_mcp_schemas.py), [test_no_internal_error_leak_mcp.py](../../../tests/server/test_no_internal_error_leak_mcp.py), [test_be26_description_read_exposure.py](../../../tests/test_be26_description_read_exposure.py), [test_collection_clash_names.py](../../../tests/integration/test_collection_clash_names.py) and [test_lcd_be32_mcp_description_tools.py](../../../tests/integration/test_lcd_be32_mcp_description_tools.py) where they assert the old shape #backend-role
    - Interface Adapter · 6.0h
    - needs BE-2, BE-3 · completes C4, S13, S14, S15, S16, S17, S18, S25
    - Tests
        - #integration_test — `test_mcpUpdate_equalsFollowingGet` — no change, immediate switch, pending reindex, revert
        - #integration_test — `test_mcpSetClear_reportStoredStatus` — equals the following `GET`, and `PUT`/`DELETE` on every field but `last_described` (each set writes a new timestamp), also with a generation in flight
        - #integration_test — `test_mcpEdits_unidentifiedCall_nothingRead` — refused before any store call
        - #integration_test — `test_mcpEdits_refusalsUnchanged` — same codes and texts, nothing written
        - #integration_test — `test_mcpEdits_countFailureAfterWrite_succeed` — success with 0 counts
- [x] **T-2** — e2e: an agent edits a collection and each answer equals the following REST `GET`, in `test_collection_info_e2e.py` #tester-role
    - — · 3.0h
    - needs BE-5 · completes S13, S14, S15
    - Tests
        - #e2e_test — `test_e2e_updateAnswerEqualsGet` — model switch and revert
        - #e2e_test — `test_e2e_setThenClearDescription` — source `manual`, status `ok`, then `""`

### Phase 3 · Find out from the CLI why a collection does not answer, without ever seeing another one

- [x] **FE-2** — `collection info` text rows in [collection.py](../../../archon_search/cli/collection.py): add `path`, `status`, `searchable`, `last_described`, `acl_protected_count` and `acl_open_count`; empty `path` and `last_described` are left out, as is any of the six a pre-S8 server does not send; every value stays cleaned; the old-shape body is `_info_output` in [test_collection_list_info_210.py](../../../tests/cli/test_collection_list_info_210.py), while the mocks in [test_cli_collection.py](../../../tests/test_cli_collection.py) already send `path`, `status` and ACL counts and will print the new rows #frontend-role
    - Presentation · 2.0h
    - needs FE-1 · completes C5, S21
    - Tests
        - #unit_test — `test_infoRows_showStatusSearchableAcl` — path and last described only when there is one
        - #unit_test — `test_infoRows_oldServerBody_noNoneRows` — the `_info_output` old-shape body prints no new row
        - #unit_test — `test_infoRows_cleanControlCharacters` — control characters in path or description do not break rows
        - #integration_test — `test_infoText_throughApp_unsearchableFolder` — a configured folder with a wrong path shows `searchable: False`
- [x] **FE-3** — Safe names and clean failures: `_collection_segment` in [collection.py](../../../archon_search/cli/collection.py) also refuses a name holding `/` before any request (`info`: `Collection '<name>' not found.`; `describe`, `set-description`, `clear-description`: `Error: collection '<name>' not found.`; empty name text unchanged), with its docstring corrected; `info` sends the name through it and prints every failure as one cleaned line (`Error: <detail>` for server errors), exit 1; update the `_clean` docstring in [_helpers.py](../../../archon_search/cli/_helpers.py) and the tests expecting a `/` name to be sent in [test_cli_collection_describe.py](../../../tests/test_cli_collection_describe.py) and [test_cli_collection_description.py](../../../tests/test_cli_collection_description.py); in [test_cli_collection.py](../../../tests/test_cli_collection.py) change only the assertions on error lines #frontend-role
    - Presentation · 4.0h
    - needs FE-1 · completes C5, S5, S8, S11, S23
    - Tests
        - #unit_test — `test_info_failures_oneCleanLine` — unreachable server (mocked transport), 500 body with control characters, non-object body; with and without `--json`
        - #unit_test — `test_info_emptyName_refusedBeforeRequest` — `info ""` sends nothing
        - #integration_test — `test_info_rejectedKey_oneCleanLine` — through `cli_against_app`; with and without `--json`
        - #integration_test — `test_slashName_refusedBeforeRequest` — all four commands through `cli_against_app` with `<stored>/documents` (answers `200` today)
        - #integration_test — `test_info_oddNames_notFound` — `?`, `#` and dot-only names never show another collection or route
- [x] **T-3** — e2e and manual: an operator diagnoses collections from the CLI text, in `test_collection_info_e2e.py` with a checklist file `test_collection_info_manual_checklist.md` #tester-role
    - — · 3.0h
    - needs FE-2, FE-3 · completes S21, S23
    - Tests
        - #e2e_test — `test_e2e_infoTextRowsPerKind` — stored, direct-ingest and unsearchable collections
        - #e2e_test — `test_e2e_infoRejectedKey_exit1` — one stderr line, empty stdout
        - #manual_test — Terminal readability — `info` rows with a long path are readable on a real terminal (non-automatable: visual judgement, `CliRunner` has no terminal width)

### Phase 4 · Find collections one way: the list

- [x] **BE-6** — Router takes metadata from its caller only: delete `fetch_metadata`, `search_url`, `invalidate`, `_FETCH_TIMEOUT`, `_ROUTING_FIELDS` and the `httpx`/`json` imports from [router.py](../../../archon_search/router.py), `select` and `get_pre_context` reading the seeded list (none seeded = empty); drop the argument in [route_service.py](../../../archon_search/services/route_service.py), [explain_service.py](../../../archon_search/services/explain_service.py) (with `_ROUTER_SEARCH_URL`) and [runner.py](../../../archon_search/eval/runner.py); update [test_router.py](../../../tests/test_router.py) (patches move to `initial_metadata`; the fetch-only tests go), [test_routing_integration.py](../../../tests/integration/test_routing_integration.py), [test_http_multi_collection.py](../../../tests/integration/test_http_multi_collection.py) and the docstring in [benchmark_routing_latency.py](../../../tests/benchmark_routing_latency.py); in [test_collection_meta.py](../../../tests/test_collection_meta.py) delete the test of `_ROUTING_FIELDS` and its import; remove the `router.httpx` patch in [test_routes_route_characterization.py](../../../tests/test_routes_route_characterization.py) #backend-role
    - Use Case · 4.0h
    - needs K1 · completes S20
    - Tests
        - #unit_test — `test_router_noSeed_emptyShortlist` — no HTTP client is built or called
        - #unit_test — `test_router_seeded_sameRankingTiers` — a fixed expected ranking over fixed metadata
- [x] **BE-7** — Remove MCP `get_collections_meta`: the tool, `CollectionMetaMcpSchema`, `_CollectionPublicFields`, `_public_fields` and `UNTRUSTED_DESCRIPTION_NOTE` from [mcp.py](../../../archon_search/server/mcp.py) and [mcp_schemas.py](../../../archon_search/server/mcp_schemas.py), the tool count in the `create_app` docstring, its claim in [registry.py](../../../tests/parity/registry.py) with BE-4's pin in [test_parity.py](../../../tests/parity/test_parity.py), the count sentences and `get_collections_meta` tool row of [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md) and [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) (checked by [test_mcp_tool_count_docs.py](../../../tests/test_mcp_tool_count_docs.py)), and the tool list and counts (26 with a key store, 22 without) in [README.md](../../../README.md) and [AGENTS.md](../../../AGENTS.md). Counts: [test_readme_contract.py](../../../tests/test_readme_contract.py), [test_mcp_export.py](../../../tests/test_mcp_export.py), [test_mcp_explain.py](../../../tests/server/test_mcp_explain.py), [test_mcp_update_collection.py](../../../tests/server/test_mcp_update_collection.py), [test_mcp_slice1_be3.py](../../../tests/integration/test_mcp_slice1_be3.py), [test_lcd_be32_mcp_description_tools.py](../../../tests/integration/test_lcd_be32_mcp_description_tools.py), [test_job_resume_cancel.py](../../../tests/smoke/test_job_resume_cancel.py) (smoke: not in CI). Tool calls: [test_mcp.py](../../../tests/test_mcp.py), [test_mcp_schemas.py](../../../tests/test_mcp_schemas.py), [test_be26_description_read_exposure.py](../../../tests/test_be26_description_read_exposure.py), [test_mcp_error_responses.py](../../../tests/server/test_mcp_error_responses.py), [test_mcp_fail_closed.py](../../../tests/server/test_mcp_fail_closed.py), [test_mcp_namespace_propagation_be5.py](../../../tests/server/test_mcp_namespace_propagation_be5.py), [test_no_internal_error_leak_mcp.py](../../../tests/server/test_no_internal_error_leak_mcp.py), [test_be26_mcp_description_fields.py](../../../tests/integration/test_be26_mcp_description_fields.py), [test_lcd_t5_first_description_e2e.py](../../../tests/integration/test_lcd_t5_first_description_e2e.py), [test_mcp_error_result_schema.py](../../../tests/integration/test_mcp_error_result_schema.py), [test_mcp_slice2_be7.py](../../../tests/integration/test_mcp_slice2_be7.py), [test_mcp_smoke_t1.py](../../../tests/integration/test_mcp_smoke_t1.py) #backend-role
    - Interface Adapter · 5.0h
    - needs BE-4, BE-5, BE-6 · completes C4, S19
    - Tests
        - #unit_test — `test_toolCount_26WithKeys_22Without` — `create_app` with and without a key store
        - #integration_test — `test_getCollectionsMeta_unknownTool` — absent from `tools/list`, calling it is MCP's unknown-tool error
        - #integration_test — `test_collectionTools_warnDescriptionIsData` — the four tool descriptions
- [x] **T-4** — e2e and manual: the upgraded tool surface, in `test_collection_info_e2e.py` and the checklist file #tester-role
    - — · 3.0h
    - needs BE-7 · completes S19
    - Tests
        - #e2e_test — `test_e2e_toolSurfaceAfterUpgrade` — no `get_collections_meta` (calling it is an unknown-tool error), 26 tools, the four collection tools warn that `description` is data, `route` still answers
        - #manual_test — Installed server, real agent — detail on all three interfaces and one MCP edit by a real agent (non-automatable: real LLM client and service-managed server)

### Phase 5 · Close-out

- [ ] **T-5** — Project close-out and acceptance fact-check #tester-role
    - — · 8.0h
    - needs all prior tasks · completes (acceptance gate)
    - Tests
    - Duties
        - Update all documentation per [09_collection_info-team-plan.md](./09_collection_info-team-plan.md)'s "Documentation update" section, including the new ADR and the [BREAKING.md](../../../BREAKING.md) entry and index row with every item of the plan's Tester "Done when"; tick roadmap S9 in [roadmap.md](./roadmap.md); follow the [learnings.md](../../../learnings.md) rules of [CLAUDE.md](../../../CLAUDE.md).
        - Fix all build and lint warnings, if any (`uvx ruff@0.17.3 check .`).
        - Run the full test suite and the local smoke lane; fix every failing test, including any unrelated to this feature; the existing `collection info` smoke assertions in [test_cli.py](../../../tests/smoke/test_cli.py) and [test_docker_cli.py](../../../tests/smoke/docker/test_docker_cli.py) stay green.
        - Validate every Acceptance criterion of the plan one-by-one with a fact check — no assumptions; confirm each is genuinely done.

**Critical path:** K1 → BE-1 → BE-2 → BE-3 → BE-5 → BE-7 → T-4 → T-5 (39.0h of 65.0h).
