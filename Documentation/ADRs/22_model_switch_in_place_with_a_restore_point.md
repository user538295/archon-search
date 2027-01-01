# 22. A Model Change Switches the Vectors in Place Behind a Restore Point

**Status**: Accepted
**Date**: 2027-01-01
**Deciders**: archon-search maintainers
**Supersedes**: none. It applies [ADR 01](01_lancedb_as_local_vector_store.md) (`SearchStore` owns the LanceDB tables).

## Context

A pending embedding model change was applied by a reindex that read the source folder again and wrote new-model vectors file by file into the live table while the old model was still the active one. It switched the model even when files failed, and documents with no file in the folder kept old-model vectors. Roadmap slice S17 of the interface-parity work (`Documentation/Backlog/interface-parity/16_reindex-team-plan.md`) requires a switch that is all or nothing and a collection that is never left on a mix of two models.

LanceDB OSS cannot rename a table, so a staging table cannot be swapped in, and it cannot commit the chunk table and the collection row together.

## Decision

1. **Rebuild from saved text.** The reindex job of a pending model change reads no file. It reads every chunk's saved text from one pinned table version (a read tag, `archon-read-<hex>`, keeps that version from being pruned), embeds it with the target model and holds the new vectors in one packed float32 matrix. Nothing stored changes before the switch.
2. **One commit on the live table behind a restore point.** The switch (`model_switch_store.py`, owned by `SearchStore`) tags the current version `archon-switch-<job id>`, replaces the vectors with one `merge_insert` on `chunk_id` that carries only the vectors (text, tags, expiry and ACL are untouched), writes the collection row in one write (active model, centroid, no pending model, `reindex_job_id` cleared, no description vector), drops the tag and refreshes the full-text index.
3. **One settle rule for every failed or interrupted switch.** The tag names the job and the promoting row write clears the row's `reindex_job_id`. While the row still points to the tag's job, the tagged version is restored; otherwise the switch landed and the table stays as it is. A stale tag therefore restores nothing. The live failure path and server startup use the same rule; startup settles right after the store connects, before the startup migrations (a restore would drop columns they added) and before any request, and looks only at rows with a reindex pointer.
4. **A switch that can neither be restored nor dropped quarantines only its collection.** Its reads of chunks and vectors and all its writes, metadata edits included (an edit would clear the pointer the restore needs), answer `store_busy` with their own text. Other collections, listing, routed search and deleting the collection keep working. The restore is tried again at the next start only; the maintenance pass is off by default.
5. **Readers wait the switch out.** Search, explain and export read through one store helper, `ModelSwitchStore.read_consistent`, which waits for a running switch and repeats a read that crossed one, so a query vector is never ranked against another model's stored vectors.
6. **No writer beside a model change.** The change is refused while another writer holds the collection, and from admission to the job's end the store refuses every chunk write of the collection at once.
7. **The switch is the point of no return.** A cancel before it ends the job `CANCELLED` on the old model; a cancel or shutdown during it is too late and the job ends `DONE`. A job that a restart interrupted is left as it was by the job store load and ended by the server startup: `DONE` when the row names the target model with nothing pending, else `FAILED` `process_restart`.

## Consequences

### Positive

- The stored vectors, the active model and the job's status agree after a failure, a cancel, a shutdown or a crash.
- Documents without a file are rebuilt too, and no schema or job-store migration is needed.

### Negative / Tradeoffs

- The rebuild holds the new vectors in memory (about 150 MB per 100,000 chunks at 384 dimensions) plus one batch of text, and loads both models.
- The merge itself peaks at about 1.3 GB of extra memory at 100,000 chunks and 384 dimensions (measured before the packed-matrix change removed a copy of about 185 MB). There is no size limit check.
- The switch rewrites the vectors, so disk use grows by one copy of them (up to the table's size again) until version pruning removes the old version.
- Measured end to end with two real 384-dimension models on 24,000 chunks: 71 s and 122 s per switch, peak memory up about 450-520 MB including the second model load, about 50 MB more disk per switch.
- Readers of the collection wait while the switch is written (the merge was measured at 0.4 s for 100,000 chunks), and full-text search scans until the index is refreshed.
- A server killed in the middle of a switch leaves the row's `reindex_job_id` naming the failed job: startup restores the vectors and does not clear it, and it blocks nothing.

## Alternatives Considered

- **A staging table swapped in.** LanceDB OSS has no table rename.
- **Search the tagged old version during the switch.** The switch is short, and waiting is simpler.
- **Re-read the source folder with the new model.** It cannot rebuild documents without a file, picks up unrelated edits and mixes models while it runs.
- **Quarantine the whole server.** One collection's failed restore says nothing about the others.

## Cross-References

- [ADR 20](20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) (the service layer; its roadmap slice S17 amendments), [ADR 04](04_multi_collection_router_with_centroid_preranking.md) and [ADR 07](07_description_embedding_hybrid_routing.md) (the routing vectors that follow the switch).
- Code: `archon_search/model_switch_store.py`, `archon_search/services/reindex_service.py`, `archon_search/store.py`, `archon_search/server/app.py`, `archon_search/jobs/store.py`.
- [`BREAKING.md`](../../BREAKING.md), the S17 entry.
