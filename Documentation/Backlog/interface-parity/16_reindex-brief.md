# Feature Brief: S17 Reindex and S18 Reindex metadata on MCP

**Story Points:** 20 — estimated 2027-01-01 with /estimate

## Problem

An agent cannot rebuild a collection's search data or refresh its file details: both work only on REST and the CLI. Reindex can also report success when nothing or only part of it was rebuilt, and can then switch the collection to a model its stored data was not built with.

## Goal

An agent starts either operation, follows the job to its end and can trust the result. REST, MCP and the CLI behave the same way, and a collection's search data is never left on a mix of two models.

## Users & Context

Agents on MCP and operators on REST or the CLI. They reindex after a model change, or when search results look out of date. They refresh file details after an upgrade or when dates and file types look wrong.

## Core Flow

1. The user asks to reindex a collection or to refresh its file details.
2. The server refuses at once, with the reason, when it cannot do the work.
3. Otherwise it answers with a job. The user follows it with the existing job tools and can cancel a reindex.
4. With a model change pending, reindex rebuilds every document from its saved text and switches the model only when all of it succeeded.
5. Without a model change, reindex reads the source folder again.
6. The finished job shows how many files or documents succeeded and failed.

## In Scope

- **S17**: a new MCP reindex tool, and one shared implementation for REST, MCP and the CLI.
- **S18**: a new MCP tool to refresh file details, with the preview (`dry_run`) and date-fix (`normalize_timestamps`) options REST has, and one shared implementation.
- Model change rebuilt from saved text, all or nothing, on all three interfaces.
- Honest job results: counts, and "failed" when the source folder is missing or any file fails.
- Refusal, on all three interfaces, of a reindex that has nothing to work from.
- `--json` on `collection reindex` and `collection reindex-metadata`.
- User documentation and `BREAKING.md`.

## Out of Scope

- Keeping tags and expiry dates on a re-read: its own item, [2026-12-31-020](../2026-12-31-020-reread-loses-scopes-and-expiry-brief.md), which ships before S17.
- Removing documents whose files were deleted: folder sync does that.
- Allowing a model change on a collection with no source folder: roadmap D13 stays.
- A model with another vector size: still refused (D13).
- MCP tool for migrate: roadmap S19.

## Key Decisions

- **A model change rebuilds from the saved text** and does not read files: search data is built from that text alone. It covers documents with no file, keeps tags and expiry dates, and a failure leaves search as before. Reading files again was rejected: one document from outside the folder would block the switch for good, and a failed run would leave mixed data.
- **Job results are honest**: a "done" job means all of the work happened. This changes REST and CLI behaviour too.
- **A reindex with nothing to do is refused**, not answered "done": no source folder and no pending model change, or a listed folder that was never indexed. The reason says which, in place of today's empty success or "not found".
- **Any key may reindex its own collections**, as on REST today: an agent can finish a model change itself, at the price of being able to start heavy work.
- **S18 ships before S17**: refreshing file details does not touch tags or expiry dates, so it does not wait.

## Edge Cases & Constraints

- The source folder is missing: the reindex job fails and changes nothing.
- The source folder exists and is empty: the job is done with zero counts.
- Some files fail without a model change: the other files are rebuilt, and the job fails with both counts.
- Any failure, cancel or server restart during a model change, before the new data is swapped in: the old search data and the old model stay, and the change stays pending.
- Search keeps answering from the old data while a model change is rebuilding.
- A model change needs extra disk space during the run.
- Edited files are not picked up by a model-change run; folder sync or a later reindex does that.
- A second start of the same operation on the same collection is refused while one is running.
- Refreshing file details on a visible collection with nothing stored is done with zero counts (D12), as today. A file that no longer exists is reported as a warning.
- A collection of another namespace answers "not found".

## Open Questions

None. The planning questions are answered in the team plan, section "Open questions".

## Future Iterations

- Allow a model change on a collection with no source folder, now that the rebuild no longer needs files.
- Progress while a reindex runs, not only counts at the end.

## Recommendation

Build S18 now: it is small and safe. Build S17 after the tags and expiry fix, because giving agents reindex before that adds an easy way to lose both. The hardest part is the all-or-nothing model switch, and it must not be traded for a faster file-by-file rewrite.

---

## References

- **Team plan:** [16_reindex-team-plan.md](./16_reindex-team-plan.md)
