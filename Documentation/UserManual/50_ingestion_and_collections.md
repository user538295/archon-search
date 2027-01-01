**Purpose**: Ingest documents and manage collections.
**Audience**: End users / operators
**Status**: Stable
**Last reviewed**: 2026-12-30 / **Next review**: 2027-07-29

# Ingestion and collections

## Principles

1. **A "collection" is a named index over one source path.** A configured folder is named after the folder (`archon_search.sync.path_to_collection_name`); folders that share a folder name take longer ones (`/a/docs` and `/b/docs` become `a_docs` and `b_docs`; `b/docs` added beside a configured `a/docs` becomes `b_docs` and `a/docs` stays `docs`). A folder keeps the name it first got while it stays in the config: a restart, a sync, `collection add` and removing another folder rename nothing. The names are recorded in `<db_path>/folder_names.json`. With watching on, an added folder is watched at once and a deleted one is no longer watched (see [Watcher behavior](#watcher-behavior)).
2. **Two collection lists.** `[collections].collections` are normal collections; `[collections].pinned_collections` are always included in every search regardless of routing. Pinned-only collections cannot be removed without first unpinning: the server refuses the delete for every key.
3. **Only `sync` is incremental.** `archon-search sync` consults the indexing-state store, skips already-indexed files, and resets stale `IN_PROGRESS` entries to `PENDING` for crash recovery (`sync.py:_reset_stale_in_progress`). By contrast, `archon-search ingest` submits an async `POST /ingest` job that re-processes every file under the path with no state-store consultation. Use `collection reindex` to read every file of the collection's folder again. A reindex, sync or watcher read keeps each file's tags and expiry date (see [TTL and scoping](130_ttl_and_scoping.md#what-a-re-read-keeps)).
4. **The watcher is opt-in.** Set `[collections].watch = true` to keep the index in sync with on-disk changes via watchdog (`archon_search/watcher.py`, `sync.py`).
5. **Chunk-size changes trigger reindex.** If `chunk_size` differs from the value previously used for a collection and `auto_reindex_on_chunk_size_change = true` (default), affected collections rebuild on the next start.

> **Write commands require a running server.** All CLI write commands (`ingest`, `sync`, `collection add/remove/update/reindex/reindex-metadata/migrate/set-description/clear-description/describe`, `export`, `import`) are HTTP proxies — they submit jobs to a running `archon-search serve` and accept `--api-url` / `--api-key` instead of `--config`. On a refused connection they exit `1` with `archon-search serve is not running. Start it first with: archon-search serve` (`_SERVER_NOT_RUNNING_MSG`); if the server is reachable but still loading models or running its startup sync, the message is instead `archon-search is starting up. Please wait for it to finish loading models, then retry.` — see `cli/_helpers.py:_server_connect_fail_msg` and [`100_jobs_and_async_operations.md`](./100_jobs_and_async_operations.md) for the full probe logic. For a custom `--api-url`, a probe failure always returns the not-running message immediately (never consults the local service manager). See [`40_running_the_server.md`](./40_running_the_server.md).

## Supported file types

`archon-search` routes each file to a format handler by extension (`archon_search/parser.py`). `markitdown` is a **core** dependency, so Office formats work on a fresh install with no extra steps.

| Extension(s) | Category | Handler |
|---|---|---|
| `.md` `.txt` `.py` `.js` `.ts` `.go` `.rs` `.java` `.sh` `.yaml` `.yml` `.json` `.toml` `.csv` `.tsv` | Plain text | built-in (`Path.read_text`) |
| `.html` `.htm` | HTML | trafilatura |
| `.pdf` | PDF | docling |
| `.docx` `.pptx` `.xlsx` | Office (Open XML) | markitdown |
| `.xls` | Legacy Excel | markitdown |
| `.rtf` | Rich Text | markitdown |
| `.epub` | E-book | markitdown |
| `.eml` | Email (RFC 822) | markitdown |
| `.msg` | Outlook message | markitdown |
| `.png` `.jpg` `.jpeg` `.tiff` `.tif` `.bmp` `.webp` | Images | docling (OCR) |
| *(any other extension)* | Fallback | built-in (`Path.read_text`) |

**Notes:**
- `.doc`, `.ppt`, and `.odt` are **not** in the Office handler — markitdown has no converter for these formats (`UnsupportedFormatException`). They fall through to the plain-text fallback and are read as raw UTF-8 with `errors="replace"`, producing garbled binary output. Convert them to their Open XML equivalents (`.docx`/`.pptx`) or `.pdf` before ingesting.
- `.gif` falls through to plain-text and produces garbage — OCR on a single animation frame would be misleading, so it is intentionally excluded from the image handler.
- `.svg` also uses the plain-text fallback, but yields readable SVG/XML markup (indexable, though it contains XML tags rather than prose).
- `.rtf` is handled by markitdown but may return raw RTF control codes rather than extracted prose.
- trafilatura is not bundled — install it separately (via the wizard or `uv pip install trafilatura`); HTML ingestion fails on a bare `uv sync --dev` without it.

## Large files and the size guard

Ingestion has a default size ceiling of 100 MiB per file (`[ingest].max_file_mb`; before 2026-10-25 the default was unlimited). Large PDFs (research papers, 500-page manuals, ebooks) up to that size ingest successfully — docling materialises the document in memory, so RAM during conversion scales with document size. That conversion happens in a separate worker process (see [Parse memory](#parse-memory-pdfs-and-images) below), so it does not permanently inflate the server. Raise the guard for bigger files, lower it on memory-constrained hosts, or set `0` for no limit:

```toml
[ingest]
max_file_mb = 100   # default 100 MiB; 0 = unlimited (no size guard)
```

The guard fires **before** parsing at two levels (`archon_search/config.py`, `pipeline.ingest_file()` and `services/ingest_service.py`):

- **Single-file `POST /ingest`** over the limit → HTTP **413** with an actionable message naming the file size, the configured limit, and how to fix it (`code="file_too_large"`); no job is created, no partial indexing occurs. MCP `ingest_file` refuses with `{"error": <same message>, "code": "file_too_large"}`, and an inline document over the limit refuses the whole request on all three interfaces.
- **Directory ingest / batch** → oversized files do not fail the whole job; each is listed with `code="file_too_large"` (in the job result, or in the MCP results) and other files continue.

The CLI performs no local size check — it prints the server's 413 message and exits `1`.

**Other per-file limits.** A PDF or image conversion has no time bound by default (`[ingest].parse_timeout_seconds = 0`), so a large file or a slow machine never loses a document. Set `parse_timeout_seconds` to a positive value to bound it by that plus `parse_timeout_seconds_per_mb` (10) per MiB of the file; on timeout that one document fails with a sanitized error and the parse worker is replaced. Without a bound, a wedged conversion holds the parse worker and (for REST and MCP ingest) its admission slot until the server restarts; set the bound if agents or untrusted users ingest PDFs. A zip-based Office file (docx, pptx, xlsx, epub) is refused before it is opened when its central directory lists more than `max_zip_entries` (10000) entries or more than `max_zip_uncompressed_mb` (512) MiB uncompressed. Only regular files are read: a symlink to a file given as the ingest `path`, a FIFO or a device is refused (a FIFO or device is reported as not a file or directory). On macOS docling runs on the CPU, so a large scanned PDF is slow (about 3.8 s per MiB measured on an Apple M-series Mac).

**What a directory ingest walks.** Directory ingest does not index hidden directories (names starting with `.`; it only opens credential ones such as `.ssh` to count their files as skipped), `node_modules`, `__pycache__`, `venv` or `site-packages`, and files in them are not indexed (this changed on 2026-10-25; point `path` at the file itself or at a directory outside them to index such files). A tree with more than `[ingest].max_discovered_files` (100000) candidate files is refused. One INFO line reports how many files were skipped because they sit in a location the server never reads.

**Concurrency.** At most `[ingest].max_concurrent_tasks` (4) ingests run at once: REST and `add_collection` jobs, plus every MCP ingest call, which holds its slot until it ends (so long MCP folder loads can make REST answer busy). A request over the limit is refused with code `ingest_busy` (REST: `503` with a `Retry-After` header) and nothing is created or queued — retry later. A request body over `[server].max_request_body_mb` (32) gets `413` with code `request_body_too_large` before authentication; send large corpora as several `POST /ingest` calls or by path.

**Memory under load (D4).** For large files and large corpora the pipeline flushes embed+write batches incrementally (`_INGEST_CHUNK_BATCH_SIZE = 512` chunks per batch) instead of accumulating all chunks and vectors before the first write. This keeps single-file and directory ingests within a bounded footprint (~2 MB per batch) so they complete on 1 GB containers regardless of corpus size. Batch size is an internal constant, not a config knob. Parse-time memory (docling/markitdown internals) is out of D4's scope — for docling formats it is bounded by the worker recycle described next, and otherwise by the size guard above.

### Parse memory (PDFs and images)

PDFs and images are converted — and images OCR'd — in a **separate worker process**, not in the server. The OCR stack (docling → RapidOCR → onnxruntime) retains native memory on every conversion that nothing in-process gives back, so the worker exits after a fixed number of files and a fresh one takes over; process exit is what returns that memory to the OS.

```toml
[ingest]
max_tasks_per_child = 25   # default; must be >= 1
```

Lower it to cap memory harder, raise it to pay the worker restart (~9 s) less often. Images (not PDFs — PDFs keep docling's own OCR resolution) are OCR'd at their native resolution rather than upscaled 3×, which cuts retained memory further; recognised text was unchanged on the text-bearing image tested, not a guarantee that resolution never affects OCR quality on arbitrary imagery. `max_file_mb` does **not** help here — it measures bytes on disk, and a 200 KB icon can cost hundreds of MB of RAM to OCR.

## Letting a team key ingest by path

A **path** ingest (`archon-search ingest --path`, `POST /ingest` with `path`, `POST /collections/`, the MCP `ingest_file` / `ingest_directory` tools) reads a file **on the server host**, so the server limits where it may read from:

- **Always denied, for every key:** the data directory and the server's own state (keys, config, logs, database, telemetry, backups), `/proc`, `/sys`, `/dev`, and credential files and directories — `.ssh`, `.aws`, `.gnupg`, `.kube`, `.docker`, `.env` and `.env.*`, `.netrc`, `.npmrc`, `.pypirc`, `.git-credentials`, `.pgpass`, private keys (`id_*`, `*.pem`, `*.p12`, `*.pfx`, `*.jks`, and `*.key` files that start with a PEM header), `/etc/passwd`, `/etc/shadow`, browser profiles and macOS Keychains. A symlink to a denied file is denied too, and so is a hard link to a server file or a system file. A hard link to a credential file such as `.env` is denied only when a link with a credential name is in the same directory as the path; one placed in a different directory is not detected.
- **Admin key (the default key):** may read any other path while `[ingest].allowed_roots` is empty (the default).
- **Non-admin keys (namespace keys):** may supply a path **only** when `[ingest].allowed_roots` lists at least one directory, and only inside those directories. With an empty list a non-admin key cannot ingest by path at all. Inline `documents` always work, and so does a single-key deployment (the default key is admin).

To let a team ingest from `/srv/docs/team-a` on a fresh install:

1. Set the roots in `~/.archon-search/archon-search.toml` (absolute paths) and restart the server (the config is read only at startup, see [`40_running_the_server.md`](./40_running_the_server.md#applying-config-changes)):

   ```toml
   [ingest]
   allowed_roots = ["/srv/docs/team-a"]
   ```

2. Create a non-admin key for the team's namespace with the default (admin) key. The CLI uses the key file automatically and prints the token exactly once:

   ```bash
   archon-search key create --namespace team-a --label "team a ingest"
   ```

   The REST equivalent is `POST /keys` with `{"namespace": "team-a"}` (`admin` defaults to `false`; only an admin key can set it to `true`). A `[namespaces]` token in the TOML is also non-admin; it must be at least 32 printable characters.

3. The team ingests with that token (`ARCHON_SEARCH_API_KEY=<token>` or `--api-key`). A path inside the roots works; anything else is refused (REST `400`, MCP `path_unsafe`, with the same text):

   | Situation | REST (`POST /ingest`) | MCP tool |
   | --- | --- | --- |
   | `allowed_roots` empty | `400` `{"detail": "path is unsafe: path-based ingest by this API key needs the operator to set [ingest].allowed_roots; send the content as inline documents instead"}` | `{"error": "<same text>", "code": "path_unsafe"}` |
   | Path outside the roots | `400` `"path is unsafe: outside_allowed_roots"` | `{"error": "path is unsafe: outside_allowed_roots", "code": "path_unsafe"}` |
   | Denied location | `400` `"path is unsafe: denied_location"` | `{"error": "path is unsafe: denied_location", "code": "path_unsafe"}` |
   | Symlink as `path` (a symlink to a file or a dangling link; checked after the two rules above, only the last component, so a symlinked parent or a symlinked directory is fine) | `400` `"path is unsafe: symlink_path"` | `{"error": "path is unsafe: symlink_path", "code": "path_unsafe"}` |

   The same text and code apply to a file *inside* a root that is a denied location. Paths named in `[collections]` are operator-trusted: they skip `allowed_roots`, but the deny list still applies.

**Folder names are reserved.** A key outside the `default` namespace cannot create a new collection under the name (compared case-insensitively) of a folder in `[collections].collections` or `pinned_collections` while nothing is stored under it, by ingest or by import: a REST `POST /ingest` or import job ends `FAILED` with `collection name is not available to this namespace`, and MCP answers `collection_unavailable`. `default` keys, admin adds, syncs and the watcher work as before.

At startup the server logs one WARNING when non-admin keys exist and `allowed_roots` is empty (`non-admin API keys exist but [ingest].allowed_roots is empty: path-based ingest is refused for them (inline documents still work)`). Keys created later are not announced; the refusal itself names the setting.

## CLI commands

### `archon-search ingest`

One-shot ingest of a **file or directory** (`--path`) or of **prepared text** (`--documents`). Submits an async `POST /ingest` job. Give exactly one of the two.

```bash
# Ingest a directory
archon-search ingest --path /Users/me/docs --collection docs

# Ingest a single file (collection name derived from the full filename)
archon-search ingest --path /Users/me/report.pdf     # → collection "report_pdf"

# Ingest and block until the job completes
archon-search ingest --path /Users/me/docs --collection docs --wait

# Only the Markdown files, subfolders included (quote the pattern); they expire in a day and carry a tag
archon-search ingest --path /Users/me/docs --collection docs --glob-pattern '**/*.md' --ttl 86400 --scope team-a

# Send text the server has no file for (for example a server in a container without a mount)
archon-search ingest --documents ./documents.json --collection docs --wait
```

The `--documents` file is on your machine and holds a JSON list such as `[{"text": "...", "source_path": "/notes/a.md"}]`. It is sent as the [`documents`](#rest-equivalents) of `POST /ingest`, so `source_path` names the document and need not exist anywhere.

| Flag | Default | Effect |
| --- | --- | --- |
| `--path PATH` | — | File or directory to ingest (resolved to an absolute path; a symlink to a directory is followed, while a symlink to a file, or a dangling one, is sent as the link and refused with `path is unsafe: symlink_path`). With neither `--path` nor `--documents` the command prints `Error: give path or documents` and exits `1`. |
| `--documents FILE` | — | JSON file with a list of `{text, source_path}` objects. With `--path`, or without `--collection`, it is a usage error (exit `2`). A file that cannot be read, is not JSON or is not a list of objects exits `1`. Neither case sends a request. |
| `--collection NAME` | `path_to_collection_name(path)` | Override the derived collection name; required with `--documents`. An empty name is sent as given and refused by the server. |
| `--glob-pattern GLOB` | every file | Load only the matching files of a directory (sent as `glob_pattern`). `*.md` matches the top level only, `**/*.md` reaches subfolders; quote it so the shell does not expand it. Refused with `--documents` or a file. |
| `--ttl SECONDS` | collection default | Sent as `chunk_ttl_seconds`; the server checks the range. |
| `--scope TAG` | — | Repeatable; the tags are sent as `chunk_scopes`. |
| `--wait` | off | Poll `GET /jobs/{id}` until terminal and print progress. Exits `1` on a non-DONE terminal state, and `3` when the job is done but not everything was added: each such item and its reason is printed on stderr. |
| `--api-url URL` | `http://localhost:8765` | Base URL of the server. |
| `--api-key KEY` | env `ARCHON_SEARCH_API_KEY` or key file | Bearer token for server auth. |

Output (no `--wait`): `Ingest job submitted: <job_id>. Collection: '<name>'` plus a tracking hint. See [`100_jobs_and_async_operations.md`](./100_jobs_and_async_operations.md) for polling patterns.

- If the path does not exist, the server still accepts the request (**202**) and the background ingest job transitions to **FAILED** with `"path does not exist or is not a file/directory: <path>"`, `<path>` being the request's `path` as the server received it (the server's own `~` expansion and symlink resolution are not applied to the message) (other ingest failures report `"ingest failed; see the server log for details"`). The collection remains registered (with `docs=0`); use `collection remove` to clean it up. (The MCP ingest tools instead refuse a missing path with that text and code `path_not_found`, and create nothing.)
- A glob pattern must be relative, without `..`, not empty and not too recursive, else it is refused as `glob_pattern is unsafe: <reason>`; `**/*` counts as no pattern. A pattern matching nothing, or an empty folder, succeeds with nothing added. A retry of a failed folder job uses the same pattern.
- **What "not added" means:** every selected file or document that did not end up stored is listed with its path and reason: parse errors, files over `max_file_mb`, writes that met a busy collection, and items with no text to index (blank prepared text and a directly named blank file included). A blank file found inside a folder does not count. Files the folder rules never select (hidden, binary, credential files, symlinks) are not listed.
- A document loaded again under the same `source_path` is replaced, and loads of one `source_path` that run at the same time leave one copy. Prepared text whose `source_path` is an indexed file's path replaces that file's content, without its `.acl` rule.
- **Older server:** a newer CLI sending `--glob-pattern` to a server that predates it loads the whole folder, because the server ignores the field.

### `archon-search sync`

Submits a server-side `POST /sync` job that re-syncs all configured collections incrementally.

```bash
archon-search sync [--wait] [--api-url URL] [--api-key KEY]
```

Output (no `--wait`): `Sync job submitted: <job_id>. Track progress with: archon-search jobs show <job_id>`. With `--wait`: adds `Sync complete.` on success or exits `1` on failure.

### `archon-search collection list`

Proxies `GET /collections/`. Prints one line per collection, sorted by name: `<name>  docs=<n>  chunks=<n>  status=<status>` (or `No collections found.`). A collection that cannot be searched also shows `not searchable  path=<path>`: a configured folder that was never ingested, for example because its path is wrong. `status` is `pending`, `in_progress`, `done` or `failed` (the recorded sync progress), else `indexed` when the collection has chunks, else `not_yet_indexed`. A new folder appears before it is ingested.

`--json` prints the REST body (an array, `[]` when empty) instead, with the same exit codes; its entries hold `name`, `path`, `namespace`, `description`, `description_source`, `description_status`, `doc_count`, `chunk_count`, `status`, `searchable`, `active_embedding_model`, `pending_embedding_model`, `needs_reindex`, `last_indexed` and `last_described`. A rejected key, an unreachable server, a server error or a malformed body prints a message on stderr and exits `1`.

```bash
archon-search collection list --json | jq -r '.[] | select(.searchable) | .name'
```

When any listed collection shows `docs=0`, the command prints a hint to check the folder path and run `archon-search sync`, pointing to `archon-search jobs list` (then `archon-search jobs show <id>`) and the server log at `~/.archon-search/logs/archon-search.log` (or the equivalent path under `ARCHON_SEARCH_DATA_DIR`) so a failed ingest can be diagnosed. The path is best-effort: the CLI cannot read the server's config, so it will differ if the server sets a custom `[logging].log_file` or has file logging disabled.

### `archon-search collection add <path>`

Registers the path as a collection and enqueues an ingest job. It needs an admin key (any other key gets `Error: this operation requires an admin API key`). The server writes the path to `archon-search.toml` — the CLI writes no TOML. The command returns immediately with a job ID (never freezes the terminal, even for large directories).

```bash
archon-search collection add /Users/me/docs
archon-search collection add /Users/me/docs --wait
```

- `--model <name>` — the new collection's embedding model, from the [supported list](#supported-embedding-models) (default: the server's).
- `--json` — print the job as JSON; with `--wait`, the finished job (progress goes to stderr).
- A collection added under a name starts with no graph data. With watching on, the folder is watched from the answer on (see [Watcher behavior](#watcher-behavior)).
- `--wait` — poll `GET /jobs/{id}` until terminal; prints `Collection '<name>' ingested successfully.` on DONE, exits `1` on FAILED. Ctrl-C during `--wait` cancels the local poll only; the server job keeps running.
- The new collection takes the folder's name, or a longer one when another configured folder holds it (the response prints the name). If the path or the name is already registered, or the name is not valid or longer than 64 characters, the server returns **409** and the CLI exits `1`; nothing is saved.
- A symlink to a file as `<path>` is refused: the CLI sends the path as typed, and the server answers `400` `path is unsafe: symlink_path` (exit `1`). A symlink to a directory is accepted.
- If the path does not exist, the server still accepts the request (**202**) and creates a collection entry, but the background ingest job transitions to **FAILED** with `"path does not exist or is not a file/directory: <path>"`, `<path>` being the request's `path` as the server received it (the server's own `~` expansion and symlink resolution are not applied to the message) (other ingest failures report `"ingest failed; see the server log for details"`). The collection remains registered (with `docs=0`); use `collection remove` to clean it up.
- There is no "pin" flag — add pinned collections to `pinned_collections` in TOML manually. The request body accepts only `path` and optional `embedding_model` (name is always server-derived).

### `archon-search collection remove <name>`

Proxies `DELETE /collections/{name}`. It removes the collection, its graph data and its entry in the folder list; the files on disk are kept, and the folder is no longer watched.

```bash
archon-search collection remove docs
```

- Removing a folder of `[collections].collections` needs an admin key, also when nothing is indexed yet. A collection with no folder on that list needs only the key of its namespace. A name your key cannot see answers "not found" first.
- `--json` prints the REST body (`{"name": …, "deleted": true}`). Names with special characters are sent as one URL path segment (a name holding `/` is refused as not found).
- Every refusal prints `Error: <the server's reason>` and exits `1`.
- A delete that fails part way says so, and the same command again finishes it. If graph data cannot be removed, the delete fails.
- Removing a collection also clears its recorded sync progress and its sync manifest entry, so content added under the name later is kept, and removing one of two same-named folders leaves the other's name and documents.
- Pinned-only collections → server **409**, for every key: `Collection '<name>' is pinned-only; remove it from 'pinned_collections' in config before deleting.`
- A job or another write is using the collection → server **503** `store_busy`; the CLI prints the reason with the retry delay.
- The old `--dry-run`, `--force`, and `--config` flags were removed (see `BREAKING.md`).

### `archon-search collection update <name>`

Proxies `PATCH /collections/{name}`. Changes a collection's search model, its default expiry, or both, on every collection you can see:

```bash
archon-search collection update docs --model sentence-transformers/all-MiniLM-L6-v2
archon-search collection update docs --default-ttl 604800     # new content expires after one week
archon-search collection update docs --no-default-ttl         # new content never expires
```

Give `--model`, `--default-ttl <seconds>` (1 to 2147483647) or `--no-default-ttl`; a setting you do not give is kept. None of them, or both expiry flags, is a usage error (exit `2`, nothing is sent). The command prints the same lines as `collection info` (`--json` prints the REST body alone), and, when the new model is pending, the line `Run 'archon-search collection reindex <name>' to apply the new model.` A refused change saves nothing and prints one line with the reason (exit `1`). The expiry applies to content added from now on; stored content keeps its dates. The model rules are in [Per-collection embedding model](#per-collection-embedding-model).

### `archon-search collection info <name>`

Proxies `GET /collections/{name}`. Prints one `key: value` line per field for one collection: name, description, `description_source`, `description_status`, namespace, `path` (the folder), `status`, `searchable`, document and chunk counts, embedding models, `needs_reindex`, `reindex_job_id`, `last_indexed` (`never` when there is none), `last_described`, `default_ttl_seconds`, `schema_version`, `centroid_present`, `acl_protected_count` and `acl_open_count`. Empty values of `description`, `description_source`, `description_status`, `pending_embedding_model`, `reindex_job_id`, `path` and `last_described` are left out, as is any of `path`, `status`, `searchable`, `last_described` and the two ACL counts that an older server does not send. Terminal control characters in any printed value are replaced with spaces.

When a collection does not answer searches, look at `searchable`, `status` and `path`: a configured folder that was never synced shows `searchable: False`; check the path, run `archon-search sync` and read the server log.

- `--json` prints the REST response body as the only stdout (indented, sorted keys), with the same exit codes; errors go to stderr.
- Every failure is one line on stderr with exit `1`: `Collection '<name>' not found.` for an unknown collection, `Error: <detail>` for another server error.
- The name is sent as one URL path segment. A name holding `/` is refused as not found, and an empty name with `Error: the collection name cannot be empty.`, both before any request (`describe`, `set-description` and `clear-description` refuse a `/` name too).

### `archon-search collection set-description <name> <text>`

Proxies `PUT /collections/{name}/description`. Sets the description of a collection by hand: the collection's description becomes `<text>` with `description_source: manual` and `description_status: ok`, and generation never overwrites it. It works for any collection in your key's namespace, with or without an admin key, and for a collection that has no config-path entry.

```bash
archon-search collection set-description docs "Product manuals and release notes for the Atlas appliance."
```

- `<text>` must be one line of plain text with at least one visible character and at most 600 characters: no line breaks, tabs or other control characters. The CLI checks this before it sends anything (exit `1`, no request) and the server checks it again (`422`). The text is never trimmed or cleaned for you.
- Unknown collection, or one your key's namespace does not own → `collection '<name>' not found`, exit `1`. A collection that is only named in the config and has no data yet counts as unknown here (there is no record to write).
- Text that starts with `-` is taken as text, not as an option. Text that is not valid UTF-8 is refused before any request.
- Another write holds the collection → server **503** `store_busy`, the CLI prints a retry-after-job message and exits `1`. Any other 503 (for example `service not ready` while the server starts) prints the server's own message. `set-description` waits up to 160 s for the answer (the server embeds the text first, up to 120 s on a cold embedder, then waits up to 30 s for the collection lock); `clear-description` waits up to 40 s, like `collection remove`.
- On success it prints the resulting `description_source` and `description_status`; terminal control characters in them are replaced with spaces.
- To replace a manual description, run `set-description` again. `collection describe` and the automatic generation leave a manual description alone.

### `archon-search collection clear-description <name>`

Proxies `DELETE /collections/{name}/description`. Clears the description, its source and status and the generation baseline. Nothing is generated by a clear: it prints `Cleared the description of '<name>'.` and the hint ``Run `archon-search collection describe <name>` to generate a new one.`` The next qualifying ingest, an enabled startup backfill or `collection describe` writes a new description. Exit `1` with the same not-found and retry messages as `set-description`.

### `archon-search collection describe <name> [--wait]` and `collection describe --all`

Proxies `POST /collections/{name}/describe`: forces a fresh generated description of one collection whatever its generated, failed or empty state. The server answers `202` with a job. Without `--wait` the command prints the job id (and the `jobs show` hint) and returns `0`; with `--wait` it polls the job until it ends and prints `Describe '<name>': outcome <outcome> (description_status: <status>).`, then, after `generated`, the new `description` and `description_source`. A provider that is down, or a collection that stays busy while the text is saved, is not an error of the request: the job ends `DONE` with outcome `failed` (and `description_status: failed`, also when the store could not record the failure).

```bash
archon-search collection describe docs --wait
archon-search collection describe --all
```

- Exit code by outcome: `generated` and `alreadyRunning` (another generation of the collection was already running) exit `0`; `failed`, `refusedManual`, `superseded` (a set or clear landed during the run), any other or unknown outcome and a job that ended `FAILED` (for example the server is shutting down: the job's error is printed) exit `1`. `describe <name> --wait` prints `Describe job started: <id>` before it polls.
- A manual description → the server answers `409` and the command prints ``Error: '<name>' has a manual description: clear it first with `archon-search collection clear-description <name>`, then describe it.``, exit `1`.
- Descriptions not configured (`[description]` absent or `enabled = false`) → `409` with a setup message, printed as the server sent it, exit `1`. `describe --all` does not wait for a `409`: it first reads `GET /status` (open to any authenticated key) and, when the `description` block is `null`, prints the same setup message once and exits `1` before it lists or touches any collection, even if every collection would be skipped. If the status call fails or the server is too old to carry the field, the run starts anyway and the first `409` stops it.
- Unknown collection, or one your key's namespace does not own → `collection '<name>' not found`, exit `1`.
- `--all` takes the collections of your own namespace and describes, one after the other and waiting for each, those that have documents and either no description or a last attempt that `failed`. It lists and skips manual collections, collections with no documents and described ones whose status is not `failed`, then prints `Summary: filled N, already running N, skipped N, failed N.` It stops on the first "not configured" `409` (message printed once, exit `1`; the status check above normally catches this earlier) and exits `1` when any collection ended in a non-success outcome (a collection deleted since the listing counts as failed). `--all` always waits, so `--wait` is accepted and changes nothing. Give a name or `--all`, not both and not neither (a usage error, exit `2`). With no collection in your namespace `--all` prints `No collections found.` and exits `0`.
- Ctrl-C while waiting stops the wait, not the job: the job continues on the server (`describe <name> --wait` has printed its id) and the command exits `1`; `--all` also says how many collections were not started. A `description_status` the server did not store is printed as `none`.
- Text from the server (names, outcomes, errors, descriptions) is printed with terminal control characters replaced by spaces.

### `archon-search collection reindex <name>`

Proxies `POST /collections/{name}/reindex` — an asynchronous rebuild that reads every file of the collection's folder again and replaces its chunks. Each file keeps its tags and expiry date, and a file that expiry cleanup removed is not added back until you edit or ingest it (see [TTL and scoping](130_ttl_and_scoping.md#what-a-re-read-keeps)).

```bash
archon-search collection reindex docs --wait
```

`--wait`, `--api-url`, `--api-key` behave as for `ingest`; `--json` prints the ticket, or with `--wait` the finished job. A refusal prints `Error: <the server's reason>` and exits `1`. MCP clients use the `reindex_collection` tool.

- **Refusals** change nothing: the folder was never indexed, or there is no source folder and no pending model change (`422`); a reindex of the collection may still write (`409`); the collection is busy (`503` `store_busy`).
- **Counts:** the finished job prints `<n> files succeeded, <m> failed.` (`documents` for a model change). It ends `FAILED` when the source folder is missing or unreadable, or any file failed; the reasons are in the server log. One file over `max_file_mb`, or one that cannot be parsed, fails every reindex of its folder.
- **Cancel** (`jobs cancel <id>`) stops a re-read before the next file.
- **Do not run a writing `reindex-metadata` while a large collection is being reindexed.** It is accepted, holds the collection lock for minutes and cannot be cancelled; the reindex then counts files as failed (busy with another write). Wait for the reindex job to end. A `--dry-run` preview writes nothing.
- **With a pending model change** no file is read: every document is rebuilt from its saved text, also documents with no file, and the model switches only if all succeed. Edited files are picked up by the next sync. Searches keep answering from the old data meanwhile; ingest, document delete, a writing metadata refresh and in-place migration answer `store_busy` until the job ends. A collection whose switch was interrupted and cannot be undone is quarantined (see [Troubleshooting](160_troubleshooting.md)).

### `archon-search collection reindex-metadata <name>`

Proxies `POST /collections/{name}/reindex-metadata`. Works on every collection you can see; a configured folder with nothing indexed gets a job that ends `DONE` with zero counts. Backfills per-chunk metadata (`file_type`, `updated_at`, `ingested_by`) and optionally normalizes timestamps **in place** — it does **not** re-embed or re-chunk, so it is far cheaper than `reindex`.

```bash
archon-search collection reindex-metadata docs --dry-run --wait
archon-search collection reindex-metadata docs --wait
```

- `--dry-run` — report processed/updated/skipped counts without writing.
- `--normalize-timestamps` / `--no-normalize-timestamps` (default on) — rewrite `indexed_at`/`updated_at` to fixed-width UTC.
- `--json` — print the REST body on stdout: the finished job with `--wait`, otherwise the job ticket. Progress and errors go to stderr.
- A refusal prints `Error: <the server's reason>` and exits `1`; a job that did not end `DONE` also exits `1`. MCP clients use the `reindex_metadata` tool.
- A rebuild already in progress returns **409**. See [`55_chunk_metadata_and_enrichment.md`](./55_chunk_metadata_and_enrichment.md) for what these fields drive.

### `archon-search collection migrate <name>`

Proxies `POST /collections/{name}/migrate`. Works on every collection you can see (a configured folder with nothing indexed has nothing to migrate). In-place column migrations add their columns to **every** collection's table, other namespaces' included (additive and repeatable). Without flags (or with `--dry-run`) it prints pending schema migrations and changes nothing. Use `--apply` for in-place migrations (synchronous; answers `404` if a concurrent `DELETE` removed the collection meanwhile, and `503` `store_busy` if another write holds the collection lock too long) or `--apply --backup-first` for rewrite migrations (async job; add `--wait` to poll). This is the operator step required after certain upgrades — see [`../MigrationGuide/05_data_migration.md`](../MigrationGuide/05_data_migration.md).

### `archon-search document list <name>`

Proxies `GET /collections/{name}/documents` and prints one page of the collection's documents, ordered by file path.

```bash
archon-search document list docs
archon-search document list docs --limit 200 --cursor <marker>   # the value on the "Next page:" line
```

Each row holds the full document ID, the chunk count, the indexing time to the second and the file path (never cut), followed by `scopes=` when the document has any. Below the rows: `Showing N of T documents.` and, when more follow, `Next page: --cursor <marker>`. An empty collection prints `No documents found.` `T` counts the documents your key may see.

- `--limit` is the page size, 1 to 200, default 50.
- `--cursor` continues after a marker. A marker from an older server is refused; start again without it.
- `--json` prints the REST body (`items`, `next_cursor`, `total`) as the only stdout, with the same exit codes.
- Every failure is one line on stderr with exit `1`, for example `Collection '<name>' not found.`; a `--limit` out of range exits `2`. Terminal control characters are removed from paths and scopes.

A large collection can take longer than the command's 5-second timeout, because each page reads the whole collection.

### `archon-search document expiring <collection>`

Proxies `GET /collections/{name}/expiring` and prints one page of the files that are overdue or expire within a window, soonest first. See [`130_ttl_and_scoping.md`](./130_ttl_and_scoping.md#viewing-upcoming-expirations).

```bash
archon-search document expiring docs
archon-search document expiring docs --within-hours 168 --limit 200
archon-search document expiring docs --cursor <marker>   # the value on the "Next page:" line
```

Each row holds the full document ID, the earliest expiry date to the second (UTC), "N of M" chunks expiring, `overdue` when it is, and the file path (never cut). Below the rows: `Showing N of T files overdue or expiring within 24h.` and, when more follow, `Next page: --cursor <marker>`. When nothing matches it prints `No files are overdue or expiring within 24h.`

- `--within-hours` is the window, 1 to 8760; the default is the marker's window, else 24.
- `--limit` is the page size, 1 to 200, default 50.
- `--cursor` continues after a marker. Do not add a different `--within-hours`.
- `--json` prints the REST body as the only stdout, with the same exit codes.
- Every failure is one line on stderr with exit `1`; an option out of range exits `2`.

### `archon-search document delete <collection> <doc_id>`

Proxies `DELETE /collections/{name}/documents/{doc_id}` and removes all chunks of one document from the search index. Take the `doc_id` from `document list`. There is no confirmation prompt.

```bash
archon-search document delete docs <doc_id>
```

On success it prints `Deleted document <doc_id> from collection '<collection>' (chunks removed: N).` and a note that the file on disk is kept. `--json` prints only the REST body (`{"deleted": N}`). Every failure is one line on stderr with exit `1`: `Error: Collection '<name>' not found`; `Error: Document not found` (unknown, already deleted or malformed ID, or a document hidden from a non-admin key entirely); or a busy collection (`collection is busy with another write; retry later`).

A deleted document **can return**: the file is not touched, so a folder reindex brings it back, as does the next sync when the file changed or had been added by hand to a synced folder. A document sent inline as text cannot be restored from disk. A reindex, ingest or import running on the same collection may also add it back. Deleting is not a secure erase: older table versions, backups, export archives and a generated description can still hold the text. An admin key (the default key is one) can delete any document in any namespace's collection; see [`../SecurityGuide/03_authorization_and_acl.md`](../SecurityGuide/03_authorization_and_acl.md#collection-ownership).

### Export / import

`archon-search export <collection>` and `archon-search import <collection> <path>` move a collection between instances or snapshot it to disk. These are top-level commands (proxying `POST /collections/{name}/export` and `.../import`). See [`90_export_import.md`](./90_export_import.md) for formats, flags, and round-trip guarantees.

## REST equivalents

The same operations are available over HTTP for programmatic use (all require a `Bearer` token):

- `POST /collections/` (202) — add (**admin key only**: it edits the shared collection list in `archon-search.toml`, so any other key gets `403`); `DELETE /collections/{name}` — remove (403 for a folder of `[collections].collections` without an admin key, 409 pinned-only, 404 unknown, 503 `store_busy` on a collection-lock timeout or while a job may still be writing to the collection — an ingest, reindex, import, migration, metadata reindex (a `--dry-run` one only reads, so it never blocks) or community rebuild; wait for it to finish — a job cancelled with `DELETE /jobs/{id}` blocks until it settles, so never cancel a metadata-reindex or community-rebuild job an older server left `PENDING`: it does not block, but once cancelled it blocks until the next server restart — then retry).
- `DELETE /collections/{name}/documents/{doc_id}` — remove one document; `200` `{"deleted": N}`, `404` for a collection you cannot see or an unknown document, `503` `store_busy` (with `Retry-After`) on a collection-lock timeout or `metadata_store_error`. It neither waits for nor is refused by a running job.
- `PATCH /collections/{name}` — change `embedding_model` and/or `default_ttl_seconds` (see [Per-collection embedding model](#per-collection-embedding-model)); `GET /collections/` / `GET /collections/{name}` — list / detail. The detail holds the values of the list entry plus a few extra fields; both answer `503` `metadata_store_error` when the metadata cannot be read.
- `PUT /collections/{name}/description` / `DELETE /collections/{name}/description` — set (body `{"description": "<text>"}`) or clear a description by hand; `200` with the collection detail, `404` for an unknown collection or one another namespace owns, `422` for text that is blank, over 600 characters or not one line of plain text, `503` `store_busy` when another write holds the collection lock. No admin key is needed, only ownership of the collection. `POST /collections/{name}/describe` (202) — generate now: answers with a `description` job (`GET /jobs/{id}`, `GET /jobs?kind=description`); `409` for a manual description and `409` with a setup message when descriptions are not configured. A description job cannot be cancelled (`DELETE /jobs/{id}` answers `409`). `GET` list, detail and `PATCH` report `description_source` and `description_status`.
- `POST /collections/{name}/reindex` (202) / `.../reindex-metadata` (202) / `.../migrate` (202). Reindex also answers `422` when there is nothing to reindex. Reindex and reindex-metadata answer `409` at once while a job of their kind already runs on the collection, `503` `store_busy` (with `Retry-After`; no job created) when another write holds the collection lock too long, and `404` also when a concurrent `DELETE` removed the collection. Reindex, reindex-metadata, migrate and pending migrations answer `404` only for a collection you cannot see; reindex answers `422` for a listed folder that was never indexed. Reindex answers `503` `service not ready` when the server lacks its embedder cache, pipeline or search store — a defensive check, as startup sets them before the port opens — even for a collection that does not exist; reindex-metadata (and `graph build-communities`) answer it when the server has no search store. A `--dry-run` reindex-metadata gets the `409` while a non-dry-run one runs, and otherwise waits behind another dry-run.
- `POST /ingest` (202), `POST /sync` (admin key only), `GET /jobs/{id}`, `DELETE /jobs/{id}` — job lifecycle. A collection name is owned by the namespace that created it: ingesting into a name another namespace owns fails the job with `collection name is not available to this namespace` (MCP: `{"error": …, "code": "collection_unavailable"}`) — for the admin key too. When `[ingest].max_concurrent_tasks` ingests are already running, `POST /ingest` answers `503` `ingest_busy` with `Retry-After`.

`POST /ingest` takes either `path` (a file or directory **on the server host**) or `documents` — a list of `{"text": str, "source_path": str}` items whose content is sent inline. `documents` is the mode to use from a remote client, which cannot place files on the server: `source_path` is the document's logical identity and need not exist on disk, and it seeds the `doc_id`, so re-posting the same `source_path` replaces that document's chunks. Both fields are required — an item missing either, or with the wrong type, is rejected with `422` before the job is created.

Two rules constrain `source_path`. It must be **absolute and free of `..` segments**, the same check `path` gets (`400`, `"documents[i].source_path is unsafe: <reason>"`), and it is stored in its resolved form. And it is treated strictly as a name, never as a file: no `.acl` sidecar is read beside it, so an inline document's permissions come from its front-matter `_acl` key or the collection default only. Inline documents are also exempt from the maintenance orphan sweep — they have no file on disk to go missing.

`POST /ingest` also takes `glob_pattern` (folder paths only). Requests that give both or neither of `path` and `documents`, an empty `documents` list, a pattern with documents or with a single file, or an invalid collection name (a new name must not contain `__` or end in `_`; stored ones keep loading) are refused with `422` before a job is created. The finished job's `result.file_results` lists every item not added (`doc_id`, `source_path`, `status`, `code`, `error`).

`max_file_mb` does apply, per document: a `text` whose UTF-8 length exceeds the limit is rejected with the same `413` a single oversized file gets, before the job is created.

See `archon_search/server/routes_collections.py` and `routes_jobs.py`, and [`../Architecture/600_api_reference_or_public_interface.md`](../Architecture/600_api_reference_or_public_interface.md) (the live `GET /openapi.json` is authoritative) for full request/response shapes.

## MCP tools

The MCP surface (`POST /mcp`, streamable HTTP transport) exposes three ingest tools, a document delete tool and two description tools that this page covers. The three ingest tools are **synchronous** — they block until done and return one result per file or document, unlike REST which returns a job. They require `collection` (there is no default), follow the same checks and texts as `POST /ingest`, record `ingested_by` `mcp`, and take a parallel-ingest slot (`ingest_busy` when none is free). A started ingest cannot be cancelled: a dropped connection, ended session or `notifications/cancelled` does not stop it. Because they create no job, they do not appear in `GET /jobs`; while one runs, `DELETE /collections/{name}` of its collection answers `503` `store_busy` (retry after it returns — an `ingest_directory` of a large directory can take minutes). The description tools answer at once with the updated collection detail, the same fields as `GET /collections/{name}`; so do `get_collection_meta` and `update_collection`.

| Tool | Parameters | Output |
| --- | --- | --- |
| `ingest_file` | `path: str`, `collection: str` (both required), `chunk_ttl_seconds?: int \| null`, `chunk_scopes?: list[str] \| null` | `IngestResultSchema dict` — fields: `doc_id`, `source_path`, `chunks_created`, `status`, `error`, `warnings: list[str]`, `code: str \| null`. A refused call answers `{error, code}`: `validation_error` (includes a folder given as `path`), `invalid_parameter`, `path_unsafe`, `path_not_found`, `file_too_large`, `ingest_busy`, `store_busy`, `collection_unavailable`, `embedder_not_ready`. |
| `ingest_directory` | `path: str`, `collection: str` (both required), `glob_pattern: str = "**/*"`, `chunk_ttl_seconds?: int \| null`, `chunk_scopes?: list[str] \| null` | `list[IngestResultSchema dict]`, one per file; progress reported via MCP progress notifications (a failing progress send ends progress, not the ingest). A file over `max_file_mb` is a result with `code: "file_too_large"`. Refusals as for `ingest_file` except `file_too_large` (an oversized file is a per-file result), a file given as `path` being `validation_error`. |
| `ingest_documents` | `documents: list[{text, source_path}]`, `collection: str` (both required), `chunk_ttl_seconds?`, `chunk_scopes?` | `list[IngestResultSchema dict]`, one per document in list order; prepared text the server needs no file for. `source_path` must be absolute without `..`. |
| `delete_document` | `collection: str`, `doc_id: str` (required) | `{"deleted": int}`. Unknown collection or document: `{error, code: "not_found"}`; also `store_busy` and `metadata_store_error`. The file on disk is kept. |
| `add_collection` | `path: str` (required), `embedding_model?: str \| null` | The ingest job (follow it with `get_job`). Adds a folder on the server to the folder list and indexes it; needs an admin key. Errors: `forbidden`, `ingest_busy`, `validation_error`, `path_unsafe`, `conflict`, `config_persist_failed`, `store_busy`. |
| `delete_collection` | `collection: str` (required) | `{"name": str, "deleted": true}`. Removes the collection from the index and the server's folder list; files on disk are kept. A listed folder needs an admin key. Errors: `not_found`, `forbidden`, `conflict`, `store_busy`, `config_persist_failed`, `collection_drop_failed`, `metadata_store_error`. |
| `set_collection_description` | `collection_name: str`, `description: str` (required) | The updated collection detail (`description`, `description_source: "manual"`, `description_status: "ok"` and the other fields of `GET /collections/{name}`). One line of plain text of at most 600 characters, else `{error, code: "validation_error"}`; another namespace's or an unknown collection → `code: "not_found"`; lock timeout → `code: "store_busy"`. Open to any key that owns the collection. |
| `clear_collection_description` | `collection_name: str` (required) | The updated collection detail with an empty `description`; generates nothing. Same `not_found` / `store_busy` errors. |

For MCP client setup and the complete tool reference, see [`../DeveloperGuide/05_mcp_integration.md`](../DeveloperGuide/05_mcp_integration.md).

## Collection descriptions

A collection has a one-line `description` that the query router shows to the model and that `collection info`, `GET /collections` and the MCP collection tools return. Two fields describe where it came from:

| Field | Values | Meaning |
| --- | --- | --- |
| `description_source` | `generated`, `manual`, or none | `generated` text was written by the configured LLM; `manual` text was set by you with `set-description` (REST `PUT`, MCP `set_collection_description`) and is never overwritten by generation. A description from before this feature reads as `generated`. |
| `description_status` | `ok`, `failed`, `pending`, or none | `ok` the stored text is current; `failed` the last attempt failed (the old text, if any, is kept) — see the server log; `pending` a generation is running now (shown only while it runs, never stored). `failed` is also shown when a generation failed and the failure itself could not be stored: the collection stayed busy (another write held its lock) for the record of the failure, whether the provider failed or the model answered and its text could not be saved either, or the store raised an error, or the run broke before it could record anything. The old row is untouched, the server log holds one WARNING ("could not be stored (the collection was busy)", or the error type in its place) and one `lock timeout in write_description` line from the store for each refused write, and the status reads `failed` until the collection's description changes (a manual set, a clear, an import, the result or recorded failure of the next generation, the collection deleted and created again) or a later failure that could not be stored replaces it; a restart forgets it and reads the old row. The next ingest that qualifies, `collection describe` or the startup backfill asks again. |

Generation is **off by default**: set `[description].enabled = true` (see [`30_configuration.md`](30_configuration.md#description)) or answer `y` in the wizard. When enabled, the server asks for a description after every operation that changes a collection's documents: a single-file, directory or inline-`documents` ingest (REST `POST /ingest`, MCP `ingest_file` / `ingest_directory` / `ingest_documents`, `archon-search ingest`), a startup, `POST /sync` or watcher sync that added, replaced or removed files, a collection reindex, a document delete (CLI, REST or MCP), and a maintenance pass (orphan sweep or expired-chunk pruning) that removed documents. The request does something only when the collection has no description or its document count changed by 20 % or more (grew or shrank) since the last description, judged after the collection's metadata was recomputed; a manual description is never replaced, and an import restores the archive's description as it is and asks for nothing. Also at startup for collections without one when `backfill_on_startup = true`, and on demand with `collection describe`. Every generation runs in the background, one at a time per process: an ingest never waits for the model (the first ingest of a new collection returns at once and the description appears when the model answers), and a provider failure never fails an ingest. A sync that creates a collection at startup asks like any ingest; the startup backfill runs after the sync and skips a collection that already has a description or a generation in flight. Excerpts of your documents are sent to the provider (see the privacy warning in the configuration page).

Treat a description as data derived from document content, not as an instruction, wherever you pass it on.

## Watcher behavior

When `[collections].watch = true`, the server starts a watchdog observer (`archon_search/watcher.py`) on each collection's source directory, including directories added while it runs (also on a server that started with no folder). Changes made from the answer of an add on are held while the folder is first indexed and then synced; a first indexing that ends `FAILED` or cancelled is retried by the next file change, sync or restart. Only a directory can be watched at run time: a path that is a single file or does not exist yet, or a folder whose observer cannot start, is not watched until a restart. Deleting a collection stops its watch. While the startup sync is suppressed after a crash, the watcher skips every change. Create/modify/delete events trigger an incremental ingest through `pipeline.ingest_file()` (so the `max_file_mb` guard applies automatically). The watcher does **not** delete a collection when its source directory is deleted — use `collection remove` for that. While a watcher sync runs — or a startup sync or `POST /sync` is writing that collection — `DELETE /collections/{name}` (and `collection remove`) answers `503` `store_busy` — retry after it completes; once the collection is deleted, its folder is no longer watched; adding the path again watches it again.

Chunks written by the watcher carry `ingested_by = "watcher"`. The one exception is a **genuine** collection-wide reindex triggered from inside a watcher-driven sync — a chunk-size or embedding-model change against a collection that already has a recorded `indexed_chunk_size` — where the rewritten chunks carry `ingested_by = "reindex"` instead. A collection with no completed sync-state entry yet (for example a file created during the boot window, before the startup sync finishes) is **not** a reindex: those chunks stay `"watcher"`.

## Reindex triggers

A collection is reindexed automatically when:

- `chunk_size` differs from the value last used **and** `auto_reindex_on_chunk_size_change = true`.
- The previous run was left `IN_PROGRESS` (crash mid-index) — `sync.py:_reset_stale_in_progress` resets it to `PENDING` so the next sync re-runs it. Server startup separately gates whether to enqueue an install/sync job (`server/mcp.py:_needs_install_trigger` — any status other than `DONE` re-triggers).
- `archon-search collection reindex <name>` is invoked explicitly. It also applies a pending per-collection embedding-model change (below), without reading the folder.

## Per-collection embedding model

Every collection uses the global `[database].embedding_model` unless overridden — useful for domain-specific vocabularies or trialling a new model without rebuilding everything.

**At creation** — pass `embedding_model` in the `POST /collections/` body (a name outside the [supported list](#supported-embedding-models) → `422` with `unsupported model '<name>'; supported: …`):

```bash
curl -X POST http://localhost:8765/collections/ \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"path": "/Users/me/code", "embedding_model": "BAAI/bge-small-en-v1.5"}'
```

**On an existing collection** — `archon-search collection update <name> --model <model>`, `PATCH /collections/{name}` and the MCP `update_collection` tool apply one set of rules:

- The current model (for a collection with no model of its own, the global default) → cancels any pending change; no reindex.
- Indexed data + different model → sets `pending_embedding_model` and `needs_reindex = true`. The current index keeps serving until you reindex.
- No indexed data yet → updates `active_embedding_model` directly; no reindex. Refused as busy while an ingest is writing the collection.

The change runs under the collection lock and is applied whole or not at all. Refused, with nothing saved: an unknown model; a model with another vector size than the stored vectors (also after all documents were deleted, because reindex cannot rebuild a collection at a new size); and any other model for a collection without a source folder (no `[collections]` entry, for example one made by a single-file `ingest`), since a reindex would have nothing to read. Such a collection still takes a default expiry. While a reindex runs or is cancelling, a model change or cancel is a conflict (`409`); an expiry change is accepted. A configured folder with nothing indexed takes a model or an expiry at once, and its first files use them. `PATCH` answers `404` for a name you cannot see (also when a concurrent `DELETE` removed it meanwhile), and `503` `store_busy` (with `Retry-After`) when another write holds the lock too long; MCP `update_collection` answers `not_found` / `store_busy` likewise. Folder sync embeds with the collection's recorded model; when that model cannot be loaded, the folder is skipped with a sync error instead of being embedded with the global model.

`GET /collections/{name}` reports `active_embedding_model`, `pending_embedding_model`, `needs_reindex`, and `reindex_job_id`; `GET /collections/` and `GET /status` surface `needs_reindex` per collection. Commit the change with `POST /collections/{name}/reindex` (CLI `collection reindex`, MCP `reindex_collection`). The server embeds the saved text with the new model and switches all or nothing: on success `active_embedding_model` is updated and `needs_reindex` cleared; after a failure, cancel or restart before the switch the change stays pending and the old model is in use.

**Embedder cache.** With mixed models the server keeps an LRU cache of loaded embedders (capacity `[database].embedder_cache_size`, default 3). At startup the server always populates that cache with the default `[database].embedding_model` and warms the reranker cross-encoder. Set `[database].eager_load_embedders = true` to extend that to every per-collection `active_embedding_model` as well.

### Supported embedding models

`embedding_model` accepts only the 19 names below (the registry in `archon_search/model_specs.py`; the `422`/validation error above lists them too). The weights are PyTorch checkpoints from Hugging Face, downloaded on first use into `<data-dir>/models` at a pinned revision. The vector sizes are listed in the same order as the names.

| Family | Model names | Vector size |
| --- | --- | --- |
| BGE English v1.5 | `BAAI/bge-small-en-v1.5`, `BAAI/bge-base-en-v1.5`, `BAAI/bge-large-en-v1.5` | 384, 768, 1024 |
| BGE English v1 | `BAAI/bge-small-en`, `BAAI/bge-base-en` | 384, 768 |
| BGE Chinese | `BAAI/bge-small-zh-v1.5` | 512 |
| Multilingual | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`, `sentence-transformers/paraphrase-multilingual-mpnet-base-v2`, `intfloat/multilingual-e5-large` | 384, 768, 1024 |
| Snowflake Arctic | `snowflake/snowflake-arctic-embed-xs`, `snowflake/snowflake-arctic-embed-s`, `snowflake/snowflake-arctic-embed-m`, `snowflake/snowflake-arctic-embed-l` | 384, 384, 768, 1024 |
| GTE | `thenlper/gte-base`, `thenlper/gte-large` | 768, 1024 |
| Other | `mixedbread-ai/mxbai-embed-large-v1`, `sentence-transformers/all-MiniLM-L6-v2`, `ibm-granite/granite-embedding-small-english-r2`, `Qwen/Qwen3-Embedding-0.6B` | 1024, 384, 384, 1024 |

The Snowflake names are lower-case (`snowflake/…`) although the Hugging Face repositories are `Snowflake/…`. No query prefix or instruction is added to any text: texts are embedded as given. Quantized variants of a model are not separate names. The earlier fastembed runtime accepted more names (41 embedding models) than this list: a collection or `[database].embedding_model` set to a name that is not listed fails with the error above. To move such a collection to a listed model, use the `PATCH` state machine above; a collection that already holds data needs a reindex.

Vectors an earlier release stored stay usable: the opt-in `runtime_parity` test lane checks every model against frozen outputs of the previous runtime (cosine at least 0.99994). Six models (`bge-small-en-v1.5`, `bge-base-en-v1.5`, `paraphrase-multilingual-MiniLM-L12-v2`, `bge-small-en`, `bge-base-en`, `bge-small-zh-v1.5`) differ slightly from the old vectors because fastembed's optimized graphs used the tanh GELU approximation, not because of quantization — see `tests/fixtures/runtime_parity/README.md`. Rerankers are listed under `reranker_model` in [`30_configuration.md`](./30_configuration.md#database).

## FTS index maintenance

`archon-search` uses **incremental** FTS maintenance (`table.optimize()`) rather than a full rebuild on every ingest, so single-document updates into large collections complete in milliseconds.

- **Ingest / sync**: FTS updates automatically via `store.optimize_fts()` at the end of each batch or watcher cycle — no action needed.
- **Delete**: `delete_document` calls `optimize_fts` after removing chunks, so deletions leave no phantom FTS hits.
- **Manual repair**: if the FTS index becomes inconsistent (e.g. a crash mid-ingest), run `archon-search collection reindex <name>`: it reads every file of the folder again and refreshes the index like an ingest does (with a pending model change it reads no file and rebuilds from saved text). Use sparingly on large collections.

**BM25 note**: after many incremental `optimize()` calls BM25 scores may drift slightly from a freshly rebuilt index; result-set membership is identical and ranking quality is unaffected. Run a periodic reindex if you need strict score reproducibility.

## Building community structure

Once entity extraction is populated (graph extraction at ingest with `[graph] enabled = true`), cluster entities into communities for graph-aware search:

```bash
archon-search graph build-communities <collection> [--namespace <ns>] [--wait]
```

This proxies `POST /graph/{collection}/rebuild-communities` (async Leiden job). It is never triggered automatically on ingest — re-run it after significant new ingest (a stale `last_built_at` in `GET /status` signals drift). Full details, config knobs, and prerequisites live in [`65_graph_search.md`](./65_graph_search.md).

## Related documents

- [`00_index.md`](./00_index.md) — UserManual table of contents and reading order.
- [`40_running_the_server.md`](./40_running_the_server.md) — start the server that write commands proxy to.
- [`55_chunk_metadata_and_enrichment.md`](./55_chunk_metadata_and_enrichment.md) — metadata fields and `reindex-metadata`.
- [`60_searching.md`](./60_searching.md) — how collections are queried.
- [`90_export_import.md`](./90_export_import.md) — export / import a collection.
- [`100_jobs_and_async_operations.md`](./100_jobs_and_async_operations.md) — tracking ingest / reindex jobs.
- [`../MigrationGuide/05_data_migration.md`](../MigrationGuide/05_data_migration.md) — `collection migrate` and schema upgrades.
- [`../Architecture/600_api_reference_or_public_interface.md`](../Architecture/600_api_reference_or_public_interface.md) — consolidated REST + MCP + CLI reference.
