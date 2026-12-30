# Collection info — manual checklist (S9)

What no automated lane holds: whether the `collection info` rows read well on a real terminal (`CliRunner` has no terminal width), and a service-managed installed server used by a real LLM client. The row text per kind of collection, the rejected key and the upgraded tool surface are automated in `tests/integration/test_collection_info_e2e.py`.

## Terminal readability (task T-3)

### Procedure: terminal readability

1. Make a throwaway data directory outside `~/Documents`; symlink its `models` to `~/.archon-search/models`. Write its `archon-search.toml`: a free non-default `[server].port` and `[collections].collections` with two long folder paths, one with a Markdown file and one that does not exist.
2. Start `uv run --no-sync archon-search serve` with `ARCHON_SEARCH_DATA_DIR`, `ARCHON_SEARCH_CONFIG` and `ARCHON_SEARCH_API_KEY` set; wait for `GET /ready`. Ingest one document inline (`POST /ingest`) into a new collection and set the folder collection's description (`PUT /collections/{name}/description`).
3. In a terminal 80 columns wide, then 120, run `archon-search collection info <name> --api-url <url>` for the three collections. Judge whether the rows with a long path are readable.
4. Run `collection info` once with a wrong key. Stop the server.

### Run 2026-12-30 (macOS, branch `s9-t3` on a53a0dd7): pass

Data directory `/tmp/archon-s9-t3/data`, port 18794. The terminal was a `tmux` pane (a real PTY, `stty size` printed `200 80` and `200 120`); the text below is the captured screen. Of `~/.archon-search`, only the model cache was used, through the symlink. `GET /ready` answered `ready: true` with `sync: fail`, caused by the missing folder.

80 columns, the searchable folder collection:

```text
name: engineering_handbook_and_onboarding_documentation
description: Engineering handbook: onboarding, password reset and account recove
ry procedures for new staff.
description_source: manual
description_status: ok
namespace: default
path: /private/tmp/archon-s9-t3/corpora/clients/acme-corporation-archive/2026/en
gineering-handbook-and-onboarding-documentation
status: done
searchable: True
doc_count: 1
chunk_count: 1
active_embedding_model: BAAI/bge-small-en-v1.5
needs_reindex: False
last_indexed: 2026-12-30T17:09:54.733879+00:00
last_described: 2026-12-30T17:10:00.466393+00:00
default_ttl_seconds: None
schema_version: 1
centroid_present: True
acl_protected_count: 0
acl_open_count: 1
--- exit=0
```

80 columns, the missing folder, then the direct-ingest collection (no `path` row):

```text
name: quarterly_reports_that_were_moved_elsewhere
namespace: default
path: /private/tmp/archon-s9-t3/corpora/clients/acme-corporation-archive/2026/qu
arterly-reports-that-were-moved-elsewhere
status: not_yet_indexed
searchable: False
doc_count: 0
chunk_count: 0
active_embedding_model: BAAI/bge-small-en-v1.5
needs_reindex: False
last_indexed: never
default_ttl_seconds: None
schema_version: 0
centroid_present: False
acl_protected_count: 0
acl_open_count: 0
--- exit=0
name: direct-notes
namespace: default
status: indexed
searchable: True
doc_count: 1
chunk_count: 1
active_embedding_model: BAAI/bge-small-en-v1.5
needs_reindex: False
last_indexed: 2026-12-30T17:09:55.902847+00:00
default_ttl_seconds: None
schema_version: 1
centroid_present: True
acl_protected_count: 0
acl_open_count: 1
--- exit=0
```

120 columns printed the same rows with exit 0 for all three; only the two `path` rows wrap:

```text
path: /private/tmp/archon-s9-t3/corpora/clients/acme-corporation-archive/2026/engineering-handbook-and-onboarding-docume
ntation
path: /private/tmp/archon-s9-t3/corpora/clients/acme-corporation-archive/2026/quarterly-reports-that-were-moved-elsewher
e
```

Wrong key: exit 1, nothing on stdout, one stderr line: `Error: the server rejected the API key. Check --api-key, ARCHON_SEARCH_API_KEY or the key file.`

Judgement: readable. Each value is on its own `key: value` row; a long path or description wraps to a second line without a key prefix, so it is clearly a continuation, and `status` and `searchable` follow `path` directly, which puts the reason and the path side by side. The terminal wraps in the middle of a word, as for any long line. No change needed. After the run the server was stopped and port 18794 was free.

## Installed server, real agent (task T-4)

### Procedure: installed server, real agent

The user's `com.archon.search` service and `~/.archon-search` configuration stay untouched; only the model cache is shared. Work under `/tmp` (launchd can hang on a program under `~/Documents`).

1. `T=/tmp/archon-s9-t4`. From the checkout: `uv build --wheel -o $T/dist`, `uv venv -p 3.13 $T/venv`, `uv pip install --python $T/venv/bin/python $T/dist/*.whl`.
2. Create `$T/data` with a `models` symlink to `~/.archon-search/models`, and `$T/data/archon-search.toml` with a free `[server].port` and one `[collections].collections` folder under `$T` holding two Markdown files.
3. Write `~/Library/LaunchAgents/com.archon.search.s9manual.plist` (label `com.archon.search.s9manual`, program `$T/venv/bin/archon-search serve`, `ARCHON_SEARCH_DATA_DIR`, `ARCHON_SEARCH_CONFIG`, `HF_HUB_OFFLINE=1`, `KeepAlive`), with `/private/tmp` paths. `launchctl bootstrap gui/$(id -u) <plist>` and wait for `GET /ready`.
4. Run `claude -p --model haiku --strict-mcp-config --mcp-config <file> --setting-sources "" --tools "" --allowedTools mcp__archon-s9 --output-format stream-json --verbose`, the file naming `http://127.0.0.1:<port>/mcp` with the key of `$T/data/.search.env` as bearer. Ask it to read the folder collection with `get_collection_meta`, set its description with `set_collection_description`, and say whether `get_collections_meta` exists.
5. Compare the edit answer the agent received with `GET /collections/{name}`, MCP `get_collection_meta` and `collection info <name> --json` of the installed CLI.
6. `launchctl bootout gui/$(id -u)/com.archon.search.s9manual`, `trash` the plist and `$T`, check the port is free.

### Run 2026-12-30 (macOS, branch `s9-t4` on 8af8892c): pass

Wheel `archon_search-26.10.2296.post1.dev472`, installed with the newest dependency versions `uv pip` resolved (not `uv.lock`), port 18796. `launchctl print` showed `state = running`, `runs = 1`, program `/private/tmp/archon-s9-t4/venv/bin/archon-search`; `GET /ready` answered `{"ready":true,"checks":{"storage":"ok","models":"ok","sync":"ok"}}`, a call without a key `401`.

Agent: Claude Code 2.1.352, model `claude-haiku-5-5`, MCP server `connected`. Its init event listed 26 tools, all `mcp__archon-s9__*`, without `get_collections_meta`. It made two tool calls, with no permission denial:

```text
get_collection_meta {"name":"handbook"}
  -> 21 fields; description "", description_source null, doc_count 2, chunk_count 2, status "done", searchable true
set_collection_description {"collection_name":"handbook","description":"Onboarding handbook: password reset, account recovery and VPN access for new staff."}
  -> 21 fields; that description, description_source "manual", description_status "ok", last_described "2026-12-30T17:52:49.742305+00:00"
```

Its closing text reported the same values and that no `get_collections_meta` tool exists.

After the edit, the agent's edit answer, REST, MCP and `collection info handbook --json` (exit 0), each through `jq -S`, were identical: 21 fields, same SHA-1 `bbc52f09e48f`. The text `collection info handbook` showed the same description, source `manual`, status `ok`, the path and `last_described`. A raw `tools/list` returned 26 tools without `get_collections_meta`; calling it answered `isError: true`, `Unknown tool: 'get_collections_meta'`. The server log held no `ERROR` line or traceback, and neither it nor the agent transcript held the key.

After the run the temporary agent was booted out, its plist and `/tmp/archon-s9-t4` were moved to the Trash, port 18796 was free, and `launchctl list` showed only the entries present before.
