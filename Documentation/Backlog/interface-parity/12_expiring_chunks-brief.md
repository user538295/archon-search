# Feature Brief: S12 Expiring documents on REST, MCP and CLI

**Story Points:** 13 — estimated 2026-12-31 with /estimate

## Problem

A user or agent cannot reliably learn which files the next cleanup will delete: only REST can ask, the answer lists single chunks, leaves out overdue ones, ignores document access rules and can be silently incomplete.

## Goal

REST, MCP and the CLI give the same answer: every visible file of a collection that is overdue or expires within the chosen window, soonest first, with nothing missing.

## Users & Context

Operators on the CLI and agents on MCP, before content disappears, when they want to re-ingest, extend or accept the loss.

## Core Flow

1. The user asks which files of a collection are expiring, optionally with a time window.
2. Without a window, the next 24 hours apply.
3. The answer names the window and the total number of matching files.
4. Each row shows the file path, document ID, earliest expiry date, "expiring pieces of all pieces" (for example 12 of 200) and an "overdue" mark when the date has passed.
5. Overdue files come first, then upcoming ones by date. The user pages through them like the document list.

## In Scope

- One shared implementation in the service layer, used by REST, MCP and the CLI (roadmap principle 1, [Brief 00](./00_service_layer_foundation_brief.md)).
- MCP tool `list_expiring_documents`.
- CLI command `archon-search document expiring <collection>`, with `--json`.
- REST `GET /collections/{name}/expiring` moves to one row per file, includes overdue files and makes `within_hours` optional.
- Fix: files hidden from the caller by document access rules never appear.
- Fix: no silent stop at 10,000 chunks and no wrong order beyond it.
- Fix: a bad page marker is an error, not a silent return to page 1.
- `BREAKING.md`, user manual, API reference and parity registry updates.

## Out of Scope

- Hiding expired content from search: it changes search results; logged as its own [backlog item](../2026-12-31-010-search-returns-expired-chunks-brief.md).
- Extending or removing an expiry date: a new write feature.
- Listing single chunks: no command acts on one chunk.
- Changing how cleanup runs or its off-by-default schedule: not part of interface parity.
- A view across all collections: REST does not have one today.

## Key Decisions

- One row per file: users delete and re-ingest whole files, and one ingest gives all chunks of a file the same date (`pipeline.py:979-986`).
- Overdue files are included: search still returns them and the next cleanup deletes them.
- Default window of 24 hours on all three interfaces: a bare command works, and the output names the window.
- Window of 1 to 8760 hours: the current REST bounds.
- Page size 50 by default, 200 at most, with a total count: the same as the document list (roadmap D5).

## Edge Cases & Constraints

- Chunks of one file have different dates (possible after an import): the row shows the earliest; the piece count covers overdue chunks and those inside the window.
- Some chunks of a file are overdue and some are upcoming: the file is marked "overdue".
- Overdue files appear whatever window is chosen.
- The caller sees only part of a file's chunks: both counts cover only visible chunks, and a file with no visible chunk is absent. Cleanup still deletes such files.
- Files without an expiry date never appear.
- A collection created before expiry support, never migrated, answers with an empty list: it stores no expiry dates.
- Unknown or other-namespace collection: not found, as for the document list.
- Collection named in the config but never ingested: empty list, as for the document list.
- The collection data cannot be read: an error, never an empty list.
- Nothing matches: the message names the window.

## Open Questions

None. The marker format, cleanup between pages, cost, field names and `GET /status` are decided in the [team plan](./12_expiring_chunks-team-plan.md), section "Open questions".

## Future Iterations

- Extend or clear a file's expiry date.
- One expiring view across all collections.

## Recommendation

Build it: the slice is small and it closes a real leak of hidden file names. The hardest part is a complete, correctly ordered list grouped by file for large collections. Do not compromise on the access rules or on completeness.

---

## References

- **Team plan:** [12_expiring_chunks-team-plan.md](./12_expiring_chunks-team-plan.md)
