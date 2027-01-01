# Reindex and file-details refresh on REST, MCP and CLI: manual checklist (16-REINDEX)

The sections up to "Clean up" cover roadmap S18 (`reindex_metadata`), run before S17 was built; roadmap S17 (`reindex`) has its own part below.

Run on 2027-01-01, macOS arm64, real models, `main` at `7f2b49de`. Previous release: tag `26.10.2296`. Result: **all checks passed**; no defect of S18 found, and two observations about behaviour S18 did not change (see "Findings").

## Smoke pass (S39)

| Command | Result |
| --- | --- |
| `uv run pytest tests/smoke/test_reindex.py --no-cov` | 1 passed (17 s) |
| `uv run pytest tests/smoke/test_reindex.py tests/smoke/test_job_resume_cancel.py tests/smoke/test_rest.py tests/smoke/test_jobs.py tests/smoke/test_cli.py --no-cov` | 63 passed (9 min 19 s); `test_rest.py::test_full_smoke_suite_passes` runs the smoke suite again from inside and passed |

## Setup

`$T` is a fresh temporary directory and `$PORT` a free loopback port (`52321` in this run). The real `~/.archon-search` is used only for its model cache, and the installed service is not involved.

```bash
mkdir $T/old && git archive 26.10.2296 | tar -x -C $T/old && (cd $T/old && uv sync)
mkdir -p $T/data $T/corpus/notes
ln -s ~/.archon-search/models $T/data/models
printf '[ingest]\nmax_file_mb = 1\n\n[maintenance]\ninterval_hours = 0\n\n[backup]\ninterval_hours = 0\n\n[mcp]\nenabled = true\n' > $T/data/archon-search.toml
export ARCHON_SEARCH_DATA_DIR=$T/data ARCHON_SEARCH_CONFIG=$T/data/archon-search.toml ARCHON_SEARCH_PORT=$PORT ARCHON_SEARCH_API_KEY=$(openssl rand -hex 32) HF_HUB_OFFLINE=1
URL=http://127.0.0.1:$PORT; H="Authorization: Bearer $ARCHON_SEARCH_API_KEY"
printf '# Otters\n\nOtters hold hands while asleep.\n' > $T/corpus/notes/otters.md
printf 'Basalt cools in hexagonal columns.\n' > $T/corpus/notes/basalt.txt
printf '# Agent note\n\nMaple syrup sales doubled in spring.\n' > $T/corpus/agent-note.md
```

A server is `uv run --no-sync archon-search serve`, started from `$T/old` (old) or the checkout (new) with the variables above, one at a time; wait for `GET $URL/ready` to answer `"ready":true`. MCP calls are made with a FastMCP `Client` over `$URL/mcp/` with the bearer key.

## Upgrade over an existing data dir

With the old server: `POST /ingest` of `$T/corpus/notes` into `scoped` with `chunk_scopes: ["team-a"]` and `chunk_ttl_seconds: 864000`, and MCP `ingest_file` of `agent-note.md` into `agent`. Record search hits, `/documents` and `/expiring` of both, stop it, start the new server on the same data dir and record them again.

| Check | Observed | Result |
| --- | --- | --- |
| The new server starts on the old data | `/ready` answers `{"ready":true,...}` with `storage`, `models` and `sync` all `ok` | pass |
| Nothing changes by starting | search hits, file details, tags and expiry dates of both collections are identical to those recorded on the old release | pass |
| A preview writes nothing | after `touch` of `otters.md`, `reindex_metadata {"collection":"scoped","dry_run":true}` ends `DONE`, `processed: 2`, `updated: 0`; the recorded values are unchanged | pass |
| The refresh works on old rows | the real call ends `DONE`, `processed: 2`, `updated: 2`; `otters.md` `updated_at` follows the new file time, and the old `...+00:00` form of both is rewritten to `...Z` | pass |
| Tags, expiry and search still work | `scopes`, `earliest_expires_at`, `indexed_at`, `file_type` and `ingested_by` are unchanged, and every search still answers its document | pass |

## Agent use over MCP

| Check | Observed | Result |
| --- | --- | --- |
| The tool is listed | 31 tools, `reindex_metadata` among them | pass |
| Argument schema | `collection` (string, required), `dry_run` (boolean, default `false`), `normalize_timestamps` (boolean, default `true`), no other property accepted; annotations: not read-only, not destructive, idempotent, closed world | pass |
| Description | says what is refreshed, that the answer is a job to follow with `get_job`, that counts are in chunks, that the job cannot be cancelled and what `not_found`, `conflict` and `store_busy` mean. It does not name the result keys, which are readable in the finished job. It did not say that a preview always reports `updated: 0`; the sentence was added after this check | pass |
| Call and follow | the ticket is `RUNNING` with `job_type: metadata_reindex`; `get_job` answers `DONE` with `processed`, `updated`, `skipped`, `ts_normalized`, `warnings` | pass |
| Unknown, ill-formed and empty collection name | `{"error":"Collection 'nope' not found","code":"not_found"}`, and the same shape for `bad name!` and for the empty string | pass |
| A second call while one runs (900 chunks), preview included | `{"error":"metadata reindex already in progress for this collection","code":"conflict"}` | pass |
| `cancel_job` on the running job | `{"error":"a running metadata reindex cannot be cancelled; it cannot stop safely","code":"job_not_cancellable"}`; the job ends `DONE` | pass |
| `cancel_job` on a finished job | answers the job unchanged | pass |
| Bad arguments | missing `collection`, `dry_run: "maybe"` and an unknown `dryrun` are each refused with a tool error that names the argument; each logs one `WARNING` | pass |
| A failed job | with the collection's table directory made read-only, `get_job` answers `FAILED`, `result: null`, `error: "metadata reindex failed; see the server log for details"`; the log file has the traceback with the file and `Permission denied` | pass |

## CLI output at 80 and 120 columns

`archon-search collection reindex-metadata` with stdin, stdout and stderr on a pseudo-terminal, its size and `COLUMNS` set to 80 and then to 120. The bytes written were the same at both widths (ids and times aside), so each is shown once. `basalt.txt` was moved away first. Every command also had `--api-url http://127.0.0.1:52321` unless shown otherwise.

```text
$ reindex-metadata --help
Usage: archon-search collection reindex-metadata [OPTIONS] COLLECTION_NAME

  Backfill metadata fields (file_type, updated_at, ingested_by) on an existing
  collection.

  Routes through the archon-search server (POST /collections/{name}/reindex-
  metadata). Use --wait to poll until the job completes.

Options:
  --dry-run                       Report counts without writing
  --normalize-timestamps / --no-normalize-timestamps
                                  Rewrite indexed_at/updated_at to fixed-width
                                  UTC (YYYY-MM-DDTHH:MM:SS.ffffffZ)
  --wait                          Poll until the reindex-metadata job
                                  completes
  --api-url TEXT                  Base URL of the archon-search server.
                                  [default: http://localhost:8765]
  --api-key TEXT                  API key (falls back to ARCHON_SEARCH_API_KEY
                                  env var or the key file).
  --json                          Print the REST body as JSON.
  --help                          Show this message and exit.
[exit 0]
$ reindex-metadata scoped
Reindex-metadata job submitted: a29a32a9-b8ce-4904-9530-94bffe15da60. Track progress with: archon-search jobs show a29a32a9-b8ce-4904-9530-94bffe15da60
[exit 0]
$ reindex-metadata scoped --wait        # --dry-run --wait prints the same lines
Reindex-metadata job submitted: 9403978c-98f5-4ace-b2c5-424d91f092d9. Track progress with: archon-search jobs show 9403978c-98f5-4ace-b2c5-424d91f092d9
Reindex-metadata complete for 'scoped'. processed=2, updated=0, skipped=0, ts_normalized=0
warnings:
  - missing-source: /private/tmp/s18-t3.kdmySC/corpus/notes/basalt.txt
[exit 0]
$ reindex-metadata scoped --wait --json     # the finished job, keys shortened here
{
  "collection": "scoped",
  "job_id": "9f0a8723-cb8c-46ab-b013-2c762f041cd4",
  "result": {"processed": 2, "skipped": 0, "ts_normalized": 0, "updated": 0, "warnings": ["missing-source: .../basalt.txt"]},
  "status": "DONE"
}
[exit 0]
$ reindex-metadata empty-nope
Error: Collection 'empty-nope' not found
[exit 1]
$ reindex-metadata a/b
Error: collection 'a/b' not found.
[exit 1]
$ reindex-metadata ''
Error: the collection name cannot be empty.
[exit 1]
$ reindex-metadata scoped --api-key 000...000
Error: the server rejected the API key. Check --api-key, ARCHON_SEARCH_API_KEY or the key file.
[exit 1]
$ reindex-metadata scoped --api-url http://127.0.0.1:1
archon-search serve is not running. Start it first with: archon-search serve
[exit 1]
$ reindex-metadata big                  # while one runs; with --json the same line
Error: metadata reindex already in progress for this collection
[exit 1]
$ archon-search jobs cancel bd7e0be6-5822-496b-823d-8d642e9843a1
Error: a running metadata reindex cannot be cancelled; it cannot stop safely
[exit 1]
$ reindex-metadata big --wait           # table directory read-only
Reindex-metadata job submitted: b7f1634a-cd51-4c27-9536-d8cc520725e0. Track progress with: archon-search jobs show b7f1634a-cd51-4c27-9536-d8cc520725e0
Job FAILED: metadata reindex failed; see the server log for details
[exit 1]
```

| Check | Observed | Result |
| --- | --- | --- |
| Help at both widths | laid out for 80 columns, nothing cut | pass |
| Success, refusal and failure are told apart | exit 0 with a completion line; exit 1 with one `Error:` or `Job FAILED:` line | pass |
| Long lines | only the ticket line (about 150 columns) wraps, once at 80 and at 120; the id still copies as one string | pass |
| `--wait --json` on a failed job | stdout holds the `FAILED` job, stderr the `Job FAILED:` line, exit 1 | pass |
| After the directory is writable again | `reindex-metadata big --wait` ends `processed=900, updated=900` | pass |

## Findings

Neither comes from S18, which moved the refresh and added the MCP tool; the row writes in `archon_search/store.py` are as before.

| Finding | Observed | Severity |
| --- | --- | --- |
| A refresh writes one table version per updated chunk | 900 chunks from 2 MB of text: 13 s for the first refresh, 22 s for later ones; after them the table had 3556 versions and took 364 MB. A larger collection takes proportionally longer and the job cannot be cancelled | moderate, pre-existing |
| A preview does not say what would change | `dry_run` always reports `updated: 0`, and `ts_normalized` does not count a stored `+00:00` time that the real run rewrites from the file time, so a preview of a collection with stale details can read as "nothing to do" (the plan lists `updated: 0` as an accepted limitation; the MCP tool description now says so) | minor, pre-existing |

## Clean up

Stop the server and move `$T` to the trash.

# Roadmap S17 (`reindex`)

Run on 2027-01-01, macOS arm64 (48 GB, `mps`), real models, `main` at `4eaf0e44`. Previous release: tag `26.10.2296`. Result: **all four checks passed**; no data was lost or mixed in any of them. Findings are at the end.

## S17 smoke pass

| Command | Result |
| --- | --- |
| `uv run pytest tests/smoke/test_reindex.py --no-cov` | 2 passed (24 s) |
| `uv run pytest tests/smoke/test_cli.py tests/smoke/test_job_resume_cancel.py tests/smoke/test_rest.py tests/smoke/test_reindex.py --no-cov` | 50 passed (9 min 19 s) |

## S17 setup

As in "Setup" above (throwaway data dir with `models/` linked to the shared cache, free port, `[maintenance]` and `[backup]` off, MCP on), with `max_file_mb = 10` and without `HF_HUB_OFFLINE`: the second model is downloaded by the first rebuild. Servers were started as `.venv/bin/archon-search serve`, so `kill -9` hits the server itself.

## Real model switch, memory and disk

Models, both 384 dimensions: `BAAI/bge-small-en-v1.5` and `snowflake/snowflake-arctic-embed-xs`. Collection `big`: 2000 generated Markdown files (55 MB), 24,000 chunks, added with `POST /collections/`. Before the first switch the table was compacted (`optimize(cleanup_older_than=0)`), with the server stopped. Memory is `phys_footprint` of `footprint -p <server pid>`; the baseline is a restarted server after one search. Disk is `du -sk search/big.lance`.

| Switch | Duration | Job result | Memory before → peak | Table before → after |
| --- | --- | --- | --- | --- |
| bge-small → arctic-xs | 71 s | `DONE`, 2000 documents, 0 failed | 1755 MB → 2278 MB (+523 MB) | 50 MB → 100 MB |
| arctic-xs → bge-small | 122 s | `DONE`, 2000 documents, 0 failed | 1792 MB → 2240 MB (+448 MB) | 149 MB → 200 MB |

| Check | Observed | Result |
| --- | --- | --- |
| Search uses the new model | `/explain` names the new `embedding_model`; the ranking changes below the exact match; nothing stays pending | pass |
| Disk | each switch adds one copy of the vectors (about 50 MB here); old versions stay until pruned | pass |
| The next sync | no file is read again: `indexed_at` unchanged | pass |
| `kill -9` 20 s into a rebuild | ready 6 s after the restart; job `FAILED`, `process_restart`, no counts; old model active, change still pending; search answers with the same hits and scores as before | pass |
| `kill -9` between the vector commit and the row write (a script kills on the first table version after the `archon-switch-<job>` tag appears; the collection row's version count had not moved) | ready 5 s after the restart; log `Restored the vectors of collection 'big' from before its unfinished switch`; job `FAILED`, `process_restart`; old model, change pending; same hits and scores; no tag left | pass |
| Reindex after both kills | accepted, `DONE`, model switched | pass |

## S17 agent use over MCP

| Check | Observed | Result |
| --- | --- | --- |
| Description and schema of `reindex_collection` | says which of the two paths runs, that the answer is a job, how to follow and stop it and what each refusal code means; one argument `collection`, no others accepted; annotations destructive, not idempotent. It does not name the result keys, readable in the finished job | pass |
| Ticket and `get_job` | `PENDING` job; `DONE` with `{"unit":"files","succeeded":2,"failed":0}` | pass |
| Unknown, ill-formed and empty name | `not_found` | pass |
| No source folder; listed folder never indexed | `validation_error`: `nothing to reindex: the collection has no source folder and no pending model change` / `nothing to reindex: this folder has never been indexed` | pass |
| Missing and extra argument | tool error naming the argument | pass |
| A file that cannot be read; a missing folder | `FAILED`, 1 succeeded 1 failed, `reindex failed for some files; see the server log for details`; `FAILED`, 0/0, `source folder not found or not readable` | pass |
| Second reindex while one runs; `cancel_job` | `conflict`, `reindex already in progress`; `CANCELLING` then `CANCELLED` with counts; cancelling a finished job returns it unchanged | pass |
| Model of another vector size | `validation_error` naming both dimensions | pass |
| During a model change: `ingest_file`, `ingest_directory`, `ingest_documents`, `delete_document`, writing `reindex_metadata`, `delete_collection` | `store_busy` (`delete_collection` names the job); `update_collection` answers `conflict` | pass |
| During a model change: `search`, `get_collection_meta`, a preview `reindex_metadata` | answered, from the old data and model | pass |
| Cancelled model change, then again | `CANCELLED`, 0 documents, old model and pending change kept; the next run ends `DONE` and the delete that was refused succeeds | pass |

## S17 CLI output at 80 and 120 columns

Commands on a pseudo-terminal with its width and `COLUMNS` set to 80 and then 120. The bytes were the same at both widths (ids and times aside). Each command also had `--api-url` of the server unless shown.

```text
$ collection reindex --help
Usage: archon-search collection reindex [OPTIONS] COLLECTION_NAME

  Force full reindex of a collection.

Options:
  --wait          Poll until the reindex job completes
  --api-url TEXT  Base URL of the archon-search server.  [default:
                  http://localhost:8765]
  --api-key TEXT  API key (falls back to ARCHON_SEARCH_API_KEY env var or the
                  key file).
  --json          Print the job as JSON (with --wait the finished job;
                  progress goes to stderr).
  --help          Show this message and exit.
[exit 0]
$ collection reindex notes --wait
Reindex job submitted: cda48aad-5e62-44aa-ae20-97953356ef70
Reindex complete for 'notes': 2 files succeeded, 0 failed.
[exit 0]
$ collection reindex notes --wait          # pending model change
Reindex job submitted: 99c4bfd8-4c72-48ec-8964-83df7da68ba9
Reindex complete for 'notes': 2 documents succeeded, 0 failed.
[exit 0]
$ collection reindex notes --wait          # one file unreadable
Reindex job submitted: 04f21a85-6077-4aac-bda2-b32ea4485262
Job FAILED: reindex failed for some files; see the server log for details
1 files succeeded, 1 failed.
[exit 1]
$ collection reindex notes --wait          # folder missing (the "Reindex job submitted" line is left out here)
Job FAILED: source folder not found or not readable
0 files succeeded, 0 failed.
[exit 1]
$ collection reindex big --wait            # cancelled from a second terminal (the "submitted" line is left out here)
Job CANCELLED: unknown error
0 documents succeeded, 0 failed.
[exit 1]
$ collection reindex agent                 # --json prints the same line
Error: nothing to reindex: the collection has no source folder and no pending model change
$ collection reindex ghost
Error: nothing to reindex: this folder has never been indexed
$ collection reindex nope
Error: Collection 'nope' not found
$ collection reindex a/b
Error: collection 'a/b' not found.
$ collection reindex ''
Error: the collection name cannot be empty.
$ collection reindex notes --api-key 000...000
Error: the server rejected the API key. Check --api-key, ARCHON_SEARCH_API_KEY or the key file.
$ collection reindex notes --api-url http://127.0.0.1:1
archon-search serve is not running. Start it first with: archon-search serve
$ collection reindex big                   # while one runs
Error: reindex already in progress
$ ingest --path agent-note.md --collection big --wait     # during a model change
Error: collection is busy with another write; retry after Retry-After seconds (retry after 30s)
$ collection remove big                    # during a model change
Error: job 433b5e5b-4e4a-411d-afcd-ed3e2003a79d is in progress; retry after it completes (retry after 30s)
[each refusal: exit 1]
```

| Check | Observed | Result |
| --- | --- | --- |
| Layout | help fits 77 columns; the longest lines are refusals (95), which wrap once at 80 | pass |
| `--wait --json` on success, failure and cancel | the finished job on stdout with `result`; on failure and cancel also the `Job FAILED:` / `Job CANCELLED:` line on stderr, exit 1 | pass |
| Success, refusal, failure told apart | exit 0 with a completion line; exit 1 with one `Error:` or `Job ...:` line | pass |

## Upgrade over an existing data dir, then reindex and switch

With the old release: `scoped` folder `upfolder` (100 documents and two notes, tags and expiry date), folder `upmodel` (50 and two) with a model change left pending, and `agent` by MCP `ingest_file`. The tags were applied after the old server's first restart (see "Findings"). Stop it and start the new server on the same data dir.

| Check | Observed | Result |
| --- | --- | --- |
| Start | `/ready` all `ok` | pass |
| Nothing changes by starting | every column of every chunk row of the three tables is identical to a copy taken before the new server started; counts, search hits and scores and the pending model are the same (`/documents` and `/expiring` list the same rows in the new order and shape) | pass |
| Re-read of `upfolder` | `DONE`, 102 files, 0 failed; tags and expiry dates kept, `ingested_by` `reindex` | pass |
| The change left pending by the old release | `DONE`, 52 documents; only the `vector` column differs from the copy; nothing pending | pass |
| A switch set after the upgrade | `upfolder`: `DONE`, 102 documents, tags kept, `/explain` names the new model | pass |
| Collection without a source folder | `PATCH` of its model is refused, as before | pass |

## S17 findings

| Finding | Observed | Severity |
| --- | --- | --- |
| A cancelled job prints `Job CANCELLED: unknown error` | `collection reindex --wait` on a cancelled job has no server reason to show, so the shared job follower printed its fallback. Fixed after this run: the line is `Job CANCELLED` | minor, fixed |
| A writing `reindex-metadata` is accepted while a re-read runs | on 24,000 chunks it holds the collection lock for minutes: files of the running re-read then fail with `the collection was busy with another write` (`CANCELLED` with 36 succeeded, 2 failed), its pointer cleanup times out and a new reindex answers `store_busy`. S49 covers only the opposite order; the refresh's one table version per chunk (S18 finding) is the cause of the long hold | moderate |
| The first restart after `collection add` reads the whole folder again | 24,000 chunks: the startup sync took 9 minutes, `/ready` false meanwhile. The old release does the same (and there it also dropped tags and expiry dates), so S17 did not add it | moderate, pre-existing |
| Argument names differ between collection tools | `reindex_collection` takes `collection`, `update_collection` takes `collection_name`, `get_collection_meta` takes `name`; an agent that switches a model uses two of them | minor, pre-existing |
| Busy text over REST and CLI | `retry after Retry-After seconds (retry after 30s)` | minor, pre-existing |

## S17 clean up

Every server was stopped and `$T` moved to the trash. The shared model cache now also holds `snowflake/snowflake-arctic-embed-xs`.
