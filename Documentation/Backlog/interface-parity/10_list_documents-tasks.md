---
feature: List documents on one shared service (REST, MCP, CLI)
plan: 10_list_documents-team-plan.md
status: draft
---

# 10-DOCS · List documents on one shared service (REST, MCP, CLI) — Task Breakdown

**Story Points:** 8 — estimated 2026-12-30 with /estimate

**How to read this file**

- This is the **order view** for the team plan: every task is a single-role checkbox in execution order, opening with a dependency graph.
- **Phases are vertical slices**: each delivers a working end-to-end increment, not a horizontal layer. No separate "integrate" phase. Sliced with the `vertical-slicer` skill.
- Each task carries the **role tag at the end of its title line**, then sub-bullets: **layer · estimate** (decimal hours), **needs · completes**, and a **Tests** block. **needs** = predecessor tasks; **completes** = the scenario `S#` (from the plan) it makes true or contributes to, or the contract `C#` it realises.
- **Tests** are tagged by level. **Unit and integration tests belong to the implementing dev** (test-first); **e2e and manual tests are the tester's tasks**. The close-out task writes no tests.
- Every task is one commit and leaves the default test suite green: it updates or deletes the existing tests its own change breaks. The test files named in a task are the known ones, not a promise that no other breaks.
- **Tag no release before T-2 is done:** the [BREAKING.md](../../../BREAKING.md) entry is written there.
- Read [learnings.md](../../../learnings.md) before starting a task and note the entries you act on; update it after each task, as [CLAUDE.md](../../../CLAUDE.md) requires.
- IDs (`BE-#`/`FE-#`/`T-#`/`K#`) are this file's traceability thread; `S#`/`C#` are defined in the plan.
- **Rule:** edit your own tasks freely.

---

## References

- **Plan:** [10_list_documents-team-plan.md](./10_list_documents-team-plan.md) — contracts, scenarios, architecture, allocation. **Always read the plan before you start planning the next task** — it holds the context this file only cites (`S#`/`C#`).
- **Brief:** [10_list_documents-brief.md](./10_list_documents-brief.md) — the source feature brief behind the plan.

---

## Task Breakdown

Single-role tasks in execution order, grouped into **vertical slices**.

### Dependency graph

```mermaid
flowchart LR
  K1([K1 · align])
  subgraph P1["Phase 1 · List every document over REST and MCP"]
    BE1["BE-1 list limits"]
    BE2["BE-2 service cutover"]
  end
  subgraph P2["Phase 2 · List documents from the terminal"]
    FE1["FE-1 document list"]
    BE3["BE-3 guards"]
    T1["T-1 e2e + manual"]
  end
  T2([T-2 · close-out])

  K1 --> BE1
  BE1 --> BE2
  BE2 --> FE1
  BE2 --> BE3
  FE1 --> BE3
  FE1 --> T1
  BE3 --> T2
  T1 --> T2
```

### Phase 0 · Kickoff *(prerequisite; the one cross-cutting step)*

- [x] **K1** — Agree the contracts and scenarios #team
    - — · 0.5h
    - completes C1, C2, C3, C4, C5
    - Tests

### Phase 1 · List every document over REST and MCP *(walking skeleton: service, one store scan, both server adapters)*

- [x] **BE-1** — Move the page-size constants and range check to a new `archon_search/services/list_limits.py` (`LIST_DEFAULT_LIMIT`, `LIST_MIN_LIMIT`, `LIST_MAX_LIMIT`, `LIMIT_OUT_OF_RANGE_DETAIL`, `check_list_limit`), with no aliases; [jobs_command.py](../../../archon_search/services/jobs_command.py), [mcp.py](../../../archon_search/server/mcp.py) and the four jobs test files the plan names follow #backend-role
    - Use Case · 1.5h
    - needs K1 · completes S5, S6
    - Tests
        - #unit_test — `test_checkListLimit_acceptsBoundsOnly` — 1 and 200 pass; 0 and 201 raise the fixed validation text

- [x] **BE-2** — Switch the document list to a new `DocumentsService` for REST and MCP in one commit. It spans layers on purpose: the new store signature breaks the pipeline method and both adapters together #backend-role
    - Use Case (with Frameworks & Drivers, Interface Adapters) · 12.0h
    - needs BE-1 · completes C1, C2, C3, C4, S1, S3, S4, S5, S6, S7, S9, S10, S13, S14, S15, S16, S17, S19, S20, S25, S26, S27, S28, S29, S30, S31, S32, S33, S34, S35
    - Start with characterization tests of what stays (ACL filtering, deleted-marker resume, REST limit errors) and a failing many-chunk walk that shows the truncation.
    - Store ([store.py](../../../archon_search/store.py)): `list_documents(collection, namespace)` as C2 and the plan say, following `list_chunk_ids`; remove `count_visible_documents` and the two window constants; fix the `count_documents`, `get_chunk_visibility` and `ChunkVisibility` ([acl.py](../../../archon_search/acl.py)) docstrings.
    - Service: `archon_search/services/documents_service.py` as C2 says, with `DocumentInfo` imported at runtime (field parity reads its type hints); `build_documents_service` and `build_documents_service_from_state` in [container.py](../../../archon_search/services/container.py); remove `SearchPipeline.list_documents` from [pipeline.py](../../../archon_search/pipeline.py).
    - REST: one shared render and the hand-written `422` entry in [schemas.py](../../../archon_search/server/schemas.py); [routes_collections.py](../../../archon_search/server/routes_collections.py) calls the service, declares `503` and gains a live `VALIDATION` row beside the existing `503` one; regenerate both OpenAPI snapshots ([server](../../../tests/server/openapi_snapshot.json), [contract](../../../tests/contract/openapi_snapshot.json)).
    - MCP: `list_documents` per C4 in [mcp.py](../../../archon_search/server/mcp.py), with a lazy service like the collections one; remove `DocumentInfoSchema` from [mcp_schemas.py](../../../archon_search/server/mcp_schemas.py).
    - Update the broken tests in the plan's Backend list. Two would stay green while proving nothing: in [test_mcp_smoke_t1.py](../../../tests/integration/test_mcp_smoke_t1.py) the delete test must read `items`, and [test_mcp_namespace_propagation_be5.py](../../../tests/integration/test_mcp_namespace_propagation_be5.py) must assert `not_found`.
    - Tests
        - #unit_test — `test_documentsService_rulesRunInOrder` — limit, then marker, both before any store call
        - #unit_test — `test_documentsService_marker_roundTripAndRefusals` — character set, every refusal of C2, deleted and past-end positions
        - #unit_test — `test_documentsService_ordersByPathThenDocId` — page cut, `next_cursor`, `total`, equal paths
        - #unit_test — `test_documentsService_visibility` — never-synced folder empty with `list_documents` not called, invalid configured name empty, other namespace and ownership refusal not visible
        - #unit_test — `test_documentsService_readFailuresAreMetadataStoreError` — metadata failure and `StoreReadError`
        - #unit_test — `test_mcpListDocuments_requiresCollectionAndIdentity` — object answer, coded errors, data warning in the description
        - #integration_test — `test_storeListDocuments_manyChunks_returnsAll` — one uncapped scan; smallest path, latest time, hidden chunks, expired chunks, pre-`acl`/`scopes` tables
        - #integration_test — `test_storeListDocuments_readFailures` — absent table empty; open, describe and query failures raise; foreign namespace refused
        - #integration_test — `test_restDocuments_walkAllPages` — path order, every document once, one scan per page (spy), 404/422/503 answers
        - #integration_test — `test_restDocuments_namesAndChanges` — invalid unconfigured name `404` with no store read (S9), invalid configured name empty page (S10), documents added and removed between pages (S16)
        - #integration_test — `test_mcpListDocuments_missingCollectionRefused` — refused over MCP JSON-RPC, where the argument validation runs, and no default collection is listed (S7)

### Phase 2 · List documents from the terminal *(an operator checks a collection; all three interfaces proven equal)*

- [x] **FE-1** — Add `archon-search document list <name>` in `archon_search/cli/document.py` per C5, modelled on `list_cmd` of [jobs_cmd.py](../../../archon_search/cli/jobs_cmd.py); register it in [main.py](../../../archon_search/cli/main.py); move `_collection_segment` from [collection.py](../../../archon_search/cli/collection.py) to [_helpers.py](../../../archon_search/cli/_helpers.py) and update the `_clean` docstring #frontend-role
    - Presentation · 6.0h
    - needs BE-2 · completes C5, S11, S18, S21, S22, S23, S24
    - It waits for BE-2 on purpose: the truncated list is not published on a new interface (brief), and the marker test needs it.
    - A non-UTF-8 byte in `--cursor` is sent as `?`, as for the name, so the server answers `422` and nothing raises.
    - In the same commit, claim `document list` in the "S10 List documents" row of [registry.py](../../../tests/parity/registry.py) and drop its pending waiver; an unclaimed command fails [test_parity.py](../../../tests/parity/test_parity.py).
    - Tests
        - #unit_test — `test_documentList_textOutput` — params, columns, `scopes=`, uncut path, count and next-page lines, both empty cases, control characters removed
        - #unit_test — `test_documentList_refusalsAndErrors` — limit exit 2 with no request, empty and `/` names, encoded names, non-UTF-8 cursor, each status and wrong body shape
        - #unit_test — `test_documentList_json` — the REST body is the only stdout; failures keep the text-mode exit codes and leave stdout empty
        - #unit_test — `test_main_registersDocumentGroup` — asserts on `main.commands`, not on help text, in [test_main.py](../../../tests/cli/test_main.py)
        - #integration_test — `test_documentList_markerPastesBack` — the `Next page:` value of awkward paths returns the next page through `cli_against_app`

- [ ] **BE-3** — Guard the three interfaces against drift: request and response rows in [field_registry.py](../../../tests/parity/field_registry.py) and [field_parity.py](../../../tests/parity/field_parity.py), `DocumentsService.list` in the S10 registry row with its pin in [test_parity.py](../../../tests/parity/test_parity.py), and both list bodies in [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py) #backend-role
    - Interface Adapter · 4.0h
    - needs BE-2, FE-1 · completes S2
    - The thinness self-tests build synthetic trees: add the two document bodies to them in the same commit, or every existing case raises `LookupError`.
    - Tests
        - #unit_test — `test_documentsListFields_matchAcrossInterfaces` — REST, MCP and CLI request fields; REST and MCP response fields
        - #unit_test — `test_documentAdapters_areThin` — no store read, metadata read, visibility, name validation or default namespace or collection in either adapter

- [ ] **T-1** — Prove the list on all three interfaces, in `tests/integration/test_list_documents_e2e.py` and `tests/integration/test_list_documents_manual_checklist.md`; many chunks per document need their own seeding helper #tester-role
    - — · 6.0h
    - needs FE-1 · completes S1, S2, S3, S4, S8, S11, S12, S14, S22
    - For S11, a folder that exists at startup is ingested by the startup sync: use a path that does not exist, or set it after startup.
    - Tests
        - #e2e_test — `test_documents_walkIsCompleteAndEqual` — many-chunk documents, path order, same items, marker and total on all three (S1, S2, S4, S22)
        - #e2e_test — `test_documents_realIngestFields` — the five fields after a real ingest with scopes (S3)
        - #e2e_test — `test_documents_visibility` — not found, never-synced folder by namespace, hidden documents (S8, S11, S12, S14)
        - #manual_test — Installed server smoke — list one real collection over REST, MCP and CLI; companion `test_documents_walkIsCompleteAndEqual`
        - #manual_test — Real agent over MCP — it reads the object shape and follows `next_cursor`; companion `test_documents_walkIsCompleteAndEqual`
        - #manual_test — Long paths on a real terminal — at 120 columns paths wrap uncut and the columns before them stay aligned (non-automatable: human judgement, no terminal width in the test runner)

### Phase 3 · Close-out

- [ ] **T-2** — Project close-out & acceptance fact-check #tester-role
    - — · 8.0h
    - needs BE-3, T-1 · completes (acceptance gate)
    - Tests
    - Duties
        - Update all documentation per [10_list_documents-team-plan.md](./10_list_documents-team-plan.md)'s "Documentation update" section, with the [BREAKING.md](../../../BREAKING.md) items the plan's Tester section lists, and tick roadmap S10.
        - Fix all build / compiler warnings, if any.
        - Run the full test suite; fix every failing test, including any unrelated to this feature.
        - Validate every Acceptance criterion of the plan one-by-one with a fact check — no assumptions; confirm each is genuinely done.

**Critical path:** K1 → BE-1 → BE-2 → FE-1 → T-1 → T-2.
