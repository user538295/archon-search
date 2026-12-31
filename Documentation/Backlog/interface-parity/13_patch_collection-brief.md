# Feature Brief: S13 Change a collection's settings on REST, MCP and CLI

**Story Points:** 5 — estimated 2026-12-31 with /estimate

## Problem

A user or agent cannot reliably change a collection's search model or default expiry: the CLI cannot, MCP cannot set the expiry, REST accepts a model switch that reindex can never finish, and a collection that shows in the list can answer "not found".

## Goal

REST, MCP and the CLI apply the same rules to the same change. A collection the caller can see is never reported as missing, and no accepted change is impossible to finish.

## Users & Context

Operators on the CLI and agents on MCP, when they want new content to expire by default or want to move a collection to another search model.

## Core Flow

1. The user names a collection and gives a new model, a default expiry, the removal of that default, or a model together with one of the two.
2. The system checks the request and either applies all of it or none of it.
3. The answer shows the collection's details with the new values.
4. When the model change needs a reindex, the CLI names the command to run next (`collection reindex <name>`).

## In Scope

- One shared implementation in the service layer, used by REST, MCP and the CLI (roadmap principle 1, [Brief 00](./00_service_layer_foundation_brief.md)).
- MCP `update_collection` gains `default_ttl_seconds`; `embedding_model` becomes optional.
- New CLI command `archon-search collection update <name> [--model <model>] [--default-ttl <seconds> | --no-default-ttl]`.
- REST `PATCH /collections/{name}` moves onto the shared implementation.
- Every interface refuses a model whose vector size differs from the stored vectors.
- Patch, pending migrations (`GET .../migrations/pending`), `POST .../migrate` and `POST .../reindex-metadata` stop answering "not found" for a visible collection that is not in the config file (roadmap D12). The existing CLI commands `collection migrate` and `collection reindex-metadata` get the same behaviour.
- `BREAKING.md` entries, user documentation and removal of the S13 parity waiver.

## Out of Scope

- MCP tools for migrate and reindex-metadata: they are roadmap steps S18 and S19.
- Reindex that rebuilds a collection at a new vector size: much larger work with its own risks.
- Changing the description: it already has its own commands and tools.
- Changing the expiry of content that is already stored: the default applies to new content only.
- Admin-only rules: any key can still change collections in its own namespace.

## Key Decisions

- **Refuse a model with another vector size at once** on REST, MCP and CLI: reindex fails on it, so an accepted switch stays pending for ever. This reverses the REST behaviour set on 2026-08-08 (`5f760c60`) (roadmap D13).
- **A collection with no source folder accepts a default expiry and refuses a model change**, and the message gives that reason. Such a collection comes, for example, from a single-file ingest. A reindex has no folder to read, so the switch could never finish.
- **A visible collection never answers "not found"** for these operations. A name the caller cannot see still does, so other namespaces stay hidden.
- **A configured folder with nothing indexed accepts the expiry**: the settings record is created at once, so the first files already get the expiry.
- **One CLI command** instead of three: it matches the single operation of REST and MCP.
- **MCP follows REST**: an omitted value is kept and `null` removes the default expiry.

## Edge Cases & Constraints

- One call with a refused model and a valid expiry: nothing is saved.
- A reindex is running: an expiry change is accepted; a model change is refused as a conflict.
- Setting the current model again changes nothing, or cancels a pending switch. This is allowed for every visible collection, also one with a switch that is already stuck, except that no switch is cancelled while a reindex runs or is cancelling.
- A collection with no source folder and no stored content still refuses a model change.
- A collection whose documents were all deleted keeps its old vector size, so a model of another size is still refused.
- A configured folder with nothing indexed: a model change takes effect at once, pending migrations is empty, and migrate and reindex-metadata report that there is nothing to do.
- A new default expiry applies to content added after the change. A later reindex reads the files again, so they get the collection's current default.
- `--default-ttl` and `--no-default-ttl` together, or `collection update` with no option, is a usage error.
- The expiry range stays 1 to 2147483647 seconds, the same on all interfaces.

## Behaviour changes

- REST refuses a model with another vector size; it was accepted as pending.
- A collection with no source folder refuses a model change; it was accepted.
- "Current model" is the one in effect (the global default when none is pinned). A pending model that can never be reindexed is refused when asked again.
- While a reindex runs or is cancelling, only a change of the model state conflicts, a cancel included.
- A model switch that would happen at once is refused as busy while the collection is being written.
- Folder sync embeds with the model on the settings record, also before anything is stored; when that model cannot be loaded, the folder is skipped with an error instead of using the default model.
- REST refuses `true` as an expiry (it was saved as one second); unreadable collection data answers 503, not 500.
- MCP: `embedding_model` is optional, a call with neither setting changes nothing, and the busy and unreadable-data errors have the shared texts.
- Reindex-metadata without stored content ends done with zero counts; it failed or answered "not found". While the server is not ready it answers 503 first.
- Migrate, now reachable for any visible collection, applies its column additions across the whole store.

## Open Questions

None. All four earlier questions are settled in the [team plan](./13_patch_collection-team-plan.md) ("Resolved in this revision").

## Future Iterations

- Reindex that rebuilds a collection at a new vector size.
- Reindex that keeps per-request expiry and scopes: its own item, [Re-reading a file keeps its tags and expiry date](../2026-12-31-020-reread-loses-scopes-and-expiry-brief.md).

## Recommendation

Build it now: it closes a parity gap and removes two ways to get stuck. The hardest part is the changed visibility rule, because it must not reveal another namespace's collections. All three interfaces must take the rules from one place.

## References

- **Team plan:** [13_patch_collection-team-plan.md](./13_patch_collection-team-plan.md)
- **Roadmap:** [roadmap.md](./roadmap.md), slice S13, decisions D12 and D13.
