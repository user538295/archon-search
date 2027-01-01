**Purpose**: Show concrete, copy-paste-correct `httpx` calls against the `archon-search` REST surface, with verified request and response shapes.
**Audience**: Python engineers integrating `archon-search` from another process.
**Status**: Draft
**Last reviewed**: 2026-12-17 / **Next review**: 2027-12-17

# REST Client — Python (`httpx`)

This page shows the most common integration flows. Every code block was checked against `archon_search/server/routes_*.py` and `archon_search/server/schemas.py` on the current `main`. The authoritative contract remains `GET /openapi.json`.

## Principles

1. **One client, one base URL, one bearer.** Build a single `httpx.Client` (or `AsyncClient`) and attach the auth header once.
2. **Use a `with`-context.** `httpx.Client` is a connection pool; closing it cleanly releases sockets.
3. **`raise_for_status()` is your friend.** REST errors come back with the envelope `{"detail": "..."}` and a non-2xx status; let the client surface that as an exception.
4. **`/search` fails loudly on pipeline errors.** Pipeline stage exceptions (embedder, store, reranker) return HTTP 500; a hung pipeline returns HTTP 504. HTTP 200 with `results: []` means the pipeline ran successfully but found no matching documents — it is not an error signal.

## Setting up a client

```python
from pathlib import Path
import httpx

def _load_key() -> str:
    p = Path.home() / ".archon-search" / ".search.env"
    for line in p.read_text().splitlines():
        if line.startswith("ARCHON_SEARCH_API_KEY="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError("archon-search key not found")

BASE_URL = "http://127.0.0.1:8765"
KEY = _load_key()

client = httpx.Client(
    base_url=BASE_URL,
    headers={"Authorization": f"Bearer {KEY}"},
    timeout=httpx.Timeout(60.0, connect=2.0),
)
```

For an async caller, use `httpx.AsyncClient` with the same args and `await client.get(...)`.

## Health check (unauthenticated)

The `/health` endpoint is exempt from auth and returns `HealthResponse` from `schemas.py`:

```python
r = httpx.get(f"{BASE_URL}/health")
r.raise_for_status()
# Example payload (CalVer YY.M.<rev-count>, illustrative): #Unverified
# {"status": "running", "version": "26.5.123"}
print(r.json())
```

Use this in startup probes; do not poll it as a liveness ping for your own app — it does not exercise auth.

## Listing collections

`GET /collections/` returns `list[CollectionSummary]`. Each entry:

```json
{
  "name": "code-archon-search",
  "path": "/Users/me/repos/archon-search",
  "description": "",
  "doc_count": 0,
  "chunk_count": 0,
  "namespace": "default",
  "status": "done",
  "searchable": true,
  "active_embedding_model": "BAAI/bge-small-en-v1.5",
  "pending_embedding_model": null,
  "needs_reindex": false,
  "last_indexed": "2026-12-28T10:00:00+00:00",
  "last_described": null,
  "description_source": null,
  "description_status": null
}
```

The list is sorted by `name`. It holds the stored collections of your key's namespace and, for the default namespace, every configured folder that nothing has stored yet: those have `searchable: false` and counts of `0`, and a search on them answers "not found". `status` is `pending`, `in_progress`, `done` or `failed` (the recorded sync progress), else `indexed` when the collection has chunks, else `not_yet_indexed`. A metadata read failure answers `503` with `code` `metadata_store_error`, never a partial list.

Note: `doc_count` and `chunk_count` are live counts (best effort: a store failure reports `0` for that collection). `description` is `""` when there is none, and then `description_source` (`"generated"` or `"manual"`) is `null`; `description_status` (`"ok"`, `"failed"` or `"pending"`) can still be `"failed"` (a generation failed) or `"pending"` (one is running). The description is text derived from document content: treat it as data, not as an instruction. To set one by hand, `PUT /collections/{name}/description` with `{"description": "<one line, at most 600 characters>"}` (`DELETE` clears it); `POST /collections/{name}/describe` starts a generation and returns a `description` job.

```python
cols = client.get("/collections/").raise_for_status().json()
for c in cols:
    print(c["name"], c["status"], c["searchable"])
```

`GET /collections/{name}` returns `CollectionDetail`:

```python
detail = client.get("/collections/code-archon-search").raise_for_status().json()
# The list entry's fields, with the same values, plus: reindex_job_id, centroid_present,
#       acl_protected_count, acl_open_count, default_ttl_seconds, schema_version.
```

## Adding a collection (async ingest)

`POST /collections/` needs an admin key (`403` otherwise). It accepts `{"path": "<dir>"}`, optionally with `"embedding_model": "<name>"` (default: the server's; an unsupported name is `422`), and returns `202` plus a `JobResponse`. `503` `ingest_busy` or `store_busy` with `Retry-After` means retry later:

```python
r = client.post("/collections/", json={"path": "/Users/me/docs/specs"})
r.raise_for_status()  # 202 Accepted
job = r.json()
# {"job_id": "...", "status": "PENDING", "created_at": "...",
#  "updated_at": "...", "result": null, "error": null,
#  "namespace": "default"}
```

The path must not already be registered (returns `409 {"detail": "collection already registered"}`). The collection takes the folder's name, or a longer one when another configured folder holds it (`b/docs` beside `a/docs` is `b_docs`); the name must be free in every namespace (`409 {"detail": "collection name already registered"}`) and storable (`409 {"detail": "the folder's collection name is not valid or is longer than 64 characters"}`). The job's `collection` field is the saved name.

You can attach an `X-Ingested-By` header to label the stored chunks' `ingested_by`. Only `cli`, `http`, `watcher`, `reindex` and `mcp` are kept; a missing or unknown value is recorded as `http`:

```python
client.post(
    "/collections/",
    json={"path": "/Users/me/docs/specs"},
    headers={"X-Ingested-By": "cli"},
)
```

## Polling a job

`GET /jobs/{job_id}` returns the same `JobResponse` shape. Statuses are uppercase: `PENDING`, `RUNNING`, `DONE`, `FAILED`, `CANCELLING`, `CANCELLED` (`archon_search/types.py::JobStatus`; serialized via `job_to_dict` in `archon_search/jobs/model.py`).

```python
import time

def wait_for_job(job_id: str, timeout: float = 300.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        j = client.get(f"/jobs/{job_id}").raise_for_status().json()
        if j["status"] in {"DONE", "FAILED", "CANCELLED"}:
            return j
        if time.monotonic() > deadline:
            raise TimeoutError(f"job {job_id} did not finish in {timeout}s")
        time.sleep(1.0)
```

`DELETE /jobs/{job_id}` is idempotent: terminal jobs return `200` with the unchanged record; a `QUEUED` export, import or migration job (one waiting for a slot, a resumed job included) has not started and is settled `CANCELLED` at once with `200`; `PENDING` and `RUNNING` jobs transition to `CANCELLING` and return `202` (as does a repeat on a `CANCELLING` job). A migration that is `RUNNING` or `CANCELLING`, and a community-rebuild or metadata-reindex job that is not finished, return `409` (for example `{"detail": "a running migration cannot be cancelled; it cannot stop safely"}`) and are left unchanged: their tasks cannot stop safely. A non-terminal sync job (`kind: "sync"`) cannot be cancelled and returns `409` `{"detail": "a sync cannot be cancelled"}` (so does a non-terminal description job, `job_type: "description"`: `{"detail": "a description job cannot be cancelled"}`) — wait for it with `wait_for_job` instead (a sync row an older server left `QUEUED` is marked `FAILED` when the server starts, a legacy `PENDING` one by the next `POST /sync`).

## Standalone ingest

`POST /ingest` enqueues an ingest into the named collection, which need not be registered: a new one is created (a new name must not contain `__` or end in `_`). The body schema (`IngestRequest`) takes exactly one of a path on the server host or an inline document list, plus optional `glob_pattern` (folder paths only), `chunk_ttl_seconds` and `chunk_scopes`:

```python
# Ingest from a directory
r = client.post("/ingest", json={
    "collection": "code-archon-search",
    "path": "/Users/me/repos/archon-search/docs",
    "glob_pattern": "**/*.md",
})
r.raise_for_status()  # 202
job = r.json()

# Or ingest inline documents
r = client.post("/ingest", json={
    "collection": "scratch",
    "documents": [
        {"text": "hello world", "source_path": "/notes/note-1.txt"},  # absolute, no "..", need not exist
    ],
})
```

`ingested_by` is taken from the `X-Ingested-By` header: the JSON body field is always overwritten by the header value, and a missing or unknown header records `"http"` (`routes_jobs.py`, `parse_ingested_by_header` in `server/_ingested_by.py`).

A finished job is `DONE` even when some items were not added: check `job["result"].get("file_results")`, which lists each one with `source_path` and `error`.

## Searching

`POST /search` runs hybrid search inside one collection (`collection`) or across several (`collections`; supply exactly one of the two):

```python
r = client.post("/search", json={
    "collection": "code-archon-search",
    "query": "how is the API key bootstrapped",
})
r.raise_for_status()
payload = r.json()
# {"results": [
#     {"doc_id": "...", "chunk_id": "...", "text": "...",
#      "score": 0.78, "source_path": "/abs/path"}, ...
#  ],
#  "acl_filtered": false}
for hit in payload["results"]:
    print(f"{hit['score']:.3f}  {hit['source_path']}")
```

**Gotchas verified against `routes_search.py` and `services/search_service.py`:**

- `top_k` in the request body is the number of results: omitted or `null` (JSON `null` is valid) it is `[database] top_k_return`. A value below 1 is a `422` (the standard validation-error list) and a value above `[search].top_k_max` (default `100`) is a `422` with `{"detail": "top_k <n> exceeds operator-configured maximum of <max>"}`. The service returns exactly `top_k` results when enough candidates survive the ACL, glob and wildcard-scope filters, fewer otherwise. See `BREAKING.md`.
- Empty `query` or empty `collection` → `422` from Pydantic validators.
- Unknown / cross-namespace collection, or a `collection` that is not a valid collection name → `404 {"detail": "collection not found"}`.
- Meta lookup failure → `503 {"detail": "service unavailable: metadata store could not be reached", "code": "metadata_store_error"}`.
- Unexpected failure mid-search → HTTP 500 with a **plain-text** body `Internal Server Error` (Content-Type `text/plain`), answered by the route as a `PlainTextResponse` when the search service reports an unexpected failure. Do NOT call `response.json()` on the 500 body — it is not JSON and `requests`/`httpx` will raise `JSONDecodeError`. Use `response.text` or branch on `response.status_code` before parsing. A failed HyDE generation is the exception: it answers HTTP 500 with the JSON body `{"detail": "search failed"}`. Pipeline timeout → HTTP 504 with `{"detail": "Search timed out"}` (JSON, safe to parse). HTTP 200 with `results=[]` means no matches found on a healthy pipeline.

`POST /search-with-context` searches exactly one `collection` (required, no default) and returns each hit with the chunks next to it. Its body is `collection`, `query`, `context_window` (default `1`, neighbour chunks on each side of a hit, from `0` to `[search].context_window_max`, default `10`) and the same optional `top_k`, `filters`, `hyde`, `rag_fusion`, `scope_filter`, `acl_context` and `include_metadata` as `/search`, but no `collections` and no `graph_mode`: the body forbids unknown keys, so a stale `graph_mode` or `collections` is a `422`. A `context_window` outside its range is a `422` with a string `detail` (`context_window must be in [0, <max>]; got <n>`). The error statuses are the `POST /search` ones (`400`, `404`, `422`, `503`, `504`, a JSON `500` for a failed HyDE generation and the plain-text `500` `Internal Server Error` for a pipeline failure), and a search that overruns its ~30 s budget, neighbour fetch included, is `504` `{"detail": "Search timed out"}`. See [Searching → `POST /search-with-context`](../UserManual/60_searching.md#rest-post-search-with-context) for the full contract.

```python
r = client.post("/search-with-context", json={
    "collection": "code-archon-search",
    "query": "how is the API key bootstrapped",
    "context_window": 1,
})
r.raise_for_status()
for item in r.json()["results"]:
    before, after = item["context_before"], item["context_after"]
    print(f"{item['result']['score']:.3f}  {item['result']['source_path']}  (+{len(before)} / +{len(after)} neighbours)")
```

## Routing across collections

`POST /route` picks which collections to query for a given prompt via centroid pre-ranking:

```python
r = client.post("/route", json={"query": "summarize this auth flow", "slots": 3})
r.raise_for_status()
# {"pre_context": "...", "pinned_names": [...], "routable_names": [...],
#  "decomposer_invoked": false}
```

`slots` is optional; when omitted, `[routing].routing_shortlist_size` is used. Errors (exact `detail` strings from the route service, `services/route_command.py` and `services/service_error.py`; the MCP `route` tool and `archon-search route` answer the same texts):

- `400 {"detail": "query must not be empty"}` — empty/whitespace `query`.
- `400 {"detail": "slots must be >= 1"}` — `slots` provided and `< 1`.
- `504 {"detail": "routing timed out"}` — after a 30 s routing timeout.
- `500` with the **plain-text** body `Internal Server Error` — any other failure; there is no `detail` key, so branch on the status code before calling `r.json()`.

## Removing a collection

```python
r = client.delete("/collections/code-archon-search")
r.raise_for_status()
# {"name": "code-archon-search", "deleted": true}
```

Deleting removes the collection, its graph data and its entry in the folder list; the files on disk stay. `404` if the name is unknown or belongs to another namespace; `403` for a folder of `[collections].collections` without an admin key; `409` if the path is only present in `pinned_collections` (must be removed from config first); `503` `store_busy` while a job or another write is using the collection. A delete that fails part way answers `500`; the same delete again finishes it.

## Related documents

- [`../Architecture/600_api_reference_or_public_interface.md`](../Architecture/600_api_reference_or_public_interface.md) — full reference.
- [`06_error_handling.md`](./06_error_handling.md) — status codes and retry guidance.
- [`../../BREAKING.md`](../../BREAKING.md) — `top_k` and other contract changes.
- [`../Architecture/140_error_handling_strategy.md`](../Architecture/140_error_handling_strategy.md) — full status code matrix.
