# Feature Brief: List collections on one shared service (REST, MCP, CLI)

**Story Points:** 20 — estimated 2026-12-28 with /estimate

Slice S8 of the [interface parity roadmap](./roadmap.md). It follows the rules C1-C14 of [Brief 00](./00_service_layer_foundation_brief.md) and the pattern of slices S1-S7 (latest: [S7 brief](./07_keys-brief.md)). The roadmap line reads "S8 List collections: converge (REST merges config-path collections, MCP does not)". "Config-path collections" are the folders listed in the config file (`[collections]` `collections` and `pinned_collections`), whether or not they were ever indexed.

## Problem

The same question, "which collections do I have?", gets different answers. REST and `collection list` add the configured folders to the stored collections; the MCP `list_collections` tool returns stored collections only, so a folder that was never synced or has a wrong path is invisible to an agent. The entries differ too: different fields, a different name for the embedding model, and REST counts documents and chunks live while MCP returns saved counts that drift. REST's `status` is written only by the folder sync, so a collection filled by a direct ingest reads `not_yet_indexed` although search works on it. Two configured folders with the same folder name (`a/docs`, `b/docs`) make the list show an extra empty `docs` entry and leave the real `a_docs` and `b_docs` without a path (reproduced on 2026-12-27).

## Goal

REST, MCP and the CLI return the same collections with the same fields and values, from one code path. Every entry says plainly whether it can be searched, and its `status` never says "not indexed" for a collection that has indexed content.

## Users & Context

Operators checking what the server holds, often right after editing the config or adding a folder that did not show up. Agents on MCP choosing a collection to search.

## Core Flow

1. The caller lists collections (REST `GET /collections/`, MCP `list_collections` or `archon-search collection list`).
2. They get every stored collection of their namespace, plus, in the default namespace, every configured folder that no namespace has stored.
3. Entries are sorted by name.
4. Each entry shows `searchable` (yes or no) and `status`.
5. The caller searches the searchable ones; for the others, they check the path and run a sync or read the logs.

## In Scope

- One shared list implementation in the service layer for REST and MCP; the CLI stays an HTTP client of REST.
- One entry shape on all interfaces: `name`, `path`, `namespace`, `description`, `description_source`, `description_status`, `doc_count`, `chunk_count`, `status`, `searchable`, `active_embedding_model`, `pending_embedding_model`, `needs_reindex`, `last_indexed`, `last_described`.
- The new `searchable` field.
- Clear `status` values, applied to the list and to REST `GET /collections/{name}` so the two cannot disagree.
- Live document and chunk counts on every interface.
- The duplicate-folder-name fix in the shared name helper, so the other collection routes that use it are corrected too; `collection add` and the pinned names of `POST /route` follow the same rule.
- Sticky folder names: a configured folder keeps the name it first got while it stays in the config.
- REST `DELETE /collections/{name}` clears the recorded sync progress and takes the name off the sync's list of managed collections.
- CLI: `--json`, and normal output that shows each entry's status and marks entries that are not searchable.
- `BREAKING.md`, API docs, tests, parity registry.

## Out of Scope

- MCP `get_collections_meta` / `get_collection_meta` and a REST route for all-collection metadata: slice S9.
- `GET /status`, which keeps its own `status` wording: slice S25.
- Making direct ingests record progress: it changes every ingest path, not the listing.
- OpenAI shim `/v1/models`: waived protocol adapter; it keeps listing stored collections only.
- Paging and filtering the list: nobody asked, and no interface has it today.

## Key Decisions

- **Show never-indexed configured folders everywhere**: hiding them hides failures from the operator.
- **One entry shape, REST names, all fields of both**: a converged feature that answers differently per interface is not converged. MCP's `embedding_model` becomes `active_embedding_model`.
- **`searchable` is true exactly when the collection is stored in the caller's namespace**: that is the rule search itself uses to answer or return "not found".
- **`status` rules**: if the folder sync recorded progress, show it (`pending`, `in_progress`, `done`, `failed`); otherwise `indexed` (new value) when the collection has chunks, and `not_yet_indexed` when it has none. This reads "make the status clear" as a change to what the list reports, not to how ingest records progress. `indexed` is used instead of `done` because a direct ingest may still be running.
- **Live counts everywhere**: saved counts drift after deletes and expiry. The cost is two database counts per stored collection; the document count reads every chunk's `doc_id`, so MCP goes from reading metadata only to table scans.
- **Sorted by name**: today the order of collections that are not in the config can change after a restart.
- **`collection add` uses the sync's folder name** (decided 2026-12-27) and refuses with `409` when that name is stored or is invalid or over 64 characters.
- **A folder keeps its name** (decided 2026-12-28): adding or deleting a same-named folder renames nothing, so `DELETE` of one leaves the other's documents in place. The names are recorded in a new data file, seeded from the sync manifest.
- **`DELETE` clears recorded progress**: otherwise a re-added name shows the old `done` or `failed`.
- **`DELETE` makes the sync forget the name** (decided 2026-12-28): otherwise the next sync can erase content added under the deleted name.

## Edge Cases & Constraints

- A non-default namespace never sees configured-only folders (unchanged).
- A configured-only folder: `searchable` false, counts 0, empty description; `status` is whatever the sync recorded for it, else `not_yet_indexed`.
- A collection just added with `collection add`, ingest not finished: already stored, so `searchable` true; a search returns no results, not "not found".
- A stored, empty collection: `searchable` true, 0 chunks.
- `searchable` true with `status` `failed` or `in_progress` is valid: earlier content stays searchable.
- A count that fails to load shows 0, as REST does today; it must not turn an indexed collection into `not_yet_indexed` (planning picks the fallback).
- `path` is empty for a collection created by ingest with no configured folder. Agents now see server folder paths, which any REST key already sees.
- No collections: an empty list; the CLI prints "No collections found."

## Open Questions

None.

## Future Iterations

- Record progress for every ingest path, so `status` alone tells the truth.
- Use the same `status` rules in `GET /status` (S25).

## Recommendation

Build it next: it is small, it opens Phase C, and it removes a real trap where an agent and an operator see different servers. The hardest part is naming configured folders exactly as the sync names them. Do not compromise on one implementation and on `searchable` matching what search actually does.

---

## References

- **Team plan:** [08_list_collections-team-plan.md](./08_list_collections-team-plan.md)
