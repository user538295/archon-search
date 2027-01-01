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

## CLI output in a terminal at 80 and 120 columns

Run on 2027-01-01, macOS arm64, real models, `main` at `d1c1d38d`. Result: **all outputs readable**, no product defect found.

### Setup (terminal)

A real `archon-search serve` on a free loopback port (`59005` in this run) with its own data dir `$T/data` (`$T` is `/private/tmp/s16-t6`; `models/` linked to `~/.archon-search/models`), its own config (`[ingest] max_file_mb = 1`, `[maintenance]` and `[backup]` `interval_hours = 0`) and its own API key; the installed service is not involved. Each command was run twice with stdin, stdout and stderr on a pseudo-terminal, once with its width set to 80 columns and once to 120 (`TIOCSWINSZ`, `COLUMNS` unset). `$M` is `$T/corpus/mixed`: `small.md`, `big.md` (about 1.8 MB of text) and a truncated `quarterly-financial-report-draft-for-review.pdf`. `docs.json` holds three documents with the `source_path`s `$T/corpus/v/otters.md` (text), `blank.md` (spaces only) and `empty.md` (empty string); `empty.json` is `[]`, `bad.json` is not JSON, `absent.json` does not exist.

The bytes the CLI wrote were the same at both widths for every command below (job ids aside), so each is shown once, unwrapped. Every command also had `--api-url http://127.0.0.1:59005` unless shown otherwise.

### `--help`

```text
$ archon-search ingest --help            # exit 0
Usage: archon-search ingest [OPTIONS]

  Ingest a file or directory, or prepared documents, into a collection.

Options:
  --path PATH          File or directory to ingest
  --documents PATH     JSON file holding a list of {text, source_path} objects
                       to ingest, instead of --path
  --collection TEXT    Collection name (required with --documents; with --path
                       it defaults to the file or directory name)
  --glob-pattern TEXT  Load only the files of a directory that match, e.g.
                       '*.md' for the top level or '**/*.md' to reach
                       subfolders too. Quote it, so the shell does not expand
                       it.
  --ttl SECONDS        Expire what is added after this many seconds
  --scope TAG          Tag what is added; repeat for more tags
  --wait               Poll until the ingest job completes
  --api-url TEXT       Base URL of the archon-search server.  [default:
                       http://localhost:8765]
  --api-key TEXT       API key (falls back to ARCHON_SEARCH_API_KEY env var or
                       the key file).
  --help               Show this message and exit.
```

### Ticket, full load, partial load, failed job

```text
$ archon-search ingest --path $M/small.md --collection ticket            # exit 0
Ingest job submitted: 635e95dc-701d-4ba4-bd12-360c08434166. Collection: 'ticket'
Track progress with: archon-search jobs show 635e95dc-701d-4ba4-bd12-360c08434166

$ archon-search ingest --path $M/small.md --collection full --wait        # exit 0
Ingest job submitted: 38136035-9451-4e42-bb9f-01aafb387455. Collection: 'full'
Track progress with: archon-search jobs show 38136035-9451-4e42-bb9f-01aafb387455
Ingest complete for 'full'.

$ archon-search ingest --path $M --collection mixed --wait               # exit 3
Ingest job submitted: 65985226-f907-4be2-81fa-9545a53ac49e. Collection: 'mixed'
Track progress with: archon-search jobs show 65985226-f907-4be2-81fa-9545a53ac49e
Not everything was added to 'mixed': 2 not added.
/private/tmp/s16-t6/corpus/mixed/big.md: File size 2 MB exceeds the configured limit of 1 MB (`[ingest].max_file_mb`). Raise the limit in `archon-search.toml` or split the file.
/private/tmp/s16-t6/corpus/mixed/quarterly-financial-report-draft-for-review.pdf: Failed to parse: the document could not be parsed; see the server log for details

$ archon-search ingest --documents $T/corpus/docs.json --collection docs --wait   # exit 3
Ingest job submitted: ac91e9fb-2fb3-4019-ad2e-81bf26368dd7. Collection: 'docs'
Track progress with: archon-search jobs show ac91e9fb-2fb3-4019-ad2e-81bf26368dd7
Not everything was added to 'docs': 2 not added.
/private/tmp/s16-t6/corpus/v/blank.md: no text to index
/private/tmp/s16-t6/corpus/v/empty.md: document requires a non-empty 'text' and 'source_path'

$ archon-search ingest --path $T/corpus/nope --collection nope --wait     # exit 1
Ingest job submitted: 7155febf-405a-437b-9f24-1d54e66090eb. Collection: 'nope'
Track progress with: archon-search jobs show 7155febf-405a-437b-9f24-1d54e66090eb
Job FAILED: path does not exist or is not a file/directory: /private/tmp/s16-t6/corpus/nope
```

### Refusals

```text
$ archon-search ingest --path $M/big.md --collection big                  # exit 1
Error: File size 2 MB exceeds the configured limit of 1 MB (`[ingest].max_file_mb`). Raise the limit in `archon-search.toml` or split the file.
$ archon-search ingest --path $M --collection mixed --ttl 0               # exit 1
Error: chunk_ttl_seconds must be in [1, 2147483647], got 0
$ archon-search ingest --path $M --collection mixed --scope '' --scope 'bad tag!'   # exit 1
Error: each scope string must be 1–255 chars; got 0
$ archon-search ingest --path $M --collection 'bad name!'                 # exit 1
Error: collection name cannot be stored; it must be 1 to 64 letters, digits, '_' or '-', starting with a letter or digit; a new name has no '__' and no trailing '_'
$ archon-search ingest --path $M --collection mixed --glob-pattern '../*.md'        # exit 1
Error: glob_pattern is unsafe: contains_dotdot
$ archon-search ingest --path $M/small.md --collection mixed --glob-pattern '*.md'  # exit 1
Error: glob_pattern applies to a directory path only
$ archon-search ingest --documents $T/corpus/docs.json --collection docs --glob-pattern '*.md'   # exit 1
Error: glob_pattern applies to a directory path only
$ archon-search ingest --documents $T/corpus/empty.json --collection docs  # exit 1
Error: documents must not be empty
$ archon-search ingest --documents $T/corpus/bad.json --collection docs    # exit 1
Error: the documents file is not JSON
$ archon-search ingest --documents $T/corpus/absent.json --collection docs # exit 1
Error: cannot read the documents file: No such file or directory
$ archon-search ingest                                                     # exit 1
Error: give path or documents
$ archon-search ingest --path $M --documents $T/corpus/docs.json           # exit 2
Usage: archon-search ingest [OPTIONS]
Try 'archon-search ingest --help' for help.

Error: give either path or documents, not both
$ archon-search ingest --documents $T/corpus/docs.json                     # exit 2
Usage: archon-search ingest [OPTIONS]
Try 'archon-search ingest --help' for help.

Error: --documents needs --collection
$ archon-search ingest --path $M --collection mixed --api-key 000…000      # exit 1
Error: the server rejected the API key. Check --api-key, ARCHON_SEARCH_API_KEY or the key file.
$ archon-search ingest --path $M --collection mixed --api-url http://127.0.0.1:1    # exit 1
archon-search serve is not running. Start it first with: archon-search serve
```

### Readability

| Check | Observed | Result |
| --- | --- | --- |
| `--help` at 80 and 120 columns | every line is under 80 columns (the help is laid out for 80 at both widths), options and their texts align, no option text is cut | pass |
| Ticket and completion lines | the longest is 81 columns (`Track progress with: …`): at 80 columns the terminal moves the last character of the job id to the next row, at 120 it fits; the id still copies as one string | pass |
| The partial-load list (exit 3) | one entry per line, each starting with the path of what was not added, then the reason; the long entries take 3 rows at 80 columns and 2 at 120, wrapped by the terminal, and the next entry starts on a new row, so the entries stay apart | pass |
| Refusals | one `Error:` line naming what is wrong, at most 3 rows at 80 columns; the two usage errors add click's usage block | pass |
| Wording | a server refusal is the server's own text, so it names the request fields (`chunk_ttl_seconds`, `glob_pattern`) and not the options `--ttl` and `--glob-pattern`, and a pattern refusal ends in a reason code (`contains_dotdot`); the meaning is clear from the command that was typed | pass |

Stop the server and move `$T` to the trash.

## A fresh agent on the MCP ingest tools

Run on 2027-01-01 by a fresh agent that had not built the feature, against a real `archon-search serve` from the slice's checkout (server version 4.1.4, real models). It judged the tool descriptions, refusals and results of `ingest_file`, `ingest_directory` and `ingest_documents`. Result: `ingest_file` usable; `ingest_directory` not acceptable and `ingest_documents` needing work as run, with the dispositions below.

### Setup (agent pass)

Own temp data dir `/tmp/judge.4nZPfw/data` with a clone of the model cache, own API key, free port `58174`; `[ingest] max_file_mb = 1`, `[database] db_path` and `eager_load_embedders = false`, `[logging] log_file` inside the temp dir. The installed service was not involved. The server was stopped and the port freed afterwards.

```bash
mktemp -d /tmp/judge.XXXXXX
mkdir -p data files && cp -cR ~/.archon-search/models data/models
openssl rand -hex 32 > key
env ARCHON_SEARCH_DATA_DIR=/tmp/judge.4nZPfw/data ARCHON_SEARCH_API_KEY=$(cat /tmp/judge.4nZPfw/key) uv run archon-search serve
# calls: a standard-library JSON-RPC client against http://127.0.0.1:58174/mcp/ ; progress checked with an MCP SDK client
```

### Per-tool verdicts

| Tool | Verdict | Why |
| --- | --- | --- |
| `ingest_file` | usable | refusals are mostly actionable; the description has gaps and unreadable or garbage files are mishandled |
| `ingest_directory` | not acceptable | can answer `internal_error`, reports `ok` for files it did not index, an empty glob result is silent |
| `ingest_documents` | needs work | can answer `internal_error`; the description omits TTL, scopes and refusals |

What worked: bad TTL, scope and collection values give clear refusals; per-file `file_too_large` and `parse_error` appear inside folder results; folder progress arrived as `1/3`, `2/3`, `3/3`; scopes and TTL showed in `list_documents` and `list_expiring_documents`. Concurrent calls did not trigger `ingest_busy`.

### Findings and dispositions

| Finding | Observed (`ingest_*` call and answer) | Disposition |
| --- | --- | --- |
| M1 (major) | `ingest_directory` on a folder holding one empty file, or `ingest_documents` with one blank text, into a new collection answers `internal_error` (`ValueError: Table ... was not found` in the log) | fixed in a follow-up commit of this slice |
| M2 (major) | a blank or empty folder file is `status: ok`, 0 chunks, while the other two tools answer `no text to index` | by design (S47) |
| M3 (major) | loading content that became blank keeps the old content searchable, and the description does not say so | the behaviour is a limitation the plan accepts; the missing note is added to the tool descriptions in the follow-up commit |
| D1 (moderate) | a glob that matches nothing answers an empty list, its syntax is undocumented, hidden files and symlinks are skipped without a result entry | tool descriptions updated in the follow-up commit |
| D2 (moderate) | `ingest_documents` does not describe `chunk_ttl_seconds`, `chunk_scopes`, most of its refusals, or whether one bad entry refuses the whole call | tool descriptions updated in the follow-up commit |
| D3 (moderate) | the size refusal of `ingest_documents` speaks of a file and names no `documents[i]` | kept: the same message on all interfaces (S23) |
| D4 (moderate) | unknown fields in a document are dropped silently | tool descriptions updated in the follow-up commit |
| F1 (moderate) | binary and fake `.docx` files are reported as indexed | pre-existing parser behaviour, not changed |
| F2 (moderate) | a file without read permission is reported as `parse_error` | pre-existing parser behaviour, not changed |
| F3 (moderate) | the descriptions do not say `path` must be absolute (`path is unsafe: not_absolute`, `~` is not expanded) | tool descriptions updated in the follow-up commit |
| Server log | `broken.pdf` failed with an `AttributeError` (`take_load_error`) in the PDF renderer | pre-existing parser behaviour, not changed |
| Minor | undocumented collection auto-creation, name rules and success fields; symlinks resolved in `source_path`; the later of two equal `source_path` values wins silently; an empty text has `doc_id: ""` and another message than a blank one; no batch guidance (1001 short documents took 80 s); `File size 3 MB` for a 2.24 MB file; `no text to index` has `code: null`; argument errors are raw validation text; `/mcp` answers `307` to `/mcp/` | not changed |
