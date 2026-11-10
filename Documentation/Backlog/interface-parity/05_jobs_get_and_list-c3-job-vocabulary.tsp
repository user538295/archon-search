// C3 — The job vocabulary: kinds, statuses, sources and the kind-to-class table, in one home next to the job model (Entities <-> Use Cases, adapters).
// Home: archon_search/jobs/model.py (beside _job_type and job_to_dict). One table maps each job class to its job_type string; _job_type is derived from it and the kind filter map is its reverse, so the two cannot drift and a new job class cannot be forgotten.
// archon_search/server/routes_jobs.py loses _KIND_TYPE_MAP. The persistence chains in jobs/store.py (_load and the save loop) stay as they are (persistence, not this slice's seam) and are pinned to the same table by a guard test.
namespace JobVocabularyContract;

// job_type strings the response carries and the kind filter accepts. Ten today; the first eight are the filter's whole set before this slice.
enum JobType {
  ingest,
  reindex,
  delete,
  `export`,
  `import`,
  migration,
  community_rebuild,
  sync,
  metadata_reindex,
  description,
}

// JobStatus values (types.py JobStatus, uppercase on the wire). QUEUED and CANCELLING are part of the allowed-values message.
enum JobStatusValue {
  PENDING,
  QUEUED,
  RUNNING,
  DONE,
  FAILED,
  FAILED_EXPIRED,
  CANCELLED,
  CANCELLING,
}

// Source values (types.py IngestJob.source Literal, the _VALID_INGEST_SOURCES set, made public). Export, import and migration jobs narrow it to user or backup; the filter accepts all three.
enum JobSource {
  user,
  backup,
  maintenance,
}

model KindMapEntry {
  jobType: JobType;
  // The exact class: ingest maps to the plain IngestJob only, never to its subclasses.
  jobClass: string;
}

// Rules the guard tests pin:
//   - every IngestJob subclass in types.py appears in the table exactly once, and the table has no other class;
//   - _job_type(job) equals the table entry of type(job), with "ingest" for the base class;
//   - the set of job_type strings equals the one the store's load chain and save loop recognise;
//   - the response field `kind` (JobKind / MigrationKind, set for migration, sync and metadata_reindex jobs only) is a different thing from the job_type the kind filter matches; tool descriptions and docs say so.
model JobVocabularyRules {
  rules: string[];
}
