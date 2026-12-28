// C4 — Naming of configured folders (Use Cases, core module archon_search/sync.py, beside the manifest helpers).
// Internal logical seam. Replaces server/routes_collections.py `_all_collection_paths`, which
// is deleted. Read by the list service, by every per-collection REST route that resolves a folder, by
// POST /collections/, by GET /status, by the MCP `update_collection` tool, by the pinned names of POST /route and by
// SearchCollectionSync.build_desired (sync and watcher), and by the write check of the sync and watcher: a folder is
// written only while configured() over the live config still maps that name to that path (no config reader: written).
// Names are sticky: <db_path>/folder_names.json maps {resolved path -> name}; read on every call, never cached; a
// missing record or manifest reads as empty; an unreadable, corrupt or non-object one does too, with a warning.
namespace ConfiguredCollectionPathsContract;

model ConfiguredLists {
  pinned_collections: string[];
  collections: string[];
}

enum AddRefusal {
  // 409 "collection name already registered": the added folder's name is stored.
  name_taken,

  // 409 "the folder's collection name is not valid or is longer than 64 characters".
  name_invalid,
}

interface ConfiguredCollectionPaths {
  // {name -> resolved path} over pinned_collections followed by collections, one entry per resolved path. Each path
  // gets: its recorded name; else its name in <db_path>/sync_manifest.json (first entry in file order; the legacy
  // `archon-history` key is skipped); else the clash rule over all the paths, lengthened (more path components, then a
  // hash) until no other path holds the name. Recorded names are taken first; a recorded or manifest name another path
  // already holds is skipped. Writes nothing.
  configured(lists: ConfiguredLists, db_path: string): Record<string>;

  // The name `collection add` saves for resolved_path (in neither list yet): its name in configured() with the path
  // appended to lists.collections. Refused as name_invalid when that name is not a valid collection name, else as
  // name_taken when it is in stored_names (all namespaces). Writes nothing.
  added(lists: ConfiguredLists, db_path: string, resolved_path: string, stored_names: string[]): string | AddRefusal;

  // The only writes; atomic, and a failure is logged (WARNING), never raised.
  // remember: stores configured() and drops every path the lists no longer hold (server startup, and the installer's
  // bootstrap sync before it syncs the pinned paths).
  remember(lists: ConfiguredLists, db_path: string): void;

  // recordNames: merges {resolved path -> name} into the record and drops nothing. `collection add` calls it first
  // with the names of all current config paths (so a lost or never-written record renames none of them), then
  // computes added(), and records the new folder with the config append; one no-await block. forget: add rollback,
  // and DELETE on every exit that leaves the config entry removed, only when the config no longer holds the path.
  recordNames(db_path: string, names: Record<string>): void;

  forget(db_path: string, resolved_path: string): void;
}
