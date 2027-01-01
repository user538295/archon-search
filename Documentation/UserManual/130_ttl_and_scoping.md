**Purpose**: Guide for TTL (Time-To-Live) expiry and per-chunk scoping.
**Audience**: Operators and developers running archon-search with session memory or multi-agent corpora.
**Status**: Stable
**Last reviewed**: 2027-01-01

# TTL and Scoping

archon-search supports optional `expires_at` timestamps and `scopes` tags on ingested chunks. Two use cases drive this:

- **TTL** — session or scratch data that should auto-prune after a set lifetime.
- **Scoping** — multi-agent or multi-user corpora where a single collection holds content filtered by caller identity.

Both are opt-in per ingest (or per collection default), and both require a one-time schema migration on each existing collection before use.

## Prerequisites: schema migration

TTL and scoping add two columns to the chunk table and one to the collection-metadata table. The metadata column (`default_ttl_seconds`) is added at every server start; the chunk-table columns (`expires_at`, `scopes`) are **not** applied automatically at server startup — you must run the in-place migration for each collection after upgrading. This is the same `POST /collections/{name}/migrate` flow described in the migration guide; see [../MigrationGuide/05_data_migration.md](../MigrationGuide/05_data_migration.md) for the full upgrade procedure, backup guidance, and rollback notes.

```bash
# Migrate a collection:
curl -s -X POST http://localhost:8765/collections/<name>/migrate \
  -H "Authorization: Bearer <your-api-key>" \
  -H "Content-Type: application/json" \
  -d '{"backup_confirmed": false}'

# Verify — should return {"pending": []} after migration:
curl -s http://localhost:8765/collections/<name>/migrations/pending \
  -H "Authorization: Bearer <your-api-key>"

# Check how many collections are behind the current schema:
curl -s http://localhost:8765/status \
  -H "Authorization: Bearer <your-api-key>" | python3 -m json.tool | grep collections_schema_behind
```

Until a collection is migrated, TTL data is silently omitted at ingest time (the store detects the missing columns and skips them). **Do not send `scope_filter` against an un-migrated collection** — the store would build a SQL predicate referencing the missing `scopes` column and error out. Migrate every collection before using either feature.

## Setting a TTL on ingested chunks

The CLI sets both on any ingest, files and prepared text alike: `archon-search ingest --path ./docs --collection docs --ttl 86400 --scope team-a --scope team-b` (`--scope` is repeatable). The server checks the values and refuses with the same text on REST, MCP and CLI.

TTL precedence: **per-request `chunk_ttl_seconds`** > **collection `default_ttl_seconds`** > **null (no expiry)**. This is for an ingest you ask for; a re-read keeps the file's values (see [What a re-read keeps](#what-a-re-read-keeps)).

### Per-request TTL (REST)

`chunk_ttl_seconds` is accepted by `POST /ingest` and validated to a positive integer range (see `routes_jobs.py`).

```bash
curl -s -X POST http://localhost:8765/ingest \
  -H "Authorization: Bearer <your-api-key>" \
  -H "Content-Type: application/json" \
  -d '{
    "collection": "my-collection",
    "path": "/path/to/file.md",
    "chunk_ttl_seconds": 3600
  }'
# chunks expire 1 hour from ingest time
```

### Collection default TTL

Set (or clear) a collection-wide default with `archon-search collection update`, the MCP `update_collection` tool or `PATCH /collections/{name}` (1 to 2147483647 seconds; any collection you can see, a configured folder with nothing indexed included):

```bash
# Set a 24-hour default TTL (forward-only: existing chunks unchanged); remove it again
archon-search collection update my-collection --default-ttl 86400
archon-search collection update my-collection --no-default-ttl

# The same over MCP: update_collection(collection_name="my-collection", default_ttl_seconds=86400)
# (send null to remove it, leave it out to keep it)

# The same over REST
curl -s -X PATCH http://localhost:8765/collections/my-collection \
  -H "Authorization: Bearer <your-api-key>" \
  -H "Content-Type: application/json" \
  -d '{"default_ttl_seconds": 86400}'

# Clear the default TTL (explicit null)
curl -s -X PATCH http://localhost:8765/collections/my-collection \
  -H "Authorization: Bearer <your-api-key>" \
  -H "Content-Type: application/json" \
  -d '{"default_ttl_seconds": null}'
```

**Forward-only**: changing `default_ttl_seconds` does not retroactively update existing chunks. Only chunks ingested after the change pick up the new default, and a reindex, sync or watcher read of a file the server already knows is not such a change (see below).

### Viewing upcoming expirations

You can list the files of a collection that are **overdue** (past their expiry date and not yet removed) or expire within a window, soonest first. The same list is available on all three interfaces:

```bash
# CLI:
archon-search document expiring my-collection                      # next 24 hours, plus overdue files
archon-search document expiring my-collection --within-hours 168   # next 7 days
archon-search document expiring my-collection --cursor <marker>    # the value on the "Next page:" line

# REST:
curl -s "http://localhost:8765/collections/my-collection/expiring?within_hours=24" \
  -H "Authorization: Bearer <your-api-key>" | python3 -m json.tool
```

Over MCP the tool is `list_expiring_documents(collection, within_hours, limit, cursor)`.

- **One row per file**: its path, document ID, earliest expiry date, how many of its chunks expire ("N of M": overdue or within the window, out of all) and whether it is overdue. Files without an expiry date never appear.
- **Window**: `within_hours` is 1 to 8760 (one hour to one year) and optional; the default is 24. Overdue files are listed whatever the window. The answer names the window it used.
- **Pages**: `limit` is 1 to 200, default 50; `total` counts all matching files. A next page keeps the window of the marker, so leave `within_hours` out; a different value is an error.
- **Access rules**: files and chunks your key may not see are neither listed nor counted. Cleanup removes them all the same.
- **Not the same as `expired_chunk_count`**: that number in `GET /status` counts overdue *chunks* in all collections, without access rules, so it does not add up to this list.

An overdue file stays listed, and its content still turns up in search, until cleanup removes it (see below). A collection that has not been migrated to expiry support answers with an empty list. A very large collection can take longer than the CLI's 5-second timeout.

## What a re-read keeps

A **re-read** is a read you did not ask to change anything: a reindex, a folder sync (also the rebuild after a chunk size or embedding model change) and the watcher. It keeps what you chose:

- The file keeps its tags and expiry date, also when you edited it.
- A file without an expiry date stays without one, whatever the collection's default is now.
- A file that cleanup removed stays removed until you edit it or ingest it. An edited file comes back with its old tags and a new default expiry (none when the collection has no default). A new modification time counts as an edit, even with the same content.
- A file the server has never read gets the collection's default expiry and no tags.

An **ingest you ask for** (`POST /ingest`, the MCP ingest tools, `archon-search ingest`, adding a folder, the retry of a failed ingest) decides both from its request: without `chunk_scopes` the old tags are removed, and without `chunk_ttl_seconds` the collection's default applies. That is how you change or clear a file's tags or date.

Limits: if the server crashes while a file is being rewritten, that file's tags and date can be lost. Deleting the document or the file, or removing the collection, also drops what was remembered. An export does not carry the values remembered for removed files, so an imported collection can read such a file again.

## Automatic pruning (maintenance loop)

Expired chunks are removed by the in-process maintenance loop, gated on `[maintenance] prune_expired_chunks` (default `true`). Enable the loop by giving it a run interval:

```toml
[maintenance]
interval_hours = 24
prune_expired_chunks = true
```

Restart the server after config changes. To force an immediate pass without waiting for the interval:

```bash
# Trigger an immediate maintenance pass (pruning runs in-process):
curl -s -X POST http://localhost:8765/maintenance/trigger \
  -H "Authorization: Bearer <your-api-key>"

# Check results in /status:
curl -s http://localhost:8765/status \
  -H "Authorization: Bearer <your-api-key>" | python3 -c "
import json, sys
s = json.load(sys.stdin)
m = s.get('maintenance', {})
print('expired_chunk_count:', m.get('expired_chunk_count'))
print('last_expired_pruned_at:', m.get('last_expired_pruned_at'))
"
```

`expired_chunk_count` is the **live point-in-time** count of chunks past their expiry — not the delta from the last prune run. For the full maintenance-loop surface (FTS optimize, orphan cleanup, graph GC, failed-ingest retry), see [../OperatorGuide/50_maintenance_and_jobs.md](../OperatorGuide/50_maintenance_and_jobs.md).

## Scoping chunks for multi-agent corpora

### Ingesting with scopes (REST)

`chunk_scopes` is accepted by `POST /ingest` and validated for list size and per-item length:

```bash
curl -s -X POST http://localhost:8765/ingest \
  -H "Authorization: Bearer <your-api-key>" \
  -H "Content-Type: application/json" \
  -d '{
    "collection": "shared-corpus",
    "path": "/data/session-alice.md",
    "chunk_scopes": ["user:alice", "session:2024-01-15"]
  }'
```

- `chunk_scopes=[]` is normalized to `null` (unscoped / shared). An explicit empty list is the same as omitting the field.
- Chunks ingested without `chunk_scopes` have `scopes=null` — they are always visible to any `scope_filter`.

### Searching with a scope filter

`scope_filter` is a `POST /search`, `POST /search-with-context` and `POST /explain` parameter. Two forms are valid: an exact scope, or a single trailing-`*` wildcard with a non-empty prefix. Exact scopes are pushed into the SQL predicate; trailing-`*` wildcards are post-filtered Python-side on the top-k set.

```bash
# Exact match: only chunks with exactly "user:alice" in scopes
curl -s -X POST http://localhost:8765/search \
  -H "Authorization: Bearer <your-api-key>" \
  -H "Content-Type: application/json" \
  -d '{
    "collection": "shared-corpus",
    "query": "session notes",
    "scope_filter": "user:alice"
  }'

# Wildcard: chunks with "user:alice", "user:alice:thread-1", etc.
curl -s -X POST http://localhost:8765/search \
  -H "Authorization: Bearer <your-api-key>" \
  -H "Content-Type: application/json" \
  -d '{
    "collection": "shared-corpus",
    "query": "session notes",
    "scope_filter": "user:alice*"
  }'
```

**Unscoped chunks always pass through**: chunks with `scopes=null` are returned alongside scope-matching chunks for any `scope_filter`, letting shared/public content coexist with user-specific content in one collection.

### Invalid `scope_filter` patterns → 400

The validator (`services/validators.py`) rejects these with HTTP 400 (`code: invalid_scope_filter`):

| Pattern | Why it fails |
|---|---|
| `""` (empty) | must not be empty |
| `"*"` (bare wildcard) | needs a non-empty prefix |
| `"user:*alice"` (mid-string `*`) | `*` allowed only at the end |
| `"user:**"` (double wildcard) | only one `*` permitted |

### `scope_filter` + `graph_mode` → 422

`scope_filter` is mutually exclusive with any `graph_mode` value — the graph search paths bypass the scope predicate. Sending both returns HTTP 422 (`"scope_filter is not supported with graph_mode"`). Use `scope_filter` without a graph mode, or run a graph query without a scope filter. See [60_searching.md](60_searching.md) and [65_graph_search.md](65_graph_search.md) for the search surface.

## MCP tool surface

The same TTL and scoping parameters are available via the MCP endpoint; parameter names match REST exactly:

- `ingest_file` / `ingest_directory` / `ingest_documents` accept `chunk_ttl_seconds: int | null` and `chunk_scopes: list[str] | null`.
- `search` / `search_with_context` / `explain` accept `scope_filter: str | null`.

All validation rules (TTL range, scope list size/length, `scope_filter` syntax, `scope_filter` + `graph_mode` incompatibility) apply identically. MCP errors use the `{"error": "...", "code": "..."}` shape instead of HTTP status codes. See [../Architecture/600_api_reference_or_public_interface.md](../Architecture/600_api_reference_or_public_interface.md) for the full MCP parameter table.

## Known limitations

- **Removed files are not re-added**: a file that cleanup removed stays out of a reindex, sync and the watcher. To restore it, edit or `touch` it, or ingest it via `POST /ingest`. To keep folder content for longer, give it a longer TTL.
- **Files first read by the watcher or sync have no tags**: a new file gets the collection's `default_ttl_seconds` and no scopes. To tag it, ingest it yourself with `chunk_scopes`; later re-reads keep the tags.
- **`PATCH default_ttl_seconds` is forward-only**: it never retroactively updates existing chunks.
- **`scope_filter` + `graph_mode` is unsupported** (422). Use scope filtering without graph modes.
- **Pruned chunks are permanent**: TTL chunks are intentionally ephemeral. Once pruned they are gone unless the source file is edited or ingested again.

## Related documents

- [00_index.md](00_index.md) — User Manual table of contents
- [50_ingestion_and_collections.md](50_ingestion_and_collections.md) — ingesting files and managing collections
- [55_chunk_metadata_and_enrichment.md](55_chunk_metadata_and_enrichment.md) — per-chunk metadata and enrichment
- [60_searching.md](60_searching.md) — search parameters, filters, and results
- [65_graph_search.md](65_graph_search.md) — graph search modes (mutually exclusive with `scope_filter`)
- [../OperatorGuide/50_maintenance_and_jobs.md](../OperatorGuide/50_maintenance_and_jobs.md) — maintenance loop and TTL pruning
- [../MigrationGuide/05_data_migration.md](../MigrationGuide/05_data_migration.md) — schema migration procedure
