---
feature: Reindex and reindex metadata on REST, MCP and CLI
plan: 16_reindex-team-plan.md
status: draft
---

# 16-REINDEX · Reindex and reindex metadata — Task Breakdown

**Story Points:** 40 — estimated 2027-01-01 with /estimate

**How to read this file**

- This is the **order view** for the team plan: every task is a single-role checkbox in execution order, opening with a dependency graph.
- **Phases are vertical slices**: each delivers a working end-to-end increment, not a horizontal layer. No separate "integrate" phase. Sliced with the `vertical-slicer` skill.
- Each task carries the **role tag at the end of its title line**, then sub-bullets: **layer · estimate** (decimal hours), **needs · completes**, notes, and a **Tests** block. **needs** = predecessor tasks; **completes** = the scenario `S#` (from the plan) it makes true or contributes to, or the contract `C#` it realises.
- **Tests** are tagged by level. **Unit and integration tests belong to the implementing dev** (test-first); **e2e and manual tests are the tester's tasks**. The close-out task writes no tests.
- Every task is one commit and leaves the default test suite green: it updates or deletes the existing tests its own change breaks, never re-pins them. The test files named in a task are the known ones, not a promise that no other breaks.
- **Release points:** Phases 1 and 2 are roadmap S18 and may be released once T-3 is done. **Tag no release from the start of BE-7 until T-11 is done:** before Phase 7 a model change can still mix two models or stay half switched.
- Roadmap S17 (Phases 3–7) starts only after [Re-reading a file keeps its tags and expiry date](../2026-12-31-020-reread-loses-scopes-and-expiry-brief.md) has shipped.
- Roadmap S16 ([tasks](./15_ingest-tasks.md)) moves the same job status helpers and collection lock. Whichever lands second reuses the other's `services/job_status.py` and `services/collection_lock.py` and adapts.
- Read [learnings.md](../../../learnings.md) before starting a task and note the entries you act on; update it after each task, as [CLAUDE.md](../../../CLAUDE.md) requires.
- IDs (`BE-#`/`FE-#`/`T-#`/`K#`) are this file's traceability thread; `S#`/`C#` are defined in the plan.
- **Rule:** edit your own tasks freely.

---

## References

- **Plan:** [16_reindex-team-plan.md](./16_reindex-team-plan.md) — contracts, scenarios, architecture, allocation. **Always read the plan before you start planning the next task** — it holds the context this file only cites (`S#`/`C#`).
- **Brief:** [16_reindex-brief.md](./16_reindex-brief.md) — the source feature brief behind the plan.

---

## Task Breakdown

Single-role tasks in execution order, grouped into **vertical slices**.

### Dependency graph

```mermaid
flowchart LR
  K1([K1 · align])
  subgraph P1["Phase 1 · Agent refreshes file details"]
    BE1["BE-1 job helpers"]
    BE2["BE-2 create under lock"]
    BE3["BE-3 start_task"]
    BE4["BE-4 service + REST"]
    BE5["BE-5 MCP reindex_metadata"]
    T1["T-1 e2e refresh"]
  end
  subgraph P2["Phase 2 · Operator reads refresh result as JSON"]
    FE1["FE-1 shared helpers"]
    FE2["FE-2 --json"]
    T2["T-2 e2e CLI"]
    T3["T-3 S18 release"]
  end
  subgraph P3["Phase 3 · Agent reindexes and trusts counts"]
    BE6["BE-6 per-file isolation"]
    BE7["BE-7 service + REST"]
    BE8["BE-8 MCP reindex_collection"]
    T4["T-4 e2e reindex"]
  end
  subgraph P4["Phase 4 · Operator sees counts and reasons"]
    FE3["FE-3 reindex --json"]
    FE4["FE-4 counts"]
    T5["T-5 e2e CLI"]
  end
  subgraph P5["Phase 5 · Model switches all or nothing"]
    BE9["BE-9 store switch"]
    BE10["BE-10 rebuild job"]
    BE11["BE-11 routing + description"]
    T6["T-6 e2e model change"]
  end
  subgraph P6["Phase 6 · Search and writes stay correct"]
    BE12["BE-12 rebuild mark"]
    BE13["BE-13 writer admission"]
    BE14["BE-14 consistent read"]
    T7["T-7 e2e during rebuild"]
  end
  subgraph P7["Phase 7 · Crash or restart stays consistent"]
    BE15["BE-15 quarantine"]
    BE16["BE-16 startup settle"]
    T8["T-8 e2e crash"]
    T9["T-9 smoke + manual"]
    T10["T-10 S17 docs"]
  end
  T11([T-11 · close-out])

  K1 --> BE1 & BE3 & FE1 & BE6
  BE1 --> BE2
  BE2 --> BE4
  BE3 --> BE4
  BE4 --> BE5
  BE5 --> T1 & T2
  FE1 --> FE2
  FE2 --> T2
  T1 --> T3
  T2 --> T3
  BE4 --> BE7
  BE6 --> BE7
  BE7 --> BE8
  BE8 --> T4 & FE4
  FE2 --> FE3
  FE3 --> FE4
  FE4 --> T5
  K1 --> BE9
  BE7 --> BE10
  BE9 --> BE10 & BE11 & BE12 & BE14
  BE8 --> T6
  BE10 --> T6 & BE13 & BE16
  BE11 --> T6
  BE12 --> BE13 & BE15
  FE4 --> T6
  BE13 --> T7
  BE14 --> T7 & BE15
  BE15 --> BE16
  BE16 --> T8
  T4 --> T9
  T5 --> T9
  T6 --> T9
  T7 --> T9
  T8 --> T9
  T9 --> T10
  T3 --> T11
  T10 --> T11
```

### Phase 0 · Kickoff *(prerequisite; the one cross-cutting step)*

- [x] **K1** — Agree the contracts and scenarios #team
    - — · 1.0h
    - completes C1, C2, C3, C4, C5, C6
    - Tests

### Phase 1 · An agent refreshes a collection's file details *(walking skeleton: roadmap S18, one implementation behind REST and MCP)*

- [x] **BE-1** — Move the job status helpers to `services/job_status.py` #backend-role
    - Use Case · 3.0h
    - needs K1 · completes C2
    - `_persist_job_status`, `_finish_requested_cancel`, `_is_cancelling`, `_log_refused_claim`, `_complete_refused_claim` and `JOB_SUPERSEDED_DETAIL` leave [routes_jobs.py](../../../archon_search/server/routes_jobs.py); repoint [routes_collections.py](../../../archon_search/server/routes_collections.py), [routes_graph.py](../../../archon_search/server/routes_graph.py), [routes_sync.py](../../../archon_search/server/routes_sync.py), [_collection_job.py](../../../archon_search/server/_collection_job.py).
    - Delete the `routes_graph`, `routes_sync` and `_collection_job` edges in [test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py); `routes_collections` keeps its edge until BE-7.
    - The logger name changes: follow it in [test_be3_community_rebuild_task.py](../../../tests/test_be3_community_rebuild_task.py), [test_csp120_be3_sync_route.py](../../../tests/server/test_csp120_be3_sync_route.py), [test_c1_bug_repros.py](../../../tests/test_c1_bug_repros.py), [test_routes_jobs.py](../../../tests/test_routes_jobs.py), [test_routes_collections.py](../../../tests/test_routes_collections.py) and [test_be2_rebuild_route.py](../../../tests/integration/test_be2_rebuild_route.py).
    - Tests
        - #unit_test — `test_finishRequestedCancel_andRefusedClaim` — behaviour of the moved helpers

- [x] **BE-2** — Move create-under-lock to `services/` as one transport-free function and delete `server/_collection_job.py` #backend-role
    - Use Case · 5.0h
    - needs BE-1 · completes C1
    - `create_collection_job`, `refuse_active_job_or_fail_legacy` and `MetaJobPointer` of [_collection_job.py](../../../archon_search/server/_collection_job.py). Refusals become `ServiceError`, not visible becomes `None`; the lock goes through `services/collection_lock.py` (`STORE_BUSY`).
    - Both callers are repointed and keep their bodies: the community rebuild of [routes_graph.py](../../../archon_search/server/routes_graph.py) (`404`, `409`, `500`, `503`) and `reindex_collection` of [routes_collections.py](../../../archon_search/server/routes_collections.py).
    - If S16 has not landed, create `collection_lock.py` as its BE-8 describes: [_ingest_lock.py](../../../archon_search/server/_ingest_lock.py) wraps it and `CollectionRegistryService._acquire_lock` goes, so the lock rule exists once.
    - `SERVICE_NOT_READY_DETAIL` moves to [_ingest_lock.py](../../../archon_search/server/_ingest_lock.py).
    - Keep: `409` answered before the lock wait and checked again under it; `discard_lock` after release when the row is gone; `CollectionLockNotHeldError` propagates.
    - Tests
        - #unit_test — `test_createUnderLock_refusalOrder_busyAndNotVisible`
        - #unit_test — `test_createUnderLock_pointerWriteFailure_bestEffortAndFatal`

- [x] **BE-3** — Add `start_task` to the `CollectionRuntime` port and its server side #backend-role
    - Use Case (with Interface Adapter) · 3.0h
    - needs K1 · completes C2
    - [collection_runtime.py](../../../archon_search/services/collection_runtime.py) and [_collection_runtime.py](../../../archon_search/server/_collection_runtime.py); the `slot` of `TrackTask` becomes optional. The end callback is attached to the task, so it also runs when the task is cancelled before its first step.
    - Fake runtimes in [test_collection_registry_service.py](../../../tests/services/test_collection_registry_service.py) gain the method.
    - Tests
        - #unit_test — `test_startTask_callbackOnce_doneRaisedCancelledUnstarted`
        - #unit_test — `test_startTask_startRaises_workNeverRuns`

- [x] **BE-4** — Create `ReindexService.reindex_metadata` and cut the REST refresh route over to it #backend-role
    - Use Case (with Interface Adapter) · 12.0h
    - needs BE-2, BE-3 · completes C1, C2, C4, S19, S21, S39, S40, S41, S42, S46, S48
    - Write characterization tests of the `202` body, statuses, texts and result keys first.
    - New `reindex_service.py` in [services](../../../archon_search/services) with its builders in [container.py](../../../archon_search/services/container.py). `_reindex_metadata_task`, `_record_metadata_reindex_done`, `_finished_empty_metadata_reindex`, `METADATA_REINDEX_FAILED_DETAIL` and `_REINDEX_METADATA_ACTIVE_STATUSES` leave [routes_collections.py](../../../archon_search/server/routes_collections.py); the route keeps only the readiness check, the command, the render and `_write_error_response`.
    - Keep: pointer cleared before the terminal status; a preview writes no row; a preview is refused while a writing refresh runs; a legacy `QUEUED` or `PENDING` job is failed as superseded; a visible collection without a row answers `DONE` with zero counts.
    - Repoint [test_routes_collections.py](../../../tests/test_routes_collections.py), [test_no_internal_error_leak_jobs.py](../../../tests/test_no_internal_error_leak_jobs.py), [test_be20_whole_row_writers.py](../../../tests/integration/test_be20_whole_row_writers.py), [test_csp120_be4_reindex_metadata_route.py](../../../tests/integration/test_csp120_be4_reindex_metadata_route.py), [test_jobs_resume_cancel_real_app.py](../../../tests/integration/test_jobs_resume_cancel_real_app.py) and [test_rest_patch_collection.py](../../../tests/integration/test_rest_patch_collection.py).
    - Tests
        - #unit_test — `test_refresh_refusals_alreadyRunningBusyNotRecorded_nothingChanged`
        - #integration_test — `test_refresh_whileOneRuns_refused_previewAsToday` — S21
        - #integration_test — `test_refresh_jobOrStartFailure_noRunningJob_nextAccepted` — S48
        - #integration_test — `test_restRefresh_validRequestUnchanged` — S46
        - #integration_test — `test_refresh_previewEmptyMissingFileAndLegacyValues` — S39, S40, S41, S42

- [x] **BE-5** — Add the MCP `reindex_metadata` tool and claim roadmap S18 in the parity registry #backend-role
    - Interface Adapter · 6.0h
    - needs BE-4 · completes C5, S18, S38, S47
    - In [mcp.py](../../../archon_search/server/mcp.py), on the pattern of `add_collection`: identity from the request, service built per call, run to the end across a disconnect, `render_job_outcome`, C5 annotations, not in `SEARCH_TOOL_NAMES`.
    - Same commit, or the suite fails: [registry.py](../../../tests/parity/registry.py) (set `service_method`, drop the MCP waiver), [field_registry.py](../../../tests/parity/field_registry.py), [test_field_parity.py](../../../tests/parity/test_field_parity.py), [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py) (the name `reindex_metadata` is shared by store, route, tool and service: do not ban it), and the tool counts 29/25 → 30/26 (one more if roadmap S16 landed) in [test_mcp_tool_count_docs.py](../../../tests/test_mcp_tool_count_docs.py), [test_readme_contract.py](../../../tests/test_readme_contract.py), [test_mcp_export.py](../../../tests/test_mcp_export.py), [test_mcp_explain.py](../../../tests/server/test_mcp_explain.py), [test_mcp_update_collection.py](../../../tests/server/test_mcp_update_collection.py), [test_mcp_slice1_be3.py](../../../tests/integration/test_mcp_slice1_be3.py), [test_collection_info_e2e.py](../../../tests/integration/test_collection_info_e2e.py), the smoke [test_job_resume_cancel.py](../../../tests/smoke/test_job_resume_cancel.py), the `create_app` docstring and the documents those tests read.
    - Tests
        - #integration_test — `test_mcpRefresh_previewAndNormalize_jobFollowedByGetJob` — S38
        - #integration_test — `test_mcpRefresh_foreignNamespaceAndUnknownName_notFound` — S18
        - #integration_test — `test_mcpRefresh_disconnect_jobCreatedAndRuns` — S47

- [x] **T-1** — e2e: an agent refreshes file details; every interface changes the same fields #tester-role
    - — · 4.0h
    - needs BE-5 · completes S18, S19, S38, S39
    - New file `test_reindex_interfaces_e2e.py` in [tests/integration](../../../tests/integration). Non-admin case: a tenant admin key adds the folder, a tenant non-admin key refreshes.
    - Tests
        - #e2e_test — `test_e2e_mcpRefresh_preview_writesNothing` — S38
        - #e2e_test — `test_e2e_refresh_sameFieldsOnRestMcpCli_tagsAndExpiryKept` — S39, touched file times
        - #e2e_test — `test_e2e_refresh_otherNamespaceNotFound_nonAdminAccepted` — S18, S19

### Phase 2 · A CLI operator reads the refresh result as JSON and sees why it was refused *(ends roadmap S18)*

- [x] **FE-1** — Move `collection reindex-metadata` to the shared CLI helpers, so a refusal prints the server's own text #frontend-role
    - Presentation · 3.0h
    - needs K1 · completes C6, S45
    - In [collection.py](../../../archon_search/cli/collection.py): `_collection_segment`, `_send_or_exit`, `_error_message` and `_object_body_or_exit` of [_helpers.py](../../../archon_search/cli/_helpers.py); keep the `httpx.post` call with the lock-wait timeout (pinned by [test_cli_collection.py](../../../tests/test_cli_collection.py)) and the submitted, counts and warnings lines.
    - Update [test_reindex_metadata_cli.py](../../../tests/cli/test_reindex_metadata_cli.py) (mocked responses need `headers`; no status code is printed any more) and the `reindex-metadata` refusal line of [test_patch_collection_e2e.py](../../../tests/integration/test_patch_collection_e2e.py).
    - Tests
        - #unit_test — `test_refreshCli_refusalsPrintServerText_exit1` — `404`, `409`, `503` with `Retry-After`
        - #unit_test — `test_refreshCli_nameEncoded_slashOrEmptySendsNothing`

- [x] **FE-2** — Add `--json` to `collection reindex-metadata` through one submit-and-follow helper #frontend-role
    - Presentation · 4.0h
    - needs FE-1 · completes C6, S44, S45
    - Follow `collection add` in [collection.py](../../../archon_search/cli/collection.py): `_poll_job_to_end` then `_exit_unless_done` in place of `_poll_job`; progress on stderr; ticket printed when polling fails or is interrupted.
    - Tests
        - #unit_test — `test_refreshCli_json_ticketAndFinishedJob_stdoutOnlyJson`
        - #unit_test — `test_refreshCli_json_failedRefusedPollFailure_exitCodes`
        - #integration_test — `test_refreshCli_realApp_jsonWaitAndNotFound` — new file `test_cli_collection_reindex_real_app.py`, through the bridge of [_cli_testclient_bridge.py](../../../tests/_cli_testclient_bridge.py)

- [x] **T-2** — e2e: `--json` on the refresh command #tester-role
    - — · 2.0h
    - needs BE-5, FE-2 · completes S44
    - The failed job needs an injected store failure (`SearchStore.reindex_metadata`).
    - Tests
        - #e2e_test — `test_e2e_cliRefreshJson_successRefusalFailedJob` — with and without `--wait`

- [x] **T-3** — Record the roadmap S18 smoke pass, write its documents and tick the roadmap #tester-role
    - — · 4.0h
    - needs T-1, T-2 · completes S39
    - Release gate of roadmap S18.
    - New `test_reindex.py` in [tests/smoke](../../../tests/smoke) with its own collection (never the shared `smoke` one); add it to the smoke lists in [tests/CLAUDE.md](../../../tests/CLAUDE.md) and [200_testing_strategy.md](../../Architecture/200_testing_strategy.md).
    - The roadmap S18 share of the plan's Documentation update list: [BREAKING.md](../../../BREAKING.md), its [index](../../MigrationGuide/03_breaking_changes_index.md), the dated S18 amendment of [ADR 20](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md), [55_chunk_metadata_and_enrichment.md](../../UserManual/55_chunk_metadata_and_enrichment.md), the API reference and component catalog rows, and the S18 tick in [roadmap.md](./roadmap.md).
    - Also what S18 makes stale: the service list of [CLAUDE.md](../../../CLAUDE.md), the tool list and count wherever [README.md](../../../README.md), [AGENTS.md](../../../AGENTS.md), [520_api_design_and_contracts.md](../../Architecture/520_api_design_and_contracts.md) and [120_services_and_integration_architecture.md](../../Architecture/120_services_and_integration_architecture.md) give them, and the deleted job-creation module named by [150_security_and_privacy_architecture.md](../../Architecture/150_security_and_privacy_architecture.md).
    - Tests
        - #e2e_test — `test_smoke_refreshMetadata_onARunningServer` — S39

### Phase 3 · An agent reindexes a collection and can trust the result *(re-read of the folder, REST and MCP)*

- [x] **BE-6** — Let the folder ingest isolate a failing file and stop between files #backend-role
    - Use Case · 6.0h
    - needs K1 · completes C2, S14, S29
    - Starts only after [2026-12-31-020](../2026-12-31-020-reread-loses-scopes-and-expiry-brief.md) has shipped, as does BE-9.
    - Opt-in on `ingest_directory` of [pipeline.py](../../../archon_search/pipeline.py); REST, MCP and sync callers keep today's abort. A result other than `ok` and a raised embed or write error both count as failed.
    - `_finalize_batch_ingest` does nothing today when no result is `ok`: finalize once any file was rewritten (old chunks deleted included), also after a cancel or failure. `IngestTooManyFilesError` is still raised before any work.
    - Tests
        - #unit_test — `test_isolatedFolderIngest_oneRaisingFile_othersDone_allCounted`
        - #unit_test — `test_isolatedFolderIngest_stopsBeforeNextFile_finalizesRewritten`
        - #unit_test — `test_folderIngest_withoutOptIn_unchanged`

- [x] **BE-7** — Add `ReindexService.reindex` (refusals, job creation, re-read job with honest counts) and cut the REST reindex route over to it #backend-role
    - Use Case (with Interface Adapter) · 16.0h
    - needs BE-4, BE-6 · completes C1, C2, C4, S12, S13, S14, S15, S16, S17, S20, S29, S30, S46, S48, S49
    - `_reindex_task`, `_claim_reindex`, `_end_reindex_cancelled_or_failed`, `_clear_reindex_job_id`, `REINDEX_FAILED_DETAIL` and their log context move from [routes_jobs.py](../../../archon_search/server/routes_jobs.py). A pending model keeps today's re-read with the target model here; BE-10 replaces it.
    - The route in [routes_collections.py](../../../archon_search/server/routes_collections.py) imports those symbols, so it turns thin in the same commit (readiness `503` kept) and its `routes_jobs` allowlist edge goes. Regenerate both OpenAPI snapshots ([server](../../../tests/server/openapi_snapshot.json), [contract](../../../tests/contract/openapi_snapshot.json)) and [openapi.json](../../../openapi.json).
    - A collection with no source folder is now refused: update [test_s22_single_file_ingest_reindexable.py](../../../tests/integration/test_s22_single_file_ingest_reindexable.py) and [test_s22_reindex_preserves_collection.py](../../../tests/integration/test_s22_reindex_preserves_collection.py). Also repoint [test_http_per_collection_model.py](../../../tests/integration/test_http_per_collection_model.py), [test_rest_patch_collection.py](../../../tests/integration/test_rest_patch_collection.py), [test_be20_whole_row_writers.py](../../../tests/integration/test_be20_whole_row_writers.py), [test_no_internal_error_leak_jobs.py](../../../tests/test_no_internal_error_leak_jobs.py), [test_routes_jobs.py](../../../tests/test_routes_jobs.py) and [test_routes_collections.py](../../../tests/test_routes_collections.py).
    - A writing metadata refresh is checked before the lock wait, because the refresh holds the lock for its whole run. Pointer write or `start_task` failure: job `FAILED`, pointer cleared, then `internal error`.
    - The folder walk treats a missing folder as empty (`os.walk` without `onerror`): check that it exists and can be listed before the walk. A job cancel only sets `CANCELLING`, so the stop check reads the job status.
    - Tests
        - #unit_test — `test_reindex_refusalTable_orderAndTexts_nothingChanged` — S16, S17, S20, S49
        - #integration_test — `test_reindex_jobPointerOrStartFailure_nextAccepted` — S48
        - #integration_test — `test_reindex_besideWritingRefresh_storeBusy` — S49
        - #integration_test — `test_restReindex_validRequest202Unchanged` — S46
        - #integration_test — `test_reread_emptyMissingTooManyAndFailingFiles` — S12 (a collection that already has a row), S13, S14, S15
        - #integration_test — `test_reread_cancelBeforeStartAndMidRun` — S29, S30

- [x] **BE-8** — Add the MCP `reindex_collection` tool and claim roadmap S17 in the parity registry #backend-role
    - Interface Adapter · 5.0h
    - needs BE-7 · completes C5, S1, S18, S19, S47
    - The MCP tool follows BE-5; the `update_collection` description in [mcp.py](../../../archon_search/server/mcp.py) names it.
    - Same guard list as BE-5; tool counts 30/26 → 31/27 (one more if roadmap S16 landed).
    - Tests
        - #integration_test — `test_restAndMcpReindex_sameRefusalsAndVisibility` — S18, S19
        - #integration_test — `test_mcpReindex_jobFollowedByGetJob_disconnectCompletes` — S1, S47

- [x] **T-4** — e2e: an agent and a REST client reindex, cancel and are refused #tester-role
    - — · 8.0h
    - needs BE-8 · completes S1, S13, S14, S16, S17, S18, S19, S20, S29
    - New file `test_reindex_e2e.py` in [tests/integration](../../../tests/integration). Break files after the first ingest; an unparsable text file cannot be made with bad bytes, use an unreadable file. Gate a running job inside the patched `ModelEmbedder.encode` on a text marker.
    - Tests
        - #e2e_test — `test_e2e_mcpReindex_doneWithFileCounts` — S1
        - #e2e_test — `test_e2e_reindex_missingFolderAndFailingFiles_failedWithReason` — S13, S14
        - #e2e_test — `test_e2e_reindex_refusals_sameOnRestAndMcp` — S16, S17, S18, S19, S20
        - #e2e_test — `test_e2e_reindex_cancelMidRun_stopsWithCounts` — S29

### Phase 4 · A CLI operator sees reindex counts, JSON and the server's reason

- [x] **FE-3** — Move `collection reindex` to the shared helpers and add `--json` #frontend-role
    - Presentation · 3.0h
    - needs FE-2 · completes C6, S44, S45
    - Reuse FE-2's submit-and-follow helper in [collection.py](../../../archon_search/cli/collection.py), keeping the lock-wait timeout that [test_cli_collection.py](../../../tests/test_cli_collection.py) pins; update [test_reindex_cli_fe2.py](../../../tests/cli/test_reindex_cli_fe2.py).
    - Tests
        - #unit_test — `test_reindexCli_nameEncoded_slashOrEmptySendsNothing`
        - #unit_test — `test_reindexCli_refusalsPrintServerText` — `422` nothing to reindex, `409`, `503` `store_busy`
        - #unit_test — `test_reindexCli_json_matrix_exitCodes`

- [x] **FE-4** — Print the counts of a finished reindex job #frontend-role
    - Presentation · 3.0h
    - needs FE-3, BE-8 · completes C6, S2, S45
    - `files` or `documents` from `result.unit`, also for `FAILED` and `CANCELLED`; a job without `result` prints no counts and a done one keeps today's line. The completion line changes: update its assertion in the smoke [test_cli.py](../../../tests/smoke/test_cli.py).
    - Tests
        - #unit_test — `test_reindexCli_countsPerStatusAndUnit_andWithoutResult` — S45
        - #integration_test — `test_reindexCli_realApp_doneCounts_partialFailureExit1_refusalText`

- [x] **T-5** — e2e: reindex from the CLI #tester-role
    - — · 5.0h
    - needs FE-4 · completes S2, S13, S14, S16, S17, S20, S44
    - Tests
        - #e2e_test — `test_e2e_cliReindex_refusalsAndFailedJobs_likeRestAndMcp` — S13, S14, S16, S17, S20
        - #e2e_test — `test_e2e_reindex_sameFilesAndJobOnRestAndCli_countsPrinted` — S2
        - #e2e_test — `test_e2e_cliReindexJson_successRefusalFailedJob` — S44

### Phase 5 · A model change switches only when every document was rebuilt

- [x] **BE-9** — Add the store's model switch: saved texts, one vector commit behind a restore tag, promotion and settle #backend-role
    - Frameworks & Drivers · 14.0h
    - needs K1 · completes C3, S5, S32, S50
    - A new module `model_switch_store.py` that `SearchStore` of [store.py](../../../archon_search/store.py) owns: `readChunkTexts`, `switchModel`, `settle`; BE-12, BE-14 and BE-15 put their state there too, not in `store.py`. Add it to `_GUARDED_FILES` of [test_no_fstring_sql.py](../../../tests/test_no_fstring_sql.py) and build predicates with the store's `_where_eq` and `_where_in`.
    - The module owns one switch sequence per collection, moved by a switch and by a restore; BE-11 and BE-14 read it. A switch counts as running only from the moment it holds the collection lock, so a long preview does not stall searches.
    - Compaction may run between batches: `readChunkTexts` reads one pinned table version. The promotion applies to the row as read under the lock. The vector commit and the row write are separate functions, so a test can fail or exit between them.
    - Tests
        - #integration_test — `test_switch_vectorsAndRowPromoted_textTagsExpiryAclKept` — S5, also with no chunks
        - #integration_test — `test_switch_rowWriteFails_oldVectorsBack_afterRowLanded_newKept` — S32
        - #integration_test — `test_settle_staleTagRestoresNothing_fullTextWorksAfterRestore`
        - #integration_test — `test_switch_sharedChunkId_allRowsGetNewVector` — S50
        - #integration_test — `test_switchTag_survivesVersionPruning`

- [x] **BE-10** — Rebuild a pending model change from saved text in the reindex job, all or nothing #backend-role
    - Use Case · 12.0h
    - needs BE-7, BE-9 · completes C2, S3, S4, S5, S9, S10, S11, S13, S27, S28, S31, S32
    - In `reindex_service.py`: target embedder from `EmbedderCache`, vectors packed float32, centroid and sum, last cancel check, shielded switch that absorbs `CancelledError`. A task cancel is a shutdown; a job cancel shows as `CANCELLING`.
    - After a landed switch (whose row write already cleared the pointer): set `indexed_embedding_model` on the existing indexing-state entry (`update_collection` replaces the whole entry, so read and `replace`), write `DONE`, then `release_watch` with sync, not on shutdown. Keep the first two steps in one service function, which BE-16 reuses.
    - A configured folder that is missing or cannot be listed fails the job; no configured folder rebuilds.
    - Add one shared model-dependent stub embedder for the integration and e2e tests (the default stub returns zero vectors). Update [test_http_per_collection_model.py](../../../tests/integration/test_http_per_collection_model.py).
    - Tests
        - #unit_test — `test_rebuild_outcomeCounts_doneFailedCancelledShutdown`
        - #integration_test — `test_rebuild_documentsWithoutFiles_emptyCollection_folderRemovedFromConfig` — S4, S10, S11
        - #integration_test — `test_rebuild_cancelBeforeAndDuringSwitch` — S27, S28
        - #integration_test — `test_rebuild_modelNotReadyEmbedOrDiskFailure_oldDataAndModel` — S31
        - #integration_test — `test_rebuild_nextSync_doesNotRereadFolder_editedFilePickedUp` — S9
        - #integration_test — `test_rebuild_folderMissingOrUnreadable_failedNothingChanged` — S13
        - #integration_test — `test_rebuild_graphAndMetadataKept_editedFilesNotPickedUp` — S5

- [x] **BE-11** — Keep no vector of the old model in routing after a switch #backend-role
    - Use Case (with Frameworks & Drivers) · 6.0h
    - needs BE-9 · completes C3, S8, S25
    - [description_writer.py](../../../archon_search/description_writer.py) passes the model its vector was computed with to `write_description`, which writes no vector when the row's model differs; update the fakes in [_description_stubs.py](../../../tests/_description_stubs.py).
    - `recompute_collection_meta` of [pipeline.py](../../../archon_search/pipeline.py) must drop its result by a switch counter from the store: a promotion leaves `mutations_since_recompute` and `needs_recompute` at the values its existing check accepts.
    - Tests
        - #integration_test — `test_routingAfterSwitch_newCentroid_noDescriptionVector` — S8
        - #integration_test — `test_descriptionEditDuringSwitch_textKept_noOldVector` — S25
        - #integration_test — `test_expiryEditDuringRebuild_kept_secondModelChangeRefused` — S25
        - #unit_test — `test_recomputeScannedBeforeSwitch_writesNoCentroid`

- [x] **T-6** — e2e: switch a collection's embedding model, and cancel a switch #tester-role
    - — · 6.0h
    - needs BE-8, BE-10, BE-11, FE-4 · completes S3, S13, S27
    - "Search uses the new model" is read from single-collection explain's `embedding_model` plus the recorded query embeddings.
    - Tests
        - #e2e_test — `test_e2e_modelChange_allDocumentsRebuilt_searchUsesNewModel` — S3 on REST, MCP and CLI
        - #e2e_test — `test_e2e_modelChange_cancelBeforeSwitch_oldModelStays_reindexAgain` — S27
        - #e2e_test — `test_e2e_modelChange_missingFolder_failedOldModelStays` — S13

### Phase 6 · Search and writes stay correct while a model change runs

- [x] **BE-12** — Give the store a rebuild mark that refuses chunk writes at once #backend-role
    - Frameworks & Drivers · 6.0h
    - needs BE-9 · completes C3
    - In-memory mark keyed as `lock_for`, with `refusesWrites` as the one admission question (BE-15 makes it true for a quarantined collection too). BE-13 sets and clears it. Refused: `collection_writer`, `ingest_chunks`, `delete_document`, `prune_expired_chunks`, a writing `reindex_metadata` (a preview only reads and passes), `apply_rewrite_migration`, and `apply_in_place_migrations` while any collection is marked (not the `migrate_*` methods startup uses).
    - `StoreBusyError` of [store.py](../../../archon_search/store.py) only words a lock timeout, and MCP ingest sends `str(exc)`: give the immediate refusal its own text.
    - Tests
        - #unit_test — `test_markedCollection_everyChunkWriterRefused_metadataPreviewAndReadsWork`

- [x] **BE-13** — Let a model change start only without another writer, and keep every writer off it until it ends #backend-role
    - Use Case (with Interface Adapter) · 12.0h
    - needs BE-10, BE-12 · completes C1, C3, S22, S23, S24, S30, S43, S48
    - Under the lock: `has_active_writer`, `find_active_collection_job`, any `PENDING` `IngestJob` of the collection, and an in-place migration in flight (it creates no job and takes no lock). The `PENDING` job is a maintenance retry that waits for the lock, which `find_active_collection_job` ignores; let run, it could write old-model vectors after the switch.
    - Set the mark right after those checks, before the first `await`, so no retry is created in between. The rebuild clears it before the terminal status (and so before `release_watch`, whose sync registers a writer); every failure to record or start the job, and the `start_task` end callback (a task cancelled before it ran), clear it too.
    - `POST /ingest` and a writing metadata refresh ask `refusesWrites` under their lock, before the job exists. MCP `ingest_file` and `ingest_directory` resolve the embedder inside `collection_writer` (in the S16 ingest service if it landed).
    - The failed-ingest retry of [maintenance_loop.py](../../../archon_search/jobs/maintenance_loop.py) skips a refusing collection without using an attempt; expiry cleanup passes it quietly.
    - Tests
        - #integration_test — `test_rebuild_ingestDeleteRefreshMigrate_storeBusyThenSucceed` — S23, S43, the refresh with no job
        - #integration_test — `test_rebuild_cancelledBeforeStartOrStartFails_writesNotBlocked` — S30, S48
        - #integration_test — `test_mcpIngest_resolvesModelOnlyAsRegisteredWriter`
        - #integration_test — `test_modelChange_besideIngestSyncImportMigrationRefresh_storeBusy` — S22
        - #integration_test — `test_modelChange_pendingRetryJob_storeBusy`
        - #integration_test — `test_rebuild_restIngestAdmissionAndMcpIngest_refused_noJob` — S23
        - #integration_test — `test_rebuild_watcherAndMaintenance_syncAfterJob_retryNotUsed` — S24

- [x] **BE-14** — Read search, explain and export through one helper that never spans a switch #backend-role
    - Use Case (with Frameworks & Drivers) · 10.0h
    - needs BE-9 · completes C3, S6, S7, S26
    - `readConsistent` in the store, over BE-9's switch sequence; [search_service.py](../../../archon_search/services/search_service.py) and [explain_service.py](../../../archon_search/services/explain_service.py) wrap the whole read, row lookup to last chunk read. A multi-collection call nests the helper once per named collection, because the pipeline reads every row's model itself; routed explain wraps only the collections it chose, not every candidate it ranked. A rerun re-reads the row and reuses no routing vector of another model. The export task of [routes_export.py](../../../archon_search/server/routes_export.py) restarts its archive and progress on a rerun.
    - Tests
        - #unit_test — `test_readConsistent_waitsOutSwitch_rerunsCrossedRead`
        - #integration_test — `test_searchWithContextMultiAndExplain_acrossSwitch_oneModel` — S7
        - #integration_test — `test_export_overlappingSwitch_vectorsMatchManifestModel` — S26

- [x] **T-7** — e2e: search and writes while a model change rebuilds #tester-role
    - — · 6.0h
    - needs BE-13, BE-14 · completes S6, S23
    - Hold the rebuild inside the gated embed and assert every answer arrives while it is still held.
    - Tests
        - #e2e_test — `test_e2e_searchAndExplainDuringRebuild_oldDataOldModel` — S6, also a second collection
        - #e2e_test — `test_e2e_writesDuringRebuild_storeBusy_succeedAfterJob` — S23, REST, CLI and MCP

### Phase 7 · A crash, restart or failed restore leaves data, model and job agreeing

- [x] **BE-15** — Quarantine a collection whose switch cannot be put back #backend-role
    - Frameworks & Drivers (with Use Case and Interface Adapter) · 10.0h
    - needs BE-12, BE-14 · completes C3, S37
    - Reads of chunks or vectors (search, explain, export, document lists) and every write, metadata edits included (`update_collection_meta`, `write_description`, `touch_last_indexed`), answer `store_busy`; routed search leaves it out; delete lifts it. Collection listing, detail and counts keep working: every sync lists collections first, so refusing there would stop all syncs.
    - `refusesWrites` becomes true for it, so `POST /ingest`, the refresh and the retry refuse at admission; `apply_in_place_migrations` is refused while any collection is quarantined.
    - Version pruning drops switch tags of collections neither marked nor quarantined; BE-9's pruning test then marks its collection.
    - Search, search with context and explain would turn a `StoreBusyError` into `internal` today and list `STORE_BUSY` as unreachable: map it in the services and in the error tables of [routes_search.py](../../../archon_search/server/routes_search.py), [routes_search_with_context.py](../../../archon_search/server/routes_search_with_context.py) and [routes_explain.py](../../../archon_search/server/routes_explain.py), the [OpenAI shim](../../../archon_search/server/routes_openai_shim.py), the document list and expiring reads, and export. Update both OpenAPI snapshots and [openapi.json](../../../openapi.json) if they change.
    - Tests
        - #integration_test — `test_restoreFails_readsAndWritesStoreBusy_othersServed_deleteAndAddAgain` — S37
        - #integration_test — `test_quarantined_everySurface_answersStoreBusy`
        - #integration_test — `test_quarantined_listAndSyncStillWork_ingestAndMigrateRefused`
        - #unit_test — `test_prune_dropsOnlyLeftoverSwitchTags`

- [x] **BE-16** — Settle an interrupted switch at startup and record the job it left behind #backend-role
    - Frameworks & Drivers (with Use Case) · 8.0h
    - needs BE-10, BE-15 · completes C1, C3, S33, S34, S35, S36, S37
    - [app.py](../../../archon_search/server/app.py): `settleInterruptedSwitches` between `connect()` and `_run_startup_migrations` (not inside `connect()`, which installer and eval use); `reconcileInterrupted` before the watcher and the startup sync, writing the job through BE-10's finalization function with result `{documents, n, 0}`. The job store of [store.py](../../../archon_search/jobs/store.py) records which jobs its load marked interrupted.
    - Tests
        - #unit_test — `test_jobStoreLoad_reportsInterruptedIds` — extend [test_job_store.py](../../../tests/test_job_store.py)
        - #integration_test — `test_shutdownBeforeAndDuringSwitch` — S33
        - #integration_test — `test_startup_interruptedSwitch_oldVectorsBack_jobFailed` — S34, S35
        - #integration_test — `test_startup_landedSwitch_jobDone_noFolderReread` — S36
        - #integration_test — `test_startup_restoreFails_quarantined_nextStartSettlesAndLifts` — S37

- [ ] **T-8** — e2e: kill the server between the vector commit and the row write #tester-role
    - — · 6.0h
    - needs BE-16 · completes S35
    - A child process exits at the seam of BE-9; it must apply the model stubs and the chunker stub itself. The parent then starts the real app on the same data dir.
    - Tests
        - #e2e_test — `test_e2e_killedMidSwitch_startRestoresOldVectors_searchWorks` — S35

- [ ] **T-9** — Record the roadmap S17 smoke pass and the manual checklist #tester-role
    - — · 6.0h
    - needs T-4, T-5, T-6, T-7, T-8 · completes S1, S2, S3, S39
    - Extend the smoke `test_reindex.py` of T-3; results go into a new `test_reindex_manual_checklist.md` in [tests/integration](../../../tests/integration).
    - Tests
        - #e2e_test — `test_smoke_reindex_onARunningServer_realModels` — S1, S2
        - #manual_test — Real switch — two real models of one vector size, memory and disk measured (non-automatable: needs a second real model downloaded and resource use measured on a real machine)
        - #manual_test — Agent use — an agent judges tool descriptions, refusals and results (non-automatable: a judgement, not an assertion)
        - #manual_test — CLI output at 80 and 120 columns (non-automatable: layout readability is judged by eye)
        - #manual_test — Upgrade over an existing data dir, then reindex and switch a model (non-automatable: needs the previous release installed and run over the same data dir)

- [ ] **T-10** — Write the roadmap S17 documents, ADR 22 included, and tick the roadmap #tester-role
    - — · 10.0h
    - needs T-9 · completes C4, C5, C6
    - Every entry of the plan's Documentation update section not written by T-3: new ADR 22 (restore point, settle rule, quarantine), the dated S17 amendment of [ADR 20](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md), [BREAKING.md](../../../BREAKING.md) and its [index](../../MigrationGuide/03_breaking_changes_index.md), user, operator, developer and architecture documents, [roadmap.md](./roadmap.md).
    - Tests

### Phase 8 · Close-out

- [ ] **T-11** — Project close-out and acceptance fact-check #tester-role
    - — · 4.0h
    - needs T-3, T-10 · completes (acceptance gate)
    - Tests
    - Duties
        - Update all documentation per the Documentation update section of [16_reindex-team-plan.md](./16_reindex-team-plan.md); check that nothing in that list is left.
        - Fix all warnings, if any.
        - Run the full test suite; fix every failing test, including any unrelated to this feature.
        - Validate every Acceptance criterion of the plan one-by-one with a fact check — no assumptions.

**Critical path:** K1 → BE-1 → BE-2 → BE-4 → BE-7 → BE-10 → BE-13 → T-7 → T-9 → T-10 → T-11.
