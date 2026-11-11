// C3 — The job vocabulary: kinds, statuses, sources and the kind-to-class table (Entities <-> Use Cases, adapters).
// Home: archon_search/jobs/model.py (beside _job_type and job_to_dict) holds the class-to-kind table and the allowed-value tuples for kind, status and source. One table maps each job class to its job_type string; _job_type is derived from it and the kind filter map is its reverse, so the two cannot drift and a new job class cannot be forgotten. Statuses derive from types.py JobStatus; sources from types.py VALID_INGEST_SOURCES. The only change to types.py: the private _VALID_INGEST_SOURCES becomes public and model.py imports it.
// Names in model.py (UPPER_CASE, as the module's neighbours): JOB_CLASS_KINDS, the class-to-kind table, an ordered tuple of (class, kind string) pairs in today's _job_type order: MigrationJob migration, ExportJob export, ImportJob import, ReindexJob reindex, DeleteJob delete, CommunityRebuildJob community_rebuild, SyncJob sync, MetadataReindexJob metadata_reindex, DescriptionJob description, and last the base IngestJob ingest. KIND_FILTER_CLASSES, the kind filter map, {kind: class} built from the table (exact class). JOB_KINDS, the allowed kind values in the order of the C2 message (the JobType enum order below), written once and pinned equal to the table's kinds by the guard test. JOB_STATUSES, tuple(status.value for status in JobStatus). JOB_SOURCES, VALID_INGEST_SOURCES in the message order user, backup, maintenance (the guard test asserts set(JOB_SOURCES) == VALID_INGEST_SOURCES, so a source missing from that order fails a test, never an import: model.py is imported by store.py, mcp.py, six route modules, ingest_path_policy.py and backup_loop.py, so it raises nothing at import time). JOB_KINDS is the display order (the JobType enum order below) and JOB_CLASS_KINDS is the _job_type order; they differ, and the guard test asserts set-equality between JOB_KINDS and the table's kinds. The C2 allowed-values texts are built from JOB_KINDS, JOB_STATUSES and JOB_SOURCES and pinned to them by a test. model.py's module docstring (line 1: "re-exports from types plus the default store path") and its __all__ (IngestJob, JobStatus, get_jobs_file, job_to_dict today) are updated to cover the vocabulary and export JOB_CLASS_KINDS, KIND_FILTER_CLASSES, JOB_KINDS, JOB_STATUSES and JOB_SOURCES.
// _job_type lookup rule (a plain function over the table, so the implementer invents nothing): return the kind of the first table entry, in the table's order, whose class the job is an isinstance instance of; the base IngestJob entry is last, so a plain ingest job, a subclass the table does not name and a sub-subclass of a table class get the kind of their nearest listed ancestor in that order, else "ingest". This is today's ordered isinstance chain with the same order. The kind filter stays exact-class: type(job) is the table class (KIND_FILTER_CLASSES), as _KIND_TYPE_MAP did.
// Of today's four class-to-string chains only two are isinstance chains: _job_type (model.py) and the save loop in jobs/store.py (the job_type written to the file). The store's load chain compares the persisted job_type STRINGS (if/elif on "export", "import", ...) to pick the class to build. archon_search/server/routes_jobs.py loses _KIND_TYPE_MAP (the fourth, a dict). The table replaces _KIND_TYPE_MAP and _job_type; the load chain and the save loop stay as they are (persistence, not this slice's seam) and are pinned to the same table by a guard test.
namespace JobVocabularyContract;

// job_type strings the response carries and the kind filter accepts. Ten today. Before this slice the filter map (_KIND_TYPE_MAP) held eight: ingest, reindex, delete, export, import, migration, sync, description; community_rebuild and metadata_reindex are the two kinds that become filterable. The order below is the display order of the C2 allowed-values message, not the _job_type order of the table.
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

// Source values (types.py IngestJob.source Literal; the VALID_INGEST_SOURCES set, made public from _VALID_INGEST_SOURCES). Export, import and migration jobs narrow it to user or backup; the filter accepts all three.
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
//   - every IngestJob subclass in types.py appears in the table exactly once, and the table has no other class; the classes are enumerated with the existing helper _archon_job_kinds in tests/test_job_store.py (line 1050: IngestJob and every subclass at any depth defined in an archon_search module; kinds defined by tests are left out), not with plain IngestJob.__subclasses__(), which depends on the test classes defined so far;
//   - _job_type(job) equals the table entry of type(job) for every table class, with "ingest" for the base class, and a characterization test written before the derivation pins today's answer for a sub-subclass and an unknown IngestJob subclass (the lookup rule above keeps both answers);
//   - the set of job_type strings equals the one the store's load chain and save loop recognise, and the members of the store's three keyed sets, _INGEST_FAMILY_JOB_TYPES (store.py line 58), _NOT_STARTED_ON_LOAD_JOB_TYPES (line 73) and _NEVER_SCHEDULED_ON_LOAD_JOB_TYPES (line 79), are in the table;
//   - set(JOB_KINDS) equals the table's kinds, set(JOB_SOURCES) equals VALID_INGEST_SOURCES, and a missing table entry is a failing test, never an import-time error;
//   - the response field `kind` (JobKind / MigrationKind, set for migration, sync and metadata_reindex jobs only) is a different thing from the job_type the kind filter matches; tool descriptions and docs say so.
model JobVocabularyRules {
  rules: string[];
}
