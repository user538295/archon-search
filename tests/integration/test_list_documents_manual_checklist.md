# T-1 manual checks: list documents on REST, MCP and `document list`

Executed 2026-12-30 by the implementing agent, all three on one installed server. No key is recorded here: `<key>` is a throwaway 64-hex key generated for this run.

## Setup

```bash
T=$(mktemp -d /tmp/archon-t1.XXXXXX)                                  # NqFyrL in this run
uv build --wheel --out-dir $T/dist                                    # archon_search-26.10.2296.post1.dev481, HEAD + working tree
uv venv -p 3.13 $T/venv && VIRTUAL_ENV=$T/venv uv pip install $T/dist/*.whl
mkdir -p $T/data && ln -s ~/.archon-search/models $T/data/models
env -u ARCHON_SEARCH_CONFIG ARCHON_SEARCH_DATA_DIR=$T/data ARCHON_SEARCH_PORT=<free port> \
    ARCHON_SEARCH_API_KEY=<key> HF_HUB_OFFLINE=1 $T/venv/bin/archon-search serve
```

The user's `com.archon.search` service and `~/.archon-search` configuration were not touched (only the model cache is read through the symlink). The corpus `$T/corpus` holds six files copied from `Documentation/UserManual/` and two notes under a deeply nested folder, one with spaces, brackets, a dash and non-ASCII letters in its name.

## 1. Installed server smoke (companion: `test_documents_walkIsCompleteAndEqual`): PASS

```bash
$T/venv/bin/archon-search ingest --path $T/corpus --collection t1docs --api-url http://127.0.0.1:<port> --wait
ARCHON_SEARCH_API_KEY=<key> $T/venv/bin/python walk.py http://127.0.0.1:<port> $T/venv/bin/archon-search
```

`walk.py`, run with the wheel's venv (`mcp` 2.4.1):

```python
import asyncio, json, os, subprocess, sys, urllib.parse, urllib.request
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

U, KEY, CLI, LIMIT = sys.argv[1], os.environ["ARCHON_SEARCH_API_KEY"], sys.argv[2], 3

def rest(cursor):
    q = {"limit": LIMIT} | ({"cursor": cursor} if cursor else {})
    cmd = ["curl", "-sf", "-H", f"Authorization: Bearer {KEY}", f"{U}/collections/t1docs/documents?{urllib.parse.urlencode(q)}"]
    return json.loads(subprocess.check_output(cmd))

def cli(cursor):
    cmd = [CLI, "document", "list", "t1docs", "--limit", str(LIMIT), "--json", "--api-url", U]
    return json.loads(subprocess.check_output(cmd + (["--cursor", cursor] if cursor else [])))

async def main():
    async with create_mcp_http_client(headers={"Authorization": f"Bearer {KEY}"}) as http, streamable_http_client(f"{U}/mcp/", http_client=http) as streams:
        async with ClientSession(*streams[:2]) as s:
            info = await s.initialize()
            cursor, page_no = None, 0
            while True:
                page_no += 1
                a, b = rest(cursor), cli(cursor)
                res = await s.call_tool("list_documents", {"collection": "t1docs", "limit": LIMIT} | ({"cursor": cursor} if cursor else {}))
                c = res.structured_content
                print(f"page {page_no}: items={len(a['items'])} total={a['total']}/{c['total']}/{b['total']} "
                      f"items_equal={a['items'] == c['items'] == b['items']} next_cursor_equal={a['next_cursor'] == c['next_cursor'] == b['next_cursor']} "
                      f"next_cursor={'null' if a['next_cursor'] is None else a['next_cursor'][:24] + '...'} isError={res.is_error}")
                for i in a["items"]:
                    print("    ", i["doc_id"][:12], i["chunk_count"], i["source_path"].rsplit("/", 1)[-1])
                cursor = a["next_cursor"]
                if cursor is None:
                    break
    print("server", info.server_info.name, info.server_info.version)

asyncio.run(main())
```

Observed (`Ingest complete for 't1docs'.`, real embedding model):

```text
page 1: items=3 total=8/8/8 items_equal=True next_cursor_equal=True next_cursor=d1.WyIvcHJpdmF0ZS90bXAvY... isError=False
     a6ff95a0a05f 30 100_jobs_and_async_operations.md
     d1df645953b1 21 10_installation.md
     86ff9ed8cac4 34 140_running_with_docker.md
page 2: items=3 total=8/8/8 items_equal=True next_cursor_equal=True next_cursor=d1.WyIvcHJpdmF0ZS90bXAvY... isError=False
     533ca87bd391 37 30_configuration.md
     d29120d0ab34 32 50_ingestion_and_collections.md
     56a9e33f3d20 19 90_export_import.md
page 3: items=2 total=8/8/8 items_equal=True next_cursor_equal=True next_cursor=null isError=False
     8847655f57cc 1 2026-12-30-reranker-latency-budget-and-rollout-plan-for-the-hybrid-search-service.md
     3f9eab57335c 1 follow up actions (index rebuild) – éáő.md
```

Items (all five fields), stored-path order, `next_cursor` and `total` were equal on all three on every page; the eight documents appeared once each.

## 2. Real agent over MCP (companion: `test_documents_walkIsCompleteAndEqual`): PASS

The agent (Claude Code under omp) mounted the server into its own tool interface and called the tool itself.

```bash
o2ctl mcp mount t1archon --url http://127.0.0.1:<port>/mcp/ --token <key>   # mounted t1archon (http, connected): 26 tools
mcp-t1archon list_documents -j '{"collection":"t1docs","limit":3}'
mcp-t1archon list_documents -j '{"collection":"t1docs","limit":3,"cursor":"<next_cursor of page 1>"}'
mcp-t1archon list_documents -j '{"collection":"t1docs","limit":3,"cursor":"<next_cursor of page 2>"}'
o2ctl mcp unmount t1archon                                                   # unmounted t1archon
```

Observed: each answer was one object with `items`, `next_cursor` and `total` (8 on every page). The advertised description names the five item fields, says how to page and says paths and scopes are data.

| Page | Documents | `next_cursor` |
| --- | --- | --- |
| 1 | `100_jobs_and_async_operations.md`, `10_installation.md`, `140_running_with_docker.md` | `d1.…` |
| 2 | `30_configuration.md`, `50_ingestion_and_collections.md`, `90_export_import.md` | `d1.…` |
| 3 | the two nested notes (1 chunk each) | `null` |

Following `next_cursor` to `null` gave all eight documents once, in path order.

## 3. Long paths on a real terminal at 120 columns (non-automatable: human judgement): PASS

```bash
tmux new-session -d -s t1 -x 120 -y 200 "env ARCHON_SEARCH_API_KEY=<key> $T/venv/bin/archon-search document list t1docs --api-url http://127.0.0.1:<port>; sleep 60"
tmux capture-pane -p -t t1        # the screen below (pane_width 120)
tmux capture-pane -p -J -t t1     # wrapped lines joined: every source_path of the REST body is present whole
```

```text
ID                                                                CHUNKS  INDEXED              PATH
---------------------------------------------------------------------------------------------------
a6ff95a0a05f7d6de347ebae93626fa03e5a60f0db800c5cb50cae5212702e4d  30      2026-12-30 21:13:37  /private/tmp/archon-t1.Nq
FyrL/corpus/100_jobs_and_async_operations.md
d1df645953b12f2fa5c1409fb319b3e091ce139a427963b36293b0ee03b99103  21      2026-12-30 21:13:57  /private/tmp/archon-t1.Nq
FyrL/corpus/10_installation.md
86ff9ed8cac430f97bedb38c9b4c59d746fce159067a13fb16f55defbe30cd3e  34      2026-12-30 21:13:57  /private/tmp/archon-t1.Nq
FyrL/corpus/140_running_with_docker.md
533ca87bd3917809cd7e268559d4af832be80be06b16a444c26be412c1417db0  37      2026-12-30 21:13:59  /private/tmp/archon-t1.Nq
FyrL/corpus/30_configuration.md
d29120d0ab345b05b59c87bef44d9ac3f8a6d2d08e3ef6316dc30e46b955478b  32      2026-12-30 21:14:00  /private/tmp/archon-t1.Nq
FyrL/corpus/50_ingestion_and_collections.md
56a9e33f3d20ebb51318853d476f8c9e168eb10826e409fa8cb8a53876f1f541  19      2026-12-30 21:14:01  /private/tmp/archon-t1.Nq
FyrL/corpus/90_export_import.md
8847655f57cc25ced83d8a88ad78d76c01357e0279a06cb14da4668b35a6c54c  1       2026-12-30 21:14:01  /private/tmp/archon-t1.Nq
FyrL/corpus/quarterly-engineering-reports-and-architecture-decision-records/platform-retrieval-infrastructure-working-gr
oup/meeting-notes-and-follow-up-actions/2026-12-30-reranker-latency-budget-and-rollout-plan-for-the-hybrid-search-servic
e.md
3f9eab57335c1c34eff8580c73a066e5e54f07dd59a5a24d28cccbd9a0fb9137  1       2026-12-30 21:14:01  /private/tmp/archon-t1.Nq
FyrL/corpus/quarterly-engineering-reports-and-architecture-decision-records/platform-retrieval-infrastructure-working-gr
oup/meeting-notes-and-follow-up-actions/follow up actions (index rebuild) – éáő.md
Showing 8 of 8 documents.
```

Judgement: long paths wrap at column 120 and continue on the next line with no character lost or cut (all eight paths were found whole in the joined capture). `ID`, `CHUNKS`, `INDEXED` and `PATH` start in the same column on every row, under their headings, including the rows after a wrapped one.

## Cleanup

The server was stopped, the MCP mount removed and `$T` moved to the trash.

The documentation sweep is not part of these checks; it is done under T-2.
