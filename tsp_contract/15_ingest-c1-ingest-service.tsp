// C1 — Ingest use case (Interface Adapters <-> Use Cases): IngestService, new, in archon_search/services/ingest_service.py. The one place of every ingest rule; POST /ingest and the MCP tools ingest_file, ingest_directory and ingest_documents build a command, render the outcome and catch no core exception. Built by container.build_ingest_service_from_state(state), read afresh on every call, by REST, MCP and the ingest job task alike.
namespace IngestServiceContract;

// "mcp" is new (roadmap D6): the same set in _types.IngestedBy and constants.INGESTED_BY_VALUES.
alias IngestedBy = "cli" | "http" | "watcher" | "reindex" | "mcp";

alias ItemCode = "file_too_large" | "parse_error" | "invalid_document" | "path_denied";

model AuthIdentity {
  `namespace`: string;
  admin: boolean;
}

model IngestDocument {
  // Empty: that one item is reported as invalid_document, as today. Blank (no chunk comes out of it): see ItemResult.
  text: string;

  // The document's identity. Absolute and free of "..", but it need not name a file.
  source_path: string;
}

model IngestCommand {
  collection: string;

  // Exactly one of path and documents.
  path?: string | null;

  documents?: IngestDocument[] | null;

  // With path naming a folder only. Absent or null: every file. "**/*" selects the same, so the command turns it into null when it is built, before any check.
  glob_pattern?: string | null;

  chunk_ttl_seconds?: int32 | null;
  chunk_scopes?: string[] | null;

  // REST: the parsed X-Ingested-By header. MCP: "mcp".
  ingested_by: IngestedBy;

  // What the path may name. REST: "any". ingest_file: "file". ingest_directory: "directory".
  path_kind: "any" | "file" | "directory";
}

// A command with its paths resolved, the submitted path kept for wire text. It promises nothing else: submit and ingest build it after every check, add_collection and a retry without the pattern, kind and size checks.
model ResolvedIngest {
  command: IngestCommand;
  resolved_path?: string | null;
}

model ItemResult {
  // Empty for an invalid_document item.
  doc_id: string;

  // As stored: the resolved file path, or the document's resolved source_path.
  source_path: string;

  // run turns a pipeline result that is "ok" with chunks_created 0 into "error" with error "no text to index" and no code: a blank document, a directly named file (a blank one or an .acl file included) and a folder file that is not blank. A blank folder file (empty or only whitespace bytes) has no content to skip: it stays "ok" with 0 chunks. The pipeline answers both alike, so run reads each zero-chunk folder file in a thread, up to the first byte that is not ASCII whitespace; none found means blank, and a file that cannot be read counts as not blank. Either way what that source_path held before stays.
  status: "ok" | "error";
  chunks_created: int32;

  // Null for a failure without a class (the file's size could not be read, the collection was busy while writing, graph extraction failed, no text to index).
  code?: ItemCode | null;

  // Always set when status is "error". Never repeats source_path: the pipeline's texts become "Failed to parse: <reason>" and "Cannot determine the file size". These are new wire constants; PARSE_FAILED_TEMPLATE stays ParseError's log message, path included.
  error?: string | null;

  warnings: string[];
}

// Refusals, in the order they are checked. REST's behaviour is the reference: its field validators run first, before the request shape. Nothing has been written, no job exists and no slot is held after any of them. Every one is a ServiceError kind; (new) kinds get a row in every REST error table.

// 1. Field checks, in the order collection, chunk_ttl_seconds, chunk_scopes. REST keeps them as IngestRequest's validators (a framework 422 list, each msg "Value error, <text>", several at once); the service raises the first with the bare <text>. One shared check holds the texts.
// VALIDATION: "collection must be non-empty".
model EmptyCollection {
  code: "validation_error";
  detail: "collection must be non-empty";
}

// (new) kind INVALID_PARAMETER: TTL and scope bounds. A boolean TTL is refused with "chunk_ttl_seconds must be an integer, not a boolean" (PATCH's wording for its own field), on REST and MCP alike.
model InvalidParameter {
  code: "invalid_parameter";
  detail: string;
}

// 2. VALIDATION, request shape and name. Details: "give either path or documents, not both"; "give path or documents"; "documents must not be empty"; "glob_pattern applies to a directory path only" (with documents); "collection name cannot be stored; it must be 1 to 64 letters, digits, '_' or '-', starting with a letter or digit; a new name has no '__' and no trailing '_'" (the existing collections_service text, shared and extended). The last two conditions (constants._validate_segment_safe) refuse a name only when no collection of that name is stored, so existing ones still load. add_collection keeps its own text, which is about the name derived from a folder, not a name the caller sent.
model InvalidRequest {
  code: "validation_error";
  detail: string;
}

// 3 and 4. PATH_UNSAFE, paths then pattern. "path is unsafe: <reason>" or the fixed allowed-roots text (unsafe_path_detail); "documents[<i>].source_path is unsafe: <reason>"; "glob_pattern is unsafe: <reason>", same rule as validate_glob_pattern today; <reason> is its code (glob_empty, glob_too_long, nul_byte, glob_absolute, contains_dotdot, glob_too_recursive), in place of the sentences the MCP tools answer today.
model PathUnsafe {
  code: "path_unsafe";
  detail: string;
}

// 5. (new) kind PATH_NOT_FOUND: "path does not exist or is not a file/directory: <path as submitted>". Refused here only for path_kind "file" or "directory" (MCP): nothing is created. With path_kind "any" (REST) it passes and run raises it inside the job.
model PathNotFound {
  code: "path_not_found";
  detail: string;
}

// 5, after PathNotFound. VALIDATION: "glob_pattern applies to a directory path only" (the path is a file); "path is not a file" (path_kind "file"); "path is not a directory" (path_kind "directory").
model WrongPathKind {
  code: "validation_error";
  detail: string;
}

// 6. (new) kind FILE_TOO_LARGE: a single file, or any one inline document, over [ingest].max_file_mb (0 = off). The text is IngestError.message. Folder files are not checked here: each is reported in its own ItemResult.
model FileTooLarge {
  code: "file_too_large";
  detail: string;
}

// 7. INGEST_BUSY: [ingest].max_concurrent_tasks ingests hold a slot (CollectionRuntime.reserve_ingest_slot).
model IngestBusy {
  code: "ingest_busy";
  detail: "too many ingest jobs are running; retry later";
}

// 8. STORE_BUSY: submit, the collection lock was not free in time; ingest, the writer registration timed out. The bounded lock wait moves to services/collection_lock.py, with the ownership check optional: submit passes the namespace (no lock for a collection it may not write), CollectionRegistryService passes none and drops its _acquire_lock; server/_ingest_lock wraps it and keeps REST's 503 body and Retry-After. The detail below is service_error.COLLECTION_BUSY_DETAIL, which MCP answers.
model StoreBusy {
  code: "store_busy";
  detail: "collection is busy with another write; retry later";
}

// JOB_STORE_WRITE_FAILED (submit only).
model JobNotCreated {
  code: "internal_error";
  detail: "internal error";
}

// (new) kind COLLECTION_UNAVAILABLE, from run and from ingest's writer registration.
model CollectionUnavailable {
  code: "collection_unavailable";
  detail: "collection name is not available to this namespace";
}

// VALIDATION, from run: a folder with more than [ingest].max_discovered_files matching files; nothing was ingested.
model TooManyFiles {
  code: "validation_error";
  detail: string;
}

// EMBEDDER_NOT_READY, from run (a job is retried).
model EmbedderNotReady {
  code: "embedder_not_ready";
  detail: string;
}

alias Refused =
  | EmptyCollection
  | InvalidParameter
  | InvalidRequest
  | PathUnsafe
  | PathNotFound
  | WrongPathKind
  | FileTooLarge
  | IngestBusy
  | StoreBusy;

// Raised as ServiceError. The ingest job task (C2) writes the detail as the job's error, except store_busy and any other exception, which stay "ingest failed" as today.
alias RunFailed = PathNotFound | WrongPathKind | TooManyFiles | CollectionUnavailable | EmbedderNotReady | StoreBusy;

// jobs.model.IngestJob, the domain row; the REST route renders it as the ticket (ADR 20: services import nothing from server/).
model IngestJob {
  job_id: string;
}

// (done, total) over the files of a folder.
model ProgressCallback {}

// Called with each folder file the pipeline finished "ok", zero-chunk ones included.
model FileCallback {}

interface IngestService {
  // REST. Checks, slot, collection lock, job, tracked task (C2); returns the job at once.
  submit(command: IngestCommand, caller: AuthIdentity): IngestJob | Refused | JobNotCreated;

  // MCP. Checks, slot, SearchStore.collection_writer, run; returns when everything is written. The slot and the writer registration are released however the call ends. The first progress call that raises, or does not return within 5 s, is logged once and ends progress for this call: a client that went away or stopped reading never fails or stalls the ingest. Order of results: folder files sorted by path; documents in list order.
  ingest(command: IngestCommand, caller: AuthIdentity, progress?: ProgressCallback): ItemResult[] | Refused | RunFailed;

  // The one execution step, called by ingest and by the ingest job task: embedder of the collection, then ingest_file, ingest_directory or ingest_documents. A missing path raises PathNotFound first (with path_kind "any", a collection without a row gets an empty one, as today for a REST job; with "file" or "directory", a path that vanished after the check writes nothing); then it never ignores a glob_pattern: on a path that is not a directory it raises WrongPathKind. on_file_complete fills add_collection's IngestOutcome.ingested_files, also when the job then fails.
  run(ingest: ResolvedIngest, `namespace`: string, progress?: ProgressCallback, on_file_complete?: FileCallback): ItemResult[] | RunFailed;
}
