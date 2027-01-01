# Reindex and file-details refresh on REST, MCP and CLI: manual checklist (16-REINDEX)

Covers roadmap S18 only (`reindex_metadata`). Roadmap S17 (`reindex`) is not built.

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
