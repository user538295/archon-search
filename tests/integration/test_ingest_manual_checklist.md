# Ingest on REST, MCP and CLI: manual checklist (15-INGEST)

## Upgrade over an old data dir, then downgrade (S41)

Run on 2027-01-01, macOS arm64, real models. Previous release: tag `26.10.2296`. New build: `main` at `8fcd9fa5`. Result: **all checks passed**, no product defect found.

### Setup

`$T` is a fresh temporary directory and `$PORT` a free loopback port (`61075` in this run). The real `~/.archon-search` is used only for its model cache, and the installed service is not involved.

```bash
git worktree add --detach $T/old 26.10.2296 && (cd $T/old && uv sync)
mkdir -p $T/data $T/corpus/mixed
ln -s ~/.archon-search/models $T/data/models
printf '[ingest]\nmax_file_mb = 1\n\n[maintenance]\ninterval_hours = 0\n\n[backup]\ninterval_hours = 0\n\n[mcp]\nenabled = true\n' > $T/data/archon-search.toml
export ARCHON_SEARCH_DATA_DIR=$T/data ARCHON_SEARCH_CONFIG=$T/data/archon-search.toml ARCHON_SEARCH_PORT=$PORT ARCHON_SEARCH_API_KEY=$(openssl rand -hex 32) HF_HUB_OFFLINE=1
URL=http://127.0.0.1:$PORT; H="Authorization: Bearer $ARCHON_SEARCH_API_KEY"
printf '# Agent note\n\nOtters hold hands while asleep.\n' > $T/corpus/agent-note.md
printf '# Small\n\nBasalt cools in hexagonal columns.\n' > $T/corpus/mixed/small.md
python3 -c 'print("oversized line of filler text. "*60000)' > $T/corpus/mixed/big.md
```

`interval_hours = 0` means no scheduled maintenance pass, so only the manual trigger below retries. A server is started with `uv run --no-sync archon-search serve 2>&1 | tee -a $T/<log>` (`old-1.log`, `new.log`, `old-2.log`) from `$T/old` (old) or the checkout (new), with the variables above; wait for `GET $URL/ready` to answer `"ready":true`, and stop it before starting the other one.

MCP calls are JSON-RPC over `$URL/mcp` with the bearer key: `initialize`, then `notifications/initialized` with the returned `mcp-session-id` header, then `tools/call` with the tool name and arguments given below.

### Step 1: create the data with the previous release

```bash
curl -s -X POST $URL/ingest -H "$H" -H 'Content-Type: application/json' -d "{\"collection\":\"scoped\",\"path\":\"$T/corpus/reports-later\",\"chunk_scopes\":[\"team-a\"],\"chunk_ttl_seconds\":864000}"   # job A: the folder does not exist yet
# MCP tools/call ingest_file {"path": "$T/corpus/agent-note.md", "collection": "agent"}
curl -s -X POST $URL/ingest -H "$H" -H 'Content-Type: application/json' -d "{\"collection\":\"mixed\",\"path\":\"$T/corpus/mixed\"}"   # job B: one file over max_file_mb
(cd $T/old && uv run archon-search jobs show <job_id> --api-url $URL)   # jobs A and B
for c in scoped agent mixed; do curl -s $URL/collections/$c/documents -H "$H"; done
curl -s -X POST $URL/search -H "$H" -H 'Content-Type: application/json' -d '{"collection":"agent","query":"otters asleep"}' | jq -c '.results[]|{source_path,ingested_by,text}'
# after stopping the old server:
jq -c '(.jobs? // .) | if type=="object" then [.[]] else . end | .[] | {job_id,status,collection,ingest_options,result}' $T/data/archon-search-jobs.json
```

| Check | Observed | Result |
| --- | --- | --- |
| Job A fails and keeps its options | `FAILED`, error `path does not exist or is not a file/directory: $T/corpus/reports-later`; the jobs file holds `ingest_options` with `chunk_scopes: ["team-a"]`, `chunk_ttl_seconds: 864000`, `ingested_by: "http"` | pass |
| The MCP ingest is recorded | answer `status: ok`, 1 chunk; the `agent` listing has `agent-note.md` with 1 chunk and search shows `ingested_by: "http"` (the previous release's value for MCP) | pass |
| Job B carries `file_results` | `DONE`, `result.file_results` has one entry `status: error`, `code: file_too_large`; the `mixed` listing has only `small.md` (`total: 1`), the `scoped` listing is empty (`total: 0`) | pass |

### Step 2: start the new server on the same data dir and retry

```bash
mkdir -p $T/corpus/reports-later && printf '# Q1 report\n\nMaple syrup sales doubled in spring.\n' > $T/corpus/reports-later/q1.md
uv run archon-search jobs show <job_id> --api-url $URL
uv run archon-search jobs list --api-url $URL
for c in scoped agent mixed; do curl -s $URL/collections/$c/documents -H "$H"; done
curl -s -X POST $URL/maintenance/trigger -H "$H"; sleep 15
uv run archon-search jobs list --api-url $URL
uv run archon-search jobs show <retry_job_id> --api-url $URL
curl -s $URL/collections/scoped/documents -H "$H"
curl -s -X POST $URL/search -H "$H" -H 'Content-Type: application/json' -d '{"collection":"scoped","query":"maple syrup"}' | jq -c '.results[]|{source_path,ingested_by,scopes}'
curl -s "$URL/collections/scoped/expiring?within_hours=300" -H "$H"
curl -s -X POST $URL/search -H "$H" -H 'Content-Type: application/json' -d '{"collection":"agent","query":"otters asleep"}' | jq -c '.results[]|{source_path,ingested_by,scopes}'   # run before the two MCP calls below
jq -c '(.jobs? // .) | if type=="object" then [.[]] else . end | .[] | {job_id,status,source,retry_count,ingest_options,has_result:(.result!=null),file_results:.result.file_results}' $T/data/archon-search-jobs.json
grep -c glob_pattern $T/data/archon-search-jobs.json
printf '# Tide table\n\nHigh tide arrives at noon.\n' > $T/corpus/tide.md
# MCP tools/call ingest_file {"path": "$T/corpus/tide.md", "collection": "agent"}
# MCP tools/call ingest_documents {"collection": "agent", "documents": [{"text": "Glaciers carve U-shaped valleys.", "source_path": "$T/corpus/virtual/glacier.md"}]}
curl -s -X POST $URL/search -H "$H" -H 'Content-Type: application/json' -d '{"collection":"agent","query":"tide glacier otters"}' | jq -c '.results[]|{source_path,ingested_by,scopes}'
curl -s $URL/status -H "$H" | jq -c '.maintenance|{last_run_at,errors:[.collection_health[]?.last_error]}'
grep -nE 'ERROR|Traceback|WARNING' $T/new.log
```

| Check | Observed | Result |
| --- | --- | --- |
| Old jobs are shown and kept before the retry | jobs A (`FAILED`, same error) and B (`DONE`, same `file_results`) shown and listed, 2 of 2; the `agent` and `mixed` documents are unchanged | pass |
| The maintenance pass retries job A with its stored options | trigger answers `triggered`; a new job appears, `source: maintenance`, `retry_count: 1`, `DONE`, with the same `ingest_options`; `jobs list` shows 3 of 3 jobs, job A still `FAILED`; `/status` answers `"errors":[null,null,null]` | pass |
| Scopes, expiry and origin are kept on the retried load | `q1.md` has `scopes: ["team-a"]`, `/expiring` answers `earliest_expires_at: 2027-01-11T14:44:08.124045Z` (10 days after the retry), `overdue: false`; search shows `ingested_by: "http"` | pass |
| A job without a pattern stores no pattern key (S41) | `grep -c glob_pattern $T/data/archon-search-jobs.json` prints `0` | pass |
| The old MCP record is kept as it was | `agent-note.md` still reads `ingested_by: "http"` | pass |
| New MCP records say `mcp` | `tide.md` and `glacier.md` read `ingested_by: "mcp"` | pass |
| Server log | no `ERROR`, `WARNING` or traceback line | pass |

### Step 3: start the previous release again (downgrade)

```bash
curl -s $URL/ready
(cd $T/old && uv run archon-search --version)
curl -s -X POST $URL/search -H "$H" -H 'Content-Type: application/json' -d '{"collection":"agent","query":"tide glacier otters"}' | jq -c '.results[]|{source_path,ingested_by}'
for c in scoped agent mixed; do curl -s $URL/collections/$c/documents -H "$H" | jq -c '.items[]|{source_path,scopes}'; done
(cd $T/old && uv run archon-search jobs list --api-url $URL)
(cd $T/old && uv run archon-search jobs show <job_id> --api-url $URL)   # the retry job and job B
grep -nE 'ERROR|Traceback|WARNING' $T/old-2.log
```

| Check | Observed | Result |
| --- | --- | --- |
| The old server starts on the upgraded data dir | `--version` prints `archon-search, version 26.10.2296`, `/ready` answers `{"ready":true,"checks":{"storage":"ok","models":"ok","sync":"ok"}}`, no `ERROR`, `WARNING` or traceback line in the log | pass |
| `mcp` reads as `cli` | `tide.md` and `glacier.md` read `ingested_by: "cli"` over REST search; `agent-note.md` stays `http` | pass |
| Documents and scopes are kept | `scoped` lists `q1.md` with `scopes: ["team-a"]`; `agent` lists `agent-note.md`, `tide.md`, `glacier.md`; `mixed` lists `small.md` | pass |
| Jobs are kept | all 3 jobs listed; the retry job and job B shown, job B with its `file_results` | pass |

### Clean up

Stop the server, then `git worktree remove --force $T/old` and move `$T` to the trash.
