---
feature: List collections on one shared service (REST, MCP, CLI)
plan: 08_list_collections-team-plan.md
status: draft
---

# 08-LIST · List collections on one shared service (REST, MCP, CLI) — Task Breakdown

**Story Points:** 13 — estimated 2026-12-28 with /estimate (calculated from 89 h); the plan and the brief hold 20, sized before the task hours existed

**How to read this file**

- This is the **order view** for the team plan: every task is a single-role checkbox in execution order, opening with a dependency graph.
- **Phases are vertical slices**: each delivers a working end-to-end increment, not a horizontal layer. No separate "integrate" phase. Sliced with the `vertical-slicer` skill.
- Each task carries the **role tag at the end of its title line**, then sub-bullets: **layer · estimate** (decimal hours), **needs · completes**, and a **Tests** block. **needs** = predecessor tasks; **completes** = the scenario `S#` (from the plan) it makes true, or the contract `C#` it realises.
- **Tests** are tagged by level. **Unit and integration tests belong to the implementing dev** (test-first); **e2e and manual tests are the tester's tasks**. The close-out task writes no tests.
- Every task leaves the default test suite green: it updates the existing tests its own change breaks.
- **Tag no release before Phase 4 is done:** until folder names are recorded (BE-8, BE-9), `DELETE` of one of two same-named folders lets the next sync rename the other and drop content ingested directly into it, and until BE-11 `collection add` names a same-named folder unlike the routes. Keep the `needs` order: BE-2 switches every route before any name can be recorded.
- Read [learnings.md](../../../learnings.md) before starting a task and note the entries you act on; update it after each task, as [CLAUDE.md](../../../CLAUDE.md) requires.
- IDs (`BE-#`/`FE-#`/`T-#`/`K#`) are this file's traceability thread and do not follow execution order; `S#`/`C#` are defined in the plan.
- **Rule:** edit your own tasks freely.

---

## References

- **Plan:** [08_list_collections-team-plan.md](./08_list_collections-team-plan.md) — contracts, scenarios, architecture, allocation. **Always read the plan before you start planning the next task** — it holds the context this file only cites (`S#`/`C#`).
- **Brief:** [08_list_collections-brief.md](./08_list_collections-brief.md) — the source feature brief behind the plan.

---

## Task Breakdown

Single-role tasks in execution order, grouped into **vertical slices**.

### Dependency graph

```mermaid
flowchart LR
  K1([K1 · align])
  subgraph P1["Phase 1 · REST list"]
    BE1["BE-1 folder naming"]
    BE2["BE-2 route naming"]
    BE3["BE-3 list service"]
    BE4["BE-4 entry + REST"]
  end
  subgraph P2["Phase 2 · MCP and CLI"]
    BE5["BE-5 MCP list"]
    BE6["BE-6 parity guards"]
    FE1["FE-1 CLI --json"]
    FE2["FE-2 CLI rows"]
    T1["T-1 e2e list"]
  end
  subgraph P3["Phase 3 · Detail"]
    BE7["BE-7 detail + DELETE guard"]
    T2["T-2 e2e detail"]
  end
  subgraph P4["Phase 4 · Add keeps names"]
    BE8["BE-8 name record"]
    BE9["BE-9 startup record"]
    BE11["BE-11 add naming"]
    T3["T-3 e2e add"]
  end
  subgraph P5["Phase 5 · Delete keeps names"]
    BE12["BE-12 delete cleanup"]
    BE10["BE-10 write check"]
  end
  T4([T-4 · close-out])

  K1 --> BE1 & FE1
  BE1 --> BE2 & BE3
  BE2 --> BE4 & BE8
  BE3 --> BE4 & BE5
  BE4 --> BE5 & BE6 & BE7 & FE1 & FE2
  BE5 --> BE6 & T1
  FE1 --> FE2
  FE2 --> T1
  BE7 --> T2 & BE11
  BE8 --> BE9 & BE11 & BE10
  BE9 --> T3 & BE12
  BE11 --> T3 & BE12
  BE12 --> BE10
  BE6 --> T4
  T1 --> T4
  T2 --> T4
  T3 --> T4
  BE10 --> T4
```

### Phase 0 · Kickoff *(prerequisite; the one cross-cutting step)*

- [x] **K1** — Agree the contracts and scenarios with the team #team
    - — · 1.0h
    - completes C1, C2, C3, C4, C5, C6, C7
    - Tests

### Phase 1 · List stored and configured collections over REST, with same-named folders under names every route accepts *(walking skeleton: one shape, `searchable`, status, live counts)*

- [x] **BE-1** — One folder-naming function in [sync.py](../../../archon_search/sync.py): `configured_collection_paths`, the clash rule over pinned then plain folders, one entry per resolved path; `SearchCollectionSync.build_desired` delegates to it; `_name_at_depth` moves to module level; base names still come from `path_to_collection_name` #backend-role
    - Use Case · 3.0h
    - needs K1 · completes C4, S24
    - Tests
        - #unit_test — `test_configuredPaths_sameBasename_getsDistinctNames` — `a/docs` and `b/docs` become `a_docs` and `b_docs`
        - #unit_test — `test_configuredPaths_tildeAndAbsolute_oneEntry` — one folder written two ways, or listed in both lists, appears once
        - #unit_test — `test_buildDesired_matchesConfiguredPaths` — sync and the list name the same folders identically
- [x] **BE-2** — Switch every caller to `configured_collection_paths` and delete `_all_collection_paths`: the list, detail, write and other per-collection routes (`GET /collections/{name}/migrations/pending` included) of [routes_collections.py](../../../archon_search/server/routes_collections.py), [routes_status.py](../../../archon_search/server/routes_status.py), MCP `update_collection`, and the pinned names of [route_service.py](../../../archon_search/services/route_service.py); delete the two allowlist edges in [test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py); update the basename-clash test in [test_routes_status.py](../../../tests/test_routes_status.py), the patched import in [test_routes_route_telemetry.py](../../../tests/server/test_routes_route_telemetry.py) and the helper import in [test_lcd_be32_mcp_description_tools.py](../../../tests/integration/test_lcd_be32_mcp_description_tools.py) #backend-role
    - Interface Adapter · 4.0h
    - needs BE-1 · completes S13, S14, S33
    - Tests
        - #integration_test — `test_perCollectionRoutes_resolveClashNames` — list, detail, delete, `migrations/pending`, `update_collection` and `/status` resolve `a_docs`; `docs` is unknown
        - #integration_test — `test_route_pinsClashResolvedName` — `POST /route` pins `a_docs`
- [x] **BE-3** — New `CollectionsService.list` in a new `collections_service.py` under [services](../../../archon_search/services): membership predicate, caller-namespace keying, `searchable`, live counts for stored entries, status rule with count-failure fallback, one entry builder, sort by name, `ServiceError` `METADATA_STORE_ERROR` on a metadata read failure; factory in [container.py](../../../archon_search/services/container.py) that tolerates a missing config or state store #backend-role
    - Use Case · 8.0h
    - needs BE-1 · completes C1, C3, S2, S3, S4, S8, S25
    - Tests
        - #unit_test — `test_list_membershipByNamespace` — a non-default namespace sees only its stored rows; a folder stored by any namespace is not configured-only; with rows of one name in two namespaces (injected), the entry takes the caller's row
        - #unit_test — `test_status_recordedElseIndexedElseNotYet` — recorded progress wins; a missing or corrupt state gives `indexed` or `not_yet_indexed`
        - #unit_test — `test_counts_failure_fallsBackToSavedOrLastIndexed` — a failed count shows 0 and never turns an indexed collection into `not_yet_indexed`
        - #unit_test — `test_list_readsStateOnce_countsOnlyStored` — one state read, no store counts for unstored entries
        - #unit_test — `test_list_entryValuesByOrigin` — a wrong-path configured folder: empty description, counts 0, `not_yet_indexed`, `namespace` `default`, null timestamps, configured model; a synced one: `done` and its path; a direct-ingest one: `indexed`, empty path, `last_indexed` set; counts are the live store counts, not the saved ones
        - #unit_test — `test_factory_missingConfigAndStateStore` — the factory builds and lists without either
- [x] **BE-4** — Wire entry and REST reads: `CollectionSummary` in [schemas.py](../../../archon_search/server/schemas.py) gains `searchable`, `pending_embedding_model`, `last_indexed`, `last_described` and a `Literal` status, with one render function; in [routes_collections.py](../../../archon_search/server/routes_collections.py), `list_collections` calls `CollectionsService.list` and `_build_collection_detail` uses the service entry builder, so `GET /collections/{name}`, `PATCH` and `PUT`/`DELETE` `/description` answer the same values; list declares and answers `503` `metadata_store_error`; regenerate [openapi.json](../../../openapi.json) and both OpenAPI snapshots; update the `CollectionDetail` construction in [test_schemas.py](../../../tests/server/test_schemas.py) #backend-role
    - Interface Adapter · 8.0h
    - needs BE-2, BE-3 · completes C2, C5, S1, S5, S6, S7, S10, S11, S12, S15, S20, S21 (S1, S11, S20: the REST list part)
    - Tests
        - #integration_test — `test_restList_returnsAllFieldsSortedByName` — stored and configured entries carry the 15 fields, sorted; the detail of each name matches
        - #integration_test — `test_restList_namespaceVisibility` — a namespaced key never sees configured-only folders; a folder stored by another namespace is absent for the default one
        - #integration_test — `test_restList_statusFromStateAndContent` — recorded `pending`/`in_progress`/`done`/`failed`, stored empty collection, missing or corrupt state file; a stored `failed` or `in_progress` one stays `searchable`
        - #integration_test — `test_addedCollection_heldIngest_listedSearchable` — `searchable`, 0 chunks, `not_yet_indexed`, search returns no results, not "not found"
        - #integration_test — `test_restList_afterRestart_sameOrderAndStatus` — unchanged by a restart
        - #integration_test — `test_restList_metadataFailure_503` — `503` with `metadata_store_error`, never a partial list
        - #integration_test — `test_patchAndDescription_returnListValues` — `PATCH` and `PUT`/`DELETE` `/description` answer the list entry's `status` and `searchable`

### Phase 2 · Get the same list from an MCP agent and the CLI *(MCP `list_collections`, `collection list` rows and `--json`, parity)*

- [x] **BE-5** — MCP `list_collections` in [mcp.py](../../../archon_search/server/mcp.py) becomes a thin adapter returning REST's model, with the fixed `list_collections response failed schema validation` text of its sibling tools; `mcp.create_app` and `create_mcp_http_app` take `state_store`, passed from [app.py](../../../archon_search/server/app.py); delete `CollectionListItemSchema` from [mcp_schemas.py](../../../archon_search/server/mcp_schemas.py); update the pinned-old-behaviour tests in [test_mcp.py](../../../tests/test_mcp.py), [test_mcp_schemas.py](../../../tests/test_mcp_schemas.py), [test_be26_description_read_exposure.py](../../../tests/test_be26_description_read_exposure.py), [test_mcp_schema_contract.py](../../../tests/integration/test_mcp_schema_contract.py), [test_be26_mcp_description_fields.py](../../../tests/integration/test_be26_mcp_description_fields.py), [test_mcp_fail_closed.py](../../../tests/server/test_mcp_fail_closed.py), [test_mcp_error_responses.py](../../../tests/server/test_mcp_error_responses.py), [test_no_internal_error_leak_mcp.py](../../../tests/server/test_no_internal_error_leak_mcp.py), [test_mcp_namespace_propagation_be5.py](../../../tests/server/test_mcp_namespace_propagation_be5.py), [test_mcp_search_service.py](../../../tests/server/test_mcp_search_service.py) and [test_mcp_explain_service.py](../../../tests/server/test_mcp_explain_service.py) #backend-role
    - Interface Adapter · 6.0h
    - needs BE-3, BE-4 · completes C6, S1, S20, S22, S23
    - Tests
        - #integration_test — `test_mcpList_equalsRestBody` — same entries, fields, values and order, with an absent (`""`), pending and failed description, `+00:00` timestamps
        - #integration_test — `test_mcpList_metadataFailure_codedError` — `metadata_store_error`, no internal text
        - #integration_test — `test_mcpList_invalidResponse_fixedText` — a schema failure answers the fixed text with code `schema_validation_error`
        - #integration_test — `test_mcpList_unidentifiedCall_rejected` — no key gives `401`, nothing listed
- [x] **BE-6** — Parity guards: set the "S8 List collections" row's service method in [registry.py](../../../tests/parity/registry.py) and pin it in [test_parity.py](../../../tests/parity/test_parity.py); add REST and MCP response field tables to [field_registry.py](../../../tests/parity/field_registry.py) and [field_parity.py](../../../tests/parity/field_parity.py), checked in [test_field_parity.py](../../../tests/parity/test_field_parity.py), with no waiver; scan the REST and MCP list function bodies in [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py) for `count_chunks`, `count_documents`, `get_all_collections_meta` and `DEFAULT_NAMESPACE` (its module ban list alone would pass any list body), with the fake-tree fixture updated #backend-role
    - Interface Adapter · 3.0h
    - needs BE-4, BE-5 · completes S1
    - Tests
        - #unit_test — `test_listRow_namesCollectionsService` — the registry row names `CollectionsService.list`
        - #unit_test — `test_listFields_matchAcrossRestMcp` — every entry field is claimed on REST and MCP (`--json` equality is T-1)
        - #unit_test — `test_listAdapters_areThin` — adapters add no membership, count or status logic
- [x] **FE-1** — `collection list --json` in [collection.py](../../../archon_search/cli/collection.py): send through the shared CLI helpers, shape-check the array, print the REST body with `_echo_json` (widen its type hint in [_helpers.py](../../../archon_search/cli/_helpers.py) to accept a list); same exit codes as text mode #frontend-role
    - Presentation · 2.0h
    - needs K1, BE-4 · completes C7, S1, S17, S19, S20
    - Tests
        - #unit_test — `test_listJson_printsRestArray` — stdout is the array unchanged, `[]` when empty
        - #unit_test — `test_listJson_non200OrBadBody_exit1` — 401, 503, non-array and non-object entries write to stderr and exit 1 with `--json`
        - #unit_test — `test_list_unreachableServer_exit1` — connect failure exits 1 in both modes (mocked transport; the in-process bridge cannot fail to connect)
        - #integration_test — `test_listJson_throughApp_matchesRest` — through `cli_against_app`
        - #integration_test — `test_list_throughApp_rejectedKeyAnd503_exit1` — both modes, message on stderr
- [x] **FE-2** — `collection list` text rows: append `status=`, mark `not searchable  path=` only when `searchable` is false, clean every server string (read the new fields with `.get`, like the counts beside them, so a body from an older server marks nothing; give the old-shape mocks in [test_cli_collection.py](../../../tests/test_cli_collection.py) and [test_collection_list_info_210.py](../../../tests/cli/test_collection_list_info_210.py) the new fields), and extend the zero-documents hint with check the folder path and run `archon-search sync`, keeping `jobs list`, `jobs show <id>` and the log path; empty text unchanged; existing CLI tests stay green #frontend-role
    - Presentation · 3.0h
    - needs FE-1, BE-4 · completes C7, S17, S18, S19
    - Tests
        - #unit_test — `test_listRows_showStatusAndNotSearchableMark` — row prefix unchanged, status appended, mark and path only for unsearchable
        - #unit_test — `test_listText_badBody_exit1` — a non-array body or non-object entry writes to stderr and exits 1 in text mode
        - #unit_test — `test_listRows_cleanControlCharacters` — control characters in name or path do not break rows
        - #unit_test — `test_listHint_mentionsPathAndSync` — hint when a `doc_count` is 0, naming the path check, `archon-search sync`, `jobs list`, `jobs show <id>` and the log path; none otherwise
        - #integration_test — `test_listText_throughApp_marksMissingFolder` — a configured folder with a wrong path is marked
- [ ] **T-1** — e2e and manual: the three-interface equality and the configured-folder, namespace and CLI cases, in `test_list_collections_e2e.py` with a manual checklist file, under [tests/integration](../../../tests/integration); no new smoke test. Use a nonexistent path for `not_yet_indexed` (an empty existing folder records `done`); read MCP `structuredContent` for the empty list (the shared tool-call helper rejects empty content) #tester-role
    - — · 6.0h
    - needs BE-5, FE-2 · completes S1, S2, S3, S4, S8, S11, S13, S17, S18, S22
    - Tests
        - #e2e_test — `test_e2e_threeInterfacesListSameEntries` — REST, MCP and `--json` equal and sorted, with the expected values: wrong path `searchable` false, counts 0, empty description, `not_yet_indexed`; synced `done` with its path; direct-ingest `indexed`, empty path, `last_indexed` set; same-named folders `a_docs` and `b_docs`, no `docs`; search answers match `searchable`
        - #e2e_test — `test_e2e_liveCountsAfterDeleteAndExpiry` — all three interfaces show new counts
        - #e2e_test — `test_e2e_namespaceSeesOnlyOwn_andBadKeyRejected` — namespace isolation and `401` on REST, MCP and `--json` (CLI exit 1)
        - #e2e_test — `test_e2e_emptyServerAndTextRows` — `[]`, "No collections found.", row marks and hint
        - #manual_test — Terminal readability — CLI rows with long paths are readable on a real terminal (non-automatable: visual judgement, no terminal width in `CliRunner`)
        - #manual_test — Real MCP agent — an agent on an installed server picks a searchable collection (non-automatable: real LLM client and service-managed server, non-deterministic choice)

### Phase 3 · View one collection without a failure on an unstorable name or an unreadable metadata store *(same values as its list entry, a leftover table included; `DELETE` lookup agrees)*

- [x] **BE-7** — Detail and `DELETE` visibility use the service membership predicate in `_visible_meta_or_404`; a name that is invalid or over 64 characters is unstored with no store call (configured answers as unstored, otherwise `404`); a metadata read failure answers `503` on `GET /collections/{name}`, declared in OpenAPI, mapped in that route and not in `_visible_meta_or_404`, so `DELETE` answers it as today; regenerate both snapshots and [openapi.json](../../../openapi.json) #backend-role
    - Interface Adapter · 5.0h
    - needs BE-4 · completes C5, S9, S15, S20, S34
    - Tests
        - #integration_test — `test_detail_invalidName_noStoreCall` — no `500`; configured answers `200` unstored, unknown answers `404`
        - #integration_test — `test_delete_invalidName_noStoreCall` — no `500`; configured is removed as config-only, unknown answers `404`
        - #integration_test — `test_detail_metadataFailure_503` — `metadata_store_error`, not an unhandled `500`
        - #integration_test — `test_detailAndList_countFailure_keepIndexed` — also right after the first ingest of an added collection
        - #integration_test — `test_detail_leftoverTable_reportsZeroCounts` — unstored configured folder reports counts and ACL counts 0
- [x] **T-2** — e2e: every listed collection's detail equals its list entry, including a direct-ingest one and a configured-only one with a leftover table #tester-role
    - — · 2.0h
    - needs BE-7 · completes S15
    - Tests
        - #e2e_test — `test_e2e_detailEqualsListEntryForEveryCollection` — status, `searchable`, counts, path, namespace and both timestamps agree; the direct-ingest `last_indexed` is not null

### Phase 4 · Add a same-named folder and every other keeps its name *(`collection add`, restart, upgrade, install, config edits)*

- [x] **BE-8** — Name record in [sync.py](../../../archon_search/sync.py): `<db_path>/folder_names.json` (expand `db_path`), priority recorded, then `sync_manifest.json` (skip `archon-history`, first entry wins), then the clash rule lengthened until unique; one tolerant manifest loader (absent, unreadable, undecodable, corrupt or non-object reads as empty) serves both the naming and `SearchCollectionSync._load_manifest`; `build_desired` passes the store's `db_path` to the shared function; recorded names are taken first and a recorded or manifest name another path already holds is skipped; a missing record or manifest reads as empty silently, an unreadable, corrupt or non-object one with a warning; `added()` of C4 with its two refusals; `remember_folder_names`, record and forget writes, atomic, failure only logged; give the tests that build a bare `SearchConfig` and read names ([test_route_service.py](../../../tests/services/test_route_service.py), [test_watch_sync_guard.py](../../../tests/test_watch_sync_guard.py), [test_mcp_update_collection.py](../../../tests/server/test_mcp_update_collection.py)) a `tmp_path` `db_path` #backend-role
    - Use Case · 6.0h
    - needs BE-2 · completes C4, S32, S36
    - Tests
        - #unit_test — `test_names_recordedBeatsManifestBeatsDerived` — priority order; a recorded name beats another path's manifest name, whatever the path order
        - #unit_test — `test_names_badRecordOrManifest_fallsBack` — missing reads as empty silently; corrupt, undecodable or non-object with a warning; a sync over such a manifest does not raise
        - #unit_test — `test_names_lengthenUntilUnique` — a derived name another path holds, recorded and manifest names included, gets more path components, then a hash
        - #unit_test — `test_added_nameAndRefusals` — `b/docs` beside `a/docs` is `b_docs`; stored or invalid name refused
        - #unit_test — `test_remember_prunes_recordAndForgetDoNot` — only startup pruning drops paths; a failed write does not raise
- [x] **BE-9** — The server lifespan in [app.py](../../../archon_search/server/app.py) records folder names before the watcher's `build_desired` and before the startup sync, outside the watch condition (a deliberate exception to the no-file-I/O-before-yield rule of the startup sync); `_bootstrap_collections` in [installer.py](../../../archon_search/install/installer.py) records them too before its sync of the pinned paths only, so it names a pinned folder as the server does #backend-role
    - Frameworks & Drivers · 3.0h
    - needs BE-8 · completes S31, S32
    - Tests
        - #integration_test — `test_startup_recordsAndPrunesNames` — every configured path is recorded, removed paths are dropped
        - #integration_test — `test_upgrade_keepsManifestNames` — a manifest name unlike today's derivation and no name record: start and sync keep it, except a name another path holds
        - #integration_test — `test_restart_afterConfigEdit_keepsSurvivorName` — with `a/docs` synced and `b/docs` missing on disk (never in the manifest), removing `a/docs` drops `a_docs` and leaves `b_docs` its name
        - #integration_test — `test_installBootstrap_namesPinnedAsServer` — with `a/docs` pinned and `b/docs` configured, the install sync stores `a_docs`, not `docs`
- [x] **BE-11** — `add_collection` in [routes_collections.py](../../../archon_search/server/routes_collections.py): record all current names, take the new name from `added()`, refuse with the two `409` texts before the config write, clear that name's recorded progress, record the new path with the config append, all with no `await` from the repeated dedup check to the record; then take the collection lock before the stub write (the one already pre-acquired for the ingest task) and write the stub with `update_collection_meta(..., _locked_by_caller=True)` (the lock is not reentrant; every early return releases it), re-read the stored names under it, and when an ingest stored the name meanwhile answer `409` "collection name already registered", rolling back only the config entry and the record; every rollback forgets the new path; regenerate the OpenAPI files if they change #backend-role
    - Interface Adapter · 8.0h
    - needs BE-7, BE-8 · completes C4, C5, S26, S27, S29, S30, S34, S35, S37
    - Tests
        - #integration_test — `test_add_sameBasename_getsLongerName` — `b/docs` beside stored or unstored `a/docs` is `b_docs`, `a/docs` stays `docs` after a sync and a restart; also with the record lost while the server runs and `a/docs` stored by `add` or ingest but absent from the sync manifest
        - #integration_test — `test_add_refusals_leaveConfigAndStore` — name stored by any namespace, or invalid/too long, gives its `409` text
        - #integration_test — `test_add_concurrent_distinctOrRefused` — `a/docs` with `b/docs` both accepted, same path twice one refused
        - #integration_test — `test_add_nameIngestedMeanwhile_409` — a `POST /ingest` storing the name between the first read and the stub write: `409`, its metadata row unchanged, config and record rolled back
        - #integration_test — `test_add_clearsStaleProgress_andRollbackForgets` — no old `failed`; a failed add leaves no record
- [ ] **T-3** — e2e: add `b/docs` beside a never-stored `a/docs`, restart and sync, and check both names; set the app's config path so the add is persisted and keep `a/docs` empty or nonexistent #tester-role
    - — · 3.0h
    - needs BE-9, BE-11 · completes S26
    - Tests
        - #e2e_test — `test_e2e_addSameNamedFolder_keepsNamesAfterRestart` — `b_docs` stored and searchable, `a/docs` stays configured-only `docs`

### Phase 5 · Delete a collection and the others keep their names and documents *(`DELETE`, re-add, a delete during a sync)*

- [ ] **BE-12** — `DELETE /collections/{name}` removes recorded progress (best-effort) after the removal succeeded (both success exits), and forgets the folder name on every exit that leaves the config entry removed (success, and the `500` after the table was dropped), and removes its sync manifest entry with `manifest_remove_entry` (hardened to ignore an undecodable or non-object manifest, so it never fails the delete), only when the config no longer holds the path; a rolled-back delete keeps all of them; regenerate the OpenAPI files if the `DELETE` docstring changes #backend-role
    - Interface Adapter · 4.0h
    - needs BE-9, BE-11 · completes S16, S28
    - Tests
        - #integration_test — `test_delete_thenReadd_noOldProgress` — after a REST delete and re-add or ingest, no old `done`/`failed`
        - #integration_test — `test_delete_thenDirectIngest_survivesSync` — content ingested under a deleted folder's name is still there after the next sync
        - #integration_test — `test_delete_sameNamedPair_keepsOther` — `b_docs` keeps its name and documents with no sync, and after restart and sync; the manifest no longer holds the deleted name
        - #integration_test — `test_delete_metaDeleteFails_forgetsName` — after the `500`, the record no longer holds the removed path
        - #integration_test — `test_delete_rolledBack_keepsNameAndProgress` — a failed delete changes neither
        - #integration_test — `test_delete_damagedManifest_succeeds` — an undecodable or non-object manifest does not turn the delete into a `500`
- [ ] **BE-10** — `SearchCollectionSync._is_configured` and the watcher's `_sync_watched_collection` write only while the live config still maps that name to that path (a sync with no config reader writes), and the sync's last manifest write keeps no name that no longer maps to its path (deferred drops stay) #backend-role
    - Use Case · 4.0h
    - needs BE-8, BE-12 · completes C4, S38
    - Tests
        - #unit_test — `test_isConfigured_staleName_false` — a name from before a delete and re-add writes nothing
        - #integration_test — `test_sync_staleName_writesNothing` — sync path
        - #integration_test — `test_watcher_staleName_writesNothing` — watcher path
        - #integration_test — `test_sync_deleteMidRun_manifestEntryStaysRemoved` — a `DELETE` during a sync is not undone by its manifest write

### Phase 6 · Close-out

- [ ] **T-4** — Project close-out and acceptance fact-check #tester-role
    - — · 10.0h
    - needs all prior tasks · completes (acceptance gate)
    - Tests
    - Duties
        - Update all documentation per [08_list_collections-team-plan.md](./08_list_collections-team-plan.md)'s "Documentation update" section, tick S8 in [roadmap.md](./roadmap.md), run the plan's manual documentation sweep for completeness, regenerate the C5 OpenAPI file in [tsp_contract](../../../tsp_contract) if the contract changed, and follow the [learnings.md](../../../learnings.md) rules of [CLAUDE.md](../../../CLAUDE.md).
        - Fix all build and lint warnings, if any (`uvx ruff@0.17.3 check .`).
        - Run the full test suite and fix every failing test, including any unrelated to this feature; the existing `collection list` smoke assertions must stay green.
        - Validate every Acceptance criterion of the plan one-by-one with a fact check — no assumptions; confirm each is genuinely done.

**Critical path:** K1 → BE-1 → BE-3 → BE-4 → BE-7 → BE-11 → BE-12 → BE-10 → T-4 (51.0h).
