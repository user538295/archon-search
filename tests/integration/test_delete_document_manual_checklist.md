# Manual checks (T-1, T-2): delete a document on REST, MCP and `document delete`

Executed 2026-12-31 by the implementing agent, each task on its own installed server (T-1: checks 1 and 2; T-2: check 3). No key is recorded here: `<key>` is a throwaway 64-hex key generated for this run (the server's default, admin key), `<key2>` a non-admin key of the namespace `team-two`.

## Setup

```bash
T=$(mktemp -d /tmp/archon-t1.XXXXXX)                                  # Dvt4G2 in this run
uv build --wheel --out-dir $T/dist                                    # archon_search-26.10.2296.post1.dev493, HEAD + working tree
uv venv -p 3.13 $T/venv && VIRTUAL_ENV=$T/venv uv pip install $T/dist/*.whl
mkdir -p $T/data && ln -s ~/.archon-search/models $T/data/models
env -u ARCHON_SEARCH_CONFIG ARCHON_SEARCH_DATA_DIR=$T/data ARCHON_SEARCH_PORT=<free port> \
    ARCHON_SEARCH_API_KEY=<key> HF_HUB_OFFLINE=1 $T/venv/bin/archon-search serve
```

The user's `com.archon.search` service and `~/.archon-search` configuration were not touched (only the model cache is read through the symlink). The corpus `$T/corpus` holds six files copied from `Documentation/UserManual/`.

```bash
# with ARCHON_SEARCH_API_KEY=<key> and ARCHON_SEARCH_DATA_DIR=$T/data exported
$T/venv/bin/archon-search ingest --path $T/corpus --collection t1docs --api-url http://127.0.0.1:<port> --wait
$T/venv/bin/archon-search key create --namespace team-two --label t1 --api-url http://127.0.0.1:<port>   # <key2>, admin: false
curl -H "Authorization: Bearer <key2>" -H 'Content-Type: application/json' http://127.0.0.1:<port>/ingest \
    -d '{"collection":"t1theirs","documents":[{"text":"A note of the second namespace.","source_path":"/notes/theirs.md"}]}'
```

(`<key2>` ingests inline: path-based ingest by it is refused without `[ingest].allowed_roots`.)

## 1. Installed server smoke (companions: `test_delete_document_on_all_three`, `test_delete_document_not_found_on_all_three`): PASS

```bash
ARCHON_SEARCH_API_KEY=<key> KEY2=<key2> $T/venv/bin/python smoke.py http://127.0.0.1:<port> $T/venv/bin/archon-search
```

`smoke.py`, run with the wheel's venv:

```python
import asyncio, json, os, subprocess, sys
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

U, CLI = sys.argv[1], sys.argv[2]
KEY, KEY2 = os.environ["ARCHON_SEARCH_API_KEY"], os.environ["KEY2"]

def rest(method, path, key, body=None):
    cmd = ["curl", "-s", "-w", "\n%{http_code}", "-X", method, "-H", f"Authorization: Bearer {key}", f"{U}{path}"]
    if body is not None:
        cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
    text, status = subprocess.check_output(cmd, text=True).rsplit("\n", 1)
    return int(status), json.loads(text)

def cli(key, *args):
    done = subprocess.run([CLI, "document", "delete", *args, "--api-url", U], capture_output=True, text=True,
                          env=os.environ | {"ARCHON_SEARCH_API_KEY": key})
    return f"exit={done.returncode} stdout={done.stdout!r} stderr={done.stderr!r}"

async def mcp(key, collection, doc_id):
    async with create_mcp_http_client(headers={"Authorization": f"Bearer {key}"}) as http, streamable_http_client(f"{U}/mcp/", http_client=http) as streams:
        async with ClientSession(*streams[:2]) as s:
            await s.initialize()
            res = await s.call_tool("delete_document", {"collection": collection, "doc_id": doc_id})
            return f"isError={res.is_error} {json.dumps(res.structured_content)}"

def docs(collection, key):
    status, body = rest("GET", f"/collections/{collection}/documents", key)
    assert status == 200, body
    return body

def counts(collection, key):
    body = rest("GET", f"/collections/{collection}", key)[1]
    return f"doc_count={body['doc_count']} chunk_count={body['chunk_count']}"

def found(doc_id):
    status, body = rest("POST", "/search", KEY, {"query": "install archon-search with Docker", "collection": "t1docs", "top_k": 50})
    assert status == 200, body
    return sum(r["doc_id"] == doc_id for r in body["results"])

async def one(interface, key, collection, doc_id):
    if interface == "rest":
        return "%s %s" % rest("DELETE", f"/collections/{collection}/documents/{doc_id}", key)
    if interface == "mcp":
        return await mcp(key, collection, doc_id)
    return cli(key, collection, doc_id)

async def main():
    items = docs("t1docs", KEY)["items"]
    victims = {"rest": items[0], "mcp": items[1], "cli": items[2]}
    wrong = items[3]["doc_id"]
    print("before", docs("t1docs", KEY)["total"], counts("t1docs", KEY))
    print("== default key: delete, then repeat")
    for interface, item in victims.items():
        doc_id, name = item["doc_id"], item["source_path"].rsplit("/", 1)[-1]
        print(f"-- {interface}: {name} chunk_count={item['chunk_count']} search_hits_before={found(doc_id)}")
        print("first ", await one(interface, KEY, "t1docs", doc_id))
        listed = doc_id in [i["doc_id"] for i in docs("t1docs", KEY)["items"]]
        print(f"listed={listed} search_hits_after={found(doc_id)} total={docs('t1docs', KEY)['total']} {counts('t1docs', KEY)} file_exists={os.path.exists(item['source_path'])}")
        print("repeat", await one(interface, KEY, "t1docs", doc_id))
    print("cli --json repeat", cli(KEY, "t1docs", victims["cli"]["doc_id"], "--json"))
    before = docs("t1docs", KEY)
    for name in ("t1docs", "nowhere"):
        print(f"== non-admin key of team-two, collection {name}")
        for interface in ("rest", "mcp", "cli"):
            print(interface, await one(interface, KEY2, name, wrong))
    print("t1docs unchanged", docs("t1docs", KEY) == before, counts("t1docs", KEY))
    print("== admin (default) key, collection of team-two")
    theirs = docs("t1theirs", KEY2)
    print("theirs before total", theirs["total"], counts("t1theirs", KEY2))
    print("rest", await one("rest", KEY, "t1theirs", theirs["items"][0]["doc_id"]))
    print("theirs after total", docs("t1theirs", KEY2)["total"], counts("t1theirs", KEY2))
    print("admin own list of t1theirs", rest("GET", "/collections/t1theirs/documents", KEY))

asyncio.run(main())
```

Observed (real embedding model; `search_hits` is the number of the document's chunks among 50 search results):

```text
before 6 doc_count=6 chunk_count=173
== default key: delete, then repeat
-- rest: 100_jobs_and_async_operations.md chunk_count=30 search_hits_before=1
first  200 {'deleted': 30}
listed=False search_hits_after=0 total=5 doc_count=5 chunk_count=143 file_exists=True
repeat 404 {'detail': 'Document not found'}
-- mcp: 10_installation.md chunk_count=21 search_hits_before=13
first  isError=False {"deleted": 21}
listed=False search_hits_after=0 total=4 doc_count=4 chunk_count=122 file_exists=True
repeat isError=False {"error": "Document not found", "code": "not_found"}
-- cli: 140_running_with_docker.md chunk_count=34 search_hits_before=28
first  exit=0 stdout="Deleted document 415face706177a7d06c8db53605d36c77e29a28d5db6a5996de660fd2fadb7c8 from collection 't1docs' (chunks removed: 34).\nThe file on disk is kept: a later sync or reindex can add the document again if it is still there.\n" stderr=''
listed=False search_hits_after=0 total=3 doc_count=3 chunk_count=88 file_exists=True
repeat exit=1 stdout='' stderr='Error: Document not found\n'
cli --json repeat exit=1 stdout='' stderr='Error: Document not found\n'
== non-admin key of team-two, collection t1docs
rest 404 {'detail': "Collection 't1docs' not found"}
mcp isError=False {"error": "Collection 't1docs' not found", "code": "not_found"}
cli exit=1 stdout='' stderr="Error: Collection 't1docs' not found\n"
== non-admin key of team-two, collection nowhere
rest 404 {'detail': "Collection 'nowhere' not found"}
mcp isError=False {"error": "Collection 'nowhere' not found", "code": "not_found"}
cli exit=1 stdout='' stderr="Error: Collection 'nowhere' not found\n"
t1docs unchanged True doc_count=3 chunk_count=88
== admin (default) key, collection of team-two
theirs before total 1 doc_count=1 chunk_count=1
rest 200 {'deleted': 1}
theirs after total 0 doc_count=0 chunk_count=0
admin own list of t1theirs (404, {'detail': "Collection 't1theirs' not found"})
```

Informational, not part of this T-1 check (admin reach belongs to T-2): the `admin (default) key` block above. That delete across namespaces wrote one line to `$T/data/logs/archon-search.log`:

```text
INFO archon_search.services.documents_service delete document: caller_namespace='default' owner_namespace='team-two' collection='t1theirs' doc_id=71de24162a5d3e2b1090d7f9f182fb5b4ccec9ce055dd42a088fc0e92e481c15 deleted=1
```

## 2. Real agent over MCP (companion: `test_delete_document_not_found_on_all_three`): PASS

The agent (Claude Code under omp) mounted the server into its own tool interface and called the tool itself.

```bash
o2ctl mcp mount t1archon --url http://127.0.0.1:<port>/mcp/ --token <key>    # mounted t1archon (http, connected): 26 tools
mcp-t1archon delete_document --help
mcp-t1archon delete_document <collection> <doc_id>
o2ctl mcp mount t1other --url http://127.0.0.1:<port>/mcp/ --token <key2>
mcp-t1other delete_document t1docs <doc_id>
o2ctl mcp unmount t1other && o2ctl mcp unmount t1archon
```

The advertised description, as the agent read it:

```text
Remove one document from a collection's search index; ``deleted`` counts the removed chunks.

Only the index changes: the file stays on disk, and a later sync or reindex can add the document again.
``doc_id`` comes from ``list_documents``. An unknown collection or document (an already deleted one included)
is a ``not_found`` error.
```

Both arguments, `collection` and `doc_id`, are required; there is no `namespace`.

| Call | Observed |
| --- | --- |
| `t1docs`, a listed document | `{"deleted":37}` |
| the same again | `{"error":"Document not found","code":"not_found"}` |
| `t1docs`, 64 zeros | `{"error":"Document not found","code":"not_found"}` |
| `t1docs`, `not-an-id` | `{"error":"Document not found","code":"not_found"}` |
| `nowhere`, a listed document | `{"error":"Collection 'nowhere' not found","code":"not_found"}` |
| `<key2>`: `t1docs`, a listed document | `{"error":"Collection 't1docs' not found","code":"not_found"}` |
| `doc_id` only | refused by the agent's tool client from the advertised schema: ``missing required argument `collection` `` |

As the agent read them: the two `not_found` texts say which of the collection and the document is missing, and a repeated delete cannot be mistaken for a success. After the calls `list_documents` showed the two remaining documents (`total` 2), and all six files were still in `$T/corpus`.

## Cleanup of checks 1 and 2

The server was stopped, both MCP mounts removed and `$T` moved to the trash.

## 3. Installed server admin delete (companion: `test_delete_document_admin_reach`): PASS

Same setup as above, on a fresh temp directory (`/tmp/archon-t2.*`): the wheel built from HEAD `5c11c7e4` (`archon_search-26.10.2296.post1.dev501`), its own venv, data directory, port and throwaway `<key>`; no corpus ingest. The collection `t2theirs` belongs to `team-two`: `<key2>` ingests four user manual files into it inline.

```bash
$T/venv/bin/archon-search key create --namespace team-two --label t2 --api-url http://127.0.0.1:<port>   # <key2>, admin: false
ARCHON_SEARCH_API_KEY=<key> ARCHON_SEARCH_DATA_DIR=$T/data KEY2=<key2> \
    $T/venv/bin/python admin.py http://127.0.0.1:<port> $T/venv/bin/archon-search <repo>/Documentation/UserManual
```

`admin.py`, run with the wheel's venv:

```python
import asyncio, json, os, subprocess, sys
from pathlib import Path
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

U, CLI, MANUAL = sys.argv[1], sys.argv[2], Path(sys.argv[3])
KEY, KEY2 = os.environ["ARCHON_SEARCH_API_KEY"], os.environ["KEY2"]

def rest(method, path, key, body=None):
    cmd = ["curl", "-s", "-w", "\n%{http_code}", "-X", method, "-H", f"Authorization: Bearer {key}", f"{U}{path}"]
    if body is not None:
        cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
    text, status = subprocess.check_output(cmd, text=True).rsplit("\n", 1)
    return int(status), json.loads(text)

async def delete(interface, doc_id):
    if interface == "rest":
        return "%s %s" % rest("DELETE", f"/collections/t2theirs/documents/{doc_id}", KEY)
    if interface == "cli":
        done = subprocess.run([CLI, "document", "delete", "t2theirs", doc_id, "--api-url", U], capture_output=True, text=True)
        return f"exit={done.returncode} stdout={done.stdout!r} stderr={done.stderr!r}"
    async with create_mcp_http_client(headers={"Authorization": f"Bearer {KEY}"}) as http, streamable_http_client(f"{U}/mcp/", http_client=http) as streams:
        async with ClientSession(*streams[:2]) as session:
            await session.initialize()
            res = await session.call_tool("delete_document", {"collection": "t2theirs", "doc_id": doc_id})
            return f"isError={res.is_error} {json.dumps(res.structured_content)}"

def docs():
    status, body = rest("GET", "/collections/t2theirs/documents", KEY2)
    assert status == 200, body
    return body

def counts():
    body = rest("GET", "/collections/t2theirs", KEY2)[1]
    return f"total={docs()['total']} doc_count={body['doc_count']} chunk_count={body['chunk_count']}"

def hits(doc_id):
    status, body = rest("POST", "/search", KEY2, {"query": "install archon-search", "collection": "t2theirs", "top_k": 50})
    assert status == 200, body
    return sum(r["doc_id"] == doc_id for r in body["results"])

def admin_view():
    print("admin list     ", *rest("GET", "/collections/t2theirs/documents", KEY))
    print("admin info     ", *rest("GET", "/collections/t2theirs", KEY))
    print("admin search   ", *rest("POST", "/search", KEY, {"query": "install", "collection": "t2theirs"}))

async def main():
    files = sorted(MANUAL.glob("*.md"), key=lambda p: p.stat().st_size)[:4]
    documents = [{"text": p.read_text(), "source_path": f"/notes/{p.name}"} for p in files]
    print("ingest by <key2>", rest("POST", "/ingest", KEY2, {"collection": "t2theirs", "documents": documents})[0])
    for _ in range(120):
        status, body = rest("GET", "/collections/t2theirs/documents", KEY2)
        if status == 200 and body["total"] == 4:
            break
        await asyncio.sleep(1)
    items = docs()["items"]
    admin_view()
    print("owner before   ", counts())
    for interface, item in zip(("rest", "mcp", "cli"), items):
        doc_id = item["doc_id"]
        print(f"== {interface}: {item['source_path']} chunk_count={item['chunk_count']} owner_search_hits={hits(doc_id)}")
        print("first ", await delete(interface, doc_id))
        listed = doc_id in [i["doc_id"] for i in docs()["items"]]
        print(f"owner after     listed={listed} search_hits={hits(doc_id)} {counts()}")
        print("repeat", await delete(interface, doc_id))
    print("== admin view afterwards")
    admin_view()
    print("kept", [i["source_path"] for i in docs()["items"]])

asyncio.run(main())
```

Observed (`owner` lines are read with `<key2>`, everything else is done with the default key):

```text
ingest by <key2> 202
admin list      404 {'detail': "Collection 't2theirs' not found"}
admin info      404 {'detail': "Collection 't2theirs' not found"}
admin search    404 {'detail': 'collection not found'}
owner before    total=4 doc_count=4 chunk_count=24
== rest: /notes/00_index.md chunk_count=4 owner_search_hits=4
first  200 {'deleted': 4}
owner after     listed=False search_hits=0 total=3 doc_count=3 chunk_count=20
repeat 404 {'detail': 'Document not found'}
== mcp: /notes/130_ttl_and_scoping.md chunk_count=7 owner_search_hits=7
first  isError=False {"deleted": 7}
owner after     listed=False search_hits=0 total=2 doc_count=2 chunk_count=13
repeat isError=False {"error": "Document not found", "code": "not_found"}
== cli: /notes/55_chunk_metadata_and_enrichment.md chunk_count=7 owner_search_hits=7
first  exit=0 stdout="Deleted document 78a1186cbd7354ae14fa4594d614faf1952e04f92e49940cef7a83480ebf5321 from collection 't2theirs' (chunks removed: 7).\nThe file on disk is kept: a later sync or reindex can add the document again if it is still there.\n" stderr=''
owner after     listed=False search_hits=0 total=1 doc_count=1 chunk_count=6
repeat exit=1 stdout='' stderr='Error: Document not found\n'
== admin view afterwards
admin list      404 {'detail': "Collection 't2theirs' not found"}
admin info      404 {'detail': "Collection 't2theirs' not found"}
admin search    404 {'detail': 'collection not found'}
kept ['/notes/70_code_graph_and_impact.md']
```

The admin reaches the documents only by deleting them: it does not see the collection before or after, and nothing was created under its namespace. Each delete across namespaces wrote one line to `$T/data/logs/archon-search.log`:

```text
INFO archon_search.services.documents_service delete document: caller_namespace='default' owner_namespace='team-two' collection='t2theirs' doc_id=0e781827b6569daea2d38af1766ee93be98ff405c6e8bf111b3ed35802f5da70 deleted=4
INFO archon_search.services.documents_service delete document: caller_namespace='default' owner_namespace='team-two' collection='t2theirs' doc_id=1898a3ed73b2885eb6c945bbf4703b7c77a99947d9329e63cef09ee3d0378aa5 deleted=7
INFO archon_search.services.documents_service delete document: caller_namespace='default' owner_namespace='team-two' collection='t2theirs' doc_id=78a1186cbd7354ae14fa4594d614faf1952e04f92e49940cef7a83480ebf5321 deleted=7
```

The server was stopped and `$T` moved to the trash.

The documentation sweep is not part of these checks; it is done under T-3.
