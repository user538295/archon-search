---
feature: Ingest on REST, MCP and CLI
plan: 15_ingest-team-plan.md
status: draft
---

# 15-INGEST · Ingest on REST, MCP and CLI — Task Breakdown

**Story Points:** 20 — estimated 2027-01-01 with /estimate

**How to read this file**

- This is the **order view** for the team plan: every task is a single-role checkbox in execution order, opening with a dependency graph.
- **Phases are vertical slices**: each delivers a working end-to-end increment, not a horizontal layer. No separate "integrate" phase. Sliced with the `vertical-slicer` skill.
- Each task carries the **role tag at the end of its title line**, then sub-bullets: **layer · estimate** (decimal hours), **needs · completes**, and a **Tests** block. **needs** = predecessor tasks; **completes** = the scenario `S#` (from the plan) it makes true or contributes to, or the contract `C#` it realises.
- **Tests** are tagged by level. **Unit and integration tests belong to the implementing dev** (test-first); **e2e and manual tests are the tester's tasks**. The close-out task writes no tests.
- Every task is one commit and leaves the default test suite green: it updates or deletes the existing tests its own change breaks, never re-pins them. The test files named in a task are the known ones, not a promise that no other breaks.
- A new `ServiceErrorKind` needs its row in every exhaustive REST error table in the same commit; [test_service_error.py](../../../tests/services/test_service_error.py) pins the closed set.
- A task that changes a wire text pinned by [test_sanitized_wire_text_docs.py](../../../tests/test_sanitized_wire_text_docs.py) updates the quoting docs, [BREAKING.md](../../../BREAKING.md) and its [index](../../MigrationGuide/03_breaking_changes_index.md) row in the same commit. **Tag no release before T-7 is done:** the rest of the entry is written there.
- Read [learnings.md](../../../learnings.md) before starting a task and note the entries you act on; update it after each task, as [CLAUDE.md](../../../CLAUDE.md) requires.
- IDs (`BE-#`/`FE-#`/`T-#`/`K#`) are this file's traceability thread; `S#`/`C#` are defined in the plan.
- **Rule:** edit your own tasks freely.

---

## References

- **Plan:** [15_ingest-team-plan.md](./15_ingest-team-plan.md) — contracts, scenarios, architecture, allocation. **Always read the plan before you start planning the next task** — it holds the context this file only cites (`S#`/`C#`).
- **Brief:** [15_ingest-brief.md](./15_ingest-brief.md) — the source feature brief behind the plan.

---

## Task Breakdown

Single-role tasks in execution order, grouped into **vertical slices**.

### Dependency graph

```mermaid
flowchart LR
  K1([K1 · align])
  subgraph P1["Phase 1 · Agent adds prepared text"]
    BE1["BE-1 source, reason, mcp"]
    BE2["BE-2 service: text"]
    BE14["BE-14 one write per document"]
    BE3["BE-3 ingest_documents"]
    T1["T-1 e2e text"]
  end
  subgraph P2["Phase 2 · Agent loads server files by REST rules"]
    BE4["BE-4 service: paths"]
    BE5["BE-5 MCP file + directory"]
    BE6["BE-6 drop default collection"]
    T2["T-2 e2e MCP"]
  end
  subgraph P3["Phase 3 · REST client by the same rules, with a pattern"]
    BE7["BE-7 move job helpers"]
    BE8["BE-8 lock rule"]
    BE9["BE-9 move ingest task"]
    BE10["BE-10 submit + REST"]
    BE11["BE-11 glob_pattern + retry"]
    T3["T-3 e2e three interfaces"]
  end
  subgraph P4["Phase 4 · Caller sees what was not added"]
    BE12["BE-12 job item list"]
    FE1["FE-1 shared helpers"]
    FE2["FE-2 --wait exit 3"]
    T4["T-4 e2e not added"]
  end
  subgraph P5["Phase 5 · Operator has the same choices"]
    FE3["FE-3 --documents"]
    FE4["FE-4 pattern, ttl, scope"]
    BE13["BE-13 parity"]
    T5["T-5 e2e CLI + refusals"]
    T6["T-6 smoke + manual"]
  end
  T7([T-7 · close-out])

  K1 --> BE1 & BE7 & BE8 & FE1
  BE1 --> BE2 & BE14
  BE14 --> BE3
  BE2 --> BE3 & BE4
  BE3 --> T1 & BE5
  BE4 --> BE5 & BE9
  BE5 --> BE6 & BE10 & BE13 & T2 & T3 & T4 & T5
  BE7 --> BE9
  BE8 --> BE9
  BE9 --> BE10 & BE12
  BE10 --> BE11 & FE3
  BE11 --> T3 & FE4
  BE12 --> FE2
  FE1 --> FE2 & FE3 & FE4
  FE2 --> T4
  FE3 --> FE4 & BE13 & T5
  FE4 --> BE13 & T5
  T1 --> T5
  T2 --> T5
  T5 --> T6
  T1 --> T7
  T2 --> T7
  T3 --> T7
  T4 --> T7
  T6 --> T7
  BE6 --> T7
  BE13 --> T7
```

### Phase 0 · Kickoff *(prerequisite; the one cross-cutting step)*

- [x] **K1** — Agree the contracts and scenarios #team
    - — · 1.0h
    - completes C1, C2, C3, C4, C5
    - Tests

### Phase 1 · An agent adds prepared text to a named collection *(walking skeleton: one call, one result per document)*

- [x] **BE-1** — Give every pipeline result its `source_path` and a path-free reason, and add `"mcp"` as an `ingested_by` value #backend-role
    - Entity (with Use Case and Interface Adapter) · 4.0h
    - needs K1 · completes C1, S39
    - `IngestedBy` and `IngestResult` in [_types.py](../../../archon_search/_types.py) (`source_path` defaulted), `INGESTED_BY_VALUES` in [constants.py](../../../archon_search/constants.py); the header parser and `normalize_ingested_by` follow.
    - In [pipeline.py](../../../archon_search/pipeline.py): set `source_path` on every result, give the two busy-while-writing returns a fixed reason, drop the path from the parse and file-size reasons. `IngestResultSchema` of [mcp_schemas.py](../../../archon_search/server/mcp_schemas.py) (`extra="forbid"`) gains the field here.
    - The new enum value changes both OpenAPI snapshots ([server](../../../tests/server/openapi_snapshot.json), [contract](../../../tests/contract/openapi_snapshot.json)) and [openapi.json](../../../openapi.json): regenerate them here.
    - The two reworded reasons are pinned wire texts: update their cases, quoting docs, [BREAKING.md](../../../BREAKING.md) and the index row here.
    - Update [test_types_ingested_by.py](../../../tests/test_types_ingested_by.py), [test_pipeline_ingest.py](../../../tests/pipeline/test_pipeline_ingest.py), [test_pipeline_size_guard_be3.py](../../../tests/pipeline/test_pipeline_size_guard_be3.py), [test_mcp_schemas.py](../../../tests/test_mcp_schemas.py), [test_mcp_error_responses.py](../../../tests/server/test_mcp_error_responses.py) and [test_mcp_ingest_file_too_large_be5.py](../../../tests/server/test_mcp_ingest_file_too_large_be5.py) (exact result shapes), [test_no_internal_error_leak_mcp.py](../../../tests/server/test_no_internal_error_leak_mcp.py) and [test_sanitized_wire_text_docs.py](../../../tests/test_sanitized_wire_text_docs.py).
    - Tests
        - #unit_test — `test_everyResult_namesItsSource` — file, folder and document results, `invalid_document` included
        - #unit_test — `test_reasons_neverRepeatThePath` — parse error, unknown size, busy collection
        - #integration_test — `test_restHeader_mcpKept_unknownRecordsHttp` — S39

- [x] **BE-2** — Create `IngestService.ingest` and `run` for prepared text, with its command, checks, refusals and container builder #backend-role
    - Use Case · 8.0h
    - needs BE-1 · completes C1, S4, S5, S12, S16, S17, S19, S23
    - New `ingest_service.py` and `ingest_command.py` in [services](../../../archon_search/services); `build_ingest_service_from_state` in [container.py](../../../archon_search/services/container.py). The checks stay out of [validators.py](../../../archon_search/services/validators.py), which [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py) bans from the ingest route.
    - One copy of the collection, TTL and scope checks: limits to [constants.py](../../../archon_search/constants.py), and the `IngestRequest` validators of [routes_jobs.py](../../../archon_search/server/routes_jobs.py) call it. A boolean TTL is refused, as PATCH does: today `true` stores chunks that expire after one second.
    - Extend the shared collection-name text of [collections_service.py](../../../archon_search/services/collections_service.py) (C1). It is also PATCH's refusal: update [test_collections_service_update.py](../../../tests/services/test_collections_service_update.py) and record it in [BREAKING.md](../../../BREAKING.md).
    - Kinds in [service_error.py](../../../archon_search/services/service_error.py): invalid parameter, file too large, collection unavailable, with their table rows; `COLLECTION_UNAVAILABLE_CODE` moves there from [mcp.py](../../../archon_search/server/mcp.py).
    - `ingest` maps `CollectionOwnershipError` from `SearchStore.collection_writer` to collection unavailable: it is raised there, before `run`. A zero-chunk document becomes `error` "no text to index".
    - Tests
        - #unit_test — `test_textIngest_refusalOrder_changesNothing` — fields, shape and name, unsafe `source_path`, size, slot, writer (S17, S19, S23)
        - #unit_test — `test_textIngest_zeroChunkDocument_listedAsError` — empty and blank (S16)
        - #unit_test — `test_textIngest_slotAndWriterReleasedOnEveryExit` — success, refusal, embedder not ready, failure (S32)
        - #integration_test — `test_textIngest_replacesSameSourcePath_laterWins` — S4, S5

- [x] **BE-14** — Let only one write of a document run at a time, so overlapping loads cannot duplicate it #backend-role
    - Use Case · 4.0h
    - needs BE-1 · completes S4, S48
    - In [pipeline.py](../../../archon_search/pipeline.py) `_ingest_text`: one lock per collection (case-folded, as `lock_for` of [store.py](../../../archon_search/store.py)) and `doc_id`, held from `delete_document` through the last `ingest_chunks` batch and released before the graph work. The order is always document lock, then collection lock: no caller of `_ingest_text` can hold the collection lock, because the store writes inside take it. An entry nobody holds or waits for is dropped.
    - Covers every ingest through the pipeline: REST, MCP, sync, watcher and reindex.
    - Tests
        - #integration_test — `test_overlappingLoadsOfOneDocument_storeOneCopy` — two file loads and two text loads held at the write, then released (S48)
        - #unit_test — `test_documentLock_otherDocumentsNotBlocked_entryDroppedWhenIdle`

- [x] **BE-3** — Add the MCP `ingest_documents` tool and claim it in the S16 parity row #backend-role
    - Interface Adapter · 6.0h
    - needs BE-2, BE-14 · completes C4, S1, S11, S17, S30, S31, S32, S44
    - In [mcp.py](../../../archon_search/server/mcp.py): required `collection`, `chunk_ttl_seconds` and `chunk_scopes`, the C4 annotations, identity that fails closed, `"mcp"`, the whole call inside `_run_to_completion`.
    - Same commit, or the suite fails: [registry.py](../../../tests/parity/registry.py) (claim the tool, drop the MCP `documents` waiver), the tool counts in [test_mcp_tool_count_docs.py](../../../tests/test_mcp_tool_count_docs.py), [test_readme_contract.py](../../../tests/test_readme_contract.py), [test_mcp_export.py](../../../tests/test_mcp_export.py), [test_mcp_explain.py](../../../tests/server/test_mcp_explain.py), [test_mcp_update_collection.py](../../../tests/server/test_mcp_update_collection.py), [test_mcp_slice1_be3.py](../../../tests/integration/test_mcp_slice1_be3.py), [test_collection_info_e2e.py](../../../tests/integration/test_collection_info_e2e.py) and the smoke [test_job_resume_cancel.py](../../../tests/smoke/test_job_resume_cancel.py), with [README.md](../../../README.md), [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md) and [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md).
    - Tests
        - #integration_test — `test_mcpDocuments_resultPerDocument_inListOrder` — no server file behind any `source_path` (S1, S44)
        - #integration_test — `test_mcpDocuments_missingCollectionAndEmptyList_writeNothing`
        - #integration_test — `test_mcpDocuments_slotSharedWithRestAndAdd` — refused at the limit, and holds the last slot against them (S30, S31)
        - #integration_test — `test_mcpDocuments_disconnectMidCall_completesAndFreesSlot`
        - #integration_test — `test_mcpDocuments_ttlScopesOnRecords_badSourcePathAndColdEmbedder` — records carry expiry and tags; unsafe `source_path` refuses the list (S17); `embedder_not_ready` frees the slot (S32)

- [x] **T-1** — e2e: an agent adds prepared text #tester-role
    - — · 2.0h
    - needs BE-3 · completes S1
    - New file `test_ingest_interfaces_e2e.py` in [tests/integration](../../../tests/integration).
    - Tests
        - #e2e_test — `test_e2e_mcpDocuments_storedSearchableAndSayMcp` — S1

### Phase 2 · An agent loads a server file or folder by REST's rules *(named collection, same refusals, slot limit, records say `mcp`)*

- [x] **BE-4** — Extend `IngestService` to server paths: path, pattern, kind and size checks, folder run, progress #backend-role
    - Use Case · 8.0h
    - needs BE-2 · completes C1, S7, S10, S21, S22, S28, S37, S47
    - Order and texts from the `ingest` handler and `_dispatch_ingest` of [routes_jobs.py](../../../archon_search/server/routes_jobs.py); the glob refusal text sits beside `unsafe_path_detail` in [_path_safety.py](../../../archon_search/_path_safety.py). New path-not-found kind with its table rows.
    - `**/*` becomes `None` when the command is built. A missing path with kind `any` keeps today's locked stub-row write. The 5 s progress cut-off and the blank-folder-file read (in a thread) are here.
    - Make `_is_file_symlink` of [_path_safety.py](../../../archon_search/_path_safety.py) public; FE-4 uses it.
    - Tests
        - #unit_test — `test_pathIngest_refusalOrderAndTexts` — unsafe path and pattern, missing path, wrong kind, oversized single file (S10, S21, S22)
        - #unit_test — `test_zeroChunkFolderFile_blankStaysOk_nonBlankIsError` — S47
        - #unit_test — `test_progress_raisingOrStalled_endsProgressNotIngest` — S37
        - #integration_test — `test_folderRun_emptyAndTooManyFiles` — nothing loaded (S7, S28)

- [x] **BE-5** — Make `ingest_file` and `ingest_directory` thin adapters, and record `"mcp"` on `add_collection` #backend-role
    - Interface Adapter · 8.0h
    - needs BE-3, BE-4 · completes C4, S11, S18, S21, S22, S33, S34, S35, S36, S37, S38
    - In [mcp.py](../../../archon_search/server/mcp.py): required `collection`, shielded on every protocol era, stage timing keys kept, `_validate_ttl_and_scopes` deleted (the archive import tool still uses `_path_unsafe_message`). Correct the module docstring of [mcp_disconnect.py](../../../archon_search/server/mcp_disconnect.py), which says `ingest_*` can be cancelled explicitly.
    - Update [test_mcp_error_responses.py](../../../tests/server/test_mcp_error_responses.py), [test_mcp_ingest_503.py](../../../tests/server/test_mcp_ingest_503.py), [test_mcp_ingest_stage_timings.py](../../../tests/server/test_mcp_ingest_stage_timings.py), [test_mcp_embedder_dispatch.py](../../../tests/server/test_mcp_embedder_dispatch.py), [test_mcp_ingest_file_too_large_be5.py](../../../tests/server/test_mcp_ingest_file_too_large_be5.py), [test_no_wire_str_exc.py](../../../tests/test_no_wire_str_exc.py) and [test_mcp.py](../../../tests/test_mcp.py).
    - Also broken by the required collection, REST's texts, `path_not_found` and `"mcp"`: [test_ingest_non_admin_paths.py](../../../tests/server/test_ingest_non_admin_paths.py), [test_ingest_path_scope.py](../../../tests/server/test_ingest_path_scope.py), [test_reserved_folder_names.py](../../../tests/integration/test_reserved_folder_names.py), [test_ingest_too_many_files.py](../../../tests/server/test_ingest_too_many_files.py), [test_e2a_be5_mcp_ingest_ttl.py](../../../tests/test_e2a_be5_mcp_ingest_ttl.py), [test_mcp_error_result_schema.py](../../../tests/integration/test_mcp_error_result_schema.py) and [test_mcp_add_collection.py](../../../tests/integration/test_mcp_add_collection.py).
    - Tests
        - #integration_test — `test_mcpPathIngest_restTexts_nothingChanged` — no collection, wrong kind, missing path, unsafe path (S18, S21, S22)
        - #integration_test — `test_mcpPathIngest_ttlScopesAndMcpRecorded` — `add_collection` too (S11, S38)
        - #integration_test — `test_mcpIngest_sessionEndAndCancel_completeAndFreeSlot` — S33, S34
        - #integration_test — `test_mcpIngest_deleteBusy_foreignCollectionRefused` — all three kinds (S35, S36)

- [x] **BE-6** — Remove the MCP default collection #backend-role
    - Frameworks & Drivers · 4.0h
    - needs BE-5 · completes S18
    - Drop `default_collection` from `create_app` and `create_mcp_http_app` in [mcp.py](../../../archon_search/server/mcp.py) and [app.py](../../../archon_search/server/app.py); delete `first_listed_collection_name` of [sync.py](../../../archon_search/sync.py).
    - `default_collection` is the second positional parameter, so every `create_app(pipeline, "…")` call breaks: about 30 test files (search for that call), and the shared helpers [_fastmcp_stub.py](../../../tests/_fastmcp_stub.py) and [_mcp_tools.py](../../../tests/_mcp_tools.py). [test_sync.py](../../../tests/test_sync.py) imports the deleted function.
    - Tests
        - #unit_test — `test_mcpFactories_takeNoDefaultCollection`

- [x] **T-2** — e2e: MCP refusals, slot limit, disconnect and recorded interface #tester-role
    - — · 6.0h
    - needs BE-5 · completes S18, S30, S33, S38
    - New files `test_ingest_refusals_e2e.py` and `test_ingest_disconnect_e2e.py` in [tests/integration](../../../tests/integration); the socket server of [_uvicorn_server.py](../../../tests/_uvicorn_server.py).
    - A plain disconnect on the session protocol passes even today: only the sessionless and session-`DELETE` variants prove the shielding.
    - Tests
        - #e2e_test — `test_e2e_mcpWithoutCollection_writesNothing` — S18
        - #e2e_test — `test_e2e_mcpAtIngestLimit_busyNothingChanges` — all three tools (S30)
        - #e2e_test — `test_e2e_mcpDisconnectAndSessionEnd_ingestCompletes` — session and sessionless, three tools, with folder progress (S33)
        - #e2e_test — `test_e2e_addCollection_recordsPerInterface` — S38

### Phase 3 · A REST client loads by the same rules and narrows a folder by pattern *(REST, CLI path and MCP end in the same files)*

- [x] **BE-7** — Move the job status helpers and model warm-up to `services/` #backend-role
    - Use Case · 3.0h
    - needs K1 · completes C2
    - New `job_status.py` (status helpers and `JOB_SUPERSEDED_DETAIL` from [routes_jobs.py](../../../archon_search/server/routes_jobs.py)) and `job_warmup.py` (replaces [_job_warmup.py](../../../archon_search/server/_job_warmup.py)) in [services](../../../archon_search/services).
    - Repoint [routes_collections.py](../../../archon_search/server/routes_collections.py), [routes_graph.py](../../../archon_search/server/routes_graph.py), [routes_sync.py](../../../archon_search/server/routes_sync.py), [_collection_job.py](../../../archon_search/server/_collection_job.py), [routes_export.py](../../../archon_search/server/routes_export.py); delete the three stale edges in [test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py); repoint the warm-up patches.
    - Tests importing `JOB_SUPERSEDED_DETAIL` from the route: [test_csp120_be3_sync_route.py](../../../tests/server/test_csp120_be3_sync_route.py), [test_be2_rebuild_route.py](../../../tests/integration/test_be2_rebuild_route.py), [test_routes_collections.py](../../../tests/test_routes_collections.py).
    - Tests
        - #unit_test — `test_finishRequestedCancel_andRefusedClaim` — behaviour of the moved helpers

- [x] **BE-8** — One bounded collection lock rule for ingest, add and delete #backend-role
    - Use Case · 3.0h
    - needs K1 · completes C1
    - New `collection_lock.py` in [services](../../../archon_search/services): ownership check optional, `STORE_BUSY`. [_ingest_lock.py](../../../archon_search/server/_ingest_lock.py) wraps it and keeps its 503 body; `CollectionRegistryService._acquire_lock` in [collection_registry_service.py](../../../archon_search/services/collection_registry_service.py) goes.
    - Update [test_routes_collections.py](../../../tests/test_routes_collections.py), which patches the removed method, and [test_routes_ingest_503.py](../../../tests/test_routes_ingest_503.py).
    - Tests
        - #unit_test — `test_lock_timeoutIsStoreBusy_foreignNamespaceTakesNone`

- [x] **BE-9** — Move the ingest job task to `services/`, run it through `IngestService.run`, and widen `CollectionRuntime` to any ingest job #backend-role
    - Use Case (with Interface Adapter) · 10.0h
    - needs BE-4, BE-7, BE-8 · completes C2, S28, S46
    - Write characterization tests of status, error text and lock release first.
    - New `ingest_job.py` in [services](../../../archon_search/services) merges `_default_ingest_task` and `_default_ingest_task_with_lock`. The job error is the `ServiceError` detail except store busy; the test hook's raw errors are still handled.
    - [collection_runtime.py](../../../archon_search/services/collection_runtime.py): `JobIngest` replaces `AddedFolderIngest`, lock may be `None`. [_collection_runtime.py](../../../archon_search/server/_collection_runtime.py) picks hook, `run` or stub; [app.py](../../../archon_search/server/app.py) drops `_prepare_added_folder_ingest`.
    - The route (still holding its checks) and the retry dispatcher run through the port; the dispatcher keeps validating the stored options. [collection_registry_service.py](../../../archon_search/services/collection_registry_service.py) builds `JobIngest`; [test_collection_registry_service.py](../../../tests/services/test_collection_registry_service.py) and [test_rest_add_collection.py](../../../tests/integration/test_rest_add_collection.py) import the replaced type.
    - Update [test_routes_jobs.py](../../../tests/test_routes_jobs.py) (bare retry state), [test_routes_collections.py](../../../tests/test_routes_collections.py), [test_collection_runtime.py](../../../tests/server/test_collection_runtime.py), [test_ingest_too_many_files.py](../../../tests/server/test_ingest_too_many_files.py), [test_ingest_concurrency_cap.py](../../../tests/server/test_ingest_concurrency_cap.py), [test_no_internal_error_leak_jobs.py](../../../tests/test_no_internal_error_leak_jobs.py), [test_no_wire_str_exc.py](../../../tests/test_no_wire_str_exc.py) and [test_be20_whole_row_writers.py](../../../tests/integration/test_be20_whole_row_writers.py).
    - Tests
        - #unit_test — `test_runIngestJob_claimRunFinish_releasesLock` — done, failed, cancelled, unstarted (S46)
        - #unit_test — `test_runIngestJob_errorTextPerRefusal` — S28
        - #integration_test — `test_restAddAndRetry_runThroughThePort_unchanged` — S46

- [x] **BE-10** — Add `IngestService.submit` and cut REST `POST /ingest` over to it #backend-role
    - Interface Adapter (with Use Case) · 8.0h
    - needs BE-5, BE-9 · completes C1, C3, S12, S13, S17, S19, S20, S21, S23, S29, S43
    - Write characterization tests of the ticket, status codes and texts first.
    - The route parses `X-Ingested-By`, calls `submit` and maps errors: `413` stays nested, busy answers keep `Retry-After`, new request rules answer `422` with a string detail. `submit` works without store state, as the route does today; with no store there is no stored name to exempt and no lock.
    - `{"collection": …}` alone gets `202` today and is now refused: update [test_routes_jobs.py](../../../tests/test_routes_jobs.py), [test_routes_e2e.py](../../../tests/test_routes_e2e.py), [test_routes_ingest_503.py](../../../tests/test_routes_ingest_503.py), [test_store_lock.py](../../../tests/test_store_lock.py) and [test_openapi_schema.py](../../../tests/server/test_openapi_schema.py).
    - Regenerate both OpenAPI snapshots ([server](../../../tests/server/openapi_snapshot.json), [contract](../../../tests/contract/openapi_snapshot.json)) if they change.
    - Tests
        - #integration_test — `test_restIngest_validRequestsUnchanged` — S43
        - #integration_test — `test_restIngest_newRefusals_422StringDetail_noJob` — both, neither, empty list, invalid name, unsafe `source_path` (S13, S17, S19)
        - #integration_test — `test_restIngest_storedDunderName_stillLoads` — a stored `__` or trailing `_` name (S19)
        - #integration_test — `test_restIngest_pathAndSizeRefusals_likeMcp` — S12, S20, S23; missing path still leaves a failed job (S21)
        - #integration_test — `test_oversizedBody_refusedOnRestAndMcp` — S29

- [x] **BE-11** — Take `glob_pattern` on REST, store it, replay it on retry and key maintenance by it #backend-role
    - Interface Adapter (with Entity and Frameworks & Drivers) · 6.0h
    - needs BE-10 · completes C2, C3, S6, S8, S9, S40, S41, S42, S45
    - `IngestOptions` in [types.py](../../../archon_search/types.py); [store.py](../../../archon_search/jobs/store.py) of the job store loads it and leaves the key out when empty; `_retry_key` and `latest` in [maintenance_loop.py](../../../archon_search/jobs/maintenance_loop.py); the dispatcher in [routes_jobs.py](../../../archon_search/server/routes_jobs.py). Regenerate the [REST C3 OpenAPI file](../../../tsp_contract/15_ingest-c3-rest-ingest.openapi.yaml) only if the contract changed.
    - Update both OpenAPI snapshots.
    - Tests
        - #unit_test — `test_storedOptions_oldRowLoads_noKeyWithoutPattern` — S41
        - #unit_test — `test_retryKey_patternsSeparate_unpatternedSuccessSettlesAll` — S45
        - #integration_test — `test_restPattern_folderOnly_refusedWithFileOrDocuments` — S6, S8, S9
        - #integration_test — `test_maintenanceRetry_replaysPattern_neverRetriesText` — S40, S42

- [x] **T-3** — e2e: one folder, three interfaces; manual upgrade #tester-role
    - — · 4.0h
    - needs BE-5, BE-11 · completes S3, S41
    - Manual results go into a new `test_ingest_manual_checklist.md` in [tests/integration](../../../tests/integration).
    - Tests
        - #e2e_test — `test_e2e_sameFolder_sameFilesOnRestCliMcp` — S3
        - #manual_test — Upgrade over an old data dir — previous release creates a failed path job with scopes, an MCP record and a job with `file_results`; the new server retries, shows and keeps them; a downgrade reads `mcp` as `cli` (non-automatable: needs the previous release installed and run over the same data dir)

### Phase 4 · A caller sees every file or document that was not added *(results, job, CLI exit code)*

- [x] **BE-12** — List every item not added in the job result, with path and reason #backend-role
    - Use Case · 4.0h
    - needs BE-9 · completes C2, S16, S24, S25, S47
    - In `ingest_job.py`: every non-`ok` result, not only coded ones, with `source_path` and `error`; never capped. [test_e0d_t1_rest_cli_dir_e2e.py](../../../tests/integration/test_e0d_t1_rest_cli_dir_e2e.py) reads the list by `doc_id` and stays green.
    - Tests
        - #unit_test — `test_jobResult_listsEveryNotOkItem_absentWhenAllAdded`
        - #integration_test — `test_folderJob_oversizedUnparsableBusy_listedWithReason` — S24, S25
        - #integration_test — `test_folderJob_blankFileNotListed_textlessListed` — S16, S47

- [x] **FE-1** — Move `ingest` to the shared CLI helpers, so a refusal prints the server's own text #frontend-role
    - Presentation · 3.0h
    - needs K1 · completes C5
    - In [ingest.py](../../../archon_search/cli/ingest.py) use `_send_or_exit` with the lock-wait timeout, `_error_message` and `_object_body_or_exit` of [_helpers.py](../../../archon_search/cli/_helpers.py), as `collection add` does; keep the ticket and completion lines.
    - Update [test_ingest_fe5.py](../../../tests/cli/test_ingest_fe5.py) and [test_cli_260_connection_refused_ux.py](../../../tests/test_cli_260_connection_refused_ux.py); give the mocked response of [test_e0d_t1_rest_cli_dir_e2e.py](../../../tests/integration/test_e0d_t1_rest_cli_dir_e2e.py) real headers.
    - Tests
        - #unit_test — `test_ingest_refusalPrintsServerText` — `400`, `413`, `422`, `503` with `Retry-After`, exit 1
        - #unit_test — `test_ingest_unexpectedTicketShape_exit1`

- [x] **FE-2** — Report a partial load on `--wait`: print each item not added and exit 3 #frontend-role
    - Presentation · 3.0h
    - needs FE-1, BE-12 · completes C5, S26, S27
    - In [ingest.py](../../../archon_search/cli/ingest.py) after `_poll_job`; a new exit-3 constant; lines to stderr with control characters removed; `doc_id` and `code` for entries of an older server.
    - Tests
        - #unit_test — `test_wait_partial_printsEveryItem_exit3` — old entry shape too (S26)
        - #unit_test — `test_wait_full_failed_ctrlC` — S27
        - #integration_test — `test_cliWait_againstApp_partialExit3` — a blank folder file alone exits 0 (S47)

- [x] **T-4** — e2e: nothing is silently missing #tester-role
    - — · 3.0h
    - needs BE-5, FE-2 · completes S24, S26
    - New file `test_ingest_not_added_e2e.py` in [tests/integration](../../../tests/integration).
    - Tests
        - #e2e_test — `test_e2e_oversizedFolderFile_listedOnMcpAndJob` — others loaded (S24)
        - #e2e_test — `test_e2e_cliWaitPartialLoad_exit3ListsAll` — S26

### Phase 5 · A CLI operator has the same choices: prepared text, pattern, expiry, tags *(and every refusal matches on all three)*

- [x] **FE-3** — Add `ingest --documents` #frontend-role
    - Presentation · 4.0h
    - needs FE-1, BE-10 · completes C5, S2, S13, S14, S15, S44
    - In [ingest.py](../../../archon_search/cli/ingest.py), checked before the API key is read: `--documents` with `--path` or without `--collection` is a usage error; neither prints `Error: give path or documents`. Use `click.Path(readable=False)` so an unreadable file exits 1, not click's 2. Derive the collection only when `--collection` is omitted (`is None`): today `""` is silently replaced.
    - Drop the CLI `documents` waiver in [registry.py](../../../tests/parity/registry.py); update [test_config_cmd.py](../../../tests/cli/test_config_cmd.py) and [test_ingest_fe5.py](../../../tests/cli/test_ingest_fe5.py), which pin the old no-path text.
    - Tests
        - #unit_test — `test_documents_conflictsAndBadFile_sendNothing` — S14, S15
        - #unit_test — `test_documents_listSentAsIs_emptyIncluded` — S13
        - #integration_test — `test_cliDocuments_againstApp_storedAsCli` — `source_path` naming no file (S2, S44)

- [ ] **FE-4** — Add `--glob-pattern`, `--ttl` and `--scope`, and send a symlinked file as the link #frontend-role
    - Presentation · 4.0h
    - needs FE-1, FE-3, BE-11 · completes C5, S6, S8, S9, S10, S11, S12, S20
    - In [ingest.py](../../../archon_search/cli/ingest.py): send only given options; for a file or dangling symlink resolve the parent only, with the server's own predicate from [_path_safety.py](../../../archon_search/_path_safety.py) (made public in BE-4). The `--glob-pattern` help says to quote it, and that `**/*.md` reaches subfolders.
    - Tests
        - #unit_test — `test_options_sentOnlyWhenGiven`
        - #unit_test — `test_symlinkedFileSentAsLink_symlinkedFolderFollowed`
        - #integration_test — `test_cliOptions_reachRecords` — S6, S11
        - #integration_test — `test_cliRefusals_sameTextAsRest` — S8, S9, S10, S12, S20

- [ ] **BE-13** — Close the S16 parity row and guard the adapters #backend-role
    - Interface Adapter · 4.0h
    - needs BE-5, FE-3, FE-4 · completes C1
    - Name the service methods in [registry.py](../../../tests/parity/registry.py); add ingest request and result tables to [field_registry.py](../../../tests/parity/field_registry.py) (`--wait` is a transport exemption; the add-collection waiver no longer says MCP records `http`), with their collectors in [field_parity.py](../../../tests/parity/field_parity.py) and live test in [test_field_parity.py](../../../tests/parity/test_field_parity.py); scan the three MCP tools and the route in [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py).
    - Tests
        - #unit_test — `test_registry_s16Row_namesIngestService_noWaiver`
        - #unit_test — `test_ingestAdapters_holdNoIngestRule`

- [ ] **T-5** — e2e: CLI choices and refusals on all three, and a server that cannot read the files #tester-role
    - — · 8.0h
    - needs BE-5, FE-3, FE-4, T-1, T-2 · completes S2, S6, S10, S11, S20, S23, S44
    - In `test_ingest_interfaces_e2e.py` and `test_ingest_refusals_e2e.py`.
    - Tests
        - #e2e_test — `test_e2e_cliDocuments_storedAsRestDocuments` — S2
        - #e2e_test — `test_e2e_patternExpiryTags_onAllThree` — S6, S11
        - #e2e_test — `test_e2e_unsafePatternAndPath_sameTextOnAllThree` — admin and non-admin (S10, S20)
        - #e2e_test — `test_e2e_oversizedFileAndDocument_refusedOnAllThree` — S23
        - #e2e_test — `test_e2e_preparedText_noFileOnServer_searchable` — CLI and MCP (S44)
        - #manual_test — Container without a mount — CLI `--documents` and MCP `ingest_documents` load and are searchable; `--path` of a host file fails

- [ ] **T-6** — Real-server smoke, and a manual pass with a real agent and terminal #tester-role
    - — · 4.0h
    - needs T-5 · completes S1, S2, S3
    - New `test_ingest.py` in [tests/smoke](../../../tests/smoke), with its own collection names; add it to the smoke list in [CLAUDE.md](../../../tests/CLAUDE.md) and [200_testing_strategy.md](../../Architecture/200_testing_strategy.md).
    - Tests
        - #e2e_test — `test_smoke_ingest_documentsAndFolder_onAllThree` — real server, real models (S1, S2, S3)
        - #manual_test — Agent and terminal — an agent reads the tool descriptions, refusals and results; CLI output at 80 and 120 columns (non-automatable: an agent's judgement and human readability)

### Close-out

- [ ] **T-7** — Project close-out & acceptance fact-check #tester-role
    - — · 16.0h
    - needs all prior tasks · completes (acceptance gate)
    - Tests
    - Duties
        - Update all documentation per [15_ingest-team-plan.md](./15_ingest-team-plan.md)'s "Documentation update" section, the [BREAKING.md](../../../BREAKING.md) entry (the CLI error line `Error: <detail>`, the new no-input text, the boolean TTL refusal, and that a downgrade can also expire plain failed jobs of a patterned path) and the [roadmap.md](./roadmap.md) tick.
        - Fix all build / compiler warnings, if any (`uvx ruff@0.17.3 check .`).
        - Run the full test suite and the smoke tests of [tests/smoke](../../../tests/smoke); fix every failing test, including any unrelated to this feature.
        - Validate every Acceptance criterion one-by-one (from the plan) with a fact check — no assumptions; confirm each is genuinely done.

**Critical path:** K1 → BE-1 → BE-2 → BE-4 → BE-9 → BE-10 → BE-11 → FE-4 → T-5 → T-6 → T-7.
