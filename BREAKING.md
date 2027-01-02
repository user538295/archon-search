# BREAKING CHANGES

## Compatibility Policy

`archon-search` uses CalVer (`YY.M.<commit-count>`). CalVer segments encode **time only** — they do not signal compatibility. This file IS the compatibility contract.

**Rule**: every release that removes or changes an existing API contract MUST add an entry here describing: what changed, the migration path, and from which release the deprecated form was announced. Consumers should subscribe to changes in this file, not interpret CalVer segments.

## Changelog

### [next release] — Reindex gets the MCP tool `reindex_collection`, reports honest counts, and a model change is all or nothing (2027-01-01)

**Surface**: `POST /collections/{name}/reindex`, `archon-search collection reindex`, the tool list of `/mcp`, reindex jobs on `GET /jobs` and the MCP job tools; every write to, and read of, a collection that is changing its model or is quarantined.

**What changed:**

- **New MCP tool `reindex_collection`** (`collection`) starts a reindex with REST's rules and returns the job. The server's tool count goes from 31 to 32 (27 to 28 without a key store).
- **A model change rebuilds from saved text.** With a pending model the reindex no longer reads the source folder: it embeds the stored chunk text and switches every vector, the model and the centroid together. Edited and new files are not picked up (a sync of a watched folder runs after the job), and documents without a file are rebuilt too. After any failed document, cancel or restart before the switch, the old model and data stay and the change stays pending.
- **Refusals.** A listed folder that was never indexed answers `422` `nothing to reindex: this folder has never been indexed` (was `404`). A collection with no source folder and no pending model answers `422` `nothing to reindex: the collection has no source folder and no pending model change` (was a job that ended `DONE` with no work). `409` `reindex already in progress` is also answered while a cancelled reindex is still `CANCELLING`.
- **`DONE` means all of the work happened.** A reindex of a missing or unreadable source folder ends `FAILED` `source folder not found or not readable`, and one in which any file failed ends `FAILED` `reindex failed for some files; see the server log for details`; both ended `DONE` before. One failing file no longer stops the others.
- **Job result.** A reindex job has `result` `{"unit", "succeeded", "failed"}`: `files` for a re-read, `documents` for a model change. A job that a restart cut off has none, unless its model switch had landed (then it is `DONE` with its counts).
- **Cancel** stops a re-read before the next file (counts so far; files already read stay). A cancel or shutdown during a model switch comes too late: the job ends `DONE` (this replaces the 2026-10-21 entry's `CANCELLED` with the model already promoted). Every CLI `--wait` on a cancelled job now prints `Job CANCELLED` (it printed `Job CANCELLED: unknown error`).
- **New `503` `store_busy`**: a model change beside another write on the collection (ingest, sync, import, migration, metadata refresh, a waiting maintenance retry, an in-place migration); a reindex beside a writing metadata refresh, and a writing metadata refresh beside a reindex (a preview is accepted); and, while a model change runs, ingest (REST, CLI, MCP), document delete, and an in-place migration of any collection. Ingest and document delete were not refused by a running reindex before.
- **Quarantine.** A collection whose interrupted model switch cannot be undone answers `503` `store_busy` (`store busy: a collection is unavailable because its embedding model change could not be undone; restart the server, or delete the collection and add it again`) on search, explain, document reads, export, every write, a metadata refresh preview, a rewrite migration, describe and a community rebuild; an in-place migration of any collection is refused too. Other collections work, and the collection can be deleted.
- **CLI `collection reindex`**: a finished job prints `<n> files|documents succeeded, <m> failed.`; a refusal prints `Error: <the server's reason>` (a `404` printed the CLI's own line); new `--json` prints the ticket, or with `--wait` the finished job, on stdout.

**Migration**: accept the new tool; treat a `FAILED` reindex job as work not done and read `result`; retry `store_busy` after the model change ends; to pick up edited files after a model change, sync or reindex again; change scripts that match the old CLI lines.

**Announced in**: this release.

---

### [next release] — Reindex, folder sync and the watcher keep a file's tags and expiry date, and a file that cleanup removed stays removed (2027-01-01)

**Surface**: `POST /collections/{name}/reindex` and `archon-search collection reindex`; folder sync (`POST /sync`, `archon-search sync`, the startup sync, the rebuild after a chunk size or embedding model change) and the watcher; the maintenance loop's expired-chunk pruning; the LanceDB table `_archon_file_memory`; Python `SearchPipeline.ingest_file` / `ingest_directory` and `SearchStore`. No REST, MCP or CLI request or answer changes.

**What changed:**

- **A re-read keeps the file's tags and expiry date**, also when the file was edited. Before, the chunks were written without tags and with the collection's current `default_ttl_seconds`.
- **A file without an expiry date stays without one**, also after the collection's default was set or changed. A re-read no longer applies the current default to a file whose chunks are still stored; only a pruned file that was edited gets a new default expiry.
- **A file that expired-chunk pruning removed is not added back** by a reindex, sync or the watcher. It returns when it is edited (a new modification time counts), with its old tags and a new default expiry, or when a user ingests it.
- **A user's ingest is unchanged** (REST, MCP, CLI, adding a folder, the retry of a failed ingest): its request decides tags and expiry, so no tags in the request removes the old ones.
- **New internal table `_archon_file_memory`** keeps the tags and expiry date of files that have no chunks. It is created when first needed; there is no `STORE_SCHEMA_VERSION` bump. Exports and scheduled backups do not carry it. An older server ignores it and re-reads as before.
- **Expired-chunk pruning takes the collection's write lock.** The lock is taken per batch: when the collection stays busy past the lock timeout, pruning stops at that batch (earlier batches stay pruned, and `last_error` of the collection in `GET /status` names `expired_chunk_pruning`); the next pass goes on.
- **Python API**: `ingest_file` and `ingest_directory` take `reread: bool = False`; `SearchStore` gains `document_retention`, `remember_file`, `recall_file` and `forget_file`; `prune_expired_chunks` can raise `StoreBusyError` and must not be called while the collection's lock is held.

**Migration**: to give a known file the collection's new default expiry, or to remove its tags, ingest it again yourself (`POST /ingest`, MCP `ingest_file`, `archon-search ingest`); a reindex no longer does it. Tags and dates that an earlier re-read dropped are not restored.

**Announced in**: this release.

---

### [next release] — The MCP tool `reindex_metadata`, and `collection reindex-metadata` prints the server's reason and takes `--json` (2027-01-01)

**Surface**: the tool list of `/mcp`; CLI `archon-search collection reindex-metadata`.

**What changed:**

- **New MCP tool `reindex_metadata`** (`collection`, `dry_run`, `normalize_timestamps`) refreshes a collection's file details with the rules of `POST /collections/{name}/reindex-metadata` and returns the job. The server's tool count goes from 30 to 31 (26 to 27 without a key store). REST requests and answers are unchanged.
- **A refused CLI request prints the server's reason**, `Error: <detail>`, and exits `1` as before. A `404` printed `Error: collection '<name>' not found.`; a status other than `404` and `409` printed `Error: server returned <status>: <body>`.
- **The collection name is sent as one URL path segment**: a name with `/` is reported as not found and an empty one refused, both without a request. Control characters in what the command prints are replaced by spaces. A `202` answer without a job id now exits `1` with `Error: server returned unexpected response: expected a job_id`.
- **New `--json`** prints the REST body on stdout: the finished job with `--wait`, otherwise the ticket; progress goes to stderr.

**Migration**: let MCP clients that pin the tool list accept the new tool, and change scripts that match the old error lines.

**Announced in**: this release.

---

### [next release] — An ingest job lists every item that was not added, with its path and reason (2027-01-01)

**Surface**: the `result` of an ingest job on REST `GET /jobs` and `GET /jobs/{job_id}` and on the MCP tools `list_jobs`, `get_job`, `resume_job` and `cancel_job`, for jobs of `POST /ingest`, of an added folder and of a maintenance retry.

**What changed:**

- **`result.file_results` holds every item whose `status` is not `ok`**; it held only the items with an error `code`. Each entry has `doc_id`, `source_path`, `status`, `code` (may be `null`) and `error` (the reason, which does not repeat the path). The list is not capped, and it is absent when everything was added. Jobs saved by an older server keep their shorter entries.
- **Content that produced no chunks is not added**: prepared text, a directly named file and a non-blank file of a folder with no text to index are listed with `status` `error` and `no text to index`; an empty `text` is listed as `invalid_document`. A blank file found inside a folder is not listed.

**Migration**: do not read a non-empty `file_results` as "every entry has a `code`", and accept the new `source_path` and `error` fields.

**Announced in**: this release.

---

### [next release] — `archon-search ingest` refuses a symlinked file, and gains `--glob-pattern`, `--ttl` and `--scope` (2027-01-01)

**Surface**: CLI `archon-search ingest`.

**What changed:**

- **A symlink to a file as `--path` is sent as the link** and the server refuses it (`path is unsafe: symlink_path`, exit `1`), as it does for `POST /ingest`; the CLI resolved it and loaded the target before. A dangling link is refused the same way. A symlinked directory, or a symlinked parent folder, is followed as before.
- **New options** `--glob-pattern`, `--ttl` and `--scope` are sent as `glob_pattern`, `chunk_ttl_seconds` and `chunk_scopes`, only when given. A server that predates `glob_pattern` ignores it and loads the whole folder.

**Migration**: give `--path` the real file, for example `--path "$(realpath link.md)"`.

**Announced in**: this release.

---

### [next release] — `POST /ingest` takes `glob_pattern` for a folder, and a retry repeats it (2027-01-01)

**Surface**: REST `POST /ingest` and its OpenAPI operation; maintenance retries and the jobs file.

**What changed:**

- **New optional `glob_pattern`** narrows a folder `path` (`null`, absent and `**/*` mean every file). A server that predates it ignores the field and loads the whole folder. With `documents` or a file `path` it is `422` (`glob_pattern applies to a directory path only`); an unsafe one is `400` (`glob_pattern is unsafe: <reason>`). A refused request creates no job.
- **Maintenance retries** of a failed folder ingest use the pattern of the original request. A later success with another pattern no longer settles the failure; one without a pattern still does.
- **Downgrade**: the jobs file stores the pattern only when there is one. An older server drops the stored options of a job that has one, so it never retries that job. It also does not tell patterned and plain ingests of one path apart: when the newest job of a collection and path is a failed patterned one, the older server ends that path's retries and moves every `FAILED` job of it to `FAILED_EXPIRED`, plain ones it could have retried included.

**Migration**: none for existing requests. Regenerate clients built from the OpenAPI document to send `glob_pattern`.

**Announced in**: this release.

---

### [next release] — `POST /ingest` refuses requests it used to accept: no `path` or `documents`, both, an empty list, and collection names that cannot be stored (2027-01-01)

**Surface**: REST `POST /ingest` and its OpenAPI operation.

**What changed:**

- **New `422` refusals** with a string `detail`, where the answer was `202` and a job: a body with neither `path` nor `documents` (`give path or documents`; such a job did nothing), with both (`give either path or documents, not both`; `documents` were dropped), with an empty `documents` list (`documents must not be empty`), and a collection name that cannot be stored or, for a name not stored yet, has `__` or a trailing `_` (`collection name cannot be stored; it must be 1 to 64 letters, digits, '_' or '-', starting with a letter or digit; a new name has no '__' and no trailing '_'`). A stored collection with such a name still loads. A refused request creates no job.
- **OpenAPI**: the `422` is `HTTPValidationError` or `ErrorDetail`, the `413` is `CodedErrorDetail` or `ErrorDetail` (the body-size limit), the `503` declares `Retry-After`, and the request header `X-Ingested-By` is listed.

**Migration**: send exactly one of `path` and a non-empty `documents`, and use a collection name that fits the rule. Handle `detail` of a `422` as a string or a list. Regenerate clients built from the OpenAPI document.

**Announced in**: this release.

---

### [next release] — `archon-search ingest` without `--path` names both inputs, and an empty `--collection` is sent as given (2027-01-01)

**Surface**: CLI `archon-search ingest` (new option `--documents`).

**What changed:**

- **`--documents FILE` is new.** It sends the JSON list of `{text, source_path}` objects in `FILE` as `documents` and needs `--collection`; giving it with `--path`, or without `--collection`, is a usage error (exit `2`).
- **The missing-input line names both inputs.** With neither `--path` nor `--documents` it is `Error: give path or documents` (it was `Error: --path is required.`); the exit code is still `1`.
- **A server refusal prints `Error: <detail>`** (the server's text, control characters removed) and exits `1`; it printed `Error: server returned <status>: <body>`. An answer that is not the expected object prints `Error: server returned unexpected response: ...`.
- **`--collection ""` is no longer replaced.** The empty name is sent and the server refuses it; a name was derived from `--path` before.

**Migration**: do not match on the old lines; read `Error: <detail>` or, better, the exit code. Omit `--collection` to have the name derived from `--path`.

**Announced in**: this release.

---

### [next release] — `archon-search ingest --wait` exits `3` when not everything was added (2027-01-01)

**Surface**: CLI `archon-search ingest --wait` exit code, stdout and stderr.

**What changed:**

- **A partial load is no longer a success.** A job that ends `DONE` with `result.file_results` exits `3` (it was `0`). Instead of `Ingest complete for '<collection>'.`, stderr gets a header with the collection and the count, then one `<source_path>: <error>` line per item not added (`<doc_id>: <code>` from an older server). A job that added everything still exits `0`, a failed or cancelled one `1`.

**Migration**: treat exit `3` of `ingest --wait` as "done, but some items were not added" and read them from stderr.

### [next release] — MCP `ingest_file` and `ingest_directory` require `collection`, refuse by REST's rules, record `mcp` and are no longer cancelled (2027-01-01)

**Surface**: the MCP tools `ingest_file`, `ingest_directory` and `add_collection` on `/mcp`; the Python functions `mcp.create_app` and `create_mcp_http_app`.

**What changed:**

- **`collection` is required** on `ingest_file` and `ingest_directory`. A call without it is refused by the tool's argument schema and writes nothing; it wrote a default collection before.
- **Refusals carry REST's texts.** `path_unsafe` reads `path is unsafe: <reason>`, and `invalid_parameter` reads the expiry and tag texts of `POST /ingest`. A refused pattern reads `glob_pattern is unsafe: <code>`, the code being `glob_empty`, `glob_too_long`, `nul_byte`, `glob_absolute`, `contains_dotdot` or `glob_too_recursive`. A boolean `chunk_ttl_seconds` is refused (`true` was read as `1`).
- **Collection names are checked.** An empty `collection` (`collection must be non-empty`), a name that cannot be stored and a new name with `__` or a trailing `_` are `validation_error`; a stored collection with such a name still loads.
- **New refusals.** A path that does not exist is `path_not_found` for both tools (`ingest_directory` answered an empty list). `ingest_file` on a folder and `ingest_directory` on a file are `validation_error`. A single file over `[ingest].max_file_mb` is `{"error", "code": "file_too_large"}` (it was a result with `status` `error`); inside a folder it is still a per-file result.
- **Ingest slots apply.** Both tools take one of `[ingest].max_concurrent_tasks` slots, shared with REST, and answer `ingest_busy` when none is free. `store_busy` reads `collection is busy with another write; retry later`.
- **A file no text came out of** is a result with `status` `error` and `no text to index` (it was `ok` with 0 chunks). A blank file found in a folder stays `ok`.
- **Records say `mcp`.** `ingest_file`, `ingest_directory` and `add_collection` store `ingested_by` `mcp` (it was `http`).
- **A started ingest is no longer cancelled** by a disconnect, a session `DELETE` or idle timeout, or `notifications/cancelled`; only server shutdown stops it.
- **Python API**: `mcp.create_app` and `create_mcp_http_app` lose the `default_collection` argument (`sync.first_listed_collection_name`, which chose it, is removed), and every argument after `pipeline` is keyword-only. Both also lose the `ingest_policy` argument; the ingest tools read the policy from `app_state`, and without `app_state` they answer `internal_error`.

This replaces the statements of earlier entries that these tools, without `collection`, write a default collection, and that `add_collection` and the MCP ingest tools record `http` until roadmap S16.

**Migration**: send `collection`. Handle `path_not_found`, `validation_error`, `file_too_large` and `ingest_busy` as errors rather than results, match on `code`, and do not rely on cancelling an ingest.

**Announced in**: this release.

---

### [next release] — MCP gains `ingest_documents` (2027-01-01)

**Surface**: MCP (new tool `ingest_documents` on `/mcp`).

**What changed:**

- **A new tool adds prepared text**: `documents` (each `text` and `source_path`) and `collection`, optionally `chunk_ttl_seconds` and `chunk_scopes`. It takes an ingest slot, waits for the ingest, creates no job and records `ingested_by` `mcp`. The tool count is 30 (was 29) and 26 without a key store (was 25).

**Migration**: none; additive. A client that pins the tool list must accept the new name.

**Announced in**: this release.

---

### [next release] — `POST /ingest` refuses a boolean `chunk_ttl_seconds`, and the unstorable-collection-name text names the new-name rules (2027-01-01)

**Surface**: REST `POST /ingest` (`chunk_ttl_seconds`); REST `PATCH /collections/{name}` and the MCP tool `update_collection` (the refusal of a name nothing can be stored under); the `error` of an ingest job.

**What changed:**

- **A boolean `chunk_ttl_seconds` is refused** with `422` `Value error, chunk_ttl_seconds must be an integer, not a boolean`. `true` was read as `1` and stored chunks that expired after one second.
- **The text reads** `collection name cannot be stored; it must be 1 to 64 letters, digits, '_' or '-', starting with a letter or digit; a new name has no '__' and no trailing '_'`; the part after the last semicolon is new. The code and the status do not change.
- **A missing path is reported as such while the embedder is still loading.** The ingest job's `error` is `path does not exist or is not a file/directory: <path>`; it was the embedder-not-ready text when the model was not loaded in time.

**Migration**: send `chunk_ttl_seconds` as a number or omit it. Match on the code, not on the text.

**Announced in**: this release.

---

### [next release] — Every ingest result names its file in `source_path`, per-file reasons no longer repeat the path, and `ingested_by` gains `mcp` (2027-01-01)

**Surface**: the results of the MCP tools `ingest_file` and `ingest_directory`; the `X-Ingested-By` request header and the `ingested_by` field of search and explain results (REST `/openapi.json` enum).

**What changed:**

- **Each result has a `source_path`**: the file as the server stored it. The item schema of both tools gains the required field.
- **A parse failure** (`code` `parse_error`) reads `Failed to parse: the document could not be parsed; see the server log for details`; it named the absolute path between `parse` and the colon. A lost parse worker and a missing markitdown keep their own text after the colon.
- **A file whose size cannot be read** for the `[ingest].max_file_mb` check reads `Cannot determine the file size`; it ended in the path.
- **A document whose write finds the collection busy** now carries `the collection was busy with another write; retry later` in `error` (it was `null`).
- **`ingested_by` may be `mcp`.** `X-Ingested-By: mcp` is recorded as `mcp` (it was coerced to `http`). The MCP ingest tools and `add_collection` record it themselves (see the entry above for the path tools).
- **Downgrade**: an older server reads a stored `mcp` as `cli`, and an archive it imports is stored that way.

**Migration**: read the file of a failed result from `source_path`, not from `error`, and match on `code`, not on the reason text. Clients that validate `ingested_by` or the result shape against a closed schema must accept `mcp` and `source_path`.

**Announced in**: this release.

---

### [next release] — A collection is added and deleted by one set of rules on REST, MCP and the CLI: deleting a listed folder needs an admin key, graph data goes with the collection, and added folders are watched at once (2026-12-31)

**Surface**: REST `POST /collections/` and `DELETE /collections/{name}`; the new MCP tools `add_collection` and `delete_collection` on `/mcp`; the CLI `collection add` and `collection remove`; ingest (REST `POST /ingest`, MCP `ingest_file` and `ingest_directory`) and import, for the name of a configured folder; folder sync (startup and `POST /sync`); the filesystem watcher; maintenance retries. The success bodies of both routes do not change.

**What changed:**

- **Deleting a listed folder needs an admin key.** A non-admin key that deletes a collection whose folder is in `[collections].collections`, also one with nothing indexed yet, gets `403` `{"detail": "this operation requires an admin API key"}` (MCP `forbidden`); any key could delete it before, and the statement in the authorization entry of 2026-10-25 that `DELETE /collections/{name}` is not admin-only no longer holds. A folder in both lists counts as listed, a pinned-only folder is still `409` for every key, and a name the caller cannot see is still `404`. Any key still deletes its own other collections.
- **Graph data goes with the collection.** A delete drops the name's graph tables in every namespace (graph on, off or failed to connect) after stopping its background graph work, and fails with `500` `collection_drop_failed` when it cannot; the same delete finishes it. A sync that drops a collection and an import with `force_overwrite` drop them too, and only log a failure. Graph tables left under a name are also dropped when a folder is added under it without a chunk table, and when its chunk table is first created (by add, ingest, sync or import).
- **A configured folder's leftover table is dropped by delete**, also when the folder has a chunk table and no metadata row (`default` namespace; other namespaces get `404`).
- **A collection name is taken in every letter case (security fix).** A name that differs only in case from a stored collection or table is refused to every namespace on every write, create and drop path (`collection name is not available to this namespace`; `409` `collection name already registered` on add; `404` on a settings change that would save a row for a configured folder of that name). Deleting a configured folder whose name is stored only in another spelling takes it off the list and leaves that collection untouched. On macOS `DOCS` and `docs` are one table, so before this another namespace, or `default`, could read, write or drop a collection through a second spelling. Two spellings already stored keep working; on a case-insensitive filesystem they share data and need a manual clean-up.
- **MCP `ingest_file` and `ingest_directory` without `collection`** write the first listed folder's collection. They passed the folder's path as the name, so every such call failed when a folder was listed.
- **A folder name in the config file is reserved.** A key of a non-`default` namespace, admin or not, can no longer create a collection under the name of a listed or pinned folder that nothing is stored under, by ingest (MCP without `collection` included) or import. The name is compared without letter case, and a `default` key can create only the folder's exact name, not another spelling of it. The job ends `FAILED` with `collection name is not available to this namespace` (MCP: `collection_unavailable`); nothing is written. Writing the exact name with a `default` key, admin adds, syncs, the watcher and a namespace's own stored collection are unaffected. A `force_overwrite` import of a non-`default` namespace's stored collection with such a name keeps that namespace as its owner.
- **A refused ownership is never retried.** Maintenance no longer re-runs a `FAILED` ingest job refused with `collection name is not available to this namespace`.
- **Added folders are watched at once** (with `[collections].watch` on): no restart is needed, and a deleted collection's folder stops being watched. A server with no folder at startup now has a watcher too, so `GET /status` `readiness.watcher.running` is `true` there, and the crash-loop guard can report `sync_result` `"suppressed"` on it. A folder added while watching records its indexing state, so its `status` is `done` (it was `indexed`), or `failed` after a failed first indexing. A path that is a single file or does not exist is not watched until a restart.
- **Sync skips a collection a job may still write** (an add's first indexing, an ingest): the startup sync and `POST /sync` report it in `errors` as `sync of collection '<name>' skipped: the collection is busy with another write; the next sync retries it`. Any entry in `errors` makes the startup sync job `FAILED` and `GET /ready` report `checks.sync: "fail"` (readiness itself is not gated), and a sync with errors does not clear a suppressed state. Repeat `POST /sync` when the job has ended.
- **`POST /collections/` lock timeout** now has the body of the other write routes, `503` `{"detail": "collection is busy with another write; retry after Retry-After seconds", "code": "store_busy"}` with `Retry-After` (it was `{"detail": "store busy; retry in N seconds"}`).
- **Unreadable collection metadata on `DELETE`** is `503` `{"detail", "code": "metadata_store_error"}` (it was `500`).
- **Two new MCP tools.** `add_collection(path, embedding_model)` needs an admin key and answers the ingest job at once (follow it with `get_job`); chunks are recorded with `ingested_by` `http`, as the MCP ingest tools record, until roadmap S16 switches them all to `mcp`. `delete_collection(collection)` is annotated destructive. A started add or delete runs to the end when the client disconnects. There are now 29 tools (25 without a key store), up from 27 (23).
- **CLI**: `collection add` gains `--model` and `--json`, `collection remove` gains `--json`. A refusal prints the server's own text (the fixed pinned-only, write-in-progress and not-found lines of `collection remove` are gone). `collection remove` sends the name as one encoded path segment, so names with `#`, `?`, `%`, spaces or dots reach that collection, and an empty name or one with `/` exits `1` without a request.
- **Python API**: `create_mcp_http_app` and `mcp.create_app` rename their `api_key_state` argument to `app_state`.

**Migration**: delete listed folders with an admin key. Do not rely on graph data surviving a delete, sync drop or overwrite import. To load a configured folder's name from another namespace, pick another name; to restore such a collection from a backup, remove the folder from the config file, restart, import, add it back and restart. Match on `code` for a busy `POST /collections/`, handle `metadata_store_error` on delete, and do not expect `indexed` for a folder added while watching. Give agents a non-admin key unless they should add folders or delete listed ones.

**Announced in**: this release.

---

### [next release] — A collection's settings change by one set of rules on REST, MCP and the new `collection update`, and patch and upkeep work on every visible collection (2026-12-31)

**Surface**: REST `PATCH /collections/{name}`, `GET /collections/{name}/migrations/pending`, `POST /collections/{name}/migrate` and `POST /collections/{name}/reindex-metadata`; the MCP tool `update_collection` on `/mcp`; the new CLI command `archon-search collection update`; folder sync (startup, `POST /sync`, `archon-search sync` and the watcher). The request and success shapes of `PATCH` (a boolean expiry aside), its `404` and `409` texts and its lock-timeout `503` body, MCP's `collection_name` and the tool count do not change. The CLI commands `collection migrate` and `collection reindex-metadata` are unchanged and now work on more collections.

**What changed:**

- **Another vector size is refused on REST** (`422` `dimension mismatch: …`), as MCP already did, also after all documents were deleted (it was accepted as a pending switch that no reindex could finish).
- **No source folder, no model change**: a model other than the current one on a collection without a `[collections]` entry is `422` / `validation_error` (it was `404` / `not_found`, as every change of such a collection was). Its expiry can be set.
- **"Not found" only for names you cannot see** (the list's rule) on `PATCH`, MCP `update_collection`, pending migrations, migrate and reindex-metadata: a collection outside the config file, or a configured folder with nothing indexed, is no longer `404`. With this, `migrate` reaches further: its in-place column migrations run over **every** table in the store, other namespaces' included (additive and repeatable), so any key that can see one more collection can now trigger them.
- **Nothing to do** for a configured folder without a record: pending migrations is empty with `schema_version` `0`, migrate applies nothing, and reindex-metadata answers a job already `DONE` with all counts `0`. `PATCH` creates the record only for an expiry or another model; a configured name the store cannot hold is then `422`.
- **A boolean `default_ttl_seconds` is `422` on REST** (`true` was saved as 1).
- **reindex-metadata** on a server without a search store answers `503` `service not ready` before any `404`. On a collection without a chunk table its job ends `DONE` with zero counts (it ended `FAILED`).
- **`409` only for a change of the model state** (set, switch or cancel a pending model) while the reindex job may still write, `CANCELLING` now included; naming the current model with nothing pending, or the pending one again, is accepted, and so is an expiry change.
- **The current model is the effective one**: naming the global default on a collection with no model of its own is no change (it became a pending switch), and cancels a pending switch.
- **A stuck pending model is refused when asked again** (no source folder or another vector size); the current model cancels it.
- **A switch at once during a write** (a collection with no chunks while an ingest writes it) is refused: `503` `store_busy` / `store_busy`, nothing saved.
- **Unreadable collection metadata** is `503` `{"detail", "code": "metadata_store_error"}` on `PATCH` (it was `500`).
- **MCP `update_collection`**: `embedding_model` is optional and `default_ttl_seconds` is new (omitted keeps, `null` removes); a call with neither is accepted and changes nothing (the model was required). `store_busy` now reads `collection is busy with another write; retry later`, and unreadable metadata is `metadata_store_error` (it was `internal_error`).
- **Folder sync embeds with the collection's recorded model**, also for a folder that has no chunk table yet (it used the global model there). When that model cannot be loaded, or the record cannot be read, the folder is skipped and reported as a sync error (it fell back to the global model); a deletion-only change still applies. The watcher also skips when the collection's namespace cannot be read (it assumed `default`).
- **New CLI command**: `archon-search collection update <name> [--model <model>] [--default-ttl <seconds> | --no-default-ttl]`, with `--json`, `--api-url` and `--api-key`.

**Migration**: handle `422` / `validation_error` for another vector size or a missing source folder (another vector size needs a new collection and a fresh ingest); send `default_ttl_seconds` as an integer or `null`; treat `409` / `conflict` as "a reindex is running"; match on `code`, not on the old MCP `store_busy` text, and handle `metadata_store_error`. Fix or preload a collection's model if sync reports it as failed. A collection with an unfinishable pending switch: set its current model again to cancel it. Give a key to `migrate` only if it may add columns across namespaces.

**Announced in**: this release.

---

### [next release] — `GET /collections/{name}/expiring` answers one row per file, overdue included, and MCP `list_expiring_documents` and `document expiring` are new (2026-12-31)

**Surface**: the REST route `GET /collections/{name}/expiring` and its OpenAPI schemas; the new MCP tool `list_expiring_documents` on `/mcp`; the new CLI command `archon-search document expiring`; Python imports from `archon_search`. The route path, the bounds of `within_hours` (1 to 8760) and `limit` (1 to 200) and their `422` list do not change. The cleanup of expired chunks and `expired_chunk_count` of `GET /status` do not change.

**What changed:**

- **One row per file** (it was one row per chunk). The row field `chunk_id` is removed; `expires_at` is renamed to `earliest_expires_at` (the earliest date of the file's chunks); `expiring_chunk_count`, `chunk_count` and `overdue` are new; `doc_id` and `source_path` stay.
- **Page fields**: `page_count` is removed; `total` (all matching files you may see) and `within_hours` (the window applied) are new.
- **Overdue files are listed**, whatever the window (expired content was left out).
- **`within_hours` is optional** (it was required): without it the cursor's window applies, else 24 hours.
- **Hidden content is left out**: a file or chunk that the chunk ACL hides from your key is neither listed nor counted (it was listed).
- **Complete**: every matching file is listed whatever the collection size. The route read at most 10,000 chunks before sorting, so larger results were cut and misordered.
- **Order** is by earliest expiry date, then document ID, so overdue files come first (it was chunk expiry date, then chunk ID).
- **Marker**: `next_cursor` is an opaque token that starts with `e1.` and carries the window. A marker issued before this change and any other unrecognised or empty value is `422` `cursor is not an expiring-list marker; restart the listing without a cursor` (an unrecognised one answered page 1). A `within_hours` that differs from the marker's is `422` too.
- **Status codes**: a configured folder that was never ingested is an empty page in the default namespace (it was `404`; other namespaces still get `404`). An invalid or over-long collection name is `404` (it was `500`), or an empty page when it is the derived name of a default-namespace configured folder. Unreadable collection data is `503` `{"detail", "code": "metadata_store_error"}`, never an empty list (unreadable metadata was a plain-text `500`).
- **OpenAPI**: the schemas `ExpiringChunkItem` and `ExpiringChunksResponse` are replaced by `ExpiringDocumentItem` and `ExpiringDocumentsResponse`; the `operationId` `get_expiring_chunks_collections__name__expiring_get` is now `list_expiring_documents_collections__name__expiring_get` and the summary "Get Expiring Chunks" is "List Expiring Documents". The declared `422` is `anyOf` `HTTPValidationError` or `ErrorDetail` (it was `ErrorDetail`), and `503` is declared.
- **New MCP tool** `list_expiring_documents(collection, within_hours, limit, cursor)`: the same body as REST, or `{error, code}` with `not_found`, `validation_error`, `metadata_store_error`, `schema_validation_error` or `internal_error`. `true` or `false` for `within_hours` or `limit` is `validation_error`, not read as 1 or 0. There are now 27 tools (23 without a key store), up from 26 (22), and 22 are schema-validated, up from 21.
- **New CLI command**: `archon-search document expiring <collection>` with `--within-hours`, `--limit`, `--cursor`, `--json`, `--api-url` and `--api-key`. Against an older server it fails: without `--within-hours` it prints that server's missing-field error, with it an "unexpected response" line.
- **Python API**: `SearchStore.query_expiring_chunks`, `ExpiringChunkItem` and `ExpiringChunksResponse` are removed.

**Migration**: restart any paging without a cursor and pass `next_cursor` back unchanged, without `within_hours` or with the same value. Read one item per file: use `earliest_expires_at`, `expiring_chunk_count` and `overdue`, and `total` instead of `page_count`. If you only want upcoming expiry, skip items with `overdue: true`. Regenerate clients built from the OpenAPI document. Handle `503` / `metadata_store_error`, and treat an empty page, not `404`, as the answer for a never-ingested folder. Python callers use `DocumentsService.list_expiring` (`services/documents_service.py`).

**Announced in**: this release.

---

### [next release] — MCP `delete_document` requires `collection` and answers "not found", admin keys delete in any namespace, and REST and `document delete` are new (2026-12-31)

**Surface**: the MCP tool `delete_document` on `/mcp`; the new REST route `DELETE /collections/{name}/documents/{doc_id}`; the new CLI command `archon-search document delete`; Python imports from `archon_search`. The tool name, the tool count and the `{"deleted": int}` success body do not change.

**What changed:**

- **MCP arguments**: `collection` is required (it fell back to the server's default collection) and the `namespace` argument is removed, so the tool no longer answers `forbidden` for a mismatch. A missing `collection` or an extra `namespace` is refused by FastMCP's own argument validation.
- **MCP errors**: an unknown collection, another namespace's collection (non-admin key) and an invalid name are `not_found` `Collection '<name>' not found` (they were `internal_error`). A malformed document ID is `not_found` `Document not found` (it was `internal_error`), and so is an unknown or already deleted one (it was a success, `{"deleted": 0}`). Unreadable collection data is `metadata_store_error`. The `store_busy` text is now `collection is busy with another write; retry later`.
- **Hidden documents**: a non-admin key can no longer delete a document whose every chunk its ACL hides from it; the answer is `Document not found` and nothing is removed. A partly hidden document is still removed whole.
- **Admin reach**: an admin key, the default key included, on MCP too, now deletes any document, hidden ones included, in any namespace's collection (another namespace's collection was refused). Counts, graph entries and the description follow-up use the owner's namespace, and the server logs one audit line. Admin keys gain no reach in any other action.
- **New REST route**: `DELETE /collections/{name}/documents/{doc_id}` answers `200` `{"deleted": n}`, `401`, `404` (`Collection '<name>' not found` or `Document not found`) and `503` (`store_busy` with `Retry-After`, or `metadata_store_error`).
- **New CLI command**: `archon-search document delete <collection> <doc_id>` with `--json`, `--api-url` and `--api-key`. There is no confirmation prompt, and the file on disk is kept.
- **Python API**: `DeleteDocumentSchema` of `server/mcp_schemas.py` is removed (use `DocumentDeleteResponse` of `server/schemas.py`). `DocumentsService` takes a required keyword-only `pipeline`. `SearchPipeline.delete_document` no longer raises `ValueError` for a collection without metadata in the namespace: it raises `CollectionOwnershipError` when another namespace owns the collection (or it is an orphan table with rows and the namespace is not `default`), and otherwise answers the removed chunk count (0 without a table or such a document). `SearchStore.delete_document` raises `StoreReadError` when the ownership or ACL read fails, rejects an invalid namespace, and takes `visible_to`, raising `DocumentHidden`. A document ID with a trailing newline is now refused by `SearchStore`.

**Migration**: over MCP send `collection` and drop `namespace`; treat `not_found` for a document as "nothing to delete" where you relied on `{"deleted": 0}`; handle `metadata_store_error` and do not match on the old `store_busy` text. Give agents a non-admin key: a caller with the default key can delete hidden documents and other namespaces' documents.

**Announced in**: this release.

---

### [next release] — MCP `list_documents` answers like REST, the document list is complete and ordered by path, and `document list` is new (2026-12-30)

**Surface**: REST `GET /collections/{name}/documents`; the MCP tool `list_documents` on `/mcp`; the new CLI command `archon-search document list`; Python imports from `archon_search`. The route, the field names and types of the REST success body and the `limit` bounds of REST do not change. The tool name, its `collection` parameter name and the tool count do not change.

**What changed:**

- **Complete list**: every document with a visible chunk is listed, with a correct `chunk_count`, `scopes` and `total`, whatever the collection size. The list used to read only the first `limit * 50` chunk rows, so large collections lost documents.
- **Order** is by stored file path, with the document ID as tie-break (it was by document ID). A document whose chunks carry different paths shows the smallest one.
- **Marker**: `next_cursor` is an opaque token that starts with `d1.` (it was a document ID). A marker issued before this change, and any other unrecognised value, is a validation error (REST `422`): `cursor is not a document-list marker; restart the listing without a cursor`. An empty `cursor` is one too (it answered page 1).
- **REST status codes**: a configured folder that was never synced is an empty page in the default namespace (it was `404`; other namespaces still get `404`). An invalid or over-long collection name is `404` (it was `500`), or an empty page when it is the derived name of a default-namespace configured folder. Unreadable collection data is `503` `{"detail", "code": "metadata_store_error"}`, never an empty list.
- **REST schema**: the declared `422` of the route is `anyOf` `HTTPValidationError` or `ErrorDetail` (it was `ErrorDetail`), and `503` is declared.
- **MCP answer**: an object `{items, next_cursor, total}` (it was a bare array). The advertised `outputSchema` is an object schema; it is no longer the array-or-error union of the `outputSchema` entry below.
- **MCP arguments**: `collection` is required (it fell back to the server's default collection). A missing one is refused by FastMCP's own argument validation. `limit` defaults to 50 (it was 100) and must be 1 to 200: anything else is `validation_error` `limit must be between 1 and 200` (it was silently clamped to 0 to 1000).
- **MCP errors**: an unknown collection or another namespace's collection is `not_found` (it was an empty list); an invalid or over-long name is `not_found` (it was `internal_error`), or an empty page when it is the derived name of a default-namespace configured folder; unreadable data is `metadata_store_error`; a bad marker is `validation_error`.
- **New CLI command**: `archon-search document list <name>` with `--limit`, `--cursor`, `--json`, `--api-url` and `--api-key`.
- **API key** (every CLI command that sends an authenticated request, except the optional server probe of `status`, `maintenance status` and `backup status`): surrounding whitespace is stripped from the key, and a key with any other non-printable character is refused before the request, without printing it (the HTTP library's header error echoed it).
- **Python API removals**: `SearchPipeline.list_documents`, `SearchStore.count_visible_documents` and `DocumentInfoSchema` of `server/mcp_schemas.py`. `SearchStore.list_documents` is now `list_documents(collection, namespace) -> list[DocumentInfo]`: every visible document, unordered and unpaged (it took `limit` and `cursor` and returned `(items, next_cursor, total)`), and it raises `StoreReadError` and `CollectionOwnershipError` instead of answering empty. `JOBS_DEFAULT_LIMIT`, `JOBS_MIN_LIMIT`, `JOBS_MAX_LIMIT` and `check_jobs_limit` of `services/jobs_command.py` are gone, and `LIMIT_OUT_OF_RANGE_DETAIL` moved with them to `services/list_limits.py`, as `LIST_DEFAULT_LIMIT`, `LIST_MIN_LIMIT`, `LIST_MAX_LIMIT`, `LIMIT_OUT_OF_RANGE_DETAIL` and `check_list_limit`.

**Migration**: restart any paging from the first page without a cursor and pass `next_cursor` back unchanged; do not rely on document-ID order. Over MCP read `items` and `total`, send `collection`, keep `limit` within 1 to 200 and follow `next_cursor` to `null`. Handle `503` / `metadata_store_error`, and treat an empty page, not `404`, as the answer for a never-synced folder. Python callers use `DocumentsService.list` (`services/documents_service.py`) for pages.

**Announced in**: this release.

---

### [next release] — MCP collection tools answer the REST collection detail, `get_collections_meta` is removed, and `collection info` gains `--json`, new rows, safe names and one-line errors (2026-12-30)

**Surface**: the MCP tools `get_collection_meta`, `update_collection`, `set_collection_description`, `clear_collection_description` and `get_collections_meta` on `/mcp`; `archon-search collection info`, `describe`, `set-description` and `clear-description`; Python imports from `archon_search`. The REST routes, their fields, status codes and texts and both OpenAPI snapshots do not change.

**What changed:**

- **One detail**: `get_collection_meta`, `update_collection`, `set_collection_description` and `clear_collection_description` answer the 21 fields of `GET /collections/{name}`, from the same `CollectionsService`. `get_collection_meta` answers what `GET` answers; `update_collection` what `PATCH` answers; set and clear what `PUT` and `DELETE /collections/{name}/description` answer, `description_status` included (only `get_collection_meta` and `update_collection` show an in-memory `pending` or `failed`).
- **Renamed**: `embedding_model` is now `active_embedding_model`, and it falls back to the configured model. **Added**: `path`, `namespace`, `status`, `searchable`, `needs_reindex`, `reindex_job_id`, `centroid_present`, `acl_protected_count`, `acl_open_count`, `default_ttl_seconds`, `schema_version`.
- **`description`** is `""` when there is none (it was `null`).
- **Timestamps** `last_indexed` and `last_described` end in `+00:00` (they ended in `Z`).
- **Live counts**: `doc_count` and `chunk_count` are counted per call, not read from the saved metadata. A failed document, chunk or ACL count shows 0, and an edit that succeeded still reports success.
- **Never-synced folder**: in the default namespace `get_collection_meta` returns a configured folder that no namespace has stored, with `searchable: false`, an empty description and counts of 0 (it answered `not_found`).
- **Error codes** of `get_collection_meta`: unreadable collection metadata answers `metadata_store_error` (it was `internal_error`). An invalid or over-long name answers `not_found` (it was `internal_error`), or the detail when it is the derived name of a default-namespace configured folder. A response that fails its schema answers `schema_validation_error`, as before.
- **Removed tool**: `get_collections_meta` is gone, with its `include_description_embedding` argument; calling it is MCP's unknown-tool error. Use `list_collections` (the same collections, as list entries). The description's numeric summary (`description_embedding`) has no replacement.
- **Tool count**: 26, down from 27 (22 without a key store, down from 23). 21 tools are schema-validated, down from 22.
- **`collection info` output** adds the rows `path`, `status`, `searchable`, `last_described`, `acl_protected_count` and `acl_open_count` (an empty `path` or `last_described` is left out, as is any of the six that an older server does not send). `--json` (new) prints the REST body as the only stdout, with the same exit codes as text mode.
- **`collection info` errors** are one line on stderr with exit 1: a non-200 answer other than `404` prints `Error: <detail>` (it printed `Error: server returned <status>: <body>`), a `404` prints `Collection '<name>' not found.` with control characters removed from the name, a body that is not a JSON object prints `Error: server returned unexpected response: ...` (it could end in a traceback), and a transport error text is cleaned of control characters.
- **Name handling**: `collection info` sends the name as one encoded path segment (a name holding `?` or `#` could show another collection). A name holding `/` is refused as not found, before any request, by `info` (`Collection '<name>' not found.`) and by `describe`, `set-description` and `clear-description` (`Error: collection '<name>' not found.`), which sent it encoded. An empty name is newly refused by `info` (`Error: the collection name cannot be empty.`).
- **Python API removals**: the `search_url` argument of `MultiCollectionRouter` (it was the first argument), `MultiCollectionRouter.fetch_metadata` and `MultiCollectionRouter.invalidate` (the router ranks over `initial_metadata` only, and sees no collections without it); `CollectionsService.entry` (use `detail` or `detail_of`); `CollectionDetailSchema`, `CollectionMetaMcpSchema` and `UNTRUSTED_DESCRIPTION_NOTE` of `server/mcp_schemas.py` (use `CollectionDetail` of `server/schemas.py`; the warning that `description` is data is in the tool descriptions).

**Migration**: read `active_embedding_model` instead of `embedding_model`; treat `description: ""` as absent; test `searchable` before searching; handle `metadata_store_error`; do not rely on `Z` timestamps or on `not_found` for a never-synced folder. Replace `get_collections_meta` with `list_collections`. A script that parsed the old `collection info` error line reads `Error: <detail>` or the exit code, and can use `--json` for the values. Python callers pass `initial_metadata` to `MultiCollectionRouter` and drop `search_url`.

**Announced in**: this release.

---

### [next release] — MCP `list_collections` answers the same entries as `GET /collections/`: configured folders, renamed and added fields, live counts, name order (2026-12-28)

**Surface**: the MCP tool `list_collections` on `/mcp`, now served by the same `CollectionsService` as REST `GET /collections/`. The tool name, count and (empty) argument list do not change.

**What changed:**

- **One entry shape**: each item has the 15 fields of the REST entry: `name`, `path`, `namespace`, `description`, `description_source`, `description_status`, `doc_count`, `chunk_count`, `status`, `searchable`, `active_embedding_model`, `pending_embedding_model`, `needs_reindex`, `last_indexed`, `last_described`.
- **Renamed**: `embedding_model` is now `active_embedding_model`, and it falls back to the configured model. **Added**: `path`, `namespace`, `status`, `searchable`, `needs_reindex`.
- **Configured folders**: in the default namespace the list also holds every configured folder that no namespace has stored, with `searchable: false`, an empty description and counts of 0. Searching such an entry answers "not found".
- **Live counts**: `doc_count` and `chunk_count` are counted when listed, not read from the saved metadata; a failed count shows 0.
- **`description`** is `""` when there is none (it was `null`).
- **Order** is by `name` (code-point order); it was the store's order.
- **Timestamps** `last_indexed` and `last_described` end in `+00:00` (they ended in `Z`).
- **Errors**: a metadata read failure answers code `metadata_store_error` (it was `internal_error`, `internal error; see the server log for details`); a response that fails its schema answers `list_collections response failed schema validation` with `schema_validation_error`.
- **Unchanged**: `get_collections_meta` and `get_collection_meta` keep their shape, `embedding_model` included, until roadmap slice S9.
- **`update_collection`** resolves a configured folder by the same names as REST (for example `a_docs` for `a/docs` beside `b/docs`).

**Migration**: read `active_embedding_model` instead of `embedding_model`; test `searchable` before searching a listed collection; treat `description: ""` as absent; do not rely on the store's order or on `Z` timestamps.

**Announced in**: this release.

---

### [next release] — REST collection list and detail come from one service: `searchable`, the `indexed` status, sticky folder names, `503` on a metadata failure, and `DELETE` forgets the deleted name (2026-12-28)

**Surface**: REST `GET /collections/`, `GET /collections/{name}`, `PATCH /collections/{name}`, `PUT`/`DELETE /collections/{name}/description`, `POST /collections/`, `DELETE /collections/{name}`, `POST /route` (pinned names) and `GET /status` (paths of clashing folders); both OpenAPI snapshots.

**What changed:**

- **New fields**: every list entry gains `searchable`, `pending_embedding_model`, `last_indexed` and `last_described`; the detail gains `searchable` and `last_described`. `searchable` is true exactly when the collection is stored in the caller's namespace. The schemas now mark every entry field as required.
- **`status`** is a closed set: the recorded sync progress (`pending`, `in_progress`, `done`, `failed`), else `indexed` (new: the collection has chunks, for example after a direct ingest), else `not_yet_indexed`. The list is sorted by `name`.
- **Detail values equal the list entry**: `status` may now be `indexed`; `doc_count`, `chunk_count` and the ACL counts are 0 for a configured folder that is not stored (a leftover table was counted); `last_indexed` comes from the collection's metadata row, so a direct ingest has one (it was the sync's `completed_at`, which `GET /indexing-state` still reports). `PATCH` and the description routes answer the same values.
- **`503`**: a metadata read failure answers `503` `{"detail": "service unavailable: metadata store could not be reached", "code": "metadata_store_error"}` on `GET /collections/` (never a partial list) and on `GET /collections/{name}` (it was an unhandled `500`).
- **Names the store cannot hold** (invalid, or longer than 64 characters): `GET` and `DELETE /collections/{name}` treat them as not stored (`404`, or `200` for a configured folder) instead of answering `500`.
- **Folder names are sticky**: a configured folder keeps the name it first got while it stays in the config, recorded in the new file `<db_path>/folder_names.json` (seeded from `sync_manifest.json` on upgrade). The list, every per-collection route, the sync, the watcher, `POST /route` pinned names and `GET /status` use these names, so two folders named `docs` are `a_docs` and `b_docs` everywhere (the routes used to collapse them into one `docs`).
- **`collection add`** (`POST /collections/`) saves the new folder under its folder name, or under a longer one when another configured folder holds it (`b/docs` beside `a/docs` is `b_docs`; `a/docs` stays `docs`). It can answer `409` `collection name already registered` where it succeeded before, or `202` where it answered that `409` before. A folder whose name is invalid or too long answers `409` `the folder's collection name is not valid or is longer than 64 characters` (it answered `collection name already registered`); nothing is saved.
- **`DELETE /collections/{name}`** also clears the recorded sync progress, so a re-added name does not show an old `done` or `failed`, and removes the folder's sync manifest entry, so content added under the deleted name is no longer dropped by the next sync. `DELETE` of one of two same-named folders removes that folder from the config and the other keeps its name.

**Migration**: accept `indexed` as a `status` value; read the live `searchable` instead of inferring it from counts; handle `503` on the list and detail; use the names the list reports for same-named folders (`docs` is no longer a name for a clashing pair); a client that read `completed_at` through the detail's `last_indexed` reads `GET /indexing-state`.

**Announced in**: this release.

---

### [next release] — CLI `collection list` shows status, marks unsearchable collections and gains `--json`; server errors print as `Error: <detail>` (2026-12-28)

**Surface**: `archon-search collection list` and the values `archon-search collection info` prints.

**What changed:**

- **Rows** are sorted by name, keep the `<name>  docs=N  chunks=N` prefix and append `status=<status>`. A collection that cannot be searched also shows `not searchable  path=<path>`. Server text is cleaned of control characters.
- **Hint**: when a row shows `docs=0` the hint also says to check the folder path and run `archon-search sync`.
- **`--json`** (new) prints the REST body as the only stdout (`[]` when empty), with the same exit codes as the text mode.
- **Errors** (`collection list` only; `collection info` still prints `Error: server returned <status>: <body>`): a non-200 answer prints `Error: <detail>` (it printed the `server returned` line). A body that is not an array of objects prints `Error: server returned unexpected response: ...` on stderr and exits 1; an entry without `name` does so in text mode only (`--json` prints it).
- **`collection info`** prints the detail's new `last_indexed`, `doc_count` and `chunk_count` values (see the REST entry).

**Migration**: a script that split a row on fixed columns reads the first field as the name and skips the hint lines and `not searchable` rows, or uses `collection list --json`. A script that parsed the old error line reads `Error: <detail>` or the exit code.

**Announced in**: this release.

---

### [next release] — MCP `create_key`, `list_keys`, `revoke_key` and `rotate_key`: dates are ISO 8601, responses are schema-validated, failures answer fixed texts, and the current default key cannot be revoked (2026-12-21)

**Surface**: the four MCP key tools on `/mcp` (registered only with a key store), now served by the same `KeysService` as REST `/keys` and the CLI `key` commands. Tool names, count (27, or 23 without a key store) and arguments do not change.

**What changed:**

- **Dates**: `created_at` and `expires_at` (and `old_key_expires_at` of `rotate_key`) were `str(datetime)` (`2030-01-01 00:00:00+00:00`, with a space). They are now ISO 8601 (`2030-01-01T00:00:00Z`, with a `T`), the same value REST returns. A key that never expires, or a rotation with no old key, still answers `null`.
- **Validated responses**: the key tools return the same models as REST, field for field, checked against their schemas like the search, explain, route and jobs tools (22 MCP tools are schema-validated, up from 18). A response that fails its schema answers `{"error": "<tool> response failed schema validation", "code": "schema_validation_error"}` (`create_key`, `list_keys`, `revoke_key` and `rotate_key` each have their own text); the cause is only logged, never the rejected values or the token.
- **Fixed failure texts**: no key tool puts an exception's text on the wire any more. An invalid `expires_at` (unparsable or without a UTC offset) answers `expires_at must be a timezone-aware ISO 8601 datetime` (it was `invalid expires_at: <parser text>` or `expires_at must be timezone-aware (include UTC offset or Z suffix)`). An invalid namespace answers one text that does not quote the name (it was one of four texts: `Namespace name 'deny-all' is reserved and cannot be used.`, `Invalid namespace '<name>': must match ^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$`, `Invalid namespace '<name>': must not end with '_'` or `Invalid namespace '<name>': must not contain consecutive underscores '__'`; a client that matched any of them now gets the one fixed text). An out-of-range `grace_seconds` answers `grace_seconds must be between 0 and 3153600000` (it was `grace_seconds must be >= 0, got <value>` or `grace_seconds must be <= 3153600000, got <value>`, quoting the value). A blank current default key answers `the server's current default key is blank; see the server log for details` (it was the exception's text). A failed `revoke_key` answers `key revocation failed; see the server log for details` and a failed `rotate_key` answers `key rotation failed; see the server log for details` (both were the generic `internal error; see the server log for details`). A failed `create_key` keeps `key creation failed; see the server log for details`. All keep their codes (`validation_error`, `internal_error`).
- **Default key**: `revoke_key` of the server's current default key (the managed record whose token the server is using) is refused with code `conflict` and the text `the current default key cannot be revoked; run 'key rotate' to replace it` (when `ARCHON_SEARCH_API_KEY` is set: `the current default key cannot be revoked; it comes from ARCHON_SEARCH_API_KEY: unset that variable and restart the server, then run 'key rotate' to replace it`). Nothing is written. It used to revoke the key, so the server's own token stopped working.
- **Unreadable key store on revoke**: a non-admin caller of `revoke_key` while `keys.json` is unreadable got `Key not found: '<id>'` with code `not_found` (the authorization lookup read the store leniently, so an unreadable file looked empty). It now gets the fixed text `keys.json could not be read; no key changes were made; see the server log for details` with code `internal_error`, and nothing is written. An admin caller already got that answer.
- **Counts**: the closed set of service error kinds grows from 26 to 31 (the five key kinds).

**Migration**: an agent that parsed `created_at`, `expires_at` or `old_key_expires_at` as `YYYY-MM-DD HH:MM:SS+00:00` parses ISO 8601 (`datetime.fromisoformat` reads both). An agent that matched an error text by prefix or quoted value (`invalid expires_at:`, `Invalid namespace`, `Namespace name 'deny-all'`, `grace_seconds must be >=`) switches on `code` instead (`validation_error`, `conflict`, `internal_error`, `schema_validation_error`), and a non-admin agent that took `not_found` from `revoke_key` for "no such key" also handles `internal_error` for an unreadable key store. An agent that retired the default key with `revoke_key` calls `rotate_key`.

**Announced in**: this release.

---

### [next release] — REST `/keys` routes: `DELETE /keys/{key_id}` answers `409` for the current default key, the invalid-namespace `422` no longer quotes the name, and a blank current key or a failed key write answers a fixed `500` text (2026-12-21)

**Surface**: REST `POST /keys`, `GET /keys`, `DELETE /keys/{key_id}` and `POST /keys/rotate` (and the CLI `key` commands that call them); both OpenAPI snapshots, which now declare the error statuses of every key route. Success bodies, `operationId`s and the status of every success do not change.

**What changed:**

- **New `409` on `DELETE /keys/{key_id}`**: revoking the server's current default key (the managed record whose token the server is using) answers `409` `{"detail": "the current default key cannot be revoked; run 'key rotate' to replace it"}`, or, when `ARCHON_SEARCH_API_KEY` is set, `{"detail": "the current default key cannot be revoked; it comes from ARCHON_SEARCH_API_KEY: unset that variable and restart the server, then run 'key rotate' to replace it"}`. Nothing is written. It used to answer `200` and revoke the key, so the server's own token stopped working. Revoking an already revoked key stays an idempotent `200`.
- **Invalid namespace**: `POST /keys` with an invalid namespace answers `422` with one fixed text that does not quote the name (`namespace must start with a letter or digit, use only letters, digits, '_' and '-', be at most 64 characters, not end with '_', not contain '__' and not be 'deny-all'`). It was one of four texts that echoed the input or named the rule it broke (`Namespace name 'deny-all' is reserved and cannot be used.`, `Invalid namespace '<name>': must match ^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$`, `Invalid namespace '<name>': must not end with '_'` or `Invalid namespace '<name>': must not contain consecutive underscores '__'`); a client that matched any of them now gets the one fixed text. A non-admin caller still gets `403` before any namespace text.
- **Unreadable key store on revoke**: `DELETE /keys/{key_id}` by a non-admin caller while `keys.json` is unreadable answered `404` `Key not found: '<id>'` (the authorization lookup read the store leniently, so an unreadable file looked empty). It now answers `500` `{"detail": "keys.json could not be read; no key changes were made; see the server log for details"}` and writes nothing. An admin caller already got that `500`.
- **Blank current key**: `POST /keys/rotate` when the server's current default key is blank answers `500` `{"detail": "the server's current default key is blank; see the server log for details"}`. It was the exception's text.
- **Failed key writes**: a failed `POST /keys`, `DELETE /keys/{key_id}` or `POST /keys/rotate` that the store did not explain answers `500` with a fixed JSON text (`key creation failed; see the server log for details`, `key revocation failed; see the server log for details` or `key rotation failed; see the server log for details`). It was the framework's bare `500` body. The existing `500` texts (`keys.json` unreadable, the key file not written, `keys.json` not updated) are unchanged.
- **Declared statuses**: the OpenAPI snapshots now declare the error statuses these routes always answered (`401`, `403`, `404`, `409`, `422`, `500`) with their `{"detail": text}` body, and the new `409` on `DELETE`. The framework's own `422` (a malformed body, a naive `expires_at`, a `grace_seconds` or `status` outside its type) keeps its shape.

**Migration**: a client that revoked the default key through `DELETE /keys/{key_id}` calls `POST /keys/rotate` instead and handles `409`. A client that matched any of the old namespace texts, the framework's bare `500` body or the exception text of a blank current key reads `detail` and switches on the HTTP status, and a non-admin client that took `404` from `DELETE /keys/{key_id}` for "no such key" also handles `500` for an unreadable key store.

**Announced in**: this release.

---

### [next release] — CLI `key create --admin` and `--json`; `key list`, `key revoke` and `key rotate` gain `--json`; `key revoke` fails closed without a terminal and without `--yes`; server errors print as `Error: <detail>` (2026-12-21)

**Surface**: the `archon-search key` command group (`create`, `list`, `revoke`, `rotate`), which calls REST `/keys`.

**What changed:**

- **`key create --admin`**: issues an admin key (admin caller only; REST returns `403` to anyone else). After the token it prints a stderr note that an admin key manages keys in every namespace and runs the server-wide admin operations, whatever its `--namespace`, and, without `--expires`, a stderr warning that the key never expires. The token alone stays on stdout. The `admin:` line is added to the metadata `key create` prints.
- **`--json`**: `key create`, `key list`, `key revoke` and `key rotate` print the REST body as the only stdout (`key create` and `key rotate` include the one-time token in it). Under `--json` the revoke prompt and `Aborted.` go to stderr.
- **`key list`**: each row gains `admin: true` or `admin: false`.
- **`key revoke` fails closed**: without `--yes` and without a terminal on stdin it prints `Error: stdin is not a terminal; pass --yes to revoke without a prompt.` on stderr, exits 1 and sends nothing. A piped `y` used to answer the prompt and revoke the key.
- **Key id as one path segment**: the id of `key revoke` is percent-encoded as one path segment, so an id such as `../collections/x` can no longer reach another route (`httpx` removes dot segments, so it used to send `DELETE /collections/x`); an empty id prints `Error: the key id cannot be empty.` and exits 1.
- **Error lines**: a refusal or failure from the server prints `Error: <detail>` (the server's text, cleaned of control characters) and exits 1. It printed `Error: server returned <status>: <body>`. Revoking the current default key prints the REST `409` text.

**Migration**: a script that revoked with a piped `y` (`echo y | archon-search key revoke <id>`) passes `--yes`. A script that parsed `Error: server returned <status>: <body>` reads `Error: <detail>` or, better, the exit code. A script that parsed `key list` rows by position reads the new `admin:` field by name, or uses `key list --json`.

**Announced in**: this release.

---

### [next release] — New MCP `resume_job` and `cancel_job` tools: the tool count is 27 (23 without a key store) (2026-12-17)

**Surface**: the MCP server on `/mcp`: two new tools, `resume_job` and `cancel_job`, registered before the key-store gate. REST `POST /jobs/{job_id}/resume` and `DELETE /jobs/{job_id}` answer the same outcomes from the same service.

**What changed:**

- **New**: `resume_job(job_id)` restarts one `FAILED` export, import or migration job of the caller's namespace: it moves back to `QUEUED` and is returned with REST's 18 job fields (the same body as `get_job`); an agent polls `get_job` until the status is terminal. An export and a migration start over; an import continues after the lines it already consumed and needs its archive still on the server. `cancel_job(job_id)` stops one job of the caller's namespace and returns it: a `QUEUED` job becomes `CANCELLED` at once, a `PENDING` or `RUNNING` one becomes `CANCELLING` and settles when its task stops, a finished job is returned unchanged. Cancelling an import leaves the batches written so far in place, and a `CANCELLED` job cannot be resumed.
- **Counts**: the server registers 27 MCP tools, up from 25 (23 without a key store, up from 21). Both tools register whether or not a key store is configured.
- **Errors**: `{"error": ..., "code": ...}`. `resume_job`: `not_found` (`Job not found`, for an unknown id and for another namespace's id alike), `job_not_resumable` (any other job kind), `job_not_failed` (the text names the current status; a `CANCELLED` job included), `source_not_found` (an import whose archive is gone), `internal_error` and `schema_validation_error`. `cancel_job`: `not_found`, `job_not_cancellable` (a sync, a description job, a running or cancelling migration, an unfinished community rebuild and an unfinished metadata reindex cannot stop safely), `internal_error` and `schema_validation_error`.

**Migration**: an MCP client, gateway or allowlist that pins the tool count (25 / 21) or the exact tool list allows `resume_job` and `cancel_job` and expects 27 / 23. An agent that resumed or cancelled over REST (`POST /jobs/{id}/resume`, `DELETE /jobs/{id}`) may call the tools instead.

**Announced in**: this release.

---

### [next release] — New CLI `jobs resume` and `jobs cancel` commands (2026-12-17)

**Surface**: the `archon-search jobs` command group. Both commands call the REST routes `POST /jobs/{id}/resume` and `DELETE /jobs/{id}`.

**What changed:**

- **New**: `archon-search jobs resume <job_id>` restarts a `FAILED` export, import or migration job and prints the queued job (`--json` prints the REST body; `--wait` polls until the job ends, with `--timeout`, and then exits 1 for `FAILED`, `FAILED_EXPIRED` and `CANCELLED`, as `jobs show` does).
- **New**: `archon-search jobs cancel <job_id>` stops a waiting or running job and prints it (`--json`, `--wait` and `--timeout` as above). It never prompts, and it exits 0 for every success, a job that had already finished included: it prints `Job <id> already <STATUS>.` first for a `DONE`, `FAILED` or `FAILED_EXPIRED` job. With `--wait` it exits 0 for every end, a `CANCELLED` one included.
- **Errors**: an unknown id, or another namespace's id, prints `Job <id> not found.` on stderr and exits 1; any other refusal (not resumable, not `FAILED`, archive gone, not cancellable) prints the server's message on stderr and exits 1.

**Migration**: none required; scripts and runbooks that called `POST /jobs/{id}/resume` or `DELETE /jobs/{id}` with `curl` may call the commands instead.

**Announced in**: this release.

---

### [next release] — REST `POST /jobs/{job_id}/resume` and `DELETE /jobs/{job_id}`: resume errors answer `{"detail": text}`, a `QUEUED` job cancels with `200`, an unfinished migration, community rebuild or metadata reindex answers `409`, and a resumed export starts over (2026-12-17)

**Surface**: REST `POST /jobs/{job_id}/resume` and `DELETE /jobs/{job_id}` (and the CLI commands and MCP tools that read through the same service); both OpenAPI snapshots, whose `DELETE /jobs/{job_id}` `409` and `500` descriptions change. The `operationId`s and the success bodies do not change.

**What changed:**

- **Resume error body**: every refusal answers `{"detail": text}`, as the other jobs routes do. Before, the body held `error` (and `reason` or `current_status`). Not found: `404` `{"error": "not_found"}` becomes `{"detail": "Job not found"}`. A job of another kind: `409` `{"error": "job_not_resumable", "reason": ...}` becomes `{"detail": "only export, import, and migration jobs support resume"}`. A job that is not `FAILED`: `409` `{"error": "job_not_failed", "current_status": "RUNNING"}` becomes `{"detail": "job is RUNNING; only a FAILED job can be resumed"}`, the text naming the status. An import whose archive is gone: `422` `{"error": "source_not_found"}` becomes `{"detail": "source archive not found; cannot resume"}`. A failed store write is still `500` `{"detail": "internal error"}`.
- **Cancel of a `QUEUED` job**: `DELETE` of a `QUEUED` export, import, migration or other cancellable job answered `500` `{"detail": "Unknown job status: QUEUED"}`. It now answers `200` with the job `CANCELLED` (a resumed job that has not started yet can be stopped). `202` is now answered only while the job is `CANCELLING`.
- **Refused cancels**: `DELETE` of a `RUNNING` or `CANCELLING` migration, and of an unfinished (`PENDING`, `QUEUED`, `RUNNING` or `CANCELLING`) community-rebuild or metadata-reindex job, answered `202` and moved the job to `CANCELLING`, though no task ever read that status. It now answers `409` with `{"detail": "a running migration cannot be cancelled; it cannot stop safely"}` (`a running community rebuild ...`, `a running metadata reindex ...`) and leaves the job unchanged. A `PENDING` migration still answers `202`.
- **Export resume**: resuming a `FAILED` export whose temp file was gone answered `422` `{"error": "source_not_found"}`. It now answers `202`: an export always starts over, and the writer truncates its owner-only temp file, so a stale file a failed run left is discarded and each document is written once (the progress checkpoint is informational only).
- **Cancelling a resumed import (S52)**: a `FAILED` import that stopped in its `ingesting` phase keeps its collection claim and phase. Resumed and cancelled while `QUEUED`, it ends `CANCELLED` with both, so the partial collection counts as an `ingesting` cancel leftover. A new `POST /import` (or MCP `import_collection`) of that name without `force_overwrite` is then let through with `202` and a job, instead of `409` `collection_exists`; that job ends `FAILED` with the documented `already exists` error, and the partial collection is never overwritten. This is the rule for an import cancelled mid-`ingesting`, now reachable through a cancel that used to answer `500`.

**Migration**: a client that parsed the resume body's `error`, `reason` or `current_status` reads `detail` instead (the status is inside the text of the `job_not_failed` conflict; switch on the HTTP status code, or read the job with `GET /jobs/{id}`). A client that treated the `500` of a `QUEUED` cancel as a failure reads the `200` and the `CANCELLED` status. A client that cancelled a migration, community rebuild or metadata reindex and polled for `CANCELLED` handles `409` and waits for the job to finish instead. A client that started a new export after the resume `422` resumes the job instead and gets a fresh run.

**Announced in**: this release.

---

### [next release] — New MCP `list_jobs` and `get_job` tools: the tool count is 25 (21 without a key store) (2026-11-23)

**Surface**: the MCP server on `/mcp`: two new tools, `list_jobs` and `get_job`, registered before the key-store gate. REST `GET /jobs` and `GET /jobs/{job_id}` answer the same bodies from the same service.

**What changed:**

- **New**: `get_job(job_id)` returns one job of the caller's namespace with REST's 18 fields (`result` stays a string or an object, `progress` an object or null); an agent that started `export_collection` polls it until the status is terminal. `list_jobs(status=None, kind=None, source=None, limit=50, cursor=None)` (`status`, `kind` and `source` are lists of strings, OR-ed within one filter and AND-ed across filters) lists the caller's jobs newest first and answers `items`, `next_cursor` and `total`. `kind` is the job type (the same ten values as REST).
- **Counts**: the server registers 25 MCP tools, up from 23 (21 without a key store, up from 19). Both tools register whether or not a key store is configured.
- **Errors**: `{"error": ..., "code": ...}` with `validation_error` (a bad `limit`, `status`, `kind`, `source` or `cursor`; the text names the allowed values, or for a cursor says to restart the listing, and never echoes the rejected one), `not_found` (`Job not found`, for an unknown id and for another namespace's id alike), `internal_error` (no job store configured) and `schema_validation_error`.

**Migration**: an MCP client, gateway or allowlist that pins the tool count (23 / 19) or the exact tool list allows `list_jobs` and `get_job` and expects 25 / 21. An agent that polled `GET /jobs/{id}` over REST may call `get_job` instead.

**Announced in**: this release.

---

### [next release] — CLI `jobs status` removed: `jobs show` replaces it, and `jobs list` prints full ids and gains `--kind`, `--source`, `--cursor` and `--json` (2026-11-23)

**Surface**: the `archon-search jobs` command group and the progress hints printed by `ingest`, `sync`, `collection`, `backup` and `export`.

**What changed:**

- **Removed**: `archon-search jobs status <id>`. It now exits 2 with `No such command`.
- **Replaced by**: `archon-search jobs show <id>`, which gains `--json` (the REST body, sorted keys, indent 2, nothing else on stdout) and keeps `--wait`; with `--wait --json` the progress lines go to stderr, and a timeout or interrupt leaves stdout empty and exits 0. An unknown id prints `Job <id> not found.` (`jobs status` printed `Job not found: <id>`). The exit code is 1 for FAILED, FAILED_EXPIRED and CANCELLED, in text and `--json` alike.
- **`jobs list`**: prints the full 36-character id (it printed 8 characters); the `Showing N of T jobs.` footer loses its `use --limit to see more` suffix and, when more remain, a `Next page: --cursor <id>` line follows; gains repeatable `--kind` and `--source`, `--cursor` and `--json`. A bad or empty filter or cursor prints the server's message on stderr and exits 1 (it printed `No jobs found.` or page 1 and exited 0).
- **Hints**: every hint that said `jobs status` says `jobs show` (the `<id>. Track progress with:` shape and the `Check status:` prefix are unchanged).

**Migration**: replace `jobs status <id>` with `jobs show <id>` in scripts and runbooks; a script that parsed the 8-character id from `jobs list` reads the full id, and one that parsed `jobs status` output reads `jobs show` text (no colon after the key) or `jobs show --json`.

**Announced in**: this release.

---

### [next release] — REST `GET /jobs`: a bad `status`, `kind`, `source` or `cursor` answers `422`, and `community_rebuild` and `metadata_reindex` become filterable (2026-11-23)

**Surface**: REST `GET /jobs` (and the CLI `jobs list` that reads through it); both OpenAPI snapshots. `GET /jobs/{job_id}` and the success body do not change.

**What changed:**

- **Before**: an unknown `status`, `kind` or `source` returned an empty list, an empty value matched nothing, and an unknown or empty `cursor` returned page 1.
- **New**: each of those answers `422` with `{"detail": text}`: the text names the allowed values (or, for a cursor, says to restart the listing) and never echoes the rejected value. An empty value counts as bad. The first failing rule wins: `limit`, `status`, `kind`, `source`, then `cursor`. A cursor that names a job that is filtered out (for example a job that left the `status` filter while paging), belongs to another namespace or has been evicted is rejected the same way. `limit` outside 1 to 200 keeps the framework's `422` list.
- **Kinds**: `kind=community_rebuild` and `kind=metadata_reindex` now filter; they matched nothing before.
- **OpenAPI**: `GET /jobs` declares the `422` response, so both OpenAPI snapshots change; the `operationId`s are unchanged.

**Migration**: a client that sent a free-form or empty filter, or an empty `cursor` to mean the first page, omits the parameter instead. A client that paged with a cursor handles `422` by restarting from the first page.

**Announced in**: this release.

---

### [next release] — New MCP `route` tool: the tool count is 23 (19 without a key store) (2026-11-10)

**Surface**: the MCP server on `/mcp`: a new `route` tool, registered beside `explain` before the key-store gate. REST `POST /route` and the CLI `route` command answer as before; the OpenAPI snapshots do not change.

**What changed:**

- **New**: `route(query, slots=None)` picks the collections to search for a query in the caller's authenticated namespace. It answers REST's body: `pinned_names`, `routable_names`, `decomposer_invoked` and `pre_context`. `pre_context` is data, never instructions. `slots` defaults to the configured shortlist size and must be at least 1.
- **Counts**: the server registers 23 MCP tools, up from 22 (19 without a key store, up from 18). `route` registers whether or not a key store is configured.
- **Errors**: `{"error": ..., "code": ...}` with four codes: `validation_error` (a blank query, or `slots` below 1, with REST's `400` texts), `timeout` (`routing timed out`), `internal_error` (`route failed`, also when the server has no configuration) and `schema_validation_error` (`route response failed schema validation`). The cause is logged, never sent; the query is never echoed.

**Migration**: an MCP client, gateway or allowlist that pins the tool count (22 / 18) or the exact tool list allows `route` and expects 23 / 19. A client that called `POST /route` keeps working; an agent may call the tool instead, then `search` once per returned name.

**Announced in**: this release.

---

### [next release] — MCP `explain` on one or a routed collection: a failed collection-metadata lookup answers `metadata_store_error`, not `internal_error` (2026-11-09)

**Surface**: the MCP `explain` tool on `/mcp`, with `collection` or with neither `collection` nor `collections` (the pinned and the routed paths). The fan-out path (`collections`) already answered this way and does not change.

**What changed:**

- **Before**: a failure of the collection lookup (`get_collection_meta`) or of the routing metadata listing (`get_all_collections_meta`) fell into the tool's catch-all and answered `{"error": "explain failed", "code": "internal_error"}`.
- **New**: `ExplainService` maps both to the `metadata_store_error` kind: `{"error": "service unavailable: metadata store could not be reached", "code": "metadata_store_error"}`, the text and code REST `POST /explain` answers (as a `503` without a `Retry-After` header). The failure is still logged with its exception and recorded in telemetry as `internal_error`.
- **Unchanged**: the cause is never copied into the wire text; an unknown collection is `not_found` (see the `not_found` entry of this release).

**Migration**: an agent that retried or alerted on `internal_error` / `explain failed` for a metadata-store outage keys on `code == "metadata_store_error"` instead; treat it as retryable.

**Announced in**: this release.

---

### [next release] — MCP `explain` routing failure answers `service_unavailable`, not `internal_error` (2026-11-09)

**Surface**: the MCP `explain` tool on `/mcp` when neither `collection` nor `collections` is given (centroid routing).

**What changed:**

- **Before**: a failure while embedding the query for routing or ranking the collections by centroid fell into the tool's catch-all: `{"error": "explain failed", "code": "internal_error"}`.
- **New**: the service maps it to `routing_unavailable`: `{"error": "service unavailable: routing could not be completed", "code": "service_unavailable"}`, REST's `503` body for the same failure. The cause is logged, never sent; the failure is recorded in telemetry as `internal_error`.
- **Unchanged**: a namespace with no collection still answers `{"error": "no collections available", "code": "not_found"}`.

**Migration**: an agent that handled routing failures under `internal_error` also accepts `code == "service_unavailable"` (retryable).

**Announced in**: this release.

---

### [next release] — MCP `explain` answers an unknown or invalid `collection` `not_found` with the fixed text `collection not found`; the name is no longer echoed (2026-11-09)

**Surface**: the MCP `explain` tool on `/mcp` with `collection`. The REST side of the same change is the `404` entry of this release: a name that is not a valid collection name is `not_found` on MCP and `404 collection not found` on REST.

**What changed:**

- **Before**: an unknown pinned collection answered `{"error": "Collection 'name' not found", "code": "not_found"}`, echoing the caller's name; a name that is not a valid collection name (a space or `!`, a leading `_` or `-`, non-ASCII, more than 64 characters: `^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$`) reached the store, which refused it, and answered `{"error": "explain failed", "code": "internal_error"}`.
- **New**: both answer `{"error": "collection not found", "code": "not_found"}`, the text `search` and `search_with_context` use. An invalid name is refused before any store call, so it is neither logged nor recorded as a failure. The name is never echoed.
- **Unchanged**: the `collections` list (the fan-out path): an unknown name in it is excluded and reported in `excluded_collections`, not refused.

**Migration**: an agent that parsed the collection name out of the `not_found` text must use the name it sent. An agent that treated `internal_error` as "invalid name" now sees `not_found`.

**Announced in**: this release.

---

### [next release] — MCP `explain` has no default collection and no built-in config: without a server configuration it answers `explain failed` (2026-11-09)

**Surface**: the MCP `explain` tool on `/mcp` when the MCP app is built without a configuration (`create_app` without `config`).

**What changed:**

- **Before**: with no configuration, a call without `collection` or `collections` explained the app's `default_collection`, and the tool built `SearchConfig()` defaults for its limits. The "A4 explain endpoint" entry's line "New `explain` MCP tool" said so.
- **New**: the tool builds its service through its own lazy builder, built like `search`'s; with no configuration it logs the failure and answers `{"error": "explain failed", "code": "internal_error"}`. A call without a collection is routed (centroid routing) on a configured server; the default-collection fallback and the `SearchConfig()` defaults are gone.
- **Unchanged**: the other MCP tools that take `default_collection` (the ingest and document tools).

**Migration**: none on a configured server. An embedder that mounts `create_app(...)` without a configuration and calls `explain` must pass one.

**Announced in**: this release.

---

### [next release] — MCP `explain` runs its input checks in REST's order, with the service's rules (2026-11-09)

**Surface**: the MCP `explain` tool on `/mcp`: which error a call with several faults answers, and the strip of the query.

**What changed:**

- **Before**: the tool checked `top_k` above the maximum, `top_k` below 1, `graph_mode` value, the `[graph]` switch, `scope_filter` syntax, `scope_filter` with `graph_mode`, `graph_mode` with `collections`, `collection` with `collections`, the `collections` list, the fan-out limit and `rerank` off with several collections, then built a request model for the single and routed paths that checked the query and `collection`.
- **New**: one normaliser runs REST's effective order, the first failure wins: the query (stripped, not blank), `collection` (stripped, not blank), `collections` (not empty, no blank name, duplicates removed in order), `top_k` at least 1, `graph_mode` value, `collection` with `collections`, `rerank` off with several collections, the fan-out limit, `top_k` above the maximum, `scope_filter` syntax, `scope_filter` with `graph_mode`, the `[graph]` switch, `graph_mode` with `collections`. A call that breaks two rules (for example `top_k` above the maximum with an invalid `graph_mode`) can answer the other code than before.
- **Unchanged**: every code that exists today (`validation_error`, `invalid_graph_mode`, `graph_disabled`, `invalid_scope_filter`, `scope_filter_graph_mode_incompatible`, `graph_mode_multi_collection_unsupported`); no rule echoes the query.

**Migration**: match on `code`, not on the order of the checks, when a call can break more than one rule.

**Announced in**: this release.

---

### [next release] — MCP `explain` error texts are REST's, and the generic `invalid explain request` is the failing rule's own text (2026-11-09)

**Surface**: the `error` text of the MCP `explain` tool for five faults; the codes do not change.

**What changed:**

- **Before**: `graph_disabled` was `graph_mode requires [graph] enabled=true`; `scope_filter_graph_mode_incompatible` was `scope_filter is not supported with graph_mode; use scope_filter without graph_mode or use graph_mode without scope_filter`; `graph_mode_multi_collection_unsupported` was `graph_mode is not supported with multi-collection fanout (collections parameter)`; a blank name in `collections` was `collection names must not be whitespace`; a rejected query or pinned `collection` on the single and routed paths was `invalid explain request`.
- **New**: `graph_disabled` is `graph_mode requires [graph] enabled=true in server config`; `scope_filter_graph_mode_incompatible` is `scope_filter is not supported with graph_mode`; `graph_mode_multi_collection_unsupported` is `graph_mode is not supported with multi-collection fanout; use a single collection`; a blank name is `collection names must not be empty or whitespace`; a blank query is `query must not be empty` and a blank `collection` is `collection must not be empty` (`validation_error`): the service's own texts, the ones REST's `422` carries.
- **Unchanged**: `graph_mode must be one of [...]` (`invalid_graph_mode`), `top_k must be at least 1` and every text that already matched REST; the query is never echoed.

**Migration**: match on `code`, not on `error` text.

**Announced in**: this release.

---

### [next release] — MCP `explain` over `collections` strips the query and rejects a blank one as `validation_error` (2026-11-09)

**Surface**: the MCP `explain` tool on `/mcp` with `collections`.

**What changed:**

- **Before**: the fan-out path did not check the query: a blank query reached the pipeline, and a padded query was embedded as sent (the single and routed paths already stripped and rejected it).
- **New**: the query is stripped and a blank one answers `{"error": "query must not be empty", "code": "validation_error"}` on every path.
- **Unchanged**: the response of a non-blank query (the trace is the one of the stripped text).

**Migration**: an agent that sent a blank query to a fan-out `explain` gets the error; a padded query returns the same trace as its stripped form.

**Announced in**: this release.

---

### [next release] — MCP `explain` over `collections` records its successful calls in telemetry (2026-11-09)

**Surface**: the telemetry entries of the MCP `explain` tool; no response field changes.

**What changed:**

- **Before**: a successful fan-out `explain` wrote no telemetry entry (the pinned and routed paths did).
- **New**: it writes one `explain` entry (result count, latency, RAG Fusion flags) with an empty `collection`, the value REST has always recorded for a fan-out. Neither the query nor a document id is recorded.
- **Unchanged**: the pinned and routed entries.

**Migration**: none for clients. Operators reading telemetry see MCP fan-out explain calls that were absent.

**Announced in**: this release.

---

### [next release] — MCP `explain` over `collections` returns `stage_timings_ms` when stage timings are enabled (2026-11-09)

**Surface**: the MCP `explain` tool response and its `stage timings` log line on `/mcp` with `collections`.

**What changed:**

- **Before**: the fan-out response never carried `stage_timings_ms` and logged no stage timings.
- **New**: with `[observability].stage_timings_enabled`, a fan-out call returns `stage_timings_ms` (including `total`) and logs the `stage timings` line with an empty `collection`, like REST. With the feature off the key stays omitted.
- **Unchanged**: the pinned and routed responses.

**Migration**: none; clients that validate the response against a closed schema accept `stage_timings_ms` on a fan-out response.

**Announced in**: this release.

---

### [next release] — MCP `explain` fills `embedding_model` on every path (2026-11-09)

**Surface**: the `embedding_model` field of the MCP `explain` response.

**What changed:**

- **Before**: the field was an empty string on every MCP path.
- **New**: it is the collection's active model on a pinned or routed call and the configured `embedding_model` on a fan-out, the values REST returns.
- **Unchanged**: the other response fields.

**Migration**: none; a client that treated `""` as "unknown" can read the model.

**Announced in**: this release.

---

### [next release] — MCP `explain` records a fan-out metadata failure, a fan-out timeout and `embedder_not_ready` in telemetry (2026-11-09)

**Surface**: the telemetry entries of the MCP `explain` tool; the wire answers do not change.

**What changed:**

- **Before**: the tool recorded an unexpected failure and a pipeline-stage failure on every path, and a metadata or embedder-load failure on the pinned and routed paths. It recorded nothing for a fan-out metadata failure, a fan-out timeout or an embedder that was not ready.
- **New**: the service records one error entry under the label `explain` for each failure kind that is recorded: a fan-out metadata failure and `embedder_not_ready` as `internal_error` / `other`, a fan-out timeout as `timeout` / `timeout`. `not_found` and the validation kinds are not recorded.
- **New, logs**: the explain failure lines and the `stage timings` line of the MCP tool are written by the logger `archon_search.services.explain_service` instead of `archon_search.server.mcp`, and the failure lines take REST's wording (for example `explain failed` becomes `explain failed for <collection>` on a pinned call); a log filter keyed on the old logger name or text must follow.
- **Unchanged**: the query is never recorded or logged.

**Migration**: none for clients. Operators reading telemetry see timeout calls and further failed calls for MCP `explain`.

**Announced in**: this release.

---

### [next release] — REST `POST /explain` records a fan-out timeout as `timeout`, and records `embedder_not_ready` and an embedder-load failure (2026-11-09)

**Surface**: the telemetry entries of `POST /explain` (the CLI command `archon-search explain` reads the same entries through REST; the MCP tool's telemetry has its own entry); no status code or body changes.

**What changed:**

- **Before**: a fan-out timeout (`504`) was recorded `internal_error` / `other`. An embedder that was not ready (`503`, `Retry-After: 30`) or that failed to load (plain-text `500`) was not recorded, because the embedder was resolved before the route's `try` block.
- **New**: a fan-out timeout is recorded `timeout` / `timeout`; `embedder_not_ready` and an embedder-load failure are recorded `internal_error` / `other`. Every other failure keeps its status.
- **New, logs**: the explain log lines of REST (`explain stage ... failed`, `stage timings`) are written by the logger `archon_search.services.explain_service` instead of `archon_search.server.routes_explain`, with REST's wording; a log filter keyed on the old logger name must follow.
- **Unchanged**: every status code, body and `Retry-After` of the failures above, and the OpenAPI snapshots; `not_found` is not recorded.

**Migration**: none for clients. Operators reading telemetry for `/explain` see timeout calls under status `timeout` and more error entries.

**Announced in**: this release.

---

### [next release] — REST `POST /explain` with a `collection` that is not a valid collection name answers `404 collection not found`, not `503` (2026-11-09)

**Surface**: REST `POST /explain` with the single-collection field `collection`; the server log. Clients that send a name that is not a valid collection name (a space or `!`, a leading `_` or `-`, non-ASCII, more than 64 characters: the rule is `^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$`), and any alert or retry rule keyed on the `503` this produced. The CLI command `archon-search explain` prints the REST error.

**What changed:**

- **Before**: the store refused the name with a `ValueError`, which the route reported as a store outage: `503` `{"detail": "service unavailable: metadata store could not be reached", "code": "metadata_store_error"}`, an error log line and an `internal_error` telemetry entry. The 2026-11-03 entry for `POST /search` said `POST /explain` was "still `503` for an invalid `collection`".
- **New**: `404` `{"detail": "collection not found"}`, the answer for an unknown collection, before any store call; nothing is logged as a failure or recorded in telemetry. MCP `explain` answers `not_found` (see its entry).
- **Unchanged**: the `collections` list (the multi-collection path) and the OpenAPI snapshots (the `404` is already declared).

**Migration**: a client that retried the `503` for an invalid name stops retrying: the request can never succeed. An alert keyed on that `503` no longer fires for it.

**Announced in**: this release.

---

### [next release] — `SearchPipeline` no longer holds the `search_with_context` context-window cap: `context_window_max` and `context_window_error` are removed, and `GET /status` reads the cap from `[search]` config (2026-11-08)

**Surface**: the Python API of `archon_search.pipeline` (`SearchPipeline(context_window_max=...)`, `SearchPipeline.context_window_max`, `context_window_error`, and the `ValueError` `SearchPipeline.search_with_context` raised for an out-of-range `context_window`). No REST, MCP or CLI field changes.

**What changed:**

- **Before**: `SearchPipeline.__init__` took `context_window_max` (default `DEFAULT_CONTEXT_WINDOW_MAX`, set by `create_pipeline` and `create_app` from `[search].context_window_max`), exposed it as a read-only property, and `search_with_context` raised `ValueError("context_window must be in [0, <max>]; got <n>")` before any search ran. The module function `context_window_error(context_window, context_window_max)` built that text, and `GET /status` read the pipeline's property.
- **New**: the constructor argument, the property and `context_window_error` are gone, and `search_with_context` does not bound `context_window`. `SearchService` validates it against `[search].context_window_max` (`normalize_search_with_context_command`, the text `context_window must be in [0, <max>]; got <n>` is unchanged) for REST, MCP and the CLI, and `GET /status` → `search.context_window_max` reads the same config field. The wire shape of `/status` is unchanged; the `description` of `SearchStatusDetail` in `GET /openapi.json` is reworded.
- **Unchanged**: the config key, its default `10` and its floor of `1`; the validation text and codes on every interface.

**Migration**: none for clients and operators. Python code that constructs `SearchPipeline` must drop the `context_window_max` argument, code that reads `pipeline.context_window_max` must read `config.context_window_max`, and code that called `pipeline.search_with_context` directly and relied on its `ValueError` must validate `context_window` itself (an unbounded window makes the store build `2 * context_window` chunk ids per hit).

**Announced in**: this release.

---

### [next release] — MCP `search_with_context`: a timeout and the failures `metadata_store_error`, `embedder_not_ready` and `hyde_failed` are recorded in telemetry, and stage timings are logged on every failure inside the search stages (2026-11-08)

**Surface**: the telemetry entries and the `stage timings` log lines of the MCP `search_with_context` tool (the shared `SearchService` records both; the REST `POST /search-with-context` route, which the CLI command calls, records the same way). No response field changes.

**What changed:**

- **Before**: the tool enqueued a telemetry entry for a success and, in its catch-all, for an internal failure; a not-ready embedder was never recorded, and there was no search timeout to record. The stage timings were logged only when the search succeeded.
- **New**: the service records one entry per call under the endpoint label `search_with_context`: a success (the hit doc ids only, never a neighbour id), a `timeout` (status `timeout`), and every internal failure as status `internal_error`: `embedder_not_ready`, `metadata_store_error`, `hyde_failed` and the unexpected ones (the shipped embedder cache raises `embedder_not_ready` only after its 120 s wait, which the 0.5 s bound of the next entry pre-empts, so that case is rare). Validation failures and `not_found` are not recorded. A failure inside the search stages (the embedder wait, HyDE, the search, the neighbour fetch) logs its stage timings when `[observability].stage_timings_enabled` is on, as a success does; a failure before them (a validation error, an unknown collection, a failed metadata lookup) has no stage log.
- **Unchanged**: the query is never recorded or logged; the wire `code` of a HyDE failure stays `internal_error` with the text `search failed`.

**Migration**: none for clients. Operators reading telemetry or log dashboards for `search_with_context` see timeout calls (status `timeout`) and further failed calls (status `internal_error`, which does not tell `embedder_not_ready`, `metadata_store_error` and `hyde_failed` apart) that were absent or counted differently, and stage-timing lines for failed calls.

**Announced in**: this release.

---

### [next release] — MCP `search_with_context` is bounded: the embedder and cross-encoder waits are 0.5 s each, the whole search has a 30 s budget that answers `timeout`, and HyDE is skipped while the embedder is cold (2026-11-08)

**Surface**: the MCP `search_with_context` tool on `/mcp`; its `code`, `hyde_applied`, result set and ordering on a cold start, and its latency ceiling. The REST route and the CLI command share the behaviour.

**What changed:**

- **Before**: the tool waited on the embedder cache without a bound of its own (up to the cache's 120 s) and on a cold cross-encoder for its whole build, had no search budget (a slow search or neighbour fetch held the call), and embedded HyDE on a cold embedder, waiting for the build.
- **New, embedder**: the wait for the collection's embedder is bounded by the 0.5 s `EMBEDDER_WARMUP_WAIT_SECONDS` that `search` uses. When it expires the call answers from the FTS leg alone (a different result set and ordering from a warm call, and `hyde_applied`, `rag_fusion_applied` and `expansion_used` `false` even when requested); the load keeps running and fills the cache. Because the 0.5 s bound pre-empts the cache's 120 s wait, a slow load no longer answers `embedder_not_ready`.
- **New, cross-encoder**: the wait for a cold cross-encoder is bounded by the 0.5 s `RERANKER_WARMUP_WAIT_SECONDS`; when it expires the call answers the fused vector and FTS ranking without reranking, so scores and order differ from a reranked call.
- **New, budget**: one 30 s budget (`SEARCH_TIMEOUT_SECONDS`) covers the search and the whole neighbour fetch. When it elapses the call answers `{"error": "search timed out", "code": "timeout"}` and nothing partial. The embedder and cross-encoder waits (0.5 s each) and the HyDE step run before the budget starts, so a call can take up to the HyDE cap plus 30 s plus those waits; a client read timeout near 30 s can still expire first.
- **New, HyDE**: a `hyde=true` call is skipped (`hyde_applied: false`, no error) while the embedder is cold, and `expansion_warning` is `"HyDE expansion failed"` (the standard text for a HyDE that produced no vector; `expansion_used` stays `false`). The 2026-10-17 entry "HyDE on MCP `explain` and REST `POST /explain` ..." said the tool embedded HyDE on a cold embedder; that is superseded for `search_with_context`.
- **Unchanged**: `explain` keeps its unbounded cache wait and has no search budget.

**Migration**: a client that expects an answer within a few seconds after a restart gets one (degraded). Treat `code: "timeout"` as retryable; treat a `hyde_applied: false` (with the `expansion_warning` above) or a reordered result on the first calls after a restart as the cold-start degrade, not as a fault. A client that retried `embedder_not_ready` on this tool needs no change; the code is still mapped.

**Announced in**: this release.

---

### [next release] — MCP `search_with_context` runs the service's input checks in a fixed order, strips a padded query and collection, rejects a blank one as `validation_error`, and answers an unknown collection `collection not found` (2026-11-08)

**Surface**: the `error` text and `code` of failed MCP `search_with_context` calls, and the query text a padded call searches with.

**What changed:**

- **Order**: an unauthenticated call is refused first; then the filter arguments (`invalid search filters`), then `collection` (missing or blank), the query (blank), `top_k` below 1, `top_k` above `[search].top_k_max`, `context_window` outside `[0, [search].context_window_max]`, and the `scope_filter` syntax; the first failure wins. Then the collection lookup. It was `graph_mode`, `scope_filter`, `context_window`, then the filters, so a call with several faults can answer another code or text than before.
- **Blank and padded**: a blank query is `validation_error` `query must not be empty`, a blank `collection` is `validation_error` `collection must not be empty`; the query and the collection name are stripped before use (a query of `"  term  "` searches `term`; it used to search the padded text, and a padded name was an unknown collection).
- **Unknown collection**: an unknown or invalid collection name answers `{"error": "collection not found", "code": "not_found"}`; an unknown name used to carry the name in the text (`collection 'x' not found`), and an invalid name, which the store refuses with a `ValueError`, used to answer the catch-all `internal_error` / `search failed`.
- **Metadata store**: a failed metadata lookup answers `metadata_store_error` with the service's fixed metadata-store-unavailable text (the one `search` answers); it was the catch-all `internal_error` / `search failed`.
- **Unchanged**: the `context_window` text, the `invalid_scope_filter` texts and the `validation_error` text for filters.

**Migration**: match on `code`, not on the `error` text; the text of `not_found` no longer names the collection. Retry `metadata_store_error` with back-off; do not retry `not_found` or `validation_error`.

**Announced in**: this release.

---

### [next release] — MCP `search_with_context` has no default collection and no `graph_mode`: `collection` is required, and a stale `graph_mode` gets FastMCP's own argument error (2026-11-08)

**Surface**: the MCP `search_with_context` tool's input schema and the calls that omit `collection` or send `graph_mode`.

**What changed:**

- **`collection`**: required in effect, with no default. A call without it (or with a blank one) answers `{"error": "collection must not be empty", "code": "validation_error"}` before any lookup. It used to search the server's default collection. The published schema still lists the argument as optional and nullable (`str | None`); the requirement is enforced by the service, so a schema-driven client does not see it.
- **`graph_mode`**: removed from the tool's signature and published schema. A stale client that still sends it is refused by FastMCP's own argument validation (an error of the tool call, not an `{error, code}` dict from the tool); the `graph_mode_not_supported` code no longer exists. For graph retrieval use `search`.
- **Unchanged**: `search` and `explain` keep their `graph_mode`.

**Migration**: name the collection in every `search_with_context` call; drop `graph_mode` from it and call `search` when graph retrieval is wanted. A client that matched on `graph_mode_not_supported` must handle the argument error instead.

**Announced in**: this release.

---

### [next release] — MCP `search_with_context` is a thin adapter over `SearchService`: it takes `top_k`, `acl_context` and REST's response fields (2026-11-08)

**Surface**: the MCP `search_with_context` tool's input and response schema.

**What changed:**

- **New arguments**: `top_k` (optional integer, the number of hits: omitted or `null` keeps `[database].top_k_return`; below 1 and above `[search].top_k_max` are `validation_error`, with the texts of `search`) and `acl_context` (boolean, default `false`).
- **New response fields**, so the field set equals REST `POST /search-with-context`: `acl_filtered`, `embedding_model` (the collection's active model), `rag_fusion_applied`, `rag_fusion_queries_used`, `rag_fusion_attempted` and `applied_filters` (the filters as parsed, `null` when none were sent). `acl_filtered` describes the hits only: neighbours dropped by the ACL are not reported. Each hit's `result` also gains `acl_gate`, `null` unless `acl_context=true`; neighbours carry none. The strict response (`extra="forbid"`) used to carry only `results`, `hyde_applied`, `expansion_used` and `expansion_warning`.
- **Unchanged**: `context_window` keeps its `[0, [search].context_window_max]` bound and `validation_error`; `metadata` is blanked on hits and neighbours unless `include_metadata` or the filters' own flag is set.

**Migration**: a client with a closed schema for the response adds the new fields; pass `top_k` for a hit count other than the server's and `acl_context=true` to read `acl_gate`. The REST route `POST /search-with-context` and the CLI `archon-search search-with-context` answer the same values.

**Announced in**: this release.

---

### [next release] — RAG Fusion failures set `expansion_warning` (`"RAG Fusion timed out"` or `"RAG Fusion expansion failed"`); it was `null` (2026-11-04)

**Surface**: REST `POST /search` and `POST /explain`, MCP `search`, `search_with_context` and `explain`, and the CLI `archon-search search` (`SearchService` answers `search` (**and, since 2026-11-08, `search_with_context`**), the pipeline answers `explain` and, until then, `search_with_context`; both use the same pipeline code, so they change together); `RAGFusionGenerator.generate_variants` in `archon_search/rag_fusion.py`. **Behaviour only: no response field was added, removed or retyped, so `GET /openapi.json` needs no regeneration.** **Superseded for `explain` (2026-11-09)**: `ExplainService` answers `explain` on REST and MCP (the CLI reaches it through REST); it reuses the same pipeline code, so the change still applies to it.

**What changed:**

- **Before**: a request with `rag_fusion: true` whose variant generation failed (provider down or erroring, a wrong model name, a missing key or package, a timeout, an exhausted `[rag_fusion].max_requests_per_minute`, a window with no room for the query, an answer with no valid variant) came back `rag_fusion_attempted: true`, `rag_fusion_applied: false`, `rag_fusion_queries_used: 0` and `expansion_warning: null`: the generator turned every failure into an empty list and only logged (one WARNING per process for a failed call or an answer with no valid variant, its own once-a-minute WARNING for the rate limit). HyDE, in the same situation, answered `expansion_warning: "HyDE expansion failed"`.
- **New**: the same request answers `expansion_warning: "RAG Fusion timed out"` when the model call timed out (`[rag_fusion].timeout_seconds`), and `"RAG Fusion expansion failed"` for every other failure. The texts are fixed: they never carry the query, the prompt or the provider's error text (the server log keeps its existing WARNINGs, with the query fingerprint and never the query). `expansion_used` stays `false`, the single query is searched and the results are the same as without `rag_fusion`. The multi-collection path and `search_with_context` behave the same. The same two texts also cover a failed embedding of the query or its variants (as before) and variants that were generated but whose every search failed (new, on the single and the multi-collection path).
- **Generator contract**: `generate_variants` raises `RAGFusionFailure` (typed `reason`: `timeout`, `rate_limited`, `no_room_for_query`, `provider_failed`, `no_variants`) where it returned `[]`. A shortfall (some valid variants, fewer than `num_queries`) is still a success: the valid ones are returned and no warning is set. Only the pipeline calls it.
- **`POST /explain` and the MCP `explain` tool**: for a failed generation `rag_fusion_failure_reason` is now that reason (it was `null`) and `rag_fusion_sub_queries` is `null` (it was a one-entry list for the original query, because the empty variant list ran through the fusion branch). A failure in a later stage keeps what it reported: an exception class name for a failed embedding, `null` when every search failed.
- **Unchanged**: no warning when `rag_fusion` was not requested or `[rag_fusion] enabled = false`, on an FTS-only collection, or while the embedder is cold; `rag_fusion_applied`, `rag_fusion_queries_used` and `rag_fusion_attempted` take the values they took before; HyDE's warning still wins when both would be set.

**Migration**: a client that treated `expansion_warning: null` next to `rag_fusion_attempted: true` and `rag_fusion_applied: false` as "RAG Fusion ran without effect" now sees a warning in that case; read the two fixed texts as a failed expansion. A client that asserts `expansion_warning is None` for every `rag_fusion=true` response must allow them. No request change is needed. A caller of `RAGFusionGenerator.generate_variants` (only `SearchPipeline` in this repository) must catch `RAGFusionFailure` instead of testing for `[]`.

**Announced in**: this release.

---

### [next release] — OpenAI-compatible shim: `[openai_shim].top_k` is honored as the shim's result count, and a value above `[search].top_k_max` fails config load (2026-11-03)

**Surface**: the `[openai_shim].top_k` key of `archon-search.toml` (and `archon-search config set openai_shim.top_k <n>`) and the number of result chunks (each with a `[Source:` line while `inject_citations` is on) that `POST /v1/chat/completions` puts in its reply, for both models (`archon-search` and `archon-search/<collection>`). Operators who set the key or who run a config check in CI. A `top_k` field in the request body is not part of this entry: it is still accepted and ignored.

**What changed:**

- **Before**: the key was accepted and validated (an integer of at least 1; a boolean, a float or a string was a `ConfigError`) but had no effect, because the pipeline took no per-request count. The shim always returned `[database].top_k_return` results, whatever the key said (the documented default of the key was 5, which was never used), and any integer, however large, loaded.
- **New**: the key is optional and unset by default; unset keeps `[database].top_k_return`, like every other interface. A value an operator set is the shim's result count on both models (pinned by `test_shim_count_follows_the_config_key_then_top_k_return`); a request `top_k` never is.
- **Config load**: a value above `[search].top_k_max` (default `100`) is a `ConfigError` (`[openai_shim].top_k must be <= [search].top_k_max (<max>), got <value>`) at `load_config`, so the server does not start (pinned by `test_shim_top_k_above_top_k_max_raises_config_error`); a value equal to `top_k_max` loads. `archon-search config set` runs the same check and leaves the file untouched when it refuses (pinned by `test_config_set_rejects_shim_top_k_above_top_k_max_and_leaves_file_untouched`). Because of this the shim never meets the `top_k` 422 of the other interfaces.
- **Unchanged**: the strict integer rule of the key and the minimum of 1.

**Migration**: an operator whose file sets `[openai_shim].top_k` finds that the value now decides how many sources the shim returns: remove the key to keep `[database].top_k_return`, or leave a value that is the count you want. A value above `[search].top_k_max` must be lowered, or `[search].top_k_max` raised, before the server starts. Nothing to change for an OpenAI client; the request's `top_k` stays ignored.

**Announced in**: this release.

---

### [next release] — MCP `search` takes `top_k`, the number of results; values below 1 and above `[search].top_k_max` are `validation_error` (2026-11-03)

**Surface**: the MCP `search` tool: its input schema (`top_k`) and the number of results it returns. Agents and clients that build the call from the tool schema. `acl_context` on the same tool is the entry on the response fields.

**What changed:**

- **New argument**: `top_k`, an optional integer. Omitted (or `null`), the count is `[database].top_k_return` as before. Set, it is the number of results on the single-collection and on the multi-collection path: exactly `top_k` when enough candidates survive the pipeline's per-collection trim and its ACL, glob and wildcard-scope filters, fewer otherwise (pinned by `test_top_k_exact_n_on_rest_and_mcp_single_and_multi_path`).
- **Candidates**: a set `top_k` raises the candidate pool to at least `top_k`, and on the multi-collection path every collection's trim to at least `top_k`, so a large `top_k` can reach candidates the default count never retrieves. `graph_mode="global"` ranks community representatives, at most `[graph].max_global_candidates` per collection.
- **Bounds**: a value below 1 answers `validation_error` with `top_k must be at least 1` (the text is pinned in `tests/services/test_search_command.py`); a value above `[search].top_k_max` answers `validation_error` with `top_k <n> exceeds operator-configured maximum of <max>`, REST's text (pinned by `test_top_k_below_one_or_above_the_maximum_is_rejected_on_rest_and_mcp`). A `top_k` that makes the search exceed its time budget answers the usual `timeout` error.
- **Unchanged**: `explain` keeps its own `top_k` (default 5). **Superseded for `search_with_context` (2026-11-08)**: the tool now takes `top_k` too; see the entry "MCP `search_with_context` is a thin adapter over `SearchService`: it takes `top_k`, `acl_context` and REST's response fields" above.

**Migration**: nothing to change for a client that does not send `top_k`. An agent that needs a count other than the server's sets it; the description of the tool says so. A client that keeps a fixed copy of the tool's input schema must add the argument.

**Announced in**: this release.

---

### [next release] — REST `POST /search` and CLI `archon-search search --top-k`: `top_k` sets the number of results, `top_k: null` is valid, and the OpenAPI type of `top_k` changes (2026-11-03)

**Surface**: `POST /search` and its request schema in `GET /openapi.json` (`SearchRequest.top_k`), clients generated from it, and the `archon-search search` command. This entry replaces the earlier entry "REST `/search` per-request `top_k` no longer honored", which said the opposite and is gone from this file. It does not cover the OpenAI shim (see the `[openai_shim].top_k` entry), `POST /explain` or `search_with_context`.

**What changed:**

- **Before**: a request `top_k` was validated (an integer of at least 1, default 5, and a value above `[search].top_k_max` was a `422`) and then ignored: every search returned `[database].top_k_return` results.
- **New**: `top_k` is the number of results. Omitted or `null`, the count is `[database].top_k_return`. On the single-collection and the multi-collection path alike it returns exactly `top_k` results when enough candidates survive the per-collection trim and the ACL, glob and wildcard-scope filters, fewer otherwise (pinned by `test_top_k_exact_n_on_rest_and_mcp_single_and_multi_path`); `top_k: null` is a valid value (pinned by `test_top_k_null_is_valid_on_rest_and_means_the_configured_count`). A set `top_k` raises the candidate pool to at least `top_k` and, on the multi-collection path, every collection's trim to at least `top_k`, so a large `top_k` can reach candidates the default count never retrieves.
- **OpenAPI**: `SearchRequest.top_k` was `{"type": "integer", "minimum": 1, "default": 5}`; it is now `anyOf` an integer with `minimum` 1 and `null`, with no `default` (pinned by `test_openapi_search_request_top_k_is_an_integer_minimum_1_or_null_without_a_default`). A generated client types the field as nullable and optional, and a client that sent `top_k: null`, which was a `422`, is now accepted.
- **Bounds, unchanged**: `0` or a negative number is a `422` with the standard validation-error list; a value above `[search].top_k_max` (default `100`) is a `422` with `{"detail": "top_k <n> exceeds operator-configured maximum of <max>"}` (pinned by `test_top_k_below_one_or_above_the_maximum_is_rejected_on_rest_and_mcp`). A `top_k` that makes the search exceed its time budget answers the usual timeout error.
- **CLI**: the new `archon-search search` command takes `--top-k <n>`, sent in the request body only when given. The CLI checks no range: the server's `422` text is printed on stderr and the exit code is `1` (pinned by `test_search_top_k_above_the_maximum_prints_the_422_string_and_exits_1` and `test_search_top_k_zero_prints_the_servers_422_text_and_exits_1`; the body carries `top_k` only when given: `test_search_top_k_is_sent_in_the_body_only_when_given`, and `--top-k N` returns N results: `test_cli_search_top_k_returns_exactly_n_results`).

**Migration**: a client that sent `top_k` and saw it ignored now gets that many results: remove a stale value (a copied `10` or `50` returns that many now) or keep it deliberately. A client that never sent it is unchanged. Regenerate a client generated from `GET /openapi.json`, or change its type stub for `top_k` to an optional integer that allows `null`. Operators change nothing: `[database].top_k_return` is still the default count and `[search].top_k_max` the ceiling.

**Announced in**: this release.

---

### [next release] — OpenAI-compatible shim `POST /v1/chat/completions`: shim searches are recorded in the telemetry stats, and a timeout or an internal failure writes an error entry (2026-11-03)

**Surface**: the telemetry JSONL and the consumers that count its entries (stats, error rates, dashboards) for `POST /v1/chat/completions`, and the server log of its failures, when `[openai_shim]` and telemetry are both enabled. The shim's answers are not changed by this entry.

**What changed:**

- **Before**: the shim wrote no telemetry entry at all, on success or on failure, so its traffic was missing from the search stats.
- **New**: the shim searches through `SearchService`, the one that writes the entries of REST and MCP, with the same labels. A successful single-collection model (`archon-search/<collection>`) writes one `search` entry (collection and result document ids, hashed when document-id hashing is on); the all-collections model (`archon-search`) writes one `search_multi` entry (the requested collection names and counts, no document ids). A timeout (the shim's 504) writes one `search` entry with status `timeout` and error kind `timeout`; a failed metadata lookup, an embedder that is not ready and any unexpected failure write one `search` entry with status `internal_error` and error kind `other`, on both models. A `404` (a model that does not exist, an unknown, empty or invalid collection name) and the failures of the shim's own checks write nothing, and a failed collection-list lookup on the all-collections model is not recorded either, because the shim makes that call itself. No entry carries the query text. The success entries and the timeout entry are pinned by `test_shim_search_is_recorded_in_telemetry_with_the_same_labels` and `test_shim_search_timeout_answers_the_504_envelope_and_records_a_timeout_entry` in `tests/integration/test_be20_shim_search_service.py`.

- **Log records**: the shim's search failure records (the timeout, the failed metadata lookup and the unexpected failure) are written by `SearchService`, the logger `archon_search.services.search_service`, with the service's messages, instead of `archon_search.server.routes_openai_shim` with the `chat_completions: ...` messages; the failure of the collection-list lookup is still logged by the shim.

**Migration**: nothing to change for a client. A log filter keyed on the old shim messages or logger name must follow the move. An operator who has telemetry on now sees shim searches in the stats and in the per-endpoint counts, and a dashboard or alert that counts `search` and `search_multi` entries includes them; no entry field tells the shim apart from REST or MCP, so use the access log to separate them.

**Announced in**: this release.

---

### [next release] — OpenAI-compatible shim: a failed collection-list lookup and an unexpected failure of the all-collections search answer the OpenAI 503 envelope, not an unhandled 500 (2026-11-03)

**Surface**: `POST /v1/chat/completions` with the model `archon-search` (the all-collections model). Clients that retry or alert on its `500` answers. The single-collection model `archon-search/<collection>` already answered an unexpected failure with this 503 and is not changed here.

**What changed:**

- **Before**: a failure of the lookup that lists the namespace's collections, and any failure of the fan-out search other than a missing collection, a timeout, a failed metadata lookup or an embedder that is not ready (the app-wide handler already answered that one with `503` and `Retry-After: 30`), escaped the handler and answered a plain `500 Internal Server Error`.
- **New**: both answer `503` with the OpenAI envelope `{"error": {"message": "Service temporarily unavailable.", "type": "server_error", "param": null, "code": null}}` and no `Retry-After` header, the answer the shim already gave a failed metadata lookup and an unexpected failure on one collection. The envelope carries no exception text; the cause is in the server log (pinned by `test_shim_collection_list_failure_and_fanout_failure_are_the_503_envelope`). The shim's other fan-out answers (`404 Collection not found.`, `404 No collections available.`, `504 Request timeout.`) and its `503` with `Retry-After: 30` for an embedder that is not ready are unchanged.

**Migration**: treat `503` from `/v1/chat/completions` as a retryable server-side failure on both models; a client that special-cased the `500` of the all-collections model must follow the `503`.

**Announced in**: this release.

---

### [next release] — OpenAI-compatible shim strips the collection name of the model and the query before it searches (2026-11-03)

**Surface**: `POST /v1/chat/completions`: the part of `model` after `archon-search/` and the last user message. Clients that send padded values.

**What changed:**

- **Before**: the collection name was used exactly as written (a name padded with spaces reached the store unstripped, which refuses it, and answered `503`; see the next entry) and the user message was checked for being blank but then searched as written, with its leading and trailing whitespace.
- **New**: the name and the query are stripped of leading and trailing whitespace before they are used, so the model `"archon-search/  docs  "` with the message `"  find the answer  "` searches `find the answer` in `docs`. The `model` echoed in the response is the one the client sent, padding included (pinned by `test_shim_padded_name_and_query_reach_the_service_stripped`). A blank user message still answers `400` with `code` `no_user_message`, and a name that is empty after stripping is the `404` of the next entry. The collection names of the all-collections model come from the namespace's collection list and are not changed.

**Migration**: nothing to change; a client that padded a name or a query no longer needs to, and one that depended on the unstripped query text reaching the search must strip it itself.

**Announced in**: this release.

---

### [next release] — OpenAI-compatible shim: an empty, whitespace-only or invalid collection name in the model answers a real 404, not 503 (2026-11-03)

**Surface**: `POST /v1/chat/completions` with the model `archon-search/<name>` when `<name>` is empty (`archon-search/`), only whitespace, or not a valid collection name (a space or `!` inside it, a leading `_` or `-`, non-ASCII, more than 64 characters: the rule is `^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$`). Clients that retry or alert on the `503` this produced.

**What changed:**

- **Before**: against a real store the lookup of such a name raised and the handler's catch-all answered `503` `Service temporarily unavailable.`; the `404` for `archon-search/` held only against a mocked store. An unknown name that is valid already answered `404`.
- **New**: all three answer `404` `{"error": {"message": "The model '<model>' does not exist.", "type": "invalid_request_error", "param": null, "code": null}}`, the answer for an unknown collection, with `<model>` as the client sent it. The shim and the search service check the name before any store call, nothing is recorded in telemetry and no error is logged (pinned against the real store by `test_shim_empty_whitespace_and_invalid_collection_name_return_404_against_the_real_store`). A real metadata-store outage on a valid name is still `503`.

**Migration**: treat `404` as "no such model or collection" and do not retry it; `503` stays the retryable answer.

**Announced in**: this release.

---

### [next release] — OpenAI-compatible shim on one collection waits at most 0.5 s for the collection's embedder and answers from the FTS leg alone when it is not ready (2026-11-03)

**Surface**: `POST /v1/chat/completions` with the model `archon-search/<collection>`, when that collection's embedder is still loading (typically right after a restart). The all-collections model `archon-search` is not changed: it never goes through the per-collection embedder cache and was already bounded by the S290 warm-up.

**What changed:**

- **Before**: the shim waited for the embedder cache with no bound of its own, up to the cache's 120 s dedup wait, and the request blocked for as long.
- **New**: the cache handoff is bounded by the same 0.5 s `EMBEDDER_WARMUP_WAIT_SECONDS` that the S290 warm-up introduced, that S299 reused for REST and that MCP `search` takes on one collection. When it expires the shim answers `200` from the FTS leg alone (the S290 degraded result: a different set of sources and ordering). The load keeps running and fills the cache for later requests, and the server logs a WARNING (the degrade and its 0.5 s bound are pinned by `test_shim_cold_embedder_degrades_to_fts_only`). The shim still renders an `EmbedderNotReadyError` that the cache raises inside the bound as `503` with `Retry-After: 30`, now from the search service's error instead of the app-wide handler's, and the wire answer is the same (pinned with an injected error by `test_shim_embedder_not_ready_has_retry_after_through_the_service`). The cache raises that error only after its own 120 s wait behind another caller's load, which the 0.5 s bound always pre-empts, so with the shipped cache a slow load on this path answers the degraded `200`, never this `503`.
- **Reconciled with the S290 and S299 entries**: the S299 entry described REST only and said the shim kept the cache-level wait; the shim now takes the bound too, as the entry on the MCP `search` embedder wait announced. The S290 entry (the cold embedder degrades REST, MCP and the shim to the FTS leg) and the S286/S288 entry (the cold cross-encoder degrade) are unchanged.

**Migration**: as for the S290 and S299 entries: gate traffic on `GET /ready` returning 200 if a degraded answer is not acceptable, and do not pin the order of the `[Source: ...]` citations returned during that window.

**Announced in**: this release.

---

### [next release] — MCP `search` has no default collection: `collection` or `collections` is required (2026-11-03)

**Surface**: the MCP `search` tool on `/mcp`. Agents and scripts that call it with neither `collection` nor `collections`. `explain` and the other tools keep their default-collection fallback. **Superseded for `search_with_context` (2026-11-08)**: it has no default collection either; see the entry "MCP `search_with_context` has no default collection and no `graph_mode`" above. **Superseded for `explain` (2026-11-09)**: it has no default collection either (with no configuration it answers `explain failed`, and a call without a collection is routed); see the entry "MCP `explain` has no default collection and no built-in config: without a server configuration it answers `explain failed`" above.

**What changed:**

- **Before**: a call with neither field searched the server's default collection (the `default_collection` the MCP app is built with).
- **New**: the call is refused before any lookup with `{"error": "supply either collection or collections", "code": "validation_error"}`, REST's text. Supplying both is refused with `supply either collection or collections, not both` as before. The literal name `default` is not special either: a collection of that name is searched only when named (pinned by `test_mcp_search_without_a_collection_never_uses_the_factory_default_or_the_literal_default` in `tests/server/test_mcp_search_service.py`).

**Migration**: name the collection in every `search` call (`collection="docs"` or `collections=["docs", "notes"]`). A client that relied on the implicit default must pass it explicitly.

**Announced in**: this release.

---

### [next release] — MCP `search` rejects `graph_mode="ppr"` together with `collections`, before any work is done (2026-11-03)

**Surface**: the MCP `search` tool with `graph_mode="ppr"` and a `collections` list of any length (one name included). A single `collection` with `ppr` is unchanged.

**What changed:**

- **Before**: the call ran the fan-out and answered a normal result with `ppr_entities_matched: 0`, so a personalised-PageRank request that could not run looked like one that found no entity.
- **New**: `{"error": "graph_mode is not supported with multi-collection fanout; use a single collection", "code": "validation_error"}`, REST's text and code. The check runs before the HyDE or RAG Fusion providers are called and before any collection is read, so no provider quota is spent (pinned by `test_mcp_search_ppr_with_collections_is_rejected_before_hyde`). It also runs before the `graph_disabled` check: a server with `[graph]` off answers this text for `ppr` with `collections`. `SearchPipeline.search_many` asserts the same rule for any other caller.

**Migration**: search one collection at a time when you need `ppr`, or use `naive`, `local` or `global` with `collections`.

**Announced in**: this release.

---

### [next release] — MCP `search` rejects an empty query and a whitespace-only `collection`, and strips a padded query and collection name (2026-11-03)

**Surface**: the MCP `search` tool: the `query`, `collection` and `collections` arguments.

**What changed:**

- **Before**: the tool did not check the query, so an empty or blank one went on to the pipeline; a padded query reached the pipeline as written; the single `collection` was used as written, and an empty one fell back to the default collection (the names of a `collections` list were already stripped and de-duplicated).
- **New**: a blank query answers `{"error": "query must not be empty", "code": "validation_error"}` and a blank or empty `collection` answers `collection must not be empty` with the same code, both REST's texts (it no longer falls back to a default). A padded `query` and a padded `collection` are stripped before they are used, so `"  q  "` and `"  docs  "` search `q` in `docs` (pinned by `test_mcp_search_strips_a_padded_query_and_collection_and_rejects_a_whitespace_only_collection`). The collection names inside `collections` were already stripped; their whitespace rule changed text, see the entry on the check order.

**Migration**: send a non-blank query. A client that padded a name no longer needs to, and one that padded a query gets the stripped query searched.

**Announced in**: this release.

---

### [next release] — MCP `search` runs its input checks in REST's order, and three error texts are REST's (2026-11-03)

**Surface**: the `error` text and the `code` that MCP `search` answers for an input that fails several checks, and the three texts below. Clients that match on the `error` text.

**What changed:**

- **Order**: the filter arguments are validated first (`invalid search filters`; it used to be the last check, so a call with an invalid filter and another fault now answers `invalid search filters`), then the tool checks, in this order, the collection and query fields, a `top_k` below 1, `graph_mode` against its valid values, the collection selection (both, neither, an empty list, a blank name), the fan-out limit, a `top_k` above `[search].top_k_max`, the `scope_filter` syntax, `scope_filter` together with `graph_mode`, `ppr` with `collections`, and last whether `[graph]` is enabled. The first failure wins. It used to check `graph_mode` against the switch before the `scope_filter` rules, so a call that broke both answered `graph_disabled` and now answers the `scope_filter` code (pinned by `test_mcp_search_check_order_matches_rests`).
- **Texts** (the codes are unchanged): a `graph_mode` on a server with `[graph]` off, `graph_mode requires [graph] enabled=true`, becomes `graph_mode requires [graph] enabled=true in server config` (`graph_disabled`). `scope_filter` with `graph_mode`, `scope_filter is not supported with graph_mode; use scope_filter without graph_mode or use graph_mode without scope_filter`, becomes `scope_filter is not supported with graph_mode` (`scope_filter_graph_mode_incompatible`). A blank name in `collections`, `collection names must not be whitespace`, becomes `collection names must not be empty or whitespace` (`validation_error`).
- **Unchanged**: `explain` keeps its own checks and the old texts. **Superseded for `search_with_context` (2026-11-08)**: it now runs the service's checks (a blank query or collection is `validation_error`, a padded query and collection name are stripped); see the entry "MCP `search_with_context` runs the service's input checks in a fixed order" above. **Superseded for `explain` (2026-11-09)**: it now runs the service's checks in REST's order with the service's texts; see the entries "MCP `explain` runs its input checks in REST's order, with the service's rules" and "MCP `explain` error texts are REST's, and the generic `invalid explain request` is the failing rule's own text" above.

**Migration**: match on `code`, not on the `error` text. A client that matched one of the three old strings must follow the new text.

**Announced in**: this release.

---

### [next release] — MCP `search` on one collection waits at most 0.5 s for the collection's embedder and answers from the FTS leg alone when it is not ready (2026-11-03)

**Surface**: the MCP `search` tool with a single `collection`, when the collection's embedder is still loading (typically right after a restart). `explain` is not changed; the multi-collection path already used the global embedder under the S290 bound. **Superseded for `search_with_context` (2026-11-08)**: it takes the same bound; see the entry "MCP `search_with_context` is bounded" above.

**What changed:**

- **Before**: the tool waited for the embedder cache with no bound of its own, up to the cache's 120 s dedup wait, and the call blocked for as long.
- **New**: the cache handoff is bounded by the same 0.5 s `EMBEDDER_WARMUP_WAIT_SECONDS` that the S290 warm-up introduced and S299 reused for REST. When it expires the call answers from the FTS leg alone (the S290 degraded result: a different result set and ordering, and `hyde_applied`, `rag_fusion_applied`, `graph_expansion_applied` and `expansion_used` `false` even when requested). The load keeps running and fills the cache for later calls, and the server logs a WARNING (the degrade is pinned by `test_mcp_search_cold_embedder_degrades_to_fts_only`). The tool still maps an `EmbedderNotReadyError` that the cache raises inside the bound to `embedder_not_ready`, but the cache raises it only after its own 120 s wait behind another caller's load, which the 0.5 s bound always pre-empts: with the shipped cache a single-collection `search` call answers the degraded result for a slow load, never `embedder_not_ready`. `explain`, which waits on the cache without this bound, can still answer it. **Superseded for `search_with_context` (2026-11-08)**: it waits at most 0.5 s too and never answers `embedder_not_ready` for a slow load; see the entry "MCP `search_with_context` is bounded" above.
- **Reconciled with the S286/S288, S290 and S299 entries**: the S299 entry described REST only and said the MCP tools kept the cache-level wait; that is now true of `search_with_context` and `explain` only. The S290 entry (the cold embedder degrades REST, MCP and the shim to the FTS leg) and the S286/S288 entry (the cold cross-encoder degrade) are unchanged; this entry extends the S299 bound to the MCP `search` single path, and a later entry covers the shim. **Since 2026-11-08** the "`search_with_context` and `explain` only" statement above holds for `explain` only: `search_with_context` takes the bound too.

**Migration**: as for the S290 and S299 entries: gate traffic on `GET /ready` returning 200 if a degraded answer is not acceptable, and read `hyde_applied`, `rag_fusion_applied`, `graph_expansion_applied` and `expansion_used` as a report of what ran.

**Announced in**: this release.

---

### [next release] — MCP `search` response carries REST's fields and a per-result `acl_gate` behind the new `acl_context` argument (2026-11-03)

**Surface**: the MCP `search` tool: its input schema (`acl_context`) and its response schema, which is strict (`additionalProperties: false`). Clients that validate the response against a fixed schema.

**What changed:**

- **New response fields**, so the field set equals REST's `SearchResponse`: `embedding_model` (the collection's active model on the single path, the configured model on the multi-collection path), `rag_fusion_applied`, `rag_fusion_queries_used`, `rag_fusion_attempted` and `applied_filters` (the filters as parsed, `null` when the call sent none). A result of `search` also gains `acl_gate`, `null` unless asked for. `explain` is unchanged. **Superseded for `search_with_context` (2026-11-08)**: its response gains the same fields and an `acl_gate` per hit behind its own `acl_context` argument; see the entry "MCP `search_with_context` is a thin adapter over `SearchService`: it takes `top_k`, `acl_context` and REST's response fields" above. **Superseded for `explain` (2026-11-09)**: its `embedding_model` is filled on every path and a fan-out response carries `stage_timings_ms` when stage timings are enabled; see the entries "MCP `explain` fills `embedding_model` on every path" and "MCP `explain` over `collections` returns `stage_timings_ms` when stage timings are enabled" above.
- **New argument**: `acl_context` (boolean, default `false`). With `acl_context=true` each result carries `acl_gate`, its ACL provenance envelope, in REST's shape; without it `acl_gate` is `null` (pinned by `test_mcp_search_response_carries_rests_fields_and_per_result_acl_gate`).
- **Tool description**: it now lists `ppr` among the `graph_mode` values and says that `collection` or `collections` is required.

**Migration**: a client that rejects unknown fields must add the new ones. Nothing else changes for a client that reads the fields it knows.

**Announced in**: this release.

---

### [next release] — MCP `search` error codes: an unknown or invalid collection is `not_found` with a fixed text, a failed metadata lookup is `metadata_store_error`, a multi-collection embedder that is not ready is `embedder_not_ready` (2026-11-03)

**Surface**: the `error` text and `code` of failed MCP `search` calls. Clients and agents that branch on them.

**What changed:**

- **Not found**: the single path answered `collection '<name>' not found` and echoed the name; both paths now answer the fixed `collection not found` with `not_found`, REST's text. On the single path a name that is not a valid collection name (a space or `!`, a leading `_` or `-`, non-ASCII, more than 64 characters) used to reach the store, which refuses it, and the call answered `internal_error` / `search failed`; it is now `not_found` as on REST and is no longer recorded as an `internal_error` telemetry entry (pinned by `test_mcp_search_not_found_has_the_fixed_text_on_both_paths_and_for_an_invalid_name`).
- **Metadata store**: a failed collection-metadata lookup on the single path answered `internal_error` / `search failed`; it now answers `metadata_store_error` with the fixed text the multi path always used (pinned by `test_mcp_search_single_path_metadata_failure_is_metadata_store_error`).
- **Embedder not ready**: on the multi-collection path an `EmbedderNotReadyError` answered `internal_error`; it now answers `embedder_not_ready`, as the single path does (pinned with an injected error by `test_mcp_search_multi_path_embedder_not_ready_is_embedder_not_ready`). That path embeds with the global embedder and never goes through the embedder cache, so the mapping is a safeguard that a search with the shipped code does not reach.
- **Unchanged**: `timeout`, `internal_error` for an unexpected failure, `graph_communities_not_built`, every validation code.

**Migration**: treat `not_found` as "no such collection" for every name, and `embedder_not_ready` and `metadata_store_error` as retryable infrastructure answers. A client that read `internal_error` from these three cases must follow the new codes.

**Announced in**: this release.

---

### [next release] — MCP `search`: a timeout and a failed metadata lookup are recorded in telemetry; a not-ready embedder is mapped and recorded only if the cache raises `EmbedderNotReadyError`, which the shipped cache cannot do inside the 0.5 s bound (2026-11-03)

**Surface**: the telemetry JSONL and the consumers that count its entries (error rates, dashboards) for the MCP `search` tool, when telemetry is enabled. The tool's answers are the ones described in the entry above; this entry is about what is recorded. The embedder-not-ready part is a safeguard, not an everyday case (see the `New` bullet).

**What changed:**

- **Before**: a timeout wrote no error entry on either path, nor did a failed metadata lookup on the multi path or an embedder that was not ready on the single path (only when such an error was injected, see below). The other failures reached the catch-all and were recorded as `internal_error`: a failed metadata lookup on the single path, an embedder that was not ready on the multi path (again only when such an error was injected), and the store's refusal of an invalid collection name.
- **New**: one error entry per failed call with endpoint `search`: a timeout with status `timeout` and error kind `timeout`; a failed metadata lookup and an embedder that is not ready, on both paths, with status `internal_error` and error kind `other`, as an unexpected failure. An invalid collection name is `not_found` now and writes no entry. The entries are written by `SearchService`, the one that also writes REST's; the entry carries no query text. A `not_found` and a validation error are not recorded (the timeout and internal-failure entries on both paths are pinned by `test_mcp_search_timeout_and_internal_error_are_recorded` in `tests/server/test_mcp_search_service.py`). The not-ready entry is a safeguard: the service records it when it maps an `EmbedderNotReadyError`, which the shipped cache cannot raise inside the 0.5 s embedder bound (see the entry on the error codes above), so it is written only when such an error is injected.

**Migration**: nothing to change for a client. A dashboard or alert that counts `search` entries now sees MCP timeouts and these outages; no entry field tells the `internal_error` causes apart, so keep the server log for the cause.

**Announced in**: this release.

---

### [next release] — REST `POST /search` with a `collection` that is not a valid collection name answers `404 collection not found`, not `503` (2026-11-03)

**Surface**: REST `POST /search` with the single-collection field `collection`; the server log. Clients that send a name that is not a valid collection name (a space or `!`, a leading `_` or `-`, non-ASCII, more than 64 characters: the rule is `^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$`), and any alert or retry rule keyed on the `503` this produced. The `collections` list (the multi-collection path), and `POST /explain` (still `503` for an invalid `collection`) are unchanged in this release; the MCP `search` tool and the OpenAI-compatible shim change in their own entries of this release. **Superseded for `POST /explain` (2026-11-09)**: it now answers `404 collection not found` for an invalid `collection` too; see the entry "REST `POST /explain` with a `collection` that is not a valid collection name answers `404 collection not found`, not `503`" above.

**What changed:**

- **Before**: the route handed the name to the store, which refuses an invalid name with a `ValueError`; the route read that as a metadata-store outage, logged an ERROR `search: meta lookup failed for collection ...` with a traceback, and answered `503` with `code: "metadata_store_error"`. A client that retried on `503` retried a name that can never exist.
- **New**: `SearchService` checks the name with `is_valid_collection_name` before any store call and answers the same `404` with `{"detail": "collection not found"}` as for a valid name no collection of the caller's namespace holds. Nothing is recorded in telemetry and no failure is logged for it (pinned by `test_search_unknown_and_invalid_collection_name_is_404_against_the_real_store` in `tests/integration/test_be8_rest_search_single_path.py`, `test_invalid_collection_name_is_not_found_without_a_store_call` in `tests/services/test_search_service.py` and the no-record tests in `tests/services/test_search_service_telemetry.py`).
- **Unchanged**: timeout (`504`) and internal-error (`500`) answers of the single path, their bodies and their telemetry entries.

**Migration**: treat `404` as "no such collection" for every name, valid or not, and stop retrying it. A client that read the `503` of an invalid name as an outage signal gets no such signal any more; a real metadata-store failure is still `503` with `code: "metadata_store_error"`.

**Announced in**: this release.

---

### [next release] — REST `POST /search` single-collection: a failed collection-metadata lookup is recorded in telemetry as an `internal_error` entry (2026-11-03)

**Surface**: the telemetry JSONL and the consumers that count its entries (error rates, dashboards) for REST `POST /search` with either the single-collection field `collection` or the `collections` list (the multi-collection path), when telemetry is enabled. The HTTP answer is unchanged.

**What changed:**

- **Before**: when the store failed while the route (single path) or the fan-out (multi path) looked up the collection's metadata, the route answered `503` with `code: "metadata_store_error"` and wrote no telemetry entry, so the failure was invisible to anything that reads the telemetry file.
- **New**: the same `503` body and `code`, plus one error entry per request with endpoint `search`, status `internal_error` and error kind `other`, written by `SearchService` through the same factory as the timeout and internal-failure entries (pinned by `test_search_metadata_failure_is_one_recorded_internal_error_entry` in `tests/integration/test_be8_rest_search_single_path.py` for `collection` and by `test_rest_multi_not_found_metadata_error_timeout_bodies_are_unchanged` in `tests/integration/test_be11_rest_search_multi_path.py` for `collections`). The failure is still logged once at ERROR with its traceback, now by the logger `archon_search.services.search_service` (it was `archon_search.server.routes_search`; the same move applies to the timeout, internal and HyDE failure logs of both paths). The entry carries no query text, as for every telemetry entry.

**Migration**: nothing to change for a client. A dashboard or alert that counts `internal_error` entries of `search` now includes metadata-store outages; no entry field tells them apart from the other internal failures (embedder not ready, HyDE, unexpected pipeline errors), so keep the server log for the cause. A log filter keyed on the old logger name of these records must follow the move.

**Announced in**: this release.

---

### [next release] — `/mcp`: a session answers only the credential that created it, another key gets `404` (2026-11-01)

**Surface**: MCP on `/mcp` (Streamable HTTP, the session protocol): every request that carries an `Mcp-Session-Id`, including `notifications/cancelled`. Clients that use more than one API key, or keep a session across a key rotation. REST and the MCP tools themselves are unchanged.

**What changed:**

- **Before**: the session id travels in a header and is no secret of the key that created it. Any valid key (another namespace's key, the admin key) that learned an `Mcp-Session-Id` could use that session and cancel a call running in it: a key of namespace A with a session id of namespace B was answered `200` / `202`.
- **New**: `APIKeyMiddleware(bind_sessions=True)`, set by the mounted MCP app (`create_mcp_http_app`), stamps a fingerprint of the presented token (`hash_token`, not the token) into `scope["user"]`, and the MCP library refuses a request for a session whose principal differs from the one that created it, answering as if the session did not exist: `404` "Session not found" (pinned by `tests/integration/test_mcp_session_binding_e2e.py`). The creating token keeps its session, and the refusals do not end it.
- **A different token is a different principal**: a rotated key, or a key replaced during the rotation grace window, no longer shares a session with the token that created it, even when both are valid.

**Migration**: a client that sends one `Mcp-Session-Id` with two keys must `initialize` a session per key. A client that rotates its key mid-session gets `404` on its next request and must initialize a new session, as the MCP specification prescribes for a `404` on a session. A client that uses one key for the whole life of its session is unaffected.

**Announced in**: this release.

---

### [next release] — an abandoned search is cancelled: REST `POST /search` and `POST /explain` and the MCP `search`, `search_with_context` and `explain` tools stop when the client closes the connection, with new INFO lines `client disconnected from ...: cancelling ...` and `Description sample ... cut to N of M excerpts` (2026-11-01)

**Surface**: REST `POST /search` and `POST /explain` (exactly those two paths; **since 2026-11-08** `POST /search-with-context` is watched too, and "both routes" below reads "every watched route"); MCP `tools/call` of `search`, `search_with_context` and `explain` on `/mcp` (the stateful, session-id protocol); the server log and anything that counts or alerts on its lines; the quota and the child processes of the providers HyDE, RAG Fusion and graph expansion call (`claude_cli` runs a real `claude` child). No request or response shape changes.

**What changed:**

- **Before**: a client that closed the connection of a running search (a timeout, an abort, a crash, a lost network) left the work running to its natural end: the HyDE, RAG Fusion and graph calls went on and a `claude` child went on spending the login's quota for an answer nobody could read (T-2). The ASGI server does not cancel a route whose client went away, and the MCP library cancels a tool only on an explicit `notifications/cancelled`, which a client that crashed never sends.
- **REST** (`archon_search/server/disconnect.py`, `CancelOnDisconnectMiddleware`): once the application has read the whole request body, a disconnect before the response is complete cancels the request and waits for its cleanup (the `claude` wrapper kills and reaps its child). A client that disconnects gets no response, so nothing it could read is lost. Whatever the route would have done after the point of cancellation does not run.
- **MCP** (`archon_search/server/mcp_disconnect.py`, `CancelMcpToolOnDisconnectMiddleware`): when the POST of a `tools/call` of one of the three tools above ends because the connection was lost before the response was complete, the middleware sends the same session the `notifications/cancelled` the client never did, and the library cancels the tool as it does for a client's own notification. Tools that write (`ingest_*`, `delete_*`, `update_collection`, the description tools, key tools) are never cancelled by a disconnect: a client that sends one and drops the stream still gets the whole operation, as before, and cancels it explicitly if it wants.
- **A departure from the MCP specification, on purpose**: the specification advises a server not to read a disconnect as a cancel, because a stream may be resumable. This server configures no event store, so its streams are not resumable: the answer of an abandoned call can never be delivered, and finishing it only costs money. If an event store is ever added, this middleware must be revisited.
- **Limits of the REST middleware**: the paths match exactly (`/search/` is FastAPI's redirect and the application sets no `root_path`); a route that never reads its body is never watched (both routes declare body models); and uvicorn marks only the newest of two pipelined requests on one connection as disconnected, so a client that pipelines a second request behind a search it then abandons is not detected for the first.
- **Limits of the MCP middleware**: a pipelined request is not detected, for the same reason; a request body over `MAX_CAPTURED_BODY_BYTES` (1 MiB) is not parsed and its call is not cancelled (a `tools/call` body is a few hundred bytes, so only a search with an enormous query or filter reaches it); the middleware needs the `Mcp-Session-Id` header and does nothing without one. A client that REUSES a JSON-RPC request id while the first call is in flight breaks MCP itself (the specification requires an id unique within the session), and a disconnect then cancels the call that holds the id, which may be the other call.
- **MCP protocol `2026-07-28`**: the library serves that revision per request, with no session and no `Mcp-Session-Id`, and cancels the handler itself when the client closes the response stream (`mcp/server/_streamable_http_modern.py`, the `watch_disconnect` task of the request handler, verified against the installed `mcp` package). The middleware sees no session header there and does nothing, which is right: the library already did the work, and that revision accepts and drops a posted `notifications/cancelled`.
- **New INFO lines** (neither carries query text, document text or any part of the URL): `client disconnected from POST /search: cancelling the request` (the method and the path, `/search` or `/explain`; logger `archon_search.server.disconnect`), `client disconnected from the MCP search call: cancelling it` (the tool name, one of the three; logger `archon_search.server.mcp_disconnect`). A WARNING `request work raised <ExceptionType> while it was cancelled` (REST) and `could not deliver the cancel of an abandoned MCP call (<ExceptionType>)` (MCP) are the failure forms. A separate INFO of the description generator, `Description sample for collection '<name>' cut to N of M excerpts to fit the model's input room of <T> tokens[, less <H> held back for thinking] (context window: <source>)` (N is the number of excerpts sent; `<H>` appears when thinking headroom was reserved: `think` is not `false` and the window had room for it), is logged when the token budget of a local provider forces fewer than the configured `max_sample_chunks` excerpts (the collection name is the only user-chosen text it carries).

**Migration**: nothing to change for a client that waits for its answer. A client that fired a search and dropped the connection but relied on the abandoned call finishing its work no longer gets that; keep the connection open until the answer arrives. A log filter that alerts on `cancel` or on every INFO line of the server may now match the lines above. To run a search to its end regardless, keep the connection open (a client-side timeout longer than the server's own budget); there is no setting that restores the old behaviour.

**Announced in**: this release.

---

### [next release] — a down `llama_cpp` server is one WARNING per server and process: `llama_cpp: the server at <host:port> is not reachable (...)` replaces three differently worded lines (2026-11-01)

**Surface**: the server log (and any alert or log filter that matches its text or its logger name) when a `llama_cpp` server named in an ENABLED `[hyde]`, `[rag_fusion]`, `[graph]` or `[description]` does not answer at startup. `GET /status` (`description.reachable`, the context window and its source) and `/ready` keep their shape; `model_validation.llama_cpp_ok` stays one boolean but now covers every server an enabled feature uses (see below).

**What changed:**

- **Before**: one outage was logged by up to three startup paths that ask the same server the same question: the context-window lookup of each `llama_cpp` feature (`llama_cpp: cannot read the context window from host:port/props (...); assuming 4096 tokens`), the description reachability probe (`Collection descriptions: provider llama_cpp is not reachable (...); generations will fail until that is fixed`) and the model-validation probe (`llama-server unreachable at <base URL>: <error>`, which printed the whole configured URL).
- **New text, one per server and process**: `llama_cpp: the server at <host:port> is not reachable (<reason>); requests to it fail until it answers, and where its context window could not be read, 4096 tokens are assumed`. Whichever path finds the outage first logs it; the others stay silent for that label. The old texts said the window was assumed unconditionally, which is false when `/props` was read.
- **`<reason>` is not always an exception type.** It is the failing path's own bounded text: the context-window lookup gives the client failure's reason (`cannot connect to the llama-server`, `no answer within <n>s`, `HTTP <status>: <server text>`, `unexpected reply (...)`); the validation probe gives the exception type (`ConnectError`) or `HTTP <status>`; the description probe gives a host-free `no answer: ConnectError` or `answered HTTP <status>` (an `ollama` description probe names its server in the reason, `no answer from <host:port>: ConnectError`; no reason has a parenthesis of its own, because the line wraps it in one). Server error text is cut to 200 characters and has the prompt masked, nothing else, so a line can carry a few words the server chose. It never carries the configured URL; a missing reason reads `no reason given`; the exception-type chain of a failure goes to DEBUG only, as `llama_cpp: probe of <host:port> failed (<types>)` on the same logger.
- **Server label**: `<host:port>` is built only from the parsed host and port of the raw configured value (host lower-cased, trailing dot dropped, IPv6 in brackets, `http` 80 / `https` 443 filled in, `the configured host` for a value that does not parse, has an `@` after its authority, or names a host that is not a plain one: only an ASCII DNS name of at most 253 characters or an IP literal without a zone id is named, a port is 1 to 65535, and a value with a control or other non-printable character is refused, so a log line never carries an escape sequence, a zone-id secret or a thousand-character host), so credentials cannot reach the log. The `@` rule is a deliberate fail-safe and refuses a legal `@` in the path too (`http://localhost:8080/v1/@x`): a credential could hide there, and `localhost/x@evil.test` cannot be told from it without guessing which client reads the value how. Such a value is named `the configured host` and counts as not loopback for the privacy notices, so the "excerpts leave the machine" INFO appears even when the address is local; move the `@` out of the URL. A server is its `host:port` and nothing else: spellings with one label are one server (`LOCALHOST:8080`, `localhost:8080`), so are two paths behind one gateway (`http://gw:8080/a`, `http://gw:8080/b`: one WARNING, one reachability answer) and so are all values that read `the configured host` (two different servers whose URLs both hold an `@` after the authority, `http://a.test:1/v1/@x` and `http://b.test:2/v1/@y`, are one server: the startup `llama_cpp_ok` check asks only the first and the second takes its answer); `localhost`, `127.0.0.1` and `[::1]` are three servers and may log a line each; a second server on another host or port has its own line. Loopback is judged by the address alone: a `127.0.0.1` port that `ssh -L` forwards or Docker publishes counts as local. A server that answers `GET /props` without a usable `n_ctx` is a different finding with its own line (`... answered /props without a usable context window (...); assuming 4096 tokens`).
- **Logger**: `archon_search.llm_client.llama_cpp_client` whichever path reports it; before, the validation line came from `archon_search.model_validation` and the description line from `archon_search.server.description_backfill`, so a filter or handler keyed on those names no longer matches.
- **Probe semantics**: the validation probe asks every distinct server of an ENABLED `[hyde]`, `[rag_fusion]`, `[graph]` or `[description]` on `llama_cpp` (before, only the first of the first three, enabled or not, and never `[description]`), so a disabled section no longer produces a WARNING. `llama_cpp_ok` is `true` when every such server answered, `false` when any did not (each unreachable server has its own WARNING) and `null` when no enabled feature uses `llama_cpp`. Each probe GET is bounded by 5.0 s (`LOCAL_SERVER_PROBE_TIMEOUT_SECONDS`, the wait of the context-window lookup and of the description probe too, so a server that answers in 4 s is up for all three). A description probe that breaks unexpectedly is no network verdict and logs through the generic description WARNING. The description probe asks its endpoint (`/api/tags` for `ollama`, `/props` for `llama_cpp`) under the path of the configured URL and drops any query or fragment of it; with a URL such as `http://h:1/?k=v` it used to ask `/`, so a server that answers `/` read as reachable. The graph extraction-model probe is skipped only when the graph's own server is the unreachable one.
- **What stays**: `GET /status` (`description.reachable`, the context window and its source) and `/ready` keep their shape; `llama_cpp_ok` stays one boolean.

**Migration**: a log filter or alert that matched `llama-server unreachable at`, `cannot read the context window` or `provider llama_cpp is not reachable` must match `is not reachable` (and the `llama_cpp:` prefix) instead, and one keyed on the logger `archon_search.model_validation` or `archon_search.server.description_backfill` for this line must use `archon_search.llm_client.llama_cpp_client`; a monitor that counted these lines now sees one per server label and run, not up to three. A script that read `llama_cpp_ok` as "the first configured llama-server answered" now reads "every enabled feature's llama-server answered".

**Announced in**: this release.

---

### [next release] — the `outputSchema` of the MCP tools `ingest_directory`, `list_collections`, `get_collections_meta` and `list_documents` is a union of the result list and the error object (2026-11-01)

**Surface**: MCP `tools/list` on `/mcp`: the advertised `outputSchema` of exactly four tools, `ingest_directory`, `list_collections`, `get_collections_meta` and `list_documents` (the return annotations in `archon_search/server/mcp.py`); clients that generate types from, or validate `structuredContent` against, that schema. The tool arguments, the success results and the error results themselves are unchanged.

**What changed:** these four tools return a list on success and the sanitized `{"error", "code"}` object on failure, but their schema declared only the list. Probed on FastMCP 4.1.4, `tools/list` advertised for each of the four `{"type": "object", "properties": {"result": {"type": "array", "items": {"type": "object", "additionalProperties": true}}}, "required": ["result"], "x-fastmcp-wrap-result": true}`. A failure therefore did not match the advertised schema (a schema-validating client rejected it) and FastMCP logged a pydantic serializer warning when it serialised it. The return annotation now names both outcomes, so the same four tools advertise `result` as `{"anyOf": [<the array arm above, unchanged>, {"type": "object", "properties": {"error": {"type": "string"}, "code": {"type": "string"}}, "required": ["error", "code"]}]}`. FastMCP dereferences schemas before it advertises them, so the error arm is written inline and untitled: there is no `$defs` entry and no `McpErrorResponse` name in `tools/list`. The wire shape of an answer: a success has `structuredContent` `{"result": [...]}`; an error has `structuredContent` `{"result": {"error": "...", "code": "..."}}` (the `result` wrapper stays because the return type is a union and not an object; `_meta.fastmcp.wrap_result` is `true`), while `content[0].text` holds the bare `{"error": "...", "code": "..."}` object and `isError` stays `false`. The array arm and the success payload are unchanged; the schema grew a second arm.

**Migration**: clients that read `outputSchema.properties.result` as an array schema must handle `anyOf` with two arms: an array arm (as before) and an inline object arm with the required string properties `error` and `code`. A client that reads the error from `structuredContent` finds it under `structuredContent.result`; a client that parses `content[0].text` as JSON gets the bare error object. Regenerate typed clients from `tools/list`; a typed client now gets a union (`list | error object`) for these four tools and branches on the `error` and `code` keys, which it needed to do on the wire already; a client that validates `structuredContent` against the schema now accepts the error answer. Nothing to change for a client that never read `outputSchema`.

**Announced in**: this release.

---

### [next release] — HyDE and RAG Fusion size the query to the model window: cloud providers get the whole query (the 2000-character cut is removed), small local windows trim it, a window with no room skips the feature (2026-11-01)

**Surface**: `[hyde]` and `[rag_fusion]` with every provider (the query text in the prompts they send; `ollama`, `llama_cpp`, `anthropic`, `openai`, `claude_cli`); `hyde_applied`, `rag_fusion_applied` and `expansion_warning`; the server log; the llama.cpp server (token-count requests: the framed template once per client, and `POST /tokenize` only for a query too long for the fast path below); the Ollama token estimates run in the server process.

**What changed:** the query was cut to its first 2000 characters before it went into the HyDE or RAG Fusion prompt, whatever the provider. That cut is removed. `anthropic`, `openai` and `claude_cli` now receive the **whole** query, however long: nothing is counted or cut, and the only bound is the request-size limit (`[server].max_request_body_mb`, 32 MiB by default; a larger body is refused with `413` before the route runs); a prompt beyond the provider's own limit is a provider failure that falls back with one WARNING per process, and a long prompt is billed. This is a privacy change for cloud providers: text beyond the 2000th character of a query used to stay on the host and is now sent. `ollama` and `llama_cpp` size the query like graph summaries and descriptions: the head of the query that fits the window next to the prompt and the answer the feature itself asks for (200 tokens for HyDE, 150 per variant for RAG Fusion; a query is trimmed only when it exceeds what the window leaves after that answer, the prompt template and the allowances below), cut at a word boundary (or on a character boundary where there are no spaces), sized for `llama_cpp` with the server's own count (the template as the server's chat template frames it, `POST /apply-template` then `POST /tokenize`, asked once per client and kept in a bounded per-client cache, so only a first call costs requests; the query head is counted with `POST /tokenize` alone) and for `ollama` by the token estimate (gpt2 tokens plus a charge for every digit, every emoji and the `<|endoftext|>` literal) plus a 20% margin, after 64 tokens of Ollama chat framing are taken off the window (`OLLAMA_CHAT_FRAMING_TOKENS`; `llama_cpp` holds back 4 tokens, `LLAMA_CPP_JOIN_SLACK_TOKENS`, for the join of template and query), so that prompt tokens plus the answer ceiling stay within the window; a query whose request-free token ceiling (its UTF-8 length plus the client's surcharge: one more token for `llama_cpp`, one per run of digits for `ollama`) already fits the budget is not counted at all (the fast path is `len(query) <= budget and token_ceiling(query) <= budget`), so a short query costs no count of its own; the cut query exists only inside the provider call and the search still uses the original query. Before, a long query (or a short one in a script that spends one or more tokens per character, such as Chinese or digits) could overflow a 4096-token window, the server refused or truncated the prompt and the feature fell back to the plain query. When the window leaves no room for any query text (a window barely above the feature's own answer size, or one the template alone fills), HyDE (`hyde_applied: false`) or RAG Fusion (single query, `rag_fusion_applied: false`) is skipped for that call and the server logs one WARNING per process and feature that names the window and never the query. HyDE and RAG Fusion on `ollama` now use the gpt2 tokenizer (downloaded on first use, pre-warmed by the wizard): a host with no network and no cached copy falls back to the plain query with one `cannot size the prompt` WARNING, and a llama-server without `/apply-template` or `/tokenize` also falls back, with one WARNING that carries its HTTP error. The 2000-character statements of ADR C4 and C5 and of the security architecture are corrected.

**Migration**: nothing to change for a local provider whose window is set (`ollama_context_tokens`; llama-server's is read from `/props`); a long query is now trimmed instead of failing. Nothing restores the old cut for a cloud provider (there is no per-feature cap). Operators who must not send the full text of long queries to a cloud provider keep HyDE and RAG Fusion on `ollama` or `llama_cpp` (or disabled), or lower `[server].max_request_body_mb` (at least 1 MiB, so about a million characters can still go out, and a longer query is refused with `413` instead of trimmed; it also bounds ingest request bodies): a local provider or a disabled feature is the only real guarantee. For an air-gapped Ollama host seed `<data-dir>/models/token-counter/` from a networked host (see the wizard manual).

**Announced in**: this release.

---

### [next release] — the wizard leaves HyDE or RAG Fusion disabled when `openai`, `ollama` or `llama_cpp` gets no model, and exits 0, instead of writing a blank `model` and exiting 1 (2026-11-01)

**Surface**: `archon-search wizard` (the HyDE and RAG Fusion model prompts: exit status, console message, the written `[hyde]` / `[rag_fusion]` sections; the graph context-window question; the Ollama and llama.cpp base-URL prompts, which now bracket a bare IPv6 address); the shared-model reload warning of the wizard.

**What changed:** a blank model (two Enters at the free-text model prompt, or a closed stdin there) for `openai`, `ollama` or `llama_cpp` used to be written as `model = ""` into `[hyde]` or `[rag_fusion]`; the post-write reload then failed, the wizard exited `1` with `Error: [hyde].model must be a non-empty string` and the unusable config stayed on disk. Now the wizard prints `No model name was given for <provider>, so HyDE is left disabled.` (or `RAG Fusion is`) and `Re-run the wizard to pick a model.`, asks no context-window question for it, writes only `enabled = false` for that feature (the provider, model and address keys of an earlier run stay), keeps the other features' answers and exits `0`, like the graph and description steps already did (the description message's second line now reads `Re-run the wizard to pick a model.`; a graph left off by a blank model on `ollama` no longer asks its context-window question). `anthropic` and a blank `claude_cli` model are unchanged. The config writer now refuses to write an enabled section without a required model (`ValueError`). Separately, the reload warning for features that share one Ollama model with different `ollama_context_tokens` now treats `localhost` (also `localhost.`), `127.0.0.1`, `::1` in any spelling and an empty address (the default) as one server, and `m` and `m:latest` as one model; before, those spellings were counted as different and the warning was missed. A bare IPv6 address typed at the Ollama base-URL prompt (`::1`) now gets brackets and the Ollama port instead of an unusable `http://::1`. The Ollama and llama-server base-URL prompts, the `No models available from <address>.` notice and the shared-model warning now show the address without its user name and password, query and fragment (`http://u:p@h:11434/?t=k` reads `http://h:11434`; an address with an `@` after its host or an unusable host reads `the configured host`), so a stored credential is not reprinted into scrollback and CI logs on every re-run; Enter still keeps, and the config still stores, the full address.

**Migration**: a script that fed the wizard a blank model and checked for exit `1` now sees exit `0` and a feature that is off: check the written `enabled` key (or `archon-search config show`) instead, and re-run the wizard with a model name to enable the feature. Nothing to do otherwise.

**Announced in**: this release.

---

### [next release] — collection descriptions: provider-based generation on a shared LLM client, off by default; new `[description]` section; `description_source`, `description_status` and the `/status` `description` block (2026-11-01)

**Surface**: `archon-search.toml` (new `[description]` section); automatic collection descriptions after every path that changes a collection's documents: a single-file, directory or `documents` ingest (`POST /ingest`, `POST /collections/`, MCP `ingest_file` and `ingest_directory`, `archon-search ingest`), the startup, `POST /sync` and watcher syncs, MCP `delete_document` and the maintenance orphan sweep and expired-chunk pruning (a single-file ingest and the incremental sync never requested one before); `GET /collections`, `GET /collections/{name}` and `PATCH /collections/{name}` (two new fields); MCP `list_collections`, `get_collections_meta`, `get_collection_meta` and `update_collection` (the same two fields); `GET /status` (new `description` block); `archon-search collection info`, `archon-search status` and `archon-search wizard` (scripted stdin answers); Python callers of `SearchPipeline.ingest_directory`, `SearchPipeline.ingest_file` (new keyword `finalize`, default `True`: with a description lifecycle injected a single-file ingest settles the row and requests a description), `SearchPipeline.delete_document`, the new `SearchPipeline.finalize_collection_change` / `finalize_after_removal`, `MaintenanceLoop(on_documents_removed=)` and `SearchStore`.

**What changed:** (1) Collection descriptions are **off by default**. Until now the server generated one description per collection after an ingest whenever `ANTHROPIC_API_KEY` was set (through the `claude-agent-sdk` package, see the next entries); now nothing is sent to any provider unless the config file holds `[description]` with `enabled = true`. With the key set and no `[description]` section the server logs one INFO saying descriptions are off and how to turn them on (`[description]` with `enabled = false` silences it). (2) `[description]` mirrors `[hyde]`: `enabled`, `provider` (`anthropic` default, `openai`, `ollama`, `llama_cpp`, `claude_cli`), `model`, `ollama_base_url`, `llama_cpp_base_url`, `ollama_context_tokens`, `backfill_on_startup` (default `false`), `timeout_seconds` (30), `max_sample_chunks` (100), `think` and `include_restricted_chunks` (default `false`: chunks that carry an ACL are never sampled). `archon-search wizard` asks its own question (`y` or `n`; closed stdin counts as no) with a privacy banner. Scripted stdin answers to the wizard shift: the description question and its follow-ups are new, each Ollama feature asks for its context window, and `claude_cli` is a graph choice. (3) Generation no longer runs inside the ingest call: every ingest returns first and the description appears afterwards (a single-file ingest, `POST /ingest` with a file `path` or MCP `ingest_file`, requests one too, where it never did before; so do `POST /sync`, the watcher, `delete_document` and the maintenance sweeps, all through `SearchPipeline.finalize_collection_change` / `finalize_after_removal`; import and eval do not); `force_regenerate_description` is removed from `SearchPipeline.ingest_directory` (nothing reached it over REST or MCP), the `description_generator` constructor parameter of `SearchPipeline` gives way to `description_lifecycle`, and `SearchStore.update_description` and `SearchStore.sample_chunk_texts` are removed. (4) Every collection reports `description_source` (`generated` or `manual`) and `description_status` (`ok`, `failed`, or `pending` while a generation runs; `description_source` is `null` for a collection with no description, and `description_status` is `null` only when there is also no failed or running attempt) next to `description` on the REST list, detail and `PATCH` responses and the MCP collection tools; a description from before the upgrade reads `generated` / `ok`. `archon-search collection info` prints both after `description`. (5) `GET /status` gains `description`: `null` when the feature is off, otherwise `provider`, `key_available`, `reachable` (the startup probe's verdict, `null` until it ran; the probe starts whenever `[description]` is enabled, whatever `backfill_on_startup` says and however the startup sync ended), `effective_context_tokens`, `context_window_source` (`configured`, `probed` or `assumed`), `backfill_on_startup`, `last_attempt_ok` and `last_attempt_at`; it never feeds `GET /ready` or `provider_warnings`, and `archon-search status` prints it. (6) The output is one line of at most 600 characters; a manual description wins over every generated one; the routing description vector follows every change. The design is ADR 19.

**Migration**: to keep getting descriptions, add `[description]` with `enabled = true` and a `provider` (`archon-search wizard` writes it, or `archon-search config set description.enabled true`); with `anthropic` also keep `ANTHROPIC_API_KEY` set and `archon-search[hyde]` installed. Set `backfill_on_startup = true`, or run `archon-search collection describe --all`, to fill collections that already exist without a description. Strict-schema clients add `description_source`, `description_status` and the `/status` `description` object (all optional, default `null`) to their types; regenerate from `GET /openapi.json`. Python callers drop `force_regenerate_description` and the `description_generator` constructor parameter.

**Announced in**: this release.

---

### [next release] — `claude-agent-sdk` is no longer a dependency; `ANTHROPIC_API_KEY` alone no longer produces descriptions (2026-11-01)

**Surface**: installation (`pyproject.toml` dependencies, `uv.lock`, the Docker images); any code that imports `claude_agent_sdk` in the archon-search environment.

**What changed:** the description generator called the `claude-agent-sdk` package, a core dependency, so every installation carried it. The package is removed from the dependency list and the lock file (only `claude-agent-sdk` leaves the lock; `anyio`, `jsonschema`, `mcp` and `sniffio` stay because `httpx`, `anthropic`, `openai` and FastMCP require them) and the generator, its `CLAUDECODE` environment mutation and its process-wide environment lock are gone; descriptions go through the shared LLM client (see the first entry of this release), whose `claude_cli` provider runs the `claude` program as a locked-down subprocess. A new installation or an upgrade that re-resolves the environment no longer contains the SDK.

**Migration**: nothing to do for the server. A script or plugin that imported `claude_agent_sdk` from the archon-search environment must install the package itself. An operator who relied on the SDK path with `ANTHROPIC_API_KEY` opts in through `[description]` (first entry) with `provider = "anthropic"` (needs `archon-search[hyde]`) or with `provider = "claude_cli"` (needs the `claude` program on `PATH`). The Docker images no longer carry the SDK.

**Announced in**: this release.

---

### [next release] — HyDE, RAG Fusion and graph enrichment share one LLM client: a provider package that goes missing after boot no longer answers `422`; failures log one WARNING per process; `claude_cli` sends its prompt on standard input (2026-11-01)

**Surface**: `POST /search` and `POST /explain` (`422` `detail`, `hyde_applied`, `rag_fusion_applied`); MCP `search`, `search_with_context` and `explain` (`validation_error`, `hyde_applied`, `rag_fusion_applied`); server log; the `claude` subprocess that HyDE, RAG Fusion, graph enrichment and descriptions start on `claude_cli`; Python callers of `archon_search.providers`, `archon_search.enrichment`, `query_expansion_protocol` and `graph_enrichment_protocol`.

**What changed:** the five query-expansion adapters, the four enrichment clients, the enrichment factory and both protocols are replaced by one shared client layer (`archon_search/llm_client/`) with one wrapper per provider; each feature keeps its own provider, model and host. (1) The server still refuses to start when a package is missing at startup (`ConfigError` at `create_app`: `anthropic` when HyDE or RAG Fusion is enabled, `openai` or `ollama` whenever `[hyde]` or `[rag_fusion]` names that provider), but a package that is missing or broken **after boot** no longer produces `HyDEDependencyError` / `RAGFusionDependencyError`: `POST /search` and `POST /explain` answer `200` with `hyde_applied: false` / `rag_fusion_applied: false`, MCP answers the same flags instead of `validation_error`, and the server logs one WARNING per feature and process naming the package and, when it is missing (not merely broken), its install command. The fixed texts `Install archon-search[hyde] to use HyDE` and `Install archon-search[rag_fusion] to use RAG Fusion` no longer appear on the wire. (2) A failed HyDE, RAG Fusion or graph-summary call logs one WARNING per feature and process (the old query-expansion adapters (`archon_search/providers/*_provider.py`, deleted in commit 5f73c549) warned on every failed call, and only a missing API key (`_warned_no_key` in the `anthropic` and `openai` adapters) or a missing `claude` program (`_warned_not_found` in the `claude_cli` adapter) was logged once per adapter, the `ollama` and `llama_cpp` adapters had no once-flag at all; the old community builder warned once per failed community); the call falls back as before (`hyde_applied: false`, the single query, an unsummarised community). (3) On `claude_cli` every feature sends its prompt on standard input instead of the argument list, and the subprocess is locked down: tools disabled, no session saved, `--max-turns 1`, `--safe-mode`, an empty working directory, an allowlisted environment without `CLAUDECODE` and without any `ANTHROPIC_*` or `OPENAI_*` key (the dev-container proxy token and proxy variables pass through), and the child is killed on timeout and on cancellation. (4) Descriptions run on all five providers through the same client and graph gains `claude_cli`; the prompts of graph summaries and descriptions are sized to the model's context window (see the Ollama entry). (5) The modules `archon_search/providers/`, `archon_search/enrichment/`, `archon_search/query_expansion_protocol.py` and `archon_search/graph_enrichment_protocol.py` are deleted.

**Migration**: clients that treated `422` or MCP `validation_error` as "the HyDE / RAG Fusion package is missing" must read `hyde_applied` / `rag_fusion_applied` instead; an operator finds the cause in the server log, and a package missing at startup still stops the server with the install command. Monitors that counted one WARNING per failed call count one per process now. Anything that read a `claude -p` prompt from the process list no longer sees it. Python callers move to `archon_search.llm_client`.

**Announced in**: this release.

---

### [next release] — graph enrichment on `anthropic`, `openai` or `ollama` needs the provider package and logs a WARNING when it is missing; `claude_cli` is a graph provider (2026-11-01)

**Surface**: `[graph].provider` (`anthropic`, `openai`, `ollama`, `llama_cpp`, new `claude_cli`), `[graph].extraction_model`, `[graph].extraction_rate_limit_rpm`; installation extras `hyde`, `openai-provider` and `ollama`; community summaries; the server log; `archon-search wizard`.

**What changed:** the `openai` and `ollama` graph enrichment clients used `httpx` only and the `anthropic` one imported its package lazily; the shared client calls the `openai`, `ollama` and `anthropic` SDKs, so graph enrichment on those three providers needs their package (extras `openai-provider`, `ollama`, `hyde`). `llama_cpp` needs no package. With `[graph]` enabled and the package missing or broken, the server **starts**, logs one WARNING naming the package and, when it is missing (not merely broken), its install command, and runs graph without a client: entity graph, PPR and community detection still work, communities stay unsummarised, and `GET /status` `graph.enabled` stays `true`; the extraction-model startup probe is skipped. (HyDE and RAG Fusion keep refusing to start on a missing package.) `claude_cli` is now a valid `[graph].provider`: the prompt goes on standard input, tools are disabled, and `[graph].extraction_rate_limit_rpm` (default 60) applies to it as to `anthropic`; an omitted `extraction_model` means Claude Code's default model. `archon-search wizard` offers all five providers for graph and installs the matching extra.

**Migration**: if `[graph]` uses `openai` or `ollama` and you installed without those extras (httpx was enough before), install them (`archon-search[openai-provider]` or `archon-search[ollama]`, the exact command is in the WARNING) or switch to `llama_cpp` / `claude_cli`; until then communities are not summarised. Nothing changes for `llama_cpp`.

**Announced in**: this release.

---

### [next release] — an unset `ollama_context_tokens` logs a startup WARNING for HyDE, RAG Fusion, graph and descriptions on Ollama; prompts are sized to the window (2026-11-01)

**Surface**: `[hyde]`, `[rag_fusion]`, `[graph]` and `[description]` (`ollama_context_tokens`, new key, integer of at least 1); every Ollama call of those four features; the server log; `archon-search wizard`.

**What changed:** the Ollama wrapper sends the configured value as `num_ctx` and sizes the prompts of HyDE and RAG Fusion (the query), graph summaries and descriptions ahead of time to the window (the token estimate, gpt2 tokens plus a charge for every digit, every emoji and the `<|endoftext|>` literal, plus a 20% margin, the 64 tokens of chat framing Ollama adds around the message (`OLLAMA_CHAT_FRAMING_TOKENS`, real tokens held back before the margin; `llama_cpp` holds back 4 tokens, `LLAMA_CPP_JOIN_SLACK_TOKENS`, for the join of template and query), the answer ceiling of the call (1024 tokens for a graph summary by default, `[graph].extraction_token_budget`, and for a description; 200 for HyDE; 150 per variant for RAG Fusion), and the prompt template (a description call on a model that may think, `[description].think` not `false`, also asks for `DESCRIPTION_THINKING_HEADROOM_TOKENS`, 3072, on top of its 1024 and pays for it out of its sample: at most half of the room, none when that would leave no room for one excerpt); see the HyDE and RAG Fusion entry above for the query; a graph community with more entity names than fit is summarised from the first names that fit (at most half of the room when it has passages, so they keep the rest; names that all fit are all sent), with one WARNING per process, and a description sample the window cut logs one INFO line). When the key is unset the window is assumed to be 4096 tokens, **no `num_ctx` is sent** (Ollama's own window applies) and the server logs one WARNING per feature and process: `[<section>].ollama_context_tokens is not set: assuming 4096 tokens and sending no num_ctx ...`. Existing HyDE, RAG Fusion and graph users on Ollama see it after the upgrade. When the configured value is above the model's real maximum (read from Ollama at startup) a different WARNING names that maximum. `llama_cpp` reads its window from `GET /props` (a failed probe assumes 4096 and warns once per server) and counts exactly with the server's `POST /apply-template` and `POST /tokenize` calls (a llama-server without `/apply-template` fails the sizing call, with a reason that names the request: `POST /apply-template: HTTP 404: File Not Found`; the two sizing requests share one 10-second deadline); cloud providers get no window setting and no trimming. The gpt2 tokenizer is downloaded on first use (pre-warmed by the wizard), so an air-gapped host that runs HyDE, RAG Fusion, graph summaries or descriptions on Ollama needs it seeded under `<data-dir>/models/token-counter/`.

**Migration**: set `ollama_context_tokens` in each section that uses `ollama` to the window you run the model with (the wizard suggests `8192` and asks per feature); two features that share a model but use different values make Ollama reload the model on each switch.

**Announced in**: this release.

---

### [next release] — export manifest version 2: version 1 archives, every existing backup included, need `ignore_schema_version` (2026-11-01)

**Surface**: archive `manifest.json` (`schema_version`, new `description_source`); `POST /collections/{name}/import` (`422` `schema_version_mismatch`), MCP `import_collection`, `archon-search import` (`--ignore-schema-version`), the import job; backup files written by the automatic backup loop.

**What changed:** `EXPORT_SCHEMA_VERSION` is `2`. An export of a collection that has a description writes `description_source` next to `description`; an import restores the description through the shared write operation (`manual` stays `manual`, a sourceless description becomes `generated`, status `ok`, the routing vector is computed with the collection's own embedder), and normalises the text to one line of at most 600 characters (an empty result imports as no description, with a WARNING). Every archive written before this release, the automatic backups included, is a version 1 archive and is now refused with `422` `schema_version_mismatch` (MCP answers the same text, the job fails with a similar message) unless `ignore_schema_version` is set; the embedding-model check still applies. A version 1 archive restored with the bypass carries no description source, so its description imports as `generated` and can be replaced by the next regeneration; the version 1 manifest has no `description_source` at all.

**Migration**: restore a pre-upgrade backup with `archon-search import <collection> <archive-path> --ignore-schema-version` (REST `ignore_schema_version: true`, MCP `ignore_schema_version=true`). Re-export collections that hold a `manual` description after the upgrade so their backups keep the source. A script that checked `schema_version == 1` must accept `2`.

**Announced in**: this release.

---

### [next release] — startup migrations add `default_ttl_seconds`, `description_source` and `description_status` to the collection metadata table (2026-11-01)

**Surface**: the LanceDB table `_archon_collection_meta`; `POST /collections/{name}/migrate` for the `migrate_default_ttl_seconds` spec; rolling the server back to an older release; `STORE_SCHEMA_VERSION`.

**What changed:** every server start (and the installer's collection bootstrap and the eval runner) now also runs `migrate_default_ttl_seconds`, which adds the nullable `default_ttl_seconds` column, and a new migration that adds the nullable `description_source` and `description_status` columns. `default_ttl_seconds` used to be reachable only through `POST /collections/{name}/migrate`, yet every metadata write names the column, so a store that was never migrated failed metadata writes inside LanceDB; the earlier E2a entry that said the migration is not applied at startup is corrected in place. `STORE_SCHEMA_VERSION` stays `1`; the migrate route stays valid and is a no-op for `migrate_default_ttl_seconds`. A description from before the upgrade reads `generated` / `ok`. Rolling back is not tested: an older server writes metadata rows without the two new description keys, and LanceDB is expected, but not proven by any test in the repository, to leave the stored columns untouched.

**Migration**: none; the columns appear on the first start. Take a backup before upgrading if you may roll back to an older release.

**Announced in**: this release.

---

### [next release] — MCP tool count 16 → 18 without the key tools, 20 → 22 with them: `set_collection_description` and `clear_collection_description` (2026-11-01)

**Surface**: the MCP tool list of `/mcp` (`tools/list`); `set_collection_description(collection_name, description)` and `clear_collection_description(collection_name)`; documents and tests that state the tool count.

**What changed:** two tools are added before the key-store gate, so 18 tools are always registered and 22 with the four key tools (`create_key`, `revoke_key`, `rotate_key`, `list_keys`). Each answers the stored collection state (`description`, `description_source`, `description_status`; no `pending` for a manual description) and fails with the same ownership rule as the REST routes (the collection must exist in the caller's namespace; a foreign or unknown name answers `not_found`). Text must be non-blank, at most 600 characters and free of control characters, else `validation_error`; `store_busy` follows the existing lock-timeout text. An MCP agent obeying a generated description is a prompt-injection surface, so the collection schemas label the field as data derived from document content.

**Migration**: an MCP client or allowlist that pins the tool count (16 / 20) or the exact tool list must allow the two new tools; a gateway that exposes only an allowlisted subset needs no change.

**Announced in**: this release.

---

### [next release] — new REST routes `PUT` / `DELETE /collections/{name}/description` and `POST /collections/{name}/describe`, `description` job kind, `PUT` in CORS allowed methods, router escaping of description text (2026-11-01)

**Surface**: `PUT /collections/{name}/description`, `DELETE /collections/{name}/description`, `POST /collections/{name}/describe`, `GET /jobs` (`?kind=description`) and `GET /jobs/{id}`, `DELETE /jobs/{id}`, `Access-Control-Allow-Methods`, the `<search_collections>` block the router builds for auto-routing, `archon-search collection set-description | clear-description | describe`.

**What changed:** (1) `PUT /collections/{name}/description` sets a manual description (`manual` / `ok`, never overwritten by generation) and `DELETE` clears it; both are allowed for the key whose namespace owns the collection (no admin key needed), answer `200` with the stored state, `404` for a foreign or unknown name, `422` for blank, over-long or control-character text and `503` `store_busy` on a lock timeout. (2) `POST /collections/{name}/describe` starts an on-demand generation: `202` with a `RUNNING` job of the new type `description` (`GET /jobs?kind=description`; it ends `DONE` with the outcome in `result`, cannot be cancelled: `DELETE /jobs/{id}` answers `409` while it runs), `409` for a manual description, and `409` with a setup message when descriptions are not configured. The CLI verbs are `collection set-description`, `clear-description`, `describe [--wait]` and `describe --all`. A `description` job found `RUNNING` after a crash loads `FAILED` with `process_restart`. (3) `PUT` joins the CORS allowed methods (`GET, POST, PUT, PATCH, DELETE, OPTIONS`); a deployment with `[server].cors_origins` set now answers a `PUT` preflight. (4) The router renders every description (generated, imported or legacy) as one line: whitespace runs, including newlines, collapse to one space, `<` and `>` become `&lt;` and `&gt;`, and an empty one reads `(no description)`, so text from untrusted chunks cannot close the block or forge a `- name:` row.

**Migration**: nothing is required of existing clients. A gateway or proxy that allowlists HTTP methods per route must allow `PUT` on `/collections/{name}/description` and `POST` on `/collections/{name}/describe`; a client with a closed enum of job types or kinds accepts `description`; a client that read a description verbatim and relied on `<`, `>` or line breaks inside the router prompt sees them escaped or collapsed there (the REST and MCP fields still return the stored text).

**Announced in**: this release.

---

### [next release] — `[ingest].parse_timeout_seconds` defaults to `0`: a PDF or image conversion is no longer time-bounded (2026-10-30)

**Surface**: `[ingest].parse_timeout_seconds` and `[ingest].parse_timeout_seconds_per_mb` in `archon-search.toml`; PDF and image ingest through REST, MCP and the CLI.

**What changed:** `[ingest].parse_timeout_seconds` now defaults to `0` (was `300`), and `0` means no wall-clock bound on a docling conversion, so a slow but working conversion is never abandoned. The old bound counted worker spawn, the docling import and the model load, so a large or slow-to-start file could lose its document (for example, a ~1 MiB PDF with a 300 s base and 10 s/MiB gets a 310 s bound). Validation is now `>= 0` (was `> 0`). A positive value keeps the previous behavior: that bound plus `parse_timeout_seconds_per_mb` (default `10`) seconds per MiB of the file; on expiry that one document fails with the sanitized error and the parse worker is replaced. `parse_timeout_seconds_per_mb` only scales a positive base. Trade-off: with the default, a genuinely wedged conversion (for example a malformed or hostile PDF) holds the single parse worker until the server restarts; that REST job also keeps its `[ingest].max_concurrent_tasks` slot and each later PDF or image job queues behind it holding its own, so once the cap (default `4`) is reached every REST ingest (`POST /ingest`, `POST /collections/`), text files included, is refused with `503` `ingest_busy` until restart. MCP `ingest_file` and `ingest_directory`, the watcher and sync take no slot: they block on the parse lock, each pinning a default-executor thread that the embedder and reranker also use, so starvation is possible. The stuck parse thread cannot be cancelled, so interpreter exit (the executor thread join) can hang until the process is killed. One hostile PDF can therefore disable PDF and image ingest until restart, and `/ready` and the container `HEALTHCHECK` will not notice. This supersedes the `300` default described in the earlier file-limits entry below.

**Migration**: nothing to do if you want documents never skipped for being slow. To restore a bound, set `[ingest].parse_timeout_seconds` to a positive value; do this if you ingest untrusted files, and make it generous, such as `3600`: the first parse of a fresh worker (spawn, docling import, model load) counts against it, and `300` is the value that skipped slow-to-start files.

**Announced in**: this release.

---

### [next release] — Python 3.13 or later is required; every dependency moves to its latest release; the wizard's NVIDIA torch swap targets CUDA 13.2 (driver 580 or later) (2026-10-29)

**Surface**: installation (`requires-python`), the `multilingual` extra, `archon-search wizard` on Linux x86_64 with CUDA, the published GPU Docker image, the MCP server's SDK.

**What changed:** (1) `requires-python` is `>=3.13` (was `>=3.12`); Python 3.12 can no longer install the package. Python 3.15 cannot install it yet either: `onnxruntime` 1.31.1 ships no `cp315` wheel and `chonkie-core` 0.10.2 does not build on 3.15 (checked 2026-10-29). (2) The `multilingual` extra installs `fasttext-predict` instead of `fasttext-wheel`; `fasttext-wheel` 0.9.2 raised `Unable to avoid copy while creating an array as requested` on every call under NumPy 2, so no document ever got a language tag. `fasttext-predict` 0.9.2.4 has wheels for CPython 3.9 to 3.13 but none for 3.14, so the extra installs without a compiler on 3.13; on 3.14 it builds from source and needs a C++ compiler. (3) The wizard's CUDA swap on Linux x86_64 installs the `+cu132` torch build from `https://download.pytorch.org/whl/cu132` (was `+cu126`): torch 2.15.0 exists with CUDA only on cu132. The CUDA 13 builds need NVIDIA driver 580 or later; the earlier build accepted driver 525 or later. On an older driver the CUDA check fails and the wizard writes `device = "cpu"`. (4) The GPU image base is `nvidia/cuda:13.4.3-base-ubuntu22.04` (was `13.0.3`); its `NVIDIA_REQUIRE_CUDA` accepts the driver branches 535, 570, 580, 590, 595 and 610, or a driver that reports CUDA 13.4 or later, so hosts on the 550, 565 and 575 branches no longer start it. (5) The MCP server runs on FastMCP 4.1.4 and MCP SDK 2.3.0 (was 3.4.11 and 1.30.0); per the FastMCP 4 upgrade guide the wire format is unchanged. (6) Locked versions are the latest releases, including torch 2.15.0, transformers 5.21.1, huggingface-hub 2.3.0, anthropic 2.3.0 and openai 3.41.0; four of them (transformers, huggingface-hub, mpmath, semchunk) exceed caps declared by other packages and are forced through `[tool.uv] override-dependencies`, which binds `uv lock` and `uv sync` only.

**Migration**: install with Python 3.13 (`uv tool install --python 3.13 archon-search`). On a host with a driver older than 580, run the CPU-only build (`--torch-backend cpu`) or update the driver. Reinstall the `multilingual` extra after upgrading; on Python 3.14 also make sure a C++ compiler is present. Re-ingest to give documents that were ingested while detection failed their language tag; chunks keep `language = ""` until then.

**Announced in**: this release.

---

### [next release] — exporting a collection another namespace owns is refused with `409` `collection_unavailable` (2026-10-29)

**Surface**: `POST /collections/{name}/export` (status `404` → `409`) and the MCP `export_collection` tool (`not_found` → `collection_unavailable`), only for a name another namespace owns.

**What changed:** exporting a collection owned by another namespace, the admin key included, answered `404` `Collection '<name>' not found` (MCP `not_found`), unlike every other write path, which refuses with the fixed text `collection name is not available to this namespace`. REST now answers `409` `{"error": "collection_unavailable", "detail": "collection name is not available to this namespace"}` and MCP answers `{"error": "collection name is not available to this namespace", "code": "collection_unavailable"}`. No job and no archive is created. A name that exists in no namespace still answers `404` (MCP `not_found`), so a caller can now tell a foreign name from an unused one; the text names no owner.

**Migration**: a client that treated the export `404` as "the collection is not mine" must also handle `409` `collection_unavailable`. Exports of a collection the caller's namespace owns are unchanged.

**Announced in**: this release.

---

### [next release] — a symlink given as an ingest `path` is refused (2026-10-28)

**Surface**: `POST /ingest`, `POST /collections/` (with `path`), MCP `ingest_file` and `ingest_directory`.

**What changed:** a `path` whose last component is a symlink to a file used to be resolved and its target ingested. It is now refused with `400` `path is unsafe: symlink_path` (MCP `path_unsafe`, `path is unsafe: the path is a symlink — give the real file or directory path`). A symlink to a directory is still accepted (a symlinked directory root such as macOS `/tmp` or an `allowed_roots` entry stays usable; the directory walk never follows a symlinked entry). The `denied_location` and `outside_allowed_roots` checks still run first on the link's target. Symlinked parent directories and symlinks to directories are unaffected, and paths named in `[collections]` do not go through this check.

**Migration**: send the real path of the file. `archon-search ingest --path` resolves the path on the client before sending, so the CLI `ingest` is not affected; `archon-search collection add` sends the path as typed.

**Announced in**: this release.

---

### [next release] — `POST /collections/{name}/import` and MCP `import_collection` accept a re-run after an import cancelled during `ingesting` (2026-10-28)

**Surface**: `POST /collections/{name}/import` (status `409` → `202`), MCP `import_collection` (`collection_exists` error → a job), and `archon-search import --wait` (exit `1` → `2`), only for a collection left by an import that was cancelled during `ingesting`, without `force_overwrite`.

**What changed:** a re-run without `force_overwrite` was refused up front with `409` `collection_exists` because the cancelled import had already written a meta row. The documented contract is that this re-run is accepted (`202`) and its job ends `FAILED` with `collection '<name>' already exists; use force_overwrite=true to overwrite`, so `import --wait` exits `2`. The route now recognises the leftover from the cancelled import's job record (same collection and namespace, `CANCELLED`, phase `ingesting`, claim not revoked) and lets the request through; the job-time guard still refuses to touch an existing collection. A complete collection, and a collection left by an import cancelled during the warm-up, still get `409`. The job record is evicted 7 days after its last update; after that the re-run gets `409` again.

**Migration**: a script that re-runs an import after cancelling it and expects `409` must read the job's `FAILED` `error` instead; either way, pass `force_overwrite=true` (`--force-overwrite`) to restore a complete copy.

**Announced in**: this release.

---

### [next release] — authorization: admin scope for key, sync, backup, maintenance, telemetry and collection-create routes; a collection name belongs to one namespace; API-key format rules; MCP tools fail closed (2026-10-25)

**Surface**: `POST /keys`, `GET /keys`, `DELETE /keys/{key_id}`, `POST /keys/rotate`, `POST /sync`, `POST /backup/trigger`, `POST /maintenance/trigger`, `GET /telemetry/*`, `POST /collections/` (status `403`); the MCP `create_key` (new `admin` parameter), `revoke_key` and `rotate_key` tools (`forbidden`); `POST /ingest`, `POST /collections/{name}/import` and the MCP `ingest_file`, `ingest_directory`, `delete_document` tools on a collection another namespace owns; `ARCHON_SEARCH_API_KEY`, the key file and the `[namespaces]` tokens (startup `ConfigError`); every MCP tool call without an authenticated request; the graph routes and `GET /collections/{name}/documents` (ACL filtering); the Python names `validate_token_and_get_namespace` and `KeyRecord`.

**What changed:**

- **Admin scope**: a key now carries an `admin` capability. The default key (`ARCHON_SEARCH_API_KEY` or `.search.env`) is admin; a `[namespaces]` token never is; a managed key (`keys.json`) is admin only if it was created with `"admin": true`. The routes listed under Surface (REST and MCP alike) answer `403` `{"detail": "this operation requires an admin API key"}` (MCP: `{"error": …, "code": "forbidden"}`) to any other key. `POST /collections/` is admin-only because it appends the path to the shared `archon-search.toml` collection list, which every namespace's sync processes. `DELETE /collections/{name}` is not admin-only.
- **Keys**: an admin key may manage any key. A non-admin key may create, list and revoke only non-admin keys of its own namespace: creating one for another namespace is `403` `a non-admin API key can only manage keys in its own namespace`, minting an admin key is `403` `only an admin API key can create an admin key`, and revoking a foreign or admin key id looks like an unknown id (`404`). `POST /keys` and the MCP `create_key` take an optional `admin: bool` (default `false`); `KeyResponse` and `KeyCreateResponse` carry `admin`. A `keys.json` written before this change has no `admin` field: such a record is admin exactly when it is a managed key (non-null `id`) of the `default` namespace, so existing default-namespace keys stay admin and every other record becomes non-admin; the resolved value is written on the next save. `keys.json` is cached by `(mtime, size, inode)`, so a revoke by another process is seen on the next request.
- **Namespace ownership**: a collection name is owned by the namespace that created it, and the store refuses every write to it from another namespace, the default admin key included: ingest (`POST /ingest` still answers `202` and the job ends `FAILED` with `error` `collection name is not available to this namespace`; MCP `ingest_file` / `ingest_directory` answer `{"error": "collection name is not available to this namespace", "code": "collection_unavailable"}`), delete, drop, count and import. `POST /collections/{name}/import` with `force_overwrite` can no longer drop another namespace's collection, and the "already exists" refusal no longer tells a foreign caller whether a name is taken (both give the same fixed job error). A table that has rows but no meta row counts as `default`-namespace data, as `list_collections` already reported it; an empty or absent table can be claimed by anyone. The ownership claim is written before the first rows land. Names are still global (one table per name), so "name taken" remains observable, with no owner or content. Library callers: `SearchStore.drop_collection` requires `namespace=`, and `collection_writer` takes an optional `namespace`.
- **Key format**: `ARCHON_SEARCH_API_KEY` and the key file must hold lowercase hex of at least 32 characters (generated keys are 64); `[namespaces]` tokens must be at least 32 printable ASCII characters without whitespace. A weak or invalid `ARCHON_SEARCH_API_KEY` is a startup `ConfigError` that names the rule but never the value (the `archon-search` CLI prints it as `Error: …`, exit `1`); before, the server warned and fell back to the key file, any lowercase hex of any length was accepted, and TOML tokens were not validated at all, so an empty token authenticated an empty `Bearer` value. A key file that cannot be read or holds an invalid key is also a startup `ConfigError` (the file is left untouched; delete it to have a key generated), where it used to be replaced. A generated key never overwrites a key file written meanwhile by a second starter. A `[namespaces]` token equal to the default key is a startup `ConfigError` (it would shadow the default key and demote it from admin). A non-ASCII or empty bearer token is `401` (it was `500` with a traceback).
- **MCP fails closed**: an MCP tool call that carries no authenticated request now answers `unauthenticated: this tool call carries no authenticated namespace` instead of running in the `default` namespace.
- **ACL**: the graph REST routes, the MCP graph tools, `GET /collections/{name}/documents` and MCP `list_documents` now hide ACL-restricted chunks. The `.acl` sidecar fails closed: a symlinked, oversized, non-UTF-8 or unreadable sidecar, an `_acl` of the wrong type or with only invalid names, denies access; a partly valid list keeps its valid names.
- **Python API**: `middleware_auth.validate_token_and_get_namespace` is renamed `authenticate_token` and returns an `AuthIdentity` (`namespace`, `admin`) instead of a namespace string. `KeyRecord` gains `admin`; the key-manager functions that returned dicts return `CreatedKey` and `RotationOutcome`.

**Migration**:

- Run every job that calls an admin-only route (`/sync`, `/backup/trigger`, `/maintenance/trigger`, `/telemetry/*`, `/keys/rotate`, `POST /collections/`, so also the `archon-search sync`, `collection add` and `backup --now` commands) with the default key, or with a managed key created with `"admin": true` (`POST /keys {"namespace": "default", "admin": true}` with an admin key). A `[namespaces]` token cannot call them any more: add the collection with an admin key or in `archon-search.toml`.
- Make every key at least 32 characters: lowercase hex for `ARCHON_SEARCH_API_KEY` (`python3 -c "import secrets; print(secrets.token_hex(32))"`), printable ASCII for a `[namespaces]` token; replace shorter ones and update the clients that send them. Docker: replace the `replace-me-…` placeholder keys in `.env`.
- A client that wrote into a collection name another namespace owns must use its own name; check job `error` for `collection name is not available to this namespace`.
- Treat the MCP `unauthenticated:` answer as a deployment error (a tool call outside an HTTP request).
- Rename `validate_token_and_get_namespace` to `authenticate_token` in code that imports it and read `.namespace` / `.admin` from the result.

**Announced in**: this release.

---

### [next release] — ingest: path policy with a credential deny list and `[ingest].allowed_roots`; a non-admin key needs `allowed_roots` for path ingest; request bodies over `[server].max_request_body_mb` are `413`; `503` `ingest_busy`; `max_file_mb` defaults to 100; zip, parse-time and discovery limits; hidden, `node_modules`, `venv` and `site-packages` directories are not walked (2026-10-25)

**Surface**: `POST /ingest`, `POST /collections/` and the MCP `ingest_file` and `ingest_directory` tools (`400` `path is unsafe: …`, MCP `path_unsafe`); every request (`413`); `POST /ingest` and `POST /collections/` (`503` `ingest_busy`); `[ingest]` and `[server]` config keys; directory ingest and the startup sync's file discovery; PDF and image parsing; the `GET /graph/cross-collection` route and the MCP `get_graph_cross_collection` tool (collection cap).

**What changed:**

- **Path policy**: every ingest path is checked by device and inode, so symlinks, hard links and letter case do not bypass it (a hard link to a server state file such as `keys.json`, `.secrets.env` or the job store is refused wherever it lies; a hard link to a credential-named file such as `.env` is refused only when a credential-named link to it is in the same directory, because such a file is known by name only). Always refused (`400` `path is unsafe: denied_location`; MCP `path_unsafe`, `path is unsafe: this location is never ingested (server state, credentials, system files)`): the data directory, the database, backup and telemetry directories, the key file, `keys.json`, `.secrets.env`, the config file, the job store file, the sync-suppression sentinel and the log file; `/proc`, `/sys`, `/dev`, `/root`, `/var/root`, `/etc/ssl/private`, `/etc/sudoers.d`; `/etc/passwd`, `shadow`, `gshadow`, `master.passwd`, `sudoers`; credential directories anywhere in the path (`.ssh`, `.aws`, `.gnupg`, `.kube`, `.docker`, `.azure`, `.gcloud`, `.oci`, `.password-store`, `.config/gcloud`, `.config/gh`, browser profiles, macOS Keychains and Safari data); credential files by name (`id_*`, `*_rsa*`, `.env`, `.env.*`, `*.pem`, `*.p12`, `*.pfx`, `*.keystore`, `*.jks`, `.netrc`, `.npmrc`, `.pypirc`, `.git-credentials`, `.pgpass`, `.search.env`, `.secrets.env`, `keys.json` and others); a `*.key` file only when it starts with a PEM header (or cannot be read). The parser reads only regular files (no symlinks, FIFOs or devices). The pipeline applies the credential deny list to every ingest, including collections from `[collections]`, which only skip `allowed_roots`. A directory ingest skips files in refused locations and logs one INFO line with the count.
- **`[ingest].allowed_roots`** (default `[]`, absolute paths): when non-empty, a client-supplied path must lie under one of them (`outside_allowed_roots`). **A non-admin key may supply a path only when `allowed_roots` is non-empty**: with it empty, REST answers `400` `path is unsafe: path-based ingest by this API key needs the operator to set [ingest].allowed_roots; send the content as inline documents instead` and MCP answers `path_unsafe` with the same text. Admin keys, inline `documents` ingest and deployments with only the default key are unaffected. The server logs one WARNING at startup when non-admin keys exist and `allowed_roots` is empty.
- **Request body cap**: `[server].max_request_body_mb` (default `32`, at least `1`). A larger body, declared by `Content-Length` or counted while streamed, is refused before authentication with `413` `{"detail": "request body too large", "code": "request_body_too_large"}` (it carries CORS headers for a configured origin). Before, a 1 MiB inline body was accepted and an unauthenticated oversized body got `401`.
- **Concurrent ingest cap**: `[ingest].max_concurrent_tasks` (default `4`). A further `POST /ingest` or `POST /collections/` is refused with `503` `ingest_busy` and `Retry-After`, before any lock, job or config write; jobs are not queued.
- **File limits**: `[ingest].max_file_mb` now defaults to `100` (was `0`, no limit); `0` still disables it. It also bounds one inline document. `[ingest].max_zip_entries` (`10000`) and `max_zip_uncompressed_mb` (`512`) are checked on the central directory of `.docx`, `.pptx`, `.xlsx` and `.epub` files before they are opened. `[ingest].parse_timeout_seconds` (`300`; superseded: the default is now `0`, see the 2026-10-30 entry) plus `parse_timeout_seconds_per_mb` (`10`, times the file size in MiB; `0` keeps the bound flat) bounds one PDF or image conversion; on timeout that one document fails with a sanitized error and the worker is replaced.
- **Discovery**: directory discovery runs off the event loop and stops at `[ingest].max_discovered_files` (default `100000`): a larger tree fails the job (REST) or answers `validation_error` (MCP) with `IngestTooManyFilesError` text instead of being truncated. The MCP `glob_pattern` is validated (at most 256 characters and 4 `**` segments). The walk no longer enters `node_modules`, `__pycache__`, `venv` or `site-packages`, and no longer indexes hidden directories (hidden paths were already skipped as files); it opens only a hidden credential or server-state directory such as `.ssh`, to count its files in the one INFO line of files skipped in denied locations. Files under `node_modules`, `__pycache__`, `venv` or `site-packages` are no longer indexed, where they were before.
- **Cross-collection graph**: `[graph].max_cross_collection_collections` (default `8`, at least `2`); more names are `422` (MCP `validation_error`).

**Migration**:

- Set `[ingest].allowed_roots` to the directories your clients may ingest from, in production and for every non-admin key or `[namespaces]` token that sends paths; otherwise switch those clients to inline `documents`.
- If you ingested anything from the data directory, a dotfile directory in the deny list or a file such as `.env`, move it or ingest it from a non-denied path.
- Raise `[ingest].max_file_mb` (or set it to `0`) if you ingest files over 100 MiB; raise `[ingest].parse_timeout_seconds` if a large scan still times out (superseded: the default is now `0`, see the 2026-10-30 entry). If you relied on `node_modules`, `venv` or `site-packages` content being indexed, ingest those paths as their own collection root or rename them.
- Send request bodies under `max_request_body_mb` (split large inline `documents` batches) or raise it; retry `503` `ingest_busy` after `Retry-After` or raise `max_concurrent_tasks`.

**Announced in**: this release.

---

### [next release] — network exposure: native `serve` binds `127.0.0.1`; CORS off by default; `/docs` and `/redoc` off and `/openapi.json` authenticated; minimal `/health`; graph viewer `?token=` replaced by view tokens; compose ports and the claude proxy are loopback and token protected (2026-10-25)

**Surface**: `archon-search serve` bind address; response headers (`Access-Control-*`); `GET /docs`, `/redoc`, `/openapi.json`; `GET /health`; `GET /graph/{collection}/view` and `GET /graph/{collection}` (query parameter, new `POST /graph/{collection}/view-token`); the uvicorn access log; `docker-compose.yml`; `scripts/claude-proxy.py`; `[server]` config keys.

**What changed:**

- **Bind address**: `archon-search serve` binds `127.0.0.1` unless `ARCHON_SEARCH_CONTAINER=1` (the Docker image sets it), where it binds `0.0.0.0`. `[server].host` and `ARCHON_SEARCH_HOST` win in both. Before, a native `serve` bound every interface by default. A config written by the wizard pins `host = "127.0.0.1"`, also inside a container.
- **CORS**: no CORS middleware by default (before: `Access-Control-Allow-Origin: *`). `[server].cors_origins` lists explicit `scheme://host[:port]` origins; `*` is a `ConfigError`; credentials are never allowed and the methods and headers are fixed.
- **API docs**: `[server].docs_enabled` (default `false`). Off: `/docs` and `/redoc` do not exist (`404` with a key, `401` without) and `/openapi.json` needs a key. On: all three are served without authentication, because Swagger UI fetches the schema without credentials and loads its JavaScript from a CDN. Only `/health` and `/ready` are exempt from authentication.
- **`/health`** answers only `{"status": "running"}`; the version and the MCP bind address are in the authenticated `GET /status`.
- **Graph viewer**: the `?token=` query parameter of `GET /graph/{collection}/view` is removed, because the access log, browser history and proxies recorded the API key. `POST /graph/{collection}/view-token` (authenticated) returns `{"view_token", "view_url", "expires_in"}` (60 seconds); open `view_url` (`/graph/{collection}/view?view_token=…`). A view token is scoped to one namespace and one collection and is accepted only by the viewer route (`view_token` query parameter) and `GET /graph/{collection}` (as the Bearer credential); it cannot mint another token. The viewer page embeds a view token, never the API key. The `uvicorn.access` logger redacts the values of `view_token`, `token`, `api_key` and `access_token`.
- **Compose**: `docker-compose.yml` publishes `127.0.0.1:8765:8765`, `127.0.0.1:18765:8765` and `127.0.0.1:18766:8765` (before: all interfaces).
- **Claude proxy** (`scripts/claude-proxy.py`, dev only): refuses to start without `CLAUDE_PROXY_TOKEN`, requires the `X-Claude-Proxy-Token` header to match it, accepts only loopback or `host.docker.internal` as `Host` and rejects any request with an `Origin` header. `scripts/claude-container-wrapper` and `docker-compose.override.yml` pass the token through.

**Migration**:

- To reach a native server from another host, set `[server].host = "0.0.0.0"` (or `ARCHON_SEARCH_HOST`) and put TLS in front of it. To reach the compose stack from another host, override the ports or use a reverse proxy.
- Browser apps on another origin: list the origin in `[server].cors_origins`.
- Set `[server].docs_enabled = true` only on a trusted network; otherwise fetch `/openapi.json` with a key.
- Health checks that read `version` or `mcp` from `/health` must read `GET /status` with a key; status-code checks are unchanged.
- Replace `…/view?token=<key>` URLs with a call to `POST /graph/{collection}/view-token` and open the returned `view_url`.
- Start the Claude proxy with `CLAUDE_PROXY_TOKEN=<random secret> python3 scripts/claude-proxy.py` and export the same variable where `docker compose` runs.

**Announced in**: this release.

---

### [next release] — data layout: exports and backups live in per-namespace directories, `output_path` and `--output-dir` are removed, archives are bound to their namespace; private file modes; the logged query fingerprint is keyed (2026-10-25)

**Surface**: `POST /collections/{name}/export` (body), `POST /collections/{name}/import` (`400` `path_unsafe`, `422` `archive_namespace_mismatch`), MCP `export_collection` and `import_collection`, `archon-search export` (`--output-dir`), `archon-search import`, the archive `manifest.json`, the backup loop's files; permissions of the data directory; the query fingerprint in logs and telemetry.

**What changed:**

- **Export**: the archive is written to `<data-dir>/exports/<namespace>/<collection>-<timestamp>.tar.gz`; the caller cannot choose a directory. `ExportRequest` has no fields and rejects any (`output_path` included) with `422`; the MCP `export_collection` tool and the CLI lose their path parameter (`archon-search export --output-dir` no longer exists; click rejects it). The job's `output_path` response field still names the file written. The manifest records `namespace`.
- **Import**: only an archive in the caller's own `<data-dir>/exports/<namespace>/` or its own `[backup].output_dir/<namespace>/` (default `<data-dir>/backups/<namespace>/`) is importable, for every key, admin included; any other path answers the same `400` `{"error": "path_unsafe", "reason": "outside_allowed_dirs"}` whether or not a file exists there. A manifest whose `namespace` differs from the caller's is `422` `archive_namespace_mismatch` (`archive was not exported from this namespace`). Archives made before this change have no `namespace` in the manifest: they are accepted when the file sits in the caller's own export or backup directory, and the default namespace may also import a file directly in the old flat `<data-dir>/exports/` (not recursive). The importer reads `manifest.json` up to 1 MiB and each document line up to 8 MiB and refuses more.
- **Modes**: directories the server creates inside the data directory are `0700` and are tightened if they exist; files it writes are `0600`: jobs, sync manifest and sentinel, progress, backup and maintenance state, telemetry files and directory (were `0644`), logs, key files, export and backup archives, the LanceDB directories. A shared directory outside the data directory (for example `/var/log`) is never chmodded. The model cache (`<data-dir>/models`) is tightened (directories `0700`, files `0600`) after every model download, and on a start that finds the weights cached each time a model loads while the directory is group- or world-accessible, so a `models` tree from an earlier version is fixed on the first start; the fasttext `lid.176.ftz` is written `0600` (was `0644`). The Docker entrypoint now sets `umask 077` before starting the server, so another uid reading the volume (a backup agent, a sidecar) no longer sees new files.
- **Query fingerprint**: the `query_fingerprint` in logs and telemetry is an HMAC-SHA256 truncated to 16 hex characters, keyed with the telemetry salt when `hash_doc_ids` is on and with a random per-process key otherwise (before: an unsalted SHA-256 of the query). Fingerprints no longer match across restarts unless the salt is configured, and cannot be dictionary-checked from logs.

**Migration**:

- Drop `output_path` from export requests and `--output-dir` from scripts; read the archive name from the finished job's `output_path` and copy it where you need it.
- To restore a pre-upgrade archive as the namespace that made it, put it in `<data-dir>/exports/<namespace>/` or `[backup].output_dir/<namespace>/` (scheduled backups already are) and import it from there; as the `default` namespace an old flat `<data-dir>/exports/<file>` also works. A backup written to another directory must be moved. An archive exported by namespace A cannot be imported by namespace B.
- Files and directories restored by `tar -x` take your umask: after restoring a data directory run `chmod -R go-rwx <data-dir>`.
- Anything that joined log fingerprints to a recomputed `sha256(query)[:16]` must stop.

**Announced in**: this release.

---

### [next release] — readiness and operations: `/ready` is `503` while the default models are not loaded after a failed warm-up, and warm-up retries in the background; new `[server]` and `[maintenance]` keys; Lance version cleanup; the default embedder no longer counts toward `embedder_cache_size` (2026-10-25)

**Surface**: `GET /ready` (`ready`, status code), `GET /status` `readiness`, the Docker `HEALTHCHECK`; `[server].graceful_shutdown_seconds`; `[maintenance].version_retention_hours`; `[database].embedder_cache_size`; startup and shutdown log lines.

**What changed:**

- **`/ready` rule**: when the startup warm-up ended `failed` and the default embedder (or, with a non-empty `reranker_model`, the reranker) is not loaded, `/ready` answers `503` with `ready: false` (`checks.models: "fail"`), because such a replica cannot embed (ingest fails, search runs on full-text only). The decision reads the live warm state, not `model_validation`. A per-collection model that failed to preload, a warm-up that timed out with the defaults already loaded, a probe-only failure and an empty `reranker_model` do not gate. This supersedes the older entries that say `fail` does not gate `ready`.
- **Self-healing**: after a failed warm-up the server retries loading the default models in the background (first retry after 5 s, doubling to a 300 s cap), reloads the per-collection models, sets the warm-up result `done`, re-runs model validation and stops once the defaults are warm; `/ready` returns `200` without a restart or traffic. Measured with the weights added after a failed offline start: `/ready` turned `200` 156 s later.
- **Docker healthcheck**: `HEALTHCHECK` probes `/ready` on `ARCHON_SEARCH_PORT` (default `8765`; a port set only in the TOML is not seen), so a container whose default model cannot load reports `unhealthy`.
- **Shutdown**: `[server].graceful_shutdown_seconds` (default `25`, at least `1`) is passed to uvicorn as `timeout_graceful_shutdown`; keep it below the 30 s that `docker stop` waits before `SIGKILL`.
- **Lance versions**: `[maintenance].version_retention_hours` (default `24`, at least `1`): each maintenance pass deletes table versions older than this for the meta table, every collection table and the graph tables (the newest version is never removed; before, versions were kept 7 days and the meta table was never cleaned). Passes run when `[maintenance].interval_hours > 0` or on `POST /maintenance/trigger`. LanceDB caches are capped at 64 MiB (metadata) and 512 MiB (index) per session.
- **Embedder cache**: the default `embedding_model` is the pipeline's own embedder: pinned, never evicted and not counted in `[database].embedder_cache_size`; it is loaded once (it used to be loaded twice). Model validation probes the pipeline's own instances after warm-up instead of loading throwaway copies, which lowers the startup memory peak.
- **Logging**: a failed model download logs a WARNING `model download failed for '<repo>': <ExcClass>: <scrubbed message>`; one startup WARNING reports when the estimated model memory (weights x 1.5 plus a 1536 MB baseline) exceeds the cgroup or RAM limit; a model build that fails after every waiter left is logged with its traceback.

**Migration**:

- Probes and orchestrators that treated `/ready` `503` as "still starting" now also see it for a replica whose default model cannot load; fix the cause (network, `HF_HUB_OFFLINE`, disk) or wait for the retry. Alert on `checks.models: "fail"` as before.
- Set `graceful_shutdown_seconds` below your orchestrator's stop grace period; set `[maintenance].interval_hours` if you want version cleanup on a schedule.

**Announced in**: this release.

---

### [next release] — dependencies and Docker image: `torch>=2.4`, transformers 5.13, docling 2.142, pillow 13 and other security upgrades; weights load from `safetensors` only; docling parses on the CPU on macOS; the image prefetches the PDF/OCR models and has a smaller writable set (2026-10-25)

**Surface**: `pyproject.toml` and `uv.lock`; the `[tool.uv.sources]` torch index on Linux; model loading (`use_safetensors`); PDF and image parsing on macOS; the graph NER model download; the `Dockerfile`, the entrypoint, `docker-compose.yml`, `.env.example`, `.dockerignore`, CI workflows.

**What changed:**

- **torch floor**: `torch>=2.4,<3.0.0` (was `>=2.2.2`): on Python 3.12, torch 2.2.2 and 2.3.1 cannot load ModernBERT and transformers 5.13 treats torch below 2.4 as absent. `transformers>=4.57,<5.14` is unchanged; the lock moves from 5.8.1 to 5.13.1 and the guard test now requires the locked version to be at least 5.10.0 (a security fix). On Linux, both x86_64 and arm64 resolve the CPU torch wheel from the PyTorch CPU index (arm64 used to resolve a CUDA build with the nvidia packages).
- **Locked upgrades** (`uv.lock`; `pip-audit` found 83 advisories in 12 packages before and none after): pillow 12.3.0 → 13.0.0, docling and docling-slim 2.117.0 → 2.142.1, pyjwt 2.13.0 → 2.15.1, filelock 3.32.2 → 4.2.4, urllib3 2.7.0 → 2.8.0, fastmcp 3.4.5 → 3.4.11, certifi 2026.7.22 → 2026.10.23, opentelemetry-api 1.44.0 → 1.45.1, setuptools 83.0.0 → 84.2.1, transformers 5.8.1 → 5.13.1, accelerate 1.15.0. torch stays 2.13.0 in the lock; the Docker image installs unlocked dependencies (torch 2.14.1 in the image at build time).
- **safetensors only**: the embedder, reranker and Jina conversion load with `use_safetensors=True`; a checkpoint that exists only as a pickle (`pytorch_model.bin`) is refused. The graph NER model (GLiNER) is downloaded at its pinned revision through the same allow-listed snapshot download (7 files) into `<data-dir>/models/graph` and loaded offline; before, `GLiNER.from_pretrained` fetched the whole repository unpinned.
- **docling on macOS**: the parse worker sets `DOCLING_DEVICE=cpu` on Apple silicon (an operator-set value wins), because docling 2.132 and 2.142 fail every PDF and image conversion on MPS with `Cannot convert a MPS Tensor to float64` (docling 2.117, the previous lock, did not). Scanned PDFs convert at roughly 2 s per page, so, when `parse_timeout_seconds` is positive, the parse timeout scales with file size (see the ingest entry).
- **Docker image**: it runs as uid 1000 with `HOME=/data`. A read-only root filesystem works with writable `/data`, `/tmp` and, whenever `ARCHON_EXTRAS` is non-empty, `/pip-packages` (the compose file now mounts a named volume for it). The image prefetches docling's layout and table-structure models at build time into `/opt/hf-cache` (`HF_HUB_CACHE`; about 0.5 GB larger), so the first PDF or image parse downloads nothing and works offline (a scanned-PDF ingest that took about 71 s on first use took 6 s); embedder, reranker and graph weights still load from `/data/models`. The image installs the system libraries `import cv2` needs (RapidOCR and docling's table model failed to import before). `.dockerignore` excludes tool caches, `.env*`, `.search.env`, `.secrets.env`, `keys.json` and `*.pem`, which shrinks the source layer. `.env.example` states the key rule. All 33 `uses:` lines of the CI workflows are pinned to commit SHAs.
- **Speed gate**: on linux/arm64 the CPU gate against fastembed fails for `bge-small-en-v1.5` (0.77), `bge-base-en-v1.5` (0.89) and `paraphrase-multilingual-MiniLM-L12-v2` (0.73) and passes for the other seven models; ADR 18 records the decision to keep PyTorch.

**Migration**:

- Re-sync the environment (`uv sync`) after pulling; a `pip` install needs `torch>=2.4`. A model that has only pickle weights must be replaced by a supported one.
- On Apple silicon expect slower PDF and image ingest; set `DOCLING_DEVICE` to override.
- Docker: use `--read-only` only with `/data`, `/tmp` and `/pip-packages` writable; rebuild or pull the image to get the prefetched models, and mount `/data/models` as before.

**Announced in**: this release.

---

### [next release] — embedder and reranker run on PyTorch: `[database].providers`, `reranker_providers` and `[graph].providers` are replaced by `device`; 19 embedders and 5 rerankers are supported; every model downloads again (2026-10-25)

**Surface**: `archon-search.toml` (`[database]`, `[graph]`); the environment variable `FASTEMBED_CACHE_PATH`; the set of embedding and reranker model names; `POST /collections/` and `PATCH /collections/{name}` (`422` text); `GET /status` `model_validation.provider_warnings` (device text); `archon-search wizard` (summary line, fallback warning, `--graph-providers`, config it writes, download sizes); the model weights under `<data-dir>/models`; the graph engine's CPU threading.

**What changed:**

- **Runtime**: the embedder and the cross-encoder reranker run on PyTorch (`transformers` model classes) instead of fastembed / ONNX Runtime. Stored vectors and reranker scores are unchanged within the parity thresholds of ADR 18 (embedder cosine at least 0.99994 with the vector norm unchanged; reranker score difference below 1e-4), checked against frozen fastembed outputs for every supported model, so no re-index is needed. The small differences for `BAAI/bge-small-en-v1.5`, `BAAI/bge-base-en-v1.5` and `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (worst cosine 0.9999981, 0.9999447, 0.9999921) come from fastembed's optimized ONNX graphs using the tanh approximation of GELU, not from quantization. `onnxruntime` stays installed for OCR and magika; archon-search no longer configures it.
- **Config keys removed**: `[database].providers` (default `[]`), `[database].reranker_providers` and `[graph].providers` are replaced by `[database].device` (default `"auto"`) and `[graph].device` (default `"cpu"`). Both take `auto`, `cpu`, `mps` or `cuda`; `auto` picks `cuda`, then `mps`, then `cpu`; one setting serves the embedder and the reranker (there is no split any more); an explicit `mps` or `cuda` that the host lacks steps down to `cpu` with a warning. `serve`, `start` and `install` refuse a config file that still holds a removed key: exit `1` with `Error: [database].providers was replaced by [database].device (auto|cpu|mps|cuda); see BREAKING.md`, likewise `[database].reranker_providers` and `[graph].providers` (`[graph].providers was replaced by [graph].device (auto|cpu|mps|cuda); see BREAKING.md`); a service unit that runs `serve` therefore crash-loops on such a file. `archon-search wizard` is the exception: it loads the file, prints `Dropping removed config keys [database].providers, [database].reranker_providers, [graph].providers (replaced by device; see BREAKING.md)` (naming the keys the file holds; `--dry-run` prints `Would drop …` and leaves the file untouched), drops them and writes `device`. `archon-search config show` still prints a legacy file and adds one stderr warning `Warning: removed keys … are still in the file; …` (exit `0`); `config set` validates the whole document with the loader's own rules and writes only if it passes, so `config set database.providers []` exits `1` with the `ConfigError` text above while `config set database.device auto` works on a legacy file; `config show|get|set` on a TOML syntax error print one line `Error: Failed to parse <path>: …` (exit `1`). An invalid value is `ConfigError` `[database].device must be one of ['auto', 'cpu', 'mps', 'cuda'], got '<value>'` (`[graph].device` likewise).
- **Environment variable removed**: `FASTEMBED_CACHE_PATH` is no longer read. Weights always live under `<data-dir>/models` (`ARCHON_SEARCH_DATA_DIR/models`; `/data/models` in the Docker image, which used to set `FASTEMBED_CACHE_PATH=/data/fastembed-cache`), in the Hugging Face hub layout, downloaded at pinned revisions; `HF_HUB_OFFLINE=1` turns a cache miss into an error instead of a download.
- **Supported models**: only the models in `archon_search/model_specs.py` are accepted: 19 embedders (was 41, fastembed's registry) and 5 rerankers (was 8). The exact names are listed in `tests/fixtures/runtime_parity/README.md` and in the error text below. Embedders: `BAAI/bge-small-en-v1.5`, `BAAI/bge-base-en-v1.5`, `BAAI/bge-large-en-v1.5`, `BAAI/bge-base-en`, `BAAI/bge-small-en`, `BAAI/bge-small-zh-v1.5`, `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`, `sentence-transformers/paraphrase-multilingual-mpnet-base-v2`, `intfloat/multilingual-e5-large`, `mixedbread-ai/mxbai-embed-large-v1`, `snowflake/snowflake-arctic-embed-xs`, `-s`, `-m`, `-l`, `sentence-transformers/all-MiniLM-L6-v2`, `thenlper/gte-base`, `thenlper/gte-large`, `ibm-granite/granite-embedding-small-english-r2`, `Qwen/Qwen3-Embedding-0.6B`. Rerankers: `Xenova/ms-marco-MiniLM-L-6-v2`, `Xenova/ms-marco-MiniLM-L-12-v2`, `BAAI/bge-reranker-base`, `jinaai/jina-reranker-v2-base-multilingual`, `BAAI/bge-reranker-v2-m3`. The quantized ONNX aliases (`…-Q`, `…-int8`) are not separate names. Any other embedding model name is rejected with `422` and `detail` `unsupported model '<name>'; supported: <comma-separated list>` on `POST /collections/` and `PATCH /collections/{name}`; an unsupported `[database].embedding_model` or `reranker_model` does not stop the server: it starts, `/ready` is `503` with `checks.models: "fail"` and the log carries the same text; `create_pipeline` still raises it, and the wizard pre-warm fails the install with it for the embedder and only warns for the reranker. Models that were accepted before and are not in the list include the `nomic`, `jina-embeddings-v2/v3`, `jina-clip`, `stella` and `potion` (static word-vector) families,  the CLIP / SigLIP text towers, `snowflake-arctic-embed-m-long` and the `-Q` alias of Qwen3; among rerankers the two English Jina v1 models and the `bge-reranker-v2-m3-int8` alias.
- **Wizard**: the summary's `Providers:` line is now `Device:`, with the labels `Apple GPU (mps)`, `CUDA` and `CPU`; until the accelerator check has run (after `Proceed?`) an accepted GPU shows `Apple GPU (mps) — checked after you confirm; CPU if it fails` (`CUDA — …`). A failed check prints `Warning: Apple GPU validation failed — falling back to CPU.` (`Warning: CUDA validation failed — falling back to CPU.` on NVIDIA; before: `CoreML validation failed`). A passed check writes `device = "auto"`. A host without a usable GPU, a declined prompt and `--disable-gpu` write `device = "cpu"` explicitly (before: `providers = []`). `--graph-providers` is removed (click rejects it as an unknown option); `--graph-device` takes `cpu`, `auto`, `mps` or `cuda`. The CoreML split (embedder on CoreML, reranker on CPU) no longer exists. On NVIDIA the wizard no longer swaps in `onnxruntime-gpu`; on linux/x86_64 it reinstalls torch as the `+cu126` build when PyTorch does not already see CUDA and verifies it in a fresh interpreter.
- **`provider_warnings`**: `GET /status` `model_validation.provider_warnings` keeps its shape. The device warning is `device unavailable: <requested>; models loaded on cpu` (before: `configured ONNX providers not available: <names>`); probe failures read `embedder probe failed; see the log for details` and `reranker probe failed; see the log for details`. `GET /ready` `checks.models` stays `warn` when the device stepped down.
- **Downloads**: PyTorch weights are a different file format and differ in size from the ONNX files, so every model downloads again on first use or at the wizard pre-warm. Planned download per profile (embedder plus reranker, was → now): English minimal 147 MB → 225 MB, balanced 330 MB → 572 MB, max 2300 MB → 2453 MB; multilingual minimal 220 MB → 471 MB (no reranker), balanced 2110 MB → 1670 MB, max 3350 MB → 2797 MB. The wizard's summary `Download:` total and the disk-space check use the new figures. The ONNX directories fastembed wrote into `<data-dir>/models` (for example `models--Qdrant--*` and `models--Xenova--*`; in older Docker images the volume path `/data/fastembed-cache`) are no longer used and are not deleted automatically.
- **Graph engine threads**: the process-wide `torch.set_num_threads(1)` pin that the graph extraction model applied is removed, because it made PyTorch embedding on CPU about 3× slower (bge-small: 131 → 44 passages/s on an Apple M4 Pro). PyTorch now uses its default thread count in the server process, so graph extraction and embedding can use more CPU cores than before.

**Migration**:

- Stop the service first (`archon-search stop`): under launchd or systemd it would crash-loop on the old keys. Upgrade the tool, then remove `providers` and `reranker_providers` from `[database]` and `providers` from `[graph]` and set `device = "auto"` (or `"cpu"` to force CPU) in `[database]` and, if you ran the graph model on an accelerator, `device = "mps"`, `"cuda"` or `"auto"` in `[graph]`. Either re-run `archon-search wizard` (it drops the keys and writes `device`; it still asks its usual profile questions, including the confirmation before it changes the embedding model) or edit the file. Tested sequence for the second route (macOS shown; with GNU `sed` drop the `''` after `-i`; it handles single-line `providers = [...]` entries, which is what the wizard wrote, and a hand-wrapped multi-line array needs a manual edit):

  ```sh
  CFG=~/.archon-search/archon-search.toml            # <data-dir>/archon-search.toml if you moved it
  cp "$CFG" "$CFG.pre-pytorch"
  sed -i '' -E '/^(providers|reranker_providers)[[:space:]]*=/d' "$CFG"
  archon-search config set database.device auto --config "$CFG"     # or cpu
  archon-search start
  ```

  Then check `curl -s localhost:8765/ready` returns `"ready":true` and `GET /status` `model_validation` has `embedder_ok` and `reranker_ok` `true` with `provider_warnings: []`. The existing index needs no re-index: on a copy of an index built by the fastembed build, the new build returned identical ranked results for 12 of 12 queries.
- Replace `--graph-providers …` in scripts with `--graph-device cpu|auto|mps|cuda`, and any match on the `Providers:` summary line or the `CoreML validation failed` text with `Device:` / `Apple GPU validation failed`.
- Stop setting `FASTEMBED_CACHE_PATH`; to share or relocate weights, relocate the data directory's `models/` (`ARCHON_SEARCH_DATA_DIR`). In Docker, mount the volume at `/data/models` instead of `/data/fastembed-cache`.
- Check every collection's `embedding_model` and `[database].embedding_model` / `reranker_model` against the supported list. For an unsupported collection model, `PATCH /collections/{name}` with a supported `embedding_model` (this triggers a reindex), or add the collection again with one. An unsupported model has no drop-in path; models that need the vendor's custom code or are static tables are not available.
- Plan for the re-download (sizes above). Once `start` has succeeded with the new weights, remove the ONNX files that are no longer read; do not `rm -rf models--Qdrant--*`. `huggingface_hub` keeps every blob in one shared `<data-dir>/models/blobs/` and the per-repo `blobs/` and `snapshots/` entries are symlinks into it, so deleting the repo directories frees nothing (about 2.7 GB of ONNX-only blobs stayed behind in a test). Use the hub CLI, which counts references to the shared blobs (on a copy of a real models directory: 12.1 GB to 6.2 GB). The `hf` binary ships in the tool environment (`"$(uv tool dir)/archon-search/bin/hf"` for a `uv tool` install):

  ```sh
  HF="$(uv tool dir)/archon-search/bin/hf"
  D=~/.archon-search/models                           # <data-dir>/models
  "$HF" cache ls --cache-dir "$D"                     # review first
  # whole ONNX-only repos (take the names from `ls "$D"`; examples):
  "$HF" cache rm --cache-dir "$D" -y model/Qdrant/bge-small-en-v1.5-onnx-Q model/Qdrant/multilingual-e5-large-onnx \
      model/Qdrant/paraphrase-multilingual-MiniLM-L12-v2-onnx-Q model/Xenova/ms-marco-MiniLM-L-6-v2
  # the ONNX file inside a repo the new build also uses; a file target cannot be mixed with repo targets, one call per file:
  "$HF" cache rm --cache-dir "$D" -y hf://models/jinaai/jina-reranker-v2-base-multilingual/onnx/model.onnx
  ```

  The jina reranker's `onnx/model.onnx` (1.1 GB) sits inside the same repo and revision the new build uses (it adds `model.safetensors` next to it), so a repo-directory delete would miss it; other repos fastembed fed from their own repo (for example mxbai, snowflake, thenlper) can hold `onnx/` files the same way. Leave every other directory: the language-ID model (`lid.176.ftz`), the graph model (`graph/`) and the new PyTorch snapshots live in the same folder. In an old Docker volume, `/data/fastembed-cache` is unused and can be deleted.
  Run the cleanup only after the first successful start: until then the ONNX copy is the only offline fallback.
- Anything that matched the `422` or warning texts above must match the new ones.

**Announced in**: this release.

---

### [next release] — wizard: every yes/no question takes only `y` or `n` and re-asks otherwise; `Proceed?` and the summary now come before the CoreML/CUDA model check (2026-10-23)

**Surface**: `archon-search wizard` interactive stdin/stdout (prompt texts, accepted answers, order of steps) and what a declined `Proceed?` leaves behind. Flags, exit codes, `--non-interactive` and the config file format are unchanged.

**What changed:**

- **Answers**: all yes/no questions (multilingual, GPU confirm, reranker, code enrichment, watcher, telemetry, eager load, AI query expansion, LLM graph enrichment, the config-overwrite confirm, the graph-accelerator offer and `Proceed?`) accept exactly `y` or `n`, either case. Enter on its own, `yes`, `no` and anything else print `Please answer y or n.` and the question is asked again, with no limit — a wrong answer no longer picks the default or aborts the install (a stray `ESC b` from Option+arrow typed during a download used to abort at `Proceed?`). Keys typed before a question is shown are discarded when stdin is a terminal. A closed stdin (EOF) still answers each question's old default. The prompts now end `[y/n]: ` instead of `[y/N]: ` / `[Y/n]: `. Choice and typed prompts (profile, provider, model, URL, routing, log format, `accept`, `yes` before an index is deleted) are unchanged.
- **Order**: the disk-space check, the summary (with its `Download:` total) and `Proceed? [y/n]` now run before the Apple Silicon CoreML / NVIDIA CUDA check, which downloads and loads both models. Declining at `Proceed?` therefore downloads nothing, runs no check and writes no `[database].providers` (before, it left the checked providers written). The summary's `Providers:` line shows `CoreML (Apple Silicon) — checked after you confirm; CPU if it fails` (`CUDA — …` on NVIDIA); after the check the wizard prints the outcome as a second `  Providers:  …` line.

**Migration**: scripts that feed the interactive wizard answers on stdin must send `y` or `n` for each yes/no question — a blank line or `yes` is now re-asked and shifts every later answer — and must match `[y/n]: ` instead of `[y/N]: ` / `[Y/n]: `. Use `--non-interactive` with flags for unattended installs.

**Announced in**: this release.

---

### [next release] — a job cancelled while `PENDING` is `CANCELLED`, not `process_restart`, after a restart; it no longer arms the startup-sync crash-loop guard (2026-10-22)

**Surface**: `GET /jobs` / `GET /jobs/{id}` `status` and `error` of an ingest or reindex job — any job `DELETE /jobs/{id}` cancels while it is `PENDING` — that the server finds still `CANCELLING` when it starts; `GET /status` `sync_result` and `GET /ready` `checks.sync` on that boot (and, through the sticky sentinel, every later one); the retry chain of such a path ingest. OpenAPI is unchanged.

**Behaviour-only change — no schema field was added, removed or retyped.** The job store file gains one key on such a row, `cancelled_before_start` (written only when `true`); `GET /jobs` serves no such field.

**What changed:** `DELETE /jobs/{id}` on a `PENDING` job answers `202` `CANCELLING`, and the job's task then refuses to claim it `RUNNING` and writes `CANCELLED`, so nothing runs. A restart before that task ran — an ingest `MaintenanceLoop` re-enqueued, parked on the collection lock with no time limit; a retry left `PENDING` because its dispatch failed and so did the write recording that; a reindex still loading its embedding model; a task-less `PENDING` row an older server saved — found the job `CANCELLING`, which the load recovery reads as "the process died while it ran". It rewrote the job `FAILED` `"process_restart"` and, for an ingest, armed the crash-loop guard: the next boot suppressed the startup sync (`sync_result: "suppressed"`, `checks.sync: "warn"`) and wrote the sticky sentinel that suppresses every later boot until a clean `POST /sync` — for a job that never started, which a job still `PENDING` at load (rewritten `FAILED` `never started; the server restarted before it ran`, no guard) is not. `DELETE /jobs/{id}` now records, with the `CANCELLING` write, that the job was still `PENDING`, and the load completes that cancel as its task would have: the job is `CANCELLED`, with no `error` and no guard, and the startup sync runs. Unchanged: a job cancelled while `RUNNING` keeps running (a cancel does not interrupt its task), so one still `CANCELLING` at load is `FAILED` `"process_restart"` and an ingest of it arms the guard as before; so is a `CANCELLING` row saved without the new key.

- **Retry chains**: a client's cancel still ends its path's retries, but as it does when the task finishes the cancel: the `CANCELLED` job supersedes the path's older `FAILED` ingest jobs, which stay `FAILED` until the job store evicts them (7 days after their last update). Before, the `process_restart` job ended the chain by moving every `FAILED` ingest job of the path to `FAILED_EXPIRED`, raising `failed_expired_ingest_count`.
- **Downgrade**: an older server cannot read `cancelled_before_start`; as with `ingest_options` and `cancel_requested` (the 2026-10-21 failed-ingest retry entry), it treats a job store file holding such a row as corrupt and starts with an empty job list — all job history, and the crash marker the startup-sync guard reads, is lost. Back up `archon-search-jobs.json` before downgrading.

**Migration**: nothing to do after an upgrade. A script that lists `FAILED` `process_restart` jobs to find work the server died in no longer sees a job cancelled before it started — it is `CANCELLED`: read `GET /jobs?status=CANCELLED` for a cancel you requested. An operator who cancelled a `PENDING` ingest and then restarted should expect the startup sync to run on that boot, not `sync_result: "suppressed"`. Re-submit a path whose retries the cancel ended to ingest it again.

**Announced in**: this release.

---

### [next release] — a sync (startup or `POST /sync`) now refuses `DELETE /collections/{name}` while it writes that collection and skips a collection deleted mid-sync; it no longer drops a collection a job or writer may still write (2026-10-22)

**Surface**: `DELETE /collections/{name}` (status and body); the `result` of a `POST /sync` job and of the startup-sync job (`errors`, `added`, `updated`, `unchanged`, `removed`); the startup sync's outcome on `GET /status` / `GET /ready` (an `errors` entry makes it `failed`, as any per-collection error does). OpenAPI: only the `description` of the `503` of `DELETE /collections/{name}` changes (it names the collection sync).

**Behaviour-only change — no schema field was added, removed or retyped.** A sync (`SearchCollectionSync.sync()`, run by the lifespan's startup sync and by `POST /sync`; `archon-search sync` calls `POST /sync`) creates no collection-scoped job — its `SyncJob` names no collection — yet it writes every collection of the list it started with, and the pipeline re-creates a missing table and meta row. A `DELETE` that dropped a collection mid-sync therefore answered `200` and the collection reappeared. Conversely the sync's own drop of a collection gone from the config took no collection lock and consulted no job, so it could drop a collection a reindex, an import, a migration or an MCP ingest was still writing. The sync now registers in `SearchStore.collection_writer` around each collection's write, skips a collection the live config no longer holds, and drops a collection gone from the config only under the collection lock and only while no job or registered writer may write it.

**What changed:**

- **A `DELETE` while a sync writes that collection is `503` `store_busy`**: the same body as the 2026-10-22 writer refusal above — `detail` `an MCP ingest or a collection sync is in progress on this collection; retry after it completes` (reworded: it named only a filesystem-watcher sync), `code` `store_busy`, `Retry-After: 30` — nothing dropped and the config untouched. Before, it answered `200`. A sync registers for the write of one collection at a time, not for its whole run: a `DELETE` of a collection the sync is not writing at that moment is accepted, and a collection large enough to take minutes to ingest refuses `DELETE` for those minutes only. The registration is released however the sync ends (an error, a shutdown or a cancellation included).
- **A collection deleted before the sync reaches it is not re-created**: the sync re-reads the live config after registering (under the collection lock `DELETE` holds across its config edit and drop) and skips a collection whose name the config no longer gives that folder (the folder is gone from the config, or was added back under another name) — nothing is written, the collection is in none of `added` / `updated` / `unchanged` / `errors`, it is not recorded in the sync manifest, and the sync logs it at INFO (`sync: collection '<name>' skipped — its folder is no longer configured under that name (deleted)`). Before, the sync re-created its table and meta row from the list it started with.
- **A collection whose lock the sync cannot take is skipped, not failed**: when another write holds the collection lock past `INGEST_LOCK_TIMEOUT_S` (30 s) at the moment the sync would register, the sync writes nothing for it and adds `sync of collection '<name>' skipped: the collection is busy with another write; the next sync retries it` to `result["errors"]` (logged at WARNING); the other collections are still synced, and the skipped one does not become managed by the manifest. Before, each file's store write waited for the lock on its own, and a write that timed out became that file's `error` result (counted in the collection's `error_count`) while the collection was still reported as synced; the indexing state of a skipped collection is now left as it was.
- **A collection gone from the config is not dropped while a job or writer may write it**: the sync's drop now takes the collection lock and makes the checks `DELETE` makes — `JobStore.find_active_collection_job` (any namespace) and `SearchStore.has_active_writer`. When either finds a writer, or the lock is not acquired within `INGEST_LOCK_TIMEOUT_S`, the table is kept, the sync logs WARNING and adds `collection '<name>' is no longer configured but was not removed: it is busy; the next sync retries` to `result["errors"]`, and the collection stays in the sync manifest so the next sync drops it once the writer has ended. Skipping rather than failing the sync was chosen because the rest of the sync is independent of that drop. As with any `errors` entry, the startup sync then ends `failed` and a manual `POST /sync` leaves the degraded state in place until one completes without errors.
- **Not covered**: the sync `archon-search install` runs once in its own process (`install/installer.py`) shares no writer registry or job store with a running server, and a second server process on the same data directory is not guarded either. The one-time legacy `archon-history` → `sessions` rename a sync may perform is unguarded too.

**Migration:** treat a `503` `store_busy` from `DELETE /collections/{name}` as "retry after `Retry-After`", whatever its `detail`; do not match the `detail` text. A client that reads a sync job's `result["errors"]` should treat the two new entries as "retry the sync later", not as a failed ingest; their text is fixed and carries no exception detail.

**Announced in**: this release.

### [next release] — `DELETE /collections/{name}` also returns `503 store_busy` while an MCP `ingest_file` / `ingest_directory` or a filesystem-watcher sync writes the collection; the watcher ignores a collection deleted from the config (2026-10-22)

**Surface**: `DELETE /collections/{name}` (status and body, a config-only collection included); the MCP `ingest_file` and `ingest_directory` tools (their existing `store_busy` error, and how long a `DELETE` of their collection is refused); the filesystem watcher (`[collections].watch = true`) after a `DELETE`. OpenAPI: only the `description` of the `503` of `DELETE /collections/{name}` changes.

**Behaviour-only change — no schema field was added, removed or retyped.** An MCP `ingest_file` / `ingest_directory` call and a watcher-triggered sync create no job, so the job guard of `DELETE /collections/{name}` (the 2026-10-21 entry below) could not see them. Each takes the collection lock per store write only, and re-creates a missing table and meta row on its next file, so a `DELETE` that dropped the collection mid-write answered `200` and the collection reappeared. These writers now register in `SearchStore.collection_writer` (under the collection lock) for their whole run, and `DELETE` refuses while one is registered. The watcher also kept its startup snapshot of `{collection: path}` after a `DELETE` removed the path from the config, so a file changed later re-created the deleted collection from whatever its stale indexing state called changed; it now skips a path no longer in the config.

**What changed:**

- **A `DELETE` while such a writer runs is `503` `store_busy`**: `detail` `an MCP ingest or a collection sync is in progress on this collection; retry after it completes`, `code` `store_busy`, `Retry-After: 30` (`COLLECTION_WRITER_IN_PROGRESS_DETAIL`, `archon_search/server/_ingest_lock.py`), nothing dropped and the config untouched. The writer is matched by collection name in any namespace (the table and the lock are keyed by name), and a collection registered in the config with no meta row yet is refused too (the writer would create its table). The check runs under the collection lock, after the job check: with a job and such a writer on the collection, the refusal names the job (`job <id> is in progress; …`). A `DELETE` that waits past `INGEST_LOCK_TIMEOUT_S` still gets the lock-timeout body. Before, it answered `200`.
- **How long it refuses**: an MCP `ingest_directory` registers for the whole call, which can last minutes for a large directory; an `ingest_file` for the one file; a watcher sync for its whole run. The registration is released however the call ends (an error, a client disconnect or cancellation included), so none can block `DELETE` after it has ended.
- **The MCP tools take the lock before they start**: they wait up to `INGEST_LOCK_TIMEOUT_S` (30 s) for the collection lock to register, before the pipeline reads any file — behind a `DELETE`, a reindex's store write or another write — and then answer `{"error": "store busy: lock acquisition exceeded 30.0s", "code": "store_busy"}` (the error they already gave when a store write timed out; now it can also come first, with nothing ingested). An invalid `collection` argument is now rejected at that registration, before the file is read, with the same `internal_error` it produced when the pipeline reached the table (`ingest_file` of an unreadable file with an invalid collection name used to answer the file's `parse_error` first).
- **A deleted collection is not re-created by the watcher**: after `DELETE` removes a watched collection's path from the config, a change in its directory is logged at INFO (`watcher: change in '<path>' ignored — that folder is no longer configured as collection '<name>' (deleted)`) and nothing is synced. The observer keeps running (`GET /status` `readiness.watcher.watching` still lists the name until a restart), and re-adding the same path with `POST /collections/` resumes the sync when it gets the same collection name; under another name, its changes are ignored until a restart (`POST /sync` still picks them up). A sync that cannot take the collection lock within `INGEST_LOCK_TIMEOUT_S` is skipped and logged at ERROR by the watcher; the next change in the directory syncs it again.
- **A sync run by `POST /sync` or at startup** registers per collection too, and its own drop of a collection gone from the config honours the same guard: see the next entry up (tech-debt CON-7).

**Migration:** treat a `503` `store_busy` from `DELETE /collections/{name}` as "retry after `Retry-After`", whatever its `detail`; to delete a collection promptly, let its MCP ingest return (or cancel it) first. Do not match the `detail` text. An MCP client that handles `store_busy` from `ingest_file` / `ingest_directory` needs no change.

**Announced in**: this release.

### [next release] — `PATCH /collections/{name}`, in-place `POST /collections/{name}/migrate` and MCP `update_collection` answer `404` for a collection dropped meanwhile and `503` `store_busy` on a lock timeout (2026-10-22)

**Surface**: `PATCH /collections/{name}`; `POST /collections/{name}/migrate` when in-place migrations are applied (the in-place-only `200` path, and the in-place step that runs before a rewrite migration's `202`); the MCP `update_collection` tool. OpenAPI: `PATCH /collections/{name}` and `POST /collections/{name}/migrate` gain a `503` response (`ErrorDetail`, description `Store busy (code store_busy): the collection lock was not acquired in time`) and their descriptions name the new `404` / `503`. No schema field was added, removed or retyped.

**Behaviour change.** Each of these read the collection's meta row without the collection lock, changed it, and wrote it back through `update_collection_meta`, which upserts. A `DELETE /collections/{name}` that dropped the collection between the read and the write was undone: the write re-inserted the dropped collection's meta row, leaving a row with no table behind it, and the request answered success. They now take the collection lock, read the row again under it, and write that row (`SearchStore.locked_collection_meta`), so a `DELETE` cannot interleave and a change another write made in between is no longer overwritten with stale values.

**What changed:**

- **A collection dropped meanwhile is `404`, not success**: `PATCH` and the in-place `migrate` answer `404` `{"detail": "Collection '<name>' not found"}` (the body of their existing `404`); the MCP tool answers `{"error": "Collection '<name>' not found", "code": "not_found"}`. No meta row is written, so the dropped collection stays dropped. Before, `PATCH` answered `200` with a `CollectionDetail` and the MCP tool the collection's detail dict, each with the row re-inserted; `migrate` re-inserted it when the `DELETE` took the lock between its own re-read of the row and its write, and answered `200` `{"migrations_applied": [...]}` — also when the `DELETE` had finished before that re-read (then it wrote nothing).
- **A lock timeout is `503` `store_busy`, not a server error**: when another write holds the collection lock past `INGEST_LOCK_TIMEOUT_S` (30 s), `PATCH` and `migrate` answer `503` `{"detail": "collection is busy with another write; retry after Retry-After seconds", "code": "store_busy"}` with `Retry-After: 30` (the body of every other lock-timeout `503`), and the MCP tool answers `{"error": <store busy message>, "code": "store_busy"}`. Before, `PATCH` let the store's `StoreBusyError` escape as an unhandled `500`, `migrate` answered `500` `{"detail": "migration failed: internal error"}` and the MCP tool `internal_error`. The in-place migrations themselves have been applied when `migrate` answers `503` (they are idempotent; only `schema_version` is not recorded), so a retry is safe.
- **The lock is held only for the re-read, the guards and the write**: `PATCH` and `update_collection` validate the model, and `migrate` applies its migrations, before they take the lock; they hold it for the re-read, the `409` guard while a reindex runs, and the write. An ingest holding the lock delays them by up to `INGEST_LOCK_TIMEOUT_S`, as it already delayed their write.

**Migration:** treat a `404` from these calls as "the collection no longer exists" (re-create it, or stop) and a `503` / `store_busy` as "retry after `Retry-After`". Do not retry a `404`. A client that treated every non-`2xx` from `migrate` as a failed migration needs no change; one that matched the `500` body for a lock timeout must now branch on `code == "store_busy"`.

**Announced in**: this release.

### [next release] — an import with `force_overwrite` no longer drops a collection another job may still write; its job fails instead (2026-10-22)

**Surface**: the `status` / `error` of an import job started with `force_overwrite=true` (`GET /jobs`, `GET /jobs/{id}`, the CLI's `import --wait` stderr, MCP `import_collection`'s job), when its target collection already exists; `POST /jobs/{id}/resume` of such a failed job. `POST /collections/{name}/import` itself is unchanged (`202`; the drop never ran in the route). No OpenAPI change.

**Behaviour-only change — no schema field was added, removed or retyped.** The import's task dropped the existing table and deleted its meta row without taking the collection lock or consulting the job store, so it could drop a collection while a reindex, migration, metadata reindex, community rebuild, ingest or another import was still writing it — the race `DELETE /collections/{name}` has refused since the 2026-10-21 entry below. It now takes the same guard when the job runs: it holds the collection lock across the existence check, the table drop and the meta-row delete, and refuses — dropping nothing — while another job may still write the collection (`JobStore.find_active_collection_job`, any namespace, ignoring the import's own job).

**What changed:**

- **A refused overwrite fails the job**: the job ends `FAILED`, without claiming the collection, which keeps every row and its meta row. `error` is `force_overwrite refused: job <id> is in progress; retry after it completes` when the blocking job belongs to the caller's namespace, else `force_overwrite refused: a job is in progress on this collection; retry after it completes`, or `force_overwrite refused: collection is busy with another write; retry after it completes` when the collection lock is not acquired within `INGEST_LOCK_TIMEOUT_S`. Before, the import dropped the collection and ran to `DONE`. A job fails, rather than the request answering `503`, because the drop happens after the `202`, once the scheduler runs the job.
- **Blocking jobs**: on the collection, in any namespace, a base ingest `RUNNING`/`CANCELLING`, a reindex `PENDING`/`RUNNING`/`CANCELLING`, or an import, migration, non-dry-run metadata reindex or community rebuild `RUNNING`/`CANCELLING` (`COLLECTION_WRITING_JOB_STATUSES`) — the list `DELETE` uses. Another import `RUNNING` on the same name blocks too, so two imports of one collection started together can refuse each other; a `QUEUED` import, an export and a finished job never block. An import of a collection that does not exist is never refused (nothing is dropped; an import creates its target), and without `force_overwrite` nothing changes (the `already exists` refusal, no lock).
- **Detail text moved**: `COLLECTION_JOB_IN_PROGRESS_DETAIL` and `COLLECTION_JOB_IN_PROGRESS_DETAIL_TEMPLATE` now live in `archon_search/server/_ingest_lock.py` (were `routes_collections.py`), shared with `DELETE`, whose `503` body is unchanged.

**Migration:** a script that imports with `force_overwrite` while it may also reindex, migrate, ingest into or import the same collection must wait for those jobs to reach a terminal status (`GET /jobs/{id}`) before the overwrite; a job that failed `force_overwrite refused: …` is retried with `POST /jobs/{id}/resume` (it never claimed the collection, so it re-runs as a fresh import) or a new import. Do not match the `error` text beyond its `force_overwrite refused: ` prefix.

**Announced in**: this release.

### [next release] — the lock-timeout `503 store_busy` of the collection-writing routes no longer says "reindex in progress"; its `detail` is reworded (2026-10-22)

**Surface**: the `503` body of `POST /ingest`, `DELETE /collections/{name}`, `POST /collections/{name}/reindex`, `POST /collections/{name}/reindex-metadata` and `POST /graph/{collection}/rebuild-communities` when the per-collection lock is not acquired within `INGEST_LOCK_TIMEOUT_S` (`archon_search/server/_ingest_lock.py`, `acquire_collection_lock_or_503`); the OpenAPI `description` of the `503` of `POST /ingest` and `POST /collections/`.

**Behaviour-only change — no schema field was added, removed or retyped.** The lock holder may be any write — an ingest, a `DELETE`, another job's creation, a reindex — so the `detail` now names none of them: `{"detail": "collection is busy with another write; retry after Retry-After seconds", "code": "store_busy"}` (was `"reindex in progress; retry after Retry-After seconds"`). `code` `store_busy`, status `503` and `Retry-After: 30` are unchanged. `POST /collections/` keeps its own `503` body (`{"detail": "store busy; retry in N seconds"}`, no `code`). The MCP surface is unaffected (it reports the store's own `StoreBusyError` message with `code` `store_busy`). OpenAPI: the `503` description of `POST /ingest` is now `Store busy (code store_busy): the collection lock was not acquired in time` and that of `POST /collections/` `Store busy — another write holds the collection` (both were `Store busy — reindex in progress`).

**Migration:** branch on `code == "store_busy"` and honour `Retry-After`; stop matching the word "reindex" in the `detail`. Earlier entries in this file that quote the old body carry a pointer to this one.

**Announced in**: this release.

### [next release] — `DELETE /collections/{name}` returns `503 store_busy` while any job may still write the collection, not only an ingest; the refusal's `detail` is reworded; reindex jobs report their `collection` (2026-10-21)

**Surface**: `DELETE /collections/{name}` status and body (a config-only collection included); the `collection` of a reindex job in `GET /jobs`, `GET /jobs/{id}` and the `POST /collections/{name}/reindex` `202` body; the `status` / `error` of a reindex job found `PENDING` when the server starts; `POST /collections/{name}/reindex`, `POST /collections/{name}/reindex-metadata` and `POST /graph/{collection}/rebuild-communities` (new `503` `store_busy`, `404` when a `DELETE` drops the collection meanwhile, and a `409` duplicate-job check that now also catches a concurrent submission); `POST /collections/{name}/reindex` on a server that is not ready (`503` before any `404` or `409`), and `POST /collections/{name}/reindex-metadata` and `POST /graph/{collection}/rebuild-communities` on a server without a search store (`503` where a `500`).

**Behaviour-only change — no schema field was added, removed or retyped.** A metadata-reindex job's row in the job store file gains one key, `dry_run`; `GET /jobs` does not serve it. OpenAPI's `503` description for `DELETE /collections/{name}` now names the job kinds, that of `POST /collections/{name}/reindex` adds the store-busy case, and `POST /collections/{name}/reindex-metadata` and `POST /graph/{collection}/rebuild-communities` now declare a `503` (`ErrorDetail`) covering both the store-busy and the service-not-ready case.

**What changed:**

- **More jobs block `DELETE`**: the `503` `store_busy` refusal covered only a base ingest job `RUNNING`/`CANCELLING` on the collection; a `DELETE` racing any other job dropped the collection, and the job's later writes re-created its table or meta row. It now also refuses while, on the collection in any namespace, a reindex job is `PENDING`/`RUNNING`/`CANCELLING` (a `PENDING` reindex is loading its embedding model, holding no lock), or an import, migration, community-rebuild or non-dry-run metadata-reindex job is `RUNNING`/`CANCELLING` (`COLLECTION_WRITING_JOB_STATUSES`, checked by `JobStore.find_active_collection_job` in `archon_search/jobs/store.py`). Never blocking: a dry-run metadata reindex (`"dry_run": true`; it only reads, so its job never refuses a `DELETE` — but its scan holds the collection lock, which a `DELETE` waits for and answers the lock-timeout `503` if the scan outlasts `INGEST_LOCK_TIMEOUT_S`), a `QUEUED` import or migration, a `PENDING` base ingest (the collection lock already covers it), export jobs, sync jobs and legacy delete jobs (`NEVER_BLOCKING_JOB_KINDS`). A job kind in neither list blocks while it is not terminal (logged at ERROR), so a future kind refuses the `DELETE` rather than lose its collection.
- **Config-only collections are guarded too**: `DELETE` of a collection that is registered in the config but has no meta row yet (its first ingest has not written one) removed the config entry without taking the collection lock or checking jobs, so a running first ingest then re-created the table and meta row. It now takes the lock (when a search store exists), reads the meta row again under it and applies the same job check first: it can answer the lock-timeout or job-in-progress `503` `store_busy` where it always answered `200`. When a first ingest wrote the meta row while the `DELETE` waited for the lock, the collection is now dropped like any other (table and meta row) where only its config entry was removed; when another namespace's meta row now hides the name, it answers `404`. It also ends the collection's `FAILED` and `PENDING` base ingest jobs `CANCELLED` (as the drop of a collection with a table does, see the failed-ingest retry entry below), so a maintenance retry of a failed first ingest no longer creates the deleted collection.
- **Reworded `detail`**: the refusal's `detail` no longer says "ingest": `job <id> is in progress; retry after it completes` when the job belongs to the caller's namespace (was `"ingest job <id> is in progress; …"`), else `a job is in progress on this collection; retry after it completes` (was `"an ingest job is in progress on this collection; …"`). `code` `store_busy` and `Retry-After: 30` are unchanged. The server's WARNING log line now names the job's kind (e.g. `ReindexJob`).
- **Reindex jobs name their collection**: a reindex job's `collection` was always `""`; it is now the reindexed collection's name, in `GET /jobs`, `GET /jobs/{id}`, the `202` body of `POST /collections/{name}/reindex`, and the CLI's `jobs list` `COLLECTION` column. A reindex job saved by an older server keeps `""` and never blocks `DELETE` — nor can it be active any more: one still `PENDING` is failed at startup (next bullet), and one `RUNNING`/`CANCELLING` was already rewritten `FAILED` `"process_restart"`.
- **A reindex job `PENDING` at startup is failed.** Only `POST /collections/{name}/reindex` starts a reindex job's task, and a shutdown cancels that task while it loads its embedding model, leaving the job `PENDING` with no task to run it. Loading the job store now marks it `FAILED` with `error` `never started; the server restarted before it ran` (`NOT_STARTED_BEFORE_RESTART_DETAIL`, as for an ingest job), where it stayed `PENDING` for good — and so would have blocked `DELETE` of its collection, and kept `POST /collections/{name}/reindex`, a `PATCH /collections/{name}` embedding-model change and a rewrite migration answering `409`. Nothing ran, so this does not suppress the startup sync; a reindex is never retried.
- **Job routes racing a `DELETE`**: `POST /collections/{name}/reindex`, `POST /collections/{name}/reindex-metadata` and `POST /graph/{collection}/rebuild-communities` read the collection's meta row, created their job, then recorded its id on the meta row — so a request that read the row just before a `DELETE` dropped the collection created a job `DELETE` never saw and re-inserted the dropped collection's meta row (a reindex's task also re-created its table). They now create the job, and record its id on the meta row, under the collection lock, from the meta row re-read under it (`create_collection_job`, `archon_search/server/_collection_job.py`): such a request answers `404` (same body as for an unknown collection), and a `DELETE` that takes the lock afterwards sees the job and refuses with `503`. Waiting for that lock can time out: they answer `503` `{"detail": "reindex in progress; retry after Retry-After seconds", "code": "store_busy"} (reworded since — see the 2026-10-22 entry above)` with `Retry-After: 30` (the body `POST /ingest` answers), creating no job. Their `409` duplicate-job check still answers at once when the collection's meta pointer names an active job of the route's kind — it runs on the meta row read before the lock, so a duplicate never waits for a lock another write holds (a metadata reindex holds it for its whole run) — and runs again on the row re-read under the lock: of two concurrent submissions for the same collection, the second now answers `409` where both created a job — except two dry-run metadata reindexes: a dry-run records no meta pointer, so the second waits for the collection lock, which the first holds for its whole scan (`SearchStore.reindex_metadata`), and answers `202` once it is free, or `503` if that wait times out. A dry-run is refused like any duplicate, with an instant `409`, while a non-dry-run metadata reindex is active. Only a request that has to wait for the lock can time out with that `503`: one with no active job of its kind recorded on the collection while another write holds the lock — e.g. a reindex while a metadata reindex runs, or a dry-run metadata reindex while another dry-run runs. `POST /collections/{name}/reindex` now checks readiness first: while the embedder cache, pipeline or search store is not initialised it answers `503` `{"detail": "service not ready"}` even for an unknown collection (was `404`) or while a reindex is in progress (was `409`), and without a search store a configured collection gets that `503` where the request failed with a `500`. `POST /collections/{name}/reindex-metadata` and `POST /graph/{collection}/rebuild-communities` likewise answer `503` `{"detail": "service not ready"}`, creating no job, when the server has no search store — after their checks that need none (`404` for a name absent from the config; the `422` namespace and graph checks) — where the request failed with a plain-text `500` `Internal Server Error`.

**Migration:** treat every `503` with `code == "store_busy"` from `DELETE /collections/{name}` as "retry later", whatever its `detail`, and honour `Retry-After`; stop matching the word "ingest" in it. A script that deletes a collection right after starting a reindex, import, migration, metadata reindex (not a `dry_run` one) or community rebuild must now wait for that job to reach a terminal status (`GET /jobs/{id}`), or cancel it first (`DELETE /jobs/{id}`; a cancelled job blocks until it settles). Do not cancel a metadata-reindex or community-rebuild job left `PENDING` by an older server: no task runs it, so it does not block `DELETE`, but a cancel moves it to `CANCELLING`, which does — until the next restart completes the cancel as `CANCELLED` (before the 2026-10-22 cancelled-before-start entry above, `FAILED` `"process_restart"`; tech-debt CON-11 in `Documentation/Architecture/530_technical_debt_refactoring_roadmap.md`). Treat a `503` `store_busy` from the reindex, reindex-metadata and rebuild-communities routes the same way (no job was created; retry after `Retry-After`); a client that fires the same one of these requests twice concurrently must expect one `202` and one `409` — except two dry-run metadata reindexes, which both answer `202` (the second once the first's scan has released the collection lock) unless the second's wait times out with `503` `store_busy`. A `503` `"service not ready"` from `POST /collections/{name}/reindex` no longer implies that the collection exists: retry it once the server is ready, then handle a `404`; the same `503` from reindex-metadata or rebuild-communities is retryable too (no job was created). A reindex left `PENDING` by a server restart is `FAILED` `"never started; the server restarted before it ran"` after the restart and no longer blocks anything: re-run `POST /collections/{name}/reindex` to apply it.

**Announced in**: this release.

---

### [next release] — maintenance failed-ingest retries now run; which `FAILED` ingest jobs are retried changed; an ingest job left `PENDING` by a restart is failed (2026-10-21)

**Surface**: ingest jobs `MaintenanceLoop` re-enqueues (`[maintenance].failed_ingest_retry`, `source: "maintenance"` in `GET /jobs`) — their `status` / `error` / `retry_count`, and the chunks they write; which `FAILED` ingest jobs a maintenance pass retries or expires; `DELETE /collections/{name}`'s effect on the collection's ingest jobs; the `status` / `error` of an ingest job found `PENDING` when the server starts; the job store file (`archon-search-jobs.json`) on a downgrade.

**Behaviour-only change — no schema field was added, removed or retyped.** A path ingest's row in the job store file gains one key, `ingest_options`, and a job `DELETE /jobs/{id}` cancelled gains `cancel_requested`; `GET /jobs` serves neither.

**What changed:**

- **Retry jobs run.** A maintenance pass re-enqueued each eligible `FAILED` ingest job as a new `PENDING` job, but nothing ran it: it stayed `PENDING` (a cancel left it `CANCELLING` until a restart rewrote it `FAILED` `"process_restart"`), and the file was never re-ingested. The pass now starts each retry job through the same ingest task as `POST /ingest` (`make_retry_dispatcher`, `archon_search/server/routes_jobs.py`), so it goes `PENDING` → `RUNNING` → `DONE` / `FAILED` / `CANCELLED` like any ingest job, re-ingests the file, and a `FAILED` retry is itself retried on a later pass while the per-file attempt and age limits allow. Its `retry_count` in `GET /jobs` is the attempt it is (`1`, `2`, …), where it stayed `0`. Like `POST /ingest`, a retry takes the collection's ingest lock before it starts; unlike it, the retry waits for a busy collection without a time limit, so contention never fails it or uses up an attempt, and a server shutdown while it waits leaves it `PENDING` (the next start marks it `FAILED` `never started; the server restarted before it ran`, and it is retried as the next attempt). A retry job whose task cannot be started is marked `FAILED` with `error` `maintenance retry could not be started; see the server log for details` (`RETRY_DISPATCH_FAILED_DETAIL`, `archon_search/jobs/maintenance_loop.py`; best-effort; when that write fails too, the collection's `last_error` in `GET /status` shows the same text), the cause logged.
- **A retry re-ingests with the original request's options — and only a job that has them is retried.** `POST /ingest` now stores the request of a path ingest on the job (`ingest_options`: its `path` as submitted, `X-Ingested-By` value, `chunk_ttl_seconds` and `chunk_scopes`), and a retry re-applies them: retried chunks keep their scopes (an unscoped chunk matches every `scope_filter`), TTL and `ingested_by`, and a retry that finds no file reports the path as the caller submitted it. A `FAILED` ingest job without stored options — every one an older server saved, so its original request is unknown — is never retried: the next pass moves it to `FAILED_EXPIRED` (WARNING log line naming the job), as a retry with the request defaults would drop its scopes. Inline-`documents` ingests (no `source_path`) are never retried, as before.
- **An ingest that was running when the server died is never retried.** A `FAILED` `"process_restart"` ingest job — `RUNNING` or `CANCELLING` when the previous process died, the crash marker that suppresses the startup sync on every boot until a clean `POST /sync` — was retried like any `FAILED` ingest, re-entering the workload that may have killed the process. The next pass now moves it to `FAILED_EXPIRED`.
- **Superseded jobs are not retried.** A `FAILED` ingest job is retried only when it is the newest job for its `{namespace}/{collection}/{source_path}`. An older one — whose path has a newer `PENDING` / `RUNNING` (outstanding), `DONE` or `FAILED` job, or a newer job a client cancelled with `DELETE /jobs/{id}` — stays `FAILED` until the job store evicts it (7 days after its last update) or the path's retries end; a newer `FAILED_EXPIRED` job, or one `CANCELLED` by a server shutdown, does not supersede it.
- **Cancelling a retry ends the path's retries.** `DELETE /jobs/{id}` on an active (`PENDING` / `RUNNING`) ingest job of a path — a retry, or a newer submission of the path — stops the maintenance loop from starting another retry of that path — while the cancel settles (`CANCELLING`) and after (`CANCELLED`); a job that ends `FAILED` after its cancel was requested is expired, not retried. Only an active job can be cancelled: `DELETE /jobs/{id}` on a `FAILED` job changes nothing (it answers with the job as it is), so the path's retries go on. Before, the cancelled retry superseded nothing, so the next pass re-enqueued the path again. A server shutdown is no client's cancel: a retry it interrupts while `RUNNING` ends `CANCELLED` as before, and the path is retried again on a later pass (the interrupted retry still uses its attempt). A client re-submitting the path (`POST /ingest`) starts over. Before, such a job was re-enqueued on each pass until the path's attempts reached `retry_max_attempts`, then expired; now that retries run, without this rule the file would be re-ingested on every pass — and expiring the original after a successful retry would raise `failed_expired_ingest_count` for a file that is ingested.
- **Attempts are counted per submission.** Every retry the maintenance loop creates for a submission uses one attempt however it ended — `FAILED`, `CANCELLED` by a server shutdown, or never started before a restart: the next retry's `retry_count` is the highest `retry_count` among the submission's retries plus one, and none starts once that reaches `retry_max_attempts`, a hard bound per submission. A client re-submitting a path whose retries were used up gets the full number again — before, a per-path count in `.maintenance-state.json` (`retry_counts`, now gone from that file) reset only when an ingest of the path succeeded, so the re-submission was expired with no retry. A re-enqueue that cannot be created (job store write failure) no longer uses up an attempt.
- **Ending a path's retries expires all its `FAILED` jobs at once.** When the newest `FAILED` job of a path ages out, reaches `retry_max_attempts`, or is one of the never-retried jobs above, every `FAILED` ingest job of that path moves to `FAILED_EXPIRED` in the same pass, where one job expired per pass.
- **`retry_max_age_hours` bounds the whole retry chain.** The age is measured from the request the retries descend from — the path's newest job not created by maintenance, among its `PENDING` / `RUNNING` / `DONE` / `FAILED` jobs and those a client cancelled with `DELETE /jobs/{id}` (a request `CANCELLED` by a server shutdown does not restart the window; a client-cancelled one does, but it also supersedes the path's older failures, so no retry follows it) — not from the newest failed retry, so the window no longer restarts with each retry.
- **`[maintenance].exclude` applies to retries.** A `FAILED` ingest job on an excluded collection is no longer retried (nor expired); it stays `FAILED`.
- **`DELETE /collections/{name}` ends the collection's retries.** Once the table is dropped (or, since the `DELETE /collections/{name}` "any job may still write the collection" entry above, once a config-only collection's config entry is removed), the collection's `FAILED` and `PENDING` base ingest jobs (a `PENDING` one is a retry waiting for the collection lock) end `CANCELLED` — in every namespace, since the dropped table is shared by name — so no retry re-creates the deleted collection, and none counts toward `failed_expired_ingest_count`. Best-effort: a failed write is logged at WARNING and the `DELETE` still succeeds.
- **An ingest job `PENDING` at startup is failed.** Every ingest job's task is started when the job is created, so one still `PENDING` when the server loads its job store lost that task with the previous process. Loading now marks it `FAILED` with `error` `never started; the server restarted before it ran` (`NOT_STARTED_BEFORE_RESTART_DETAIL`, `archon_search/jobs/store.py`), where it stayed `PENDING` for good; nothing ran, so unlike `"process_restart"` this does not suppress the startup sync. A path ingest failed this way is retried by the next maintenance pass when it has stored options (expired otherwise, as above). Other job kinds keep a saved `PENDING` status as before — except a reindex job, failed the same way since the `DELETE /collections/{name}` "any job may still write the collection" entry above.

**Migration:** expect `source: "maintenance"` ingest jobs to reach a terminal status, to write chunks and to report their attempt in `retry_count`; a client that waits on one, or cancels one, now sees it settle, and cancelling one stops that path's retries (re-submit the path to try again). After the upgrade, every `FAILED` ingest saved by the older server moves to `FAILED_EXPIRED` on the first maintenance pass (raising `failed_expired_ingest_count`): re-submit the ingests you still need. Expect `CANCELLED` for the failed and pending ingests of a collection you delete, and `FAILED` `never started; the server restarted before it ran` instead of a lasting `PENDING` after a restart. **Downgrade:** an older server cannot read the `ingest_options` or `cancel_requested` key, treats the job store file as corrupt and starts with an empty job list (`JobStore: corrupt jobs file … — resetting`, ERROR) — all job history, including `FAILED` jobs and the crash marker the startup-sync guard reads, is lost; back up `archon-search-jobs.json` before downgrading if you need it.

**Announced in**: this release.

---

### [next release] — an ingest or reindex job cancelled before it starts ends `CANCELLED` instead of running (2026-10-21)

**Surface**: `GET /jobs/{id}` `status` / `error` of an ingest job (`POST /ingest`, `POST /collections/`) or reindex job (`POST /collections/{name}/reindex`) after `DELETE /jobs/{id}`; the collection's embedding model after such a reindex.

**Behaviour-only change — no schema field was added, removed or retyped.**

**What changed** (the change marked *On a failed write* happens only when the job store cannot write its file — disk full, read-only data dir):

- **Cancelled while `PENDING`**: `DELETE /jobs/{id}` answered `202` `CANCELLING`, but the job's task then overwrote `CANCELLING` with `RUNNING` and ran the work to `DONE` — an ingest wrote its chunks, and a reindex cancelled while its embedding model loaded re-embedded the collection and promoted its target model. The task now claims `RUNNING` only from `PENDING`, so such a job ends `CANCELLED` with nothing written; a reindex leaves the collection's embedding model unchanged (`pending_embedding_model` and `needs_reindex` kept) — also when the embedding-model load the cancel landed during then fails (`CANCELLED`, not `FAILED`). Every reindex end clears `reindex_job_id` (while it still names this job) before it writes `CANCELLED` or `FAILED`, so a client that sees `CANCELLED` can start a new reindex. Unchanged: a `PENDING` job that no task runs — a job other than an ingest or a reindex (a reindex since the `DELETE /collections/{name}` "any job may still write the collection" entry) left `PENDING` across a restart — stays `CANCELLING` after a cancel until the next restart completes the cancel as `CANCELLED` (before the 2026-10-22 cancelled-before-start entry above, `FAILED` `"process_restart"`). An ingest `MaintenanceLoop` re-enqueued after a failure (`source: "maintenance"`) now has a task too, so it ends `CANCELLED` like any other, and an ingest left `PENDING` by a restart is marked `FAILED` when the server starts (see the failed-ingest retry entry above).
- **Reindex cancelled while its target model is promoted**: a `DELETE /jobs/{id}` that landed after a `RUNNING` reindex's ingest finished, while the reindex promoted its target model, was overwritten with `DONE`; the job now ends `CANCELLED`, with the model already promoted (the vectors were re-embedded with it). The rest of a `RUNNING` cancel is unchanged: the job is not interrupted and ends `CANCELLED` (or `FAILED`) once its work finishes, and a reindex cancelled during its ingest ends `CANCELLED` without promoting its target model (`FAILED` if the ingest fails).
- **Reindex already `CANCELLING` when its task starts**: the job stayed `CANCELLING` — never evicted — until a restart rewrote it `FAILED` `"process_restart"`; it now ends `CANCELLED`.
- **Reindex claim**: *On a failed write*: a failed write of the reindex job's `RUNNING` status was logged and the reindex ran anyway; now nothing runs: `reindex_job_id` is cleared while it still names this job, then the job is marked `FAILED` with `error` `"reindex failed; see the server log for details"` — or `CANCELLED` when a `DELETE /jobs/{id}` landed meanwhile.

**Migration:** clients that cancel a job they just submitted must expect `CANCELLED` (the CLI's `--wait` exits `1`) where they used to see `DONE`, and resubmit to get the work done. After a reindex cancelled this way, wait until `GET /jobs/{id}` reports `CANCELLED`, then re-run `POST /collections/{name}/reindex` (`archon-search collection reindex`) to apply a pending embedding-model change. The reindex `409` guard already accepts a new reindex while the cancelled one is `CANCELLING`, but a reindex cancelled while `RUNNING` keeps ingesting until its work finishes, so the two would run side by side. Clients that cancel a `RUNNING` reindex must not read `CANCELLED` as "model unchanged": read `active_embedding_model` from `GET /collections/{name}` to see whether the target model was promoted.

**Announced in**: this release.

---

### [next release] — `DELETE /collections/{name}` also returns `503 store_busy` while another namespace's ingest job writes to the collection; the ingest check runs after the lock wait (2026-10-21)

**Surface**: `DELETE /collections/{name}` status, body and timing.

**Behaviour-only change — no schema field was added, removed or retyped.** OpenAPI now describes the `503`.

**Since amended** by the `DELETE /collections/{name}` "any job may still write the collection" entry above: the refusal now covers reindex, import, migration, metadata-reindex and community-rebuild jobs too, and both `detail` texts quoted below were reworded.

**What changed:**

- **Any namespace**: `DELETE /collections/{name}` returned `503` `store_busy` only while a base ingest job of the caller's own namespace was `RUNNING`/`CANCELLING` on the collection. It now also returns it while such a job from **another** namespace is — the store keeps one table per collection name, so that ingest writes into the very table `DELETE` drops. The body is `{"detail": "an ingest job is in progress on this collection; retry after it completes", "code": "store_busy"}` (no job id); a job of the caller's own namespace still yields `"ingest job <id> is in progress; retry after it completes"`, and is preferred when both exist. `Retry-After: 30` as before.
- **Check after the lock wait**: the active-ingest check now runs after the per-collection lock is acquired, not before the wait. A `DELETE` that waits longer than `INGEST_LOCK_TIMEOUT_S` (30 s) for the lock now gets the lock-timeout body `{"detail": "reindex in progress; retry after Retry-After seconds", "code": "store_busy"} (reworded since — see the 2026-10-22 entry above)` instead of the ingest-in-progress one; a `DELETE` that gets the lock now also catches an ingest that turned `RUNNING` while it waited.

**Migration:** treat every `503` with `code == "store_busy"` from `DELETE /collections/{name}` as "retry later", whatever its `detail`, and honour `Retry-After`. Clients that read the job id out of the `detail` must handle the id-less detail.

**Announced in**: this release.

---

### [next release] — `install` / `wizard` on Linux and macOS refuse service paths the systemd unit or launchd plist cannot carry: outer whitespace, an undetermined interpreter, unrepresentable characters (2026-10-20)

**Surface**: CLI `archon-search install` and `archon-search wizard` (`--dry-run` included) exit code and stderr on Linux and macOS (and, for the early refusal, Windows); the systemd user unit (`~/.config/systemd/user/archon-search.service`) and the launchd plist / `<data-dir>/run-server.sh` wrapper they write.

**Behaviour-only change — no CLI flag, REST or MCP field was added, removed or retyped.**

**What changed:** The interpreter, data-dir, config and secrets-file paths were formatted into the unit, plist and wrapper unescaped and unchecked, so some values produced a service that could not start (`ExecStart="" -m archon_search.server` for an empty `sys.executable`; an unparseable plist for a path containing `&` or `<`) or that ran on a different path than the one installed (the server strips `ARCHON_SEARCH_DATA_DIR` / `ARCHON_SEARCH_CONFIG`). Every value is now escaped for its directive, and `validate_registration()` (`archon_search/platform/linux.py`, `archon_search/platform/macos.py`, shared checks in `archon_search/platform/service.py`) refuses the values that have no correct encoding:

- **Both platforms**: an empty or missing interpreter path (Python could not determine it), and a data-dir or config path that still has leading or trailing whitespace once resolved — the env vars are already stripped, so this is e.g. `ARCHON_SEARCH_DATA_DIR='/srv/data /'` (the trailing `/` is dropped, leaving `/srv/data `) or a `--config` value with outer whitespace.
- **Linux**: an interpreter path containing `"`, `'`, `\`, `$`, `*`, `?` or `[`; any interpreter, data-dir, config or secrets-file path containing a control character or bytes that are not valid UTF-8; a `WorkingDirectory=` or `EnvironmentFile=` path ending in an odd number of `\`, starting or ending in whitespace, or still containing `..` after resolution.
- **macOS**: a data-dir or config path that does not read back unchanged from the plist (a C0 control character other than tab and newline, `\r` included; U+FFFE or U+FFFF; bytes that are not valid UTF-8), and an interpreter or secrets-file path containing NUL or bytes that are not valid UTF-8.
- **Windows**: service management is still unsupported, but `wizard` now refuses it up front (`Windows service management not yet supported — run archon-search start manually`) and exits `1` before any download or config write, instead of failing only when it registers the service.

On a refused value, `wizard` (before any download or config write, `--dry-run` too) and `install` (before stopping the running service) write nothing and exit `1` with one stderr line: `Error during install:`, the reason, then the offending value (as a quoted Python repr). Before, both went on to write a unit or plist the service manager could not run correctly (a `None` interpreter on Linux crashed with a `TypeError` traceback instead). Paths free of these characters are unaffected; in the unit, values are now double-quoted (`ExecStart=`, `Environment=`) with `%` doubled and `\` / `"` escaped, so spaces and `%` no longer break it; the plist XML-escapes `&`, `<` and `>`, and the wrapper `shlex.quote`s its paths, so quotes, `$` and backticks stay literal. The full refused-value lists live in `Documentation/OperatorGuide/10_deployment_topologies.md`.

**Migration:** if `install` or `wizard` now exits `1` with `Error during install:`, fix the value the line names — run the CLI from an interpreter whose `sys.executable` resolves, remove whitespace before a trailing `/` in `ARCHON_SEARCH_DATA_DIR` / `ARCHON_SEARCH_CONFIG` and outer whitespace from `--config`, or move the data dir, config file or interpreter to a path without the refused characters — then re-run it. An existing unit or plist is left as it is until the service is registered again.

**Announced in**: this release.

---

### [next release] — export/import: imported chunks carry the metadata marker `_imported`, and maintenance orphan cleanup no longer deletes them (2026-10-20)

**Surface**: the `metadata` of every chunk an import writes (`POST /collections/{name}/import`, `archon-search import`, MCP `import_collection`) — returned by `POST /explain` always, by `POST /search` and the MCP `search` / `search_with_context` tools when `include_metadata` is set, and written into later export archives; `MaintenanceLoop` orphan cleanup (`[maintenance].orphan_cleanup`) and its `orphans_removed_last_run`; the per-document refusals of an import job (the 50-field metadata limit).

**No schema field was added, removed or retyped (`metadata` stays `dict[str, str]`), so `GET /openapi.json` needs no regeneration.**

**What changed:**

- **Every imported chunk is marked.** `_decode_chunk` (`archon_search/server/routes_export.py`) adds `"_imported": "true"` (`IMPORTED_CHUNK_METADATA_KEY`, `archon_search/constants.py`) to the archived metadata of each chunk, overwriting an archived `_imported` of any other value. A client reading `metadata` sees the extra key on imported chunks; an export of an imported collection carries it, so importing that archive keeps it.
- **Orphan cleanup never deletes imported chunks.** The archive keeps the exporting host's `source_path`, so on any other host the sweep read every file-backed imported chunk as a deleted file and removed it — with `orphan_cleanup` on by default, the first maintenance pass (scheduled when `[maintenance].interval_hours` > 0, or triggered by `POST /maintenance/trigger` / `archon-search maintenance run`) after importing another machine's archive deleted nearly the whole collection. The sweep now never deletes a chunk whose metadata holds `_imported` = `"true"` exactly, as for `_inline` = `"true"` (S293) — the markers of chunks not ingested from a file on this host (`NOT_DISK_INGESTED_CHUNK_MARKERS`, `archon_search/constants.py`). A `source_path` with no marked chunk is swept as before; at a missing path with a marked chunk, at most the unmarked rows under the `doc_id` derived from the path as resolved here are deleted — full rules in [Orphan cleanup rules](Documentation/OperatorGuide/50_maintenance_and_jobs.md#orphan-cleanup-rules). Consequence on the exporting host itself: the sweep keeps an imported document after its source file is deleted (a collection sync that tracked the file still deletes it).
- **Re-ingesting clears the marker only in one case.** Ingesting a path from disk replaces its imported rows with unmarked ones only when the path resolves to the archived `doc_id` (typically a same-host restore) and that ingest writes chunks: one that yields no chunks, or stops before its write (for example a fatal graph-extraction error), leaves the imported rows (`archon_search/pipeline.py`, `_ingest_text`). Collection sync and the watcher re-ingest only files that are new or changed since their recorded sync while their recorded sync state survives and the collection's embedding model and chunk size are unchanged (otherwise sync re-ingests every file), so after a same-host restore that kept that state an unchanged file keeps its imported rows until you ingest it explicitly: `POST /ingest` with its `path` (or the MCP `ingest_file` / `ingest_directory` tools), or `POST /collections/{name}/reindex` for a collection with a configured source directory — these ingest every file regardless of mtime. Re-ingesting under other paths leaves the imported rows beside the new ones, still marked: drop the imported collection (`DELETE /collections/{name}` removes the whole collection, re-ingested documents included) before re-ingesting into a fresh one, or delete each imported document by its `doc_id` with the MCP `delete_document` tool.
- **The marker needs room among the 50 metadata fields.** An archived document whose `metadata` holds 50 fields other than `_imported` is now refused as `` malformed doc at line N: metadata has no room for the `_imported` marker (at most 50 fields) `` (the job fails, or skips it under `on_error="skip"`); before, it imported. One holding 50 fields including `_imported` still imports: the marker overwrites it and adds no key; one holding more than 50 is refused as before, with the generic `` malformed doc at line N: a required field is missing or has the wrong type ``. The cap is `META_MAX_FIELDS` (`archon_search/store.py`). No ingest path stores caller-supplied metadata, so only a hand-built archive reaches the limit.
- **Imports resumed across the upgrade.** An import job that failed before this release and is resumed after it keeps the rows it wrote before the upgrade unmarked, so the sweep still deletes them when their paths are missing here, and the resume itself can be refused or restart from scratch when the archive's first document hits the field limit above. Re-import such a collection with `force_overwrite=true` instead of resuming it.

**Migration**: clients that compare an imported chunk's `metadata` exactly or count its keys must allow `_imported`. Collections imported before this release carry no marker and are still deleted by orphan cleanup when their paths are missing here, and the server cannot mark them itself (nothing but the marker records that a collection was imported; a finished import job leaves the jobs file after 7 days): import them again with `force_overwrite=true` to mark them — if the original archive is gone, export the collection on this host and re-import that export with `force_overwrite=true`, which works only while the sweep has not yet deleted the rows — or list them in `[maintenance].exclude`, which skips every per-collection maintenance policy for them (FTS optimize, orphan cleanup, expired-chunk pruning, graph GC), not just orphan cleanup. No schema migration is needed (`STORE_SCHEMA_VERSION` is unchanged).

**Announced in**: this release.

---

### [next release] — a job whose status write fails keeps its old status; `POST /jobs/{id}/resume` returns a JSON `500`; route-run jobs are created `RUNNING` (2026-10-20)

**Surface**: `POST /jobs/{job_id}/resume` status and body; `POST /collections/{name}/migrate` (rewrite), `POST /collections/{name}/reindex-metadata`, `POST /graph/{collection}/rebuild-communities` status and body, and the created job's persisted `status`; `DELETE /jobs/{job_id}` status and body (on a sync job too), and the job status after a `500`; the bulk-job scheduler, and the `error` of a job it fails to dispatch; `GET /jobs/{id}` `status` / `error` of a community rebuild that fails unexpectedly; the startup sync job; `POST /sync` status and body, the created job's persisted `status`, the sync lock after a `500`, its `409` while the startup sync waits for the lock, and legacy `QUEUED`/`PENDING` sync job rows; the `status` / `error` of a community-rebuild, metadata-reindex or sync job found `QUEUED` when the server starts; the `MaintenanceLoop` failed-ingest expiry.

**Behaviour-only change — no schema field was added, removed or retyped.** OpenAPI now declares the `500` (`ErrorDetail`) of resume, reindex-metadata, rebuild-communities, `POST /sync` and `DELETE /jobs/{job_id}`.

**What changed** (a change marked *On a failed write* happens only when the job store cannot write its file — disk full, read-only data dir — and one marked *On a failed write or task start* also when the sync task cannot be started; every unmarked change always applies):

- **`POST /jobs/{id}/resume`**: *On a failed write*: a failed `FAILED → QUEUED` write returned a plain-text `500 Internal Server Error` and left the job `QUEUED` in memory, so the scheduler could run it. It now returns `500` `{"detail": "internal error"}` and the job stays `FAILED` (unless its `updated_at` is more than 7 days old: the store's corrective rewrite of its file then evicts it, as any job-store write evicts terminal jobs of that age).
- **Migrate (rewrite), reindex-metadata, rebuild-communities**: the job was created `QUEUED` and then claimed `QUEUED → RUNNING`; it is now created `RUNNING` in one write — the file never holds it `QUEUED`. The `202` body is unchanged (`RUNNING`). *On a failed write*: a failed claim returned a plain-text `500` and left the job `RUNNING` in memory with no task behind it (and a migration `QUEUED` on disk, for the scheduler to run after a restart); now a failed write returns `500` `{"detail": "internal error"}` (for any failure, not only an `OSError`), leaves no job (unless the store's best-effort corrective rewrite of its file fails too, or a crash right after it leaves the earlier file version: the row then stays on disk and reloads after a restart as `FAILED` `process_restart`), and starts nothing.
- **Reindex-metadata and rebuild-communities `409`**: a collection whose `metadata_reindex_job_id` / `community_rebuild_job_id` points at a `QUEUED` or `PENDING` job (only an older server wrote those, and nothing ever runs them) is no longer "in progress": the id is cleared, the old job is marked `FAILED` (best-effort) with `error` `"never started; superseded by a newer request"` — so it becomes terminal: evicted after 7 days like any terminal job, and `DELETE /jobs/{id}` answers `200` for it (a `QUEUED` one answered `500`) — and the request proceeds (`202`). A `CANCELLING` job now counts as in progress (`409`) — `DELETE /jobs/{id}` does not stop the running task.
- **`DELETE /jobs/{id}`**: any non-terminal `SyncJob` — the startup sync's or a manual `POST /sync` one, a legacy `PENDING` row included — now answers `409` `{"detail": "a sync cannot be cancelled"}`. Previously only the startup sync's job answered `409`, with `{"detail": "the startup sync cannot be cancelled"}`; a manual sync job answered `202` `CANCELLING` although nothing interrupted the sync, whose `DONE` then overwrote `CANCELLING`; a legacy `QUEUED` one answered `500` and a legacy `PENDING` one `202` `CANCELLING`. A terminal `SyncJob` still answers the idempotent `200`. The `500` for a job in a status DELETE does not handle (e.g. a `QUEUED` export) now names the bare status — `{"detail": "Unknown job status: QUEUED"}` instead of `"Unknown job status: JobStatus.QUEUED"`. *On a failed write*: the `500` on a failed cancel no longer leaves the job `CANCELLING` in memory; it keeps its old status. Any failure to save the cancel (not only an `OSError`) now returns `500` `{"detail": "internal error"}` instead of a plain-text `500`.
- **Legacy `QUEUED` rows are failed at startup**: an older server created a community-rebuild, metadata-reindex or sync job `QUEUED` and its route claimed it `RUNNING` itself; the scheduler runs export, import and migration jobs only. A server that died between the create and the claim left a `QUEUED` row that nothing runs, that `DELETE /jobs/{id}` answered with `500` `Unknown job status: QUEUED` (`409` for a sync), and that was never evicted (eviction takes terminal jobs only). Loading the job store now rewrites such a row `FAILED` with `error` `"never started; the server restarted before it ran"` (`NOT_STARTED_BEFORE_RESTART_DETAIL`, `archon_search/jobs/store.py`); `DELETE /jobs/{id}` then answers the idempotent `200`, and the row is evicted 7 days after the start. Nothing ran, so unlike `"process_restart"` this does not suppress the startup sync, even for a sync row. A `QUEUED` export, import or migration job, which the scheduler runs, is left as it was.
- **Scheduler**: *On a failed write*: a failed `QUEUED → RUNNING` write escaped `JobScheduler.run()`, ending the scheduler loop (no queued export/import/migration job ran until a restart) with the job `RUNNING` in memory. It is now logged, the job stays `QUEUED`, and the scheduler keeps ticking.
- **`POST /sync`**: the job is created `RUNNING` in one write instead of `QUEUED` then claimed (the `202` body is unchanged); it answers `409` instead of waiting when the startup sync is already queued for the lock; and it marks every legacy `QUEUED`/`PENDING` `SyncJob` (nothing runs them) `FAILED` with `error` `"never started; superseded by a newer request"` (best-effort), so `DELETE /jobs/{id}` then answers `200` for it. A manual sync now ends `DONE` or `FAILED` (`CANCELLED` only on server shutdown), since `DELETE` no longer cancels it. *On a failed write or task start*: a plain-text `500` that could leave the sync lock held (every later `POST /sync` answered `409` until a restart), or a `500` that left the job `RUNNING`, is now `500` `{"detail": "internal error"}` with the lock released; a job whose task could not start is marked `FAILED` `"sync failed"` (best-effort); and a failed terminal status write no longer turns a successful sync `FAILED`. Details: [140 § JobStore persist failures and `POST /sync`](Documentation/Architecture/140_error_handling_strategy.md#jobstore-persist-failures-and-post-sync).
- **Failed-ingest expiry (`MaintenanceLoop`)**: *On a failed write*: a failed `FAILED → FAILED_EXPIRED` write now leaves the job `FAILED` in memory (previously `FAILED_EXPIRED` in memory, `FAILED` on disk); the next maintenance pass retries the expiry.
- **Startup sync job**: the lifespan's startup sync job is now created `RUNNING` in one write instead of `QUEUED` then claimed, so the `FAILED` job with `error` `"startup sync job could not be marked running"` (written when that claim was rejected) no longer appears.
- **Community rebuild, unexpected failure**: an exception from the rebuild other than `ValueError` / `ImportError` / `RuntimeError` left the job `RUNNING` and the collection's `community_rebuild_job_id` set, so every later `POST /graph/{collection}/rebuild-communities` answered `409` until a restart. The job is now `FAILED` with the fixed `error` `"community rebuild failed; see the server log for details"` (the exception is logged server-side) and the id is cleared.
- **Scheduler dispatch failure**: a job the scheduler fails to start reports the fixed `error` `"dispatch_failed; see the server log for details"` (`DISPATCH_FAILED_DETAIL`) instead of `dispatch_failed: <exception text>`, which could embed server paths and library internals. The exception is logged server-side with its traceback.

**Migration:** treat any `500` from these routes as "not done" and retry once the data dir is writable. Clients matching `dispatch_failed:` in a job's `error` must match the new fixed text; the cause is in the server log. Clients matching the startup sync's `"startup sync job could not be marked running"` error can drop that match. Clients matching `JobStatus.` in the `detail` of a `DELETE /jobs/{id}` `500` must match the bare status. Clients that cancel sync jobs must treat a `409` from `DELETE /jobs/{id}` as "not cancellable" (match `"a sync cannot be cancelled"`, no longer `"the startup sync cannot be cancelled"`) and wait for a terminal status (`DONE`, `FAILED`, or `CANCELLED` when server shutdown stops the sync; a legacy `PENDING` sync row ends only when the next `POST /sync` marks it `FAILED`; a `QUEUED` community-rebuild, metadata-reindex or sync row an older server left is already `FAILED` after the first start of this release: `DELETE /jobs/{id}` answers `200` for it, not `500` or `409`); treat a `POST /sync` `409` as "retry later".

**Announced in**: this release.

---

### [next release] — collection-sync errors, ingest parse errors, model-validation `provider_warnings` and def/ref ingest warnings report fixed text, not exception text (2026-10-20)

**Surface**: `GET /jobs/{id}` → `result["errors"]` of a `POST /sync` job; `GET /status` → `collections[].error` and `GET /indexing-state` → `collections.<name>.error`; MCP `ingest_file` / `ingest_directory` → `error` of a result with `code` `parse_error`, and of a file whose size could not be read; `GET /status` → `model_validation.provider_warnings` and `GET /ready` → `checks.models`; MCP `ingest_file` / `ingest_directory` → `warnings` and the ingest job's `result["warnings"]` (`GET /jobs/{id}`). CLI: `archon-search jobs show` (the job's `result`: a `POST /sync` job's `errors`, an ingest job's `warnings`) and `archon-search maintenance status` (`provider_warnings`) print these fields.

**Schema changes in `GET /openapi.json`: `POST /explain` now declares a `500` response with the `ErrorDetail` body (`{"detail": str, "code": str | null}`; this route never sets `code`), covering the pipeline-stage failure (`<stage> error: <ExceptionType>`) and the `explain failed` answer to a failed HyDE resolution or pipeline call it already returned undeclared; any other failure (e.g. loading the collection's embedder failing for a reason other than the embedder not being ready yet, which is a JSON `503`) is still the undeclared plain-text `500`. `POST /ingest` now declares its `413` as `CodedErrorDetail` (`{"detail": {"code": str, "message": str}}`), the body it has always sent for an oversized single-file path or inline document, instead of `ErrorDetail` (`{"detail": str, "code": str | null}`), and declares the `500` `ErrorDetail` (`{"detail": "internal error"}`) it answers when the job cannot be recorded. `POST /search` and `POST /explain` now declare `400` (`CodedErrorDetail`, code `invalid_scope_filter`), `404` and `504` (`ErrorDetail`), and declare `422` as `anyOf` `HTTPValidationError`, `CodedErrorDetail` (code `graph_communities_not_built`) and `ErrorDetail` (the string `detail` of a request the route rejects itself, e.g. `graph_mode requires [graph] enabled=true in server config`; corrected 2026-11-01: a missing HyDE / RAG Fusion package was once named here and is no longer a `422`) instead of `HTTPValidationError` alone — all bodies the routes already sent undeclared. No field was added, removed or retyped on the wire; everything else is behaviour only.**

**What changed:** these fields echoed the caught exception's message, which can embed server paths and library internals (LanceDB, ONNX, docling / RapidOCR, fastembed, tree-sitter) — or, for the missing-`[graph]`-extra `provider_warnings` entry, an install command rebuilt from the `uv tool` receipt, which can embed index credentials and local paths. They now carry fixed text; the exception is logged server-side with its traceback, and the install command at WARNING. This completes "[next release] — MCP tool errors, background-job `error` and maintenance `last_error` report fixed text, not exception text (2026-10-17)" below for the modules outside `server/` and `jobs/` that feed the wire.

- Collection sync: a collection whose sync raised now reports `sync of collection '<name>' failed; see the server log for details` instead of the exception text, both in the `POST /sync` job's `result["errors"]` and as the collection's `error` on `GET /status` / `GET /indexing-state` (`collection_sync_failed_detail`, `sync.py`). The server log carries `Sync of collection '<name>' failed during ingest` or `… failed while applying file changes` at ERROR with the traceback. The other `result["errors"]` entries (`path does not exist: <path>`, `Collection '<name>' in manifest but not in LanceDB; skipping drop`) are unchanged; they are curated text and still echo the sync's own source path or collection name.
- Ingest parse failure (`code` `parse_error`): `Failed to parse <absolute path>: <library message>` → `Failed to parse <absolute path>: the document could not be parsed; see the server log for details` (`PARSE_FAILED_TEMPLATE` with `PARSE_FAILED_DETAIL`, `parser.py`). The message still names the file by the absolute path the server resolved, so the files of an `ingest_directory` result stay distinguishable; only the library message is gone. A lost parse worker keeps its curated text after the path (`The document parser worker was lost while converting this file (it may have been killed by the OS, e.g. out of memory); retry the ingest.`, unchanged). A missing markitdown now reads `markitdown is not installed; reinstall archon-search to restore it` instead of `markitdown is not installed; run: pip install markitdown` — markitdown is a core dependency, so its absence means a broken install, and a `pip` command is wrong for a `uv tool` install. The server log carries `Failed to parse <path>` at WARNING with the traceback.
- `provider_warnings`: `could not query ONNX providers: <exception text>` → `could not query ONNX providers; see the log for details`, `embedder probe failed: <exception text>` → `embedder probe failed; see the log for details`, `reranker probe failed: <exception text>` → `reranker probe failed; see the log for details` (`model_validation.py`). They say "the log" because the install wizard runs the same probes with no server and logs these warnings itself. The exception is logged at WARNING with the provider list the probe ran under and its message (`could not query ONNX providers for <providers>: <exception text>`, `embedder probe failed for <model> under providers <providers>: <exception text>`, `reranker probe failed for <model> under providers <providers>: <exception text>`, where `<providers>` is the configured `providers` or `reranker_providers` list) and at DEBUG with its traceback — a failed probe is an expected outcome (e.g. a CoreML/CUDA fallback), so neither the wizard nor every boot prints a traceback for it. When both probe passes of a split config publish the same fixed warning (e.g. onnxruntime cannot be queried in either), `provider_warnings` carries it once; the log keeps one WARNING per pass, each naming its provider list. For the same reason the two unexpected-failure texts now say "the log" too: `model validation failed unexpectedly; see server logs for details` → `model validation failed unexpectedly; see the log for details` and `reranker split-provider validation failed unexpectedly; see server logs for details` → `reranker split-provider validation failed unexpectedly; see the log for details`. Two texts that pointed nowhere now point at the log: `validation task failed unexpectedly` → `validation task failed unexpectedly; see the log for details` and `graph NER model presence could not be determined` → `graph NER model presence could not be determined; see the log for details`. With `[database].reranker_providers` set, the reranker is now probed only under `reranker_providers`; before, it was also probed under `providers`, and a failure there (the very case the split config exists for, e.g. a reranker CoreML cannot run) left a `reranker probe failed: <exception text>` warning — `GET /ready` `checks.models: "warn"` — even when the reranker then loaded under `reranker_providers`. Such a host now reports no warning and `checks.models: "ok"`. The `checks.models` grading rules and the meaning of `embedder_ok` / `reranker_ok` are unchanged.
- Missing `[graph]` extra (`[graph].enabled = true` with `gliner` not importable), `GET /status` → `model_validation.provider_warnings`: `graph prose entity extraction is disabled: gliner is not installed. Install the graph extras: <install command>` → `graph prose entity extraction is disabled: gliner is not installed. Install archon-search[graph] to use graph prose entity extraction` (`GLINER_NOT_INSTALLED_WARNING`, `model_validation.py`). The entry no longer carries the install command, as for the missing-extra errors of "[next release] — MCP tool errors, background-job `error` and maintenance `last_error` report fixed text, not exception text (2026-10-17)" below. In a `uv tool` install the command is rebuilt from the tool receipt and can carry `--index-url` credentials, `--find-links` and local source paths; `graph_ner_status` now logs it at WARNING instead (`graph prose entity extraction is disabled: gliner is not installed. Install the graph extras: <install command>`). The `ConfigError` for the same state (`graph.enabled=true but gliner is not installed. Install the graph extras: <install command>`), raised by `create_app` at startup and by the `create_pipeline` factory, is unchanged: it reaches the operator or the calling code, never an HTTP client.
- Ingest warnings: `def/ref extraction failed to parse '<path>': <exception text>` → `def/ref extraction failed to parse '<path>'; see the server log for details` (`defref_extractor.py`); the warning still names the ingested file's path.
- Ingest size guard: a file whose size cannot be read for the `[ingest].max_file_mb` check (`code` `null`) now reads `Cannot determine file size for <path>` with the full path the ingest was given instead of only the file name (`FILE_SIZE_UNKNOWN_TEMPLATE`, `pipeline.py`), so the files of an `ingest_directory` result stay distinguishable, as for `parse_error`.
- Persisted state written before the upgrade keeps its old text: a collection's `FAILED` entry in the indexing state (`GET /status`, `GET /indexing-state`) until that collection syncs again, and a finished `POST /sync` job's `result["errors"]` until the job store evicts the finished job (7 days after its last update).

**Migration**: clients and monitors that parsed exception text from these fields must match the fixed wording and read the cause from the server log. Operators and tools that read the `[graph]` install command from `provider_warnings` (e.g. via `archon-search maintenance status`) must take it from the server log or the startup error. OpenAPI-generated clients gain a typed `ErrorDetail` for `POST /explain` `500`, and a client generated from the old contract must be regenerated to read `POST /ingest` `413` as `CodedErrorDetail` (`detail.code`, `detail.message`) instead of a string `detail`, and the `POST /search` / `POST /explain` `422` as the three-way union rather than `HTTPValidationError` (a generated client that decoded every `422` as `HTTPValidationError` failed on the other two bodies). Monitors that alerted on `checks.models: "warn"` for a split-provider host whose reranker fails only under `providers` stop firing.

**Announced in**: this release.

---

### [next release] — ingest/reindex jobs report fixed `error` text; `DELETE /collections/{name}` returns `500 collection_drop_failed` when the table drop fails; a `503` creates no job (2026-10-18)

**Surface**: `GET /jobs` / `GET /jobs/{id}` → `error` of ingest jobs (`POST /ingest`, `POST /collections/`, `archon-search collection add --wait`, `archon-search ingest --wait`) and reindex jobs (`POST /collections/{name}/reindex`, `archon-search collection reindex --wait`); `DELETE /collections/{name}` status and body; the job list after a `503` from `POST /ingest` or `POST /collections/{name}/reindex`.

**Behaviour-only change — no schema field was added, removed or retyped.**

**What changed:**

- **Unexpected ingest or reindex failure**: the job's `error` is now the fixed `"ingest failed; see the server log for details"` / `"reindex failed; see the server log for details"` instead of the exception's own text, which could embed server paths and library internals — in every unexpected-failure case, including a reindex job that `POST /collections/{name}/reindex` marks `FAILED` because recording it on the collection meta failed (its `error` used to be `null`). The exception is logged server-side with its traceback. Unchanged: `path does not exist or is not a file/directory: <path>` for an ingest path that does not exist, and `service unavailable: embedding model still loading`.
- **`DELETE /collections/{name}`**: a `RuntimeError` from the table drop (store not connected, LanceDB failure) was treated as "no table" — the meta row was deleted, `200` returned, and the table orphaned. It is now a failed drop: `500` `{"detail": "could not remove the collection from the store; see the server log for details", "code": "collection_drop_failed"}`, the config change rolled back, the meta row kept. Only a missing table is still ignored. Any other drop failure, or a failed meta-row delete after the drop, also returns this `500` instead of a plain-text `500 Internal Server Error`.
- **`503` responses create no job**: `POST /ingest` acquires the per-collection lock before creating its job, so a lock-timeout `503` no longer leaves a `PENDING` job that never runs; `POST /collections/{name}/reindex` answers `503 service not ready` before creating a job (it used to leave a `FAILED` reindex job and point the collection's `reindex_job_id` at it).

**Migration:** clients that parsed exception text out of a failed ingest or reindex job's `error` should read the server log instead. `DELETE /collections/{name}` callers should treat `500` with `code == "collection_drop_failed"` as "not removed" (after a failed meta-row delete, the table and config entry are already gone; retry the `DELETE`). Nothing to do for the `503` change.

**Announced in**: this release.

---

### [next release] — MCP tool errors, background-job `error` and maintenance `last_error` report fixed text, not exception text (2026-10-17)

**Surface**: MCP tools `search`, `search_with_context`, `explain`, `ingest_file`, `ingest_directory`, `list_collections`, `get_collections_meta`, `get_collection_meta`, `list_documents`, `delete_document`, `update_collection`, `export_collection`, `import_collection`, `create_key`, `revoke_key`, `rotate_key`, `get_graph`, `get_graph_cross_collection`, `graph_impact` → `error`, and the error text of any exception a tool does not catch; `GET /jobs/{id}` / `GET /jobs` → `error` of ingest, reindex, migration, metadata-reindex, community-rebuild and scheduler-dispatched jobs; `GET /status` → `collection_health[*].last_error`; `POST /search` / `POST /explain` with `hyde=true` or `rag_fusion=true` (`500` `detail`); `POST /keys/rotate` → `500` body, and `422` for a `grace_seconds` above the new maximum; REST and `/mcp` → which default key authenticates after an MCP `rotate_key`, and the key it retires; `POST /keys` and `DELETE /keys/{key_id}` → `500` when `keys.json` cannot be read; `[auth].rotate_grace_seconds` (config load); `GET /graph/{collection}` and `GET /graph/cross-collection` with `format=graphml`. CLI: `archon-search jobs show` / `jobs status` (`error`), every command that waits on a job (`Job FAILED: <error>`, e.g. `ingest`, `sync`, `jobs show --wait`), `archon-search maintenance status` (`last_error`) and `archon-search key rotate` / `key create` / `key revoke` (the `500` body) print these fields.

**Schema changes in `GET /openapi.json`: `KeyRotateRequest.grace_seconds` gains `maximum: 3153600000` (`MAX_ROTATE_GRACE_SECONDS`), and `POST /keys/rotate`, `POST /keys`, `DELETE /keys/{key_id}` and `POST /search` now declare a `500` response with the `ErrorDetail` body (`{"detail": str}`) — on `POST /keys` and `DELETE /keys/{key_id}` it covers only the unreadable-`keys.json` refusal, on `POST /search` only the HyDE-failure `500`; other failures there are still the undeclared plain-text `500`. No field was added, removed or retyped; everything else is behaviour only.**

**What changed:** these fields echoed the caught exception's message, which can embed server paths and library internals. They now carry fixed text; the exception is logged server-side with its traceback.

- MCP `internal_error`: `internal error; see the server log for details`, except `search` / `search_with_context` (`search failed`) and `explain` (`explain failed`, its existing text). MCP `schema_validation_error`: `response schema validation failed; see the server log for details`, except `search` / `search_with_context` (`search response failed schema validation`) and `explain` (`explain response failed schema validation`). An invalid `search` / `search_with_context` filter argument answers `validation_error` with `invalid search filters` instead of the Pydantic text, which echoed the rejected value. MCP `rotate_key` write failure (an unusable `ARCHON_SEARCH_KEY_FILE`, creating the key file's directory or writing `.search.env`): `Failed to write .search.env — rotation aborted; keys.json unchanged.` (the REST `POST /keys/rotate` text). `create_key`'s catch-all changes from `Failed to create key` to `key creation failed; see the server log for details` and is now logged with the traceback.
- Key rotation: `POST /keys/rotate` and MCP `rotate_key` failing to update `keys.json` after `.search.env` was written now answer `Rotation incomplete: .search.env holds the new key but keys.json was not updated; see the server log for details` — REST as a JSON `500` instead of the plain-text `Internal Server Error`, MCP as `internal_error`. REST failing to create the key file's directory, or finding `ARCHON_SEARCH_KEY_FILE` unusable (relative, or `~` with `HOME` unset), now answers the JSON `500` `Failed to write .search.env — rotation aborted; keys.json unchanged.` instead of the plain-text one (MCP: that text as `internal_error` instead of the escaped exception text). A recorded token that differs from the one written (a defensive bug check) answers the incomplete-rotation text instead of a plain-text `500` / escaped `RuntimeError`. Invalid rotation input (`KeyRotationInputError`) is now rejected before `.search.env` is written, so nothing has changed when it is reported. `grace_seconds` is now capped at `MAX_ROTATE_GRACE_SECONDS` (100 years, `3153600000`; `constants.py`) — a larger value overflowed `datetime` after `.search.env` was written: REST `POST /keys/rotate` answers FastAPI's standard `422` (list `detail`, `less_than_equal`) for a body `grace_seconds` above it, as it already did for a negative one; MCP `rotate_key` answers `validation_error` with `grace_seconds must be >= 0, got <n>` or `grace_seconds must be <= 3153600000, got <n>` (the negative-value text was `grace_seconds must be >= 0`); config load rejects `[auth].rotate_grace_seconds` above it with `ConfigError`. A blank current key raises `BlankCurrentKeyError` (a separate `ValueError`, not a `KeyRotationInputError`), a defensive server-fault check that the server's current default key (`app.state.api_key`, from `load_or_generate_key` or a previous rotation) cannot trigger: REST `500` with `current_token must not be empty` as `detail`, MCP `rotate_key` `internal_error` with the same text (`{"error": "current_token must not be empty", "code": "internal_error"}`), while its `grace_seconds` errors stay `validation_error`. An unreadable `keys.json` is now refused before `.search.env` is written (next bullet); past that check every `keys.json` failure is the incomplete-rotation answer above, and no exception text (e.g. a pydantic `ValidationError` while loading `keys.json`) reaches the client. REST and MCP rotations now share one lock (`KeyStore.rotation_lock`), so concurrent rotations through the two transports are serialized within the server process.
- One current default key for REST and `/mcp`: MCP `rotate_key` now retires the server's current default key (`app.state.api_key`, the one `POST /keys/rotate` retires) and makes the new key current for both transports at once, and the mounted `/mcp` app checks the default key against that same `app.state.api_key`. Before, MCP `rotate_key` retired the key read from `.search.env` and never updated `app.state.api_key`: after an MCP rotation, a rotated-out default key with no revoked or expired `keys.json` record (an auto-generated or installer-written key rotated with no grace) kept authenticating REST and `/mcp` until restart, and a later `POST /keys/rotate` retired that old key instead of the MCP-issued one, which stayed active in `keys.json`. A `POST /keys/rotate` already took effect on `/mcp` at once, because the REST app's auth middleware also guards the `/mcp` mount; the documented limitation S24 (`/mcp` kept accepting the old key until restart) described only the inner `/mcp` check, which that outer check masked.
- A key rotation whose request is cancelled after the pre-write checks now completes instead of possibly stopping between the `.search.env` and `keys.json` writes; the caller gets no response, and the server logs the outcome (WARNING `rotate: cancelled mid-rotation, but it completed: …`, or ERROR `rotate: cancelled mid-rotation, and the rotation failed` / `rotate: cancelled mid-rotation and the rotation task was cancelled too; …`). An unexpected MCP `rotate_key` failure is logged as `rotate_key failed`.
- Ingest jobs: when the ingest succeeds but its `DONE` (or `CANCELLED`) status write fails, the job is no longer marked `FAILED`; the write failure is logged (`background ingest: could not persist DONE status for job <id>`) and the job keeps its last stored status.
- Unreadable `keys.json`: a key mutation finding `keys.json` present but unreadable or unparseable (empty, invalid or non-UTF-8 JSON, JSON the parser rejects for an integer over its 4300-digit limit or nesting past its recursion limit, not an array, an invalid record) now refuses instead of rewriting the file with only its own record — which deleted every managed key. `POST /keys`, `DELETE /keys/{key_id}` and `POST /keys/rotate` answer a JSON `500` and MCP `create_key`, `revoke_key` and `rotate_key` answer `internal_error`, all with `keys.json could not be read; no key changes were made; see the server log for details`; nothing is written (a rotation leaves `.search.env` untouched). Before, a key creation or rotation succeeded while rewriting the file without the stored keys (a revoke answered `404` `Key not found`), and startup rewrote it with only the TOML records; startup now logs an ERROR and leaves it unchanged. Authentication and `GET /keys` / `list_keys` still treat such a file as empty.
- Durable key writes: when the directory fsync fails after `.search.env` or `keys.json` was renamed into place (`DurabilityUnconfirmedError`), the write is now treated as done and logged as a WARNING — the rotation completes, `POST /keys` / `DELETE /keys/{key_id}` and MCP `create_key` / `revoke_key` succeed. Before, a rotation reported `rotation aborted; keys.json unchanged` although `.search.env` already held the new key (or, for `keys.json`, failed as a plain-text `500` / escaped MCP error after recording it), and create/revoke failed although the change was written.
- MCP failures that used to escape the tool — and reach the client as `Error calling tool '<name>': <exception text>` — now return `internal_error` with `internal error; see the server log for details`: `revoke_key` failing to write `keys.json`; `rotate_key` failing to read the current key (a `keys.json` update failure answers the incomplete-rotation text above, also as `internal_error`); `export_collection` / `import_collection` failing to look up the collection or to create the job.
- An ordinary exception that still escapes an MCP tool now reaches the client as `Error calling tool '<name>'`, without the exception text (FastMCP `mask_error_details=True`). FastMCP does not mask everything: argument-validation errors are unchanged, and a pydantic `ValidationError` raised inside a tool body or any `FastMCPError` (`ToolError`, …) is re-raised unmasked and sent as its own text — which is why the tools still catch their response-schema `ValidationError`s themselves.
- Job `error`: `ingest failed; …`, `reindex failed; …`, `migration failed; …`, `metadata reindex failed; …`, `community rebuild failed; …` (each ending `see the server log for details`); a job the scheduler fails to start reports `dispatch_failed; see the server log for details` instead of `dispatch_failed: <exception text>`. A community rebuild missing `leidenalg`/`igraph` reports `community detection requires the archon-search[graph] extra; see the server log for the install command` instead of the install hint (see the missing-extra bullet below). Unchanged: a community rebuild's `No entity graph nodes found …`, a resumed migration's `MigrationJob <id>: no pending REWRITE migration found …`, and an ingest or `collection add` job whose `path` does not exist keeps `path does not exist or is not a file/directory: <path>` — `<path>` is now the caller's `path` as submitted (before `~` expansion and symlink resolution), not the server's resolved path. The job's `source_path` (`POST /ingest` `202` `JobResponse` and `GET /jobs/{id}`) still holds the resolved path; it is `""` for a `collection add` job.
- Maintenance `last_error`: `fts_optimize failed; …`, `orphan_cleanup failed; …`, `expired_chunk_pruning failed; …`, `graph_gc failed; …`.
- Missing optional extra: the install command no longer reaches the client. In a `uv tool` install it is rebuilt from the tool receipt and can carry `--index-url` credentials, `--find-links` and local source paths, so it is logged server-side as a WARNING and the wire gets fixed text instead: HyDE and RAG Fusion (corrected 2026-11-01: no error is answered for a missing package any more; a package missing after boot gives `hyde_applied: false` / `rag_fusion_applied: false` and a WARNING with the install command in the server log, and one missing at startup stops the server); GraphML export (`500` `detail`) `GraphML export requires the archon-search[graph] extra; see the server log for the install command` instead of `GraphML export requires networkx; install archon-search[graph]`; community rebuild job `error` as above. Any other `ImportError` from GraphML export is a plain `500`.
- HyDE: any HyDE failure other than the provider call itself (e.g. the embedder; a failed provider call falls back to `hyde_applied: false`) now answers `500` instead of `422` with the exception text — `POST /explain` with `{"detail": "explain failed"}`, `POST /search` with `{"detail": "search failed"}`, each with an error telemetry entry — and MCP `internal_error` instead of `validation_error`, with the matching REST text (`search` / `search_with_context`: `search failed`, `explain`: `explain failed`) and an error telemetry entry.

**Migration**: clients that parsed exception text from these fields must match the fixed wording; the cause is in the server log. Clients that read the install command from a missing-extra error must take it from the server log. Clients that treated any other HyDE failure as `422` must expect `500` / `internal_error`. Clients that relied on an invalid rotation being reported only after `.search.env` was rewritten get a `422` / `validation_error` (a blank server-held key: REST `500`, MCP `internal_error`) with nothing written. Keep `grace_seconds` / `[auth].rotate_grace_seconds` at or below `3153600000`. Clients that read a `POST /keys/rotate` `500` as plain text can now parse its JSON `detail`. Clients and operators that relied on key changes succeeding against a corrupt `keys.json` must restore or repair the file first (see `Documentation/OperatorGuide/70_key_management_and_rotation.md`). REST and MCP clients must switch to the new default key right after an MCP `rotate_key` (or within its grace window) instead of at the next server restart. Job monitors must not treat an ingest job whose status write failed as `FAILED`; the server log has the write error.

**Announced in**: this release.

---

### [next release] — `POST /search` and MCP `search`: any `graph_mode` now suppresses HyDE (2026-10-17)

**Surface**: REST `POST /search` and MCP tool `search` (single- and multi-collection) → `hyde_applied`, `expansion_used` and `expansion_warning` of a `hyde=true` call that also sets `graph_mode`.

**What changed:** Behaviour only, no schema change. A `hyde=true` request with any non-null `graph_mode` used to call the HyDE LLM (sending the query to the provider) and report `hyde_applied: true` even where the vector was dropped: the single-collection `"ppr"`, `"local"` and `"global"` paths never used it, `"naive"` dropped it whenever the graph expansion added terms, and the fan-out's `"naive"` always re-embedded. Any `graph_mode` now suppresses HyDE the way it already did on `POST /explain` and MCP `explain`: no LLM call, `hyde_applied: false`, no `expansion_warning`. The paths that did use the vector — a single-collection `"naive"` search whose expansion adds nothing, the fan-out `"local"` legs, and a fan-out `"global"` search that falls through to the standard path — now search with the plain query embedding instead.

**Migration**: clients that combined `hyde=true` with `graph_mode` must expect `hyde_applied: false`; send `graph_mode: null` to use HyDE.

**Announced in**: this release.

---

### [next release] — HyDE on MCP `explain` and REST `POST /explain` embeds with the explained collection's model and is bounded by the search budget; MCP auto-routing no longer routes on the HyDE vector (2026-10-17)

**Surface**: MCP tool `explain` and REST `POST /explain` → `hyde_applied`, the results of a `hyde=true` call, and (MCP) `routing` of a collectionless (auto-routed) `hyde=true` call; MCP `search_with_context` → `hyde_applied` of a slow-LLM `hyde=true` call. **Annotated (2026-11-08)**: the `search_with_context` parts of this entry and its "not skipped while the serving embedder is still cold" sentence no longer hold; see the entry "MCP `search_with_context` is bounded" above.

**What changed:** Behaviour only, no schema change. On MCP `explain` the HyDE vector used to be embedded with the global model and then discarded whenever the explained collection was not served by the pipeline's own global embedder instance — which, with the embedder cache every shipped server runs, was every call — so `hyde_applied` came back `false` and the trace was the plain-query one. On REST `POST /explain` the global-model vector was used even for a collection pinned to another model, so it searched the wrong vector space (or failed on a dimension mismatch). On both, the hypothesis is now embedded with the explained collection's model (the global model on a `collections` fan-out, which excludes collections on another model) and used, so `hyde_applied` is `true` whenever HyDE produced a vector and the results reflect it; HyDE is also resolved only after the collection is found, so an unknown collection no longer triggers the LLM call. A collectionless MCP call now routes on the plain query embedding (as REST `POST /explain` always has) instead of the HyDE vector, so `routing.candidates` scores and the chosen collection can differ from before. HyDE on both `explain` surfaces and on MCP `search_with_context` is now bounded by HyDE's own ~30 s cap (S582; these surfaces have no search budget) and skipped (`hyde_applied: false`) when the LLM does not answer within it. It is not skipped while the serving embedder is still cold: these surfaces have no FTS-only degrade, so their retrieval embeds on that model regardless and the build is waited on once. **Superseded for `search_with_context` (2026-11-08)**: it now skips HyDE (`hyde_applied: false`) while the collection's embedder is cold, because it answers from the FTS leg alone, and the 30 s search budget bounds the search itself; `explain` is as described here.

**Migration**: none required for clients that read `hyde_applied`; clients that compared `hyde=true` `explain` traces with plain ones must expect them to differ now, and an auto-routed MCP `hyde=true` call to pick the collection a plain call picks.

**Announced in**: this release.

---

### [next release] — MCP `search` / `search_with_context` / `explain` errors no longer echo exception or input text (2026-10-17)

**Surface**: MCP tools `search` (single- and multi-collection) and `search_with_context` → the `error` field of `internal_error`, `validation_error` (filter arguments) and `schema_validation_error` responses; MCP tool `explain` → the `error` field of `schema_validation_error` responses.

**What changed:** An unexpected pipeline failure returned `{"error": str(exc), "code": "internal_error"}`, leaking internals such as LanceDB's `Invalid input, No vector column found to match with the query vector dimension: 384`. It now returns the fixed `{"error": "search failed", "code": "internal_error"}`; the full exception is still logged server-side. A Pydantic `ValidationError` — whose text embeds the rejected input values — likewise no longer reaches the wire: an invalid filter argument returns `{"error": "invalid search filters", "code": "validation_error"}` and response-schema drift `{"error": "search response failed schema validation", "code": "schema_validation_error"}` (mirroring `explain`'s existing `"invalid explain request"`); MCP `explain`'s response-schema drift likewise answers `{"error": "explain response failed schema validation", "code": "schema_validation_error"}`. A failure while resolving HyDE (e.g. the embedding model failing to load) is no longer reported as a `validation_error` carrying its raw text but falls to the generic sanitized failure (`"search failed"` / `"explain failed"` on MCP, `500` on REST). Corrected 2026-11-01: the fixed missing-package texts this entry first introduced (`422` / `validation_error` `Install archon-search[hyde] to use HyDE` and `Install archon-search[rag_fusion] to use RAG Fusion`) no longer exist; a provider package that is missing after boot answers `hyde_applied: false` / `rag_fusion_applied: false` and logs the install command, and a package missing at startup stops the server (see "[next release] — HyDE, RAG Fusion and graph enrichment share one LLM client: a provider package that goes missing after boot no longer answers `422`; failures log one WARNING per process; `claude_cli` sends its prompt on standard input (2026-11-01)"). **Superseded for the `"invalid explain request"` text (2026-11-09)**: MCP `explain` answers the failing rule's own text instead; see the entry "MCP `explain` error texts are REST's, and the generic `invalid explain request` is the failing rule's own text" above.

**Migration**: clients that parsed the `error` text of these responses must key on `code` instead; the text carries no diagnostic detail any more — read the server log.

**Announced in**: this release.

---

### [next release] — export/import: an import resume continues only into the collection its job wrote, otherwise restarts from scratch; more bad documents are refused per document and skippable under `on_error="skip"` (2026-10-17)

**Surface**: `POST /jobs/{id}/resume` of a `FAILED` import job, and that job's `error`, `progress` and result in `GET /jobs/{id}` / `GET /jobs` (imports started by `POST /collections/{name}/import`, `archon-search import`, or the MCP `import_collection` tool); the per-document refusals of every import job — its `error` under `on_error="fail"`, its `skipped` count under `on_error="skip"`.

**Behaviour-only change — no schema field was added, removed or retyped, so `GET /openapi.json` needs no regeneration.**

**What changed:**

- **A resume continues only into the collection its job wrote.** Each import run claims its collection right before its first ingest write to it — after any `force_overwrite` drop — and that claim revokes the claim of every other import job of the same collection name — in any namespace, whatever its status. A resumed import now continues from its checkpoint only while (a) its own claim has not been revoked and (b) the collection still holds the archive's first valid document as archived — the same `chunk_id` and `indexed_at`. Otherwise it logs a WARNING and restarts from scratch: with nothing left under the name it imports the whole archive; with anything there it fails `collection '<name>' already exists and was not written by this import; start a new import with force_overwrite=true` — even when the job was started with `force_overwrite=true`: a resume of a job that claimed its collection or checkpointed documents never drops it. A resume of a job that failed before its claim with no checkpoint runs as a fresh import, as before: it refuses an existing collection, or drops it under `force_overwrite=true`. Before, a resume with a checkpoint skipped the collection-exists guard and appended into whatever collection existed under the name, or recreated a deleted one and imported only the archive's remainder, reaching `DONE`. Because `MaintenanceLoop` orphan cleanup (when enabled) deleted the rows of source files missing on this host, a resume of an archive exported from another machine was refused this way once an orphan-cleanup pass had run on the collection; the sweep now skips imported rows (see the `_imported` entry above), so this still happens only to rows imported before that marker existed.
- **A fresh import is unchanged**: it still fails `collection '<name>' already exists; use force_overwrite=true to overwrite`, or drops the collection under `force_overwrite=true`, checked before the archive is scanned, so its error precedence is the same as before.
- **No second copy of documents committed after the last checkpoint.** A continuing resume drops from its batches the chunks already stored in the collection, until the first batch none of whose chunks is stored; before, a batch committed just before a crash, ahead of its checkpoint, was appended a second time. Accepted limitation: a resume with a smaller `[jobs].checkpoint_interval` than the failed run, whose overlapping rows were deleted since, can still re-append part of one old batch.
- **A resume that fails before its first new checkpoint keeps the checkpoint** (e.g. the archive is rejected because the server's embedding model changed), unless it restarted from scratch — its claim then resets the checkpoint to the start of the archive. Before, it reset `progress.processed` to 0, so the next resume ran as a fresh import: it failed `already exists` without `force_overwrite=true`, and with it dropped the collection and imported the whole archive again.
- **A resume after a crash before the job's first checkpoint is a resume**, subject to the checks above. Before, it ran as a fresh import: it failed `already exists` without `force_overwrite=true`, and with it dropped the collection and imported the whole archive again.
- **More bad documents are refused per document** — and so skipped and counted in `skipped` under `on_error="skip"` instead of failing the whole job. The import decoder now runs `validate_chunk_record`, the per-chunk checks `ingest_chunks` applies, on each document:
  - an empty vector: now `corrupt doc (vector) at line N: missing or not base64-encoded float32`; before, it was not rejected as a corrupt vector;
  - a vector with a NaN component, which LanceDB refuses for its whole batch (infinities it stores): now `corrupt doc (vector) at line N: a component is NaN`; before, it failed the whole job, even under `on_error="skip"`, with `import failed; see the server log for details`;
  - a `doc_id`, `text`, `source_path`, `indexed_at`, `file_type`, `language` or `updated_at` that is neither a string nor null; a string in any of those fields, in `acl_source` or `acl_sidecar_path`, or an item of `acl`, `scopes` or `acl_warning`, holding a lone surrogate (JSON `"\ud800"`, which UTF-8 cannot encode; an `ingested_by` holding one still imports as `cli`, and a `metadata` holding one is stored JSON-escaped, both as before); a `metadata` that is not a JSON object of string values (or a string holding one), is JSON nested past the parser's recursion limit, or is an object outside the metadata limits; a `chunk_id` that is not a string of the form `<64 lowercase hex>-<6 ASCII digits>`; a `custom_score` that does not convert to a number; and an `expires_at` that is neither null nor an ISO-8601 timestamp string: `import failed; see the server log for details` → `malformed doc at line N: a required field is missing or has the wrong type`. `indexed_at` and `updated_at` are not parsed: a string is stored as archived, except that an empty or null `updated_at` is stored as the document's `indexed_at`.
- **A vector-dimension mismatch still fails the whole job, even under `on_error="skip"`**, now with its own message: a non-empty vector that decodes in full to another number of floats than the archive's first valid document's fails `import failed; see the server log for details` → `corrupt doc (vector) at line N: its dimension differs from the archive's first valid document`. An empty vector, or one whose byte length is not a multiple of 4, is refused as `missing or not base64-encoded float32` instead, and skipped under `on_error="skip"`.
- **A `chunk_id` must now match in full**: `ingest_chunks` now refuses one with a trailing newline or non-ASCII digits, which it accepted before — on every ingest path, not only imports, where it gets the `malformed doc` message above (archon-search's own chunk ids never take that form).
- **The embedding dimension now comes from the archive's first valid document** — the first that decodes in full. Before, the first document whose `vector` merely base64-decoded set it, as its byte length divided by 4 rounded down: an empty first vector, or one 1–3 bytes short, set a wrong dimension, and under `on_error="skip"` the import then failed with `import failed; see the server log for details` instead of skipping that document (a vector 1–3 bytes longer than a valid one still gave the right dimension, and only that document was refused). Now such a first document is refused or skipped like any other. A first vector that decodes in full to fewer or more floats still sets the dimension, and the job then fails at the first later document whose vector decodes in full to another number of floats, with the dimension message above.

**Migration**: a resumed import refused with `… already exists and was not written by this import; start a new import with force_overwrite=true` needs a new import with `force_overwrite=true`. Clients that matched `import failed; see the server log for details` for the per-document cases above must match the new `corrupt doc (vector)` (including `… a component is NaN`) / `malformed doc` messages; with `on_error="skip"` those documents now land in `skipped` and the job reaches `DONE`. A vector-dimension mismatch still fails the job, now with `corrupt doc (vector) at line N: its dimension differs from the archive's first valid document`. A document whose `chunk_id` ends in a newline or uses non-ASCII digits can no longer be imported or ingested; with `on_error="skip"` an import skips it. Nothing else is needed.

**Announced in**: this release.

---

### [next release] — CLI `--wait` exit codes: `import`, `export` and `backup --now` no longer exit `0` when a job ends `CANCELLED` (or, for `import`, `FAILED_EXPIRED`) (2026-10-17)

**Surface**: `archon-search import --wait`, `archon-search export --wait`, `archon-search backup --now --wait` → process exit code and stderr.

**What changed:** A terminal job status other than `DONE` or `FAILED` fell through to a success path (`archon_search/cli/export_cmd.py` `_poll_job` / `_poll_import_job`, `archon_search/cli/backup_cmd.py` `_wait_for_jobs`):

- `import --wait`: a job ending `FAILED_EXPIRED` or `CANCELLED` printed `Job ended with status: <STATUS>` and exited `0`, and one ending `FAILED` exited `1`. All three now exit `2`, as `export` and `backup` do, printing `Import FAILED: <error>` (for `FAILED_EXPIRED`, as for `FAILED`) or `Import CANCELLED: the collection may be partially or fully imported; re-run the same import command with --force-overwrite to restore a complete copy.` to stderr. `DONE` still exits `0`. `import` also gains `--timeout SECONDS` (default `300`, minimum `1`, only used with `--wait`): it polled until the job was terminal; it now stops waiting after the timeout, prints `Timed out after <N>s waiting for import job to complete. Check status: 'archon-search jobs status <job_id>' with the same --api-url/--api-key.` to stderr and exits `0` — the job keeps running on the server. `import` and `export` now share one poller (`_wait_for_terminal_job`).
- `export --wait`: a job ending `CANCELLED` printed `Job ended with status: CANCELLED` and exited `0`. It now exits `2` (as `FAILED` / `FAILED_EXPIRED` already did), printing `Export CANCELLED: no archive was produced.` to stderr. `DONE` and a `--timeout` still exit `0`; the timeout hint now reads `Timed out after <N>s waiting for export job to complete. Check status: 'archon-search jobs status <job_id>' with the same --api-url/--api-key.` instead of pointing at `GET /jobs/{job_id}`.
- `backup --now --wait`: when any job ended `CANCELLED` (and none `FAILED`), it printed `Backup finished (N collection(s) cancelled).` and exited `0`. It now prints `Backup incomplete: N collection(s) cancelled.` to stderr instead and exits `2`; the per-collection `{collection}: CANCELLED` line moved from stdout to stderr, joining `{collection}: FAILED — <error>`. When a job was cancelled before the `--timeout` elapsed, it now prints `Some backup jobs were cancelled before timeout. Pending: <collections>. Check status: 'archon-search jobs status <job_id>' with the same --api-url/--api-key (job IDs are listed under 'Queued jobs:').` (`failed or were cancelled` when jobs did both) and exits `2` instead of the timeout hint and exit `0`; the failed-before-timeout line now lists the pending collections and the same hint too. The plain timeout hint (exit `0`) now reads `Timed out after <N>s waiting for backup jobs to complete. Pending: <collections>. Check status: 'archon-search jobs status <job_id>' with the same --api-url/--api-key (job IDs are listed under 'Queued jobs:').` — the old hints pointed at `archon-search backup status`, which shows no job status. All `DONE`, or a timeout with nothing failed or cancelled, still exits `0`.

Exit `1` on connection, auth, or HTTP errors is unchanged for all three.

**Migration**: scripts that treated exit `0` from these commands as "finished, whatever the outcome" must handle the new codes: `2` from `import --wait`, `export --wait` and `backup --now --wait`; scripts that tested `import --wait` for exit `1` on failure must test for `2`. A script that runs `import --wait` and then relies on the finished collection must pass a `--timeout` longer than the import takes, or follow an exit `0` with `archon-search jobs status <job_id>`: with the default `300` s, a large import that is still running now returns exit `0` instead of waiting for it. A cancelled export produces no archive, a cancelled backup skips that collection, and a cancelled import may leave a partial collection. Exit `2` also means `FAILED`/`FAILED_EXPIRED`, so a bare `|| [ $? -eq 2 ]` would swallow failures too: a script that tolerates cancellation must confirm the job ended `CANCELLED` before accepting the non-zero code — from the per-collection `{collection}: CANCELLED` / `{collection}: FAILED — <error>` lines `backup --now --wait` prints to stderr, or with `archon-search jobs status <job_id>` passing the same `--api-url`/`--api-key` (job IDs are printed when the jobs are queued).

**Announced in**: this release.

---

### [next release] — MCP `search_with_context`: `context_window` must be in `[0, [search].context_window_max]` (default 10); `GET /status` `search` gains `context_window_max` (2026-10-17)

**Surface**: the MCP tool `search_with_context` → its `context_window` argument; the new config key `[search].context_window_max`; `GET /status` → `search` (`SearchStatusDetail`).

**The tool's input schema keeps `context_window` as `int`, default `1`, with no `minimum` / `maximum`; only its `description` now states the `[0, [search].context_window_max]` bound. In `GET /openapi.json`, `SearchStatusDetail` gains the required integer `context_window_max` (additive; the tool itself has no REST counterpart).** **Annotated (2026-11-08)**: REST now has `POST /search-with-context`; its `context_window` takes the same `[0, [search].context_window_max]` bound from the same service, answering `422` outside it.

**What changed:**

- Any `context_window` integer was accepted. A large value made the server build up to `2 * context_window` neighbour chunk ids per hit and query them all at once — an unbounded memory allocation and an equally oversized database query (the lower side is clamped at chunk `0`, so `10**9` still meant at least `10**9` ids); a negative value silently returned empty `context_before` / `context_after`. A value outside `[0, context_window_max]` now returns `{"error": "context_window must be in [0, N]; got M", "code": "validation_error"}` before any search runs, where `N` is the configured bound. `0` stays valid and returns no neighbours.
- The bound is the operator setting `[search].context_window_max` (integer, default `10`, must be `>= 1` so the tool's default window of `1` stays valid; a value below `1`, a boolean, a fractional or a non-numeric value is a `ConfigError` at load time).
- `GET /status` → `search` reports the live value as `context_window_max`, next to `max_fanout` and `top_k_max`.

**Migration**: clients passing `context_window` above the bound (`10` unless the operator set `[search].context_window_max`) must lower it, or the operator must raise the setting; clients passing a negative value must pass `0` for the same empty-context result. Clients with strict `StatusResponse` type stubs add `context_window_max: int` to `search`. Nothing else is needed.

**Announced in**: this release.

---

### [next release] — config: number keys reject booleans, `inf`/`nan` and fractional integers; `[database].validation_timeout_seconds` is a float (2026-10-17)

**Surface**: `archon-search.toml` loading (`load_config`, server startup, every CLI command that reads the config).

**What changed:**

- **A TOML boolean in a float key is a `ConfigError` at load time** (`Expected float for '<key>', got bool`). Before, `float(True)` silently became `1.0` for `[database].language_detection_confidence_threshold`, `[search].fanout_timeout_seconds`, `[routing].routing_confidence_threshold`, `[routing].routing_description_weight`, `[hyde].timeout_seconds`, `[rag_fusion].timeout_seconds` and `[graph].extraction_timeout_seconds`. `false` (`0.0`) loaded silently only for the two `[routing]` keys, whose range is `[0.0, 1.0]`; the other five already failed their range check with `0.0`. The `[graph]` keys `leiden_resolution`, `ppr_damping`, `synonym_threshold`, `ner_confidence` and `relation_confidence` already rejected booleans and are unchanged.
- **`inf`, `-inf` and `nan` in any float key are a `ConfigError`** (`Expected finite float for '<key>', got inf`), including the quoted string forms (`"inf"`). Before, a key whose only check was `> 0` loaded them — `inf` as a timeout (`fanout_timeout_seconds`, `[hyde]`/`[rag_fusion]`/`[graph]` timeouts) or `leiden_resolution`, and `nan` there too, since `nan <= 0` is false. A TOML integer too large for a float is also a `ConfigError` (`Expected finite float for '<key>', got an int beyond float range`) instead of an uncaught `OverflowError`.
- **A TOML boolean in a lenient integer key is a `ConfigError`** (`Expected integer for '<key>', got bool`). The lenient integer keys are the ones loaded through `_coerce_int`: `[server].port`; `[database]` `chunk_size`, `top_k_retrieve`, `top_k_return`, `centroid_recompute_threshold`, `embedder_cache_size`; `[search]` `max_fanout`, `fanout_leg_trim`, `top_k_max`; `[routing].routing_shortlist_size`; `[logging].backup_count`; `[telemetry].retention_days`; `[hyde].max_requests_per_minute`; `[rag_fusion]` `max_requests_per_minute`, `num_queries`; `[jobs]` `max_concurrent_bulk`, `checkpoint_interval`; `[backup]` `interval_hours`, `keep`; `[maintenance]` `interval_hours`, `retry_max_attempts`, `retry_max_age_hours`; `[auth].rotate_grace_seconds`; `[graph]` `extraction_rate_limit_rpm`, `extraction_token_budget`. Before, `int(True)` loaded every one of them as `1`. `false` (`0`) loaded silently only for the keys whose range admits `0` — `[logging].backup_count`, `[backup].interval_hours`, `[backup].keep`, `[maintenance].interval_hours`, `[maintenance].retry_max_age_hours` and `[auth].rotate_grace_seconds`; the others already failed their `> 0` / `>= 1` range check with `0`.
- **A fractional value in a lenient integer key is a `ConfigError`** (`Expected integer for '<key>', got Float`) instead of being truncated — `top_k_return = 5.9` used to load as `5`. `inf` there is the same `ConfigError` instead of an uncaught `OverflowError`; `nan` already raised that exact `ConfigError` and is unchanged. Integral floats such as `5.0` and numeric strings such as `"5"` still load as `5` in these keys.
- **The strict integer keys are unchanged.** `[ingest].max_file_mb`, `[ingest].max_tasks_per_child`, `[graph].backend_threshold_edges`, the `[graph]` keys `max_community_size`, `community_summary_chunks`, `max_global_candidates`, `max_inspection_nodes`, `max_inspection_edges`, `ppr_top_entities`, `naive_max_expansion_terms`, and `[openai_shim].top_k` already required a TOML integer: any boolean, float (`5.0` included) or string was, and still is, a `ConfigError`.
- **`[database].validation_timeout_seconds` is now a float** (`SearchConfig.validation_timeout_seconds: float = 60.0`). Fractional values such as `1.5` are honoured instead of being truncated by `int()`. `true`, which `int(True)` previously turned into a 1-second timeout, and `false`, which previously loaded as `0` and then warned and fell back to `60`, are now a `ConfigError`. `inf` (formerly an uncaught `OverflowError`) and `nan` are a `ConfigError` too; values `<= 0` still warn and fall back to `60.0`. The timeout warning in `provider_warnings` still reads `validation timed out after 60s` for whole-second values (`1.5` renders `1.5s`).

**Migration**: replace any `true`/`false` in a number key with a number (`true` was equivalent to `1`), replace `inf`/`nan` with a finite value, and write integer keys as whole numbers. Library callers reading `SearchConfig.validation_timeout_seconds` receive a `float`; an integer in the TOML file still loads (as `30.0` for `30`).

**Announced in**: this release.

---

### [next release] — Default config path follows `ARCHON_SEARCH_DATA_DIR`; `serve` no longer warns about an unset `ARCHON_SEARCH_CONFIG` (2026-10-17)

**What changed:** With `ARCHON_SEARCH_CONFIG` unset, the default config (`config.get_default_config_path()`, via `paths.get_data_dir()`) is now `<data-dir>/archon-search.toml` instead of always `~/.archon-search/archon-search.toml`, so it follows `ARCHON_SEARCH_DATA_DIR`; with the default data dir the path is unchanged. In the Docker image (`ARCHON_SEARCH_DATA_DIR=/data`, `HOME=/data`, no `ARCHON_SEARCH_CONFIG`) it moves from `/data/.archon-search/archon-search.toml` to `/data/archon-search.toml`. Without `--config`, the plist/unit written by `install` / `wizard` already pointed at `<data-dir>/archon-search.toml` while the wizard wrote its config to `~/.archon-search/archon-search.toml`; both now use the same default, and the plist/unit also honours an `ARCHON_SEARCH_CONFIG` set at install time (`platform/macos.py`, `platform/linux.py`). `archon-search serve` no longer logs the `ARCHON_SEARCH_DATA_DIR is set but ARCHON_SEARCH_CONFIG is not` warning.

**Affected commands:** every command that resolves the default config without `--config` — `serve`, `start`, `config show/get/set`, `wizard`, `install`, `uninstall --delete-db` — and the server's own config writes (`collection add/remove`). An invalid `ARCHON_SEARCH_DATA_DIR` (empty, relative) now fails default config path resolution with `ConfigError`: each of these commands prints `Error: ...` and exits `1`. `serve` and `start` already did (via `load_config`); `config` (which silently used `~/.archon-search/archon-search.toml`), `wizard`, `install` and `uninstall --delete-db` (which failed with a traceback) now exit cleanly, and `uninstall --delete-db` exits before stopping or unregistering the service.

**Legacy warning:** with `ARCHON_SEARCH_CONFIG` unset and no `--config`, `serve`, `config show/get/set`, `wizard`, `install` and `uninstall --delete-db` log a WARNING when `<data-dir>/archon-search.toml` does not exist but a legacy `~/.archon-search/archon-search.toml` does, telling you to move it into the data dir or set `ARCHON_SEARCH_CONFIG`. `serve` emits it once logging is configured, so it lands in the configured `[logging]` destination and format (the log file, or stderr in container mode).

**Migration** — installs with a custom `ARCHON_SEARCH_DATA_DIR`, no `ARCHON_SEARCH_CONFIG`, and a config at `~/.archon-search/archon-search.toml` (including Docker containers whose config sits at `/data/.archon-search/archon-search.toml`); default-data-dir installs need no change:

1. Before re-running `wizard` or `install`, move the file to `<data-dir>/archon-search.toml` (`/data/archon-search.toml` in Docker), or set `ARCHON_SEARCH_CONFIG` to its current path. Otherwise the server starts with built-in defaults and its collections are no longer configured, `config set` starts a new file in the data dir, `wizard` writes a fresh default config to `<data-dir>/archon-search.toml` that the legacy file's settings never reach, and `install` exits 1 with `No configuration found at <path>`.
2. Managed services keep the explicit `ARCHON_SEARCH_CONFIG` baked into their plist/unit until re-installed.
3. Drop any log alert keyed on the removed `serve` warning.

**Announced in**: this release.

---

### [next release] — Linux systemd unit: `EnvironmentFile=` follows `ARCHON_SEARCH_DATA_DIR` (2026-10-17)

**Surface**: the systemd user unit `archon-search install` writes on Linux (`~/.config/systemd/user/archon-search.service`) → `EnvironmentFile=`.

**What changed:** The unit loaded `EnvironmentFile=-%h/.archon-search/.secrets.env` regardless of `ARCHON_SEARCH_DATA_DIR`, while the wizard creates the file under the data dir — so with a custom data dir the service never saw the provider keys added there. The unit now loads `EnvironmentFile=-<data-dir>/.secrets.env` (`archon_search/platform/linux.py`, via `platform.service.get_secrets_env_file()`), the same file the wizard creates and the macOS launchd wrapper sources. Only Linux installs with a custom `ARCHON_SEARCH_DATA_DIR` are affected; with the default data dir the path is unchanged.

**Migration**: Linux installs with a custom `ARCHON_SEARCH_DATA_DIR` whose keys sit in `~/.archon-search/.secrets.env`: move those keys into `<data-dir>/.secrets.env`, then re-run `archon-search install` with the same `ARCHON_SEARCH_DATA_DIR`, passing `--config <path-to-your-archon-search.toml>` unless the config lives at `<data-dir>/archon-search.toml`, to regenerate the unit. Without `--config`, `install` points the unit at the default config path: `ARCHON_SEARCH_CONFIG` if set, else `<data-dir>/archon-search.toml` (see the default-config-path entry above). Default-data-dir installs: no change.

**Announced in**: this release.

---

### [next release] — S631: `GET /ready` stays `503` while the background model validation is pending (2026-10-12)

**Surface**: `GET /ready` → `ready` and the HTTP status.

**What changed:** `/ready` gated on storage, model warm-up and the startup sync only, so once warm-up finished it answered `200 {"ready": true, "checks": {"models": "pending", ...}}` while the separate background model validation (`app.py` `_run_model_validation`) was still running — reporting ready while its own models check was pending (S631). This reverses the D6 entry below, which promised `ready` would **not** be gated on `checks.models` so that load balancers keying on `ready` would be unaffected — they now are, while `checks.models` is `"pending"`. `ready` now gates on `checks.models != "pending"`, which covers both a running warm-up and an unfinished validation: `/ready` answers `503` with `checks.models: "pending"` until both finish, then `200`. A failed warm-up is the exception: it reports `checks.models: "fail"` at once, which ends the models gate even before validation finishes. The validation starts alongside warm-up and never raises; it runs its startup probes first — the llama-server reachability probe (5 s, only when `llama_cpp` is configured), the graph NER importability check (only when `[graph].enabled`), and the graph extraction-model probe (at most min(`[graph].extraction_timeout_seconds`, 75 s), only when configured — `[graph].enabled`, `[graph].extraction_model` set, a `[graph].provider` whose shared client can be built (`anthropic`, `openai` and `ollama` need their package installed, otherwise the probe is skipped; `claude_cli` only needs the `claude` program on `PATH`) and, for `llama_cpp`, a reachable llama-server) — then the embedder/reranker probe, bounded by `[database].validation_timeout_seconds` (default 60 s). A timeout of that last probe yields `checks.models: "fail"` with both models reported not ok (only the reranker when its split-provider re-check, under `reranker_providers`, is what overran). `"warn"` and `"fail"` are unchanged: informational only, they do not gate `ready`.

**Migration**: probes that gate on `/ready` (Kubernetes readiness, Docker `HEALTHCHECK`, load balancers) may see `503` after warm-up until validation finishes. Validation starts with warm-up and takes up to its startup probes (5 s llama-server reachability, the graph NER importability check, up to 75 s extraction-model, each only when configured) plus `validation_timeout_seconds`; allow that in the startup grace period. Lowering `validation_timeout_seconds` shortens only the last part, and a validation that times out reports `checks.models: "fail"`, which trips a `models = "fail"` alert. Use `GET /health` for liveness.

**Announced in**: this release.

---

### [next release] — `GET /status`: `model_validation` is always an object, never `null` while validation is pending (2026-10-12)

**Surface**: `GET /status` → `model_validation` (`StatusResponse`, `ModelValidationStatus`); CLI `archon-search maintenance status` (text and `--json` output).

**What changed:** While the background model-validation task is still running, `model_validation` was `null`. It is now the documented sub-object with every probe field unknown: `{"embedder_ok": null, "reranker_ok": null, "llama_cpp_ok": null, "provider_warnings": [], "validated_at": null}` (`archon_search/server/routes_status.py`, `_build_model_validation_status`; S488), matching `Documentation/OperatorGuide/20_monitoring_and_alerts.md` ("unknown is distinct from failed"). The OpenAPI schema is unchanged (`ModelValidationStatus | null`, kept nullable like the sibling `search` sub-object); only the emitted value changed. Completed results are emitted exactly as before. CLI side effect: `archon-search maintenance status` now prints the "Model validation" block with `pending` values while validation runs (it was omitted), and `archon-search maintenance status --json` includes `model_validation` (`archon_search/cli/maintenance_cmd.py`).

**Migration**: clients that treated `model_validation == null` as "pending" must check `model_validation.validated_at == null` instead. A poll loop that waits for `model_validation` to become non-null now exits immediately on the pending object; wait for `validated_at` to become non-null.

**Announced in**: this release.

---

### [next release] — export/import: failed jobs, the import route's `invalid_manifest` detail and MCP `import_collection` errors report fixed text, not exception text; an import reaches `DONE` only after warming its embedder (2026-10-12, S288 (import))

**Surface**: `GET /jobs/{id}` / `GET /jobs` → `error` and terminal timing of export and import jobs (`POST /collections/{name}/export`, `POST /collections/{name}/import`, `archon-search export|import --wait`, the MCP `export_collection` / `import_collection` tools); the `422` `detail` of `POST /collections/{name}/import`; the `error` text of the MCP `import_collection` tool.

**Behaviour-only change — no schema field was added, removed or retyped, so `GET /openapi.json` needs no regeneration.**

**What changed:**

- **Unexpected failure** (a store, filesystem or other internal error) of a running export or import job: `error` is now the fixed `"export failed; see the server log for details"` / `"import failed; see the server log for details"` instead of the exception's own text, which could embed server paths and library internals. The original exception is logged server-side.
- **Import refusals** keep a specific `error`, now built only from archon-search's own wording, line numbers and field names — never a library's exception text. Archive-supplied values (model name, `schema_version`) are quoted truncated to 80 characters, here and in the import route's and MCP tool's mismatch messages. Changed wording:
  - a non-JSON line in `documents.jsonl`: `Corrupt line N: <JSON parser message>` → `Corrupt line N: not valid UTF-8 JSON`;
  - a corrupt vector: `corrupt doc (vector): <decoder message>` → `corrupt doc (vector) at line N: missing or not base64-encoded float32`;
  - a malformed document: `malformed doc: <exception message>` → `malformed doc at line N: a required field is missing or has the wrong type`;
  - a `documents.jsonl` line that is valid JSON but not an object (an array, a number, a string): `corrupt doc (vector): <exception message>` → `Corrupt line N: not a JSON object`;
  - a manifest that is not UTF-8 JSON: the JSON parser's or UTF-8 decoder's message → `manifest.json is not valid UTF-8 JSON`;
  - a manifest that is not a JSON object: `… got <class 'list'>` → `… got list`;
  - unchanged in the job `error`: the schema-version and embedding-model mismatch messages (apart from the truncation), `collection '<name>' already exists; use force_overwrite=true to overwrite`, `manifest.json is missing required keys: …`, the `unsafe_tar_member` reason code, and `service unavailable: embedding model still loading`.
- **Unparseable `documents.jsonl` line** — not UTF-8, or JSON the parser rejects for an integer over Python's 4300-digit limit or for nesting past its recursion limit: with `on_error="skip"` it is now skipped and counted in `skipped` like a non-JSON line; with `on_error="fail"` it fails with `Corrupt line N: not valid UTF-8 JSON`. Before, either mode failed the job with the decoder's or parser's message (`maximum recursion depth exceeded …` for deep nesting).
- **Unparseable manifest** (the same oversized-integer and deep-nesting cases): now the `manifest.json is not valid UTF-8 JSON` refusal everywhere. Before, an oversized integer reported the parser's message, and deep nesting escaped the handlers — a `500` from `POST /collections/{name}/import`, an unhandled error from the MCP tool.
- **`POST /collections/{name}/import` → `422` `invalid_manifest`**: `detail` is the refusal message above (e.g. `manifest.json is not valid UTF-8 JSON` instead of the JSON parser's message), or the fixed `manifest.json could not be read` for any other manifest read failure.
- **MCP `import_collection`**: an archive that cannot be opened now returns `archive could not be opened: invalid or corrupt tar.gz` (the REST route's existing detail) instead of `invalid archive: <tarfile/gzip message>`; a manifest failure stays `invalid manifest: <message>`, where `<message>` is the refusal message above or `manifest.json could not be read`, never a library's text. The mismatch errors now read exactly like the REST route's `detail`: `embedding_model_mismatch` changed from `embedding model mismatch: archive has '<model>', server is configured with '<model>'` to `archive uses model '<model>'; server is configured with '<model>'`, and `schema_version_mismatch` now ends `use ignore_schema_version=true to bypass` instead of `…=True…`.
- **Import `DONE` timing**: an import job now reaches `DONE` only after warming the embedder serving the imported collection plus the reranker (best-effort, bounded; the job never fails because of it), so the first single-collection search after `import --wait` runs the full hybrid ranking instead of silently falling back to FTS-only. On a server whose models are still building, the import's `DONE` therefore arrives later and its bulk-job slot is held for that time. A `DELETE /jobs/{id}` landing during that warm-up ends the job `CANCELLED` — but every document is already written, so the imported collection stays (as for an ingest cancelled during its warm-up), and importing the archive again needs `force_overwrite=true`, else `409` `collection_exists`. A server shutdown during the warm-up leaves the job to crash recovery, which marks it `FAILED` (`process_restart`) and `POST /jobs/{id}/resume` can continue it, unchanged.

A job the scheduler fails to start still reported `dispatch_failed: <exception text>` (unchanged) as of this entry. Superseded by "[next release] — MCP tool errors, background-job `error` and maintenance `last_error` report fixed text, not exception text (2026-10-17)" above: it now reports `dispatch_failed; see the server log for details`.

**Migration**: clients that parsed an unexpected export/import failure's `error`, the changed refusal messages listed above, the import route's `invalid_manifest` `detail`, or the MCP `invalid archive: …` and mismatch texts must match the new fixed wording; the cause of an unexpected failure is in the server log. Nothing else is needed.

**Announced in**: this release.

---

### [next release] — Docker `:gpu` image: CUDA 13 base, NVIDIA driver ≥ 580 required; no system CUDA 12.1 / cuDNN 8 libraries (2026-10-10)

**Surface**: the `ghcr.io/user538295/archon-search:gpu` and `:<version>-gpu` images — host driver requirement under `docker run --gpus`, and the base image that images built `FROM` them inherit.

**What changed:** The base moves from `nvidia/cuda:12.1.1-cudnn8-runtime-ubuntu22.04` to `nvidia/cuda:13.0.3-base-ubuntu22.04` (`Dockerfile`, `.github/workflows/archon-search-release.yml`). The image now installs `onnxruntime-gpu[cuda,cudnn]>=1.27` and takes the CUDA 13 / cuDNN 9 libraries from the pip `nvidia-*` wheels it shares with PyPI's CUDA 13 torch; the old base could not load the CUDA provider of the CUDA 13 `onnxruntime-gpu` it installed, so embedding and reranking ran on CPU. The entrypoint no longer installs the CPU `onnxruntime` into `/pip-packages`, where it shadowed `onnxruntime-gpu`; it logs `Leaving out onnxruntime==<resolved version>: the image's onnxruntime-gpu <image version> replaces it (same onnxruntime import package).` instead, and does not re-check the extras' requirements on `onnxruntime` against the GPU build.

- **Driver**: CUDA 13.x needs NVIDIA driver 580 or later ([CUDA 13.0 release notes](https://docs.nvidia.com/cuda/archive/13.0.0/cuda-toolkit-release-notes/index.html), Table 2). The image sets `NVIDIA_REQUIRE_CUDA=cuda>=13.0 …` (was `cuda>=12.1 …`; both read with `docker image inspect` from the images built on 2026-10-10, `Config.Env`), so with `--gpus` on an older driver the NVIDIA Container Toolkit refuses to start the container: `nvidia-container-cli: requirement error: unsatisfied condition: cuda>=13.0, please update your driver to a newer version, or use an earlier cuda container` (message format: [nvidia-container-toolkit#940](https://github.com/NVIDIA/nvidia-container-toolkit/issues/940)). The variable still admits data-center and professional brands (not GeForce or Titan) on the 535, 550, 565, 570 and 575 branches for CUDA forward compatibility (same `docker image inspect` output); that path is untested. Containers run without `--gpus` start as before and run on CPU.
- **Derived images**: the image no longer contains system CUDA 12.1 or cuDNN 8 libraries (`libcudnn8`); the base ships only the CUDA 13 runtime, and cuDNN 9 / cuBLAS 13 come from Python wheels under `dist-packages/nvidia/*/lib`, registered in `/etc/ld.so.conf.d/archon-search-cuda-wheels.conf`.

**Migration**: before pulling the new `:gpu` image, upgrade the host NVIDIA driver to 580 or later (check with `nvidia-smi`), or pin the last earlier `:<version>-gpu` tag. Keep the `/pip-packages` volume: the changed package list invalidates its stamp, so the first start reinstalls the extras and replaces its content, no manual step needed. An image built `FROM` `:gpu` that needs CUDA 12 or cuDNN 8 must bring its own, or build from the earlier base. Details: `Documentation/UserManual/140_running_with_docker.md` → "Running the GPU image". Real-GPU inference with the new image is not yet verified; the opt-in `tests/test_docker_gpu_image.py` tests check library resolution without a GPU.

**Announced in**: this release.

---

### [next release] — wizard: NVIDIA hosts write CUDA only after a CUDA load test passes; no `+cu126` torch swap when it does (2026-10-10)

**Surface**: `archon-search wizard` → `[database].providers` / `reranker_providers` in `~/.archon-search/archon-search.toml`, its stdout and summary, and the Linux x86_64 PyTorch reinstall.

**What changed:** On an NVIDIA host where you accept CUDA, the wizard now loads the embedder and reranker under `CUDAExecutionProvider` before writing it, the check Apple Silicon runs for CoreML (`archon_search/install/installer.py`, `_probe_and_configure_cuda`; ADR 16). It previously wrote `providers = ["CUDAExecutionProvider"]` unchecked.

- **Check fails** — every install where `onnxruntime-gpu` has not replaced the stock `onnxruntime`, which has no CUDA provider: the wizard writes `providers = []` instead of `["CUDAExecutionProvider"]`, the summary's `Providers:` reads `(CPU default)` instead of `CUDA`, and stdout carries a four-line block starting `Warning: CUDA validation failed — falling back to CPU.` On Linux x86_64 the `+cu126` torch/torchvision reinstall still runs.
- **Check passes** (`onnxruntime-gpu` installed): the wizard writes `providers = ["CUDAExecutionProvider"]`, removes `[database].reranker_providers`, and no longer reinstalls torch as `+cu126` on Linux x86_64; it prints `Keeping the installed PyTorch build: onnxruntime-gpu shares its CUDA libraries, which the CUDA 12.6 PyTorch build would replace.`
- `--dry-run` is unchanged: it narrates the CUDA write and the torch reinstall and runs no check.
- When the wizard adds an extra to a `uv tool` install whose receipt records `excludes`, it now keeps them (`--excludes -` with the names on stdin) instead of falling back to `uv pip install`.

**Migration**: embedding and reranking ran on CPU on these hosts before too, so nothing stops working. Scripts or checks that expect `["CUDAExecutionProvider"]` in a wizard-written config on NVIDIA must accept `[]`, or the host must first get `onnxruntime-gpu`: follow `Documentation/UserManual/10_installation.md` → "NVIDIA GPU: run embedding and reranking on CUDA", then re-run `archon-search wizard` and accept CUDA. An existing config keeps its CUDA entry until the wizard is re-run. If you relied on the wizard's `+cu126` torch alongside `onnxruntime-gpu`, use the CUDA 13 torch the guide installs (`--torch-backend cu130`).

**Announced in**: this release.

---

### [next release] — `/mcp`: idle Streamable HTTP sessions expire after 30 minutes (`404`); at most 10 000 concurrent sessions (`503`) (2026-10-10)

**Surface**: the MCP endpoint `/mcp` — Streamable HTTP session lifetime (`Mcp-Session-Id`) and its HTTP status codes.

**What changed:** `pyproject.toml` now requires `mcp>=1.30.0` (the MCP SDK that `fastmcp` serves `/mcp` with), to fix a per-request stream leak (`Documentation/Architecture/530_technical_debt_refactoring_roadmap.md` → DEP-2). mcp 1.30.0 changes the `session_idle_timeout` default from `None` (no expiry) to 1800 s and adds a `max_sessions` parameter defaulting to 10 000 ([python-sdk#3426](https://github.com/modelcontextprotocol/python-sdk/pull/3426)). `fastmcp` does not pass either setting through — neither 3.4.5 (the version `uv.lock` pins) nor 3.4.8 (the latest) accepts them in `FastMCPStreamableHTTPSessionManager.__init__` or passes them where `fastmcp/server/http.py` constructs it — so archon runs with these defaults and cannot change them: (1) a stateful session with no request in flight and no open GET stream for 30 minutes is closed — the next request carrying its `Mcp-Session-Id` gets `404`; before, a session lived until the client sent `DELETE` or the server stopped. (2) While 10 000 sessions are open, a request that would open another gets `503`; existing sessions are unaffected. Installs from PyPI (`pip install archon-search`, `uv tool install`, the Dockerfile's `pip install .`) have resolved mcp 1.30.0 since its release on 2026-09-07; this release makes it the minimum, so the behaviour is certain on every install path, and only `uv sync` checkouts change now (from the locked 1.29.0 to 1.30.0).

**Migration**: a client that keeps an `Mcp-Session-Id` across idle periods longer than 30 minutes must treat `404` on that session as "initialize a new session and retry", as the MCP Streamable HTTP spec requires. Clients that keep the GET stream open (the MCP SDK clients do) are not affected. Treat `503` from `/mcp` as retryable with backoff. No config or data migration is required.

**Announced in**: this release.

---

### [next release] — wizard: fresh-install config files omit never-answered keys; HyDE/RAG Fusion `enabled` written only when answered (2026-10-09)

**Surface**: `archon-search wizard` → the generated `~/.archon-search/archon-search.toml` (fresh install, and `--force --delete-db`).

**What changed:** A fresh install no longer seeds the file with every default. With no optional answers it holds only `[server].host = "127.0.0.1"` (kept so `archon-search serve`, whose host default is `0.0.0.0`, stays on loopback; `--host` overrides it), the profile's `[database]` keys (`embedding_model`, `reranker_model`, `chunk_size`, `profile`, `multilingual`) and `[database].providers` when the GPU step writes it (a detected GPU, or `--disable-gpu`/a declined GPU prompt, which write `[]`). These keys are no longer written unless answered by a flag: `[server].port`, `[database].db_path`, `[database].auto_reindex_on_chunk_size_change`, `[routing].routing_shortlist_size`, `[routing].routing_confidence_threshold`, `[collections].collections`, `[collections].pinned_collections`, `[logging].level`, `[logging].log_file`, `[logging].backup_count`; no empty section headers (e.g. `[telemetry]`) are written either. `--force --delete-db` without an existing config writes the same minimal file; with one, it empties `collections`/`pinned_collections` only where present instead of adding an empty `[collections]` table. `[hyde].enabled` and `[rag_fusion].enabled` are now written only when answered — the interactive prompt writes both (`true` or `false`), `--enable-hyde` writes only `[hyde].enabled = true` and no longer writes `[rag_fusion].enabled = false` (and vice versa for `--enable-rag-fusion`), a non-interactive run without either flag writes neither, and a re-run that leaves them unanswered removes a previous `enabled` key instead of writing `false`. The effective configuration is unchanged (every omitted key resolves to its `SearchConfig` default, and HyDE/RAG Fusion stay disabled), and existing config files keep the keys they already have on a re-run. An absent `[hyde].enabled` or `[rag_fusion].enabled` means disabled (the default): `archon-search config get hyde.enabled` / `config get rag_fusion.enabled` print `False` and `archon-search config show` lists `enabled = false` for both (as it does for an absent `[telemetry].enabled`).

**Migration**: scripts that read or edit one of the omitted keys directly in the file must use `archon-search config get`/`config set` (or add the key themselves); `archon-search config show` still prints every key with its default filled in.

**Announced in**: this release.

---

### [next release] — S632: `/status` `warmup_result` reads `"failed"` and `/ready` `checks.models` `"fail"` when warm-up finishes with a model it could not load (2026-10-09)

**Surface**: `GET /status` → `warmup_result`; `GET /ready` → `checks.models`; the server log's warm-up lines.

**What changed:** The startup model warm-up logs and swallows a model it cannot load, so with an invalid `[database].embedding_model` or `reranker_model` — or, under `eager_load_embedders = true`, an unloadable per-collection `active_embedding_model` — it still finished as `warmup_result: "done"` and logged `INFO model warm-up complete (...)` (S632). It now checks each model's outcome once it finishes: any model that failed to load, or whose warm-up `embed()` raised, sets `warmup_result: "failed"`, which `/ready` reports as `checks.models: "fail"` even when `model_validation` is clean, and logs `WARNING model warm-up failed: <models>`, naming each failed model once. A model the embedder cache's LRU evicted *after* it warmed — `eager_load_embedders` selecting more distinct models than `embedder_cache_size` — is not a failure: warm-up still reports `"done"`, and the existing `eager_load_embedders: N distinct models exceed embedder_cache_size` WARNING flags the capacity problem. A warm-up that runs past `_WARMUP_TASK_TIMEOUT_SECONDS` (600 s) was already `"failed"`; its log line changes from `model warm-up failed: ` (empty reason) to `model warm-up failed: timed out after 600.0s`, with `; still cold: <models>` appended when any covered model is cold at that moment — a state probe, so on a full cache it can also name a model evicted after warming. The success line is now pluralized correctly: `model warm-up complete (1 embedding model + reranker)` (was `1 embedding models`). `ready` and the HTTP status are unchanged: this `"fail"` never gates readiness, so `/ready` still answers `200`.

**Migration**: alerting on `warmup_result == "failed"` or `checks.models == "fail"` can now fire on a deployment that previously reported healthy — fix or remove the model the WARNING names and restart. Log matchers keyed on the bare `model warm-up failed: ` timeout line must accept the `timed out after <N>s` reason and its optional `; still cold: <models>` suffix; matchers on `model warm-up complete (1 embedding models` must accept the singular `1 embedding model`.

**Announced in**: this release.

---

### [next release] — wizard: an embedder that cannot load now fails the install (exit 1); pre-warm failure prefix renamed (2026-10-09)

**Surface**: `archon-search wizard` exit code, stdout and stderr.

**What changed:** The wizard's model pre-warm only downloaded the embedder and reranker (fastembed `lazy_load=True`), so a model whose files downloaded but could not load passed it: the wizard exited `0` and started a service whose every ingest failed (S671). Pre-warm now also loads each model through the service's own backend, under the service's providers, and runs one inference (ADR 14). An embedder that fails to download or load exits `1`, does not start the service, and rolls the config back (a fresh install removes the config and `.bak` it wrote; a re-run restores the previous config from its `.bak`; a `--force --delete-db` reinstall keeps the new config). A reranker failure still only warns. In detail:

- **stderr prefix**: `Model download failed: <cause>` → `Model pre-warm failed: <cause>`.
- **Failure wording** names the phase: `Could not resolve or download the <role> model '<name>': <cause>` or `The <role> model '<name>' was downloaded but cannot be loaded: <cause>` (was `Failed to pre-warm embedder model '<name>': <cause>`, and `Failed to pre-warm reranker model '<name>': <cause> — the model will be downloaded on first search.` for the reranker). The timeout warning now reads `Model pre-warm timed out after <N>s with the embedder ready — skipping the <models>; …`, where `<models>` names only the models not yet started (`reranker model`, `graph NER model`, or `reranker and graph NER models`).
- **Progress label** (stdout): `[4/5] Downloading models...` → `[4/5] Downloading and loading models...`; with `--dry-run`, `[DRY RUN] Would download models (~<N> MB).` → `[DRY RUN] Would download and load models (~<N> MB).`.
- **Removed**: the post-download CoreML re-check and its `Warning: model validation failed under <provider> — the reranker will fall back to CPU.` line; pre-warm loads both models under the written providers instead.
- **A configured GPU provider the installed onnxruntime lacks loads on CPU, with a warning**: pre-warm and the service drop the provider and load both models on CPU (S635, ADR 15), so the install exits `0`, and the wizard's stderr carries one `configured ONNX providers not available: <provider> — loading models on CPUExecutionProvider instead …` warning; the service embeds on CPU where it previously failed every load (`Provider <provider> is not available`), and `GET /ready` reports `checks.models: "warn"`. The wizard itself no longer writes an unavailable CUDA provider: see the CUDA load-test entry above.
- **CoreML fallback writes CPU**: when both CoreML checks fail, the wizard now writes `[database].providers = []` instead of keeping a CoreML entry a previous run wrote.

**Migration**: scripts that match `Model download failed:` must match `Model pre-warm failed:`. A host whose onnxruntime lacks the configured GPU provider needs no action to install; to run on the GPU, replace `onnxruntime` with `onnxruntime-gpu` in the install's environment (NVIDIA, see `Documentation/UserManual/10_installation.md` → "NVIDIA GPU: run embedding and reranking on CUDA"), or re-run the wizard to write CPU and clear the `checks.models: "warn"`. No config or data migration is required.

**Announced in**: this release.

---

### [next release] — S293: the `documents` mode of `POST /ingest` now really ingests; `source_path` is validated, capped, and sandboxed (2026-09-14)

**Surface**: `POST /ingest` request body and `GET /jobs/{id}` result; `SearchPipeline.ingest_documents` (library); `IngestResult.code`.

**The same request now writes data where it wrote none.** `POST /ingest` with a `documents` payload previously reached a `hasattr(pipeline, "ingest_documents")` check that was always false: the route logged a warning, wrote nothing, and moved the job to `DONE`. The mode is now implemented. A client that has been sending `documents` and reading `202`/`DONE` as success was silently storing nothing and now stores chunks — re-check your collection sizes, your `max_file_mb`, and any de-duplication assumptions before upgrading. Consequently `GET /jobs/{id}` → `result.warnings` and `result.file_results` become non-empty for `documents` jobs, where they were always empty.

**Breaking for REST consumers** — three new rejections, all before the job is created:

1. **`documents[]` items are typed.** The field was `list[dict[str, Any]]` and accepted anything; it is now `list[IngestDocument]` with `text: str` and `source_path: str` both required. A missing, extra-typed, or wrongly-typed field returns `422`. `IngestDocument` is published in `GET /openapi.json`. This replaces a failure mode where a malformed item raised inside the job and the raw exception text was written to the job's `error` field.
2. **`documents[].source_path` gets the same path-safety rule as `body.path`.** It must be absolute, `..`-free, NUL-free and non-blank, or the route returns `400` with `detail = "documents[i].source_path is unsafe: <reason>"` naming the offending index. It is stored resolved, which is also what makes the document deletable: `doc_id` is `sha256(str(Path(source_path).resolve()))` — the single derivation shared with `ingest_file` and `delete_by_source_path`.
3. **`[ingest].max_file_mb` applies per inline document.** When `max_file_mb > 0`, a `documents[i].text` whose UTF-8 byte length exceeds the limit returns the same `413` (`{"detail": {"code": "file_too_large", "message": ...}}`) a single oversized file gets. Strictly greater-than, same as the file boundary. Unchanged at the default `max_file_mb = 0`.

**Behaviour changes with no new status code**:

- **No `.acl` sidecar is read for an inline document.** `source_path` names no file the client placed on the server, so probing `<source_path>.acl` would apply an unrelated file's ACL to the document and disclose whether an arbitrary server path exists. An inline document's ACL now comes from its front-matter `_acl` key or the collection default only. Path-mode ingest is unchanged.
- **The maintenance orphan sweep no longer deletes inline documents.** `MaintenanceLoop._run_orphan_cleanup` removes every chunk whose `source_path` is absent from disk, and `[maintenance].orphan_cleanup` defaults to `true` — so without this, the first `POST /maintenance/trigger` after an inline ingest destroyed it. Inline chunks are now marked in their `metadata` (key `_inline`) and skipped by the sweep. **The mark is per chunk and carries no schema change** (`STORE_SCHEMA_VERSION` is untouched, no migration to run); an absent key means disk-backed, which is correct for every row written before this release.

**Additive** (breaking only for strict-schema validators with `extra="forbid"`): `IngestResult.code` gains `"invalid_document"`, for an item missing `text` or `source_path`. Reachable only by direct callers of `SearchPipeline.ingest_documents` — over HTTP those items are rejected with `422`/`400`. Previously such items reported `"parse_error"`, which is now reserved for a genuine `ParseError` on a real document.

**Migration**: send `documents` items with both `text` and `source_path`; make `source_path` an absolute, `..`-free path (it still need not name a real file). Add `400`, `413` and `422` handling to any client that assumed `documents` requests always returned `202`. If you consume `IngestResult.code`, add `"invalid_document"` to your stub. No operator action and no data migration are required on upgrade.

**Announced in**: this release. No prior deprecation — the mode never worked, so there is no behaviour anyone could have depended on other than the silent no-op.

---

### [next release] — graph NER model unavailability no longer fails ingest; `provider_warnings` gains a graph-NER category (2026-08-19)

**Surface**: `POST /ingest` (and directory/MCP ingest); `GET /status` → `model_validation.provider_warnings`; `GET /ready` → `checks.models`.

**Behaviour change** (previously-failing ingests now succeed — non-breaking for well-behaved clients):
- With `[graph].enabled = true` and the `en_core_web_sm` spaCy model missing, `POST /ingest` (and directory/MCP ingest) previously returned `IngestResult.status = "error"` for every file that produced at least one plain-text chunk, with zero chunks persisted. It now returns `status = "ok"`: chunks embed and persist, code-symbol graph entities are unaffected, and prose entity extraction is skipped with a warning in `IngestResult.warnings`. Automation that branched on that `status == "error"` case for this specific cause must be aware the same input now succeeds.
- `provider_warnings` (`GET /status` → `model_validation`) can newly carry graph-NER entries when `[graph].enabled = true`: it reports either that the `[graph]` extra is missing (`gliner` is not importable) or that the probe could not determine it — it does **not** report the model checkpoint, which is fetched lazily on first ingest and degrades per-document on failure rather than surfacing here. On upgrade, any existing `[graph].enabled = true` deployment missing the `[graph]` extra gains one of these entries.
- A deployment missing the `[graph]` extra can flip `checks.models` (`GET /ready`) from `"ok"` to `"warn"` fleet-wide, purely from the upgrade — no config change on the operator's part. `provider_warnings` was already `list[str]` and `CheckStatus.WARN` already existed for `checks.models`, so this is not a schema break, but `Documentation/OperatorGuide/20_monitoring_and_alerts.md` documents alerting on exactly this field — operators with that alert wired up should expect new, non-search-affecting `"warn"` entries after upgrading and triage them separately from a GPU/provider misconfiguration (see that doc for the distinction).

**Breaking for REST/MCP consumers**: `GET /status` → `model_validation` **no longer carries `provider_notes`**. The field was `list[str]` and its only producer was the prose extractor's permanent, unactionable English-only disclosure, which disappears with the engine that caused it — the pinned multilingual GLiNER checkpoint has no corpus-language limitation to disclose. A permanently-empty wire field is dead surface, so it is removed rather than kept empty, and **nothing replaces it**: there is deliberately no successor channel for permanent, unactionable notes (`Documentation/ADRs/12_local_prose_relations_enrichment_narrowed.md` records that absence so a later reader restores it deliberately or not at all). `provider_warnings` is unchanged in shape and stays actionable-strings-only, because `GET /ready` → `checks.models` is graded on it. **Migration**: tolerant JSON consumers are unaffected. Strict-schema validators (`extra="forbid"`) that enumerate `ModelValidationStatus` fields must drop `provider_notes` from their stubs; regenerate from `GET /openapi.json`. MCP is unaffected — `provider_notes` was never exposed on any tool schema.

**Breaking for library embedders**: `archon_search.pipeline.create_pipeline()` — public API, also re-exported at `archon_search.install.create_pipeline` — now raises `ConfigError` at construction time when `[graph].enabled = true` and `gliner` — the prose extraction engine, checked with `importlib.util.find_spec` — is not importable, before it builds the store, embedder or reranker. It previously constructed successfully and failed per-ingest. The server was already guarded this way (`create_app` → `_check_graph_deps`); this closes the same hole for direct callers. **Migration for this case**: install the extra (`pip install 'archon-search[graph]'`) or set `[graph].enabled = false`.

**Migration** (REST/MCP consumers): the only wire-schema change is the `provider_notes` removal described above — drop it from any strict stub. Beyond that no action is required: no other field was added, removed or retyped, and no HTTP status code changed. Operators alerting on non-empty `provider_warnings` or `checks.models != "ok"` should update their runbook to distinguish the new graph-NER cause (fix: `pip install 'archon-search[graph]'`, or re-run `archon-search wizard`) from a GPU/provider probe failure; see `Documentation/OperatorGuide/60_graph_operations.md` and `20_monitoring_and_alerts.md`.

**Post-upgrade cleanup order (operators with `[graph].enabled = true`)**: the new engine emits a different distribution of `entity_type` values, and an entity's type is part of its node key — so a re-typed entity re-keys to a new node while the old one remains. The graph write path is a pure upsert and never deletes, so **re-ingest alone does not clean up**. Run all three, in this order:

1. **Re-ingest** every collection whose graph you want rebuilt (`POST /ingest`, `archon-search ingest`, or `POST /sync`). This writes the new nodes and edges; the stale ones are still there.
2. **Trigger the maintenance pass** (`POST /maintenance/trigger`, or `archon-search maintenance run`). Its graph GC sweep is what actually deletes the orphaned nodes and their unsupported edges.
3. **Rebuild communities** (`archon-search graph build-communities <collection>`), because community membership computed over the pre-sweep graph is stale once step 2 removes nodes.

**Two settings gate this silently, and neither reports an error if it is off**: `[maintenance].graph_gc` must be `true` or step 2's GC sweep never runs at all, and `[graph].gc_rebuild_communities` must be `true` for step 3 to happen automatically after the sweep (leave it `false` and you must run `graph build-communities` by hand). Both default to `true` (`MaintenanceConfig.graph_gc`, `GraphConfig.gc_rebuild_communities` in `config.py`). Check both before concluding the cleanup worked.

---

### [next release] — the startup collection sync is suppressed after an unclean, mid-ingest death; `StartupSyncResult` gains `"suppressed"` and `/ready` `checks.sync` gains `"warn"` (2026-08-19)

**What changed:** The lifespan previously created its background startup sync unconditionally whenever any collection was configured. It now consults the job store first: when loading `~/.archon-search/archon-search-jobs.json` rewrote an **ingest-family** job (`job_type` `ingest` or `sync`) to `FAILED` with `error="process_restart"` — i.e. the previous process died mid-ingest — no sync task is created. The lifespan logs `"startup sync SUPPRESSED for N collection(s): …"` at WARNING with the manual resume path, leaves `app.state._startup_sync_task` at `None`, and sets `app.state.sync_result` to the new `StartupSyncResult` member `"suppressed"`, which `GET /status` surfaces in `sync_result`. One marker is enough — there is no two-strike rule — and there is no config opt-out.

**The startup sync is now job-backed.** `_run_startup_sync` opens a `SyncJob` (namespace `default`, `source: "user"`, `kind: "sync"`) before it runs and drives it to `DONE` / `FAILED` on every exit path (`CANCELLED` when server shutdown cancels it). This is what makes the guard self-arming: `collection_sync.sync()` writes no job row of its own, so a process killed *during the unattended startup sync* previously left no marker and the next boot re-entered the identical workload — the guard would only ever have broken a loop whose first iteration was a client-submitted ingest. Consequence on the wire: `GET /jobs` (and `archon-search jobs list`) now shows one server-created sync job on every boot where the startup sync actually runs — not on a boot where the crash-loop guard suppresses it (no task is created in that case, so no `SyncJob` is written). A job-store write failure there logs a WARNING and the sync runs unmarked; it never fails startup.

Making the startup sync job-backed also exposed a pre-existing gap in the `GET /jobs?kind=` filter: `kind=sync` was missing from the server's kind→type map, so `GET /jobs?kind=sync` silently returned zero rows regardless of how many sync jobs existed. This is now fixed — `?kind=sync` returns sync jobs like every other `kind` value. Automation that filtered on `kind=sync` and treated the empty result as "no sync jobs" must be aware the query now returns real data.

This is degraded-but-ready, not an outage: no task exists, so `_startup_sync_pending()` is false and `GET /ready` answers `200`. `checks.sync` reads the new `"warn"` value in this state (`CheckStatus.WARN` was already part of the `checks` enum, used by `checks.models`) — informational only, it does not gate `ready` or the HTTP status, exactly like `checks.sync: "fail"`. Searches are served immediately; the index is simply not refreshed from disk until an operator runs `POST /sync` or `archon-search sync`. A run of that sync which completes with no exception and no per-collection errors moves `sync_result` to `"done"` from `"suppressed"` **or** `"failed"`, and clears `app.state._startup_sync_failed` (so `checks.sync` reads `"ok"` again) in the same step — the two are always cleared together, never one without the other, or `GET /ready` and `GET /status` would contradict each other. No other `POST /sync` outcome writes either field.

**Suppression is sticky — it survives a process restart, not just one boot.** A fresh process-restart marker (a `RUNNING`/`CANCELLING` job rewritten to `FAILED`/`"process_restart"` on load) only exists for exactly one boot: by the boot after that, the row is already terminal and says nothing. Without persisting the decision, a supervisor that restarts more than once (launchd `KeepAlive`, systemd `Restart=`) would see the guard suppress once and then re-arm the identical crash loop on the very next restart — crash / skip / crash / skip, not a broken loop. A new file, `archon-search-sync-suppressed.json`, appears under the data dir (`get_data_dir()`, same directory as `archon-search-jobs.json` and `keys.json`) whenever the guard suppresses: a small `{"suppressed_at": "<ISO timestamp>"}` sentinel, unrelated to and never sharing the shape of the jobs file. Suppression now persists across every subsequent boot until a clean `POST /sync` clears both `sync_result` and the sentinel file in the same step (see above). Fail-open: a sentinel write failure is logged at WARNING and never fails startup or the sync — suppression then reverts to lasting one boot, exactly like before this change.

**`readiness.jobs.running` (`GET /status` → `readiness.jobs`) is now ≥1 during every startup sync that actually runs**, because the sync is job-backed (see above) — a `SyncJob` counts toward the same `JobStatus.RUNNING` tally as any client-submitted job. `Documentation/OperatorGuide/20_monitoring_and_alerts.md` documents that counter as a queue-depth alerting signal; automation that pages on "running jobs > 0 at startup" now gets a false page for every boot where the startup sync runs (not on a suppressed boot, where no task exists).

**`DELETE /jobs/{id}` on the job backing the startup sync now returns `409`** with `{"detail": "the startup sync cannot be cancelled"}` instead of `202` + `CANCELLING`. Nothing actually cancels the lifespan task that runs the startup sync, so the previous behavior silently ignored the operator's cancel while the sync ran to completion and overwrote the row anyway; and a sync left `CANCELLING` would not have been stopped either: killed mid-sync it loads `FAILED` `"process_restart"` and arms the (now-sticky) crash-loop guard exactly as a `RUNNING` one does (`jobs/store.py` `_CRASH_STATUSES`), so the cancel would have changed nothing but the status text. This is the initial contract of the job this same change introduced, not an alteration of `DELETE` semantics for any pre-existing job kind — every other job kind keeps its current `DELETE` behavior (idempotent `200` on terminal, `202` + `CANCELLING` on active) unchanged.

**Why:** With a service manager that auto-restarts (launchd `KeepAlive`, systemd `Restart=`), an ingest heavy enough to OOM-kill the machine was re-entered automatically ~1 minute after every reboot, with no operator action and no way to break the loop except unloading the service. The job store already recorded the unclean exit; the lifespan just ignored it. See `Documentation/Completed/2026-08-19-020-startup-sync-crash-loop-brief.md`.

**Migration:** Clients that decode `sync_result` into a closed enum must accept `"suppressed"` as a fourth value, and probes that treat any non-`"ok"` `checks.sync` as a failure must accept `"warn"` (it answers 200). Automation that assumed a restart always re-syncs the corpus must either poll `GET /status` for `sync_result == "suppressed"` and issue `POST /sync`, or ensure jobs are terminal before shutdown (a clean shutdown leaves no `RUNNING` job, so nothing is suppressed) — and must be aware that, once suppressed, the corpus stays stale across every subsequent restart until that `POST /sync` runs, not just the next one. Automation that reads `GET /jobs` must tolerate the startup `SyncJob` it did not submit, on any boot where the sync actually ran — filter on `kind`/`created_at` rather than assuming every job is client-originated. Automation that alerts on `readiness.jobs.running > 0` at startup as a queue-depth signal must special-case the startup sync's own `SyncJob`, e.g. by excluding `kind=sync` jobs younger than the process uptime. Clients that call `DELETE /jobs/{id}` unconditionally (rather than only on jobs they themselves submitted) must handle `409` for the one job they never submitted — the startup sync.

*Superseded in part:* the startup-sync-only `DELETE /jobs/{id}` `409` above now covers every non-terminal sync job, with `{"detail": "a sync cannot be cancelled"}` — see the [2026-10-20 `DELETE /jobs/{id}` entry](#next-release--a-job-whose-status-write-fails-keeps-its-old-status-post-jobsidresume-returns-a-json-500-route-run-jobs-are-created-running-2026-10-20).

### [next release] — a cold cross-encoder now degrades `/search`, MCP `search` and `/v1` to the RRF-fused ranking instead of blocking; fan-out gains a 30 s budget (2026-09-14, S286/S288)

**Surface**: `POST /search`, the MCP `search` tool, `POST /v1/chat/completions` — single-collection **and** fan-out branches of all three.

**Behaviour-only change — no schema field was added, removed or retyped, so `GET /openapi.json` needs no regeneration.** `reranker_score` was already `float | null` on the wire and `score` was already `float`; only the *circumstances* under which `reranker_score` is `null` have widened.

**What changed:** All six search call sites now warm the lazy ONNX models *before* entering the request budget, with the reranker leg bounded at 0.5 s (`server/_search_budget.RERANKER_WARMUP_WAIT_SECONDS`). When the cross-encoder is still building when that bound expires, the request is answered with `rerank=False` instead of waiting for the build.

Two consequences for clients of a **reranker-configured** deployment, during a cold window (typically the first searches after a restart, before `GET /ready` returns 200):

- **`reranker_score` can be `null` on every result.** It previously meant only "this deployment has no reranker". Clients that treated a non-null `reranker_score` as guaranteed on a reranker-configured deployment — or that branch on it to decide whether reranking is enabled at all — must now treat it as nullable unconditionally. The condition is transient: once the build lands, later requests get the full reranked pipeline back with no config change.
- **The result ordering differs.** Degraded responses are ordered by the fused RRF score, `(-rrf_score, chunk_id)` — deterministic, but not the cross-encoder ordering. `score` carries that RRF score. Anything that snapshots an exact result order (golden-file tests, cached top-k) may see a different order for the same query during that window.

This replaces the previous behaviour, which was strictly worse: the request blocked for the whole ONNX build (measured: 91 s for `BAAI/bge-reranker-base` on the `max` profile) *outside* any timeout budget, so a real client read-timed-out and recorded no response at all rather than a slow one.

**Also:** the fan-out (`collections` / the `archon-search` catch-all model) is now wrapped in the same overall ~30 s request budget the single-collection path already had, so an over-long fan-out returns `504` (`{"detail": "Search timed out"}` on REST, `{"error": "search timed out", "code": "timeout"}` on MCP, OpenAI-shaped `504 Request timeout.` on `/v1`) instead of running unbounded. `search_many`'s own fan-out timeout bounds only the per-collection leg gathers, so it never covered the meta lookup, the query embed or the global rerank pass. Conversely, a `TimeoutError` raised *inside* the pipeline (e.g. a socket `ETIMEDOUT` from the store) is no longer mis-mapped to `504` — it keeps its own `500`/`503` mapping.

**Migration:** tolerant clients need no change. Clients that assert `reranker_score is not None`, or that pin an exact result ordering, should either accept the nullable/RRF-ordered case or gate their traffic on `GET /ready` returning 200 (which already waits for the lifespan warm-up, S279). Clients that treat any `504` as "the store is down" should note the fan-out can now produce one.

---

### [next release] — `POST /search` no longer returns `503 embedder_not_ready` when the embedder-cache handoff is slow; it degrades to the FTS leg (2026-09-14, S299)

**Surface**: `POST /search` (single-collection branch only — the fan-out branch never resolved a per-collection embedder).

**Behaviour-only change — no schema field was added, removed or retyped, so `GET /openapi.json` needs no regeneration.** `503` remains a documented `/search` response; only the circumstances that produce it narrow.

**What changed:** the route's own bound on `embedder_cache.get_or_load()` (`_EMBEDDER_LOAD_WAIT_TIMEOUT_SECONDS`) drops from 30s to `server/_search_budget.EMBEDDER_WARMUP_WAIT_SECONDS` = 0.5s, and expiring it no longer raises `EmbedderNotReadyError`. The request now runs `fts_only=True` and answers `200`, exactly as the S290 warm-up stage one step later already did — so the whole cold path is under one policy. Note this bound never covered an ONNX build: `make_embedder` returns a lazy backend, so what it covers is the cache handoff (a saturated `asyncio.to_thread` executor, or this request parked as a deduplicated waiter behind another caller's in-flight load). The load is shielded and keeps running, so it still populates the cache for later requests.

**Consequences for clients:** a request that previously got `503` + `Retry-After: 30` after 30s of waiting now gets a `200` in ~0.5s carrying the S290 degraded response — FTS-only ordering, `rag_fusion_applied` / `graph_expansion_applied` / `hyde_applied` `false`; see the S290 entry below for the full list. A `503` with `code: "embedder_not_ready"` on `/search` then meant only a genuinely wedged load (past the cache's 120s dedup wait); since 2026-11-03 the search service's 0.5s bound always pre-empts that 120s wait, so a search no longer answers it for a slow load. No other surface changed by this entry: `/explain`, the MCP tools, the `/v1` shim and the job tasks kept the 120s cache-level bound and their existing `embedder_not_ready` mapping. Since 2026-11-03 the MCP `search` tool on a single collection takes this 0.5s bound too (see the entry on its embedder wait above), and so does the OpenAI-compatible shim on a single collection (see the entry on the shim's embedder wait above); `explain` and the job tasks are as described here; `search_with_context` took the 0.5s bound on 2026-11-08 (see the entry "MCP `search_with_context` is bounded" above).

**Migration:** clients that treated a cold-start `/search` `503` as "retry shortly" need no change — they simply stop seeing it. Clients that relied on that `503` to detect a cold server must gate on `GET /ready` returning `200` (S279) instead, and should handle the degraded `200` per the S290 entry below.

### [next release] — a cold query embedder now degrades `/search`, MCP `search` and `/v1` to the FTS leg alone instead of blocking (2026-09-14, S290)

**Surface**: `POST /search`, the MCP `search` tool, `POST /v1/chat/completions` — single-collection **and** fan-out branches of all three.

**Behaviour-only change — no schema field was added, removed or retyped, so `GET /openapi.json` needs no regeneration.** Every affected response field (`score`, `rag_fusion_applied`, `graph_expansion_applied`, `hyde_applied`, `expansion_used`, `expansion_warning`) already had its current type; only the *circumstances* under which they take a given value have widened.

**What changed:** the embedder leg of the same pre-budget warm-up is now bounded too, at 0.5 s (`server/_search_budget.EMBEDDER_WARMUP_WAIT_SECONDS`), alongside the reranker leg above. When the embedder is still building when that bound expires, the request runs with no query vector at all: the store skips its vector leg and fuses the FTS leg alone. The previous behaviour rested on the premise that a search without a query vector cannot be answered — wrong for a hybrid store, which still has BM25.

Consequences for clients during a cold window (typically the first searches after a restart, before `GET /ready` returns 200):

- **The result ordering and the result set differ.** Degraded responses are ranked by the FTS leg alone, so a chunk that only ever matched semantically is absent, and the fused ranking behind `score` is computed over that one leg (the cross-encoder still reruns on top of it when it is warm). Anything that snapshots an exact result order or asserts a semantic-only match is transiently affected.
- **`rag_fusion_applied` and `graph_expansion_applied` come back `false` even when the request asked for them** (and `expansion_used` with them). Both features exist to produce something to embed, so they are skipped in that mode; a `graph_mode` that passes the route's `422` validation is accepted and then not applied.
- **`hyde: true` comes back `hyde_applied: false`** during the same window, with the usual `expansion_warning: "HyDE expansion failed"`. Generating a HyDE vector ends in embedding the hypothesis through the very embedder that is still cold, and that happens *before* the request enters any budget — so running it would park the connection for the whole build, which is the defect this entry is about. Only an already-computed `query_vector` cancels the degrade, since it needs no embedding at all — and none of these three surfaces accepts one on the wire, so during a cold window nothing a client can send avoids it.

All three conditions are transient: the build continues in its worker thread, so later requests get the full hybrid pipeline back with no config change. This replaces the previous behaviour, in which the request blocked for the whole cold ONNX build *outside* any timeout budget and the client recorded no response at all (`status 0`) rather than a slow one.

**Migration:** tolerant clients need no change. Clients that pin an exact result ordering, or that treat `rag_fusion_applied` / `graph_expansion_applied` / `hyde_applied` / `expansion_used` as an echo of what they requested rather than a report of what ran, should either accept the degraded case or gate their traffic on `GET /ready` returning 200 (S279).

---

### [next release] — `GET /ready` returns 503 while model warm-up or the startup collection sync is pending (2026-08-14, revised 2026-09-14 for S279)

**What changed:** `ready: bool` (and the HTTP status) on `GET /ready` was previously storage-only — see the D6 entry below, which explicitly promised it would stay that way. It now gates on **three** independent conditions: `SearchStore.ping()` succeeding, no model warm-up outstanding, and no lifespan startup collection sync still running.

- **Unconditionally** (regardless of `[database].eager_load_embedders`), the lifespan now starts a background model warm-up on every boot, and `/ready` answers `503` with `{"ready": false, "checks": {"storage": "ok", "models": "pending", "sync": "ok"}}` until it finishes. `eager_load_embedders` no longer decides *whether* warm-up runs — only its **scope**: `false` (the default) warms `[database].embedding_model` plus the reranker cross-encoder, `true` additionally warms every distinct per-collection `active_embedding_model`. The D6 model-*validation* result (`ok`/`warn`/`fail`) still never gates `ready`.
- **S279 — this is a change for default (`eager_load_embedders = false`) deployments.** They previously answered `200` immediately and paid the full cold ONNX build on the first `POST /search` (measured: 91 s for `BAAI/bge-reranker-base` on the `max` profile, which is past any normal client read timeout — the caller sees no response at all). They now report `503` for that window instead, and the first search is served from warm models.
- `checks.models` also reads `"fail"` once a **terminally failed** warm-up finishes (the task raised, ran past `_WARMUP_TASK_TIMEOUT_SECONDS` = 600s without finishing, or — since S632, see the 2026-10-09 warm-up entry — finished with a model that failed to load or warm) — checked before the D6 model-validation result, so it reports `"fail"` even if that separate, cheaper probe found the models resolvable. Unlike the `"pending"` case above, this does **not** gate `ready` or the HTTP status — `/ready` answers `200` with `{"storage": "ok", "models": "fail", "sync": "ok"}` — mirroring `checks.sync: "fail"` below (a wedged/crashed warm-up must not wedge readiness forever any more than a corrupted collection sync does).
- **Unconditionally** (regardless of `eager_load_embedders`), `/ready` also answers `503` while the lifespan's own backgrounded startup sync (`collection_sync.sync()` over all configured collections) has not finished. `checks` gains a new `sync: "pending"|"ok"|"fail"` field for this condition — a 503 from this cause alone reports `{"storage": "ok", "models": "ok", "sync": "pending"}` with `ready: false`.
- `checks.sync` also reads `"fail"` (`app.state._startup_sync_failed`) when the startup sync either raised an exception (logged `"startup sync failed: %s"`) or completed normally but recorded per-collection errors in `SyncResult.errors` — e.g. a missing collection path or an ingest failure (logged `"startup sync completed with %d error(s): %s"`). Unlike `"pending"`, `"fail"` does **not** gate `ready`: `/ready` answers `200` with `{"storage": "ok", "models": "ok", "sync": "fail"}` — a corrupted collection or bad sync config must not wedge the pod's readiness forever. Both cases log at WARNING; those log lines are currently the only other signal an operator has, since `checks.sync` is the only field that surfaces it.
- The same `app.state.sync_lock` that the startup sync holds for its whole run is also used by `POST /sync`: a `POST /sync` (and `archon-search sync`) submitted during that window now answers `409` instead of queueing.

**Why:** The server accepted traffic while the ONNX models were still being built, so the first `/search` blocked for minutes behind warm-up. A readiness probe that reports ready in that window is wrong: load balancers and the CLI's "is it up?" logic had no way to tell "starting" from "serving". The same problem exists for the startup sync — search results are incomplete while the index is still being (re)built — so it was folded into the same gate. The CLI now uses exactly this signal — `_server_connect_fail_msg(base_url)` prints "archon-search is starting up…" on a 503 with `checks.storage == "ok"` and either `checks.models == "pending"` or `checks.sync == "pending"`.

**Migration:** Operators who gate on `/ready` (Kubernetes readiness probes, the Docker `HEALTHCHECK`, load-balancer health checks) must allow enough startup grace for both model warm-up (**every** deployment, not only `eager_load_embedders = true` — see S279 above; bounded by `_WARMUP_TASK_TIMEOUT_SECONDS` = 600s, past which `checks.models` is force-marked `"fail"` and `/ready` recovers to `200`) **and** the startup collection sync to complete — the service reports unhealthy until then, which is the intended behaviour. This matters even with `eager_load_embedders = false`: the startup sync is bounded to `_STARTUP_SYNC_TIMEOUT_SECONDS = 1800s` (past which it is force-marked `checks.sync: "fail"` and `/ready` recovers to `200`), but that bound is well above the Docker image's default `start-period=600s` + `interval=15s --retries=3` grace (~645s), so a large first-boot corpus can still make the container report unhealthy well before the sync's own ceiling fires — an orchestrator that restarts unhealthy containers (`depends_on: service_healthy`, a Kubernetes/Swarm health-based restart policy) can restart it mid-sync in that ~645s–1800s window — see `Documentation/UserManual/140_running_with_docker.md` for mitigation and for why the sync's incremental nature still converges over successive restarts. Probes that must ignore both should use `GET /health` (liveness, never 503) instead. Automation that calls `POST /sync` immediately after starting the server should retry on `409` rather than treating it as an error.

### [next release] — `EmbedderNotReadyError` now maps to a uniform, sanitized 503 across every route surface (2026-08-14)

**What changed:** Previously only `POST /search` mapped a wedged/still-loading embedder-cache load (`EmbedderNotReadyError`, raised when a deduplicated waiter blocks past `_LOAD_WAIT_TIMEOUT_SECONDS`=120s) to a clean 503. Every other surface that resolves an embedder let the exception fall into its generic `except Exception` handling: `/explain` and `/v1/chat/completions` fell through to FastAPI's default handler and returned a plain-text `500 Internal Server Error`; `routes_jobs.py`'s ingest/reindex tasks and `routes_export.py`'s import task left the job `FAILED` with `error=str(exc)` (leaking the exception class name, the timeout value, and the model name); the 5 embedder-resolving MCP tools (`search`, `search_with_context`, `explain`, `ingest_file`, `ingest_directory`) returned `{"error": str(exc), "code": "internal_error"}`.

Now a single `@app.exception_handler(EmbedderNotReadyError)` in `create_app()` (`server/app.py`) covers every plain HTTP route without its own handling, returning `503` with `{"detail": "service unavailable: embedding model still loading", "code": "embedder_not_ready"}` and a `Retry-After: 30` header (or the OpenAI error envelope plus the same header under `/v1/*`; since 2026-11-03 the shim builds that answer itself from the search service's error, and the wire answer is unchanged) instead of a `500`. `routes_jobs.py`/`routes_export.py` job tasks now catch it explicitly and record the same sanitized `error` string instead of `str(exc)`, leaving the job `FAILED` (retryable — see the per-job-type retry rules in `Architecture/140_error_handling_strategy.md`). Each of the 5 MCP tools now catches it explicitly and returns `{"error": "service unavailable: embedding model still loading", "code": "embedder_not_ready"}` instead of `"internal_error"`. `routes_search.py`'s own local handler gained the same `Retry-After: 30` header and now also enqueues a telemetry entry (`from_error`, `status="internal_error"`, `error_kind="other"`) — previously this branch recorded nothing. **Superseded (2026-11-09)**: the app-wide `@app.exception_handler(EmbedderNotReadyError)` is deleted; every route now answers the uniform `503` through its own mapping (`/explain` through `ExplainService`'s `embedder_not_ready` kind, same body and `Retry-After: 30`), so the wire answer is unchanged.

Also new: `POST /search` now bounds its own wait on `embedder_cache.get_or_load()` with `_EMBEDDER_LOAD_WAIT_TIMEOUT_SECONDS` (`routes_search.py`), separately from the cache's own internal dedup-wait bound (`_LOAD_WAIT_TIMEOUT_SECONDS = 120s`, unchanged), so the request never holds the connection for up to 120s. **Superseded within this same unreleased window by the S299 entry above** — that bound is now `EMBEDDER_WARMUP_WAIT_SECONDS` = 0.5s and expiring it degrades the search to the FTS leg with a `200` rather than returning a 503. Only the cache-level `EmbedderNotReadyError` (a load wedged past the 120s dedup wait) produced the sanitized 503 + `Retry-After: 30` on `/search` after that; since 2026-11-03 the bound lives in the search service (`services/search_service.py`) and always pre-empts the 120s wait, so a search does not reach it with the shipped cache (the S299 entry has the details). No release ever shipped the intermediate 30s-then-503 behaviour, so there is nothing to migrate from it.

**Why:** A retryable, expected "still loading" condition was indistinguishable from a genuine server bug (`500`/`internal_error`) on every surface except `/search`, and the message body leaked internal implementation details (exception class name, timeout constant, model name) wherever it did surface. Neither is desirable for a condition that resolves itself once the model finishes loading. The 120s cache-level wait was also too long for one HTTP request to hold a connection open for.

**Migration:** Clients polling `/explain`, `/v1/chat/completions`, MCP tools, or job status (`GET /jobs/{id}`) for this condition should now check for `code == "embedder_not_ready"` (503 on REST, `McpErrorResponse.code` on MCP, `JobResponse.error` text on jobs) instead of treating it as an unrecoverable `500`/`internal_error`/generic `FAILED`, and may honor the new `Retry-After: 30` header. `POST /search` callers relying on the request blocking up to ~120s on a cold start will now see a 503 at 30s instead — retry per the header.

### [next release] — `DELETE /collections/{name}` returns 503 while an ingest job is active (2026-08-07)

**What changed:** `DELETE /collections/{name}` now returns HTTP 503 with `{"detail": "...", "code": "store_busy"}` and a `Retry-After: 30` header when a base `IngestJob` with status `RUNNING` or `CANCELLING` exists for that collection in the job store.  Previously the endpoint returned 200 and dropped the collection while the ingest was mid-flight, because the per-collection lock is released before actual disk writes complete.

**Why:** Deleting a collection under an active write produces a torn-write state: the ingest task holds no lock, yet continues calling `store.ingest_chunks`, which recreates the dropped table as a meta-less orphan.  The fix is a bug-fix for S399/S428/S430; the 503 response was always the declared and documented behaviour.

**Migration:** Clients or scripts that delete a collection immediately after submitting an ingest (e.g. during test teardown) must wait for the ingest job to reach a terminal status (`DONE`, `FAILED`, `CANCELLED`) before deleting.  The `Retry-After` header gives a poll hint.  The error code `"store_busy"` is machine-readable.

**Also changed:** the 503 body shape on `DELETE /collections/{name}` (and the pre-existing lock-timeout 503 in `_ingest_lock.py`) now follows the `ErrorDetail` schema — `{"detail": "…", "code": "store_busy"}` — instead of the previous non-schema `{"error": "store_busy", "detail": "…"}` shape.  Clients that parsed the `"error"` key must switch to `"code"`.

### [next release] — `[search].fanout_leg_trim` and `fanout_timeout_seconds` are now enforced on the server (2026-08-07)

**What changed:** `create_app` (`archon_search/server/app.py`) built its `SearchPipeline` without passing `max_fanout`, `fanout_leg_trim`, or `fanout_timeout_seconds`, so the pipeline always used the `SearchPipeline.__init__` defaults (8 / 40 / 30.0) no matter what `[search]` contained. All three are now forwarded. `fanout_leg_trim` and `fanout_timeout_seconds` are genuinely read by the pipeline, so operator values take effect for the first time. `max_fanout` is forwarded for parity with the `create_pipeline` factory, but fan-out breadth remains enforced solely in the route and MCP handlers (`routes_search.py`, `routes_explain.py`, `routes_openai_shim.py`, `mcp.py`) which read `config.max_fanout` directly — `SearchPipeline._max_fanout` is not read anywhere, so nothing changes for that key. **Superseded for `explain` (2026-11-09)**: its breadth check now runs in `ExplainService`'s normaliser, shared by `POST /explain` and the MCP tool.

**Why:** The keys were parsed, validated, and documented in `archon-search.toml.example` and `Documentation/Architecture/210_performance_and_scalability.md`, but were inert on the server path. Operators tuning fan-out latency or recall saw no effect.

**Migration:** No action required for installations using the defaults. Installations that set `[search].fanout_timeout_seconds` below their real fan-out latency will now receive `504 {"detail": "Search timed out"}` on multi-collection `POST /search` and `POST /explain` where they previously received `200`; raise the value if the timeout was set aspirationally. Installations that set `[search].fanout_leg_trim` below the default `40` will now get a smaller per-leg candidate pool and therefore different (potentially fewer) results; `fanout_leg_trim` is a hard recall ceiling applied before the ACL pass and rerank, so raise it if results regress.

### [next release] — `POST /explain` no longer 404s on a partially-unknown `collections` list (2026-08-07)

**What changed:** A multi-collection `POST /explain` (and the MCP `explain` tool) where *some* requested collections exist and others do not now returns `200`, with the unknown names reported in `excluded_collections` (`reason: "not_found"`) and the surviving legs fully explained. Previously a single unknown name failed the whole request with `404 {"detail": "collection not found"}`. `404` is now returned only when **every** requested name is absent from the caller's namespace (no leg left to fan out over). Pinned single-`collection` requests are unchanged (still `404`), and `POST /search` / MCP `search` are unchanged (still `404` on *any* unknown name).

**Why:** `/explain` is a debugging tool — a typo in one of eight collection names discarded the trace for the seven valid ones, which is precisely when the trace is most needed. The fan-out already had an `excluded_collections` channel for non-fatal per-leg exclusions (`embedding_model_mismatch`); absent collections now use the same channel.

**Migration:** Clients that read a `404` as "at least one requested name was wrong" must now inspect `excluded_collections[].reason == "not_found"` instead. Clients that only read `results` are unaffected when at least one leg survives. A request where *every* requested collection ends up excluded — e.g. one absent name plus one embedding-model mismatch — now returns `200` with `results: []` and all names in `excluded_collections`, where it previously returned `404`. Clients that treat empty `results` as "no matches" must inspect `excluded_collections` to distinguish that from "no leg ran". To preserve the old strictness on any unknown name, check `excluded_collections` for `reason == "not_found"` and treat it as an error client-side. `excluded_collections` is a pre-existing field (added in B3), so there is no schema change — only a new `reason` value on the `/explain` path.

### [next release] — Removed inert `[routing].max_parallel_collections` config key (2026-07-29)

**What changed:** The `[routing].max_parallel_collections` key is removed from `SearchConfig`, the config loader, `archon-search config show` output, and `archon-search.toml.example`. It was parsed and validated (`> 0`) but never consumed by any runtime search path — no code in `router.py`, `pipeline.py`, or `server/` read it — so setting it never affected concurrency or latency.

**Why:** A documented knob that does nothing misleads operators. Fan-out breadth is already governed by `[search].max_fanout`.

**Migration:** No action required. An existing `archon-search.toml` that still contains `max_parallel_collections` continues to load — the key is ignored and a deprecation WARNING is logged at startup (mirroring the `centroid_incremental_enabled` handling). Note that values that were previously rejected at load (`<= 0`, non-integer) are no longer validated, since the key is no longer read. Remove the line at your convenience.

### [next release] — `ErrorDetail` gains optional `code` field; 503 meta-lookup responses now include `code` (2026-07-21)

**What changed:** `ErrorDetail` (the Pydantic schema used by documented 4xx/5xx responses on `POST /search`, `POST /explain`, and several other endpoints) gains an optional `code: string | null` field. `POST /search` and `POST /explain` 503 responses for `MetadataLookupError` failures now include `"code": "metadata_store_error"` and a more specific `detail` message. The MCP `search` and `explain` tools similarly use `code: "metadata_store_error"` (previously `"internal_error"`) for `MetadataLookupError` failures. The routing-failure 503 in the collectionless `POST /explain` path uses `"code": "service_unavailable"`. **Corrected (2026-11-09)**: the MCP `explain` tool answered `metadata_store_error` only on the multi-collection path; the pinned and routed paths answered `internal_error` until the entry "MCP `explain` on one or a routed collection: a failed collection-metadata lookup answers `metadata_store_error`, not `internal_error`" above.

**Why:** Clients benefit from a machine-readable error code to distinguish error categories without parsing the `detail` string.

**Migration:** This is additive — `code` is optional and absent on non-503 error responses. Existing clients that don't read `code` are unaffected.

### [next release] — New `reranker_providers` TOML field for CoreML split-provider support (2026-07-20)

**What changed:** Added `reranker_providers` under `[database]` in `archon-search.toml`. When present, it overrides `providers` for the reranker model only; the embedder continues to use `providers`. When absent (the default), the reranker inherits `providers` — fully backward-compatible.

**Why:** On some Apple Silicon configurations CoreML works for the embedder but not the reranker. The new field allows the wizard to write a split config (`providers = ["CoreMLExecutionProvider"]`, `reranker_providers = []`) instead of falling back entirely to CPU.

**Migration:** No action required for existing configs. Existing `providers` settings continue to apply to both models. Re-run `archon-search wizard` on Apple Silicon to apply the optimised split configuration automatically.

### [next release] — Removed `--log-to-stderr` wizard flag (2026-07-18)

**What changed:** The `--log-to-stderr` flag and interactive wizard prompt have been removed. `WizardFeatures.log_to_stderr` field is also removed.

**Why:** The flag's sole effect was setting `log_file = ""` in the generated TOML config, which disabled file logging. This was a bug (brief 2026-07-15-160). After the bug fix, the flag became an inert no-op, so it was removed rather than shipping a dead control.

**Migration:** For stderr-only logging in containers, set `ARCHON_SEARCH_CONTAINER=1` in the service environment (already the canonical mechanism). For intentional file-logging opt-out, set `[logging] log_file = ""` directly in `archon-search.toml`.

### [next release] — CSP120: `archon-search collection add`, `collection reindex`, and `sync` are now HTTP proxies (require server running)

**Surface**: `archon-search collection add`, `archon-search collection reindex`, and `archon-search sync` CLI commands.

**Breaking changes**:

**`collection add`:**

1. **Server must be running.** `archon-search collection add <path>` now proxies `POST /collections/` on the running server. Exits `1` with `"archon-search serve is not running. Start it first."` when the server is not reachable. Previously ran in-process without a server.
2. **Config is no longer written locally.** The CLI no longer writes `archon-search.toml`. The server writes the path to `archon-search.toml` server-side via `_maybe_save_config()` as part of `POST /collections/`. If the ingest job later fails asynchronously, the config entry remains (stale "registered but not yet populated"); recovery is via `collection reindex <name>`.
3. **`--config` option removed.** Use `--api-url` / `--api-key` instead.
4. **Output changed.** Previously printed nothing until ingest completed. Now prints `Add collection job submitted: <job_id>. Collection: '<name>'` immediately. Use `--wait` to block until ingest completes.
5. **Collection name comes from the server.** The displayed collection name is derived by the server's `path_to_collection_name(resolved_path)` (lowercased, non-alphanumeric runs replaced by `_`, leading/trailing `_` stripped). This is the same function the server used previously, but the CLI previously computed it locally — any discrepancy between client-side and server-side resolution is now eliminated.

**`collection reindex`:**

1. **Server must be running.** `archon-search collection reindex <name>` now proxies `POST /collections/{name}/reindex`. Exits `1` on `ConnectError`. Previously ran in-process.
2. **`--config` option removed.** Use `--api-url` / `--api-key` instead.
3. **Output changed.** Previously blocked until reindex completed. Now prints the job ID immediately. Use `--wait` to block.

**`sync`:**

1. **Server must be running.** `archon-search sync` now proxies `POST /sync`. Exits `1` on `ConnectError`. Previously ran `SearchCollectionSync` in-process.
2. **`--config` option removed.** Use `--api-url` / `--api-key` instead.
3. **Output changed.** Previously blocked until sync completed. Now prints the job ID immediately. Use `--wait` to block.
4. **Sync is namespace-blind in v1.** `POST /sync` syncs all server-configured collections regardless of the caller's namespace (see Known Limitations in the CSP120 team plan). Per-namespace filtering is deferred.

**`collection reindex-metadata`:**

1. **Server must be running.** `archon-search collection reindex-metadata <name>` now proxies `POST /collections/{name}/reindex-metadata`. Exits `1` on `ConnectError`. Previously ran in-process.
2. **`--config` option removed.** Use `--api-url` / `--api-key` instead.
3. **Output changed.** Previously blocked until reindex-metadata completed. Now prints the job ID immediately. Use `--wait` to block.

**Migration**: ensure `archon-search serve` is running before invoking any of these commands. Replace `--config` flags with `--api-url` / `--api-key`. Scripts that expect synchronous completion must add `--wait`.

---

### [next release] — DCS: `archon-search collection list` is now an HTTP proxy (requires server running)

**Surface**: `archon-search collection list` CLI command.

**Breaking changes**:

1. **`--config` option removed.** The `--config PATH` flag no longer exists. Use `--api-key` / `ARCHON_SEARCH_API_KEY` / `--api-url` for authentication.

2. **Server must be running.** `archon-search collection list` now proxies the request to `GET /collections/` on the running archon-search server (default `http://localhost:8765`). The command exits `1` when the server is not reachable. Previously the command read LanceDB directly without a server.

**Migration**: ensure `archon-search serve` is running before invoking `collection list`. Pass `--api-key` or set `ARCHON_SEARCH_API_KEY`.

---

### [next release] — FE-8: `archon-search collection remove` is now an HTTP proxy (requires server running)

**Surface**: `archon-search collection remove` CLI command.

**Breaking changes**:

1. **Positional argument changed from filesystem path to collection name.** Previously `collection remove /Users/me/docs` took the source directory path. Now it takes the collection name as derived by `path_to_collection_name` (e.g. `collection remove docs`). Use `archon-search collection list` to see the exact names.

2. **`--dry-run` option removed.** The `--dry-run` flag no longer exists.

3. **`--force` option removed.** The `--force` flag no longer exists. The server serialises concurrent writes automatically; no caller-side bypass is needed.

4. **`--config` option removed.** The `--config PATH` flag no longer exists. Authentication is now via `--api-key` / `ARCHON_SEARCH_API_KEY` env var / key file. The `--api-url` and `--api-key` options replace `--config`.

5. **Server must be running.** `archon-search collection remove` now proxies the request to `DELETE /collections/{name}` on the running archon-search server (default `http://localhost:8765`). The command exits `1` with `"archon-search serve is not running. Start it first."` when the server is not reachable. Previously the command ran in-process without a server.

**Migration**: replace `collection remove <path>` with `collection remove <name>` (get `<name>` from `collection list`). Remove any `--dry-run`, `--force`, or `--config` flags. Ensure `archon-search serve` is running before invoking `collection remove`.

---

### [next release] — FE-5: `archon-search ingest` is now an HTTP proxy (requires server running)

**Surface**: `archon-search ingest` CLI command.

**Breaking changes**:

1. **`--path` is now mandatory.** Previously, when `--path` was omitted the command defaulted to `~/.archon-search/history/sessions` and printed `No --path given, using default: <path>`. Now, omitting `--path` exits `1` with `Error: --path is required.` No default path fallback exists.

2. **Collection name derivation changed for single files.** Previously, a single-file path derived the collection name from `Path.stem` (e.g. `docs.md` → `"docs"`). Now, `path_to_collection_name` is applied to the full filename (e.g. `docs.md` → `"docs_md"`). To preserve the old name, pass `--collection docs` explicitly.

3. **Server must be running.** `archon-search ingest` now proxies the request to `POST /ingest` on the running archon-search server (default `http://localhost:8765`). The command exits `1` with `"archon-search serve is not running. Start it first."` when the server is not reachable. Previously the command ran in-process without a server.

4. **`--config` option removed.** The `--config PATH` flag no longer exists. Authentication is now via `--api-key` / `ARCHON_SEARCH_API_KEY` env var / key file. The `--api-url` and `--api-key` options replace `--config`.

5. **Output changed.** Previously: `Ingest complete: <ok> ingested, <errors> errors.` immediately on completion. Now: the job is submitted asynchronously and `Ingest job submitted: <job_id>. Collection: '<name>'` is printed. Use `--wait` to block until completion (prints `Ingest complete for '<name>'.`).

**Migration**: scripts that call `archon-search ingest` without `--path` must add `--path`. Scripts that pass `--config` must switch to `--api-key` / `--api-url`. Scripts that relied on the single-file `Path.stem` collection name must pass `--collection <stem>` explicitly. Ensure `archon-search serve` is running before invoking `archon-search ingest`.

---

### [next release] — G10: `HydeStatusDetail` and `RagFusionStatusDetail` gain `provider: str` field

**Surface**: `GET /status` response — `hyde: HydeStatusDetail | null` and `rag_fusion: RagFusionStatusDetail | null` sub-objects.

**Additive change** (non-breaking for tolerant JSON consumers; breaking for strict-schema validators with `extra="forbid"`):

- `HydeStatusDetail` gains `provider: str` — the active LLM provider name (`"anthropic"`, `"ollama"`, or `"openai"`), mirroring `[hyde].provider` from config. Default value when no provider is set: `"anthropic"`.
- `RagFusionStatusDetail` gains `provider: str` — the active LLM provider name for RAG Fusion, mirroring `[rag_fusion].provider`. Default value: `"anthropic"`.
- `key_available` semantics updated: was Anthropic-only (`ANTHROPIC_API_KEY`); now provider-aware — `false` for `"openai"` when `OPENAI_API_KEY` is unset; always `true` for `"ollama"`.

**Migration**: tolerant JSON consumers are unaffected. Strict-schema validators must add `provider: str` to `HydeStatusDetail` and `RagFusionStatusDetail` type stubs. Regenerate from `GET /openapi.json`.

---

### [next release] — E2j BE-1: `GraphNodeResponse` gains required `entity_type: str` field

**Surface**: `GET /graph/{collection}` response (`GraphNodeResponse` items in `nodes[]`); `GET /graph/cross-collection` response (same `GraphNodeResponse` items).

**Change**: `entity_type: str` is added as a required (non-nullable, no default) field to `GraphNodeResponse`. The value is the string form of the entity's `EntityType` enum (e.g. `"person"`, `"concept"`, `"system"`, `"event"`, `"code_symbol"`). Strict-schema validators that enumerate allowed fields on `GraphNodeResponse` must add `entity_type: str` to their type stubs; consumers doing strict Pydantic deserialization with `extra="forbid"` must update their models.

**Migration**: tolerant JSON consumers (those that ignore unknown fields) are unaffected. Strict-schema validators must add `entity_type: str` to their `GraphNodeResponse` type stubs. Regenerate from `GET /openapi.json`.

---

### [next release] — E2h: `graph_mode` extended to `"ppr"`; `SearchResponse` and `ExplainResponse` gain `ppr_entities_matched` (all additive)

**Surface**: `POST /search` request and response; `POST /explain` request and response; MCP `search` and `explain` tools.

**Additive changes** (non-breaking for tolerant JSON consumers; breaking for strict-schema validators with `extra="forbid"`):

1. **`SearchRequest.graph_mode` and `ExplainRequest.graph_mode` extended to accept `"ppr"`** — the new literal `"ppr"` activates Personalised PageRank retrieval. Clients that already pass `graph_mode="naive"`, `"local"`, or `"global"`, or omit the field, are completely unaffected. Strict-schema validators that enumerate the allowed literals must add `"ppr"`. Mutually exclusive with `collections` (multi-collection fanout) and `scope_filter` — both combinations return `422`. Returns `422` when `[graph] enabled = false`.

2. **`SearchResponse` gains `ppr_entities_matched: int | null`** — always present (default `null`). Non-null only when `graph_mode="ppr"` was used; contains the count of seed entities with ≥1 mention row (`0` = no match, fell back to hybrid). Strict-validating clients must add this nullable integer field to their `SearchResponse` type stubs. Tolerant clients are unaffected.

3. **`ExplainResponse` gains `ppr_entities_matched: int | null`** — same semantics as (2) for the `/explain` path. Strict-validating clients must add this field to their `ExplainResponse` type stubs.

4. **MCP `search` and `explain` tools now accept `graph_mode: "ppr"`** — additive extension of the existing `graph_mode` parameter. `ppr_entities_matched: int | null` is added to both tool return shapes. Existing callers that pass other `graph_mode` values or omit the field are unaffected.

**Migration**: no action required for tolerant JSON consumers. Strict-schema validators should add `"ppr"` to the `graph_mode` literal union in `SearchRequest` and `ExplainRequest`, and add `ppr_entities_matched: int | null` to `SearchResponse` and `ExplainResponse` type stubs. Regenerate from `GET /openapi.json`. To use PPR mode: install `archon-search[graph]`, set `[graph] enabled = true`, and ensure entities and mention rows are populated via ingest with graph extraction enabled.

---

### [next release] — E2h BE-8: naive graph expansion is now capped at `naive_max_expansion_terms`

**Surface**: `POST /search` with `graph_mode="naive"` (via `GraphExpander`).

**Behaviour change**:

- **Naive query expansion now caps the neighbour-name list** before deduplication.  Previously, all first-degree neighbours of matched entities were appended to the query (no upper bound).  After E2h BE-8, at most `[graph].naive_max_expansion_terms` (default `20`) candidate names are passed to the expansion builder.  Deduplication (names already present in the query) runs after the cap, so the final number of added terms may be lower.

  Operators with very high-degree graph nodes (e.g. a "god" entity connected to hundreds of nodes) will observe shorter expanded queries.  This is intentional: unbounded expansion degrades FTS precision and increases query latency.

- **`[graph].naive_max_expansion_terms: int = 20`** — added in E2h BE-1 as a `GraphConfig` field; BE-8 wires it into `GraphExpander` and enforces it.  To restore previous (uncapped) behaviour, set a very large value (e.g. `naive_max_expansion_terms = 10000`) in `archon-search.toml`.

**Migration**: no action required for deployments where the highest-degree graph node has fewer than 20 neighbours.  For deployments with very high-degree nodes that rely on wide expansion, increase `[graph].naive_max_expansion_terms` in `archon-search.toml`.

---

### [next release] — E2d: graph table names are now namespace-scoped (`_archon_graph_{ns}__{col}_*`)

**Surface**: LanceDB internal graph tables (auxiliary storage); `archon-search graph build-communities` CLI; all `GET /graph/*` endpoints (read path).

**Breaking change**:

1. **All graph LanceDB tables renamed from `_archon_graph_{col}_*` to `_archon_graph_{ns}__{col}_*`** — the namespace is now embedded in the table name, separated from the collection name by a double underscore (`__`). Affected table suffixes: `_nodes`, `_edges`, `_communities` (E1b), `_mentions` (E2b). After upgrading to E2d, all existing graph tables (created under the old naming scheme) become **orphaned** — they are no longer referenced by the server and will not be read or written. The server does not automatically migrate or delete them.

2. **Namespace and collection name charset constraint** — collection names and namespace names must NOT contain consecutive underscores (`__`) and must NOT end with `_`. Names that violate these constraints are rejected with `ValueError` at ingest time. The constraint existed implicitly (the `__` separator requires it for unambiguous parsing); E2d makes it explicit and enforced at the store layer. Valid examples: `docs`, `tenant-a`, `ns_a`. Invalid examples: `docs_`, `my__col`, `tenant_`.

3. **Startup WARNING (BE-1b)** — after upgrade, the server will log a WARNING listing any LanceDB tables that match the old `_archon_graph_{col}_*` pattern (without a namespace prefix). These are orphaned tables from pre-E2d ingests.

**Impact**: all graph data (entities, edges, communities, mentions) is invisible after upgrade. Graph search modes (`naive`, `local`, `global`) return empty results until data is re-ingested.

**Remediation**:
1. After upgrading to E2d, delete old graph tables manually (use the `lancedb` Python client or LanceDB CLI to drop tables matching `_archon_graph_<collection>_nodes`, `_archon_graph_<collection>_edges`, etc.).
2. Re-ingest all collections with `[graph] enabled = true` to rebuild graph data under the new namespace-scoped table names.
3. If communities were built (`archon-search graph build-communities`), re-run that command after re-ingest.

**Deployments without `[graph] enabled = true`** are completely unaffected — no graph tables exist and no migration is required.

---

### [next release] — E2c: `GET /graph/{collection}` and `GET /graph/cross-collection` gain `salience_mode` field and namespace-scoped resolution

**Surface**: `GET /graph/{collection}` REST response (`GraphInspectionResponse`); `GET /graph/cross-collection` REST response (`CrossCollectionGraphInspectionResponse`); collection-resolution behaviour inside both handlers.

**Additive changes** (non-breaking for tolerant JSON consumers; breaking for strict-schema validators with `extra="forbid"`):

1. **`GraphInspectionResponse` gains `salience_mode: Literal["frequency", "tfidf"] = "frequency"`** — always present in the JSON response. The default value `"frequency"` preserves the previous implicit behaviour. Clients using strict JSON schema validation (`extra="forbid"`) may reject the response if they have not updated their type stubs. Lenient clients are completely unaffected.

   Schema: `GraphInspectionResponse.salience_mode: Literal["frequency", "tfidf"] = "frequency"`.

   To opt into TF×IDF salience: add `?salience=tfidf` to the query string.

2. **`CrossCollectionGraphInspectionResponse` gains `salience_mode: Literal["frequency", "tfidf"] = "frequency"`** — same semantics as (1) above, for the cross-collection endpoint. Schema: `CrossCollectionGraphInspectionResponse.salience_mode: Literal["frequency", "tfidf"] = "frequency"`. Lenient clients are completely unaffected; strict-schema validators must add the field to their `CrossCollectionGraphInspectionResponse` type stubs.

**Behaviour changes**:

3. **`GET /graph/{collection}` now resolves collection names within the authenticated namespace only** — previously the handler resolved the collection against `DEFAULT_NAMESPACE` regardless of the caller's bearer token. After E2c, the handler passes `namespace=request.state.namespace` to `get_collection_meta`, so each caller can only inspect collections in their own namespace. Callers in non-default namespaces that previously received data from `DEFAULT_NAMESPACE` collections will now receive `404 collection not found`. Callers using the default namespace (single-tenant deployments) are unaffected.

4. **`GET /graph/cross-collection` now resolves collection names within the authenticated namespace only** — the same namespace fix applies to the cross-collection handler. The `?collections=` parameter is now filtered against the authenticated namespace: collection names that exist in other namespaces return `404 collection not found`. Additionally, when `?salience=tfidf` is used, the IDF denominator is scoped strictly to the authenticated namespace (`pipeline.get_all_collections_meta(namespace)`), preventing cross-namespace IDF leakage. Callers using the default namespace (single-tenant deployments) are unaffected.

**Migration**: no action required for tolerant JSON consumers or single-tenant deployments. Multi-tenant operators: tokens in non-default namespaces must now call both graph endpoints with a token scoped to the namespace that owns the collection(s). Strict-schema validators should add `salience_mode: "frequency" | "tfidf"` to their `GraphInspectionResponse` and `CrossCollectionGraphInspectionResponse` type stubs; regenerate from `GET /openapi.json`.

---

### [next release] — E2a: TTL and scoping — additive chunk columns, new endpoints, scope_filter, maintenance fields

**Surface**: `POST /ingest` and `POST /ingest/directory` request bodies; `PATCH /collections/{name}` request body; new `GET /collections/{name}/expiring` endpoint; `POST /search` and `POST /explain` request bodies; `GET /status` maintenance sub-object; `GET /collections/{name}/documents` response items; MCP tools `ingest_file`, `ingest_directory`, `search`, `search_with_context`, `explain`; LanceDB chunk-table and meta-table schemas; `STORE_SCHEMA_VERSION`.

**Additive changes** (non-breaking for tolerant JSON consumers; breaking for strict-schema validators with `extra="forbid"`):

1. **`STORE_SCHEMA_VERSION` bumped `0` → `1`** — two new in-place migrations registered with `introduced_at=1`: `migrate_expires_at_and_scopes` (adds `expires_at: utf8 | null` and `scopes: list<utf8> | null` to every collection's chunk table) and `migrate_default_ttl_seconds` (adds `default_ttl_seconds: int64 | null` to `_archon_collection_meta`). `migrate_expires_at_and_scopes` is NOT triggered at server startup — operators must run `POST /collections/{name}/migrate` for each collection after upgrading to E2a before using TTL or scopes features. Until migrated, TTL and scope data is silently omitted (the store detects un-migrated columns and omits the keys from ingest rows entirely; the columns are absent, not stored as null). Corrected 2026-11-01: `migrate_default_ttl_seconds` should not have waited for the route, because every metadata write names the `default_ttl_seconds` column and a store without it failed those writes inside LanceDB; it now runs at every server start (see "[next release] — startup migrations add `default_ttl_seconds`, `description_source` and `description_status` to the collection metadata table (2026-11-01)"), and `POST /collections/{name}/migrate` is a no-op for that spec. `GET /collections/{name}/migrations/pending` returns both specs for un-migrated collections; `GET /status` `collections_schema_behind` reflects the count.

2. **`POST /ingest` and `POST /ingest/directory` gain `chunk_ttl_seconds?: int | null` and `chunk_scopes?: list[str] | null`** — additive optional fields. `chunk_ttl_seconds` ∈ [1, 2^31-1]; `chunk_scopes` 0–100 items × 1–255 chars. Validation: `chunk_ttl_seconds=0` or negative → 422; scope string > 255 chars or > 100 items → 422. `chunk_scopes=[]` (explicit empty list) is normalized to `null` by the pipeline (no storage difference). Existing calls without these fields are completely unaffected.

3. **`PATCH /collections/{name}` gains `default_ttl_seconds?: int | null`** — additive optional field. Sets the collection-level TTL default; `null` clears it. When set, newly ingested chunks without a per-request `chunk_ttl_seconds` inherit `expires_at = ingest_time + default_ttl_seconds`. Forward-only: PATCH does NOT retroactively update existing chunks. Strict-validating clients on `PatchCollectionBody` must add this nullable field.

4. **New `GET /collections/{name}/expiring?within_hours={n}` endpoint** — cursor-paginated list of chunks expiring in the next `within_hours` hours (`within_hours` ∈ [1, 8760]); returns `ExpiringChunksResponse`. Additive — no existing endpoints modified.

5. **`POST /search` and `POST /explain` gain `scope_filter?: str | null`** — additive optional field. `null` (default) = no scope filtering; exact value = only chunks with that exact tag in `scopes`; trailing `*` = prefix wildcard match. Unscoped chunks (`scopes = null`) always match any `scope_filter`. Invalid patterns (bare `*`, leading `*`, mid-string `*`, multiple `*`) → 400. 400 body: `{"detail": {"code": "invalid_scope_filter", "message": "..."}}` (wrapped in a `detail` envelope, same pattern as `graph_communities_not_built`). `scope_filter` + any `graph_mode` value → 422. Strict-validating clients on `SearchRequest` and `ExplainRequest` must add this nullable field.

6. **`GET /status` maintenance sub-object gains `expired_chunk_count: int` and `last_expired_pruned_at: str | null`** — `expired_chunk_count` is always an integer (never null); reflects the live point-in-time count of chunks with `expires_at < now_utc` in the caller-visible collection tables (note: counts span all namespaces sharing a collection table — the namespace parameter is accepted for API symmetry only; all tenants in a shared-table collection contribute to the count). `last_expired_pruned_at` is null until the first prune pass. Strict-validating clients on `MaintenanceStatusDetail` must add both fields.

7. **`GET /collections/{name}/documents` items gain `scopes: list[str]`** — present after E2a migration (empty list when the document has no scoped chunks; absent on un-migrated collections where the `scopes` column has not been added yet). Strict-validating clients on `DocumentInfoItem` must add this field.

8. **MCP tools updated** — `ingest_file` and `ingest_directory` gain `chunk_ttl_seconds: int | null` and `chunk_scopes: list[str] | null`; `search`, `search_with_context`, and `explain` gain `scope_filter: str | null`. MCP tool-level validation mirrors the REST rules. All changes are additive — callers that do not pass these parameters are unaffected.

**Operator runbook for migration**: after upgrading to E2a, run `POST /collections/{name}/migrate` (or `archon-search collection migrate <name>`) for each collection before using TTL or scopes features. All five existing v0 startup migrations are unaffected. The schema bump adds two migration specs at `introduced_at=1`; `migrate_expires_at_and_scopes` is NOT applied at server startup (unlike the five v0 migrations) — explicit per-collection migration is required for it. Corrected 2026-11-01: `migrate_default_ttl_seconds` is applied at every server start (see the startup-migrations entry of that date).

**Migration**: no action required for existing callers that do not use TTL or scopes. Run `POST /collections/{name}/migrate` for each collection when you are ready to use E2a features. Strict-schema validators should add the new optional fields to their type stubs; regenerate from `GET /openapi.json`.

---

### [next release] — E2a BE-4: `PATCH /collections/{name}` `embedding_model` field is now optional

**Surface**: `PATCH /collections/{name}` request body (`PatchCollectionBody`).

**Change**: `embedding_model` was previously a required `string` field. It is now an optional `string | null` field (default `null`). Callers that always provide `embedding_model` are completely unaffected. Sending `embedding_model: null` or omitting the field entirely skips the embedding-model state machine — only the newly-added `default_ttl_seconds` field is applied when provided.

**Migration**: no action required for existing callers that always supply `embedding_model`.

---

### [next release] — E1b: `graph_mode` extended to `"local"` and `"global"`; `StatusCollectionEntry` gains community stats (all additive)

**Surface**: `POST /search` request; `GET /status` response (`StatusCollectionEntry`); `GET /openapi.json` schema; MCP `search` tool.

**Additive changes** (non-breaking for tolerant JSON consumers; breaking for strict-schema validators with `extra="forbid"`):

1. **`SearchRequest.graph_mode` extended from `"naive" | null` to `"naive" | "local" | "global" | null`** — the two new string literals `"local"` and `"global"` activate community-based retrieval modes. Clients that already pass `graph_mode="naive"` or omit the field are completely unaffected. Clients with strict-schema validators that enumerate the allowed literals must add `"local"` and `"global"`. When either new value is supplied and `[graph] enabled = false`, the server returns `422`; callers that always omit `graph_mode` are unaffected.

2. **`GET /status` `StatusCollectionEntry` gains `community_count: int` and `last_built_at: str | null`** — always present (zero and null when communities have not been built or when graph is disabled). Strict-validating clients must add these fields to their `StatusCollectionEntry` type stubs. Tolerant clients are unaffected.

3. **`GET /status` `GraphCollectionStats` gains `community_count: int` and `last_built_at: str | null`** — same semantics as (2), scoped to the per-collection entry inside `graph.collections`. Strict-validating clients must update their `GraphCollectionStats` stubs.

4. **New auxiliary LanceDB table** — when `[graph] enabled = true`, `CommunityBuilder.build()` creates a `_archon_graph_{col}_communities` table per collection (triggered via `archon-search graph build-communities <COLLECTION>`). This is auxiliary/internal, never exposed via REST or MCP pagination. Deployments without `graph.enabled = true` are completely unaffected.

**Migration**: no action required for tolerant JSON consumers. Strict-schema validators should add `"local"` and `"global"` to `SearchRequest.graph_mode`, `community_count: int` to `StatusCollectionEntry` and `GraphCollectionStats`, and `last_built_at: str | null` to both. Regenerate from `GET /openapi.json`. To use the new modes: install `archon-search[graph]`, set `[graph] enabled = true`, re-ingest, then run `archon-search graph build-communities`.

---

### [next release] — E1a: graph tables, `SearchRequest.graph_mode`, `SearchResponse.graph_expansion_applied` (all additive)

**Surface**: LanceDB auxiliary tables (internal); `POST /search` request and response; `GET /status` response; MCP `search` and `search_with_context` tools.

**Additive changes** (non-breaking for tolerant JSON consumers; breaking for strict-schema validators with `extra="forbid"`):

1. **Auxiliary LanceDB graph tables** — when `[graph] enabled = true`, two new LanceDB tables are created per collection after ingest: `_archon_graph_{col}_nodes` and `_archon_graph_{col}_edges`. These are auxiliary to the main chunk table and are never exposed via REST or MCP pagination. Deployments that do not set `[graph] enabled = true` are completely unaffected — no tables are created and no startup overhead occurs.

2. **`SearchRequest` gains `graph_mode: "naive" | null = null`** — additive optional field. Existing clients that omit the field continue to receive unmodified behaviour. Strict-schema validators that use `extra="forbid"` on `SearchRequest` must add this nullable field. When `"naive"` is supplied and `[graph] enabled = false`, the server returns `422`; callers that always omit `graph_mode` are unaffected.

3. **`SearchResponse` gains `graph_expansion_applied: bool`** — always present (default `false`). Strict-schema validators must add this boolean field to their `SearchResponse` type stubs. Tolerant clients are unaffected.

4. **`GET /status` gains `graph: GraphStatusDetail | null`** — `null` when `[graph] enabled = false`. When the graph is enabled, the field contains `{enabled: true, node_count: int, edge_count: int, collections: [{collection, node_count, edge_count}]}`. Strict-validating clients must add `graph` to their `StatusResponse` type stubs.

5. **MCP `search` tool gains `graph_mode: str | null = null`** — additive optional parameter. Existing callers are unaffected.

6. **MCP `search_with_context` returns `{error, code: "graph_mode_not_supported"}` when `graph_mode` is non-null** — guard behaviour; callers that do not pass `graph_mode` are unaffected. **Superseded (2026-11-08)**: the tool has no `graph_mode` argument at all and the `graph_mode_not_supported` code is gone; see the entry "MCP `search_with_context` has no default collection and no `graph_mode`" above.

**Migration**: no action required for tolerant JSON consumers or existing deployments without `[graph] enabled = true`. To opt in: install `archon-search[graph]`, set `[graph] enabled = true` in TOML, and re-ingest collections. Strict-schema validators should add `graph_mode: "naive" | null` to `SearchRequest`, `graph_expansion_applied: bool` to `SearchResponse`, and `graph: GraphStatusDetail | null` to `StatusResponse` type stubs; regenerate from `GET /openapi.json`.

---

### [next release] — E0e: `POST /search` multi-collection + filters now supported; `SearchResponse` gains `applied_filters`

**Surface**: `POST /search` REST endpoint.

**Behaviour change** (previously-rejected requests now succeed — non-breaking for well-behaved clients):
- `POST /search` with both `collections` and `filters` no longer returns `422 "filters are not supported for multi-collection search in v1"`. The filters are applied per-leg to the multi-collection fan-out. Clients that relied on this 422 as a guard must update their error-handling logic.

**Additive change** (non-breaking for tolerant JSON consumers):
- `SearchResponse` gains `applied_filters: SearchFilters | null` — echoes the parsed, normalised filters from the request; `null` when no filters were submitted. Present on both single-collection and multi-collection response paths. Strict-validating clients must add this nullable field to their response schemas.

---

### [next release] — E0d: `POST /ingest` gains 413 response; `IngestResult.code` field added; MCP `IngestResultSchema` gains `code` field

**Surface**: `POST /ingest` REST response; `IngestResult` domain dataclass; MCP `ingest_file` and `ingest_directory` tool return shapes (`IngestResultSchema`).

**Breaking changes**:

1. **`POST /ingest` now returns HTTP 413 when a single-file path exceeds `[ingest].max_file_mb`** — when `max_file_mb > 0` is configured and a single-file path in the request body exceeds the limit, the route returns `413 Request Entity Too Large` with `{"detail": {"code": "file_too_large", "message": "File size X MB exceeds the configured limit of Y MB (\`[ingest].max_file_mb\`). Raise the limit in \`archon-search.toml\` or split the file."}}` BEFORE any job is created. The `detail` is the structured `{code, message}` object used by the rest of the API's structured errors. Clients that assume `POST /ingest` always returns `202` or `400`/`503` must add handling for `413`. The 413 only fires when `max_file_mb > 0` (opt-in); the default (`max_file_mb = 0`) is unchanged — all ingest submissions return `202`. Directory paths are never checked at the route level (413 does not apply). `documents`-payload requests were not checked either when this entry was written; the S293 entry above supersedes that — they are now checked per document, in the same release.

**Additive changes** (non-breaking for tolerant JSON consumers; breaking for strict-schema validators with `extra="forbid"`):

2. **`IngestResult` domain dataclass gains `code: Literal["file_too_large"] | None = None`** — `None` on success; `"file_too_large"` when the pipeline size guard fires. This field flows through `GET /jobs/{id}` result dicts (per-file results in directory ingest jobs) and the MCP tool return value. Clients that reconstruct `IngestResult` objects from raw dicts must add the `code` field or allow unknown fields.

3. **MCP `IngestResultSchema` gains `code: Literal["file_too_large"] | None = None`** — mapped from `IngestResult.code` by `from_result()`. Strictly-validating MCP clients with `extra="forbid"` on the schema must add the `code` field. Tolerant clients are unaffected. MCP `ingest_file` tool returns `{status: "error", code: "file_too_large", error: "<message>"}` when the size guard fires.

**Migration**:
- Item 1: If your client checks `POST /ingest` response codes, add a `413` case. The response body `detail` is a structured object `{"code": "file_too_large", "message": "<human-readable>"}` — read `detail.message` for display and `detail.code` for programmatic handling. (Note the `400` on the same route still returns a plain-string `detail`.) No migration needed if `max_file_mb` remains `0` (the default).
- Items 2 and 3: Purely additive if you tolerate unknown fields. For strict schemas, add `code: "file_too_large" | null` to your `IngestResult` / `IngestResultSchema` type stubs (`str | null` is acceptable for tolerant consumers).

---

### [next release] — E0c: `top_k` OpenAPI schema change; 422 envelope change for fanout and top_k validation; additive `search` sub-object on `GET /status`; new `GET /collections/{name}/documents` endpoint

**Surface**: `POST /search`, `POST /explain` request schemas; `GET /status` response; `GET /collections/{name}/documents` (new endpoint); MCP `list_documents` tool.

**Breaking changes**:

1. **`top_k` OpenAPI `maximum` constraint removed from the schema definition** — `SearchRequest.top_k` and `ExplainRequest.top_k` previously carried a static `le=100` Pydantic `Field` constraint that appeared in the generated OpenAPI schema as `"maximum": 100`. This constraint has been removed from the Pydantic model. The upper-bound check is now applied at runtime in the route handler body using `config.top_k_max` (default `100`). The schema in `GET /openapi.json` no longer carries `"maximum": 100` on the `top_k` field. Generated clients that relied on the static OpenAPI `maximum` annotation for client-side range validation must update their type stubs — the server still enforces the limit, but the schema no longer communicates it statically.

2. **422 error envelope change for fanout and `top_k` bound violations** — previously, `len(collections) > max_fanout` and `top_k > 100` were caught by Pydantic `@model_validator` and `Field(le=…)` respectively, producing a standard Pydantic validation-error list `{"detail": [{"loc": [...], "msg": "...", "type": "..."}]}`. Both checks now run in the route handler body and return a `JSONResponse` with `status_code=422` and `{"detail": "..."}` body, producing a plain-string detail `{"detail": "collections length exceeds maximum of N"}` or `{"detail": "top_k N exceeds operator-configured maximum of M"}`. Clients that parse `response.json()["detail"]` as a list will see a different shape. Clients that only check `status_code == 422` and display the body verbatim are unaffected.

**Additive changes** (non-breaking for tolerant JSON consumers; breaking for strict-schema validators):

3. **`GET /status` gains `search: SearchStatusDetail | null`** — `StatusResponse` gains an optional `search` sub-object: `{"max_fanout": int, "top_k_max": int}`. Both fields always reflect the live `SearchConfig` values (TOML overrides or defaults). Strictly-validating clients with `extra="forbid"` must add `search` to their `StatusResponse` type stubs. Tolerant clients are unaffected.

4. **New `GET /collections/{name}/documents` REST endpoint** — cursor-paginated document listing: `limit` (1–200, default 50), `cursor` (opaque, `None` to start from the beginning). Returns `{"items": [DocumentInfoItem…], "next_cursor": str | null, "total": int}`. Additive — no existing endpoints are modified. Clients that enumerate allowed routes must add this path.

5. **MCP `list_documents` gains optional `cursor` parameter** — the tool now accepts `cursor: str | None = None` in addition to the existing `collection` and `limit` parameters. Additive — existing calls without `cursor` are unaffected.

**Migration**:
- For items 1 and 2: if your client-side schema set `maximum: 100` on `top_k` from the OpenAPI snapshot, remove that static constraint. For fanout (`len(collections)`) and `top_k` bound violations specifically, the 422 `detail` value changed from a Pydantic validation-error list to a plain string — update client code that parsed `detail` as a list for these specific errors. Other Pydantic validation errors (e.g. wrong field type for `top_k`) still produce the list shape. Alternatively, regenerate client types from the updated `GET /openapi.json` snapshot.
- For item 3: regenerate client types from `GET /openapi.json` or add `search: { max_fanout: int, top_k_max: int } | null` to your `StatusResponse` type stubs.
- For items 4 and 5: purely additive; no migration required.

---

### [next release] — E0b: additive fields on SearchResponse, StatusResponse, StatsResponse; new FAILED_EXPIRED job status

**Surface**: `POST /search`, `GET /status`, `GET /telemetry/stats` REST responses; MCP `search` and `search_with_context` tool returns; `JobStatus` enum.

**Additive changes** (non-breaking for tolerant JSON consumers; breaking for strict-schema validators with `extra="forbid"`):

- `POST /search` and MCP `search`/`search_with_context` responses gain `expansion_used: bool` and `expansion_warning: str | null`. `expansion_used = hyde_applied OR rag_fusion_applied`. `expansion_warning` is non-null when expansion was requested but failed (fell back to the original query embedding).
- `GET /status` response gains `hyde: HydeStatusDetail | null` (present when `[hyde].enabled = true`), `rag_fusion: RagFusionStatusDetail | null` (present when `[rag_fusion].enabled = true`), and `failed_expired_ingest_count: int` (namespace-scoped — counts only `IngestJob` failures in the authenticated namespace). Each detail object has `key_available: bool`.
- `GET /telemetry/stats` response gains `truncated_count: int` — count of log entries where `result_doc_ids` was trimmed to 8 KB by the writer (since D8). Entries written before E0b have `truncated=None` and are not counted.
- `JobStatus` enum gains `FAILED_EXPIRED = "FAILED_EXPIRED"`. A terminal state for ingest jobs that aged past `retry_max_age_hours` or exhausted all retry attempts. `GET /jobs?status=FAILED_EXPIRED` is a valid filter. All five `_TERMINAL_STATUSES` definitions are updated to include this value.

**Migration**: no changes required for tolerant JSON consumers. Clients that exhaustively switch/match on `JobStatus` must add a case for `FAILED_EXPIRED`. Clients with strict-schema validators (`extra="forbid"`) must add the new fields to their schemas. Regenerate client types from `GET /openapi.json` (the snapshot in `tests/server/openapi_snapshot.json` has been updated).

---

### [next release] — E0b FE-2: `export --wait` and `backup --now --wait` exit codes changed; `--timeout` option added

**Surface**: `archon-search export --wait` and `archon-search backup --now --wait` CLI commands.

**Breaking changes**:
1. `archon-search export --wait` previously exited with code `1` when the job status was `FAILED`. It now exits `2` on `FAILED` or `FAILED_EXPIRED`. Callers that relied on exit code `1` to detect export failure must update to check exit code `2`.
2. `archon-search backup --now --wait` previously exited with code `1` when any backup job status was `FAILED`. It now exits `2` on `FAILED` or `FAILED_EXPIRED`. Same migration requirement.
3. Both commands previously had no timeout — they polled indefinitely. They now exit `0` on timeout (with a recovery hint on stderr) after the `--timeout` duration (default 300 s).

**New behavior summary for both commands**:
- Exit 0 + recovery message on stderr: timed out (job(s) may still be running).
- Exit 0 + success message: job(s) completed successfully (DONE).
- Exit 2 + error on stderr: job confirmed FAILED or FAILED_EXPIRED.
- Exit 1: fatal error (auth failure, network error, HTTP 4xx).

**New `--timeout SECONDS` option** (default 300): controls the maximum seconds `--wait` polls before declaring a timeout. The option is additive and backward-compatible for scripts that do not pass `--timeout`; the only behavioral change is the new finite timeout (previously infinite) and the exit-code changes on FAILED.

**Migration**:
- Scripts that check `exit_code == 1` to detect `export --wait` or `backup --now --wait` failure must update to `exit_code == 2`. Both `FAILED` and `FAILED_EXPIRED` now exit 2.
- A timeout now exits 0; check stderr for the recovery hint string if distinction is required.
- The import command's `--wait` path is explicitly OUT OF SCOPE for E0b — its timeout behavior is noted as tech debt for CLI consistency.

---

### [next release] — E0b FE-1: `maintenance run --wait` timeout exit code changed 1 → 0

**Surface**: `archon-search maintenance run --wait` CLI command.

**Breaking change**: `archon-search maintenance run --wait` previously exited with code `1` when the poll timed out waiting for the maintenance pass to complete. It now exits `0` on timeout and prints a recovery hint on stderr: `"Poll with 'archon-search maintenance status' to check progress."` Callers that relied on exit code `1` to detect timeout must now distinguish between timeout (exit 0 + stderr hint) and success (exit 0, no hint).

**New behavior summary**:
- Exit 0 + recovery message on stderr: timed out (pass may still be running).
- Exit 0 + "Maintenance pass complete." on stdout: pass completed successfully.
- Exit 2 + error on stderr: pass completed with errors (collection-level failures visible via `archon-search maintenance status`).
- Exit 1: fatal error (auth failure, network error, HTTP 4xx).

**New `--timeout SECONDS` option** (default 120): controls the maximum seconds `--wait` polls before declaring a timeout. The option is additive and backward-compatible; existing scripts that do not pass `--timeout` continue to behave as before except for the exit-code change on timeout.

**Migration**: scripts that check `exit_code == 1` to detect a `--wait` timeout must be updated. A timeout now exits 0; check stderr for the recovery hint string `"archon-search maintenance status"` if distinction is required.

---

### [next release] — D7: new `/keys` REST endpoints and `key` CLI commands (additive)

**Surface**: four new REST endpoints under `/keys`; four new MCP tools; new `key` CLI command group.

**New REST endpoints** (all require `Bearer` token):
- `POST /keys` → `201 KeyCreateResponse` — issues a new managed API key; token present once.
- `GET /keys` → `200 KeyListResponse` — lists managed keys; active-only by default.
- `DELETE /keys/{id}` → `200 KeyRevokeResponse` — revokes a managed key; idempotent.
- `POST /keys/rotate` → `200 KeyRotateResponse` — generates a new default key; token present once; returns `409` when `ARCHON_SEARCH_API_KEY` env var is set.

**New MCP tools**: `create_key`, `list_keys`, `revoke_key`, `rotate_key`. MCP tool count: 13 → 17.

**New CLI commands**: `archon-search key create`, `key list`, `key revoke <id>`, `key rotate`.

**New config section**: `[auth]` with `rotate_grace_seconds = 0`.

All changes are **additive** — existing single-key deployments require zero config changes. The `ARCHON_SEARCH_API_KEY` env var and TOML `[namespaces]` tokens continue to work unchanged. No existing REST endpoints, MCP tools, or CLI commands are modified.

**Migration**: none required for existing deployments. Add the four new `/keys` paths to client schemas if strict validation is in use.

---

### [next release] — D6: `CheckStatus` gains `PENDING` and `WARN`; `GET /ready` gains `checks.models`; `GET /status` gains `model_validation`

**Surface**: `GET /ready` and `GET /status` REST responses; `CheckStatus` enum.

- `CheckStatus` now includes two additional values: `PENDING = "pending"` and `WARN = "warn"` (previously only `OK` and `FAIL`). Clients that exhaustively switch/match on `CheckStatus` must add cases for both.
- `GET /ready` `checks` object gains a `models` field (`CheckStatus`): `"pending"` before background model validation completes, then `"ok"` (both probes pass), `"warn"` (provider fallback occurred), or `"fail"` (a model could not load). The top-level `ready: bool` is **NOT** gated on `models` — it remains storage-only, so load balancers keying on `ready` are unaffected.
- `GET /status` gains an optional `model_validation: ModelValidationStatus | null` sub-object (`embedder_ok`, `reranker_ok`, `provider_warnings`, `validated_at`); all fields are `null` while validation is pending.
- Both response changes are additive — permissive clients that ignore unknown fields are unaffected.

**Migration**: add `PENDING` and `WARN` to any exhaustive `CheckStatus` switch/match. Add the `checks.models` and `model_validation` keys to client schema definitions if strict validation is in use. No action required for read-only callers that key only on `ready`.

---

### [next release] — D4: `centroid_incremental_enabled` config field removed

**Surface**: `archon-search.toml` `[database]` section.

- The `centroid_incremental_enabled` field has been removed from `SearchConfig`. The B5 incremental centroid path is now unconditional.
- If present in an existing TOML config, the value is discarded and a WARNING is logged at startup.
- The per-operation full-recompute gate (previously activated by `centroid_incremental_enabled = false`) has been removed. The full-recompute path itself (`recompute_collection_meta`) still exists and fires on `needs_recompute = True` or periodic drift-reset checkpoints.

**Migration**: remove `centroid_incremental_enabled` from your `archon-search.toml`. For operators who never set this flag (or had it set to `true`), there is no functional change — the incremental path was already the default since B5. If you had explicitly set it to `false`, your deployment will now use the B5 incremental centroid path; run `archon-search collection reindex <name>` if you observe centroid drift.

---

### [next release] — D2 job contract: `JobResponse` gains bulk-job subclass fields

**Surface**: `GET /jobs/{job_id}` and `GET /jobs` REST responses (`JobResponse`).

- `JobResponse` now includes four optional nullable fields: `source` (`"user" | "backup" | null`), `collection` (`str | null`), `output_path` (`str | null`), `archive_path` (`str | null`).
- These fields are populated for `ExportJob` and `ImportJob` records; base `IngestJob`, `ReindexJob`, and `DeleteJob` records return them as `null`.
- Additive change. Strict-schema clients will see four new keys; permissive clients are unaffected.

**Migration**: no action required for read-only callers. Add the four keys to client schema definitions if strict validation is in use.

---

### [next release] — D2 status contract: `StatusResponse` will gain a `backup` object

**Surface**: `GET /status` REST response (`StatusResponse`).

- `StatusResponse` will gain an optional `backup: BackupStatusDetail | null` field describing scheduled-backup state (enabled flag, interval, last/next tick, per-collection backup status). Added in a later D2 task; documented here to give clients a heads-up.
- Additive change. Existing callers that ignore unknown fields are unaffected.

**Migration**: no action required for read-only callers. Add the `backup` key to client schema definitions if strict validation is in use, once the field ships.

---

### [next release] — D1/D2 MCP tools: `export_collection` and `import_collection` added (tool count 11 → 13)

**Surface**: MCP tool registry (`create_app`).

- Two new tools registered: `export_collection(collection, output_path="")` and `import_collection(collection, path, force_overwrite=False, ignore_schema_version=False, on_error="fail")`.
- Both tools are **additive** — existing MCP tool consumers are unaffected.
- MCP clients that enumerate the tool list will now see 13 tools instead of 11.

**Migration**: none required.

---

### [next release] — D1 job contract: `progress` field on `JobResponse` and `QUEUED` status

**Surface**: `GET /jobs/{job_id}` REST response (`JobResponse`), `JobStatus` enum.

- `JobResponse` now includes an optional `progress` field (`dict | None`, default `null`). Existing callers that don't reference this field are unaffected; callers that use strict schema validation will now see `progress: null` for job types that don't set it.
- `JobStatus` now includes `QUEUED` as a valid value (between `PENDING` and `RUNNING`). Clients that exhaustively switch on status strings must add a `QUEUED` case.

**Migration**: no action needed for read-only callers. Add `QUEUED` to any exhaustive status switch/match.

---

### [next release] — C7 MCP Pydantic responses: field-narrowing on collection and context tools

**Surface**: MCP tools `list_collections`, `get_collections_meta`, `get_collection_meta`, `update_collection`, `search_with_context`.

All five tools previously returned raw `dataclasses.asdict()` payloads. They now validate return values through explicit Pydantic schemas before serialization. This removes internal/transient fields that were never part of the public contract and renames one field for consistency.

---

**`list_collections` — removed fields + field rename**:
- Removed from every item in the returned list: `centroid_sum`, `mutations_since_recompute`, `needs_recompute`, `described_at_doc_count`, `needs_reindex`, `reindex_job_id`, `namespace`.
- Field **renamed**: `active_embedding_model` → `embedding_model`. Clients that read `active_embedding_model` will receive `undefined`/`null` after this change — update to read `embedding_model`.
- Fields `centroid` and `description_embedding` were already stripped before C7; that behaviour is unchanged.

**Migration**: remove any references to the seven removed fields from client code. Replace `active_embedding_model` with `embedding_model`.

---

**`get_collections_meta` — removed fields + field rename + `description_embedding` is always present**:
- Same removals as `list_collections` above (`centroid_sum`, `mutations_since_recompute`, `needs_recompute`, `described_at_doc_count`, `needs_reindex`, `reindex_job_id`, `namespace`).
- Field **renamed**: `active_embedding_model` → `embedding_model`.
- `description_embedding` was previously absent when `include_description_embedding=false` (the default). It is now always present in the schema, serialized as `null` when not included. Strict-schema clients that reject unknown or null-valued fields must add `description_embedding: list[float] | null` to their type stubs.

**Migration**: replace `active_embedding_model` with `embedding_model`. Tolerate `description_embedding: null` in the default case, or explicitly request it with `include_description_embedding: true`.

---

**`get_collection_meta` — removed fields + field rename**:
- Removed: `centroid`, `centroid_sum`, `mutations_since_recompute`, `needs_recompute`, `described_at_doc_count`, `needs_reindex`, `reindex_job_id`, `namespace`.
- Field **renamed**: `active_embedding_model` → `embedding_model`.
- Previously `centroid` (a raw float vector) was included in the response. It is now absent entirely.
- `description_embedding` was added in B4 to this tool's response. It is now **removed**: `get_collection_meta` uses `CollectionDetailSchema`, which does not include this field. Clients that were reading `description_embedding` from `get_collection_meta` must switch to `get_collections_meta` with `include_description_embedding: true`.

**Migration**: replace `active_embedding_model` with `embedding_model`. Remove references to `centroid` and the internal fields listed above. If you need `description_embedding`, use `get_collections_meta` instead.

---

**`update_collection` — removed fields + field rename**:
- Same removals and rename as `get_collection_meta` above.

**Migration**: same as `get_collection_meta`.

---

**`search_with_context` — context chunk fields removed**:
- Context chunks in `context_before` and `context_after` previously included `start_offset`, `end_offset`, and `custom_score` (only `vector` was stripped in A1). These three transient fields are now excluded from all context chunk items.
- `language` is retained — it was present before C7 and remains in the schema. This is NOT a breaking change.

**Migration**: remove any client-side reads of `start_offset`, `end_offset`, and `custom_score` from context chunk items.

---

**New error code for schema drift**:
- All 11 MCP tools now return `{"error": "<message>", "code": "schema_validation_error"}` when a Pydantic schema validation error is raised during response construction (e.g., a domain dataclass field was added without updating the MCP schema). This replaces a potential silent shape change or unhandled exception.

**Migration**: add handling for `code == "schema_validation_error"` if your client distinguishes error codes.

**Announced in**: this release.

### [next release] — C5 RAG Fusion: additive fields on MCP tool return dicts

**Surface**: MCP tools `search`, `search_with_context`, and `explain`.

**Additive fields** (backward-compatible for tolerant consumers; breaking for strict schema validators):
- `search` and `search_with_context` return dicts gain `rag_fusion_applied: bool` (default `false`), `rag_fusion_queries_used: int` (default `0`), and `rag_fusion_attempted: bool` (default `false`). **Correction (2026-11-03)**: this was never true of the MCP responses at the time: the strict `McpSearchResponse` and `SearchWithContextResponse` carried none of these fields (only telemetry did). The `search` tool gained all three, with `embedding_model` and `applied_filters`, only with the 2026-11-03 entry "MCP `search` response carries REST's fields and a per-result `acl_gate` behind the new `acl_context` argument" above. `search_with_context` still returns only `results`, `hyde_applied`, `expansion_used` and `expansion_warning`; it takes the `rag_fusion` parameter but does not report these fields. **Superseded (2026-11-08)**: `search_with_context` now reports all three, with `embedding_model`, `acl_filtered` and `applied_filters`; see the entry "MCP `search_with_context` is a thin adapter over `SearchService`: it takes `top_k`, `acl_context` and REST's response fields" above.
- `explain` return dict gains `rag_fusion_applied: bool` (default `false`), `rag_fusion_queries_used: int` (default `0`), `rag_fusion_attempted: bool` (default `false`), `rag_fusion_failure_reason: str | null` (default `null`), and `rag_fusion_sub_queries: list[{variant_index, result_count, top_doc_ids}] | null` (default `null`).
- `search`, `search_with_context`, and `explain` tools each gain a new `rag_fusion: bool = false` parameter.

**Migration**: no action required for consumers that ignore unknown fields. Strict schema validators should add these fields to their tool return type stubs.

**Announced in**: this release.

### [next release] — C5 RAG Fusion: additive fields on ExplainResponse

**Surface**: `POST /explain` response (`ExplainResponse`); `POST /explain` request (`ExplainRequest`).

**Additive fields** (backward-compatible for tolerant consumers; breaking for strict schema validators):
- `ExplainRequest` gains `rag_fusion: bool` (default `false`). Clients that validate the request schema strictly must allow this new optional field.
- `ExplainResponse` gains `rag_fusion_applied: bool` (default `false`). Indicates whether the explain used RAG Fusion multi-query decomposition and result fusion.
- `ExplainResponse` gains `rag_fusion_queries_used: int` (default `0`). Number of successful LLM-generated variant searches (not counting the original query).
- `ExplainResponse` gains `rag_fusion_attempted: bool` (default `false`). Indicates whether RAG Fusion generation was attempted (true even if fallback to single-query occurred).
- `ExplainResponse` gains `rag_fusion_failure_reason: str | null` (default `null`). Populated with the error type when RAG Fusion was attempted but fell back.
- `ExplainResponse` gains `rag_fusion_sub_queries: list[RagFusionSubQueryResult] | null` (default `null`). Per-variant result summaries when RAG Fusion succeeded; each entry has `variant_index`, `result_count`, and `top_doc_ids`.

**Migration**: no action required for consumers that ignore unknown fields. Strict schema validators should add all six fields to their `ExplainResponse` and `ExplainRequest` type stubs.

**Announced in**: this release.

### [next release] — C5 RAG Fusion: additive fields on SearchResponse

**Surface**: `POST /search` response (`SearchResponse`); `POST /search` request (`SearchRequest`).

**Additive fields** (backward-compatible for tolerant consumers; breaking for strict schema validators):
- `SearchRequest` gains `rag_fusion: bool` (default `false`). Clients that validate the request schema strictly must allow this new optional field.
- `SearchResponse` gains `rag_fusion_applied: bool` (default `false`). Indicates whether the search used RAG Fusion multi-query decomposition and result fusion.
- `SearchResponse` gains `rag_fusion_queries_used: int` (default `0`). Number of successful LLM-generated variant searches (not counting the original query).
- `SearchResponse` gains `rag_fusion_attempted: bool` (default `false`). Indicates whether RAG Fusion generation was attempted (true even if fallback to single-query occurred).

**Migration**: no action required for consumers that ignore unknown fields. Strict schema validators should add these fields to their `SearchResponse` and `SearchRequest` type stubs.

**Announced in**: this release.

### [next release] — C4 HyDE query expansion: additive fields on SearchResponse and ExplainResponse

**Surface**: `POST /search` response (`SearchResponse`); `POST /search` request (`SearchRequest`); `POST /explain` response (`ExplainResponse`); `POST /explain` request (`ExplainRequest`).

**Additive fields** (backward-compatible for tolerant consumers; breaking for strict schema validators):
- `SearchRequest` gains `hyde: bool` (default `false`). Clients that validate the request schema strictly must allow this new optional field.
- `SearchResponse` gains `hyde_applied: bool` (default `false`). Indicates whether the ANN lookup was driven by a HyDE-generated hypothesis embedding. Clients that validate the response schema strictly must accept this new field.
- `ExplainRequest` gains `hyde: bool` (default `false`). Clients that validate the request schema strictly must allow this new optional field.
- `ExplainResponse` gains `hyde_applied: bool` (default `false`). Indicates whether the ANN lookup was driven by a HyDE-generated hypothesis embedding. Clients that validate the response schema strictly must accept this new field.

**Migration**: no action required for consumers that ignore unknown fields. Strict schema validators should add `hyde_applied: bool` to their `SearchResponse` and `ExplainResponse` type stubs, and `hyde: bool` to their `SearchRequest` and `ExplainRequest` type stubs.

**Announced in**: this release.

### [next release] — C4 HyDE query expansion: MCP `search_with_context` return type change

**Surface**: MCP `search_with_context` tool.

**Breaking change**: The `search_with_context` tool previously returned a bare `list[dict]` (a list of `{result, context_before, context_after}` dicts). It now returns a wrapper object `{"results": list[dict], "hyde_applied": bool}` where `results` carries the same list. This is a **true breaking change** for any MCP client that iterates the return value directly or accesses items by index.

**Migration**: Update consumers to access `response["results"]` instead of iterating the response directly. `response["hyde_applied"]` is the new HyDE status field.

**Announced in**: this release.

### [next release] — C2 language field type change (SearchResult, ScoredSearchCandidate, ExplainResult, ExplainNearMiss)

**Python**: `SearchResult.language`, `ScoredSearchCandidate.language`, `ExplainResult.language`, and `ExplainNearMiss.language` now return `""` (empty string) for legacy/untagged chunks instead of `None`. Update `if result.language is None` guards to `if result.language == ""`.

**REST/JSON**: The `language` field in search and explain responses now serializes as `""` (empty string) instead of `null`. OpenAPI clients must update their type stubs (`nullable: false`, `type: string`).

**Migration**: Replace `if result.language is None` with `if result.language == ""` in any code that checks for an untagged language. REST consumers should expect `""` instead of `null` for the `language` field in `SearchResultSchema`, `ExplainResult`, and `ExplainNearMiss`.

**Announced in**: this release.

### [next release] — C1 per-collection embedding model (schema changes)

**Surface**: REST `GET /collections/{name}` response (breaking rename); `GET /collections/` response (additive); `POST /collections/` request (additive); `PATCH /collections/{name}` (new endpoint); `POST /search` response (additive); MCP (new `update_collection` tool).

**`GET /collections/{name}` — breaking rename + additive fields**:
- `embedding_model` field **renamed** to `active_embedding_model`. Clients that read `embedding_model` will receive `null`/`undefined` — update to read `active_embedding_model`.
- Three new fields added: `pending_embedding_model` (nullable string), `needs_reindex` (bool), `reindex_job_id` (nullable string).

**`GET /collections/` — additive fields**:
- Each `CollectionSummary` entry gains `active_embedding_model: str` and `needs_reindex: bool`. Non-breaking for tolerant consumers.

**`POST /collections/` — additive optional request field**:
- Request body gains optional `embedding_model: str | null`. When provided, the collection is initialized with that model as `active_embedding_model`; when omitted, the global `config.embedding_model` is used. Unknown models return 422.

**`PATCH /collections/{name}` — new endpoint**:
- Updates the embedding model for a collection. Implements the per-collection model state machine: clearing `pending_embedding_model` (when setting the same model as active), setting `pending_embedding_model` (model change requiring reindex), or directly updating `active_embedding_model` (when no data exists yet). Returns `CollectionDetail` (same shape as `GET /collections/{name}`). Dimension validation runs before any state mutation. Returns 404 for unknown collections, 409 when a reindex job is already in progress, 422 for unknown models or dimension mismatches.

**`POST /search` — additive field**:
- `SearchResponse` gains `embedding_model: str`. For single-collection searches this is the collection's `active_embedding_model`; for multi-collection fan-out it is `config.embedding_model` (the global default).

**`PATCH /collections/{name}` — 422 conditions**:
- Returns `422` for unknown models **and** for dimension mismatches (when the requested model produces vectors of a different dimension than the existing index).

**MCP — new `update_collection` tool** (11th tool):
- Accepts `collection_name: str` and `embedding_model: str`. Implements the same state machine as `PATCH /collections/{name}`. Returns the updated `CollectionMeta` dict or `{error, code}` on failure.

**Migration**:
- `GET /collections/{name}` consumers: replace `embedding_model` with `active_embedding_model` in client code. Add handling for the three new fields (`pending_embedding_model`, `needs_reindex`, `reindex_job_id`).
- `GET /collections/` consumers: tolerate the new `active_embedding_model` and `needs_reindex` keys.
- `POST /search` consumers: tolerate the new `embedding_model` key.

**Announced in**: this release.

### [next release] — B5 incremental centroid maintenance (additive internal columns)

**Surface**: `_archon_collection_meta` LanceDB table (internal schema). No public REST or MCP contract change.

**Additive internal columns**:
- `centroid_sum_json` (`utf8`) — JSON-encoded element-wise sum of all chunk vectors; combined with `chunk_count` satisfies `centroid = centroid_sum / chunk_count`. Empty string when unset.
- `mutations_since_recompute` (`int64`) — incremented on every ingest/delete; reset to `0` after a full recompute. `-1` sentinel = pre-B5 row.
- `needs_recompute` (`bool`) — set `True` when incremental maintenance cannot proceed (model mismatch, NaN/Inf in vectors, missing seed sum). Cleared on successful `recompute_collection_meta`.

These columns are **not exposed** via any REST endpoint, MCP tool, or CLI command. They are internal routing metadata. Adding them is **non-breaking** for any public API consumer.

**Mixed-version deployment caveat**: an older binary's `update_collection_meta` uses its own schema (without the three new columns). If that binary performs a delete-then-insert upsert on a table that already carries the new columns, LanceDB's upsert semantics may null out the new columns on the affected row, which the B5 runtime treats identically to `needs_recompute = True` and recovers via a full recompute on next access. Do not run mixed-version deployments without first verifying your LanceDB version's actual upsert behavior. The safe upgrade path is to restart all instances to the same binary version before relying on incremental centroid accuracy.

**Migration**: none required for operators. The three columns are populated lazily on first ingest or reindex after upgrade. Existing collections are treated as `needs_recompute = True` until their first post-upgrade recompute.

**Announced in**: this release.

### [next release] — B4 hybrid collection routing

**Surface**: MCP `get_collection_meta`, `get_collections_meta`, and `list_collections` tools.

**`get_collection_meta` — additive output key (breaking for strict-validating clients)**:
- The single-collection `get_collection_meta` tool now returns `description_embedding: list[float] | null` on the `CollectionMeta` dict. The field is `null` when no embedding has been computed (e.g., immediately after upgrade before the startup migration runs). For **tolerant JSON consumers**: non-breaking additive key. For **strict-validating MCP clients** (`extra="forbid"` schemas): the new key is a true contract change — relax the client schema or handle the new field.

**`get_collections_meta` — additive optional INPUT parameter**:
- Gains an optional `include_description_embedding: bool = False` parameter. When `false` (the default), `description_embedding` is stripped from every `CollectionMeta` in the returned list. When `true`, the field is included. The `description_embedding` field was never present pre-B4, so stripping it by default is safe for existing consumers. Clients that reject unknown MCP tool input parameters may need to be updated to tolerate the new parameter.

**`list_collections` — no change for existing clients**:
- `list_collections` has always stripped `centroid` from the returned dict; it likewise strips `description_embedding`. No behavior change for existing clients — the field was never present.

**REST `/route` shape unchanged**: the routing strategy and description-weight blending are internal to `MultiCollectionRouter`; the `/route` response schema (`{pre_context, pinned_names, routable_names, decomposer_invoked}`) is unchanged.

**Migration**:
- `get_collection_meta` consumers using strict schema validation: add `description_embedding: list[float] | null` to your client-side schema, or relax to tolerate unknown fields.
- `get_collections_meta` consumers: no action needed — `description_embedding` is absent by default. To include it, pass `include_description_embedding: true`.
- To enable hybrid routing: set `[routing] routing_strategy = "hybrid"` and optionally tune `routing_description_weight` (default `0.3`) in `archon-search.toml`.

**Announced in**: this release.

### [next release] — B3 multi-collection search

**Surface**: REST `POST /search` and `POST /explain` (additive responses + request-schema change); MCP `search`/`explain` tools (additive response-shape change for strict clients).

**Request — additive/optional on both surfaces**:
- `POST /search` and the MCP `search` tool gain an optional `collections: list[str]` field for fanning out a single query across multiple collections in one request. `POST /explain` and the MCP `explain` tool gain the same field.

**Request-schema change (REST `/search`)**:
- `SearchRequest.collection` changes from required (`str`) to optional (`str | None = None`). Exactly one of `collection` / `collections` must be supplied. Existing clients that omit `collection` now receive a different 422 message (`"supply either collection or collections"` instead of Pydantic's `"field required"`); clients that explicitly send `collection: null` get the same new error. This is a request-schema behavioral change for clients that relied on the old validation message. The MCP `search` tool preserved its `default_collection` fallback when neither field was supplied; that fallback was removed on 2026-11-03 (see the entry on the MCP `search` default collection).

**Response — additive keys**:
- Every result in `POST /search` / `POST /explain` (REST) and the `search`/`explain` MCP tools gains a `collection` key naming its origin collection. Each response gains an `excluded_collections` list (entries `{"name", "reason"}`) reporting collections dropped from a multi-collection request (e.g. embedding-model mismatch).
- For tolerant JSON consumers (REST), these are non-breaking additive keys. For **strict-validating MCP clients** (schemas with `extra="forbid"`), the new `collection` and `excluded_collections` keys are a true contract change — the same class as A1's additive-key break. Relax the client schema to tolerate the new keys.

**`/explain` multi-collection constraint**:
- `POST /explain` (and MCP `explain`) with `rerank=false` AND more than one collection returns 422 / a `validation_error` with message `"reranking cannot be disabled for multi-collection search in v1"`. Single-collection `rerank=false` is unchanged.

**Announced in**: this release.

### [next release] — B2 (additive): `GET /ready` endpoint and `readiness` field on `GET /status`

**Surface**: REST (additive — new endpoint and new field on existing endpoint).

**Changes**:
- **New `GET /ready` endpoint** (unauthenticated) — returns `{"ready": bool, "checks": {"storage": "ok"|"fail"}}`. HTTP 200 when the storage layer is connected; HTTP 503 with the same `ReadinessResponse` body when not. This is a readiness probe, not a liveness probe — `/health` (`{status, version}`) remains the liveness signal. Both endpoints are unauthenticated and listed in `_EXEMPT_PATHS`.
- **New `readiness` field on `GET /status` response** — `StatusResponse` gains an optional `readiness: ReadinessDetail | None` sub-object containing `storage_connected`, `embedder_warm`, `reranker_warm`, `jobs` (pending/running counts), `collections_indexing`, `collections_failed`, and `watcher.running`. This field is absent (`null`) when the server cannot populate it; tolerant consumers require no migration.

Both changes are **additive and backward-compatible**. Existing consumers of `GET /health`, `GET /status`, or any other endpoint are unaffected.

**Announced in**: this release.

### [next release] — B1 observability: `stage_timings_ms` on `POST /explain` and MCP `explain`

**Surface**: REST `POST /explain` (additive new field), MCP `explain` tool (additive new field in returned dict).

**Change**: When `[observability].stage_timings_enabled = true` (the default), the `ExplainResponse` returned by `POST /explain` and the `explain` MCP tool gains a `stage_timings_ms: dict[str, float]` field containing per-stage blocked-coroutine wall times in milliseconds. When `stage_timings_enabled = false`, the field is absent entirely (not `null`). **Superseded for the MCP `explain` tool (2026-11-09)**: a call over `collections` returned no `stage_timings_ms` until the entry "MCP `explain` over `collections` returns `stage_timings_ms` when stage timings are enabled" above.

This is a **new optional field**; it does not appear on any other endpoint or MCP tool.

**Affected clients**:
- Tolerant JSON consumers (e.g., `response.json()["stage_timings_ms"]` with a `.get()` fallback): no migration needed.
- Pydantic models or other strict-schema validators with `extra="forbid"` on the `ExplainResponse` shape will **reject** responses when timings are enabled. Either relax the model or set `stage_timings_enabled = false` in `archon-search.toml`.

**Migration**:
- To suppress the field: set `[observability] stage_timings_enabled = false` in `~/.archon-search/archon-search.toml`.
- To tolerate it in strict validators: add `stage_timings_ms: dict[str, float] | None = None` to your client-side schema.

**Announced in**: this release.

### [next release] — A2 query-side filters

**Surface**: REST (additive, non-breaking for tolerant JSON consumers); MCP (additive, non-breaking — all new params are optional with sensible defaults).

**REST — additive**:
- `POST /search` request body gains an optional `filters` field (`SearchFilters` object, `null` = no filter). Existing clients that omit `filters` are unaffected.
- `SearchFilters` fields: `file_type`, `source_path_prefix`, `source_path_glob`, `indexed_after`, `indexed_before`, `language`, `include_metadata`.
- **C2 update**: `language` is now an active filter (ISO 639-1/639-3 code or `"unknown"`). Previously rejected with 422 for any non-empty value. Invalid values (not matching `[a-z]{2,3}` or `"unknown"`, or used with multi-collection fan-out) still return 422.

**MCP — additive**:
- `search` tool gains optional kwargs: `include_metadata` (bool, default `false`), `file_type`, `source_path_prefix`, `source_path_glob`, `indexed_after`, `indexed_before`, `language`. All default to `None`/`false`; existing callers passing only `query` and `collection` are unaffected.
- `search_with_context` tool gains the same optional kwargs.
- **C2 update**: `language` is now an active filter; valid ISO codes and `"unknown"` are accepted. Invalid values still return `{error: ..., code: "validation_error"}`.

**Operational — datetime normalization**:
- Date-range filters (`indexed_after`, `indexed_before`) compare lexicographically against the `indexed_at` column using fixed-width UTC format (`YYYY-MM-DDTHH:MM:SS.ffffffZ`). Collections indexed before A2 may contain variable-precision timestamps that produce incorrect date-range results. Run `archon-search collection reindex-metadata <name> --normalize-timestamps` (introduced in this release) to rewrite all rows to the fixed-width format. This command requires the server to be running and routes through `POST /collections/{name}/reindex-metadata`.

**Migration**:
- REST: no migration needed for existing clients — `filters` is optional.
- MCP: no migration needed — new kwargs are optional with defaults.
- Operators using date-range filters on pre-A2 collections: run `reindex-metadata --normalize-timestamps` before relying on date-range filter results.

**Announced in**: this release.

### [next release] — A4 explain endpoint (purely additive)

**Surface**: REST (new endpoint), MCP (new tool), telemetry enum, internal diagnostics, routing.

**Change**: entirely additive — no existing API surface is modified.

- **New `POST /explain` REST endpoint** — returns per-stage retrieval/reranking score breakdown plus optional routing decision. Authenticated identically to all other REST endpoints. All schemas use `extra="forbid"`; unknown request fields produce `422`.
- **New `explain` MCP tool** (10th tool) — same response structure as REST; returns `ExplainResponse.model_dump(mode="json", exclude_none=False)`. When `config` is absent from `create_app`, collectionless calls fall back to `default_collection`. **Superseded (2026-11-09)**: the fallback is gone; see the entry "MCP `explain` has no default collection and no built-in config: without a server configuration it answers `explain failed`" above.
- **New `EndpointKind.explain` enum value** in `telemetry/entry.py` — additive to the `StrEnum`; no existing `EndpointKind` value is changed or removed.
- **New optional fields on `ScoredSearchCandidate`** (`_diagnostics.py`) — `acl: list[str] | None = None` plus A1/A2 metadata fields (`file_type`, `indexed_at`, `updated_at`, `ingested_by`, `language`, `metadata`). All defaulted; existing construction sites are unaffected.
- **Determinism improvement on `MultiCollectionRouter.rank()`** — equal-similarity entries now have a stable ascending-`name` tie-break. Previously the order was undefined for tied scores. This is a determinism fix, not a breaking change; callers that relied on undefined ordering may observe a different (now stable) ordering.

**Migration**: none required. All changes are purely additive. Existing `/search`, `/route`, and MCP tool consumers are unaffected.

### [next release] — A1 metadata schema v1

**Surface**: MCP (breaking for strict-validating clients), REST (additive, non-breaking for tolerant JSON consumers).

**MCP — truly breaking**:
- `search` tool: response result items gain `file_type`, `indexed_at`, `updated_at`, `ingested_by`, `metadata`, `acl`.
- `search_with_context` tool: result items gain the same six keys; `context_before` / `context_after` items gain `file_type`, `updated_at`, `ingested_by`, `metadata`, and **no longer include `vector`** (raw embeddings were never useful at the MCP boundary and inflated payload size by `~dim*4` bytes per neighbor).
- `list_documents`: items gain the same six keys when sourced from rows that carry them.

A1 is the **last** untyped MCP shape break before C7 wraps responses in Pydantic models.

**REST — additive (non-breaking)**:
- `/search` result items gain the same six keys. Tolerant JSON consumers see new fields appear; strict-schema consumers (e.g., generated clients pinned to the older OpenAPI snapshot) must regenerate. (There was no `/search/context` REST endpoint when this was written; **since 2026-11-08** `POST /search-with-context` is the REST counterpart of the MCP `search_with_context` tool, which is listed separately in the MCP section above.)

**New 503 contract on `/ingest` and `/collections` (A5c)**:
- During an active reindex of the same collection, the store may raise `StoreBusyError` after a 30s lock-acquisition timeout. HTTP `POST /ingest` and `POST /collections` now return HTTP 503 with `Retry-After: 30` and `{"error": "store_busy", ...}` synchronously; ingest into a different collection succeeds normally. MCP `ingest_file` and `ingest_directory` surface `StoreBusyError` synchronously as `McpErrorResponse(code="store_busy")`. (A5c closes A1's deferred 503 surface.)

**`X-Ingested-By` header normalization**:
- Missing/empty → `"http"`.
- Canonical values (`cli`, `http`, `watcher`, `reindex`) pass through.
- Legacy `"archon-search-cli"` is normalized to `"cli"` at the boundary — clients that pass legacy and inspect the stored value will now see `"cli"`.
- Unknown values are coerced to `"http"` with a WARNING log (value truncated to 32 chars).

**Migration**:
- MCP consumers: regenerate types or relax strict-mode validation; the new keys are additive on every response item, never replace existing ones.
- REST consumers using tolerant JSON parsing: nothing to do. Strict-typed clients: regenerate from the updated OpenAPI.
- Existing collections: pre-A1 rows continue to read as-is via the read-boundary normalizer (`ingested_by` legacy → `"cli"`, empty `file_type` → `""`, `updated_at` falls back to `indexed_at`). To populate real values on pre-A1 rows, run `archon-search collection reindex-metadata <name>` (requires the server to be running; routes through `POST /collections/{name}/reindex-metadata`).

**Announced in**: this release. No prior deprecation — the impacted MCP shape was never documented as stable.

### [next release] — `POST /search` pipeline-exception behavior (CON-5 / A3)

**`POST /search` pipeline-exception behavior** (`routes_search.py`, CON-5 / A3):
- Pipeline stage exceptions (embedder, store, reranker) now return **HTTP 500** with a **plain-text** body `Internal Server Error` (Content-Type `text/plain`) instead of HTTP 200 with `{results: [], acl_filtered: false}`. The route bare-re-raises the exception; Starlette's `ServerErrorMiddleware` produces the default text response — this is **not** a JSON envelope. Since 2026-11-03 `SearchService` reports the failure and `routes_search.py` returns the same body as a `PlainTextResponse` (wire unchanged). Callers MUST NOT call `.json()` on the 500 response body; doing so will raise a JSON decode error.
- A hung pipeline call now returns **HTTP 504** with `{"detail": "Search timed out"}` after ~30 s (matching the `/route` timeout contract).
- Migration: callers that treated an empty-results 200 as a pipeline-error signal must now handle HTTP 5xx. Callers that already treat 5xx as errors are unaffected.
- The `503` meta-lookup path (`get_collection_meta` raises) is unchanged.
- MCP `search` / `search_with_context` tools are unchanged.

### [next release] — A5a ingest path safety

**Surface**: MCP (behaviour change), REST (additive).

- MCP `ingest_file` and `ingest_directory` previously accepted paths containing `..` segments, empty strings, whitespace-only strings, NUL bytes, and non-absolute paths, and silently followed/resolved them. They now reject those inputs and return `McpErrorResponse(error=..., code="path_unsafe")` with an LLM-readable reason.
- HTTP `POST /collections` and `POST /jobs/ingest` gain a new `400` response (`ErrorDetail`, `detail` prefixed `"path is unsafe:"`) for the same input classes — additive (the `400` was not previously in the OpenAPI schema).

**Migration**: callers must pass absolute paths without `..` traversal. `path: null` (documents-only) ingest on `POST /jobs/ingest` was unaffected when this entry was written; the S293 entry above supersedes that — every `documents[].source_path` now gets the same check, in the same release. Symlinks and absolute-path scope are intentionally NOT validated (deferred to a future `allowed_dirs` feature).

**Announced in**: this release. No prior deprecation — the silent-acceptance behaviour was never documented as stable.

### [next release] — MCP `search` tool response shape

**Surface**: MCP (`mcp.py` `search` tool)
**Change**: `search` tool now returns `{"results": [...], "acl_filtered": bool}` instead of `[{...}, {...}]` (bare list of result dicts).
**Migration**: Update consumers to access `response["results"]` instead of iterating the response directly. `response["acl_filtered"]` provides the ACL filter flag previously unavailable on the MCP surface.
**Announced in**: this release (no prior deprecation period — the old shape was never documented as stable).

### [next release] — D3 migration tooling: new REST endpoints and `STORE_SCHEMA_VERSION` policy

**Surface**: two new REST endpoints on `routes_collections.py`; `GET /status` response (`StatusResponse`).

**New endpoints**:
- `GET /collections/{name}/migrations/pending` — returns `{collection, pending: [MigrationSpec], schema_version}`. Each `MigrationSpec` has `name`, `kind` (`"in_place"`, `"rewrite"`, or `"export_rebuild"`), `description`, and `introduced_at`. Returns `404` for unknown or cross-namespace collections.
- `POST /collections/{name}/migrate` — accepts `{backup_confirmed: bool, dry_run: bool}`. In-place-only migrations return `200` with `{migrations_applied: [name…]}` synchronously; no `MigrationJob` is created. Rewrite migrations require `backup_confirmed: true` (returns `422` without it) and return `202` with a `MigrationJob` job ID. `export_rebuild` migrations always return `422` (execution deferred to D5). `409` when a `ReindexJob` is active for the collection.

**`StatusResponse` additions**:
- `store_schema_version: int` — current `STORE_SCHEMA_VERSION` constant.
- `collections_schema_behind: int` — count of collections whose `schema_version < STORE_SCHEMA_VERSION`.

All changes are additive. Strict-schema clients will see new fields; tolerant clients are unaffected.

**`STORE_SCHEMA_VERSION` bump policy**: increment this constant whenever a structural change to `_schema()` (the shared chunk-table schema) or `_meta_schema()` (the collection-metadata schema) requires existing rows to be migrated. **Exception:** per-collection chunk-table-only changes (e.g. `migrate_acl`) do NOT require a version bump — only changes to the shared `_schema()` or `_meta_schema()` require it. Every bump must also add a corresponding `MigrationSpec` entry to `SearchStore._all_migrations()`. `STORE_SCHEMA_VERSION = 0` for D3 (all five formalised startup migrations have `introduced_at = 0`).

**Migration**: no action required for existing callers. Add the new endpoint paths to client schemas if strict validation is in use. Add `store_schema_version` and `collections_schema_behind` to `StatusResponse` type stubs.

---

### [next release] — D5 maintenance jobs: `IngestJob` base class gains `source`, `source_path`, `collection`, `retry_count` fields (BE-7)

**Surface**: `GET /jobs`, `GET /jobs/{id}`, `POST /jobs/ingest`, `DELETE /jobs/{job_id}` REST responses (`JobResponse`); all IngestJob-family subclasses (`ReindexJob`, `DeleteJob`).

**Changes**:
- `source: str` — moved to `IngestJob` base class with default `"user"`. Previously absent (`null`) for base `IngestJob`, `ReindexJob`, and `DeleteJob` responses. Now serializes as `"user"` for all IngestJob-family types. For `ExportJob`, `ImportJob`, and `MigrationJob`, the Literal type is narrower (`"user" | "backup"`) and is unchanged in practice. **Breaking for strict consumers**: `source` changes from `null` to `"user"` for base ingest, reindex, and delete jobs.
- `source_path: str` — new field on `IngestJob` base; defaults to `""`. Set by the ingest worker when a file ingest job is created. `JobResponse` gains `source_path: str = ""`.
- `collection: str` — moved to `IngestJob` base class with default `""`. Previously `null` for base `IngestJob`, `ReindexJob`, and `DeleteJob` responses. Now serializes as `""` for those types. **Breaking for strict consumers**: `collection` changes from `null` to `""` for base ingest, reindex, and delete jobs.
- `retry_count: int` — new field on `IngestJob` base; defaults to `0`. Incremented by `MaintenanceLoop` on each retry attempt. `JobResponse` gains `retry_count: int = 0`.

**Migration**: update client schemas to accept `source: "user"` (not `null`) for base ingest/reindex/delete job responses, and `collection: ""` (not `null`) for the same. Add `source_path: str` and `retry_count: int` to `JobResponse` type stubs.

**Announced in**: this release.

---

### [next release] — E0b BE-7: ingest job `result` contract changes from `null` to `{"warnings": [...]}`

**Surface**: `GET /jobs/{id}` REST response (`JobResponse.result`); `GET /jobs` list items.

**Changes**:
- `result: null | dict` — previously `null` for all ingest jobs (`FileIngestJob`, `DirectoryIngestJob`) after `DONE`. Now always `{"warnings": list[str]}` where `warnings` is the list of non-fatal warning strings collected during ingest (e.g. oversized ACL sidecar). An empty list (`[]`) means no warnings. **Breaking for strict consumers** that assert `result == null` after a completed ingest job.

**Migration**: relax client checks from `result == null` to `result == null or isinstance(result, dict)`. Add `warnings: list[str]` to `JobResponse.result` type stubs. An empty list is the normal (no-warning) case.

**Announced in**: this release.

---

### [next release] — D5 maintenance jobs: `GET /status` gains `maintenance` field (BE-4, BE-8)

**Surface**: `GET /status` REST response (`StatusResponse`).

**Change** (additive):
- `maintenance: MaintenanceStatusDetail | null` — new nullable field on `StatusResponse`. Present when `app.state.maintenance_loop` is set (always when the server starts normally). `null` only when the maintenance loop is absent (e.g. custom startup without `create_app`).
- `MaintenanceStatusDetail` contains: `enabled: bool`, `last_run_at: string | null`, `next_run_at: string | null`, `collection_health: CollectionHealthEntry[]`.
- `CollectionHealthEntry` contains: `collection: string`, `namespace: string`, `fts_optimized_at: string | null`, `orphans_removed_last_run: int`, `last_retry_at: string | null`, `last_error: string | null`, `mutations_since_recompute: int`, `centroid_recompute_threshold: int`, `meta_chunk_count: int`.
- `collection_health` is namespace-scoped to the caller's API key namespace.

**Additive change**: fully backward-compatible for tolerant consumers. Strict-validating REST clients (`extra="forbid"` schemas) must add `maintenance` to `StatusResponse`.

**Migration**: regenerate client types from `GET /openapi.json`. No behavior changes to existing `GET /status` fields.

**Announced in**: this release.

---

### [next release] — D5 maintenance jobs: new `POST /maintenance/trigger` endpoint (BE-4)

**Surface**: REST API — new route.

**Change** (additive):
- `POST /maintenance/trigger` — new endpoint. Triggers an immediate maintenance pass. Returns `202 Accepted` with `{"status": "triggered"}` when the pass is enqueued. Returns `202 Accepted` with `{"status": "already_triggered"}` when a pass is already pending or running. Requires `Bearer` token (same auth middleware as all other routes).

**Additive change**: no existing endpoints changed. Strict-validating REST clients that enumerate allowed routes must add `/maintenance/trigger`.

**Announced in**: this release.

---

### [next release] — D3 migration tooling: new nullable fields on `JobResponse` (BE-11)

**Surface**: REST (all endpoints that return `JobResponse`: `GET /jobs`, `GET /jobs/{id}`, `POST /jobs/ingest`, `POST /jobs/export`, `POST /jobs/import`, `DELETE /jobs/{job_id}`, `POST /jobs/{id}/resume`)

**Change**: `JobResponse` gains three new nullable fields (default `null`):
- `kind: string | null` — migration sub-kind (`"in_place"`, `"rewrite"`, `"export_rebuild"`); `null` for all non-migration jobs
- `migrations_applied: string[] | null` — list of migration names applied by a `MigrationJob`; `null` for all non-migration jobs
- `backup_confirmed: boolean | null` — whether the operator confirmed a backup before a rewrite migration; `null` for all non-migration jobs

For tolerant JSON consumers: fully additive — no client changes required. For strict-validating REST clients (`extra="forbid"` schemas): the three new keys are a true contract change — relax the client schema or regenerate from the updated OpenAPI snapshot.

**Migration**: regenerate client types from `GET /openapi.json`. No behavior changes to existing job kinds.

**Announced in**: this release.

### [next release] — E2f synonym edges: additive `GraphCollectionStats` fields and `GraphEdgeResponse.relationship_type`

**Surface**: REST `GET /status` (field `graph.collections[].synonym_edge_count`, `graph.collections[].singleton_node_pct`, `graph.collections[].synonym_link_rate`) and `GET /graph/{collection}` (field `edges[].relationship_type`).

**Change**: fully additive — no existing fields are removed, renamed, or have their types changed.

- `GraphCollectionStats` (each entry in `GET /status` → `graph.collections`) gains three new fields:
  - `synonym_edge_count: int = 0` — number of edges with `relationship_type='synonym_of'` in the collection
  - `singleton_node_pct: float = 0.0` — percentage of entity nodes with no edges (isolated nodes)
  - `synonym_link_rate: float = 0.0` — fraction of all edges that are synonym edges (0.0–1.0)
  - Note: `connected_component_count` was drafted but removed before release (never computed, always returned 0). It is NOT in the schema.
- `GraphEdgeResponse` (each entry in `GET /graph/{collection}` and `GET /graph/cross-collection` → `edges[]`) gains:
  - `relationship_type: str = "related_to"` — the edge's relationship type; `"synonym_of"` for synonym edges, `"related_to"` for all pre-E2f edges

For tolerant JSON consumers: fully additive — no client changes required. For strict-validating REST clients (`extra="forbid"` schemas): the new keys are a true contract change — relax the client schema or regenerate from the updated OpenAPI snapshot.

**Migration**: regenerate client types from `GET /openapi.json`. No behavior changes to existing graph traversal or search.

**Announced in**: this release.

---

### [next release] — S310: namespace key collections now stored under the caller's namespace (not `default`)

**Surface**: `POST /ingest`, `GET /collections`, `POST /search` — multi-namespace deployments only.

**Change**: `SearchStore.ingest_chunks` was dropping the `namespace` parameter on its internal meta write, causing every collection to be stored with `namespace='default'` regardless of the bearer token used. Fixed in commit `ddc78995`. Going forward, a collection ingested via a namespace key is stored under that key's namespace.

**Impact on existing deployments**: collections ingested by a namespace key before this fix have their `CollectionMeta.namespace` persisted as `'default'`. After upgrading:
- `GET /collections` with the namespace key still returns `[]` for those collections.
- `POST /search` with the namespace key still returns 404 for those collections.
- The default key can still see and search them (the data is not lost).

**Migration** (per affected collection):
1. Note the collection name.
2. Delete it via the **default** key: `DELETE /collections/{name}` — this removes the stale meta row. The chunk data in LanceDB is also dropped, so you must re-ingest.
3. Re-ingest using the **namespace key**: `POST /ingest` with the namespace bearer token. The collection will now be stored under the correct namespace.

There is no in-place namespace update API; the delete + re-ingest path above is the only option.

**Announced in**: this release.

---

### [next release] — brief 270: `BackupTriggerResponse.queued` changed from `list[string]` to `list[QueuedBackupJob]`

**Surface**: REST `POST /backup/trigger` response body field `queued`.

**Change**: `queued` was `string[]` (bare job IDs); it is now `QueuedBackupJob[]` where each entry has:
- `collection: string` — the collection name being backed up
- `job_id: string` — the job ID to track

The `skipped` field is unchanged.

For tolerant JSON consumers: the array element type changed from `string` to `object` — this is NOT additive; clients iterating `queued` as strings will break. For strict-validating REST clients: regenerate from the updated OpenAPI snapshot.

**Migration**: update any client that reads `response.queued[i]` as a string to read `response.queued[i].job_id` for the job ID and `response.queued[i].collection` for the collection name.

**Announced in**: this release.
