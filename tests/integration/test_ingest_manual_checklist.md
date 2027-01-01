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

## Server in a container without a mount of the caller's files (S44)

Run on 2027-01-01, macOS arm64, Docker Desktop (8 GB VM), real models. Image `archon-search-s16`, built from `main` at `9ce34e71`; host CLI and MCP client from `main` at `3a57bca8` (between the two commits the only change under `archon_search/` is `cli/ingest.py`, so the server code is the same). Result: **all checks passed**, no product defect found.

### Setup (S44)

`$T` is a fresh temporary directory. The container gets a copy of the model cache (without the graph model) and nothing else of the host: no mount of the caller's files, and `~/.archon-search` is neither mounted nor written. `ARCHON_EXTRAS=` skips the first-start install of the optional extras.

```bash
T=$(mktemp -d /tmp/s16-t5.XXXXXX); mkdir $T/models $T/caller
for e in ~/.archon-search/models/*; do [ "$(basename $e)" = graph ] || cp -R "$e" $T/models/; done
PORT=$(python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1])'); KEY=$(openssl rand -hex 32); URL=http://127.0.0.1:$PORT   # PORT was 57215
docker run -d --name archon-s16-t5 -p 127.0.0.1:$PORT:8765 -e ARCHON_SEARCH_API_KEY=$KEY -e ARCHON_EXTRAS= -e HF_HUB_OFFLINE=1 -v $T/models:/data/models archon-search-s16
curl -s $URL/ready
docker inspect archon-s16-t5 --format '{{range .Mounts}}{{.Type}} {{.Destination}}; {{end}}'
cat > $T/caller/documents.json <<JSON
[{"text": "Otters hold hands while asleep.", "source_path": "$T/caller/otters.md"}, {"text": "Basalt cools in hexagonal columns.", "source_path": "$T/caller/basalt.md"}]
JSON
printf '# Host only\n\nMaple syrup sales doubled in spring.\n' > $T/caller/host-only.md
docker exec archon-s16-t5 ls $T/caller
```

| Check | Observed | Result |
| --- | --- | --- |
| The server is ready | `{"ready":true,"checks":{"storage":"ok","models":"ok","sync":"ok"}}` | pass |
| The caller's files are out of its reach | mounts are `bind /data/models` and the image's anonymous `volume /data` only; `ls` answers `cannot access '$T/caller': No such file or directory`, exit 2 | pass |

### CLI `--documents`

```bash
uv run archon-search ingest --documents $T/caller/documents.json --collection by-cli --wait --api-url $URL --api-key $KEY
for q in "otters asleep" "basalt columns"; do curl -s -X POST $URL/search -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' -d "{\"collection\":\"by-cli\",\"query\":\"$q\"}" | jq -c '[.results[]|{source_path,ingested_by,text}]'; done
```

| Check | Observed | Result |
| --- | --- | --- |
| The documents load | `Ingest job submitted: 1c6df840-…. Collection: 'by-cli'`, then `Ingest complete for 'by-cli'.`, exit 0 | pass |
| They are searchable | each query ranks its own document first (`otters.md` for "otters asleep", `basalt.md` for "basalt columns"), both with `ingested_by: "cli"` and the sent text | pass |

### MCP `ingest_documents`

A FastMCP `Client(f"{URL}/mcp", auth=KEY)` over HTTP, run with `uv run python`, calls in one session:

- `ingest_documents` with `{"collection": "by-mcp", "documents": [{"text": "Glaciers carve U-shaped valleys.", "source_path": "$T/caller/glacier.md"}, {"text": "High tide arrives at noon.", "source_path": "$T/caller/tide.md"}]}`
- `search` with `{"collection": "by-mcp", "query": "glaciers valleys"}`, then with `"high tide noon"`

| Check | Observed | Result |
| --- | --- | --- |
| The documents load | two results in list order, each `status: "ok"`, `chunks_created: 1`, `code: null`, `error: null`, `warnings: []`, with its `source_path` | pass |
| They are searchable | `glacier.md` ranks first for "glaciers valleys", `tide.md` for "high tide noon", both with `ingested_by: "mcp"` and the sent text | pass |

### CLI `--path` of a host file

```bash
uv run archon-search ingest --path $T/caller/host-only.md --collection by-path --wait --api-url $URL --api-key $KEY
curl -s $URL/collections/by-path/documents -H "Authorization: Bearer $KEY"
uv run archon-search jobs list --api-url $URL --api-key $KEY
docker logs archon-s16-t5 2>&1 | grep -nE 'ERROR|Traceback|WARNING'
```

| Check | Observed | Result |
| --- | --- | --- |
| The load fails | a ticket, then `Job FAILED: path does not exist or is not a file/directory: /private$T/caller/host-only.md`, exit 1 | pass |
| Nothing is stored | `{"items":[],"next_cursor":null,"total":0}`; the empty `by-path` collection is the expected result for a missing path over REST (S21); `jobs list` shows the `by-path` job `FAILED` and the `by-cli` job `DONE` (MCP creates no job) | pass |
| Server log | one line, the `WARNING` of the failed `by-path` job with the same reason; no `ERROR` or traceback | pass |

### Clean up (S44)

```bash
docker rm -f -v archon-s16-t5 && trash $T
```
