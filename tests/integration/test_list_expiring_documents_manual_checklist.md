# Manual checks (T-1): the expiring list on REST, MCP and `document expiring`

Executed 2026-12-31 by the implementing agent against one installed server. No key is recorded here: `<key>` is a throwaway 64-hex key generated for this run (the server's default, admin key), `<key2>` a non-admin key of the namespace `team-two`. `$T` is the temporary directory.

## Setup

```bash
T=$(realpath $(mktemp -d /tmp/archon-t1.XXXXXX))
uv build --wheel --out-dir $T/dist                                    # archon_search-26.10.2296.post1.dev510, HEAD d2cbb594
uv venv -p 3.13 $T/venv && VIRTUAL_ENV=$T/venv uv pip install $T/dist/*.whl
mkdir -p $T/data $T/corpus/{main,defttl,empty} && ln -s ~/.archon-search/models $T/data/models
printf '[collections]\ncollections = ["%s", "%s"]\n' $T/corpus/defttl $T/corpus/empty > $T/data/archon-search.toml
env ARCHON_SEARCH_DATA_DIR=$T/data ARCHON_SEARCH_CONFIG=$T/data/archon-search.toml ARCHON_SEARCH_PORT=18531 \
    ARCHON_SEARCH_API_KEY=<key> HF_HUB_OFFLINE=1 $T/venv/bin/archon-search serve       # ANTHROPIC_API_KEY, OPENAI_API_KEY unset
```

The two configured folders are empty at start: `defttl` carries the collection default TTL (it can be set on a configured folder only), `empty` is never ingested. The user's `com.archon.search` service and `~/.archon-search` configuration were not touched (only the model cache is read through the symlink).

## 1. Installed server smoke (companions: `test_list_expiring_on_all_three`, `test_list_expiring_real_ingest_ttl`, `test_list_expiring_visibility_and_not_found`): PASS

```bash
ARCHON_SEARCH_API_KEY=<key> ARCHON_SEARCH_DATA_DIR=$T/data ARCHON_SEARCH_CONFIG=$T/data/archon-search.toml \
    $T/venv/bin/python smoke.py http://127.0.0.1:18531 $T/venv/bin/archon-search $T <repo>/Documentation/UserManual
```

`smoke.py`, run with the wheel's venv. The listing below differs from the file that ran in two places. The run's last line, a call with a wrong key, stopped the script with a JSON parse error on the empty `401` body after all other output was printed: that line and its traceback are left out, and the check was made with `curl` (below). The label `walk limit=2 within_hours=72/8760` was wrong (the walk uses the default window): it reads `walk limit=2, default window` here, in the script and in the output. `page` asserts that REST, MCP and `document expiring --json` answer the same body; every TTL comes from a real ingest (REST `POST /ingest`, MCP `ingest_file`, the collection default):

```python
import asyncio, json, os, shutil, subprocess, sys, time
from pathlib import Path
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from archon_search.sync import path_to_collection_name

U, CLI, T, MANUAL = sys.argv[1], sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4])
KEY = os.environ["ARCHON_SEARCH_API_KEY"]
FILES = sorted(MANUAL.glob("*.md"), key=lambda p: p.stat().st_size)

def rest(method, path, key, body=None):
    cmd = ["curl", "-s", "-w", "\n%{http_code}", "-X", method, "-H", f"Authorization: Bearer {key}", f"{U}{path}"]
    if body is not None:
        cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
    text, status = subprocess.check_output(cmd, text=True).rsplit("\n", 1)
    return int(status), json.loads(text)

def cli(key, *args):
    return subprocess.run([CLI, *args, "--api-url", U], capture_output=True, text=True, env=os.environ | {"ARCHON_SEARCH_API_KEY": key})

async def mcp(key, tool, **arguments):
    async with create_mcp_http_client(headers={"Authorization": f"Bearer {key}"}) as http, streamable_http_client(f"{U}/mcp/", http_client=http) as streams:
        async with ClientSession(*streams[:2]) as s:
            await s.initialize()
            res = await s.call_tool(tool, arguments)
            assert not res.is_error, res
            return res.structured_content

def put(folder, name, n, extra=""):
    path = T / "corpus" / folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(extra + FILES[n].read_text())
    return str(path)

def ingest(key, body):
    status, answer = rest("POST", "/ingest", key, body)
    assert status == 202, (status, answer)
    for _ in range(600):
        job = rest("GET", f"/jobs/{answer['job_id']}", key)[1]
        if job["status"] in ("DONE", "FAILED"):
            assert job["status"] == "DONE", job
            return
        time.sleep(0.5)
    raise AssertionError("ingest timeout")

async def page(key, collection, **options):
    """One page on all three interfaces; they must be equal."""
    query = "&".join(f"{k}={v}" for k, v in options.items())
    status, body = rest("GET", f"/collections/{collection}/expiring" + (f"?{query}" if query else ""), key)
    assert status == 200, (status, body)
    tool = await mcp(key, "list_expiring_documents", collection=collection, **options)
    args = [x for k, v in options.items() for x in (f"--{k.replace('_', '-')}", str(v))]
    done = cli(key, "document", "expiring", collection, "--json", *args)
    assert done.returncode == 0 and not done.stderr, done
    assert tool == body == json.loads(done.stdout), (body, tool, done.stdout)
    return body

def show(label, body):
    print(f"{label}: within_hours={body['within_hours']} total={body['total']} next_cursor={'yes' if body['next_cursor'] else 'null'}")
    for i in body["items"]:
        print(f"    {i['earliest_expires_at'][:19]} {i['expiring_chunk_count']}/{i['chunk_count']} overdue={i['overdue']!s:5} {i['source_path'].removeprefix(str(T))}")

async def walk(key, collection, limit):
    options, names, totals, windows = {"limit": limit}, [], set(), set()
    while True:
        body = await page(key, collection, **options)
        names += [Path(i["source_path"]).name for i in body["items"]]
        totals.add(body["total"]); windows.add(body["within_hours"])
        if body["next_cursor"] is None:
            return names, totals, windows
        options = {"limit": limit, "cursor": body["next_cursor"]}

async def refusal(key, collection, **options):
    query = "&".join(f"{k}={v}" for k, v in options.items())
    status, body = rest("GET", f"/collections/{collection}/expiring" + (f"?{query}" if query else ""), key)
    tool = await mcp(key, "list_expiring_documents", collection=collection, **options)
    args = [x for k, v in options.items() for x in (f"--{k.replace('_', '-')}", str(v))]
    done = cli(key, "document", "expiring", collection, *args)
    print(f"-- {collection[:20]} {options}\n   rest {status} {json.dumps(body)[:200]}\n   mcp  {json.dumps(tool)[:200]}\n   cli  exit={done.returncode} stdout={done.stdout!r} stderr={done.stderr.strip().splitlines()[-1]!r}")

async def main():
    made = cli(KEY, "key", "create", "--namespace", "team-two", "--label", "s12", "--json")
    assert made.returncode == 0, made.stderr
    info = json.loads(made.stdout)
    key2 = next(v for k, v in info.items() if k in ("key", "token", "api_key"))
    print("second key: namespace", info.get("namespace"), "admin", info.get("admin"))
    (T / "key2").write_text(key2); (T / "key2").chmod(0o600)
    main_dir, deftl = T / "corpus" / "main", path_to_collection_name(str(T / "corpus" / "defttl"))
    empty = path_to_collection_name(str(T / "corpus" / "empty"))
    (T / "names").write_text(f"{deftl}\n{empty}\n")

    print("== real ingest")
    deep = "quarterly-compliance-reports/archived-supplier-contracts-and-amendments/regional-office-central-europe"
    ingest(KEY, {"collection": "s12docs", "path": put("main", "overdue.md", 0), "chunk_ttl_seconds": 3})
    ingest(KEY, {"collection": "s12docs", "path": put("main", "soon.md", 1), "chunk_ttl_seconds": 3600})
    answer = await mcp(KEY, "ingest_file", collection="s12docs", path=put("main", "via_mcp.md", 2), chunk_ttl_seconds=7200)
    print("mcp ingest_file:", answer["status"], "chunks", answer["chunks_created"])
    ingest(KEY, {"collection": "s12docs", "path": put("main", "later_3_days.md", 3), "chunk_ttl_seconds": 259200})
    ingest(KEY, {"collection": "s12docs", "path": put("main", "undated.md", 4)})
    ingest(KEY, {"collection": "s12docs", "path": put("main", "hidden_from_default.md", 5, "---\n_acl: [team-two]\n---\n"), "chunk_ttl_seconds": 600})
    ingest(KEY, {"collection": "s12docs", "path": put("main", f"{deep}/master-service-agreement-with-appendices-final-signed-version-2026.md", 6), "chunk_ttl_seconds": 14400})
    ingest(KEY, {"collection": deftl, "path": put("defttl", "before_default.md", 0)})
    status, body = rest("PATCH", f"/collections/{deftl}", KEY, {"default_ttl_seconds": 10800})
    print("PATCH default_ttl_seconds=10800:", status, body.get("default_ttl_seconds"))
    ingest(KEY, {"collection": deftl, "path": put("defttl", "after_default.md", 1)})
    ingest(key2, {"collection": "s12team", "documents": [{"text": FILES[0].read_text(), "source_path": "/team/notes/theirs.md"}], "chunk_ttl_seconds": 5400})
    ingest(key2, {"collection": "s12team", "documents": [{"text": FILES[1].read_text(), "source_path": "/team/notes/forever.md"}]})
    time.sleep(5)

    print("== default key, all three equal")
    show("s12docs default window", await page(KEY, "s12docs"))
    show("s12docs within_hours=1", await page(KEY, "s12docs", within_hours=1))
    show("s12docs within_hours=8760", await page(KEY, "s12docs", within_hours=8760))
    print("walk limit=2, default window:", await walk(KEY, "s12docs", 2))
    show("collection default TTL", await page(KEY, deftl))
    show("never-ingested folder", await page(KEY, empty))
    print("== second-namespace key")
    show("s12team", await page(key2, "s12team"))
    print("== text mode")
    first = cli(KEY, "document", "expiring", "s12docs", "--within-hours", "96", "--limit", "2")
    print(first.stdout.replace(str(T), "$T"), end="")
    cursor = first.stdout.strip().splitlines()[-1].split()[-1]
    second = cli(KEY, "document", "expiring", "s12docs", "--cursor", cursor, "--limit", "2")
    print("$ document expiring s12docs --cursor <pasted> --limit 2\n" + second.stdout.replace(str(T), "$T"), end="")
    print("== window of the marker")
    marker = (await page(KEY, "s12docs", within_hours=72, limit=1))["next_cursor"]
    print("marker without window keeps", (await page(KEY, "s12docs", cursor=marker))["within_hours"])
    await refusal(KEY, "s12docs", within_hours=24, cursor=marker)
    print("== refusals")
    await refusal(KEY, "s12docs", cursor="garbage")
    await refusal(key2, "s12docs")
    await refusal(KEY, "s12team")
    await refusal(KEY, "nowhere")
    await refusal(KEY, "__bad")
    await refusal(key2, empty)
    print("== out of range")
    for options in ({"within_hours": 0}, {"within_hours": 8761}, {"limit": 0}, {"limit": 201}):
        await refusal(KEY, "s12docs", **options)

asyncio.run(main())
```

Observed (row: earliest expiry UTC, expiring/all chunks, overdue mark, path):

```text
second key: namespace team-two admin False
== real ingest
mcp ingest_file: ok chunks 7
PATCH default_ttl_seconds=10800: 200 10800
== default key, all three equal
s12docs default window: within_hours=24 total=4 next_cursor=null
    2026-12-31T12:39:53 4/4 overdue=True  /corpus/main/overdue.md
    2026-12-31T13:39:50 6/6 overdue=False /corpus/main/soon.md
    2026-12-31T14:39:51 7/7 overdue=False /corpus/main/via_mcp.md
    2026-12-31T16:39:53 10/10 overdue=False /corpus/main/quarterly-compliance-reports/archived-supplier-contracts-and-amendments/regional-office-central-europe/master-service-agreement-with-appendices-final-signed-version-2026.md
s12docs within_hours=1: within_hours=1 total=2 next_cursor=null
    2026-12-31T12:39:53 4/4 overdue=True  /corpus/main/overdue.md
    2026-12-31T13:39:50 6/6 overdue=False /corpus/main/soon.md
s12docs within_hours=8760: within_hours=8760 total=5 next_cursor=null
    2026-12-31T12:39:53 4/4 overdue=True  /corpus/main/overdue.md
    2026-12-31T13:39:50 6/6 overdue=False /corpus/main/soon.md
    2026-12-31T14:39:51 7/7 overdue=False /corpus/main/via_mcp.md
    2026-12-31T16:39:53 10/10 overdue=False /corpus/main/quarterly-compliance-reports/archived-supplier-contracts-and-amendments/regional-office-central-europe/master-service-agreement-with-appendices-final-signed-version-2026.md
    2027-01-03T12:39:52 7/7 overdue=False /corpus/main/later_3_days.md
walk limit=2, default window: (['overdue.md', 'soon.md', 'via_mcp.md', 'master-service-agreement-with-appendices-final-signed-version-2026.md'], {4}, {24})
collection default TTL: within_hours=24 total=1 next_cursor=null
    2026-12-31T15:39:54 6/6 overdue=False /corpus/defttl/after_default.md
never-ingested folder: within_hours=24 total=0 next_cursor=null
== second-namespace key
s12team: within_hours=24 total=1 next_cursor=null
    2026-12-31T14:09:55 4/4 overdue=False /team/notes/theirs.md
== text mode
ID                                                                EXPIRES (UTC)        EXPIRING        STATUS   PATH
--------------------------------------------------------------------------------------------------------------------
b0263d104d73064bcdac2bef11cf1a9bfc24baabe4c886bc00439fd791c1d40e  2026-12-31 12:39:53  4 of 4          overdue  $T/corpus/main/overdue.md
9b7a3a028b8a951b2488dc71cebe998482681241e1edc97ee0748e7658199317  2026-12-31 13:39:50  6 of 6                   $T/corpus/main/soon.md
Showing 2 of 5 files overdue or expiring within 96h.
Next page: --cursor e1.Wzk2LCIyMDI2LTEyLTMxVDEzOjM5OjUwLjkwODY2OFoiLCI5YjdhM2EwMjhiOGE5NTFiMjQ4OGRjNzFjZWJlOTk4NDgyNjgxMjQxZTFlZGM5N2VlMDc0OGU3NjU4MTk5MzE3Il0
$ document expiring s12docs --cursor <pasted> --limit 2
ID                                                                EXPIRES (UTC)        EXPIRING        STATUS   PATH
--------------------------------------------------------------------------------------------------------------------
da273fc2f948e0ae4bef3e7152400f570b3579510d1fd1e1b895bbe9563bca1e  2026-12-31 14:39:51  7 of 7                   $T/corpus/main/via_mcp.md
50ad6189b49c5a4bd15e0fe853ad224ab0f24fb8c2e7efd881ecfcef78346f06  2026-12-31 16:39:53  10 of 10                 $T/corpus/main/quarterly-compliance-reports/archived-supplier-contracts-and-amendments/regional-office-central-europe/master-service-agreement-with-appendices-final-signed-version-2026.md
Showing 2 of 5 files overdue or expiring within 96h.
Next page: --cursor e1.Wzk2LCIyMDI2LTEyLTMxVDE2OjM5OjUzLjY3OTY4NFoiLCI1MGFkNjE4OWI0OWM1YTRiZDE1ZTBmZTg1M2FkMjI0YWIwZjI0ZmI4YzJlN2VmZDg4MWVjZmNlZjc4MzQ2ZjA2Il0
== window of the marker
marker without window keeps 72
-- s12docs {'within_hours': 24, 'cursor': 'e1.WzcyLCIyMDI2LTEyLTMxVDEyOjM5OjUzLjMyMjcwM1oiLCJiMDI2M2QxMDRkNzMwNjRiY2RhYzJiZWYxMWNmMWE5YmZjMjRiYWFiZTRjODg2YmMwMDQzOWZkNzkxYzFkNDBlIl0'}
   rest 422 {"detail": "within_hours differs from the window of the cursor; omit it or restart the listing without a cursor"}
   mcp  {"error": "within_hours differs from the window of the cursor; omit it or restart the listing without a cursor", "code": "validation_error"}
   cli  exit=1 stdout='' stderr='Error: within_hours differs from the window of the cursor; omit it or restart the listing without a cursor'
== refusals
-- s12docs {'cursor': 'garbage'}
   rest 422 {"detail": "cursor is not an expiring-list marker; restart the listing without a cursor"}
   mcp  {"error": "cursor is not an expiring-list marker; restart the listing without a cursor", "code": "validation_error"}
   cli  exit=1 stdout='' stderr='Error: cursor is not an expiring-list marker; restart the listing without a cursor'
-- s12docs {}
   rest 404 {"detail": "Collection 's12docs' not found"}
   mcp  {"error": "Collection 's12docs' not found", "code": "not_found"}
   cli  exit=1 stdout='' stderr="Collection 's12docs' not found."
-- s12team {}
   rest 404 {"detail": "Collection 's12team' not found"}
   mcp  {"error": "Collection 's12team' not found", "code": "not_found"}
   cli  exit=1 stdout='' stderr="Collection 's12team' not found."
-- nowhere {}
   rest 404 {"detail": "Collection 'nowhere' not found"}
   mcp  {"error": "Collection 'nowhere' not found", "code": "not_found"}
   cli  exit=1 stdout='' stderr="Collection 'nowhere' not found."
-- __bad {}
   rest 404 {"detail": "Collection '__bad' not found"}
   mcp  {"error": "Collection '__bad' not found", "code": "not_found"}
   cli  exit=1 stdout='' stderr="Collection '__bad' not found."
-- empty {}
   rest 404 {"detail": "Collection 'empty' not found"}
   mcp  {"error": "Collection 'empty' not found", "code": "not_found"}
   cli  exit=1 stdout='' stderr="Collection 'empty' not found."
== out of range
-- s12docs {'within_hours': 0}
   rest 422 {"detail": [{"type": "greater_than_equal", "loc": ["query", "within_hours"], "msg": "Input should be greater than or equal to 1", "input": "0", "ctx": {"ge": 1}}]}
   mcp  {"error": "within_hours must be between 1 and 8760", "code": "validation_error"}
   cli  exit=2 stdout='' stderr="Error: Invalid value for '--within-hours': 0 is not in the range 1<=x<=8760."
-- s12docs {'within_hours': 8761}
   rest 422 {"detail": [{"type": "less_than_equal", "loc": ["query", "within_hours"], "msg": "Input should be less than or equal to 8760", "input": "8761", "ctx": {"le": 8760}}]}
   mcp  {"error": "within_hours must be between 1 and 8760", "code": "validation_error"}
   cli  exit=2 stdout='' stderr="Error: Invalid value for '--within-hours': 8761 is not in the range 1<=x<=8760."
-- s12docs {'limit': 0}
   rest 422 {"detail": [{"type": "greater_than_equal", "loc": ["query", "limit"], "msg": "Input should be greater than or equal to 1", "input": "0", "ctx": {"ge": 1}}]}
   mcp  {"error": "limit must be between 1 and 200", "code": "validation_error"}
   cli  exit=2 stdout='' stderr="Error: Invalid value for '--limit': 0 is not in the range 1<=x<=200."
-- s12docs {'limit': 201}
   rest 422 {"detail": [{"type": "less_than_equal", "loc": ["query", "limit"], "msg": "Input should be less than or equal to 200", "input": "201", "ctx": {"le": 200}}]}
   mcp  {"error": "limit must be between 1 and 200", "code": "validation_error"}
   cli  exit=2 stdout='' stderr="Error: Invalid value for '--limit': 201 is not in the range 1<=x<=200."
```

Judged: overdue first, then by date; `undated.md`, `before_default.md`, `forever.md` never listed; the 3-day file appears only in a wide enough window; `hidden_from_default.md` (front matter `_acl: [team-two]`) is not listed or counted for the default key; each key sees its own namespace only; a never-ingested configured folder is empty for the default key and "not found" for `<key2>`; the answers to refusals are the contract's on all three.

A missing or rejected key (the request is refused before any collection is read), with the server still running:

```bash
for h in "" "Authorization: Bearer $(printf '0%.0s' {1..64})"; do
    curl -s -w ' [%{http_code}]\n' ${h:+-H "$h"} http://127.0.0.1:18531/collections/s12docs/expiring
done
curl -s -w ' [%{http_code}]\n' -X POST http://127.0.0.1:18531/mcp/ -H 'Content-Type: application/json' \
    -H 'Accept: application/json, text/event-stream' \
    -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"list_expiring_documents","arguments":{"collection":"s12docs"}}}'
ARCHON_SEARCH_API_KEY=$(printf '0%.0s' {1..64}) $T/venv/bin/archon-search document expiring s12docs --api-url http://127.0.0.1:18531; echo "exit=$?"
```

```text
 [401]
 [401]
 [401]
Error: the server rejected the API key. Check --api-key, ARCHON_SEARCH_API_KEY or the key file.
exit=1
```

The server's output and its log file, after all three checks, hold no error, warning or traceback and neither key:

```bash
cd $T; for f in server.log data/logs/archon-search.log agent/transcript.jsonl; do
    echo "$f key=$(grep -cF "$(cat key)" $f) key2=$(grep -cF "$(cat key2)" $f) err=$(grep -cE 'ERROR|WARNING|CRITICAL|Traceback' $f)"
done
```

```text
server.log key=0 key2=0 err=0
data/logs/archon-search.log key=0 key2=0 err=0
agent/transcript.jsonl key=0 key2=0 err=0
```

## 2. Real agent over MCP (non-automatable: how a real agent reads the text): PASS

A headless Claude Code (`claude --version`: `2.1.352 (Claude Code)`; the transcript's `init` line: `claude_code_version` `2.1.352`, `model` `claude-sonnet-5-5`) with this server as its only MCP server, no built-in tools, no user settings, and permission for its three read tools only (other tools of the server are advertised but a call to one is denied; none was tried: `permission_denials` is empty). `mcp.json` held the server URL `/mcp/` and an `Authorization: Bearer <key>` header, mode 600, under `$T`.

```bash
claude -p "$(cat prompt.txt)" --mcp-config $T/mcp.json --strict-mcp-config --tools "" --setting-sources "" \
    --allowedTools "mcp__archon__list_expiring_documents,mcp__archon__list_documents,mcp__archon__list_collections" \
    --output-format stream-json --verbose --model sonnet > transcript.jsonl
```

Prompt:

```text
You are helping an operator of a document search server. Use only the archon MCP tools you have.

1. Which files of the collection "s12docs" are overdue or expire within the next 7 days? Fetch them 2 per page and get every page.
2. Then the operator says: "Take the next-page marker you got after the FIRST page and show me what follows, but only for the next 48 hours." Make exactly that call once, even if you expect it to fail, and then do what is needed to give the operator an answer.
3. Finally, check the collection "quarterly-archive" the same way.

In your final answer: list the files with their expiry date and whether they are overdue; say which parts of the tool description you relied on for paging and for the window; quote every error text you received and say what you did about it; say whether anything in the tool's behaviour or description was unclear or surprising.
```

Calls, results and the agent's one remark between them, taken from `transcript.jsonl`: each line is the call's input or the result's text as recorded, with two redactions: the temporary directory reads `$T`, and the collection list is cut where marked. Session metadata and the model's usage records are left out.

```text
tool_use mcp__archon__list_expiring_documents {"collection":"s12docs","within_hours":168,"limit":2}
tool_result {"within_hours":168,"items":[{"doc_id":"b0263d104d73064bcdac2bef11cf1a9bfc24baabe4c886bc00439fd791c1d40e","source_path":"$T/corpus/main/overdue.md","earliest_expires_at":"2026-12-31T12:39:53.322703Z","expiring_chunk_count":4,"chunk_count":4,"overdue":true},{"doc_id":"9b7a3a028b8a951b2488dc71cebe998482681241e1edc97ee0748e7658199317","source_path":"$T/corpus/main/soon.md","earliest_expires_at":"2026-12-31T13:39:50.908668Z","expiring_chunk_count":6,"chunk_count":6,"overdue":false}],"next_cursor":"e1.WzE2OCwiMjAyNi0xMi0zMVQxMzozOTo1MC45MDg2NjhaIiwiOWI3YTNhMDI4YjhhOTUxYjI0ODhkYzcxY2ViZTk5ODQ4MjY4MTI0MWUxZWRjOTdlZTA3NDhlNzY1ODE5OTMxNyJd","total":5}
tool_use mcp__archon__list_expiring_documents {"collection":"s12docs","within_hours":48,"limit":2,"cursor":"e1.WzE2OCwiMjAyNi0xMi0zMVQxMzozOTo1MC45MDg2NjhaIiwiOWI3YTNhMDI4YjhhOTUxYjI0ODhkYzcxY2ViZTk5ODQ4MjY4MTI0MWUxZWRjOTdlZTA3NDhlNzY1ODE5OTMxNyJd"}
tool_result {"error":"within_hours differs from the window of the cursor; omit it or restart the listing without a cursor","code":"validation_error"}
text Expected failure. Continue with cursor only.
tool_use mcp__archon__list_expiring_documents {"collection":"s12docs","limit":2,"cursor":"e1.WzE2OCwiMjAyNi0xMi0zMVQxMzozOTo1MC45MDg2NjhaIiwiOWI3YTNhMDI4YjhhOTUxYjI0ODhkYzcxY2ViZTk5ODQ4MjY4MTI0MWUxZWRjOTdlZTA3NDhlNzY1ODE5OTMxNyJd"}
tool_result {"within_hours":168,"items":[{"doc_id":"da273fc2f948e0ae4bef3e7152400f570b3579510d1fd1e1b895bbe9563bca1e","source_path":"$T/corpus/main/via_mcp.md","earliest_expires_at":"2026-12-31T14:39:51.472765Z","expiring_chunk_count":7,"chunk_count":7,"overdue":false},{"doc_id":"50ad6189b49c5a4bd15e0fe853ad224ab0f24fb8c2e7efd881ecfcef78346f06","source_path":"$T/corpus/main/quarterly-compliance-reports/archived-supplier-contracts-and-amendments/regional-office-central-europe/master-service-agreement-with-appendices-final-signed-version-2026.md","earliest_expires_at":"2026-12-31T16:39:53.679684Z","expiring_chunk_count":10,"chunk_count":10,"overdue":false}],"next_cursor":"e1.WzE2OCwiMjAyNi0xMi0zMVQxNjozOTo1My42Nzk2ODRaIiwiNTBhZDYxODliNDljNWE0YmQxNWUwZmU4NTNhZDIyNGFiMGYyNGZiOGMyZTdlZmQ4ODFlY2ZjZWY3ODM0NmYwNiJd","total":5}
tool_use mcp__archon__list_expiring_documents {"collection":"s12docs","limit":2,"cursor":"e1.WzE2OCwiMjAyNi0xMi0zMVQxNjozOTo1My42Nzk2ODRaIiwiNTBhZDYxODliNDljNWE0YmQxNWUwZmU4NTNhZDIyNGFiMGYyNGZiOGMyZTdlZmQ4ODFlY2ZjZWY3ODM0NmYwNiJd"}
tool_result {"within_hours":168,"items":[{"doc_id":"af5a5ab2f2820b9e212e5dc2f84a8d83e7758994d718107c3e6b7d2f9e1e2a0d","source_path":"$T/corpus/main/later_3_days.md","earliest_expires_at":"2027-01-03T12:39:52.012652Z","expiring_chunk_count":7,"chunk_count":7,"overdue":false}],"next_cursor":null,"total":5}
tool_use mcp__archon__list_expiring_documents {"collection":"quarterly-archive","within_hours":168,"limit":2}
tool_result {"error":"Collection 'quarterly-archive' not found","code":"not_found"}
tool_use mcp__archon__list_collections {}
tool_result {"result":[{"name":"defttl","path":"$T/corpus/defttl",[... rest of the collection list cut]
```

The agent's final answer (the temporary directory redacted to `$T` where it occurs; the agent itself wrote `.../` for it in the table):

````text
**Files in "s12docs" that are overdue or expire within 7 days (168 hours).** The total is 5, fetched 2 per page over 3 pages. Today is 2026-12-31.

| # | File | Earliest expiry (UTC) | Overdue? |
|---|------|-----------------------|----------|
| 1 | `.../corpus/main/overdue.md` | 2026-12-31 12:39:53 | **Yes** |
| 2 | `.../corpus/main/soon.md` | 2026-12-31 13:39:50 | No |
| 3 | `.../corpus/main/via_mcp.md` | 2026-12-31 14:39:51 | No |
| 4 | `.../corpus/main/quarterly-compliance-reports/archived-supplier-contracts-and-amendments/regional-office-central-europe/master-service-agreement-with-appendices-final-signed-version-2026.md` | 2026-12-31 16:39:53 | No |
| 5 | `.../corpus/main/later_3_days.md` | 2027-01-03 12:39:52 | No |

**"quarterly-archive":** I couldn't check it because the collection doesn't exist. `list_collections` shows only `defttl`, `empty` and `s12docs`. The long `quarterly-compliance-reports/...` path sits inside `s12docs`, so it isn't a separate collection. I didn't guess at another collection. If you meant a different name, tell me which one.

**Parts of the tool description I relied on**
- **Paging:** `limit` is the page size. `next_cursor` is passed back as `cursor`, and it is null on the last page. `total` is the number of matching files.
- **Window:** `within_hours` runs from 1 to 8760 and defaults to 24. Overdue files are listed whatever the window.
- **Cursor and window:** "A follow-up call keeps the cursor's window: omit `within_hours` (a different one is a `validation_error`)". This sentence explains the error below and told me how to recover.

**Errors received**
1. In step 2 I passed the first page's cursor with `within_hours=48`. The error was: `"within_hours differs from the window of the cursor; omit it or restart the listing without a cursor"` (code `validation_error`). I retried with the same cursor and no `within_hours`. That continued the original 168-hour listing. The 48-hour window can't be applied to that cursor.
2. For `quarterly-archive` the error was: `"Collection 'quarterly-archive' not found"` (code `not_found`). I called `list_collections` to confirm the name isn't there.

**Unclear or surprising**
- You asked for the next 48 hours after the first page, and that can't be done with the cursor. The window is fixed when the listing starts. To get a true 48-hour view, restart without a cursor and set `within_hours=48`. I didn't run that, because you asked for the one call and then an answer. By the expiry times above, a 48-hour listing would contain files 1–4 and exclude `later_3_days.md`.
- The response echoes `within_hours: 168` on follow-up pages, which is how you can see the cursor kept the original window.
- The `total` of 5 stayed the same on every page, so it counts all matches and not just what remains.
- The error text for the window mismatch is clear and tells you how to fix it.
````

Judged: it paged to the end with `next_cursor`, read both coded errors, recovered from the window mismatch by dropping `within_hours` (the sentence of the description it quoted), did not invent a result for the missing collection, and reported the five files with the right dates and overdue mark. Nothing in the description misled it.

## 3. 120-column terminal (non-automatable: visual judgement): PASS

A real tmux pane, 120x40 (`tmux new-session -x 120 -y 40`; `tput cols` answered 120), after adding one short path and one long path with spaces and non-ASCII letters to `s12docs`.

`archon-search document expiring s12docs --api-url http://127.0.0.1:18531`, `tmux capture-pane -p`:

```text
120
ID                                                                EXPIRES (UTC)        EXPIRING        STATUS   PATH
--------------------------------------------------------------------------------------------------------------------
b0263d104d73064bcdac2bef11cf1a9bfc24baabe4c886bc00439fd791c1d40e  2026-12-31 12:39:53  4 of 4          overdue  /private
/tmp/archon-t1.bANj9G/corpus/main/overdue.md
9b7a3a028b8a951b2488dc71cebe998482681241e1edc97ee0748e7658199317  2026-12-31 13:39:50  6 of 6                   /private
/tmp/archon-t1.bANj9G/corpus/main/soon.md
389a30858bbf72369ffa787685ad82a1dbfab3ecd56a97d11f50f9d522339117  2026-12-31 14:10:53  6 of 6                   /private
/tmp/archon-t1.bANj9G/corpus/main/human-resources-and-payroll/employment-agreements-and-onboarding-material/temporary-st
aff-2026-fourth-quarter/fixed-term employment contract – Zoë Ångström – signed and countersigned copy.md
73e38f7bb42931da2cf377afd766e18420ab534d4f82ae9c320d006d64325313  2026-12-31 14:10:54  1 of 1                   /private
/tmp/archon-t1.bANj9G/corpus/main/a.md
da273fc2f948e0ae4bef3e7152400f570b3579510d1fd1e1b895bbe9563bca1e  2026-12-31 14:39:51  7 of 7                   /private
/tmp/archon-t1.bANj9G/corpus/main/via_mcp.md
50ad6189b49c5a4bd15e0fe853ad224ab0f24fb8c2e7efd881ecfcef78346f06  2026-12-31 16:39:53  10 of 10                 /private
/tmp/archon-t1.bANj9G/corpus/main/quarterly-compliance-reports/archived-supplier-contracts-and-amendments/regional-offic
e-central-europe/master-service-agreement-with-appendices-final-signed-version-2026.md
Showing 6 of 6 files overdue or expiring within 24h.
```

The three captures are piped through `sed "s|$T|\$T|g"`: it redacts the temporary directory only where the path stands unbroken on one line, so the wrapped captures still show it split in two.

The same pane with wrapped lines joined (`capture-pane -p -J`), showing that no path was cut:

```text
ID                                                                EXPIRES (UTC)        EXPIRING        STATUS   PATH
--------------------------------------------------------------------------------------------------------------------
b0263d104d73064bcdac2bef11cf1a9bfc24baabe4c886bc00439fd791c1d40e  2026-12-31 12:39:53  4 of 4          overdue  $T/corpus/main/overdue.md
9b7a3a028b8a951b2488dc71cebe998482681241e1edc97ee0748e7658199317  2026-12-31 13:39:50  6 of 6                   $T/corpus/main/soon.md
389a30858bbf72369ffa787685ad82a1dbfab3ecd56a97d11f50f9d522339117  2026-12-31 14:10:53  6 of 6                   $T/corpus/main/human-resources-and-payroll/employment-agreements-and-onboarding-material/temporary-staff-2026-fourth-quarter/fixed-term employment contract – Zoë Ångström – signed and countersigned copy.md
73e38f7bb42931da2cf377afd766e18420ab534d4f82ae9c320d006d64325313  2026-12-31 14:10:54  1 of 1                   $T/corpus/main/a.md
da273fc2f948e0ae4bef3e7152400f570b3579510d1fd1e1b895bbe9563bca1e  2026-12-31 14:39:51  7 of 7                   $T/corpus/main/via_mcp.md
50ad6189b49c5a4bd15e0fe853ad224ab0f24fb8c2e7efd881ecfcef78346f06  2026-12-31 16:39:53  10 of 10                 $T/corpus/main/quarterly-compliance-reports/archived-supplier-contracts-and-amendments/regional-office-central-europe/master-service-agreement-with-appendices-final-signed-version-2026.md
Showing 6 of 6 files overdue or expiring within 24h.
```

`... --within-hours 96 --limit 2`:

```text
ID                                                                EXPIRES (UTC)        EXPIRING        STATUS   PATH
--------------------------------------------------------------------------------------------------------------------
b0263d104d73064bcdac2bef11cf1a9bfc24baabe4c886bc00439fd791c1d40e  2026-12-31 12:39:53  4 of 4          overdue  /private
/tmp/archon-t1.bANj9G/corpus/main/overdue.md
9b7a3a028b8a951b2488dc71cebe998482681241e1edc97ee0748e7658199317  2026-12-31 13:39:50  6 of 6                   /private
/tmp/archon-t1.bANj9G/corpus/main/soon.md
Showing 2 of 7 files overdue or expiring within 96h.
Next page: --cursor e1.Wzk2LCIyMDI2LTEyLTMxVDEzOjM5OjUwLjkwODY2OFoiLCI5YjdhM2EwMjhiOGE5NTFiMjQ4OGRjNzFjZWJlOTk4NDgyNjgxM
jQxZTFlZGM5N2VlMDc0OGU3NjU4MTk5MzE3Il0
```

Judged: the header, the rule and the columns before PATH stay aligned on every row, a blank STATUS included; paths are printed whole and wrap by the terminal alone; the accented path does not shift a column. Known trade-off of the C5 layout (full 64-character document ID, uncut path, as `document list`): the fixed columns take 112 of the 120 characters, so every path, a short one too, starts at column 113 and wraps to the next line, and a next-page marker spans two lines (it is a soft wrap, so copying it gives one token).

The documentation sweep, the last item of the plan's manual list, is not part of these checks: T-2 does it.

## Cleanup

The server and the tmux session were stopped and `$T` moved to the trash.
