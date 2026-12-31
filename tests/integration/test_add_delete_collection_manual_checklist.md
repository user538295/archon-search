# Manual checks (T-3): upgrade over a data directory with leftover graph data

Executed 2026-12-31 by the implementing agent on macOS 27.2.1, two installed servers one after the other over one data directory. No key is recorded here: the server's key was a throwaway 64-hex key generated for this run (the default, admin key).

## Setup

| | Previous release | New release |
| --- | --- | --- |
| Source | tag `26.10.2296` (`67d59645`) | HEAD `cd0e2524` + working tree |
| Wheel | `archon_search-26.10.2296` | `archon_search-26.10.2296.post1.dev548` |
| Environment | Python 3.13.14, `[graph]` extra: gliner 0.2.31, lancedb 0.42.1 | the same |

```bash
T=$(mktemp -d /tmp/archon-t3.XXXXXX)                                  # pgYFsU in this run
git worktree add --detach <prev> 26.10.2296
(cd <prev> && uv build --wheel --out-dir $T/old)
(cd <repo> && uv build --wheel --out-dir $T/new)
for v in old new; do
    uv venv -p 3.13 $T/venv-$v
    VIRTUAL_ENV=$T/venv-$v uv pip install "$(ls $T/$v/*.whl)[graph]"
done
mkdir -p $T/data $T/home $T/corpus/notes && ln -s ~/.archon-search/models $T/data/models
printf '[graph]\nenabled = true\n' > $T/data/archon-search.toml
# the same environment for both servers and their CLI
export HOME=$T/home ARCHON_SEARCH_DATA_DIR=$T/data ARCHON_SEARCH_CONFIG=$T/data/archon-search.toml \
       ARCHON_SEARCH_PORT=<free port> ARCHON_SEARCH_API_KEY=<key> HF_HUB_OFFLINE=1
```

The user's running service and `~/.archon-search` configuration were not touched (only the model cache is read through the symlink).

`graph.py`, run with a wheel's venv, lists the tables of the index and the entities of each graph table:

```python
import sys, lancedb
db = lancedb.connect(sys.argv[1])
names = sorted(db.list_tables(limit=1000).tables)
print("tables:", names)
for n in names:
    if n.startswith("_archon_graph_"):
        t = db.open_table(n).to_arrow()
        if n.endswith("_nodes"):
            print(f"  {n}: rows={t.num_rows} entities={sorted(t.column('entity_name').to_pylist())}")
        else:
            print(f"  {n}: rows={t.num_rows}")
```

## 1. Upgrade from the previous release (companion: `test_e2e_leftoverGraph_goneWhenFolderAddedAgain`): PASS

### Previous release: add a folder with graph on, delete the collection

`$T/corpus/notes/history.md`:

```text
Marie Curie worked at the University of Paris. Pierre Curie was married to Marie Curie and founded the Radium Institute in Warsaw.
```

```bash
$T/venv-old/bin/archon-search serve &                                 # U=http://127.0.0.1:<port>
$T/venv-old/bin/archon-search collection add $T/corpus/notes --wait --api-url $U
$T/venv-old/bin/python graph.py $T/data/search
$T/venv-old/bin/archon-search collection remove notes --api-url $U
$T/venv-old/bin/python graph.py $T/data/search
kill %1
```

Observed (real embedding and graph extraction models):

```text
Add collection job submitted: e9bbbce2-7e36-4e5c-b470-6e1a4d823aa1. Collection: 'notes'
Track progress with: archon-search jobs status e9bbbce2-7e36-4e5c-b470-6e1a4d823aa1
Collection 'notes' ingested successfully.
tables: ['_archon_collection_meta', '_archon_graph_default__notes_edges', '_archon_graph_default__notes_mentions', '_archon_graph_default__notes_nodes', 'notes']
  _archon_graph_default__notes_edges: rows=1
  _archon_graph_default__notes_mentions: rows=2
  _archon_graph_default__notes_nodes: rows=2 entities=['Marie Curie', 'Pierre Curie']
Removed collection 'notes'.
tables: ['_archon_collection_meta', '_archon_graph_default__notes_edges', '_archon_graph_default__notes_mentions', '_archon_graph_default__notes_nodes']
  _archon_graph_default__notes_edges: rows=1
  _archon_graph_default__notes_mentions: rows=2
  _archon_graph_default__notes_nodes: rows=2 entities=['Marie Curie', 'Pierre Curie']
```

The chunk table, the metadata row (`GET /collections/` answered `[]`) and the config entry (`collections = []`) were gone; the three graph tables stayed.

### New release: start over the same data directory, add the folder again

No migration command or other step ran between the two servers. `history.md` was replaced, so old and new entities differ:

```text
Alan Turing worked at the University of Manchester. Joan Clarke worked with Alan Turing at Bletchley Park.
```

```bash
$T/venv-new/bin/archon-search serve &
curl -s $U/health
$T/venv-new/bin/python graph.py $T/data/search                        # before the add
$T/venv-new/bin/archon-search collection add $T/corpus/notes --wait --api-url $U
$T/venv-new/bin/python graph.py $T/data/search                        # after the add
curl -H "Authorization: Bearer <key>" -H 'Content-Type: application/json' $U/search \
    -d '{"collection":"notes","query":"who worked where"}'
curl -H "Authorization: Bearer <key>" $U/collections/
kill %1
```

Observed (the `search:` and `collections:` lines are abridged from the `curl` answers to the result texts and five fields of each collection): the server started and answered `/health` with `{"status":"running"}`; its log holds no warning or error. Before the add the three old graph tables were there unchanged (`Marie Curie`, `Pierre Curie`) and `GET /collections/` answered `[]`. Then:

```text
Add collection job submitted: bfe2ffb5-8955-49f7-aa06-966da09a6ee7. Collection: 'notes'
Track progress with: archon-search jobs show bfe2ffb5-8955-49f7-aa06-966da09a6ee7
Collection 'notes' ingested successfully.
tables: ['_archon_collection_meta', '_archon_graph_default__notes_edges', '_archon_graph_default__notes_mentions', '_archon_graph_default__notes_nodes', 'notes']
  _archon_graph_default__notes_edges: rows=1
  _archon_graph_default__notes_mentions: rows=2
  _archon_graph_default__notes_nodes: rows=2 entities=['Alan Turing', 'Joan Clarke']
search:      ["Alan Turing worked at the University of Manchester. Joan Clarke worked with Alan Turing at Bletchley Park.\n"]
collections: [{"name":"notes","status":"indexed","doc_count":1,"chunk_count":1,"namespace":"default"}]
```

`graph.py` prints only row counts for edges and mentions, so every row of the three graph tables was also printed, with a second script run with the new wheel's venv from `$T`:

```python
import lancedb
db = lancedb.connect("data/search")
for n in sorted(db.list_tables(limit=1000).tables):
    if n.startswith("_archon_graph_"):
        rows = db.open_table(n).to_arrow().to_pylist()
        print(n, "rows", len(rows), "with 'Curie':", sum("curie" in str(r).lower() for r in rows))
        for r in rows:
            print("   ", {k: (v if len(str(v)) < 40 else str(v)[:12] + "…") for k, v in r.items() if k != "embedding" and not isinstance(v, list)})
```

```text
_archon_graph_default__notes_edges rows 1 with 'Curie': 0
    {'id': '2a3d47daab33…', 'source_node_id': '8fa8d5a6db26…', 'target_node_id': 'ed1fc7b7c3c9…', 'relationship_type': 'related_to', 'source_doc_id': '6bce1d441ed7…', 'extraction_method': None}
_archon_graph_default__notes_mentions rows 2 with 'Curie': 0
    {'entity_id': '8fa8d5a6db26…', 'chunk_id': '6bce1d441ed7…', 'doc_id': '6bce1d441ed7…'}
    {'entity_id': 'ed1fc7b7c3c9…', 'chunk_id': '6bce1d441ed7…', 'doc_id': '6bce1d441ed7…'}
_archon_graph_default__notes_nodes rows 2 with 'Curie': 0
    {'id': '8fa8d5a6db26…', 'entity_name': 'Alan Turing', 'entity_type': 'person', 'source_doc_id': '6bce1d441ed7…', 'collection_name': 'notes', 'entity_subtype': None, 'name_embedding': None, 'pagerank_score': None, 'source_path': None}
    {'id': 'ed1fc7b7c3c9…', 'entity_name': 'Joan Clarke', 'entity_type': 'person', 'source_doc_id': '6bce1d441ed7…', 'collection_name': 'notes', 'entity_subtype': None, 'name_embedding': None, 'pagerank_score': None, 'source_path': None}
```

The two nodes are the new ones, the one edge and both mentions point at them and at one document id, and no row holds "Curie".

## Cleanup

Both servers were stopped, the previous-release worktree removed and `$T` deleted.

# Manual checks (T-5): smoke run of add and delete on REST, MCP and CLI against an installed server (S27)

Executed 2026-12-31 by the implementing agent on macOS 27.2.1, watching on. Result: PASS on behaviour, no functional defect found; two readability observations are listed at the end. No key is recorded here: all keys were generated for this run and deleted with it.

## Setup

Wheel `archon_search-26.10.2296.post1.dev556`, built from HEAD `aaddfd1d` (clean tree) and installed into a fresh Python 3.13 venv. The user's running service and `~/.archon-search` configuration were not touched (only the model cache is read through the symlink).

```bash
T=$(mktemp -d /tmp/archon-t5.XXXXXX)                                  # Rnbj0E in this run
uv build --wheel --out-dir $T/dist && uv venv -p 3.13 $T/venv && VIRTUAL_ENV=$T/venv uv pip install $T/dist/*.whl
mkdir -p $T/data $T/home $T/corpus $T/keys && ln -s ~/.archon-search/models $T/data/models
printf '[collections]\nwatch = true\n' > $T/data/archon-search.toml
export HOME=$T/home ARCHON_SEARCH_DATA_DIR=$T/data ARCHON_SEARCH_CONFIG=$T/data/archon-search.toml ARCHON_SEARCH_PORT=57564 HF_HUB_OFFLINE=1
unset ARCHON_SEARCH_API_KEY ARCHON_SEARCH_KEY_FILE
A=$T/venv/bin/archon-search; U=http://127.0.0.1:57564
$A serve &
umask 077                                                             # key files are 0600
$A key create --namespace beta --admin --label beta_admin --api-url $U > $T/keys/beta_admin
$A key create --namespace beta --label beta_user --api-url $U > $T/keys/beta_user
$A key create --namespace default --label def_user --api-url $U > $T/keys/def_user
```

Keys used: `default` (the server's generated key, admin), `beta_admin`, `beta_user` (second namespace) and `def_user` (non-admin of `default`, needed to see a `default` folder and be refused). The CLI ran with the default key file, or with `ARCHON_SEARCH_API_KEY` set from a key file. REST calls used `httpx`, direct MCP calls the `fastmcp` client on `$U/mcp/`, both with the key in the `Authorization` header. The server started with no folder: `GET /status` answered `readiness.watcher` `{"running": true, "watching": []}`.

## 1. Add on all three: PASS

Each folder under `$T/corpus` held one Markdown file with one sentence.

| Call | Key | Observed |
| --- | --- | --- |
| `$A collection add $T/corpus/cli-notes` (and `cli-notes-wide` with `COLUMNS=120`) | default | exit 0, ticket lines |
| `$A collection add $T/corpus/cli-wait --wait` (and `cli-wait-wide` with `COLUMNS=120`) | default | exit 0, ticket lines and success line |
| `POST /collections/ {"path": "$T/corpus/rest-beta"}` | beta_admin | `202`, job `PENDING`, namespace `beta`; `GET /jobs/{id}` reached `DONE` |
| MCP `add_collection` `mcp-notes`, then `get_job` | default | ticket `PENDING`, then `DONE`, `result` `{"warnings": []}` |
| MCP `add_collection` `mcp-beta`, then `get_job` | beta_admin | the same, namespace `beta` |

CLI output (the same shape at both widths):

```text
Add collection job submitted: 513eb6c7-8cff-4f94-9ce8-675cf9b42a3f. Collection: 'cli_wait'
Track progress with: archon-search jobs show 513eb6c7-8cff-4f94-9ce8-675cf9b42a3f
Collection 'cli_wait' ingested successfully.
```

Afterwards `GET /status` listed all seven names in `readiness.watcher.watching`, `collections` in the config file held the seven folders (as `/private/tmp/...`), and `GET /collections/` showed five `default` and two `beta` collections, each `status` `done` with one chunk.

## 2. Search follows added, changed and removed files: PASS

In `cli-notes` (added by CLI), `mcp-notes` (MCP) and `rest-beta` (REST): `two.md` was written, then overwritten with another sentence, then deleted. After each step `POST /search` on that collection was polled every second. New text appeared, the old text was gone after the change, and `two.md` was gone after the removal, in all three; the first folder polled needed 5.2 s each time (the debounce), and the other two already matched when polled after it.

## 3. Refusals: PASS

Every row left the config file's folder list and the collection list unchanged.

| Request | Keys | REST | MCP (`error`, `code`) | CLI (exit 1, stderr) |
| --- | --- | --- | --- | --- |
| add a new folder | def_user, beta_user | `403 this operation requires an admin API key` | same text, `forbidden` | `Error: this operation requires an admin API key` |
| delete a listed folder (`mcp_notes`, `rest_beta`) | def_user, beta_user | `403`, same text | same text, `forbidden` | the same line |
| delete `default`'s `mcp_notes` | beta_user (REST, CLI), beta_admin (MCP) | `404 Collection 'mcp_notes' not found` | same text, `not_found` | `Error: Collection 'mcp_notes' not found` |
| add `relative/folder` | default | `400 path is unsafe: not_absolute` | same text, `path_unsafe` | `Error: path is unsafe: not_absolute` |
| add the listed `mcp-notes` | default | `409 collection already registered` | same text, `conflict` | `Error: collection already registered` |

CLI refusals were run at `COLUMNS=80` and 120 (also `add --wait` for the last two rows): one line of 35 to 47 characters each, identical at both widths.

## 4. Delete on all three: PASS

| Call | Key | Observed |
| --- | --- | --- |
| `$A collection remove cli_notes` (80), `cli_wait` (120) | default | `Removed collection 'cli_notes'.` / `'cli_wait'.` |
| `$A collection remove cli_notes_wide --json` | default | `{"deleted": true, "name": "cli_notes_wide"}` (indented over four lines) |
| `$A collection remove mcp_beta` | beta_admin | `Removed collection 'mcp_beta'.` |
| `DELETE /collections/cli_wait_wide`, `/collections/rest_beta` | default, beta_admin | `200 {"name": ..., "deleted": true}` |
| MCP `delete_collection` `mcp_notes`, and a freshly added `cli_again` | default, beta_admin | `{"name": ..., "deleted": true}` |

A second `collection remove cli_notes` answered `Error: Collection 'cli_notes' not found`. Both namespaces listed no collection; info, documents and search on the deleted names answered `404`; the config file held `collections = []`; `watching` was `[]`; every file was still on disk. A file written into `cli-notes` after the delete re-created nothing (checked 9 s later).

## 5. A real agent over MCP: PASS

`claude` 2.1.352 (model `claude-opus-5-5`), only this server, no built-in tools, no user settings, the default key in a 0600 file:

```bash
# $T/mcp.json: {"mcpServers":{"archon":{"type":"http","url":"http://127.0.0.1:57564/mcp/","headers":{"Authorization":"Bearer <key>"}}}}
claude -p "<prompt>" --mcp-config $T/mcp.json --strict-mcp-config --tools "" \
    --allowedTools "mcp__archon__add_collection,mcp__archon__get_job,mcp__archon__delete_collection,mcp__archon__list_collections" \
    --setting-sources "" --no-session-persistence --output-format stream-json --verbose
```

The prompt asked, naming no tool, to add `$T/corpus/agent-folder` and confirm it was indexed, to add the listed `mcp-notes` and report any refusal and what it says to do next, to delete the first collection and confirm, and to say whether each tool's description told it what to do. Calls observed: `add_collection` (ticket), `get_job` (`DONE`), `get_collection_meta` and `list_documents` (both denied by the allow list), `list_collections`, `add_collection` (`{"error": "collection already registered", "code": "conflict"}`), `delete_collection` (`{"name": "agent_folder", "deleted": true}`), `list_collections` (no `agent_folder`).

The agent finished all three steps without help. Its judgement: the descriptions of `add_collection` (mostly), `get_job`, `list_collections` and `delete_collection` told it what to do (job ticket then `get_job`, poll to a final status, admin key, busy errors, partial delete). Unclear to it: `add_collection` mentions neither `conflict` nor "already registered" and the refusal gives no next step (it concluded from `list_collections` that the folder was already indexed); the description does not say how the name is made from the folder path (it read it from the ticket); `list_collections` does not list the `status` values; `delete_collection` does not describe the success answer.

## Observations (not behaviour defects)

- `collection add` prints two ticket lines of 90 to 96 and 81 characters, so both wrap in an 80-column terminal (the first also at 80 for any name); at 120 columns neither wraps. They stay readable, and the job id is never cut by the program. The success, `remove` and refusal lines are at most 49 characters.
- `collection already registered` (all three interfaces) and `path is unsafe: not_absolute` say what is wrong but not what to do. The admin-key refusal names what is needed.

## Cleanup

The server was stopped and `$T` (data, keys, MCP config, venv, corpus) moved to `~/.Trash`.

## Re-run of step 5 after the `add_collection` description change (2026-12-31): PASS

Same isolation and `claude -p` options as above (`claude` 2.1.352, `claude-opus-5-5`), against wheel `26.10.2296.post1.dev557` built from the main checkout at `31abd722` with its uncommitted changes, on port 62048. `listed` was added by CLI first. The agent added `agent-folder` (`add_collection`, then `get_job` `DONE`), was refused `listed` with `{"error": "collection already registered", "code": "conflict"}` and `relative/folder` with `{"error": "path is unsafe: not_absolute", "code": "path_unsafe"}`, then deleted `agent_folder` (`{"name": "agent_folder", "deleted": true}`) and confirmed with `list_collections` that only `listed` remained.

The agent reported that the description now told it what both refusal codes mean, that a refused add changes nothing, and to give an absolute path after `path_unsafe`. Still unclear to it: `conflict` comes with no next step and does not say which of its two causes applied; "not allowed" under `path_unsafe` lists no reasons; `delete_collection` does not say whether a folder added at run time counts as a listed one. This replaces the first run's remark that `add_collection` does not mention `conflict`; the refusal texts themselves are unchanged. The server was stopped and `$T` moved to `~/.Trash`.
