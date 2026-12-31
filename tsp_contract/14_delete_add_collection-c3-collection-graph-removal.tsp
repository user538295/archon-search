// C3 — Collection graph removal (Use Cases <-> Frameworks & Drivers): two new SearchStore operations over the store's
// own connection, so they work when [graph] is off or the GraphStore did not connect, and the one place a chunk table
// is created, which uses them. Table naming stays in graph_store.py.
// GraphStore holds its own connection and Lance session (lance_session.new_lance_session, one per connection), and it
// re-creates and writes tables that were dropped through the store's. That this works in one running process is not
// assumed: an integration test is required (delete, re-add, graph write, graph on).
namespace CollectionGraphRemovalContract;

model Removal {
  collection: string;

  // Tables dropped; 0 is a normal answer.
  dropped: integer;
}

interface SearchStore {
  // The caller holds lock_for(collection).
  // First the name's background graph work is stopped, through a hook server/app.py sets on the store
  // (MaintenanceLoop.stop_graph_work), for the community rebuild, synonym and PageRank tasks of the name in every
  // namespace: their state entries and queued rebuild keys are removed first, then the tasks are cancelled and awaited.
  // In that order, because each task's done-callback spawns a new one while its state entry says pending. Those tasks
  // have no job and no registered writer, and they re-create graph tables. No hook set: nothing to stop.
  // Then dropped, by exact table name only:
  //   _archon_graph_<any namespace>__<collection>_{nodes|edges|communities|mentions}
  //   _archon_graph_<collection>_{nodes|edges|communities|mentions}   (tables of releases without namespaces)
  // Every namespace, because the chunk table is shared by name: once it goes, any graph table of the name is left over.
  // A name that cannot have graph tables (holds "__" or ends with "_") drops nothing and is no error.
  // A store failure is raised to the caller. Callers:
  //   - delete (C1): the failure fails the delete;
  //   - the sync's drop (_drop_if_idle) and the force_overwrite drop of an import (_ensure_collection_absent), both
  //     under the lock: the failure is logged and the drop goes on;
  //   - drop_orphan_graph, below: the failure is raised to its caller.
  drop_collection_graph(collection: string): Removal;

  // The caller holds lock_for(collection). drop_collection_graph when the name has no chunk table, else nothing
  // (dropped 0). The lock keeps any writer from creating the table meanwhile, and graph data is written only after the
  // chunk table exists, so nothing a current writer wrote can go. Callers: add (C1 step 9) and ensure_collection; both
  // log a failure and go on.
  drop_orphan_graph(collection: string): Removal;

  // Existing operation, the only one that creates a chunk table (add, ingest, sync, watcher and import all reach it).
  // A table that exists is left as today, with no lock. A missing one is, under lock_for(collection):
  // drop_orphan_graph, then create (exist_ok). Graph data is written only after the chunk table exists, so whatever the
  // name's graph tables hold while it is missing belongs to an earlier collection; drop_orphan_graph's own check under
  // the lock keeps a second first-time writer from dropping what the first one wrote. Callers hold no lock of
  // the collection (the lock is not reentrant). A lock not acquired in time raises StoreBusyError, which ingest_file
  // answers as it does for the delete_document that follows.
  ensure_collection(collection: string, embedding_dim: integer, `namespace`: string): void;
}
