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
