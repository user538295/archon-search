# Feature Brief: Collection info on one shared service (REST, MCP, CLI)

**Story Points:** 13 — estimated 2026-12-30 with /estimate

Slice S9 of the [interface parity roadmap](./roadmap.md). It follows the rules C1-C14 of [Brief 00](./00_service_layer_foundation_brief.md) and builds on [S8](./08_list_collections-brief.md). The roadmap line reads "S9 Collection info: converge; REST route for all-collection metadata (`get_collections_meta`)". This brief drops that route and removes the tool instead.

## Problem

An agent that asks about one collection over MCP gets a different and poorer answer than a REST or CLI user. `get_collection_meta` and the three MCP editing tools show saved counts that drift, use another name for the embedding model, and omit the folder, the status and whether the collection can be searched. `get_collection_meta` also reports "not found" for a configured folder that was never synced. A second tool, `get_collections_meta`, repeats the collection list in the old format.

## Goal

REST, MCP and the CLI describe one collection with the same fields and values, from one code path. There is one way to list all collections: the S8 list.

## Users & Context

Agents on MCP checking a collection before they search it, or reading the answer after they edit it. Operators running `collection info` to find out why a collection does not answer.

## Core Flow

1. The caller lists collections and picks a name.
2. They ask for its details (REST `GET /collections/{name}`, MCP `get_collection_meta` or `archon-search collection info`).
3. They get the list entry's fields plus the detail fields, with live counts.
4. An agent that edits the collection (`update_collection`, `set_collection_description`, `clear_collection_description`) gets the same format back.

## In Scope

- One shared implementation of the single-collection details in the service layer for REST and MCP; the CLI stays an HTTP client of REST.
- MCP `get_collection_meta` returns every field of REST `GET /collections/{name}`.
- MCP `update_collection`, `set_collection_description` and `clear_collection_description` answer in that same format.
- Removal of the MCP tool `get_collections_meta`, and of the router's unusable fallback that calls it.
- CLI `collection info` gains `--json`, and shows the folder path, the status, whether the collection is searchable, the last description time and the two access-rule counts. It sends the name safely and prints clean one-line errors.
- `BREAKING.md`, a new ADR that supersedes ADR 07 item 4, ADR 04 item 1's fetch step and ADR 19's rule that MCP schemas label the description, API docs, README, tool counts, tests, parity registry and the roadmap line.

## Out of Scope

- A REST route for all-collection metadata: the S8 list already answers that question.
- The description's numeric summary (`description_embedding`) on any interface: no working caller needs it from outside the server.
- What the editing tools accept and when they refuse: only their answer format changes.
- `default_ttl_seconds` on MCP `update_collection` and a CLI command to edit a collection: slice S13.
- `GET /status` wording: slice S25.
- OpenAI shim `/v1/models`: waived protocol adapter.

## Key Decisions

- **No second "all collections" call** (decided 2026-12-30): remove `get_collections_meta` instead of adding its REST twin. The server already picks collections for a query (`route`), and the tool never returned the main data a caller would need to do that itself (`centroid`).
- **The editing tools change in this slice** (decided 2026-12-30): otherwise reading and editing one collection would give different names and counts, and no planned slice covers the description tools. Agents get one breaking change, not two.
- **REST is the reference**: REST `GET /collections/{name}` does not change on the wire. MCP's `embedding_model` becomes `active_embedding_model`, as in S8.
- **Each MCP editing tool answers what the matching REST call answers**, including the description status it reports.
- **Live counts everywhere**: same reason and same cost as S8, here for one collection at a time.
- **`BREAKING.md` must cover outside callers of `get_collections_meta`** (none was confirmed; the owner chose removal): the entry names `list_collections` as the replacement and states that the numeric summary has no replacement.

## Edge Cases & Constraints

- Configured folder never synced, default namespace: `get_collection_meta` returns it with `searchable` false and counts 0 (today: "not found").
- Collection of another namespace, or a configured folder seen from a non-default namespace: "not found", as REST does.
- Invalid or over-long name: "not found". Exception (decided 2026-12-30): a configured folder in the default namespace is returned even with such a name, as REST does.
- Collection data cannot be read: MCP answers the shared `metadata_store_error` code, not a generic internal error.
- A count fails to load: it shows 0, as REST does. A successful edit still reports success.
- A call to `get_collections_meta` after this slice gets MCP's unknown-tool error.
- MCP now shows agents every REST detail field, including `path`, `namespace`, the ACL counts, `needs_reindex` and `reindex_job_id`; any REST key already sees them.
- `collection info` keeps removing terminal control characters from text the server returns.

## Open Questions

None.

## Future Iterations

- None identified.

## Recommendation

Build it now: it finishes what S8 started and removes more surface than it adds. The hardest part is moving the details builder out of the REST route so MCP can share it without changing the REST answer. Do not compromise on one builder for all four MCP tools and REST.

---

## References

- **Team plan:** [09_collection_info-team-plan.md](./09_collection_info-team-plan.md)
