---
feature: Delete a document on one shared service (REST, MCP, CLI)
plan: 11_delete_document-team-plan.md
status: draft
---

# 11-DOCS · Delete a document on one shared service (REST, MCP, CLI) — Task Breakdown

**Story Points:** 8 — estimated 2026-12-31 with /estimate

**How to read this file**

- This is the **order view** for the team plan: every task is a single-role checkbox in execution order, opening with a dependency graph.
- **Phases are vertical slices**: each delivers a working end-to-end increment, not a horizontal layer. No separate "integrate" phase. Sliced with the `vertical-slicer` skill.
- Each task carries the **role tag at the end of its title line**, then sub-bullets: **layer · estimate** (decimal hours), **needs · completes**, and a **Tests** block. **needs** = predecessor tasks; **completes** = the scenario `S#` (from the plan) it makes true or contributes to, or the contract `C#` it realises.
- **Tests** are tagged by level. **Unit and integration tests belong to the implementing dev** (test-first); **e2e and manual tests are the tester's tasks**. The close-out task writes no tests.
- Every task is one commit and leaves the default test suite green: it updates or deletes the existing tests its own change breaks. The test files named in a task are the known ones, not a promise that no other breaks.
- **Tag no release before T-3 is done:** the [BREAKING.md](../../../BREAKING.md) entry is written there.
- Read [learnings.md](../../../learnings.md) before starting a task and note the entries you act on; update it after each task, as [CLAUDE.md](../../../CLAUDE.md) requires.
- A test of "another namespace's collection is not found" uses a **non-admin** key. The `make_real_app` key and the direct MCP tool caller of [conftest.py](../../../tests/conftest.py) are admin, and BE-8 lets an admin reach that collection.
- IDs (`BE-#`/`FE-#`/`T-#`/`K#`) are this file's traceability thread; `S#`/`C#` are defined in the plan.
- **Rule:** edit your own tasks freely.

---

## References

- **Plan:** [11_delete_document-team-plan.md](./11_delete_document-team-plan.md) — contracts, scenarios, architecture, allocation. **Always read the plan before you start planning the next task** — it holds the context this file only cites (`S#`/`C#`).
- **Brief:** [11_delete_document-brief.md](./11_delete_document-brief.md) — the source feature brief behind the plan.

---

## Task Breakdown

Single-role tasks in execution order, grouped into **vertical slices**.

### Dependency graph

```mermaid
flowchart LR
  K1([K1 · align])
  subgraph P1["Phase 1 · Delete a document over REST and MCP"]
    BE1["BE-1 store"]
    BE2["BE-2 busy kind"]
    BE3["BE-3 service"]
    BE4["BE-4 MCP cutover"]
    BE5["BE-5 REST route"]
    BE6["BE-6 failure proofs"]
  end
  subgraph P2["Phase 2 · Delete from the terminal"]
    FE1["FE-1 document delete"]
    BE7["BE-7 field parity"]
    T1["T-1 e2e + manual"]
  end
  subgraph P3["Phase 3 · Admin deletes any namespace's document"]
    BE8["BE-8 admin reach"]
    T2["T-2 e2e + manual"]
  end
  T3([T-3 · close-out])

  K1 --> BE1 & BE2
  BE1 --> BE3
  BE2 --> BE3
  BE3 --> BE4
  BE4 --> BE5
  BE5 --> BE6
  BE5 --> FE1
  BE4 --> BE7
  FE1 --> BE7
  BE4 --> T1
  FE1 --> T1
  BE5 --> BE8
  BE8 --> T2
  T1 --> T2
  BE6 --> T3
  BE7 --> T3
  T2 --> T3
```

### Phase 0 · Kickoff *(prerequisite; the one cross-cutting step)*

- [x] **K1** — Agree the contracts and scenarios #team
    - — · 0.5h
    - completes C1, C2, C3, C4, C5
    - Tests

### Phase 1 · Delete a document over REST and MCP *(walking skeleton: own collection, the list's visibility, "not found" and "busy" answers)*

- [x] **BE-1** — Teach [store.py](../../../archon_search/store.py) the document-ID check and the hidden-document refusal (C2) #backend-role
    - Frameworks & Drivers · 4.0h
    - needs K1 · completes C2, S7, S8, S18, S30
    - Start with characterization tests of what stays: ownership refusal for a normal key, counts and graph upkeep, other removal paths.
    - Module function `is_valid_doc_id` (full match of `_DOC_ID_RE`); the three `_DOC_ID_RE.match` sites use it, so a trailing newline is now refused.
    - `delete_document` takes `visible_to` and raises a `DocumentHidden` error under the lock, before anything is removed; a table without an `acl` column hides nothing.
    - The ownership read and the ACL read run inside `_translate_read_errors`: today the delete raises no `StoreReadError`. Wrap only those two reads: validate the namespace first (as `list_chunk_ids` does), keep the missing-table `ValueError` → 0 path outside, and raise `DocumentHidden` outside too, or it turns into `StoreReadError`.
    - S30 is proven by the existing ingest-replace, sync, watcher and maintenance tests and [test_fts_delete_no_phantom.py](../../../tests/integration/test_fts_delete_no_phantom.py) passing unchanged.
    - Tests
        - #unit_test — `test_isValidDocId_fullMatchOnly` — short, uppercase, non-hex and trailing newline refused
        - #integration_test — `test_storeDelete_hiddenRefused_partlyHiddenRemovedWhole` — the refusal is `DocumentHidden`, not a read error, and leaves every chunk; a partly hidden document goes whole; no `acl` column hides nothing
        - #integration_test — `test_storeDelete_readFailureRaisesStoreReadError` — failing ownership or ACL read removes nothing; ownership refusal passes through unchanged

- [x] **BE-2** — Add the `STORE_BUSY` error kind and the `Document not found` text in [service_error.py](../../../archon_search/services/service_error.py), and move `STORE_BUSY_CODE` there from [_ingest_lock.py](../../../archon_search/server/_ingest_lock.py) #backend-role
    - Use Case (with Interface Adapters) · 2.0h
    - needs K1 · completes S17
    - `_CODES` and `_FIXED_DETAILS` get the kind, `_TELEMETRY` does not; the new detail constant is not named like `_ingest_lock.STORE_BUSY_DETAIL`. `retry_after_seconds` stays `None` (a test pins it to one other kind); REST's header comes from `store_busy_503`.
    - [routes_collections.py](../../../archon_search/server/routes_collections.py) `_error_response` answers it with `store_busy_503(error.detail)`; the six other `assert_never` tables (explain, jobs, keys, route, search, search with context) list it as unreachable, all in this commit.
    - The four test files that import `STORE_BUSY_CODE` from `_ingest_lock.py` import it from `service_error.py`, as the plan says.
    - Tests
        - #unit_test — `test_serviceErrorKinds_includeStoreBusy` — kind set and count in [test_service_error.py](../../../tests/services/test_service_error.py), one row in each adapter `_ERROR_TABLE`
        - #unit_test — `test_collectionsErrorResponse_storeBusy` — `503`, `store_busy`, the new detail, `Retry-After`

- [x] **BE-3** — Add `DocumentsService.delete` for a caller's own collection, with its pipeline, container and factory wiring #backend-role
    - Use Case (with Interface Adapters for the factory) · 6.0h
    - needs BE-1, BE-2 · completes C1, S5, S6, S7, S8, S9, S12, S31
    - [documents_service.py](../../../archon_search/services/documents_service.py): C1's rules 1–4. Rule 1 here is the caller's row or a configured folder (`lookup_visible`); the admin owner lookup is BE-8. `visible_to` is the caller's namespace for a non-admin, absent for an admin. `DocumentHidden` is 0, `CollectionOwnershipError` is "not visible", read failures are `METADATA_STORE_ERROR`, `StoreBusyError` is `STORE_BUSY`.
    - [pipeline.py](../../../archon_search/pipeline.py) `delete_document` passes `visible_to`; the metadata-row precheck stays until BE-4, because the old MCP tool still calls the pipeline.
    - `DocumentsService(search_store, config, *, pipeline)`: both builders in [container.py](../../../archon_search/services/container.py) and `_shared_documents_service` in [mcp.py](../../../archon_search/server/mcp.py) change in this commit.
    - Update [test_documents_service.py](../../../tests/services/test_documents_service.py) (new argument) and the exact store-call assertion in [test_pipeline_search.py](../../../tests/pipeline/test_pipeline_search.py).
    - Tests
        - #unit_test — `test_documentsDelete_rulesRunInOrder` — unknown collection wins over a bad ID; a bad ID and a never-synced folder make no delete call
        - #unit_test — `test_documentsDelete_errorMapping` — busy, read failure, ownership refusal, hidden refusal
        - #integration_test — `test_documentsDelete_hiddenRefusalSkipsGraphAndFinalize` — a normal key strips no graph entries and requests no description
        - #integration_test — `test_documentsDelete_neverSyncedFolder` — 0 for the default namespace, with or without a leftover table; not visible to another namespace's normal key; a leftover table not in the config is not visible
        - #integration_test — `test_documentsDelete_adminRemovesOwnHiddenDocument` — a document hidden from the admin's namespace goes (S9)

- [x] **BE-4** — Move MCP `delete_document` in [mcp.py](../../../archon_search/server/mcp.py) to the service (C4) and drop the pipeline's metadata-row precheck in the same commit #backend-role
    - Interface Adapter · 6.0h
    - needs BE-3 · completes C4, S4, S15, S16, S17, S18, S19, S28, S29
    - Required `collection` and `doc_id`, full identity, no `default_collection`, the plan's annotations, a description that says the file stays and can return.
    - New `DocumentDeleteResponse` in [schemas.py](../../../archon_search/server/schemas.py); remove `DeleteDocumentSchema` from [mcp_schemas.py](../../../archon_search/server/mcp_schemas.py).
    - Removing the precheck earlier would make the old tool answer `{"deleted": 0}` for a missing collection, so it goes here.
    - [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py): scan the tool with the plan's banned names, allow `pipeline` to `_shared_documents_service`, add a clean `delete_document` fixture to `_make_tree`. Delete the stale `delete_document` entry in [test_no_wire_str_exc.py](../../../tests/test_no_wire_str_exc.py).
    - Update: [test_mcp.py](../../../tests/test_mcp.py), [test_mcp_schemas.py](../../../tests/test_mcp_schemas.py), [test_mcp_namespace_propagation_be5.py](../../../tests/server/test_mcp_namespace_propagation_be5.py), [test_mcp_error_responses.py](../../../tests/server/test_mcp_error_responses.py), [test_no_internal_error_leak_mcp.py](../../../tests/server/test_no_internal_error_leak_mcp.py) (needs a 64-hex ID and a stored row to reach the path under test), [test_pipeline_search.py](../../../tests/pipeline/test_pipeline_search.py), [test_description_request_every_path.py](../../../tests/pipeline/test_description_request_every_path.py), [test_e2d_be4_pipeline_delete_mentions.py](../../../tests/test_e2d_be4_pipeline_delete_mentions.py).
    - [test_secfix_cross_namespace_write.py](../../../tests/integration/test_secfix_cross_namespace_write.py): `foreign == missing` can no longer hold, since each text names its collection; assert `not_found` and each own `Collection '<name>' not found`.
    - The plan's list also names [test_mcp_fail_closed.py](../../../tests/server/test_mcp_fail_closed.py), [test_mcp_cancel_on_disconnect.py](../../../tests/server/test_mcp_cancel_on_disconnect.py), [test_mcp_slice1_be3.py](../../../tests/integration/test_mcp_slice1_be3.py) and [test_mcp_slice2_be7.py](../../../tests/integration/test_mcp_slice2_be7.py): their calls stay valid under the new signature, so run them and change only what fails.
    - Tests
        - #unit_test — `test_mcpDeleteDocument_schemaAndAnswers` — two required arguments, no `namespace`, annotations, every C4 code, no internal detail
        - #integration_test — `test_mcpDeleteDocument_argumentAndIdentityRefusals` — missing `collection`, extra `namespace`, no identity: nothing is read or deleted; over HTTP (`mcp_tool_call`), since the stub FastMCP does no argument validation
        - #integration_test — `test_mcpDeleteDocument_busyAndMetadataFailure` — held lock gives the new `store_busy` text; unreadable metadata gives `metadata_store_error`; nothing removed (S17, S18)
        - #integration_test — `test_mcpDeleteDocument_collectionChangedMeanwhile` — re-created by another namespace is "collection not found", only removed is `Document not found`

- [x] **BE-5** — Add `DELETE /collections/{name}/documents/{doc_id}` in [routes_collections.py](../../../archon_search/server/routes_collections.py) (C3) #backend-role
    - Interface Adapter · 4.0h
    - needs BE-4 · completes C3, S1, S3, S4, S5, S16, S17, S18
    - `caller_identity`, `_collection_not_found`, `404` `Document not found`, `_error_response`; declares `401`, `404`, `503`; no admin dependency.
    - Regenerate both OpenAPI snapshots ([server](../../../tests/server/openapi_snapshot.json), [contract](../../../tests/contract/openapi_snapshot.json)).
    - In the "S11 Delete document" row of [registry.py](../../../tests/parity/registry.py): claim the route, name `DocumentsService.delete`, delete `_REASON_1`; pin the row in [test_parity.py](../../../tests/parity/test_parity.py). The CLI waiver stays until FE-1.
    - Thinness: the route body gets the same banned names, plus a clean route fixture in `_make_tree`.
    - Tests
        - #integration_test — `test_restDeleteDocument_removesAllChunks` — gone from list and search, others intact, counts drop, last document leaves an empty collection
        - #integration_test — `test_restDeleteDocument_refusals` — both `404` texts, `401`, nothing removed; short, uppercase, non-hex and trailing-newline IDs answer `Document not found` with no store delete call (S6)
        - #integration_test — `test_restDeleteDocument_busyAndMetadataFailure` — held lock gives `503` `store_busy` with `Retry-After`; unreadable metadata gives `503`; nothing removed

- [x] **BE-6** — Prove delete under concurrent writers and partial failures; fix what these expose #backend-role
    - Interface Adapter · 3.0h
    - needs BE-5 · completes S20, S21, S22, S23, S25
    - Tests
        - #integration_test — `test_deleteDocument_doesNotWaitForJobs` — a queued or running job with a free lock neither delays nor refuses it (S20)
        - #integration_test — `test_deleteDocument_graphAndFtsFailures` — failed graph clean-up still succeeds; failed full-text maintenance errors, and full-text search, vector search and the list no longer return the document; a repeat is `Document not found` and retries the clean-up (S21, S22)
        - #integration_test — `test_deleteDocument_partlyIndexed` — every stored batch goes (S23)
        - #integration_test — `test_deleteDocument_nextSync` — unchanged synced file stays deleted; changed and hand-added files return (S25)

### Phase 2 · Delete from the terminal *(an operator removes a document; all three interfaces proven equal)*

- [x] **FE-1** — Add `archon-search document delete <collection> <doc_id>` in [cli/document.py](../../../archon_search/cli/document.py) per C5, with the shared `_path_segment` in [_helpers.py](../../../archon_search/cli/_helpers.py) #frontend-role
    - Presentation · 5.0h
    - needs BE-5 · completes C5, S2, S26, S27, S29
    - `_collection_segment` calls `_path_segment` and keeps its texts. Encode `doc_id` first, so its refusal wins whatever the collection.
    - One `DELETE` with `_LOCK_WAITING_REQUEST_TIMEOUT_S`; `_error_message` for every non-200; a missing, non-integer or boolean `deleted` is an unexpected response. Update the module, `_clean` and timeout comments.
    - In the same commit, claim `document delete` in the S11 row of [registry.py](../../../tests/parity/registry.py) and expect `["delete", "list"]` in [test_main.py](../../../tests/cli/test_main.py).
    - Tests
        - #unit_test — `test_documentDelete_textAndJson` — URL, key, timeout, both text lines cleaned, no prompt; `--json` prints only the body
        - #unit_test — `test_documentDelete_refusalsAndEncoding` — no request for empty or `/` values, with the exact C5 lines (no trailing period on the two not-found lines; `Document not found` whatever the collection); dots, `?` and `#` stay one encoded segment
        - #unit_test — `test_documentDelete_errors` — rejected key, both `404` texts, busy with retry hint, transport failure, wrong body shapes: one stderr line, exit 1, in both modes
        - #integration_test — `test_documentDelete_againstTheApp` — delete, list, repeat through `cli_against_app`; `..`, `?` and `#` values answer "not found" and leave the other documents intact (S26)

- [x] **BE-7** — Add request and response field parity for document delete in [field_registry.py](../../../tests/parity/field_registry.py) and [field_parity.py](../../../tests/parity/field_parity.py) #backend-role
    - Interface Adapter · 1.5h
    - needs BE-4, FE-1 · completes C3, C4, C5
    - It needs the CLI command: request parity reads its Click parameters. `--json`, `--api-url` and `--api-key` are transport exemptions, as for the list.
    - Tests
        - #unit_test — `test_documentDeleteFields_matchAcrossInterfaces` — REST, MCP and CLI request fields; REST and MCP response fields

- [x] **T-1** — Prove delete on all three interfaces, in `tests/integration/test_delete_document_e2e.py` and `tests/integration/test_delete_document_manual_checklist.md` #tester-role
    - — · 6.0h
    - needs BE-4, FE-1 · completes S1, S2, S3, S4, S5, S7, S8, S24
    - One document per interface. Use a real ingest where the test asserts "gone from search": the seeded zero vectors make that empty. The seeding helpers for `acl` are in [test_list_documents_e2e.py](../../../tests/integration/test_list_documents_e2e.py). For S24, set the configured folder after startup.
    - Tests
        - #e2e_test — `test_delete_document_on_all_three` — counts, list, search, CLI text lines with no prompt and `--json`, empty collection left (S1, S2, S3)
        - #e2e_test — `test_delete_document_not_found_on_all_three` — unknown, invalid (one holding `/`) and foreign collection with a non-admin key, unknown and already deleted ID (S4, S5)
        - #e2e_test — `test_delete_document_hidden` — fully hidden refused and untouched, partly hidden removed whole (S7, S8)
        - #e2e_test — `test_delete_document_returns_on_reindex` — listed and searchable again, file unchanged (S24)
        - #manual_test — Installed server smoke — delete and repeat on all three with the default key, and a wrong collection with a non-admin key of a second namespace; companions `test_delete_document_on_all_three`, `test_delete_document_not_found_on_all_three`
        - #manual_test — Real agent over MCP — it reads the new description and the "not found" errors; companion `test_delete_document_not_found_on_all_three`

### Phase 3 · Admin deletes any namespace's document

- [x] **BE-8** — Give an admin key the reach: `collection_owners` in [store.py](../../../archon_search/store.py) and the owner lookup of C1 rule 1 in [documents_service.py](../../../archon_search/services/documents_service.py) #backend-role
    - Use Case (with Frameworks & Drivers) · 4.0h
    - needs BE-5 · completes C1, C2, S9, S10, S11, S12, S13, S14, S31
    - `collection_owners` wraps `_owner_namespaces` and is asked only for storable names; its failure is `METADATA_STORE_ERROR` like the other reads. Owner: the admin's own row, else `default`'s, else the first in sort order. One `info` audit line when the owner differs and chunks were removed.
    - Seed the legacy second row directly: the store's write paths refuse one name in two namespaces.
    - Tests
        - #unit_test — `test_documentsDelete_adminOwnerChoice` — own, `default`, first sorted; no row anywhere and a configured folder is 0; failing owner lookup is `METADATA_STORE_ERROR`; a normal key never looks up owners
        - #integration_test — `test_adminDelete_usesOwnerNamespace` — a document hidden from the admin in another namespace goes; owner's counts, graph rows and description request; nothing created under the admin's; one audit line, none when 0 chunks are removed (S9, S10, S31)
        - #integration_test — `test_adminDelete_neverSyncedFolder` — a non-default admin gets 0, not "not visible" (S12)
        - #integration_test — `test_adminDelete_legacyTwoNamespaces` — owner choice by Q1's rule, chunks gone for both, a normal key of either still works (S13, S14)
        - #integration_test — `test_adminOtherActions_unchanged` — list, search and `collection remove` of a foreign collection behave as before (S11)

- [x] **T-2** — Prove the admin reach on all three interfaces #tester-role
    - — · 3.0h
    - needs BE-8, T-1 · completes S9, S10
    - Tests
        - #e2e_test — `test_delete_document_admin_reach` — another namespace's document and hidden documents removed on all three; the owner's list and counts update (S9, S10)
        - #manual_test — Installed server admin delete — the default key deletes a document of the second namespace on all three; companion `test_delete_document_admin_reach`

### Phase 4 · Close-out

- [x] **T-3** — Project close-out & acceptance fact-check #tester-role
    - — · 8.0h
    - needs all prior tasks · completes (acceptance gate)
    - Tests
    - Duties
        - Update all documentation per [11_delete_document-team-plan.md](./11_delete_document-team-plan.md)'s "Documentation update" section, with the [BREAKING.md](../../../BREAKING.md) items the plan's Tester section lists, tick roadmap S11 and add decision D11.
        - Sweep the docs by reading them for statements that delete is MCP-only or admin-refused across namespaces (the plan's manual documentation sweep).
        - Fix all build / compiler warnings, if any, and keep `uvx ruff@0.17.3 check .` clean.
        - Run the full test suite; fix every failing test, including any unrelated to this feature.
        - Validate every Acceptance criterion of the plan one-by-one with a fact check — no assumptions; confirm each is genuinely done.

**Critical path:** K1 → BE-1 → BE-3 → BE-4 → BE-5 → FE-1 → T-1 → T-2 → T-3.
