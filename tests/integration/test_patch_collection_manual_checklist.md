# Manual checks (S13, T-2): change a collection's settings on REST, MCP and `collection update`

Executed 2026-12-31 by the implementing agent on one installed server, all four checks. No key is recorded here: `<key>` is a throwaway 64-hex key generated for this run (the server's default, admin key), `<key2>` a non-admin key of the namespace `team-two`.

## Setup

```bash
T=$(mktemp -d /tmp/archon-s13t2.XXXXXX)                               # ArD6wf in this run
uv build --wheel --out-dir $T/dist                                    # archon_search-26.10.2296.post1.dev524, HEAD ca45c43a
uv venv -p 3.13 $T/venv && VIRTUAL_ENV=$T/venv uv pip install $T/dist/*.whl
mkdir -p $T/data/models
for e in ~/.archon-search/models/*; do ln -s "$e" $T/data/models/; done
# The second same-size model, at its pinned revision, downloaded into $T only:
$T/venv/bin/python -c "from huggingface_hub import snapshot_download; snapshot_download('sentence-transformers/all-MiniLM-L6-v2', revision='1110a243fdf4706b3f48f1d95db1a4f5529b4d41', cache_dir='$T/data/models', allow_patterns=['*.json','*.txt','model.safetensors'])"
env -u ARCHON_SEARCH_CONFIG ARCHON_SEARCH_DATA_DIR=$T/data ARCHON_SEARCH_PORT=60717 \
    ARCHON_SEARCH_API_KEY=<key> HF_HUB_OFFLINE=1 $T/venv/bin/archon-search serve
```

`BAAI/bge-base-en-v1.5` (768) is not fetched: the other-size refusal compares dimensions and loads no weights.

The user's `com.archon.search` service and `~/.archon-search` configuration were not touched (only the model cache is read through the symlinks). `$T/corpus/manual` holds five files of `Documentation/UserManual/`, `$T/corpus/agentdocs` two others.

```bash
# with ARCHON_SEARCH_API_KEY=<key> and ARCHON_SEARCH_DATA_DIR=$T/data exported; U=http://127.0.0.1:60717
$T/venv/bin/archon-search collection add $T/corpus/manual --api-url $U --wait
$T/venv/bin/archon-search collection add $T/corpus/agentdocs --api-url $U --wait
$T/venv/bin/archon-search key create --namespace team-two --label t2 --api-url $U          # <key2>, admin: false
$T/venv/bin/archon-search ingest --path $T/corpus/manual/00_index.md --collection loose --api-url $U --wait
```

`loose` has no source folder (single-file ingest).

## 1. Installed server smoke (companions: `test_update_sameOutcomeOnAllThree`, `test_update_otherNamespaceKey_notFoundOnAllThree`): PASS

```bash
ARCHON_SEARCH_API_KEY=<key> KEY2=<key2> $T/venv/bin/python smoke.py $U $T/venv/bin/archon-search
```

`smoke.py`, run with the wheel's venv:

```python
import asyncio, json, os, subprocess, sys
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

U, CLI = sys.argv[1], sys.argv[2]
KEY, KEY2 = os.environ["ARCHON_SEARCH_API_KEY"], os.environ["KEY2"]
MINI, BASE = "sentence-transformers/all-MiniLM-L6-v2", "BAAI/bge-base-en-v1.5"
SMALL = "BAAI/bge-small-en-v1.5"

def rest(method, path, key, body=None):
    cmd = ["curl", "-s", "-w", "\n%{http_code}", "-X", method, "-H", f"Authorization: Bearer {key}", f"{U}{path}"]
    if body is not None:
        cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
    text, status = subprocess.check_output(cmd, text=True).rsplit("\n", 1)
    return int(status), json.loads(text)

def cli(key, *args):
    return subprocess.run([CLI, "collection", *args, "--api-url", U], capture_output=True, text=True,
                          env=os.environ | {"ARCHON_SEARCH_API_KEY": key})

async def mcp(key, tool, args):
    async with create_mcp_http_client(headers={"Authorization": f"Bearer {key}"}) as http, streamable_http_client(f"{U}/mcp/", http_client=http) as streams:
        async with ClientSession(*streams[:2]) as s:
            await s.initialize()
            res = await s.call_tool(tool, args)
            assert not res.is_error, res
            return res.structured_content

async def update(via, key, name, **settings):
    """(detail, refusal text)"""
    if via == "rest":
        status, body = rest("PATCH", f"/collections/{name}", key, settings)
        return (body, None) if status == 200 else (None, f"{status} {body['detail']}")
    if via == "mcp":
        body = await mcp(key, "update_collection", {"collection_name": name, **settings})
        return (None, f"{body['code']} {body['error']}") if "error" in body else (body, None)
    args = ["update", name, "--json"]
    if "embedding_model" in settings:
        args += ["--model", settings["embedding_model"]]
    if "default_ttl_seconds" in settings:
        ttl = settings["default_ttl_seconds"]
        args += ["--no-default-ttl"] if ttl is None else ["--default-ttl", str(ttl)]
    done = cli(key, *args)
    if done.returncode:
        assert not done.stdout, done
        return None, f"exit={done.returncode} {done.stderr!r}"
    return json.loads(done.stdout), None

async def everywhere(name):
    detail = rest("GET", f"/collections/{name}", KEY)[1]
    assert await mcp(KEY, "get_collection_meta", {"name": name}) == detail
    assert json.loads(cli(KEY, "info", name, "--json").stdout) == detail
    return detail

def state(d):
    return f"active={d['active_embedding_model']} pending={d['pending_embedding_model']} needs_reindex={d['needs_reindex']} ttl={d['default_ttl_seconds']}"

async def main():
    original = await everywhere("manual")
    print("before ", state(original))
    steps = [("model+ttl", {"embedding_model": MINI, "default_ttl_seconds": 3600}), ("model only (ttl omitted)", {"embedding_model": MINI}),
             ("ttl only (model omitted)", {"default_ttl_seconds": 7200}), ("remove ttl", {"default_ttl_seconds": None}),
             ("current model", {"embedding_model": SMALL})]
    for via in ("rest", "mcp", "cli"):
        print(f"== {via}, default key")
        for label, settings in steps:
            detail, refusal = await update(via, KEY, "manual", **settings)
            assert refusal is None, refusal
            assert detail == await everywhere("manual")
            print(f"  {label:26} {state(detail)}")
        assert detail == original
    print("== refusals, default key (each with default_ttl_seconds=3600)")
    loose = await everywhere("loose")
    for name, model in (("manual", BASE), ("manual", "no-such-model"), ("loose", MINI)):
        for via in ("rest", "mcp", "cli"):
            print(f"  {name} {model} {via}: {(await update(via, KEY, name, embedding_model=model, default_ttl_seconds=3600))[1]}")
    assert await everywhere("manual") == original and await everywhere("loose") == loose
    print("manual and loose unchanged")
    for name in ("loose",):
        for via in ("rest", "mcp", "cli"):
            for ttl in (3600, None):
                detail, refusal = await update(via, KEY, name, default_ttl_seconds=ttl)
                assert refusal is None and detail["default_ttl_seconds"] == ttl, refusal
            print(f"  {name} {via}: expiry alone set and removed")
    print("== second-namespace key (team-two)")
    for name in ("manual", "nowhere"):
        for via in ("rest", "mcp", "cli"):
            print(f"  {name} {via}: {(await update(via, KEY2, name, embedding_model=MINI, default_ttl_seconds=3600))[1]}")
    assert await everywhere("manual") == original
    print("manual unchanged")

asyncio.run(main())
```

Observed (the list of supported models is shortened here to `BAAI/bge-base-en, BAAI/bge-base-en-v1.5, …, thenlper/gte-large`; it was identical on the three interfaces). After every accepted change the script compares the answer with `GET`, `get_collection_meta` and `collection info --json`:

```text
before  active=BAAI/bge-small-en-v1.5 pending=None needs_reindex=False ttl=None
== rest, default key                (the mcp and cli blocks printed the same five lines)
  model+ttl                  active=BAAI/bge-small-en-v1.5 pending=sentence-transformers/all-MiniLM-L6-v2 needs_reindex=True ttl=3600
  model only (ttl omitted)   active=BAAI/bge-small-en-v1.5 pending=sentence-transformers/all-MiniLM-L6-v2 needs_reindex=True ttl=3600
  ttl only (model omitted)   active=BAAI/bge-small-en-v1.5 pending=sentence-transformers/all-MiniLM-L6-v2 needs_reindex=True ttl=7200
  remove ttl                 active=BAAI/bge-small-en-v1.5 pending=sentence-transformers/all-MiniLM-L6-v2 needs_reindex=True ttl=None
  current model              active=BAAI/bge-small-en-v1.5 pending=None needs_reindex=False ttl=None
== refusals, default key (each with default_ttl_seconds=3600)
  manual BAAI/bge-base-en-v1.5 rest: 422 dimension mismatch: stored vectors have dimension 384, but model 'BAAI/bge-base-en-v1.5' produces dimension 768
  manual BAAI/bge-base-en-v1.5 mcp: validation_error dimension mismatch: stored vectors have dimension 384, but model 'BAAI/bge-base-en-v1.5' produces dimension 768
  manual BAAI/bge-base-en-v1.5 cli: exit=1 "Error: dimension mismatch: stored vectors have dimension 384, but model 'BAAI/bge-base-en-v1.5' produces dimension 768\n"
  manual no-such-model rest: 422 unsupported model 'no-such-model'; supported: BAAI/bge-base-en, BAAI/bge-base-en-v1.5, …, thenlper/gte-large
  manual no-such-model mcp: validation_error unsupported model 'no-such-model'; supported: BAAI/bge-base-en, BAAI/bge-base-en-v1.5, …, thenlper/gte-large
  manual no-such-model cli: exit=1 "Error: unsupported model 'no-such-model'; supported: BAAI/bge-base-en, BAAI/bge-base-en-v1.5, …, thenlper/gte-large\n"
  loose sentence-transformers/all-MiniLM-L6-v2 rest: 422 collection has no source folder, so a reindex has nothing to read; the embedding model cannot be changed
  loose sentence-transformers/all-MiniLM-L6-v2 mcp: validation_error collection has no source folder, so a reindex has nothing to read; the embedding model cannot be changed
  loose sentence-transformers/all-MiniLM-L6-v2 cli: exit=1 'Error: collection has no source folder, so a reindex has nothing to read; the embedding model cannot be changed\n'
manual and loose unchanged
  loose rest: expiry alone set and removed
  loose mcp: expiry alone set and removed
  loose cli: expiry alone set and removed
== second-namespace key (team-two)
  manual rest: 404 Collection 'manual' not found
  manual mcp: not_found Collection 'manual' not found
  manual cli: exit=1 "Collection 'manual' not found.\n"
  nowhere rest: 404 Collection 'nowhere' not found
  nowhere mcp: not_found Collection 'nowhere' not found
  nowhere cli: exit=1 "Collection 'nowhere' not found.\n"
manual unchanged
```

## 2. Real model switch (non-automatable: needs real weights): PASS

`search.py` posts three questions to `/search` on `manual` (`top_k` 3).

```bash
$T/venv/bin/python search.py                                  # before
$T/venv/bin/archon-search collection update manual --model sentence-transformers/all-MiniLM-L6-v2 --default-ttl 2592000 --api-url $U
$T/venv/bin/archon-search collection reindex manual --wait --api-url $U
$T/venv/bin/archon-search collection info manual --api-url $U
$T/venv/bin/python search.py                                  # after
ARCHON_SEARCH_DATA_DIR=$T/data HF_HUB_OFFLINE=1 $T/venv/bin/python vectors.py
```

- The update printed `pending_embedding_model: sentence-transformers/all-MiniLM-L6-v2`, `needs_reindex: True` and the line `Run 'archon-search collection reindex manual' to apply the new model.` Search answered while pending.
- After the reindex (`Reindex complete for 'manual'.`): `active_embedding_model: sentence-transformers/all-MiniLM-L6-v2`, `needs_reindex: False`, no pending line, 5 documents and 97 chunks as before.
- Search after the switch: each question's top result is the right file (`140_running_with_docker.md`, `130_ttl_and_scoping.md`, `100_jobs_and_async_operations.md`). Top 3 and scores equal those before: the shown score is the cross-encoder's, which the embedding model does not change, so search alone does not prove the switch. The stored vectors do:

`vectors.py`:

```python
import asyncio, os, lancedb
from archon_search.embedder import make_embedder

async def main():
    table = lancedb.connect(os.environ["ARCHON_SEARCH_DATA_DIR"] + "/search").open_table("manual")
    rows = table.to_arrow().to_pylist()
    for model in ("BAAI/bge-small-en-v1.5", "sentence-transformers/all-MiniLM-L6-v2"):
        vectors = await make_embedder(model).embed([r["text"] for r in rows])
        cos = [sum(a * b for a, b in zip(v, r["vector"])) / (sum(a * a for a in v) ** .5 * sum(b * b for b in r["vector"]) ** .5)
               for v, r in zip(vectors, rows)]
        print(f"{model:42} stored-vs-recomputed cosine over {len(rows)} chunks: min={min(cos):.4f} mean={sum(cos) / len(cos):.4f} max={max(cos):.4f}")
    print("chunks with expires_at:", sum(r["expires_at"] is not None for r in rows), "of", len(rows), "first:", rows[0]["expires_at"])

asyncio.run(main())
```

```text
BAAI/bge-small-en-v1.5                     stored-vs-recomputed cosine over 97 chunks: min=0.0742 mean=0.1952 max=0.3624
sentence-transformers/all-MiniLM-L6-v2     stored-vs-recomputed cosine over 97 chunks: min=1.0000 mean=1.0000 max=1.0000
chunks with expires_at: 97 of 97 first: 2027-01-30T15:22:44.568324Z
```

All 97 stored vectors are the new model's, and all chunks carry the default set before the reindex (30 days after it). The server log has no `ERROR`; the reindex logged nine `centroid stale, recompute queued` warnings.

## 3. Real agent over MCP (non-automatable: judges how a real agent reads the text): PASS, with two notes

A headless Claude Code 2.1.352 (model `claude-opus-5-5`) with only the temp server's tools:

```bash
claude -p "$PROMPT" --mcp-config $T/mcp.json --strict-mcp-config --tools "" --allowedTools "mcp__archon__*" \
    --setting-sources "" --no-session-persistence --output-format stream-json --verbose
```

Prompt: *"You have the archon MCP server. In the search collection "agentdocs": (1) make documents added from now on expire after one week; (2) then remove that default expiry again, so new documents never expire; (3) then switch the collection to the embedding model BAAI/bge-base-en-v1.5. Do each step with the tools. At the end report, for every step: the exact tool call arguments, the exact answer or error text, and your honest judgement of whether the tool description and the error text alone told you what to do and what to do next, or where you had to guess."*

| Call | Observed |
| --- | --- |
| `update_collection` `default_ttl_seconds=604800` | detail with `default_ttl_seconds: 604800` |
| `update_collection` `default_ttl_seconds=null` | detail with `default_ttl_seconds: null` |
| `update_collection` `embedding_model=BAAI/bge-base-en-v1.5` | `{"error":"dimension mismatch: stored vectors have dimension 384, but model 'BAAI/bge-base-en-v1.5' produces dimension 768","code":"validation_error"}` |
| `get_collection_meta` | unchanged: `bge-small`, nothing pending, no default |

The agent's judgement:

- Expiry and removal: the description was enough (seconds, range, "new content only", "send null to remove it"); only one week in seconds had to be worked out.
- Refusal: the text names the cause and both sizes, and the description had announced the case. It did not guess wrong, and it did not retry or reindex.
- **Note 1:** neither the refusal nor the description says what to do next. The agent inferred that another vector size needs a new collection and a fresh ingest, and that no tool of its own can create one with a chosen model. The text is the one of contract C1 (and the earlier MCP tool); it was not changed here.
- **Note 2:** the agent also said the schema marks `default_ttl_seconds` as required. That is wrong: the advertised input schema, read with the MCP SDK and printed verbatim by a second `claude -p` run, has `"required": ["collection_name"]` and no default for the expiry, as C4 asks.

## 4. 80- and 120-column terminal (non-automatable: visual judgement): PASS, with one note

`term.py` runs the installed CLI on a real pty whose window size is set to the width (no `COLUMNS` in the environment), and prints what arrives, soft-wrapped at that width as a terminal does.

```python
import fcntl, os, pty, struct, subprocess, sys, termios, textwrap
C = [os.environ["T"] + "/venv/bin/archon-search", "collection", "update"]
URL = ["--api-url", os.environ["U"]]
runs = [("success", ["manual", "--default-ttl", "3600"]), ("pending-model hint", ["manual", "--model", "BAAI/bge-small-en-v1.5"]),
        ("refusal: other size", ["manual", "--model", "BAAI/bge-base-en-v1.5"]), ("refusal: no source folder", ["loose", "--model", "sentence-transformers/all-MiniLM-L6-v2"]),
        ("usage: nothing to change", ["manual"]), ("usage: both expiry flags", ["manual", "--default-ttl", "5", "--no-default-ttl"]),
        ("usage: out of range", ["manual", "--default-ttl", "0"])]
env = {k: v for k, v in os.environ.items() if k not in ("COLUMNS", "LINES")} | {"TERM": "xterm-256color"}
for width in (80, 120):
    for label, args in runs:
        main, child = pty.openpty()
        fcntl.ioctl(child, termios.TIOCSWINSZ, struct.pack("HHHH", 40, width, 0, 0))
        p = subprocess.Popen(C + args + URL, stdin=child, stdout=child, stderr=child, env=env, close_fds=True)
        os.close(child)
        out = b""
        while True:
            try:
                chunk = os.read(main, 4096)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
        os.close(main)
        p.wait()
        lines = out.decode().replace("\r\n", "\n").rstrip("\n").split("\n")
        print(f"##### {width} columns, {label}: update {' '.join(args)}  (exit {p.returncode}; escape sequences: {chr(27) in out.decode()}; lines over {width}: {[len(l) for l in lines if len(l) > width]})")
        for line in lines:
            # What the terminal shows: it soft-wraps at its width, mid-word.
            print("\n".join(line[i:i + width] for i in range(0, max(len(line), 1), width)))
    subprocess.run(C + ["manual", "--model", "sentence-transformers/all-MiniLM-L6-v2", "--no-default-ttl"] + URL, capture_output=True, check=True, env=env)
```

Captured at 80 columns (the success block of the first run is the field list shown in the second):

```text
$ collection update manual --model BAAI/bge-small-en-v1.5            (exit 0)
name: manual
namespace: default
path: /private/tmp/archon-s13t2.ArD6wf/corpus/manual
status: indexed
searchable: True
doc_count: 5
chunk_count: 97
active_embedding_model: sentence-transformers/all-MiniLM-L6-v2
pending_embedding_model: BAAI/bge-small-en-v1.5
needs_reindex: True
last_indexed: 2026-12-31T15:22:44.986523+00:00
default_ttl_seconds: 3600
schema_version: 1
centroid_present: True
acl_protected_count: 0
acl_open_count: 97
Run 'archon-search collection reindex manual' to apply the new model.

$ collection update manual --model BAAI/bge-base-en-v1.5             (exit 1)
Error: dimension mismatch: stored vectors have dimension 384, but model 'BAAI/bg
e-base-en-v1.5' produces dimension 768

$ collection update loose --model sentence-transformers/all-MiniLM-L6-v2     (exit 1)
Error: collection has no source folder, so a reindex has nothing to read; the em
bedding model cannot be changed

$ collection update manual                                           (exit 2)
Usage: archon-search collection update [OPTIONS] COLLECTION_NAME
Try 'archon-search collection update --help' for help.

Error: Nothing to change: give --model, --default-ttl or --no-default-ttl.

$ collection update manual --default-ttl 5 --no-default-ttl          (exit 2)
...
Error: --default-ttl and --no-default-ttl cannot be used together.

$ collection update manual --default-ttl 0                           (exit 2)
...
Error: Invalid value for '--default-ttl': 0 is not in the range 1<=x<=2147483647
.
```

At 120 columns no line wraps: each refusal and usage error is one line (longest 118). No escape sequences at either width.

Judgement: readable. Every field is one `key: value` line that fits 80 columns, the reindex hint (69 characters) is the last line and can be copied as is, and each error says what is wrong. **Note:** at 80 columns the two refusals wrap mid-word, as every one-line `Error:` of this CLI does (the terminal wraps, the CLI does not re-flow); the out-of-range message leaves its final period on the next line. A longer folder path than this run's would wrap the `path:` line the same way.

## Cleanup

The server was stopped and `$T` removed.

## 5. Documentation sweep (S22; close-out, 2026-12-31): PASS for the documents, one gap in the refusal texts

Grep of `README.md`, `AGENTS.md`, `CLAUDE.md`, `tests/CLAUDE.md`, `archon-search.toml.example` and `Documentation/` (without `Completed/` and `Backlog/`) for `update_collection`, `PATCH`, `default_ttl`, `state machine`, `reindex-metadata`, `collection migrate`, `32 kinds` / `32 ServiceErrorKind`, and the old `404` rules of the upkeep routes. Changed where stale or missing: Architecture 110, 120, 140, 200, 600; ADR 20 (dated amendment); DeveloperGuide 05, 06; UserManual 40, 50, 130, 140; the breaking-changes index; `BREAKING.md`; `README.md`; `AGENTS.md`; `CLAUDE.md`; `tests/CLAUDE.md`. Left as is: Architecture 540 (a dated audit), the resolved rows of Architecture 530, earlier `BREAKING.md` entries, and Architecture 130 (its field descriptions stay true). `archon-search collection update --help` names the three options, the expiry range and the reindex the model needs.

The reading of a real agent and a real terminal is in sections 3 and 4. Gap against S22 ("each says what to do"): the refusals of another vector size and of a missing source folder state the reason but no next step (note 1 of section 3); the texts are fixed by contract C1 and were not changed.
