---
feature: Expiring documents on REST, MCP and CLI
plan: 12_expiring_chunks-team-plan.md
status: draft
---

# 12-DOCS · Expiring documents on REST, MCP and CLI — Task Breakdown

**Story Points:** 8 — estimated 2026-12-31 with /estimate

**How to read this file**

- This is the **order view** for the team plan: every task is a single-role checkbox in execution order, opening with a dependency graph.
- **Phases are vertical slices**: each delivers a working end-to-end increment, not a horizontal layer. No separate "integrate" phase. Sliced with the `vertical-slicer` skill.
- Each task carries the **role tag at the end of its title line**, then sub-bullets: **layer · estimate** (decimal hours), **needs · completes**, and a **Tests** block. **needs** = predecessor tasks; **completes** = the scenario `S#` (from the plan) it makes true or contributes to, or the contract `C#` it realises.
- **Tests** are tagged by level. **Unit and integration tests belong to the implementing dev** (test-first); **e2e and manual tests are the tester's tasks**. The close-out task writes no tests.
- Every task is one commit and leaves the default test suite green: it updates or deletes the existing tests its own change breaks. The test files named in a task are the known ones, not a promise that no other breaks.
- The baseline is the roadmap S11 (document delete) code, per the plan.
- **Tag no release before T-2 is done:** the [BREAKING.md](../../../BREAKING.md) entry is written there.
- Read [learnings.md](../../../learnings.md) before starting a task and note the entries you act on; update it after each task, as [CLAUDE.md](../../../CLAUDE.md) requires.
- IDs (`BE-#`/`FE-#`/`T-#`/`K#`) are this file's traceability thread; `S#`/`C#` are defined in the plan.
- **Rule:** edit your own tasks freely.

---

## References

- **Plan:** [12_expiring_chunks-team-plan.md](./12_expiring_chunks-team-plan.md) — contracts, scenarios, architecture, allocation. **Always read the plan before you start planning the next task** — it holds the context this file only cites (`S#`/`C#`).
- **Brief:** [12_expiring_chunks-brief.md](./12_expiring_chunks-brief.md) — the source feature brief behind the plan.

---

## Task Breakdown

Single-role tasks in execution order, grouped into **vertical slices**.

### Dependency graph

```mermaid
flowchart LR
  K1([K1 · align])
  subgraph P1["Phase 1 · List expiring files over REST"]
    BE1["BE-1 store read"]
    BE2["BE-2 service"]
    BE3["BE-3 REST cutover"]
  end
  subgraph P2["Phase 2 · List expiring files over MCP"]
    BE4["BE-4 MCP tool"]
  end
  subgraph P3["Phase 3 · List expiring files from the terminal"]
    FE1["FE-1 document expiring"]
    BE5["BE-5 field parity"]
    T1["T-1 e2e + manual"]
  end
  T2([T-2 · close-out])

  K1 --> BE1
  BE1 --> BE2
  BE2 --> BE3
  BE3 --> BE4
  BE3 --> FE1
  BE4 --> BE5
  FE1 --> BE5
  BE4 --> T1
  FE1 --> T1
  BE5 --> T2
  T1 --> T2
```

### Phase 0 · Kickoff *(prerequisite; the one cross-cutting step)*

- [x] **K1** — Agree the contracts and scenarios #team
    - — · 0.5h
    - completes C1, C2, C3, C4, C5
    - Tests

### Phase 1 · List expiring files over REST *(walking skeleton: one complete, visible, ordered row per file)*

- [x] **BE-1** — Add `SearchStore.list_expiring_documents` in [store.py](../../../archon_search/store.py), `ExpiringDocumentInfo` in [_types.py](../../../archon_search/_types.py) and the window default and bounds in [constants.py](../../../archon_search/constants.py) (C2) #backend-role
    - Frameworks & Drivers (with Entities) · 5.0h
    - needs K1 · completes C2, S1, S10, S11, S12, S13, S16, S17, S20, S21, S22, S24, S25, S38, S40
    - Follow `list_documents`: `_open_chunk_table_for_read(include_restricted=True)`, everything inside `_translate_read_errors`, grouping off the event loop in a module function like `_visible_documents` with `is_acl_allowed`. Read order as C2 states it.
    - Add only: `query_expiring_chunks` stays until BE-3.
    - Tests
        - #integration_test — `test_listExpiringDocuments_rowPerFile` — overdue included, exactly `cutoff` included, exactly `now` not overdue, undated chunks counted in `chunk_count` only, both counts and earliest date (S1, S10, S11, S12, S13)
        - #integration_test — `test_listExpiringDocuments_visibility` — counts, date and smallest path from visible chunks only; a file with only hidden chunks in range is absent; agrees with `list_documents` (S17, S22, S40)
        - #integration_test — `test_listExpiringDocuments_emptyAndErrors` — no table, no `expires_at` column and no rows are empty; no `acl` column hides nothing; unopenable or unreadable table raises `StoreReadError`; foreign owner raises `CollectionOwnershipError` (S20, S21, S24)
        - #integration_test — `test_listExpiringDocuments_noCeiling` — more than 10,000 chunks, soonest stored last; a spy sees one `count_rows` and one row read, and no row read when the count is 0, as with only undated files (S12, S16, S38)

- [x] **BE-2** — Add `DocumentsService.list_expiring` in [documents_service.py](../../../archon_search/services/documents_service.py), sharing the visible read, `_page` and the marker codec with `list` (C2) #backend-role
    - Use Case · 5.0h
    - needs BE-1 · completes C2, S4, S5, S6, S7, S8, S9, S14, S15, S16, S19, S23, S24, S25, S26, S27, S28, S29, S30, S39, S41
    - Check order: window range, limit, marker, window against the marker; all before any store call. The `d1.` marker bytes and refusal text do not change, so [test_documents_service.py](../../../tests/services/test_documents_service.py) passes unchanged.
    - No change to [container.py](../../../archon_search/services/container.py): `build_documents_service` already wires what the method needs.
    - Tests
        - #unit_test — `test_listExpiring_rejectsBadInputBeforeStore` — range, limit, every refused marker (`d1.`, old `date::id`, empty, non-canonical, wrong array length, window that is boolean, non-integer or outside 1–8760) and window mismatch, in the fixed order (S8, S9, S29, S41)
        - #unit_test — `test_listExpiring_window` — given, else the marker's, else 24; marker round-trips and holds only `A-Z a-z 0-9 . _ -` (S6, S30, S41)
        - #integration_test — `test_listExpiring_orderAndPaging` — (date, doc_id) order with ties at limit 1, every file once, `total`; marker whose file is gone or past the end; entering, moved and newly visible files between pages (S4, S5, S7, S14, S15, S16, S27, S28)
        - #integration_test — `test_listExpiring_visibilityAndFailures` — never-ingested folder reads no chunks and is not visible to another namespace; ownership race is "not visible"; unreadable metadata or table is `METADATA_STORE_ERROR` (S19, S23, S24, S25)
        - #integration_test — `test_listExpiring_removesNothing` — overdue files stay listed after repeated listing, with cleanup off (S39)

- [x] **BE-3** — Cut REST `GET /collections/{name}/expiring` over to the service and remove the chunk-level read (C1, C3) #backend-role
    - Interface Adapter · 6.0h
    - needs BE-2 · completes C1, C3, S2, S6, S8, S9, S16, S17, S18, S21, S23, S29, S35, S39, S41
    - Characterize first what stays (FastAPI's list-shaped `422` for the bounds, empty answer before migration), and write failing route tests for the hidden-file leak and the 10,000-chunk cut.
    - [schemas.py](../../../archon_search/server/schemas.py): `ExpiringDocumentItem`, `ExpiringDocumentsResponse` and their render. [routes_collections.py](../../../archon_search/server/routes_collections.py): handler `list_expiring_documents` modelled on `list_collection_documents`, as the plan's "What changes" states it; the `within_hours` bounds come from [constants.py](../../../archon_search/constants.py), not literals.
    - Remove `SearchStore.query_expiring_chunks`, `ExpiringChunkItem`, `ExpiringChunksResponse` and the `_SECONDS_PER_HOUR` of `routes_collections.py` (the job loops keep their own); keep `_EXPIRING_SCAN_CEILING` for pruning and correct its comment.
    - Regenerate both OpenAPI snapshots ([server](../../../tests/server/openapi_snapshot.json), [contract](../../../tests/contract/openapi_snapshot.json)).
    - [registry.py](../../../tests/parity/registry.py) S12 row: rename to "S12 Expiring documents", name `DocumentsService.list_expiring`; the MCP and CLI waivers stay. [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py): scan the route with the plan's banned names and add a clean fixture body.
    - Update or delete, never re-pin:
        - [test_e2a_be1_store_schema.py](../../../tests/test_e2a_be1_store_schema.py): move the real-store, window, null and pre-migration cases to the new method; delete the excludes-already-expired (overdue is now listed), cursor and `ValueError` cases.
        - [test_e2a_be4_rest_routes.py](../../../tests/test_e2a_be4_rest_routes.py): its module-level `ExpiringChunk*` import breaks every test in it; delete the schema and `chunk_id` tiebreak tests, rewrite cursor pagination on `doc_id`, drop the store mock, flip the already-expired case.
        - [test_e2a_t1_ingest_ttl_e2e.py](../../../tests/integration/test_e2a_t1_ingest_ttl_e2e.py) and [test_e2a_be5_mcp_ingest_ttl.py](../../../tests/test_e2a_be5_mcp_ingest_ttl.py): `earliest_expires_at`.
    - Tests
        - #integration_test — `test_restExpiring_filesAndWindow` — one row per file, overdue first, optional `within_hours`; hidden file absent; more than 10,000 chunks complete (S2, S16, S17, S39)
        - #integration_test — `test_restExpiring_pageSize` — more than 50 files: 50 by default, 1 and 200 accepted, 0 and 201 refused (S9)
        - #integration_test — `test_restExpiring_refusals` — `401`; `404` for unknown, foreign, invalid and over-long names; list-shaped `422` for bounds; `{"detail"}` `422` for marker and window mismatch; `503`; empty before and after `collection migrate` (S8, S18, S21, S23, S29, S35, S41)

### Phase 2 · List expiring files over MCP *(an agent asks the same question)*

- [ ] **BE-4** — Add MCP tool `list_expiring_documents` in [mcp.py](../../../archon_search/server/mcp.py) (C4) #backend-role
    - Interface Adapter · 5.0h
    - needs BE-3 · completes C4, S2, S8, S9, S18, S23, S29, S35, S36, S37, S41
    - Modelled on `list_documents`: `_get_request_identity`, `_shared_documents_service`, BE-3's render; registered with or without a key store. The description does what C4 lists: names the fields, says overdue files are listed whatever the window, says a follow-up keeps the cursor's window (omit `within_hours`), says paths are data. Update the tool count in the `create_app` docstring.
    - Same commit, or the suite fails:
        - [registry.py](../../../tests/parity/registry.py): claim the tool in the S12 row and drop its waiver.
        - Base count 22 → 23, total 26 → 27 in [test_mcp_tool_count_docs.py](../../../tests/test_mcp_tool_count_docs.py), [test_readme_contract.py](../../../tests/test_readme_contract.py), [test_mcp_export.py](../../../tests/test_mcp_export.py), [test_mcp_explain.py](../../../tests/server/test_mcp_explain.py), [test_mcp_update_collection.py](../../../tests/server/test_mcp_update_collection.py), [test_collection_info_e2e.py](../../../tests/integration/test_collection_info_e2e.py), [test_mcp_slice1_be3.py](../../../tests/integration/test_mcp_slice1_be3.py) and [test_lcd_be32_mcp_description_tools.py](../../../tests/integration/test_lcd_be32_mcp_description_tools.py); also the smoke tests [test_job_resume_cancel.py](../../../tests/smoke/test_job_resume_cancel.py) and the test name [test_rest.py](../../../tests/smoke/test_rest.py) asserts.
        - Those doc tests read [README.md](../../../README.md), [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md) and [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md): update their tool counts and tool name here.
    - New case in [test_mcp_fail_closed.py](../../../tests/server/test_mcp_fail_closed.py), [test_no_internal_error_leak_mcp.py](../../../tests/server/test_no_internal_error_leak_mcp.py) and [test_mcp_error_responses.py](../../../tests/server/test_mcp_error_responses.py).
    - [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py): a tool scan site and a clean tool body in `_make_tree`, or every synthetic-tree test raises `LookupError`.
    - Tests
        - #unit_test — `test_mcpExpiring_schemaAndRegistration` — arguments, the four description statements, registered with and without a key store, call without `collection` refused (S36)
        - #unit_test — `test_mcpExpiring_codedErrors` — every C4 code, `limit` 0 and 201 included, no internal detail (S8, S9, S18, S23, S29, S37, S41)
        - #integration_test — `test_mcpExpiring_matchesRestAndRefusesNoIdentity` — same body as REST; no identity reads nothing (S2, S35)

### Phase 3 · List expiring files from the terminal *(an operator asks; all three interfaces proven equal)*

- [ ] **FE-1** — Add `archon-search document expiring <collection>` in [cli/document.py](../../../archon_search/cli/document.py) per C5 #frontend-role
    - Presentation · 5.0h
    - needs BE-3 · completes C5, S1, S2, S4, S6, S8, S9, S14, S18, S23, S29, S30, S31, S32, S33, S34, S41
    - Modelled on `list_cmd`, as the plan's Frontend section states it; window bounds from [constants.py](../../../archon_search/constants.py). Add the command to the module docstring and its error path to the `_clean` docstring in [cli/_helpers.py](../../../archon_search/cli/_helpers.py).
    - Same commit, or the suite fails: claim `document expiring` in the S12 row of [registry.py](../../../tests/parity/registry.py), and expect `["delete", "expiring", "list"]` in [test_main.py](../../../tests/cli/test_main.py).
    - Tests
        - #unit_test — `test_documentExpiring_requestAndText` — only `limit` by default, `within_hours` and `cursor` only when given; columns, count line, next-page line, empty message (S14, S30, S32, S41)
        - #unit_test — `test_documentExpiring_refusalsAndCleaning` — out-of-range is exit 2 with no request; name encoding and refusals; control characters stay on one row, also in `--json` (S8, S9, S31, S34)
        - #unit_test — `test_documentExpiring_errors` — rejected key, `404`, `503`, both `422` shapes, older server `200`, wrong body shapes, connect failure: one stderr line, exit 1, both modes (S18, S23, S29, S33)
        - #integration_test — `test_documentExpiring_againstTheApp` — paste the next-page marker back under a window other than 24; `--json` equals the REST body; names with `?`, `#` or only dots answer "not found" and reach no other collection or route (S2, S30, S34, S41)

- [ ] **BE-5** — Add request and response field parity and the row test for the expiring list in [field_registry.py](../../../tests/parity/field_registry.py), [field_parity.py](../../../tests/parity/field_parity.py), [test_field_parity.py](../../../tests/parity/test_field_parity.py) (field test) and [test_parity.py](../../../tests/parity/test_parity.py) (row test) #backend-role
    - Interface Adapter · 1.5h
    - needs BE-4, FE-1 · completes C3, C4, C5
    - It needs the CLI command: request parity reads its Click parameters. `--json`, `--api-url` and `--api-key` are transport exemptions, as for the list.
    - Tests
        - #unit_test — `test_documentExpiringFields_matchAcrossInterfaces` — REST, MCP and CLI request fields; REST and MCP response fields
        - #unit_test — `test_expiringRow_namesDocumentsService` — all three surfaces claimed without waiver

- [ ] **T-1** — Prove the list on all three interfaces, in `tests/integration/test_list_expiring_documents_e2e.py` and `tests/integration/test_list_expiring_documents_manual_checklist.md` #tester-role
    - — · 9.0h
    - needs BE-4, FE-1 · completes S1, S2, S3, S4, S6, S10, S11, S12, S14, S15, S17, S18, S19, S26, S32, S38
    - Seeding helpers are in [test_list_documents_e2e.py](../../../tests/integration/test_list_documents_e2e.py); set `expires_at` on its chunks, minutes away from now and from any window edge. Its page walkers are hard-wired to the document list: write expiring ones.
    - S26: the cleanup pass also deletes seeded chunks whose paths do not exist (`orphan_cleanup` is on by default); turn it off in the app's TOML.
    - S38: 5,001 documents, every one dated inside the window, as [test_e0c_t2_list_documents_e2e.py](../../../tests/integration/test_e0c_t2_list_documents_e2e.py) seeds and marks its timing test.
    - S3 ingests over REST or MCP: the CLI has no TTL option.
    - Tests
        - #e2e_test — `test_list_expiring_on_all_three` — rows, order, overdue mark, window default, equal bodies, text and `--json`, full page walk (S1, S2, S4, S6, S10, S11, S12, S14, S15, S32)
        - #e2e_test — `test_list_expiring_real_ingest_ttl` — request TTL and collection default appear, none does not (S3)
        - #e2e_test — `test_list_expiring_visibility_and_not_found` — hidden and partly hidden files, unknown, foreign and invalid names, never-ingested folder (S17, S18, S19)
        - #e2e_test — `test_list_expiring_after_cleanup` — a cleanup pass between two pages: no error, no repeat, new `total` (S26)
        - #e2e_test — `test_list_expiring_5001_documents` — a page answers in under 5 seconds (S38)
        - #manual_test — Installed server smoke — all three with real TTL ingest, default key and a second-namespace key; companions `test_list_expiring_on_all_three`, `test_list_expiring_real_ingest_ttl`, `test_list_expiring_visibility_and_not_found`
        - #manual_test — Real agent over MCP — reads the description, follows the marker, reads an error (non-automatable: judges how a real agent reads the text)
        - #manual_test — 120-column terminal — long paths wrap uncut, earlier columns stay aligned (non-automatable: visual judgement of a real terminal)

### Phase 4 · Close-out

- [ ] **T-2** — Project close-out & acceptance fact-check #tester-role
    - — · 7.0h
    - needs all prior tasks · completes (acceptance gate)
    - Tests
    - Duties
        - Update all documentation per [12_expiring_chunks-team-plan.md](./12_expiring_chunks-team-plan.md)'s "Documentation update" section, with the [BREAKING.md](../../../BREAKING.md) items the plan's Tester section lists (and their index row), the ADR 20 amendment and the roadmap S12 tick. Then sweep the docs by reading them for statements that the list is chunk-based, REST-only, needs a window or leaves out overdue content.
        - Fix all build / compiler warnings, if any, and keep `uvx ruff@0.17.3 check .` clean.
        - Run the full test suite; fix every failing test, including any unrelated to this feature.
        - Validate every Acceptance criterion of the plan one-by-one with a fact check — no assumptions; confirm each is genuinely done.

**Critical path:** K1 → BE-1 → BE-2 → BE-3 → FE-1 → T-1 → T-2.
