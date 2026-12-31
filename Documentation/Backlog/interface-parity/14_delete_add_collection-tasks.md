---
feature: Delete and add a collection on REST, MCP and CLI
plan: 14_delete_add_collection-team-plan.md
status: draft
---

# 14-ADDDEL · Delete and add a collection on REST, MCP and CLI — Task Breakdown

**Story Points:** 20 — estimated 2026-12-31 with /estimate

**How to read this file**

- This is the **order view** for the team plan: every task is a single-role checkbox in execution order, opening with a dependency graph.
- **Phases are vertical slices**: each delivers a working end-to-end increment, not a horizontal layer. No separate "integrate" phase. Sliced with the `vertical-slicer` skill.
- Each task carries the **role tag at the end of its title line**, then sub-bullets: **layer · estimate** (decimal hours), **needs · completes**, and a **Tests** block. **needs** = predecessor tasks; **completes** = the scenario `S#` (from the plan) it makes true or contributes to, or the contract `C#` it realises.
- **Tests** are tagged by level. **Unit and integration tests belong to the implementing dev** (test-first); **e2e and manual tests are the tester's tasks**. The close-out task writes no tests.
- Every task is one commit and leaves the default test suite green: it updates or deletes the existing tests its own change breaks, never re-pins them. The test files named in a task are the known ones, not a promise that no other breaks.
- A new `ServiceErrorKind` needs its row in every REST error table in the same commit: [test_service_error.py](../../../tests/services/test_service_error.py) and the adapter tests pin the closed set.
- **Tag no release before T-6 is done:** the [BREAKING.md](../../../BREAKING.md) entry is written there.
- Read [learnings.md](../../../learnings.md) before starting a task and note the entries you act on; update it after each task, as [CLAUDE.md](../../../CLAUDE.md) requires.
- IDs (`BE-#`/`FE-#`/`T-#`/`K#`) are this file's traceability thread; `S#`/`C#` are defined in the plan.
- **Rule:** edit your own tasks freely.

---

## References

- **Plan:** [14_delete_add_collection-team-plan.md](./14_delete_add_collection-team-plan.md) — contracts, scenarios, architecture, allocation. **Always read the plan before you start planning the next task** — it holds the context this file only cites (`S#`/`C#`).
- **Brief:** [14_delete_add_collection-brief.md](./14_delete_add_collection-brief.md) — the source feature brief behind the plan.

---

## Task Breakdown

Single-role tasks in execution order, grouped into **vertical slices**.

### Dependency graph

```mermaid
flowchart LR
  K1([K1 · align])
  subgraph P1["Phase 1 · Delete by one set of rules"]
    BE1["BE-1 delete service"]
    BE2["BE-2 REST delete"]
    FE1["FE-1 collection remove"]
    BE3["BE-3 MCP delete"]
    T1["T-1 e2e delete"]
  end
  subgraph P2["Phase 2 · Add by one set of rules"]
    BE4["BE-4 add service"]
    BE5["BE-5 runtime port + REST add"]
    FE2["FE-2 collection add"]
    BE6["BE-6 MCP add"]
    T2["T-2 e2e add"]
  end
  subgraph P3["Phase 3 · Delete leaves no graph data"]
    BE7["BE-7 graph removal"]
    BE8["BE-8 delete + drops"]
  end
  subgraph P4["Phase 4 · New collection starts clean"]
    BE9["BE-9 orphan graph"]
    T3["T-3 upgrade"]
  end
  subgraph P5["Phase 5 · Added folder kept up to date"]
    BE10["BE-10 watcher"]
    BE11["BE-11 indexing record"]
    BE12["BE-12 sync skip"]
    BE13["BE-13 add/delete watch"]
    T4["T-4 e2e watch"]
  end
  subgraph P6["Phase 6 · Configured names reserved"]
    BE14["BE-14 store check"]
    BE15["BE-15 creating paths"]
    BE16["BE-16 overwrite + retry"]
  end
  subgraph P7["Phase 7 · Close-out"]
    T5["T-5 manual smoke"]
    T6["T-6 close-out"]
  end

  K1 --> BE1 & FE2 & BE7 & BE10 & BE12
  BE1 --> BE2 & BE4
  BE2 --> FE1 & BE3 & BE5 & BE8 & BE13 & BE14
  FE1 --> T1
  BE3 --> T1 & BE6
  BE4 --> BE5 & BE9
  BE5 --> BE6 & BE9 & BE11 & BE13 & BE14
  FE2 --> BE6 & T2
  BE6 --> T2 & T4
  BE7 --> BE8 & BE9
  BE9 --> T3
  BE10 --> BE13
  BE11 --> BE13
  BE12 --> BE13
  BE13 --> T4
  T1 --> T2 & T4
  BE14 --> BE15 & BE16
  T2 --> T5
  T3 --> T5
  T4 --> T5
  BE8 --> T5
  BE15 --> T5
  BE16 --> T5
  T5 --> T6
```

### Phase 0 · Kickoff *(prerequisite; the one cross-cutting step)*

- [x] **K1** — Agree the contracts and scenarios #team
    - — · 1.0h
    - completes C1, C2, C3, C4, C5, C6
    - Tests

### Phase 1 · Delete a collection by one set of rules on REST, MCP and CLI *(walking skeleton: a user or agent deletes, or is told why not)*

- [x] **BE-1** — Create `CollectionRegistryService` with `delete` (the C1 rules, admin rule included), the five delete error kinds and the container builder #backend-role
    - Use Case · 8.0h
    - needs K1 · completes C1, S13, S14, S15, S16, S17, S19, S26, S34
    - New file `collection_registry_service.py` in [services](../../../archon_search/services); builder `build_collection_registry_service_from_state` in [container.py](../../../archon_search/services/container.py).
    - Kinds in [service_error.py](../../../archon_search/services/service_error.py): admin required, collection conflict, collection in use, config persist failed, collection drop failed, with their table rows.
    - Take over the delete body and the config, rollback and progress helpers of [routes_collections.py](../../../archon_search/server/routes_collections.py), and the busy texts and `collection_job_in_progress_detail` of [_ingest_lock.py](../../../archon_search/server/_ingest_lock.py). BE-2 removes the route copies.
    - Repoint every importer of the moved texts in the same commit, tests included: [test_import_worker.py](../../../tests/test_import_worker.py), [test_sanitized_wire_text_docs.py](../../../tests/test_sanitized_wire_text_docs.py), [test_routes_collections.py](../../../tests/test_routes_collections.py), [test_con7_sync_vs_delete.py](../../../tests/integration/test_con7_sync_vs_delete.py) and [test_con12_jobless_writers_vs_delete.py](../../../tests/integration/test_con12_jobless_writers_vs_delete.py).
    - Re-apply visibility, pinned-only and admin under the lock; attempt the table drop also without a metadata row; discard the lock only after release; keep the forget step in `finally`.
    - Tests
        - #unit_test — `test_delete_refusalOrder` — not visible before pinned-only before admin, also for a configured folder with nothing indexed (S14, S16, S17)
        - #unit_test — `test_delete_rulesReappliedUnderLock` — the folder moves onto the list between the check and the lock
        - #unit_test — `test_delete_partialFailureThenRepeat` — config save, table drop and row delete each fail once and the repeat finishes; unreadable metadata changes nothing (S19, S26)
        - #unit_test — `test_delete_listedFolderWithoutRow` — `default` removes table and list entry, another namespace gets "not found" (S34)

- [x] **BE-2** — Cut REST `DELETE /collections/{name}` over to the service and declare `403` #backend-role
    - Interface Adapter · 6.0h
    - needs BE-1 · completes C4, S14, S18, S26
    - Write characterization tests of the success body and the pinned-only, job-in-progress and writer texts first.
    - `STORE_BUSY` needs its own branch: the shared row sends the service text, delete must keep `STORE_BUSY_DETAIL`.
    - Delete the moved route code; update or delete [test_routes_collections.py](../../../tests/test_routes_collections.py) (`save_config` and lock patches, the no-search-store branches with their code), [test_collection_delete_cleanup.py](../../../tests/integration/test_collection_delete_cleanup.py), [test_con12_jobless_writers_vs_delete.py](../../../tests/integration/test_con12_jobless_writers_vs_delete.py) and [test_collections_rest_list.py](../../../tests/integration/test_collections_rest_list.py) (delete with unreadable metadata turns from `500` into `503`); regenerate both OpenAPI snapshots ([server](../../../tests/server/openapi_snapshot.json), [contract](../../../tests/contract/openapi_snapshot.json)) and [openapi.json](../../../openapi.json).
    - Tests
        - #integration_test — `test_restDelete_fourCollectionKinds` — listed, listed and pinned, own ingest, listed with nothing indexed; files stay (S13)
        - #integration_test — `test_restDelete_nonAdminListedRefused_ownUnlistedAllowed` — S14, S15
        - #integration_test — `test_restDelete_busyWhileWriterHolds` — then succeeds after release (S18)
        - #integration_test — `test_restDelete_unreadableMetadata_503` — `metadata_store_error`, nothing changed (S26)

- [x] **FE-1** — CLI `collection remove`: encoded name, the server's reason on every refusal, `--json`, admin-key rule in the help #frontend-role
    - Presentation · 3.0h
    - needs BE-2 · completes C6, S23, S24
    - In [collection.py](../../../archon_search/cli/collection.py) use `_collection_segment`, `_send_or_exit`, `_error_message`, `_object_body_or_exit` and `_echo_json` of [_helpers.py](../../../archon_search/cli/_helpers.py), as `collection update` does, without its special `404` text.
    - Update [test_remove_collection_fe8.py](../../../tests/cli/test_remove_collection_fe8.py) and [test_config_cmd.py](../../../tests/cli/test_config_cmd.py), which pin the old texts.
    - Tests
        - #unit_test — `test_remove_nameSentAsOneSegment` — `#`, `?`, `%`, spaces, dots; empty and `/` send no request (S23)
        - #unit_test — `test_remove_refusalPrintsServerReason` — `403`, `404`, `409`, `500`, `503` with `Retry-After`, one line, exit 1 (S24)
        - #unit_test — `test_remove_json` — stdout is only the REST body, empty on a refusal
        - #integration_test — `test_cliRemove_againstApp` — success, `403`, "not found" and pinned-only through `cli_against_app`; names with `#`, `%` and `..` reach no other route (S14, S16, S17, S23)

- [x] **BE-3** — Add the MCP `delete_collection` tool, marked destructive, and claim the roadmap S14 parity row #backend-role
    - Interface Adapter · 4.0h
    - needs BE-2 · completes C5, S25
    - In [mcp.py](../../../archon_search/server/mcp.py) rename `api_key_state` to `app_state` in `create_app` and `create_mcp_http_app` (call site in [app.py](../../../archon_search/server/app.py)); leave the parameter of [middleware_auth.py](../../../archon_search/server/middleware_auth.py) alone. Keep the tool out of `SEARCH_TOOL_NAMES`.
    - Same commit, or the suite fails: [registry.py](../../../tests/parity/registry.py), [field_registry.py](../../../tests/parity/field_registry.py), [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py), the tool counts in [test_mcp_export.py](../../../tests/test_mcp_export.py) and [test_readme_contract.py](../../../tests/test_readme_contract.py) with [README.md](../../../README.md), [test_key_rotation_transports_e2e.py](../../../tests/integration/test_key_rotation_transports_e2e.py) and [test_mcp_keys_tools.py](../../../tests/server/test_mcp_keys_tools.py).
    - The tool count is also pinned in [test_mcp_explain.py](../../../tests/server/test_mcp_explain.py), [test_mcp_update_collection.py](../../../tests/server/test_mcp_update_collection.py), [test_mcp_slice1_be3.py](../../../tests/integration/test_mcp_slice1_be3.py) and [test_collection_info_e2e.py](../../../tests/integration/test_collection_info_e2e.py).
    - Tests
        - #unit_test — `test_deleteCollectionTool_annotationsAndMissingIdentity` — S25
        - #integration_test — `test_mcpDelete_sameOutcomeAndTextsAsRest` — success, not found, admin only, busy (S14, S16, S18)
        - #integration_test — `test_mcpDelete_disconnectMidCall_completes` — S25

- [x] **T-1** — e2e: delete on all three interfaces #tester-role
    - — · 4.0h
    - needs BE-3, FE-1 · completes S13, S14
    - New file `test_add_delete_collection_e2e.py` in [tests/integration](../../../tests/integration), holding all e2e tests of this slice set.
    - Tests
        - #e2e_test — `test_e2e_delete_onAllThree_removesEveryKind` — the four kinds of S13, gone from list, info, documents, search and config, files kept
        - #e2e_test — `test_e2e_nonAdminDeleteOfListedFolder_refusedOnAllThree` — S14

### Phase 2 · Add a folder by one set of rules on REST, MCP and CLI *(an admin or agent gets a job ticket, or is told why not)*

- [x] **BE-4** — Add `add` to the service, the runtime port protocol and the three add error kinds, without watching #backend-role
    - Use Case · 8.0h
    - needs BE-1 · completes C1, C2, S3, S4, S5, S6, S7, S31, S33
    - Kinds: ingest busy, path unsafe, add failed, with their table rows.
    - Take over the add body, stub and job write, rollbacks and refusal texts of [routes_collections.py](../../../archon_search/server/routes_collections.py); reuse `added_collection_name` and `record_folder_names` of [sync.py](../../../archon_search/sync.py) and `validate_ingest_source` of [_path_safety.py](../../../archon_search/_path_safety.py).
    - Keep the invariants: slot reserved before validation, no `await` between the second listed-path check and the name record, lock and slot released on every path that does not hand them over.
    - Tests
        - #unit_test — `test_add_refusalsChangeNothing` — non-admin, relative, unsafe, listed, taken and invalid name, unsupported model, ingest busy (S3, S4, S5)
        - #unit_test — `test_add_rollbackOnStubOrJobWriteFailure` — fake runtime; config, name record and metadata unchanged, lock and slot free (S33)
        - #unit_test — `test_add_lockTimeout_rollsBack` — S6
        - #unit_test — `test_add_sameFolderTwiceAtOnce_oneJob` — S7, and against a delete of it (S31)

- [x] **BE-5** — Implement the runtime port in the server and cut REST `POST /collections/` over to the service #backend-role
    - Interface Adapter · 8.0h
    - needs BE-4, BE-2 · completes C2, C4, S1, S5, S6, S8
    - A new module in [server](../../../archon_search/server) that imports no `routes_*`. `IngestRequest` lives in [routes_jobs.py](../../../archon_search/server/routes_jobs.py), so [app.py](../../../archon_search/server/app.py) injects a callable that builds the request and runs `_ingest_task`, plus task tracking, and sets the port on `app.state` in `create_app`, so apps without a lifespan have it.
    - The route keeps its admin dependency, answers `ingest_busy_503()` and the `STORE_BUSY_DETAIL` body with code; delete the moved route code.
    - Update [test_routes_collections.py](../../../tests/test_routes_collections.py) (`create_task`, model-check and path-check patches, old busy body) and [test_routes_ingest_503.py](../../../tests/test_routes_ingest_503.py) (old add lock-timeout body and lock patch); regenerate the OpenAPI files.
    - Tests
        - #integration_test — `test_restAdd_jobTicketThenDone` — with and without a model, listed in the key's namespace (S1)
        - #integration_test — `test_restAdd_busyAnswers_keepRetryAfter_slotCountRight` — `POST /ingest` jobs counted (S5, S6)
        - #integration_test — `test_restAdd_failedIndexing_staysListed_syncIndexes` — S8

- [x] **FE-2** — CLI `collection add`: `--model`, `--json` (also with `--wait`), the server's reason, admin-key rule in the help #frontend-role
    - Presentation · 4.0h
    - needs K1 · completes C6, S2, S24
    - In [collection.py](../../../archon_search/cli/collection.py): keep the `X-Ingested-By: cli` header, the lock-wait timeout, the two text lines and the `--wait` success line; `--json` with `--wait` uses `_poll_job_to_end` with progress on stderr, and prints the ticket when polling returns nothing.
    - Update [test_cli_collection.py](../../../tests/test_cli_collection.py).
    - Tests
        - #unit_test — `test_add_modelSentOnlyWhenGiven_pathAsTyped` — S1
        - #unit_test — `test_add_refusalPrintsServerReason` — `400`, `403`, `409`, `422`, `500`, `503` with `Retry-After` (S24)
        - #unit_test — `test_add_jsonAndWait` — one JSON value on stdout; `FAILED`, `CANCELLED` and interrupted waits (S2)
        - #integration_test — `test_cliAdd_againstApp` — `--model --wait --json`, non-admin refused, taken path (S2, S3, S4)

- [ ] **BE-6** — Add the MCP `add_collection` tool and claim the roadmap S15 parity row #backend-role
    - Interface Adapter · 4.0h
    - needs BE-5, BE-3, FE-2 · completes C5, S1, S7, S25
    - FE-2 first: the field-parity row maps `embedding_model` to `--model`.
    - In [mcp.py](../../../archon_search/server/mcp.py): render the job with `render_job_outcome`, `ingested_by` `http`, REST's texts; update the tool-count docstring.
    - Same commit: the parity, field-parity, thinness, tool-count (every file BE-3 names) and README files of BE-3.
    - Tests
        - #unit_test — `test_addCollectionTool_annotationsAndMissingIdentity` — S25
        - #integration_test — `test_mcpAdd_sameRefusalTextsAsRest` — S3, S4, S5
        - #integration_test — `test_mcpAdd_jobTicket_disconnectCompletes` — followed with `get_job` (S1, S25)
        - #integration_test — `test_restAndMcpAddAtOnce_oneJobOneListEntry` — S7

- [ ] **T-2** — e2e: add on all three interfaces #tester-role
    - — · 3.0h
    - needs BE-6, FE-2, T-1 · completes S1, S3
    - Tests
        - #e2e_test — `test_e2e_add_onAllThree_withAndWithoutModel_searchable` — S1
        - #e2e_test — `test_e2e_nonAdminAdd_refusedOnAllThree` — S3

### Phase 3 · A delete leaves no graph data behind *(nothing of a deleted, dropped or overwritten collection stays in the graph)*

- [x] **BE-7** — Add exact-name graph table removal to the store and stopping of a collection's background graph work #backend-role
    - Frameworks & Drivers · 6.0h
    - needs K1 · completes C3, S20, S30
    - `SearchStore.drop_collection_graph` and its hook in [store.py](../../../archon_search/store.py); the name matcher next to `_table_name` in [graph_store.py](../../../archon_search/graph_store.py); `stop_graph_work` in [maintenance_loop.py](../../../archon_search/jobs/maintenance_loop.py) removes the pending state before it cancels, so no done-callback respawns; [app.py](../../../archon_search/server/app.py) sets the hook.
    - Tests
        - #unit_test — `test_dropCollectionGraph_exactNameOnly` — similar names kept, every namespace and legacy tables dropped (S20)
        - #unit_test — `test_stopGraphWork_pendingRunDoesNotStart` — rebuild, synonym and PageRank (S30)
        - #integration_test — `test_dropCollectionGraph_realStore_graphOffOrFailed` — S20

- [x] **BE-8** — Remove graph data at delete, sync drop and `force_overwrite` import #backend-role
    - Use Case (with Interface Adapters) · 6.0h
    - needs BE-7, BE-2 · completes S19, S20, S30, S32, S35, S38
    - Delete: before the chunk table drop, inside the rollback region, and a failure fails the delete. [sync.py](../../../archon_search/sync.py) `_drop_if_idle` and [routes_export.py](../../../archon_search/server/routes_export.py) `_ensure_collection_absent` log and go on.
    - Tests
        - #integration_test — `test_delete_graphRemovalFails_thenRepeatFinishes` — also a repeat after a restart mid-delete (S19, S32)
        - #integration_test — `test_delete_thenReAddSameServer_graphWrites` — graph on; `GraphStore` and `SearchStore` use separate Lance sessions (S38)
        - #integration_test — `test_delete_withRebuildPending_removesGraphOfThatNameOnly` — no run starts after it, re-add has no old communities, similar names keep theirs (S20, S30)
        - #integration_test — `test_syncDropAndOverwrite_removeGraph_failureOnlyLogged` — S35

### Phase 4 · A new collection starts with no old graph data *(also over leftovers of earlier releases)*

- [ ] **BE-9** — Drop a name's old graph tables before its chunk table is first created, and at add when it has none #backend-role
    - Frameworks & Drivers · 8.0h
    - needs BE-7, BE-4, BE-5 · completes C3, S21
    - `drop_orphan_graph` in [store.py](../../../archon_search/store.py), called by `ensure_collection` (lock only when the table is missing) and by the service's add under its lock.
    - In [pipeline.py](../../../archon_search/pipeline.py) move the `ensure_collection` call inside the `StoreBusyError` handling, which today starts after it.
    - Create chunk tables before graph tables are written in **both** eval sites, or the new drop deletes the fixture graph: the code lane of [runner.py](../../../archon_search/eval/runner.py) and `_write_eval_graph` of [tests/eval/conftest.py](../../../tests/eval/conftest.py) (the plan names only the first).
    - Check integration tests that write graph tables before a collection's first content: they now lose them.
    - Tests
        - #unit_test — `test_ensureCollection_dropsOldGraphOnlyWhenTableMissing` — S21
        - #integration_test — `test_newCollection_graphIsOnlyItsOwn` — add (empty folder and failing first indexing), ingest, sync, import, two first ingests at once (S21)
        - #integration_test — `test_evalGraphFixture_survivesCorpusIngest` — the fixture nodes and edges are still there after the corpus ingest; then run `uv run pytest -m eval --thresholds-path tests/eval/thresholds.toml --no-cov tests/eval/`

- [ ] **T-3** — Upgrade over a data directory with leftover graph data #tester-role
    - — · 4.0h
    - needs BE-9 · completes S28
    - New file `test_add_delete_collection_manual_checklist.md` in [tests/integration](../../../tests/integration), shaped like [test_delete_document_manual_checklist.md](../../../tests/integration/test_delete_document_manual_checklist.md).
    - Tests
        - #e2e_test — `test_e2e_leftoverGraph_goneWhenFolderAddedAgain` — seed by removing only chunk table and row, restart, add; also graph off and a legacy table (S28)
        - #manual_test — Upgrade from the previous release — old wheel: ingest with graph, delete; new release over the same data directory starts without a migration step; add the folder and see only new graph data

### Phase 5 · An added folder is kept up to date at once *(no restart, also on a server that started with no folder)*

- [x] **BE-10** — Give `WatcherManager` run-time record-with-hold, start, release, remove and path lookup, and create it whenever watching is on #backend-role
    - Frameworks & Drivers · 8.0h
    - needs K1 · completes C2, S12, S37
    - In [watcher.py](../../../archon_search/watcher.py) and [app.py](../../../archon_search/server/app.py): resolve paths at event time; start off the event loop; `CollectionWatcher.start` swallows `OSError`, so check liveness; an unwatch during a start leaves no live observer; `stop_all` waits for starting and stopping threads.
    - Tests
        - #unit_test — `test_watcher_heldChangesThenReleaseSyncsOnce` — fake observer
        - #unit_test — `test_watcher_slowOrFailedStart_andRemoveDuringStart` — S37
        - #integration_test — `test_watchOn_noFolder_managerRuns_watchOff_none` — `/status` readiness (S12)

- [x] **BE-11** — Record a folder's indexing state after an add from the files its job ingested #backend-role
    - Use Case (with Interface Adapters) · 6.0h
    - needs BE-5 · completes C2, S36
    - Snapshot and record methods on `SearchCollectionSync` in [sync.py](../../../archon_search/sync.py); thread a per-file callback through the ingest task in [routes_jobs.py](../../../archon_search/server/routes_jobs.py) to `ingest_directory`.
    - Tests
        - #unit_test — `test_record_onlyIngestedFiles_editedAndRemovedOutOfDate` — `DONE` and `FAILED` (S36)
        - #integration_test — `test_ingestTask_perFileCallback_reportsIngestedOnly` — failed and skipped files are not reported (S36)

- [x] **BE-12** — Make the startup sync and `POST /sync` skip a collection a job may still write #backend-role
    - Use Case · 2.0h
    - needs K1 · completes S29
    - In `_write_collection` of [sync.py](../../../archon_search/sync.py), after the writer registration, use `find_active_collection_job`; the watcher path `sync_collection` stays as it is.
    - Tests
        - #unit_test — `test_sync_skipsCollectionWithActiveJob` — reported in `errors`
        - #integration_test — `test_sync_duringPendingAdd_doesNotIngest` — lock held, job `PENDING` (S29)

- [ ] **BE-13** — Make add and delete drive the watcher and run the add's background order of C2 #backend-role
    - Use Case (with Interface Adapters) · 8.0h
    - needs BE-10, BE-11, BE-12, BE-5, BE-2 · completes C2, S8, S9, S10, S11, S12, S22, S29, S31, S37
    - Service and port only: record the watch entry before the answer; start, snapshot, ingest, record, release in the background; unwatch in delete's `finally`. No `await` from the return of the ingest to the release; nothing watched or recorded with watching off.
    - Tests
        - #unit_test — `test_add_backgroundOrder_failureInWatchOrRecordKeepsIngest` — lock never kept
        - #integration_test — `test_addThenDeleteThenReAdd_watchesNewPathOnly` — assert on `readiness.watcher.watching` (S22, S31)
        - #integration_test — `test_addFailedIndexing_laterFileChangeIndexes` — S8
        - #integration_test — `test_restartAfterAdd_noReingest` — S11
        - #integration_test — `test_add_watchOffOrObserverFails_succeedsUnwatched` — S12, S37
        - #integration_test — `test_syncDuringAdd_addIndexingRecordStands` — S29

- [ ] **T-4** — e2e: a watched added folder follows its files #tester-role
    - — · 6.0h
    - needs BE-13, BE-6, T-1 · completes S9, S10
    - Real file events cost more than the 5 s debounce: poll `readiness.watcher.watching`, keep the cases few.
    - Tests
        - #e2e_test — `test_e2e_addedFolder_followsAddChangeRemove` — servers started with and without folders; untouched files keep `indexed_at` (S9)
        - #e2e_test — `test_e2e_changesDuringFirstIndexing_endUpInIndex` — gated ingest, no watcher sync beside it (S10)

### Phase 6 · A configured folder's name is kept from other namespaces *(nobody else claims the collection the folder is indexed into)*

- [ ] **BE-14** — Give the store the reserved names and a creation check, set at startup and with every config change #backend-role
    - Frameworks & Drivers · 6.0h
    - needs BE-2, BE-5 · completes S40
    - In [store.py](../../../archon_search/store.py) beside `_require_collection_access`; used by `ensure_collection`, `ingest_chunks` and a public early check; `assert_collection_access` stays for reads, drops, export, `collection_writer` and the lock helper. [app.py](../../../archon_search/server/app.py) sets the names right after the store connects; the service sets them again on every change and rollback.
    - Tests
        - #unit_test — `test_creationCheck_unstoredReservedName_nonDefaultRefused` — empty chunk table changes nothing; stored name and `default` as before
        - #unit_test — `test_reservedNames_followAddDeleteAndRollback` — S40
        - #integration_test — `test_allowedWritersUnchanged_exportStays404` — S40

- [ ] **BE-15** — Refuse a reserved name on every path that can create a collection #backend-role
    - Interface Adapter (with Frameworks & Drivers) · 6.0h
    - needs BE-14 · completes S39, S40
    - The early checks of [pipeline.py](../../../archon_search/pipeline.py); the missing-path row of [routes_jobs.py](../../../archon_search/server/routes_jobs.py), checked outside the `try` that only logs; the import early check and `_ensure_meta_row` under its lock in [routes_export.py](../../../archon_search/server/routes_export.py).
    - Tests
        - #unit_test — `test_earlyCheck_refusesBeforeParseAndEmbed`
        - #integration_test — `test_ingestPaths_reservedName_refused` — file, directory, `documents`, missing path, MCP tools, two at once and with the sync (S39)
        - #integration_test — `test_import_reservedName_refused` — also empty with a description (S39)

- [ ] **BE-16** — Keep ownership across a `force_overwrite` of a reserved name, and never retry an ownership refusal #backend-role
    - Interface Adapter (with Frameworks & Drivers) · 4.0h
    - needs BE-14 · completes S39, S41
    - `_ensure_collection_absent` in [routes_export.py](../../../archon_search/server/routes_export.py) takes the manifest's model and leaves a bare ownership row; `_unretriable_reason` in [maintenance_loop.py](../../../archon_search/jobs/maintenance_loop.py) matches the ownership refusal.
    - Tests
        - #unit_test — `test_unretriable_ownershipRefusal` — S39
        - #integration_test — `test_forceOverwrite_reservedName_keepsOwnerAndArchiveModel` — S41

### Phase 7 · Close-out

- [ ] **T-5** — Manual smoke of the whole feature on an installed server with a real agent and terminal #tester-role
    - — · 4.0h
    - needs T-2, T-3, T-4, BE-8, BE-15, BE-16 · completes S27
    - Recorded in the checklist file of T-3.
    - Tests
        - #manual_test — Add, watch, follow, delete on all three — default and second-namespace key, watching on; a real agent over MCP follows the job with `get_job` and reads a refusal; CLI output at 80 and 120 columns (non-automatable: installed wheel with real models, an agent judging the texts, human readability; the behaviour is covered by the e2e tests of T-1, T-2 and T-4)

- [ ] **T-6** — Project close-out & acceptance fact-check #tester-role
    - — · 8.0h
    - needs all prior tasks · completes (acceptance gate)
    - Tests
    - Duties
        - Update all documentation per [14_delete_add_collection-team-plan.md](./14_delete_add_collection-team-plan.md)'s "Documentation update" section, the [BREAKING.md](../../../BREAKING.md) entry and the [roadmap.md](./roadmap.md) ticks included; keep the `collection add` heading of [50_ingestion_and_collections.md](../../UserManual/50_ingestion_and_collections.md), which a test locates.
        - Fix all build / compiler warnings, if any (`uvx ruff@0.17.3 check .`).
        - Run the full test suite and the smoke tests of [test_cli.py](../../../tests/smoke/test_cli.py); fix every failing test, including any unrelated to this feature.
        - Validate every Acceptance criterion one-by-one (from the plan) with a fact check — no assumptions; confirm each is genuinely done.

**Critical path:** K1 → BE-1 → BE-4 → BE-5 → BE-11 → BE-13 → T-4 → T-5 → T-6.
