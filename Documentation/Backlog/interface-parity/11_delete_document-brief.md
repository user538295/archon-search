# Feature Brief: Delete a document on one shared service (REST, MCP, CLI)

**Story Points:** 8 — estimated 2026-12-30 with /estimate

Slice S11 of the [interface parity roadmap](./roadmap.md). It follows the rules C1-C14 of [Brief 00](./00_service_layer_foundation_brief.md) and builds on [S10](./10_list_documents-brief.md). The roadmap line reads "S11 Delete document: REST new; CLI new."

## Problem

Only AI agents can remove one document from a collection (MCP `delete_document`). A person using REST or the command line must remove the whole collection instead. The MCP tool also answers badly: an unknown collection or a malformed ID is an "internal error", and an unknown document is a success with "0 deleted".

## Goal

REST, MCP and the CLI remove one document with the same rules, answers and errors, from one code path. A wrong ID or collection is reported as "not found".

## Users & Context

Operators removing a file that should not be searchable (stale, wrong or sensitive). Agents cleaning up what they ingested. The one administrator of the server, who must be able to remove any document.

## Core Flow

1. The caller lists a collection's documents and takes the document ID.
2. They delete it: REST `DELETE /collections/{name}/documents/{doc_id}`, MCP `delete_document` or `archon-search document delete <collection> <doc_id>`.
3. The server removes the document from search and answers how many chunks (searchable pieces) it removed.
4. The CLI prints that result and says that a later sync or reindex can add the document again if its file is still there.

## In Scope

- One shared delete in the service layer for REST and MCP; the CLI stays an HTTP client of REST.
- New REST route and new CLI command `document delete` with `--json`, following the existing connection and error pattern.
- MCP `delete_document` moves to the same rules: the collection name is required, "not found" replaces "internal error" and "0 deleted", and its `namespace` argument goes away.
- An admin key deletes any document in any collection of any namespace, including documents hidden by access rules.
- `BREAKING.md`, API and user docs, README, parity registry, the roadmap line and a roadmap decision that records the admin reach.

## Out of Scope

- Deleting the file on disk: delete only touches the search index.
- Remembering deletions so sync never adds them again: needs a stored block list and a way to undo it.
- Deleting by file path, or several documents at once: the list already gives the ID, and one ID per call keeps the answer clear.
- Showing hidden documents in the admin's list: S10 stays as it is.
- A confirmation prompt in the CLI: `collection remove` has none.
- Admin reach into other namespaces for other actions (search, ingest, list, `collection remove`): unchanged.

## Key Decisions

- **Remove from the index only, and say it can return** (decided 2026-12-30): small and predictable.
- **A missing document is "not found"** (decided 2026-12-30): a mistake must not look like success. Repeating a delete therefore gives an error.
- **A malformed ID gives the same "not found"**: it names no document.
- **A normal key gets "not found" for a fully hidden document** (decided 2026-12-30): same view as the list.
- **An admin key can delete any document in every collection** (decided 2026-12-30): one person administers the whole server. This is the first action where an admin changes another namespace's data, so it extends roadmap decision D3.
- **The server finds the owner from the collection name**: no namespace argument or flag on any interface.
- **No confirmation prompt** (decided 2026-12-30): works in scripts.
- **Delete does not wait for or refuse during jobs** (decided 2026-12-30): a running reindex, ingest or import can add the document back.

## Edge Cases & Constraints

- Unknown collection, or another namespace's collection for a normal key: "collection not found".
- Unknown, already deleted or fully hidden (normal key) document: "document not found".
- A partly hidden document: it is listed, so a normal key can delete it. All its chunks go, including the hidden ones.
- The admin does not see hidden documents or other namespaces' documents in the list. They need the ID from elsewhere (it is a fingerprint of the file path).
- The file stays on disk: it returns when a synced file changes, on a reindex of the folder or a full re-index, or at the next sync when it was added by hand to a synced folder.
- A document sent as text, with no file, cannot be restored from disk.
- A reindex, ingest or import running on the same collection may add the document back, depending on timing.
- A document over 512 chunks that is being saved at that moment can be left partly indexed. Deleting it again fixes it.
- Another write holds the collection too long: "busy, try again later", as today.
- Deleting the last document leaves an empty collection.
- Counts, graph entries and the collection description update as they do on MCP today.

## Open Questions

None. Both earlier questions are settled in the [team plan](./11_delete_document-team-plan.md) ("Resolved in this revision").

## Future Iterations

- Delete by file path.
- A lasting "do not index this file" list.
- Let the admin list every document, hidden ones included.

## Recommendation

Build it: it is small, the delete itself already works, and REST and CLI users have no way to do it. The hardest part is the admin reach into other namespaces, because every write today checks ownership. Do not compromise on that check for normal keys: only an admin key may cross it.

---

## References

- **Team plan:** [11_delete_document-team-plan.md](./11_delete_document-team-plan.md)
