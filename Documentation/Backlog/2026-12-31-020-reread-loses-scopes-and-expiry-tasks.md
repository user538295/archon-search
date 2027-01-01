# 2026-12-31-020 — Re-reading a file keeps its tags and expiry date

**Purpose**: Task breakdown of the [brief](2026-12-31-020-reread-loses-scopes-and-expiry-brief.md); prerequisite of roadmap S17.
**Audience**: Maintainers of archon-search and the coding agents that build it.
**Status**: Complete

---

## Background

Reindex, folder sync and the watcher read a file again through `SearchPipeline.ingest_file` without its tags or expiry date, so the chunks are rewritten without tags and with the collection's current default expiry. Cleanup can also be undone: a later re-read adds an expired, removed file back.

## Goal

A re-read the user did not ask to change anything keeps the file's tags and expiry date, and a file that cleanup removed stays removed until the user edits or ingests it.

---

## Scope

### In Scope
- Reindex, folder sync (also after a chunk size change) and the watcher.
- Keeping tags and the expiry date, also for an edited file.
- Remembering what cleanup removed.
- User documentation and `BREAKING.md`.

### Out of Scope
- Tags as access control, restoring tags already lost, hiding expired content before cleanup (see the brief).
- Carrying the remembered values through export and import.

---

## Acceptance criteria

> Verified in the final task (2.2).

---

## What does NOT change
- An ingest by a user (REST, MCP, CLI, adding a folder, the retry of a failed ingest): its request decides tags and expiry, as today. No tags in the request removes the old tags.
- The chunk table schema, the collection metadata schema, REST, MCP and CLI requests and answers.
- A file the server has never read gets the collection's default expiry and no tags.

---

## Known limitations / accepted trade-offs
- A re-read whose write is cut off by a crash after the old chunks were deleted can lose that file's tags and date. A failed write (an error, not a crash) keeps them.
- A touched file (new modification time, same content) counts as edited, as folder sync already treats it.
- An export does not carry the remembered values, so an imported collection can re-read a file that cleanup had removed on the source.

---

## Architecture

Decisions on the brief's open questions:
- **By-hand re-ingest without tags** removes them (today's behaviour).
- **Where removed files are remembered:** a LanceDB table `_archon_file_memory` owned by `SearchStore` through a new module `file_memory_store.py`, one row per `(collection, doc_id)`: `scopes`, `expires_at`, `updated_at` (the file time of the last read). A row is dropped when the user ingests the file, when a re-read writes it again, when the document is deleted (also a deleted file) and when the collection is dropped.
- **Telling a re-read from a user's ingest:** an explicit `reread: bool = False` argument of `ingest_file` and `ingest_directory`, passed `True` by folder sync, the watcher and the reindex job. `ingested_by` is not used: a REST caller can send any of its values.

Re-read rule for one file:

| Stored chunks | Remembered row | Result |
|---|---|---|
| yes | any | write with the chunks' tags and expiry date (none stays none) |
| no | expiry passed, file time unchanged | skip: nothing is parsed or written, the result is `ok` with 0 chunks |
| no | expiry passed, file edited | write with the remembered tags and a new default expiry |
| no | expiry not passed or none | write with the remembered tags and date (a failed earlier write) |
| no | none | a new file: collection default expiry, no tags |

Rows of one document that disagree keep the earliest expiry date.

---

## Task breakdown

### Phase 1 — A re-read keeps what the user chose
> **Releasable**: after Task 1.3.

#### Task 1.1 — Store: remember a file's tags and expiry date
- [x] **File**: [archon_search/file_memory_store.py](../../archon_search/file_memory_store.py), [archon_search/store.py](../../archon_search/store.py)
- **Estimate** · 6.0h
- **Depends on**: nothing
- **Description**:
  - `FileMemory(scopes: list[str] | None, expires_at: str | None, updated_at: str)`.
  - `SearchStore.document_retention(collection, doc_id) -> FileMemory | None`: from the stored chunks; `None` without chunks; a table without the columns answers a memory with `None` values.
  - `remember_file`, `recall_file`, `forget_file`; predicates through `_where_eq` / `_where_in`; collection names compared case-insensitively, as `lock_for`.
  - `prune_expired_chunks` remembers each document before it deletes its rows. `delete_document` (and so `delete_by_source_path`) and `drop_collection` forget.
- **Releasable**: the store keeps what cleanup removes.
- **Tests (TDD)** — [tests/test_file_memory_store.py](../../tests/test_file_memory_store.py):
  - Unit: `test_prune_remembersTagsDateAndFileTime_beforeDelete`
  - Unit: `test_retention_fromChunks_earliestDate_unmigratedTable`
  - Unit: `test_forget_onDocumentDeleteAndCollectionDrop_caseInsensitive`
  - Checkpoint: `uv run pytest tests/test_file_memory_store.py --no-cov`

#### Task 1.2 — Pipeline: a re-read keeps tags and date and skips a removed file
- [x] **File**: [archon_search/pipeline.py](../../archon_search/pipeline.py)
- **Estimate** · 6.0h
- **Depends on**: Task 1.1
- **Description**:
  - `reread: bool = False` on `ingest_file` and `ingest_directory`, applying the table above; the values are read and assigned under the document lock, before the delete.
  - A re-read whose write fails after the delete remembers the values. A user's ingest forgets the file's row.
  - Compare file times as instants, not strings (the metadata refresh rewrites their format).
- **Releasable**: a caller can re-read without changing tags or dates.
- **Tests (TDD)** — [tests/test_reread_retention.py](../../tests/test_reread_retention.py):
  - Unit: `test_reread_keepsTagsAndDate_alsoEdited_noDateStaysNone`
  - Unit: `test_reread_removedFile_skippedUntilEdited_thenOldTagsNewDate`
  - Unit: `test_userIngest_replacesTagsAndDate_andForgets`
  - Unit: `test_reread_failedWrite_keepsTagsForNextRead`
  - Checkpoint: `uv run pytest tests/test_reread_retention.py --no-cov`

#### Task 1.3 — Sync, watcher and reindex re-read with the flag
- [x] **File**: [archon_search/sync.py](../../archon_search/sync.py), [archon_search/server/routes_jobs.py](../../archon_search/server/routes_jobs.py)
- **Estimate** · 3.0h
- **Depends on**: Task 1.2
- **Description**:
  - Every `ingest_file` and `ingest_directory` call of folder sync, the watcher and the reindex job passes `reread=True`; user ingest paths do not.
- **Releasable**: reindex, sync and the watcher keep tags and dates.
- **Tests (TDD)** — [tests/integration/test_reread_retention_paths.py](../../tests/integration/test_reread_retention_paths.py):
  - Integration: `test_sync_afterEditAndChunkSizeChange_keepsTagsAndDate`
  - Integration: `test_reindexJob_keepsTagsAndDate_removedFileStaysRemoved`
  - Checkpoint: `uv run pytest tests/integration/test_reread_retention_paths.py --no-cov`

### Phase 2 — Proof and documents
> **Releasable**: after this phase.

#### Task 2.1 — End to end and manual check
- [x] **File**: [tests/integration/test_reread_retention_e2e.py](../../tests/integration/test_reread_retention_e2e.py), [tests/integration/test_reread_retention_manual_checklist.md](../../tests/integration/test_reread_retention_manual_checklist.md)
- **Estimate** · 4.0h
- **Depends on**: Task 1.3
- **Description**:
  - Through the public interfaces: ingest with tags and an expiry, reindex, edit and sync, cleanup, reindex again; a tag-filtered search returns the file only to its tag.
  - Manual: the same flow on a running server with real models, including the watcher, recorded in the checklist.
- **Releasable**: the behaviour is proven on a running server.
- **Tests (TDD)**:
  - E2E: `test_e2e_reread_tagFilteredSearchUnchanged_removedFileStaysRemoved`
  - Checkpoint: `uv run pytest tests/integration/test_reread_retention_e2e.py --no-cov`

#### Task 2.2 — Final verification & documentation update
- [x] **File**: N/A (agent task)
- **Estimate** · 2.0h
- **Depends on**: all prior tasks
- **Description**:
  - Update `BREAKING.md`, its [index](../MigrationGuide/03_breaking_changes_index.md), the user manual, operator guide and architecture documents the change affects.
  - Verify the acceptance criteria and every file link.
- **Releasable**: documents match the behaviour.
- **Acceptance criteria** (must all pass):
  - After a reindex, a sync or a watcher read, a file has the tags and expiry date it had.
  - A file without an expiry date stays without one.
  - A file removed by cleanup is not added back until it is edited or ingested; an edited one returns with its old tags and a new default expiry.
  - A user's ingest behaves as today.
- **Tests (TDD)**: N/A

---

## References
- [2026-12-31-020-reread-loses-scopes-and-expiry-brief.md](2026-12-31-020-reread-loses-scopes-and-expiry-brief.md) — the brief
- [archon_search/pipeline.py](../../archon_search/pipeline.py) `[source]` — ingest path
- [archon_search/store.py](../../archon_search/store.py) `[source]` — cleanup and deletes
- [archon_search/sync.py](../../archon_search/sync.py) `[source]` — folder sync and watcher re-reads
