# Feature Brief: List documents on one shared service (REST, MCP, CLI)

**Story Points:** 8 — estimated 2026-12-30 with /estimate

Slice S10 of the [interface parity roadmap](./roadmap.md). It follows the rules C1-C14 of [Brief 00](./00_service_layer_foundation_brief.md) and builds on [S9](./09_collection_info-brief.md). The roadmap line reads "S10 List documents: converge (cursor, total, 404); CLI new."

## Problem

A user cannot reliably see which documents a collection holds. The list silently drops documents in larger collections: it reads only the first `limit * 50` chunks (`SearchStore.list_documents`), so with the default page size, 500 documents of 10 chunks each report a total of 500 but paging reaches only 250 (reproduced 2026-12-30). An agent over MCP also gets no next page and no total, a missing collection looks empty, and the CLI has no command at all.

## Goal

REST, MCP and the CLI list every document the caller may see, with the same fields, order, page rules and errors, from one code path. Walking all pages yields exactly `total` documents.

## Users & Context

Agents on MCP checking what a collection holds before they search or delete. Operators checking whether a file was indexed, or looking up a document ID.

## Core Flow

1. The caller picks a collection.
2. They ask for its documents (REST `GET /collections/{name}/documents`, MCP `list_documents` or `archon-search document list <name>`).
3. They get one page of documents ordered by file path, each with ID, path, chunk count, indexing time and scopes, plus the total.
4. If more exist, they pass the next-page marker to get the following page.

## In Scope

- One shared implementation of the document list in the service layer for REST and MCP; the CLI stays an HTTP client of REST.
- Every visible document is listed, with a correct chunk count, whatever the collection size.
- Order by file path on every interface.
- MCP `list_documents` answers like REST: items, next-page marker and total.
- MCP follows REST's page size: 50 by default, 1 to 200, anything else is a validation error.
- MCP requires the collection name; an unknown collection is "not found".
- New CLI command `archon-search document list <name>` with `--limit`, `--cursor` and `--json`, behaving like `jobs list` (count line, next-page hint, empty message).
- `BREAKING.md`, API and user docs, README, parity registry and the roadmap line.

## Out of Scope

- Deleting documents from REST or CLI: slice S11.
- Filtering or searching the list by path or scope: not asked for; see Future Iterations.
- A choice of sort order: one order keeps the next-page marker simple.
- Fetching all pages in one CLI call: `jobs list` does not do it either.

## Key Decisions

- **Order by file path** (decided 2026-12-30): a person can browse it. Today's order is by document ID, a hash, which looks random. The next-page marker changes with it.
- **A never-synced configured folder lists as empty** (decided 2026-12-30): `collection list` and `collection info` show it, so "not found" would contradict them. REST changes from 404 to an empty page.
- **CLI command is `document list`** (decided 2026-12-30): S11 can add `document delete` beside it.
- **The next-page marker carries the file path**, with the document ID as tie-break.
- **The truncation bug is fixed in this slice**: publishing the current list on MCP and CLI would spread wrong answers.
- **Already settled by the roadmap and Brief 00**: REST is the reference for limits and errors (D5), and no default collection is filled in (S1 brief, Q2).
- **Unreadable collection data is an error, not an empty list**: today the list answers empty, which reads as "no documents". MCP uses the shared `metadata_store_error` code, as S9 does.
- **An unrecognised next-page marker is a validation error**, including a marker issued before this change: comparing it with paths would silently return an empty page.

## Edge Cases & Constraints

- Unknown collection, or a collection of another namespace: "not found".
- Invalid or over-long name: "not found", with the same exception as S9 for a configured folder in the default namespace.
- Configured folder never synced, default namespace: empty list, total 0. Seen from another namespace: "not found".
- A document whose chunks are all hidden from the caller: not listed and not counted. Chunk counts and scopes cover visible chunks only.
- The document a marker points at was deleted: the next page starts after its position, as today.
- Documents added or removed between two page calls: later pages reflect the new state, so an entry can be missed or the total can differ between pages.
- Two documents with the same stored path: both are listed, and paging neither skips nor repeats them.
- The next-page marker is one opaque token that can be pasted into a shell without quoting.
- The CLI removes terminal control characters from paths and scopes the server returns.
- Every page reads the whole collection. Counting the total already does so today, so large collections should not get slower; the existing 5,001-document, 5-second page check must keep passing.
- That large-collection check stores one chunk per document, so it cannot see the truncation: coverage needs many chunks per document.

## Open Questions

None.

## Future Iterations

- Filter the list by path or scope.

## Recommendation

Build it now: the current list gives wrong answers at the default page size for any collection above 2,500 chunks, and MCP and CLI users cannot use it at all. The hardest part is changing the order and the marker while keeping paging complete under the access rules. Do not compromise on "walking all pages yields every visible document".

---

## References

- **Team plan:** [10_list_documents-team-plan.md](./10_list_documents-team-plan.md)
