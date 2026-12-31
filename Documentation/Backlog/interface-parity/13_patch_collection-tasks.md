---
feature: Change a collection's settings on REST, MCP and CLI
plan: 13_patch_collection-team-plan.md
status: draft
---

# 13-PATCH · Change a collection's settings on REST, MCP and CLI — Task Breakdown

**Story Points:** 13 — estimated 2026-12-31 with /estimate

**How to read this file**

- This is the **order view** for the team plan: every task is a single-role checkbox in execution order, opening with a dependency graph.
- **Phases are vertical slices**: each delivers a working end-to-end increment, not a horizontal layer. No separate "integrate" phase. Sliced with the `vertical-slicer` skill.
- Each task carries the **role tag at the end of its title line**, then sub-bullets: **layer · estimate** (decimal hours), **needs · completes**, and a **Tests** block. **needs** = predecessor tasks; **completes** = the scenario `S#` (from the plan) it makes true or contributes to, or the contract `C#` it realises. `rule N` is a numbered rule of the C1 contract.
- **Tests** are tagged by level. **Unit and integration tests belong to the implementing dev** (test-first); **e2e and manual tests are the tester's tasks**. The close-out task writes no tests.
- Every task is one commit and leaves the default test suite green: it updates or deletes the existing tests its own change breaks. The test files named in a task are the known ones, not a promise that no other breaks.
- **Tag no release before T-4 is done:** the [BREAKING.md](../../../BREAKING.md) entry is written there.
- Read [learnings.md](../../../learnings.md) before starting a task and note the entries you act on; update it after each task, as [CLAUDE.md](../../../CLAUDE.md) requires.
- IDs (`BE-#`/`FE-#`/`T-#`/`K#`) are this file's traceability thread; `S#`/`C#` are defined in the plan.
- **Rule:** edit your own tasks freely.

---

## References

- **Plan:** [13_patch_collection-team-plan.md](./13_patch_collection-team-plan.md) — contracts, scenarios, architecture, allocation. **Always read the plan before you start planning the next task** — it holds the context this file only cites (`S#`/`C#`).
- **Brief:** [13_patch_collection-brief.md](./13_patch_collection-brief.md) — the source feature brief behind the plan.

---

## Task Breakdown

Single-role tasks in execution order, grouped into **vertical slices**.

### Dependency graph

```mermaid
flowchart LR
  K1([K1 · align])
  subgraph P1["Phase 1 · Change settings over REST by one set of rules"]
    BE1["BE-1 bounds + error kind"]
    BE2["BE-2 service rules"]
    BE3["BE-3 reindex + write guards"]
    BE4["BE-4 REST cutover"]
  end
  subgraph P2["Phase 2 · Set up a folder with nothing indexed"]
    BE5["BE-5 sync embedder"]
    BE6["BE-6 record creation"]
    T1["T-1 e2e"]
  end
  subgraph P3["Phase 3 · Change settings over MCP"]
    BE7["BE-7 MCP tool"]
  end
  subgraph P4["Phase 4 · Change settings from the terminal"]
    FE1["FE-1 collection update"]
    BE8["BE-8 field parity"]
    T2["T-2 e2e + manual"]
  end
  subgraph P5["Phase 5 · Upkeep on every visible collection"]
    BE9["BE-9 upkeep routes"]
    T3["T-3 e2e"]
  end
  T4([T-4 · close-out])

  K1 --> BE1 & BE5 & BE9
  BE1 --> BE2
  BE2 --> BE3
  BE3 --> BE4
  BE4 --> BE6 & BE7 & FE1
  BE5 --> BE6
  BE1 --> FE1
  BE6 --> T1
  BE7 --> BE8 & T2 & T3
  FE1 --> BE8 & T2 & T3
  BE6 --> T3
  BE9 --> T3
  T1 --> T4
  T2 --> T4
  T3 --> T4
  BE8 --> T4
```

### Phase 0 · Kickoff *(prerequisite; the one cross-cutting step)*

- [x] **K1** — Agree the contracts and scenarios #team
    - — · 0.5h
    - completes C1, C2, C3, C4, C5
    - Tests

### Phase 1 · Change a collection's settings over REST by one set of rules *(walking skeleton: a REST client changes model and expiry, or is told why not)*

- [x] **BE-1** — Move the expiry bounds into [constants.py](../../../archon_search/constants.py) and add `ServiceErrorKind.REINDEX_IN_PROGRESS` #backend-role
    - Use Case (with Interface Adapters) · 2.0h
    - needs K1 · completes C1, S6, S12
    - The bounds replace `_TTL_MIN`/`_TTL_MAX` in [schemas.py](../../../archon_search/server/schemas.py), the copies in [routes_jobs.py](../../../archon_search/server/routes_jobs.py) and `_INT32_MAX` in [mcp.py](../../../archon_search/server/mcp.py).
    - The kind goes into [service_error.py](../../../archon_search/services/service_error.py) with the existing `conflict` code, a fixed detail equal to today's `409` text and no telemetry row. Every REST error table needs a row; only the table in [routes_collections.py](../../../archon_search/server/routes_collections.py) is reachable (`409`, body with `detail` only).
    - Same commit, or the suite fails (each asserts its table covers every kind; add the unreachable row): [test_routes_explain_service_adapter.py](../../../tests/server/test_routes_explain_service_adapter.py), [test_routes_jobs_service_adapter.py](../../../tests/server/test_routes_jobs_service_adapter.py), [test_routes_keys_service_adapter.py](../../../tests/server/test_routes_keys_service_adapter.py), [test_routes_route_service_adapter.py](../../../tests/server/test_routes_route_service_adapter.py), [test_routes_search_service_adapter.py](../../../tests/server/test_routes_search_service_adapter.py) and [test_routes_search_with_context.py](../../../tests/server/test_routes_search_with_context.py).
    - Tests
        - #unit_test — `test_serviceErrorKinds_reindexInProgress` — extend the closed-set and fixed-detail cases of [test_service_error.py](../../../tests/services/test_service_error.py)
        - #unit_test — `test_collectionsErrorTable_reindexInProgress_is409WithDetailOnly` — the reachable row

- [x] **BE-2** — Add `CollectionsService.update` in [collections_service.py](../../../archon_search/services/collections_service.py): visibility, values, model rules and one row write (rules 1–4, 7 and 9) #backend-role
    - Use Case · 8.0h
    - needs BE-1 · completes C1, S3, S4, S7, S8, S9, S10, S11, S14, S19, S21
    - First write characterization tests of the state machine that stays, green on today's code and after BE-4: real app, registered same-size models, no validator patch, over REST `PATCH` on a folder added with `POST /collections/` (a single-file ingest or an unconfigured collection is not green on both).
    - Make the command's "absent" marker for the expiry an `Enum`, not a dataclass: field parity recurses into dataclasses.
    - Reuse `lookup_visible`, `resolve_active_model`, `validate_embedding_model` and `locked_collection_meta`. Build the unsupported-model text from the sorted model registry, never from `str(exc)`.
    - A row seen by rule 1 but gone under the lock is "not visible", and record creation is never reached from it. A configured folder without a row keeps today's "not found" answer until BE-6.
    - Tests
        - #integration_test — `test_update_keptStateMachine` — characterization: same model, same pending, cancel, pending with chunks, at once without chunks, description vector dropped (S3, S10)
        - #unit_test — `test_update_refusalsWriteNothing` — unknown model, expiry out of range, other size (also after all documents were deleted), no source folder, each with a valid expiry (S6, S7, S8, S9)
        - #unit_test — `test_update_currentAndStuckPendingModel` — effective current model on an unpinned row is no change; current model cancels a stuck switch; the stuck pending model asked again is refused (S10, S11)
        - #unit_test — `test_update_appliesBothInOneWrite` — omitted keeps, `null` removes, one write; neither setting writes nothing (S4, S21)
        - #unit_test — `test_update_notVisibleAndFailures` — foreign name (admin included), row gone under the lock, lock timeout, unreadable metadata (S14, S19)
        - #integration_test — `test_update_sizeAndStuckSwitch_realStore` — on a real store another size is still refused after all documents were deleted, and a stuck switch seeded by a direct metadata write is refused when asked again (S8, S11)

- [x] **BE-3** — Add the running-reindex and write-in-progress guards to `update` (rules 5 and 6) and pass it the job store #backend-role
    - Use Case · 4.0h
    - needs BE-2 · completes S12, S18
    - `build_collections_service` and `build_collections_service_from_state` in [container.py](../../../archon_search/services/container.py) take an optional job store; without one, rule 5, the job half of rule 6 and the pointer clearing are skipped.
    - Use `may_write_collection` (`CANCELLING` included), `JobStore.find_active_collection_job` and `SearchStore.has_active_writer`.
    - Tests
        - #unit_test — `test_update_runningReindex_conflictsOnlyOnModelStateChange` — `PENDING`, `RUNNING` and `CANCELLING`; expiry accepted; current model with nothing pending and the pending one again accepted (S12)
        - #unit_test — `test_update_reindexPointer` — a `CANCELLING` job keeps it, a finished or missing job's pointer is cleared (S12)
        - #unit_test — `test_update_switchAtOnceDuringWrite_storeBusy` — active writer and active job variants, nothing saved (S18)
        - #unit_test — `test_update_withoutJobStore_skipsJobChecks` — and the factory passes the app's job store when there is one
        - #integration_test — `test_update_switchWhileRealWriterHoldsCollection_storeBusy` — a real collection writer on a collection without chunks (S18)

- [x] **BE-4** — Cut REST `PATCH /collections/{name}` over to `CollectionsService.update` (C2) #backend-role
    - Interface Adapter · 7.0h
    - needs BE-3 · completes C2, S1, S6, S14, S19
    - `patch_collection` in [routes_collections.py](../../../archon_search/server/routes_collections.py) builds the command from the fields that were sent, renders with `render_collection_detail`, and branches `STORE_BUSY` to `store_busy_503(STORE_BUSY_DETAIL)` before `_error_response`, which would send the service text.
    - `PatchCollectionBody` in [schemas.py](../../../archon_search/server/schemas.py) refuses a boolean expiry with a `before` validator; the published schema does not change.
    - `_add_collection` still imports `validate_embedding_model`, so tests that patch it on the route module keep passing while doing nothing: re-target them to the service module or delete them.
    - Same commit, or the suite fails: regenerate both OpenAPI snapshots ([server](../../../tests/server/openapi_snapshot.json), [contract](../../../tests/contract/openapi_snapshot.json)) and drop the route's entries from [test_no_wire_str_exc.py](../../../tests/test_no_wire_str_exc.py).
    - [registry.py](../../../tests/parity/registry.py) S13 row: name `CollectionsService.update`. [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py): scan `patch_collection` with the plan's banned names and add a clean body to the synthetic tree.
    - Update or delete, never re-pin: [test_routes_collections.py](../../../tests/test_routes_collections.py) (different-size pending switch now `422`; "not in config" 404s; mocks need `get_stored_vector_dimension` and `has_active_writer`), [test_s327_patch_embedding_model_registry.py](../../../tests/test_s327_patch_embedding_model_registry.py), [test_collection_meta_rmw_race.py](../../../tests/test_collection_meta_rmw_race.py), [test_e2a_be4_rest_routes.py](../../../tests/test_e2a_be4_rest_routes.py), [test_be26_description_read_exposure.py](../../../tests/test_be26_description_read_exposure.py) and [test_http_per_collection_model.py](../../../tests/integration/test_http_per_collection_model.py).
    - Tests
        - #integration_test — `test_restPatch_visibleUnconfiguredCollection` — expiry `200`, another model `422` for the missing source folder, not `404` (S9, S14)
        - #integration_test — `test_restPatch_refusals` — `1` and `2147483647` accepted; boolean expiry, `0`, `2147483648`, other size refused; `404` for unknown, foreign and invalid names; `409` during a reindex (S6, S7, S12, S14)
        - #integration_test — `test_restPatch_busyAndMetadataErrors` — `503` with `Retry-After` and the unchanged body; unreadable metadata `503`, not `500` (S19)

### Phase 2 · Set up a configured folder with nothing indexed *(an operator sets expiry or model before the first file)*

- [x] **BE-5** — Make every folder-sync write in [sync.py](../../../archon_search/sync.py) embed with the model of the record as it stands after writer registration #backend-role
    - Use Case · 4.0h
    - needs K1 · completes S16
    - `_ingest_collection` reads the record itself; remove its `meta` parameter and the resume step's read before registration. One helper picks the embedder for it and for `_apply_collection_changes`.
    - No fallback to the global model: when the record's model cannot be loaded, or the record cannot be read, write nothing and report the collection's sync error so the next sync retries.
    - Two reads turn a failure into "no record", which means the global model: the one in `sync_collection` (watcher) and `_meta_or_none` (the changed-files step). Tell "no record" apart from "read failed" in both.
    - `make_embedder` loads no weights and raises only for an unknown name, so await `warmup()` for a non-global model; only when there are new or changed files, so a deletion-only change still applies.
    - Update the pinned cases in [test_sync.py](../../../tests/test_sync.py). Its shared `make_mock_pipeline` (also used by [test_no_internal_error_leak_sync.py](../../../tests/test_no_internal_error_leak_sync.py)) leaves `get_collection_meta` a plain mock, which would now read as a failed read: give it an `AsyncMock` returning `None`.
    - Tests
        - #unit_test — `test_sync_newFolderWithRecord_embedsWithRecordModel` — first ingest, also without a chunk table
        - #unit_test — `test_sync_recordReadAfterWriterRegistration` — a switch landing before registration is honoured
        - #unit_test — `test_sync_unloadableModel_skipsWriteAndReportsError` — new, resume and update paths
        - #unit_test — `test_sync_unreadableRecord_skipsWrite` — changed-files and watcher paths
        - #unit_test — `test_sync_unloadableModel_stillAppliesDeletions` — deletion-only change

- [x] **BE-6** — Create the record of a configured folder that has none, under the collection lock (rule 8) #backend-role
    - Use Case · 4.0h
    - needs BE-4, BE-5 · completes S15, S16, S19, S21
    - Fields as `_write_stub_and_create_job` writes them; `schema_version` is the current store version without a chunk table and `0` with one. Read all rows again under the lock and never write over one that appeared.
    - A configured name the store cannot hold is refused as `validation_error` when a record is needed, and answered with its detail otherwise: its table calls raise `ValueError`.
    - Update the "no record" `PATCH` 404 cases in [test_routes_collections.py](../../../tests/test_routes_collections.py).
    - Tests
        - #unit_test — `test_update_configuredFolder_createsRecordOnlyWhenNeeded` — expiry or another model creates it, current model, `null` expiry or neither setting does not (S15, S16, S21)
        - #unit_test — `test_update_recordCreationRaces` — a row that appeared meanwhile is kept, a deleted folder is not recreated, unstorable name (S19)
        - #integration_test — `test_restPatch_folderSwitch_thenSyncEmbedsWithNewModel` — switch to a model of another size on an empty folder, sync, stored vectors have that size (S16)

- [ ] **T-1** — Prove that a folder's first files get the expiry set before them, in `tests/integration/test_patch_collection_e2e.py` #tester-role
    - — · 2.0h
    - needs BE-6 · completes S15
    - Boot the app first, then set `config.collections` directly (not `POST /collections/`, which writes a record and starts an ingest), so nothing is indexed. Build on the helpers of [conftest.py](../../../tests/integration/conftest.py).
    - Tests
        - #e2e_test — `test_patch_configuredFolder_firstFilesGetExpiry` — `PATCH` an expiry, the record exists at once, sync, the files are listed as expiring

### Phase 3 · Change a collection's settings over MCP *(an agent makes the same change)*

- [x] **BE-7** — Cut MCP `update_collection` in [mcp.py](../../../archon_search/server/mcp.py) over to the service, with `default_ttl_seconds` and an optional `embedding_model` (C4) #backend-role
    - Interface Adapter · 6.0h
    - needs BE-4 · completes C4, S4, S6, S12, S21
    - A `default_factory` sentinel as the Python default keeps omitted apart from `null` and shows no schema default; normalise anything that is not `None` or an `int` to "absent", because direct calls receive the field object. Reuse the `_bool_as_zero` validator so a boolean fails the range check.
    - `_shared_collections_service` passes the job store. Update the tool description as C4 states and the `create_app` docstring.
    - Same commit: scan the tool in [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py), allow `job_store` for `_shared_collections_service`, add the clean tool body, and drop the tool's entries from [test_no_wire_str_exc.py](../../../tests/test_no_wire_str_exc.py).
    - Update or delete, never re-pin: [test_mcp_update_collection.py](../../../tests/server/test_mcp_update_collection.py), [test_mcp_collection_edits.py](../../../tests/integration/test_mcp_collection_edits.py), [test_mcp.py](../../../tests/test_mcp.py), [test_mcp_namespace_propagation_be5.py](../../../tests/server/test_mcp_namespace_propagation_be5.py), [test_no_internal_error_leak_mcp.py](../../../tests/server/test_no_internal_error_leak_mcp.py) and [test_collection_meta_rmw_race.py](../../../tests/test_collection_meta_rmw_race.py).
    - Tests
        - #unit_test — `test_mcpUpdate_schemaAndOmittedVersusNull` — optional model, no expiry default; omitted keeps, `null` removes (S4)
        - #unit_test — `test_mcpUpdate_codedErrors` — every C4 code, a boolean expiry included, no internal detail; `1` and `2147483647` accepted (S6, S12, S19)
        - #integration_test — `test_mcpUpdate_matchesRest` — same detail as REST; neither setting changes nothing; no identity reads nothing (S21)

### Phase 4 · Change a collection's settings from the terminal *(an operator makes the change; all three interfaces proven equal)*

- [x] **FE-1** — Add `archon-search collection update <name>` in [cli/collection.py](../../../archon_search/cli/collection.py) per C5 #frontend-role
    - Presentation · 6.0h
    - needs BE-1, BE-4 · completes C5, S1, S3, S4, S6, S7, S9, S14, S19, S20
    - The command and its unit tests can be built against C2 alongside Phase 1; only the integration test needs BE-4.
    - Extract the field lines of `info` into one renderer. Keep `--default-ttl` and `--no-default-ttl` as two options (field parity reads one long flag per option). Check usage errors before the API key is resolved, and test options against `None`, so `--model ""` is sent.
    - `_given` drops `None`, so add the `null` of `--no-default-ttl` to the body after it.
    - Reuse `_collection_segment`, `_given`, `_send_or_exit`, `_error_message` and the lock-waiting timeout of [cli/_helpers.py](../../../archon_search/cli/_helpers.py); add the command to its two comments that list such commands, and to the module docstring of `collection.py`.
    - Same commit: claim `collection update` and drop the CLI waiver in the S13 row of [registry.py](../../../tests/parity/registry.py), or the parity test fails; add the command to the lock-timeout case of [test_cli_collection.py](../../../tests/test_cli_collection.py).
    - Tests
        - #unit_test — `test_update_requestAndUsageErrors` — only given fields, `null` for `--no-default-ttl`, `1` and `2147483647` sent; no option, both TTL flags or out of range is exit 2 with no request (S4, S6, S20)
        - #unit_test — `test_update_textJsonAndReindexHint` — same lines as `info`; `--json` alone; hint only with `--model` and a pending model, name quoted (S1, S3)
        - #unit_test — `test_update_failures_oneCleanLine` — `401`, `404`, `409`, both `422` shapes, `503` with `Retry-After`, wrong body shape, connect failure (S7, S19)
        - #integration_test — `test_cliUpdate_againstTheApp` — set then remove the expiry, `--json` equals `GET`; other size, a model on a single-file-ingest collection and an unknown name print one line (S4, S7, S9, S14)

- [ ] **BE-8** — Add request and response field parity and the row test for the update operation in [field_registry.py](../../../tests/parity/field_registry.py), [field_parity.py](../../../tests/parity/field_parity.py), [test_field_parity.py](../../../tests/parity/test_field_parity.py) and [test_parity.py](../../../tests/parity/test_parity.py) #backend-role
    - Interface Adapter · 1.5h
    - needs BE-7, FE-1 · completes C2, C4, C5
    - The CLI side of `default_ttl_seconds` maps to both `--default-ttl` and `--no-default-ttl`; `--json`, `--api-url` and `--api-key` are transport exemptions.
    - Tests
        - #unit_test — `test_collectionUpdateFields_matchAcrossInterfaces` — REST, MCP and CLI request fields; REST and MCP response fields
        - #unit_test — `test_patchRow_namesCollectionsService` — all three surfaces claimed without waiver

- [ ] **T-2** — Prove the change on all three interfaces, in `tests/integration/test_patch_collection_e2e.py` and `tests/integration/test_patch_collection_manual_checklist.md` #tester-role
    - — · 9.0h
    - needs BE-7, FE-1 · completes S1, S2, S4, S5, S7, S9, S22
    - Detail-equality helpers are in [test_collection_info_e2e.py](../../../tests/integration/test_collection_info_e2e.py). Same-size pair: `BAAI/bge-small-en-v1.5` and `sentence-transformers/all-MiniLM-L6-v2`; other size: `BAAI/bge-base-en-v1.5`. Fetch the second model into the cache before the offline manual run.
    - Tests
        - #e2e_test — `test_update_sameOutcomeOnAllThree` — pending model and expiry, equal details, reindex hint, omit and remove (S1, S4)
        - #e2e_test — `test_update_switchThenReindexPromotes` — after the change a new file gets the new default and old content keeps its dates; the reindex makes the model active and applies the current default (S2, S5)
        - #e2e_test — `test_update_refusalsOnAllThree` — other size, unknown model, no source folder also when emptied; nothing saved (S7, S9)
        - #e2e_test — `test_update_otherNamespaceKey_notFoundOnAllThree` — second-namespace key
        - #manual_test — Installed server smoke — all three interfaces with the default key and a second-namespace key; companions `test_update_sameOutcomeOnAllThree`, `test_update_otherNamespaceKey_notFoundOnAllThree`
        - #manual_test — Real model switch — same-size model, reindex, search (non-automatable: needs real weights, the suite stubs them)
        - #manual_test — Real agent over MCP — sets an expiry, removes it with `null`, reads a refusal (non-automatable: judges how a real agent reads the text)
        - #manual_test — 80- and 120-column terminal — output stays readable (non-automatable: visual judgement of a real terminal)

### Phase 5 · Upkeep on every visible collection *(pending migrations, migrate and reindex-metadata no longer answer "not found" for a listed collection)*

- [x] **BE-9** — Switch the three upkeep routes in [routes_collections.py](../../../archon_search/server/routes_collections.py) to the list's visibility rule and answer "nothing to do" without a record (C3) #backend-role
    - Interface Adapter (with Frameworks & Drivers) · 6.0h
    - needs K1 · completes C3, S13, S14, S17
    - Use `_visible_meta_or_404`. Without a record: pending is empty with `schema_version` 0, migrate applies nothing (a dry run returns that pending body), and reindex-metadata saves its own job with `create_metadata_reindex`, ends it `DONE` with zero counts through `_record_metadata_reindex_done` and answers it with `202`: no pointer, duplicate guard or store call.
    - Only reindex-metadata answers `503` before `404` without a search store (C3).
    - That job is saved `RUNNING`: if the `DONE` write fails, save it `FAILED` (as `_reindex_metadata_task` does), or it blocks `DELETE` and an at-once switch until a restart.
    - `SearchStore.reindex_metadata` in [store.py](../../../archon_search/store.py) returns zero counts without a chunk table and still releases its lock.
    - The `reindex_metadata` route docstring states the config 404 and its place before the 503, so it changes: regenerate both OpenAPI snapshots ([server](../../../tests/server/openapi_snapshot.json), [contract](../../../tests/contract/openapi_snapshot.json)) in the same commit.
    - Update or delete, never re-pin, the upkeep 404 cases in [test_routes_collections.py](../../../tests/test_routes_collections.py): configured without a record and unconfigured with a row are now accepted, and the no-search-store case is `503`.
    - Tests
        - #integration_test — `test_upkeep_visibleCollections` — configured without a record and unconfigured with data both work; no row is written (S13, S17)
        - #integration_test — `test_upkeep_foreignOrUnknownName_404` — admin included (S14)
        - #unit_test — `test_reindexMetadata_noRecord_job` — `DONE` with zero counts and no store call; a failed job creation is the sanitized `500`, a failed `DONE` write leaves the job `FAILED` (S17)
        - #integration_test — `test_reindex_missingChunkTable_returnsZeroCounts` — with a record but no chunk table the job ends `DONE`, and the lock is free (S17)

- [ ] **T-3** — Prove that no visible collection answers "not found" and no invisible one is revealed, in `tests/integration/test_patch_collection_e2e.py` #tester-role
    - — · 4.0h
    - needs BE-6, BE-7, BE-9, FE-1 · completes S13, S14, S17
    - Seed `schema_version` `-1` so `migrate` has something to do, as [test_migrate_dry_run_in_place_e2e.py](../../../tests/integration/test_migrate_dry_run_in_place_e2e.py) does. Use invalid names without `/`, so CLI URLs still route.
    - Tests
        - #e2e_test — `test_patchAndUpkeep_unconfiguredCollection` — patch and both CLI upkeep commands work on a collection from a single-file ingest (S13)
        - #e2e_test — `test_patchAndUpkeep_invisibleNames_notFound` — unknown, invalid and other-namespace names with any key, nothing written (S14)
        - #e2e_test — `test_upkeep_emptyConfiguredFolder_nothingToDo` — nothing applied, job `DONE` with zero counts, still no record (S17)

### Phase 6 · Close-out

- [ ] **T-4** — Project close-out & acceptance fact-check #tester-role
    - — · 7.0h
    - needs all prior tasks · completes (acceptance gate)
    - Tests
    - Duties
        - Update all documentation per [13_patch_collection-team-plan.md](./13_patch_collection-team-plan.md)'s "Documentation update" section, with the [BREAKING.md](../../../BREAKING.md) items the plan's Tester section lists (and their index row), the ADR 20 amendment and the roadmap S13 tick. Then do the manual documentation sweep of the plan's manual list (S22) and record it in the manual checklist.
        - Fix all build / compiler warnings, if any, and keep `uvx ruff@0.17.3 check .` clean.
        - Run the full test suite; fix every failing test, including any unrelated to this feature.
        - Validate every Acceptance criterion of the plan one-by-one with a fact check — no assumptions; confirm each is genuinely done.

**Critical path:** K1 → BE-1 → BE-2 → BE-3 → BE-4 → FE-1 → T-2 → T-4.
