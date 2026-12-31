# Feature Brief: S14 and S15 Delete and add a collection on REST, MCP and CLI

**Story Points:** 20 — estimated 2026-12-31 with /estimate

## Problem

An agent cannot add or delete a collection, and when someone adds or deletes one through REST or the CLI, leftovers and delays follow: graph data survives a delete, a new folder is not watched until a restart, and any key can remove a folder that only an admin can set up.

## Goal

REST, MCP and the CLI add and delete collections by the same rules. A delete leaves nothing of the collection in the index, an added folder is kept up to date at once, and only an admin changes the server's list of folders.

## Users & Context

Operators on the CLI and agents on MCP. An operator adds a folder that the server must keep indexed. An operator or agent removes a collection that is no longer needed, including one the agent made by loading files.

## Core Flow

Add:

1. An admin names a folder on the server and, optionally, a search model.
2. The system checks the request and refuses it before anything changes, or records the folder and starts indexing.
3. The answer is a job ticket at once. The caller follows it with `get_job`, `jobs show` or `GET /jobs/{id}`.
4. The new folder is watched for changes from that moment, when watching is on.

Delete:

1. The user names a collection.
2. The system checks that the caller sees it, has the right to delete it, and that nothing is writing to it.
3. The collection leaves the index, with its graph data, and leaves the server's folder list if it was there. The files on disk stay.
4. The answer confirms the deletion.

## In Scope

- One shared implementation in the service layer for add and delete, used by REST, MCP and the CLI (roadmap principle 1, [Brief 00](./00_service_layer_foundation_brief.md)).
- New MCP tools `add_collection` (admin) and `delete_collection`, the second marked as destructive like `delete_document`.
- Deleting a collection that is in the server's folder list needs an admin key.
- Delete removes the collection's graph data.
- A newly added folder is watched at once, and a deleted one stops being watched.
- CLI: `collection add --model`, `--json` on `collection add` and `collection remove`, names with special characters work in `collection remove`, and a refusal prints the server's reason.
- `BREAKING.md` entries, user documentation and removal of the S14 and S15 parity waivers.

## Out of Scope

- Deleting source files from disk: the product manages an index, not the user's files.
- An admin deleting another namespace's collection: roadmap D11 limits that reach to single documents.
- Choosing the collection name on add: the name comes from the folder, as today.
- A confirmation step on MCP: an agent would simply repeat the name, so it protects nothing.
- Ingest on MCP and CLI beyond adding a folder: it is roadmap step S16.
- Restoring a deleted collection: backups already cover recovery.

## Key Decisions

- **Admin key to delete a listed folder, any key for the rest** (owner, 2026-12-31): adding to the list already needs admin, so removing from it does too. Agents can still delete collections they made by loading files.
- **MCP add answers with a job ticket** (owner, 2026-12-31): it matches REST and large folders do not time out. It differs on purpose from MCP ingest, which waits (roadmap D1).
- **Visibility is checked before the admin right**: a name the caller cannot see answers "not found", so other namespaces stay hidden.
- **One rule in the service** (roadmap D8): REST, MCP and the CLI cannot differ on who may delete.
- **MCP follows REST** for checks, refusals and error texts.
- **A configured folder's name is kept from other namespaces** (owner, 2026-12-31): ingest on REST and MCP refuses a non-`default` key a new collection under that name, so nobody else can claim the collection the folder will be indexed into.

## Edge Cases & Constraints

- A non-admin key deletes a visible listed folder: refused with the shared admin-only error, and nothing changes. This also covers a listed folder with nothing indexed yet.
- A folder that is only in the pinned list: delete is refused as today, for every key.
- A job or another write is using the collection: delete is refused as busy, and the caller retries later.
- A delete fails part way: the answer says that it failed, and the same delete again finishes the work.
- A new collection starts with no graph data, also when an earlier release left some behind under the same name.
- Add of a relative path, an unsafe path, a path already listed or a taken name: refused before anything changes.
- Add while the server already runs its maximum number of ingests: refused as busy, and nothing changes.
- Indexing fails after add answered: the job shows the failure, and the collection stays listed so a sync can retry.
- The added collection belongs to the namespace of the admin key that added it, as today.
- Watching turned off in the settings: add and delete work, and nothing is watched.

## Behaviour changes

- REST and CLI: a non-admin key can no longer delete a collection that is in the server's folder list (403). The built-in default key is an admin key.
- Delete also removes graph data.
- Added folders are watched without a restart.
- `POST /collections/` answers a busy collection with the same text and code as the other write routes.
- A non-`default` key can no longer create a collection by ingest (REST, MCP) or import under the name of a listed or pinned folder; the answer is that the name is not available to its namespace.

## Open Questions

None. The planning questions are answered in the team plan, section "Open questions".

## Future Iterations

- A way to take a folder off the server's list and keep its indexed content.
- An admin delete across namespaces.

## Recommendation

Build it now: it closes the last parity gap in the collection features and removes two silent surprises. The hardest part is watching folders while the server runs. The admin rule must live in one place, or MCP and REST will drift.

## References

- **Team plan:** [14_delete_add_collection-team-plan.md](./14_delete_add_collection-team-plan.md)
- **Roadmap:** [roadmap.md](./roadmap.md), slices S14 and S15, decision D14.
