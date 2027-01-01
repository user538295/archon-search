// C3 — Model switch (Use Cases <-> Frameworks & Drivers), slice S17: one store module that SearchStore owns. LanceDB OSS cannot rename a table and cannot commit chunk table and row together, so the switch replaces the vectors of the live table in one commit behind a version tag. Probe results are in the plan.
namespace ModelSwitchStoreContract;

model ChunkText {
  chunk_id: string;
  text: string;
}

// One per distinct chunk_id (rows that share an id get one vector).
model ChunkVector {
  chunk_id: string;
  vector: float32[];
}

// Applied to the row as read under the switch lock, so edits made during the rebuild survive: the target becomes the active model with the new centroid and centroid sum, and the mutation count is reset (an old-model sum would feed the next incremental update); pending model, reindex pointer and any description vector are cleared.
model Promotion {
  job_id: string;
  target_model: string;
  centroid: float32[] | null;
  centroid_sum: float64[] | null;
}

interface ModelSwitchStore {
  // In memory. While marked, every operation that adds, changes or removes chunks of the collection, or registers a writer, is refused at once as store busy; metadata-only edits and reads work. In-place migration touches every table, so it is refused while any collection is marked or quarantined.
  markRebuilding(collection: string): void;

  clearRebuilding(collection: string): void;

  // Admission check, true while the collection is marked or quarantined, for the callers that create a job before they write (POST /ingest, a writing metadata refresh, the failed-ingest retry): asked under the collection lock they take, before the job is created, so no job admitted beside the mark can embed with the old model.
  refusesWrites(collection: string): boolean;

  // Saved texts, one batch per call until empty.
  readChunkTexts(collection: string, `namespace`: string): ChunkText[];

  // Waits for the collection lock without a time limit. Tag the version, replace the vectors in one commit (every row must be updated), apply the promotion, drop the tag, refresh full text. With no chunks there is only the promotion. A failure after the tag is handled by settle. Returns whether the new model is in use.
  switchModel(collection: string, vectors: ChunkVector[], promotion: Promotion): boolean;

  // For a tagged table: the row still points to the tag's job and the table moved past the tagged version -> restore it; otherwise keep the current one. Then drop the tag. Failure quarantines the collection.
  settle(collection: string): void;

  // Server startup only (never installer or eval), right after connect and before the startup migrations and any request: settle every collection whose row has a reindex pointer.
  settleInterruptedSwitches(): void;

  // Quarantine: chunk reads and every write, metadata included, are refused as store busy, so the pointer and tag stay; other collections are served and routed search leaves it out. Deleting the collection lifts it; so does a successful settle at the next start.
  isQuarantined(collection: string): boolean;

  // Every reader that pairs stored vectors with the row's model (search, explain, export) runs its read through this: it waits out a running switch and reads again if one ran meanwhile. The wrapped read spans the row read, the query embedding and the last chunk read, so a repeat embeds with the new model. A centroid recompute drops its result if a switch ran since its scan.
  readConsistent(collection: string, read: RowAndChunks): RowAndChunks;

  // The existing guarded description write also takes the model its vector was computed with, and writes no vector when the row's model differs.
  writeDescription(collection: string, `namespace`: string, fields: DescriptionFields, guard: string, vector_model: string): void;

  // Existing version pruning first drops switch tags of collections that are neither marked nor quarantined, so a leftover tag cannot pin disk.
  pruneVersions(): void;
}

model RowAndChunks {}

model DescriptionFields {}
