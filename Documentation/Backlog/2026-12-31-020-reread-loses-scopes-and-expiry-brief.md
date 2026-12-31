# Feature Brief: Re-reading a file keeps its tags and expiry date

**Story Points:** 8 — estimated 2026-12-31 with /estimate

## Problem

When a reindex, sync or the watcher reads a file again, the file loses the tags (scopes) and the one-off expiry date given at ingest. A search filtered to one tag then returns the file to every tag, and content meant to expire can stay for ever.

## Goal

A re-read that the user did not ask to change anything keeps the file's tags and expiry date, and expired content that cleanup removed stays removed.

## Users & Context

Teams and agents that share one collection, separate their content with tags, and search with a tag filter. They do not see the loss when it happens.

## Core Flow

1. A file is ingested with tags, an expiry, or both.
2. A reindex, sync or the watcher reads it again.
3. The file keeps the same tags and the same expiry date.
4. After cleanup removes an expired file that is still in its folder, later re-reads skip it until the user edits or ingests it.

## In Scope

- Reindex, sync (including the rebuild after a chunk size change) and the watcher.
- Keeping tags and the expiry date, also for an edited file.
- Remembering files that cleanup removed, so that a re-read does not add them back.
- User documentation and a `BREAKING.md` entry.

## Out of Scope

- Turning tags into access control: a tag is a search filter that the caller chooses, and a search without a filter returns all content. Access rules (ACL) are separate and are read from the file again.
- Restoring tags or dates that were already lost: they are not stored anywhere else.
- Hiding expired content from search before cleanup runs: see [Search returns expired chunks](./2026-12-31-010-search-returns-expired-chunks-brief.md).

## Key Decisions

- **An edited file keeps its old expiry date**: one rule for every re-read, and no re-read makes content live longer. The cost: a file edited today can disappear soon after.
- **A file that cleanup removed stays removed** until the user edits or ingests it: otherwise a reindex brings expired content back without tags.
- **Its own item, not part of S13**: it concerns how the system remembers tags and dates, not how a collection's settings change.

## Edge Cases & Constraints

- A removed file that the user then edits comes back with its old tags and a new default expiry, because the old date has passed.
- A file without an expiry date stays without one after a re-read, also when the collection's default changed. This replaces today's behaviour, where a re-read applies the current default.
- A collection that was not migrated has no tag and expiry columns, so there is nothing to keep.

## Open Questions

- A user ingests a file again by hand and gives no tag: keep the old tags, or remove them as today? Recommendation: remove, because the command then does what it says. Not decided.
- Where the list of files removed by cleanup lives, and when an entry is dropped (file deleted, document deleted, collection removed).
- How the ingest path tells an automatic re-read from a user's ingest.

## Future Iterations

- Tags enforced per API key, if tags must protect content.

## Recommendation

Build it soon: tools that rely on the tag filter mix content of different users without any sign. The hardest part is remembering removed files. A re-read must never widen or lengthen what the user chose.

## Context

Found while scoping [S13 Change a collection's settings](./interface-parity/13_patch_collection-brief.md). The loss on reindex was reproduced on 2026-12-31: a file ingested with scope `user:alice` and a one-hour expiry had neither after a re-read through `SearchPipeline.ingest_directory`. Reindex, sync and the watcher pass no scopes or expiry to that path (`server/routes_jobs.py`, `_reindex_task`; `sync.py`), and `pipeline.py` then writes the chunks without them. The return of removed files and the sync and watcher cases were read in the code, not run.
