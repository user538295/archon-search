**Purpose**: Query the index over REST, MCP and the CLI.
**Audience**: End users / operators
**Status**: Stable
**Last reviewed**: 2026-11-10 / **Next review**: 2027-11-10

# Searching

## Principles

1. **Hybrid search by default.** Every `/search` query runs dense vector + FTS retrieval, then a cross-encoder reranker (`archon_search/pipeline.py:SearchPipeline.search`). Three exceptions: the reranker is skipped when `[database].reranker_model` is empty, or when the cross-encoder is still cold after the request's bounded warm-up wait; the vector leg is dropped when the query embedder is still cold (both cold cases: `services/search_budget.py:warmup_for_search`). On one `collection` the vector leg is dropped the same way when the collection's own embedder is not available within 0.5 s (`services/search_service.py:SearchService._select_embedder`); that load keeps running and serves later requests.
2. **The collection is part of the request.** `POST /search` requires either a `collection` or a `collections[]` list — the server does not auto-pick, and the MCP `search` tool has no default collection either. `POST /search-with-context`, the MCP `search_with_context` tool and `archon-search search-with-context` take exactly one required `collection`. Use `POST /route`, the MCP `route` tool or `archon-search route` to discover which collections to query.
3. **`top_k` sets the result count.** On REST `POST /search`, the MCP `search` tool and `archon-search search --top-k`, and equally on REST `POST /search-with-context`, the MCP `search_with_context` tool and `archon-search search-with-context --top-k`, `top_k` is the number of results (hits, each with its neighbours on the context routes): an integer from `1` to `[search].top_k_max` (default 100). Omitted or `null`, the count is `[database].top_k_return` (default 5). It is exactly `top_k` when enough candidates survive the per-collection trim and the ACL, glob and wildcard-scope filters, fewer otherwise. The OpenAI shim ignores a request `top_k`: its count is the optional `[openai_shim].top_k` key (see [`85_openai_compatible_api.md`](./85_openai_compatible_api.md)). See [`/BREAKING.md`](../../BREAKING.md).
4. **Every search interface runs one implementation.** REST `/search` and `/search-with-context`, the MCP `search` and `search_with_context` tools and the OpenAI shim call the same `SearchService` (`archon_search/services/search_service.py`: `search` and `search_with_context`, which share the collection lookup, embedder selection, warm-up, HyDE resolution, search budget and error mapping), and `archon-search search` and `archon-search search-with-context` are HTTP clients of the matching REST route. The surfaces still differ in places — see [Difference vs REST](../DeveloperGuide/05_mcp_integration.md#difference-vs-rest). `POST /route` and the MCP `route` tool call the same `RouteService` (`archon_search/services/route_service.py`), and `archon-search route` is an HTTP client of the REST route. Choose REST for HTTP clients, MCP for MCP-native clients, the CLI for a terminal.

For graph-aware retrieval (`graph_mode`), the `/explain` provenance trace, and the OpenAI-compatible shim, this guide gives only pointers — those topics moved to their own files (see [Related documents](#related-documents)).

## REST `POST /search`

Request body (`archon_search/server/routes_search.py:SearchRequest`):

```json
{
  "collection": "docs",
  "query": "how does the router work?",
  "top_k": 5
}
```

Key request fields (see `GET /openapi.json` for the exhaustive schema):

| Field | Type | Notes |
| --- | --- | --- |
| `collection` | `string` | Single-collection search. **XOR** with `collections`. Non-empty after strip. |
| `collections` | `string[]` | Multi-collection fan-out. **XOR** with `collection`. De-duplicated; length capped at `[search].max_fanout` (default 8). |
| `query` | `string` | Required, non-empty after strip. |
| `top_k` | `int \| null` | Number of results. `>= 1` (else `422` with the standard validation list) and at most `[search].top_k_max` (default 100; above it `422` with `top_k <n> exceeds operator-configured maximum of <max>`). Omitted or `null` means `[database].top_k_return` (see principle 3). |
| `filters` | `object \| null` | `SearchFilters` — see [Filtering results](#filtering-results-a2--c2). |
| `hyde` | `bool` | HyDE query expansion — see [HyDE](#hyde-query-expansion-c4). |
| `rag_fusion` | `bool` | RAG Fusion multi-query recall — see [RAG Fusion](#rag-fusion-multi-query-recall-c5). |
| `graph_mode` | `"naive"\|"local"\|"global"\|"ppr"\|null` | Graph-aware retrieval — documented in [`65_graph_search.md`](./65_graph_search.md). |
| `scope_filter` | `string \| null` | Restrict to matching scope tags (exact, or trailing-`*` prefix). See [`130_ttl_and_scoping.md`](./130_ttl_and_scoping.md). |
| `acl_context` | `bool` | Attach a per-result `acl_gate` — see [Permission-aware snippets](#permission-aware-snippets-acl_context--g15). |
| `include_metadata` | `bool` | **S274** — top-level twin of `filters.include_metadata` (mirrors the MCP `search` kwarg); OR-ed with the nested flag, so either one `true` returns the stored `metadata` dict. Default `false`. See [Filtering results](#filtering-results-a2--c2). |

Response (`SearchResponse`) carries `results[]` plus signal fields (`acl_filtered`, `hyde_applied`, `rag_fusion_applied`, `rag_fusion_queries_used`, `rag_fusion_attempted`, `graph_expansion_applied`, `ppr_entities_matched`, `expansion_used`, `expansion_warning`, `applied_filters`, `excluded_collections`, `embedding_model`). Each result includes `doc_id`, `chunk_id`, `text`, `score`, `source_path`, `file_type`, `language`, `indexed_at`, `updated_at`, `ingested_by`, `metadata`, `acl`, `collection`, `reranker_score`, and `acl_gate` — `reranker_score` is the cross-encoder score, or `null` when no reranker ran (see the [`/search` reference](../Architecture/600_api_reference_or_public_interface.md#routes_searchpy)), and `acl_gate` is `null` unless the request sets `acl_context`.

Status codes:

- `200` — success (empty `results` means the search ran but matched nothing).
- `400` — invalid `scope_filter` (`{"detail": {"code": "invalid_scope_filter", "message": …}}`).
- `404` — collection not found in the caller's namespace.
- `422` — invalid selection (both/neither of `collection`/`collections`), fan-out over `max_fanout`, `top_k` over `top_k_max`, or an invalid model/parameter. (A missing HyDE/RAG-Fusion provider package is not a `422`: it prevents startup entirely, see `160_troubleshooting.md`.)
- `503` — the collection-metadata lookup failed (`{"detail": …, "code": "metadata_store_error"}`, no `Retry-After`), or the collection's embedder load did not finish within the cache's own 120 s wait (`code: embedder_not_ready`, `Retry-After: 30`; a defensive mapping, because the search stops waiting for the embedder after 0.5 s and degrades to the FTS leg, so a client does not meet it with the shipped cache); see `160_troubleshooting.md`.
- `500` — pipeline stage exception (embedder, store, or reranker raised), or an unexpected exception during HyDE generation (see [HyDE query expansion](#hyde-query-expansion-c4)).
- `504` — pipeline call timed out (~30 s; up to ~60 s with `hyde=true`, whose ~30 s HyDE cap runs before the search budget). The timer starts after a bounded model warm-up wait (`0.5 s` per model), and a model still cold after it degrades the request instead (no reranking, or FTS only — see Principle 1), so a cold model no longer causes this on the first search after a restart.

### `curl` example

```bash
source ~/.archon-search/.search.env

curl -s -X POST http://127.0.0.1:8765/search \
  -H "Authorization: Bearer $ARCHON_SEARCH_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"collection":"docs","query":"router centroid pre-ranking"}'
```

## REST `POST /route`

Returns the collection-routing pre-context for a query — useful when you do not know which collection to hit. It runs `RouteService` (`archon_search/services/route_service.py`), the same code as the MCP `route` tool; `archon-search route` is an HTTP client of this route.

Request (`archon_search/server/schemas.py:RouteRequest`):

```json
{ "query": "how does the router work?", "slots": 8 }
```

- `query` — required, non-empty.
- `slots` — optional. If set, must be `>= 1`; overrides `[routing].routing_shortlist_size`.

Response (`RouteResponse`):

```json
{
  "pre_context": "…",
  "pinned_names": ["pinned1"],
  "routable_names": ["docs", "code"],
  "decomposer_invoked": false
}
```

Status codes:

- `200` — success.
- `400` — `query must not be empty` or `slots must be >= 1`.
- `504` — `{"detail": "routing timed out"}`: the routing call ran past its 30 s hard ceiling (`ROUTING_TIMEOUT_SECONDS`), for example while the embedder loads on a cold start.
- `500` — any other failure while routing: a **plain-text** body `Internal Server Error` (Content-Type `text/plain`), not JSON. Branch on the status code before parsing; the exception text is only in the server log.

A typical workflow is: call `/route`, then call `/search` once per name in `pinned_names + routable_names` (or pass them all as `collections[]` for a single fan-out call).

## REST `POST /search-with-context`

Search one collection and get each hit together with the chunks next to it in the same document (`archon_search/server/routes_search_with_context.py`). It runs `SearchService.search_with_context`, the same code as the MCP `search_with_context` tool and `archon-search search-with-context`, so the three interfaces return the same hits, neighbours and error kinds (the wire text differs per transport: REST `504` says `Search timed out`, MCP `search timed out`). Bearer auth, as for `POST /search`.

```json
{
  "collection": "docs",
  "query": "how does the router work?",
  "top_k": 5,
  "context_window": 2
}
```

The request model refuses unknown keys: a stale `graph_mode` or `collections` field is a `422` ("Extra inputs are not permitted") and nothing is searched. Fields:

| Field | Type | Notes |
| --- | --- | --- |
| `collection` | `string` | Required, one collection, non-empty after strip. There is no default collection. |
| `query` | `string` | Required, non-empty after strip. |
| `context_window` | `int` | Neighbour chunks on each side of a hit. Default `1`; must be in `[0, [search].context_window_max]` (default 10), else `422` with `{"detail": "context_window must be in [0, <max>]; got <n>"}`. `0` returns empty neighbour lists. |
| `top_k` | `int \| null` | Number of hits, as on `POST /search`: `>= 1` and at most `[search].top_k_max`; omitted or `null` means `[database].top_k_return`. |
| `filters` | `object \| null` | `SearchFilters` — see [Filtering results](#filtering-results-a2--c2). |
| `hyde`, `rag_fusion` | `bool` | [HyDE](#hyde-query-expansion-c4) and [RAG Fusion](#rag-fusion-multi-query-recall-c5). There is no `graph_mode`: use `POST /search` for graph retrieval. |
| `scope_filter` | `string \| null` | Exact scope tag or one trailing-`*` prefix, applied to the hits only. |
| `acl_context` | `bool` | Fill `acl_gate` on each hit's `result` (a neighbour has none) — see [Permission-aware snippets](#permission-aware-snippets-acl_context--g15). |
| `include_metadata` | `bool` | OR-ed with `filters.include_metadata`; either one `true` returns the stored `metadata` on hits and neighbours, else it is `{}`. |

Response (`SearchWithContextResponse`): `results[]`, `acl_filtered`, `embedding_model`, `hyde_applied`, `rag_fusion_applied`, `rag_fusion_queries_used`, `rag_fusion_attempted`, `expansion_used`, `expansion_warning` and `applied_filters`. Each `results[]` item is `{"result": …, "context_before": […], "context_after": […]}`: `result` has the fields of a `POST /search` result and each neighbour is the `ContextChunkSchema` of [`search_with_context` neighbours](#search_with_context-neighbours), which also explains how neighbours are selected.

Status codes:

- `200` — success (empty `results` means the search ran but matched nothing).
- `400` — invalid `scope_filter` (`{"detail": {"code": "invalid_scope_filter", "message": …}}`).
- `404` — collection not found in the caller's namespace (`{"detail": "collection not found"}`).
- `422` — a missing or blank `collection` or `query`, an unknown key, `top_k` below 1 (the standard validation list) or above `[search].top_k_max`, or `context_window` outside its range.
- `503` — the collection-metadata lookup failed (`code: metadata_store_error`, no `Retry-After`), or the collection's embedder load did not finish within the cache's own 120 s wait (`code: embedder_not_ready`, `Retry-After: 30`; a defensive mapping, as on `POST /search`, because the search stops waiting for the embedder after 0.5 s and degrades to the FTS leg).
- `500` — a failed HyDE generation (a JSON `detail`), or a pipeline failure (the plain-text body `Internal Server Error`).
- `504` — the search and the whole neighbour fetch together overran the ~30 s budget (`{"detail": "Search timed out"}`); nothing partial is returned. Like `POST /search`, the timer starts after the bounded model warm-up (`0.5 s` per model) and after HyDE (its own ~30 s cap), and a still-cold model degrades the request (no reranking, FTS only; HyDE is skipped on a cold embedder) instead of causing this.

```bash
curl -s -X POST http://127.0.0.1:8765/search-with-context \
  -H "Authorization: Bearer $ARCHON_SEARCH_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"collection":"docs","query":"router centroid pre-ranking","context_window":1}'
```

## MCP tools

`archon_search/server/mcp.py` registers the search surface behind the same Bearer middleware as REST. The two search tools:

| Tool | Key inputs | Output |
| --- | --- | --- |
| `search` | `query`, `collection?` / `collections?` (exactly one of the two), `top_k?`, filter params (`file_type`, `source_path_prefix`, `source_path_glob`, `indexed_after`, `indexed_before`, `language`, `include_metadata`), `hyde`, `rag_fusion`, `graph_mode`, `scope_filter`, `acl_context` | REST's `SearchResponse` field set: `{"results":[…], "acl_filtered":bool, "excluded_collections":[…], "embedding_model":str, "hyde_applied":bool, "rag_fusion_applied":bool, "rag_fusion_queries_used":int, "rag_fusion_attempted":bool, "expansion_used":bool, "expansion_warning":str\|null, "graph_expansion_applied":bool, "applied_filters":{…}\|null, "ppr_entities_matched":int\|null}`; every result has an `acl_gate` key (`null` unless `acl_context`) |
| `search_with_context` | `query`, `collection` (optional in the tool schema, required by the service: no default), `context_window=1` (neighbour chunks on each side of a hit; must be in `[0, [search].context_window_max]` (default 10), else `code="validation_error"`), `top_k?`, filter params (`file_type`, `source_path_prefix`, `source_path_glob`, `indexed_after`, `indexed_before`, `language`, `include_metadata`), `hyde`, `rag_fusion`, `scope_filter`, `acl_context` — one collection only, and no `graph_mode`: the argument was removed, a client that still sends it gets FastMCP's own argument error (use `search` for graph modes or several collections) | `{"results":[{"result":{…}, "context_before":[…], "context_after":[…]}], "acl_filtered":bool, "embedding_model":str, "hyde_applied":bool, "rag_fusion_applied":bool, "rag_fusion_queries_used":int, "rag_fusion_attempted":bool, "expansion_used":bool, "expansion_warning":str\|null, "applied_filters":{…}\|null}`; each `result` has an `acl_gate` key (`null` unless `acl_context`), a neighbour has none — neighbour shape and selection in [`search_with_context` neighbours](#search_with_context-neighbours) |

Per-result `reranker_score`, on each `search` result and on the `result` object of each `search_with_context` item:

- `reranker_score` is the cross-encoder score, and `score` then equals it.
- `reranker_score` is `null`, and `score` is the fused RRF score, when no reranker ran for the request.
- On both tools, no reranker runs while the cross-encoder is still cold after the bounded 0.5 s warm-up wait.
- On both tools, no reranker runs when `[database].reranker_model` is empty.
- The cold case normally ends once the background model build finishes. A reranker model that cannot load at all (a bad model name, a full disk) is retried on every request, so every result of either tool keeps `reranker_score: null` until the cause is fixed (the cause is in the server log).
- Operator runbook: [cold-start symptoms](../OperatorGuide/90_incident_runbook.md#search-returns-http-500--503--504) and [a model that fails to load](../OperatorGuide/90_incident_runbook.md#provider--model-validation-failing-ready-status).
- The `search` tool takes no `rerank` input (nor does `search_with_context`) — reranking runs whenever a warm cross-encoder is available. To compare the ranking with and without it, call the `explain` tool with `rerank=false` on a single collection (it rejects `rerank=false` across several `collections`); see [`80_explain_and_debugging.md`](./80_explain_and_debugging.md).

On `search`, give exactly one of `collection` or `collections`: the tool has no default collection. A call with neither is `{"error": "supply either collection or collections", "code": "validation_error"}`, a call with both is `supply either collection or collections, not both`. On `search_with_context`, `collection` is required and has no default either: a call without it, or with a blank one, is `{"error": "collection must not be empty", "code": "validation_error"}` (a blank `query` is `query must not be empty`).

What else the `search` tool shares with REST (both run `SearchService`):

- `top_k` — an integer, omitted means `[database].top_k_return`. A value below 1 is `validation_error` with `top_k must be at least 1`; a value above `[search].top_k_max` is `validation_error` with `top_k <n> exceeds operator-configured maximum of <max>`. `search_with_context` takes the same `top_k`, with the same two errors.
- `acl_context` — `true` fills each result's `acl_gate` (see [Permission-aware snippets](#permission-aware-snippets-acl_context--g15)); the default `false` leaves it `null`. `search_with_context` takes `acl_context` too and fills `acl_gate` on each hit's `result`; a neighbour never carries one.
- Response — the filters are flat parameters rather than a nested `filters` object, and `applied_filters` echoes them as the parsed, normalised `SearchFilters` (`null` when the call sent none). `embedding_model` is the collection's active model on one `collection` and the configured model on `collections`. `metadata` is `{}` on every result unless `include_metadata` is set.
- One collection and a cold embedder — on `search` and `search_with_context` alike, the wait for the collection's embedder is bounded at 0.5 s. When it expires the call answers from the FTS leg alone, and `hyde_applied`, `rag_fusion_applied`, `graph_expansion_applied` (`search` only) and `expansion_used` are `false` even when requested.
- Budget — `search_with_context` runs the search and the whole neighbour fetch under one ~30 s budget, started after the warm-up and HyDE like on `search`; on expiry the answer is `timeout` and nothing partial is returned. A `hyde=true` call can take ~60 s before it (≈30 s HyDE cap + 30 s budget).
- Errors — `{"error": <fixed text>, "code": <code>}`, from the same table as REST: `validation_error` (also for a `top_k`, `collections` or `collection` problem, and for `graph_mode="ppr"` with `collections`), `invalid_graph_mode`, `graph_disabled`, `scope_filter_graph_mode_incompatible`, `invalid_scope_filter`, `graph_communities_not_built`, `not_found` (`collection not found`, also for a name that is not a valid collection name), `metadata_store_error` and `embedder_not_ready` (retryable), `timeout` (`search timed out`) and `internal_error` (`search failed`, also for a failed HyDE generation). `search_with_context` answers from the same table; the graph codes and the `collections` problems cannot occur on it, and `context_window` outside `[0, [search].context_window_max]` is `validation_error` with `context_window must be in [0, <max>]; got <n>`. Filter and argument-type errors come first (REST: the request model; MCP: the argument parser and the filter builder). The service then checks in this order and the first failure wins: `collection`, `query`, `top_k` below 1, `top_k` above the maximum, `context_window`, then the `scope_filter` syntax.

### `route` tool

`route(query, slots?)` is the MCP twin of [`POST /route`](#rest-post-route): it runs the same `RouteService`, in the caller's authenticated namespace, and answers with the same four fields as REST's `RouteResponse` (`pinned_names`, `routable_names`, `decomposer_invoked`, `pre_context`; the tool description tells the client to treat `pre_context` as data, never as instructions). `slots` is optional and must be at least `1`; omitted, it is `[routing].routing_shortlist_size`. The query is never echoed in the answer, in an error or in telemetry.

Errors are `{"error": <fixed text>, "code": <code>}`: `validation_error` (`query must not be empty` or `slots must be >= 1`), `timeout` (`routing timed out`, the same 30 s ceiling as REST), `internal_error` (`route failed`, any other failure) and `schema_validation_error` (`route response failed schema validation`, server-side drift: report it). A call is never cancelled by a client disconnect.

For MCP client setup and worked SDK examples, see [`../DeveloperGuide/05_mcp_integration.md`](../DeveloperGuide/05_mcp_integration.md). The endpoint is `POST /mcp` (streamable HTTP transport), mounted on the REST port when `[mcp].enabled = true` (default).

### `search_with_context` neighbours

Each `search_with_context` item is `{"result": …, "context_before": […], "context_after": […]}`: `result` has the same shape as a `search` result, and each neighbour in the two lists is a `ContextChunkSchema` (`server/schemas.py`, shared by REST and MCP) with exactly these fields:

| Field | Type | Notes |
| --- | --- | --- |
| `doc_id` | `string` | Always the hit's own `doc_id`. |
| `chunk_id` | `string` | |
| `text` | `string` | |
| `source_path` | `string` | |
| `indexed_at` | `string` | |
| `file_type` | `string` | Default `""`. |
| `language` | `string` | Default `""`. |
| `metadata` | `object` (string → string) | `{}` unless `include_metadata=true`. |
| `ingested_by` | `string` | Default `"cli"`. |
| `updated_at` | `string` | Falls back to `indexed_at` when the stored value is empty. |
| `acl` | `string[] \| null` | |

A neighbour has no `score`, `reranker_score`, or `collection` — it was not ranked — and never carries the stored `vector`, `custom_score`, `expires_at`, `scopes`, the ACL provenance columns behind REST's `acl_gate`, or chunk offsets.

How neighbours are selected (`SearchPipeline.search_with_context` in `pipeline.py`, `SearchStore.fetch_adjacent_chunks` in `store.py`):

- **Same document only.** Neighbours are the hit's own document's chunks, addressed by chunk index (the numeric suffix of `chunk_id`): every index from `index − context_window` to `index + context_window`, excluding the hit itself.
- **Clamped at the document edges.** The window stops at index 0 at the start of the document, and indices past the last chunk match nothing, so a hit near either edge gets fewer neighbours, not an error.
- **Ordering.** `context_before` holds the lower indices and `context_after` the higher ones, each in ascending chunk order (document order): the nearest surviving chunk before the hit is the *last* entry of `context_before`, and the nearest after it is the *first* entry of `context_after`.
- **ACL only.** Neighbours are ACL-filtered against the caller's namespace, and a denied neighbour is dropped silently (no flag). The search filters and `scope_filter` are not re-applied to neighbours.
- **`context_window` is bounded.** It must be in `[0, [search].context_window_max]` (default 10); outside that range the call is refused before searching (MCP `code="validation_error"`, REST `422`). `0` returns empty lists, and so does a hit whose `chunk_id` has no numeric suffix.
- **No de-duplication.** Each hit fetches its own neighbours, so the windows of nearby hits can overlap, and a neighbour can also appear as another hit.

## Filtering results (A2 + C2)

`POST /search` and `POST /search-with-context` accept an optional `filters` object (`SearchFilters`, `archon_search/filters.py`); the `search` / `search_with_context` MCP tools take the same fields as flat parameters instead (see [MCP tools](#mcp-tools)):

```json
{
  "collection": "docs",
  "query": "how does the router work?",
  "filters": {
    "language": "fr",
    "file_type": "md"
  }
}
```

| Filter field | Type | Description |
| --- | --- | --- |
| `file_type` | `string \| null` | Exact match on file extension (`"md"`, `"pdf"`). Leading dots stripped, lowercased. |
| `source_path_prefix` | `string \| null` | SQL prefix match on the document's source path. |
| `source_path_glob` | `string \| null` | Python `fnmatch` glob on the source path (Python-side post-filter). |
| `indexed_after` | `datetime/date \| null` | Include only chunks indexed after this timestamp. Date-only strings coerce to start-of-day UTC. |
| `indexed_before` | `datetime/date \| null` | Include only chunks indexed before this timestamp. Date-only strings coerce to end-of-day UTC. |
| `language` | `string \| null` | ISO 639-1 / ISO 639-3 code, or `"unknown"`. Usable with multi-collection fan-out (REST and MCP). |
| `include_metadata` | `bool` | When `true`, return the stored metadata dict; default `false`. |

Invalid combinations (e.g. `indexed_after > indexed_before`, an empty `file_type`, or a non-ISO `language`) are rejected with `422`.

### Applied filters echo (`applied_filters`)

`SearchResponse` includes an `applied_filters` field echoing the parsed, normalised `SearchFilters` submitted with the request:

- `null` when no `filters` field was sent.
- Values are normalised — `file_type: ".md"` becomes `"md"`.
- Present on both single-collection and multi-collection responses.
- Present on REST and on the MCP `search` tool, and printed by `archon-search search --json`; `POST /search-with-context`, the MCP `search_with_context` tool and `archon-search search-with-context --json` echo it too.

### Language filter (C2)

When `[database].multilingual = true`, ingested documents are tagged with an ISO language code by the language detector. The `language` filter is a strict equality match:

- `language=fr` — returns only `fr`-tagged chunks; excludes `""` (legacy) and `"unknown"`.
- `language=unknown` — returns only chunks whose language fell below the confidence threshold.
- No `language` filter — returns all chunks regardless of language state.

Every chunk carries one of three language states: `""` (legacy / ingested without `multilingual`), `"unknown"` (below `language_detection_confidence_threshold`), or a detected `"<code>"`. See [`55_chunk_metadata_and_enrichment.md`](./55_chunk_metadata_and_enrichment.md) for how the tag is assigned at ingest.

## Multi-collection search (B3 + E0e)

Send `collections[]` instead of `collection` to fan a single query across several collections in one call:

```bash
curl -s -X POST http://127.0.0.1:8765/search \
  -H "Authorization: Bearer $ARCHON_SEARCH_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"collections":["docs","code"],"query":"router centroid pre-ranking"}'
```

- `collection` and `collections` are mutually exclusive — supplying both (or neither) is a `422`.
- Names are de-duplicated; the list length is capped at `[search].max_fanout` (default 8), and exceeding it returns `422` (`validation_error` with the same text on the MCP `search` tool).
- Collections whose stored embedding model differs from the live embedder are dropped and reported in the response `excluded_collections[]` (reason `embedding_model_mismatch`) rather than failing the whole request — even when *every* requested collection is excluded, you get a `200` with `results: []`.
- On `/search`, a name that does not exist in your namespace fails the whole request with `404 collection not found`; a metadata-store failure is a `503`. `/explain` is deliberately more forgiving here: it reports unknown names in `excluded_collections[]` with reason `not_found` and only returns `404` when *every* requested name is unknown (see [`80_explain_and_debugging.md`](80_explain_and_debugging.md)).
- Filters — including `language` (E0e) — apply across every collection in the fan-out.
- On `/search`, `graph_mode` `naive`, `local` and `global` fan out across every collection; `ppr` is single-collection only and returns `422` with `graph_mode is not supported with multi-collection fanout; use a single collection`. The MCP `search` tool answers `validation_error` with the same text before any work, and the CLI prints the server's text when it is given more than one `--collection`. `/explain` rejects any `graph_mode` combined with `collections[]` (`422`).

## HyDE query expansion (C4)

HyDE (Hypothetical Document Embeddings) improves recall for vocabulary-mismatch queries. When enabled, the server asks an LLM to write a short hypothetical answer passage, embeds that passage with the embedding model of the collection being searched (so HyDE also works on a collection pinned to its own model), and uses the resulting vector for ANN lookup instead of the raw query embedding.

> **Privacy notice**: `hyde=true` sends the raw query to the configured LLM provider (the whole of it to a cloud provider; a local model gets the part that fits its window, see [Long queries](#long-queries-and-the-model-window)). With `provider = "anthropic"` (default), `"openai"`, or `"claude_cli"`, the query leaves the host (`claude_cli` goes to Anthropic via Claude Code's login) — do not enable in air-gapped deployments. With `provider = "ollama"` or `"llama_cpp"`, the query stays on this host only while the provider's base URL (`ollama_base_url` / `llama_cpp_base_url`) points at it; a URL naming another host sends the query over the network. See `Documentation/ADRs/C4-hyde-external-llm-dependency.md`.

### Installation

HyDE needs the optional provider package. The command depends on how you installed archon-search (see [Optional extras](./10_installation.md#optional-extras)); a `uv tool` install must list every extra it uses in one command:

```bash
pip install 'archon-search[hyde]'              # Anthropic (default)
# pip install 'archon-search[ollama]'          # Ollama (local, zero-transmission)
# pip install 'archon-search[openai-provider]' # OpenAI
# uv tool install 'archon-search[hyde]'        # uv tool install (add your other extras)
```

### Configuration

Add or edit `[hyde]` in `~/.archon-search/archon-search.toml` (`HyDEConfig`, `archon_search/config.py`):

```toml
[hyde]
enabled = true
# provider = "anthropic"  # "anthropic" (default), "ollama", "openai", "claude_cli", or "llama_cpp" — G10/LLCP
model = "claude-haiku-4-5-20251001"
# ollama_base_url = "http://localhost:11434"    # only used when provider = "ollama"
# llama_cpp_base_url = "http://localhost:8080"  # only used when provider = "llama_cpp"
timeout_seconds = 10.0
max_requests_per_minute = 60
```

### Long queries and the model window

HyDE puts your query into a short prompt, so a very long query has to fit the model. A cloud provider (`anthropic`, `openai`, `claude_cli`) receives the **whole** query, however long: nothing is counted or cut (only the server's request-size limit, `[server].max_request_body_mb`, bounds it). A local provider (`ollama`, `llama_cpp`) has a context window, so the server sizes the query ahead of the call: it keeps the head of the query, cut at a word boundary, that fits the window next to the prompt and HyDE's own 200-token answer (a query is trimmed only when it is larger than what the window leaves after that answer, the prompt and the boundary allowances, so on a 4096-token window an Ollama query of up to about 3,100 estimate tokens goes whole), and sends only that to the model. The search itself still uses your full query. For Ollama set `[hyde].ollama_context_tokens` (unset assumes 4096); the server reads llama-server's window itself and counts the prompt exactly through llama-server (`/apply-template` for the chat framing and the `think` setting, then `/tokenize`). If the window leaves no room for any query text, HyDE is skipped for that call (`hyde_applied: false`, `expansion_warning: "HyDE expansion failed"`, like any other failure) and the server logs one WARNING per process that names the window. A cloud provider's own prompt limit is not checked ahead: a query beyond it is a failed call that falls back the same way (and a long prompt is billed).

### Provider matrix (G10 / LLCP)

| Provider | API key | `model` | Notes |
| --- | --- | --- | --- |
| `anthropic` (default) | `ANTHROPIC_API_KEY` | required (default `claude-haiku-4-5-20251001`) | External API. |
| `ollama` | none | required (e.g. `llama3.2`) | Local, zero-transmission; rate limit not enforced. |
| `openai` | `OPENAI_API_KEY` | required (e.g. `gpt-4o-mini`) | External API. |
| `claude_cli` | none | optional (alias or full ID; blank = Claude Code default) | Uses Claude Code's login; `claude` must be on PATH; rate limit not enforced. |
| `llama_cpp` | none | required, non-empty (llama-server does not validate it; the wizard offers your locally cached names from `llama cli -cl`, falling back to a scan of your GGUF cache directories — those entries are file paths, which only a router-mode llama-server resolves) | Local llama-server (HTTP), zero-transmission; no extra install (`httpx` is a core dep); rate limit not enforced. Use a small direct-response instruct model — reasoning models exhaust the token budget on hidden chain-of-thought and `hyde_applied` stays `false` (the first empty answer per process logs one WARNING). |

Set the provider's API key (if any) in the server environment before `archon-search start`. Run `archon-search wizard` for guided provider configuration.

### Usage

Pass `hyde: true` on any `/search`, `/search-with-context` or `/explain` request:

```bash
curl -s -X POST http://127.0.0.1:8765/search \
  -H "Authorization: Bearer $ARCHON_SEARCH_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"collection":"docs","query":"how do I remove the CLI?","hyde":true}'
```

The response sets `hyde_applied: true` when HyDE was used, or `false` on fallback. Two related fields are always present:

| Field | Meaning |
| --- | --- |
| `expansion_used` | `true` when any of `hyde_applied`, `rag_fusion_applied`, or `graph_expansion_applied` is `true`. |
| `expansion_warning` | Non-null when expansion was requested but the original query was searched instead. HyDE: `"HyDE expansion failed"` whenever `hyde=true` was not suppressed (by RAG Fusion or by a `graph_mode`, see below) and produced no hypothesis vector (see [Fallback behaviour](#fallback-behaviour)). RAG Fusion: `"RAG Fusion timed out"` when the model call timed out (`[rag_fusion].timeout_seconds`), `"RAG Fusion expansion failed"` for every other failure (provider down or erroring, key or package missing, wrong model name, rate limit, window with no room, an answer with no valid variant, a failed embedding of the variants, variants whose every search failed) — see [RAG Fusion fallback](#fallback-behaviour-1). `null` otherwise. |

### Fallback behaviour

A provider-side HyDE failure never degrades availability. It falls back without an error (`hyde_applied: false`, `expansion_warning: "HyDE expansion failed"`) when: `[hyde] enabled = false`; the required API key is absent (WARNING logged once); the provider call times out (`timeout_seconds`) or errors (the server logs one WARNING per process, without the query or the hypothesis); the model's window has no room for the query (one WARNING per process, naming the window); or the per-process rate limit is exhausted. On every HyDE surface (REST `/search`, `/search-with-context` and `/explain`, the MCP `search`, `search_with_context` and `explain` tools) the whole expansion is additionally capped at ~30 s (S582) — its own window, before the search budget starts, so a `/search` or `/search-with-context` with `hyde=true` can take ~60 s before a `504` — and on `POST /search`, `POST /search-with-context` and the MCP `search` and `search_with_context` tools it is skipped while the searched collection's embedding model is still loading, so a provider that accepts the connection but never answers can no longer hold the request open for the full `timeout_seconds` — it falls back the same way. Any `graph_mode` suppresses HyDE (no LLM call, `hyde_applied: false`, no warning): graph mode wins over HyDE, since most graph paths drop the hypothesis vector. The non-silent cases: `[hyde] enabled = true` with the provider package uninstalled makes the server refuse to start with a `ConfigError` naming the missing package (see `160_troubleshooting.md`); and an unexpected exception during HyDE generation outside the provider call (e.g. embedding the hypothesis) fails the request — REST `500` with `{"detail": "search failed"}` (`/explain`: `explain failed`), MCP `internal_error` with the same text (`search` / `search_with_context`: `search failed`, `explain`: `explain failed`) — with the cause in the server log. The rate limit is per-process: with N workers the effective call rate is up to `N × max_requests_per_minute`.

## RAG Fusion multi-query recall (C5)

RAG Fusion improves recall for multi-faceted queries. When enabled, the server asks an LLM to generate N semantic variants of the query, searches with all N+1 queries in parallel, and fuses the result sets with a second-pass Reciprocal Rank Fusion (RRF).

> **Privacy notice**: `rag_fusion=true` sends the raw query to the configured LLM provider (the whole of it to a cloud provider). Same provider trade-offs as HyDE above (`"ollama"` and `"llama_cpp"` stay on this host only while their base URL points at it; all others transmit externally). See `Documentation/ADRs/C5-rag-fusion-external-llm-dependency.md`.

### Configuration

`[rag_fusion]` mirrors `[hyde]` plus a `num_queries` knob (`RAGFusionConfig`, `archon_search/config.py`):

```toml
[rag_fusion]
enabled = true
# provider = "anthropic"  # same provider matrix as HyDE (G10)
model = "claude-haiku-4-5-20251001"
timeout_seconds = 10.0
max_requests_per_minute = 60
num_queries = 2   # LLM-generated variants (1–5); total searches = num_queries + 1
```

Installation and the provider matrix are identical to HyDE — swap the extra for `rag_fusion`, e.g. `pip install 'archon-search[rag_fusion]'`.

A long query is sized to the model's window the same way as for HyDE (see [Long queries and the model window](#long-queries-and-the-model-window)): a cloud provider gets the whole query, `ollama` and `llama_cpp` get the head that fits (the variants are generated from that head; the original query is still searched whole), and a window with no room for any query text skips RAG Fusion for that call (`rag_fusion_applied: false`, one WARNING per process).

### Usage

Pass `rag_fusion: true` on any `/search`, `/search-with-context` or `/explain` request. The response adds:

| Field | Meaning |
| --- | --- |
| `rag_fusion_applied` | `true` when at least one LLM variant was generated and fused. |
| `rag_fusion_queries_used` | Number of successful variant searches (`0..num_queries`; excludes the original query). |
| `rag_fusion_attempted` | `true` when the RAG Fusion path was entered — either the generator was called (even if it failed), or the path aborted before calling it (FTS-only collection). |

### Mutual exclusion with HyDE

`rag_fusion=true` and `hyde=true` cannot be combined. When both are set **and `[rag_fusion] enabled=true`**, RAG Fusion executes and HyDE is skipped (`hyde_applied: false`) — RAG Fusion subsumes HyDE's intent, and running both would double LLM cost for no meaningful recall gain. If `[rag_fusion] enabled=false` (the default), RAG Fusion never "wins" the exclusion — it cannot run, so a `hyde=true` request is resolved normally instead of being silently dropped.

### Fallback behaviour

Same fallback contract as HyDE (`rag_fusion_applied: false`, a fixed `expansion_warning`). `rag_fusion=true` is ignored for FTS-only collections (no vector index; the response reads `rag_fusion_attempted: true`) and while the query embedder is still cold (the search runs on the FTS leg alone and skips RAG Fusion). When the generator returns no variants — the provider is down, a key or package is missing, the call times out, the answer holds no valid variant, the model's window has no room for the query, or the per-process rate limit is exhausted — the original query is still searched normally, and the response reads `rag_fusion_applied: false`, `rag_fusion_queries_used: 0`, `rag_fusion_attempted: true` and an `expansion_warning`: `RAGFusionGenerator.generate_variants` (`rag_fusion.py`) raises a `RAGFusionFailure` carrying a typed reason (never the query, the prompt or the provider's text), and the pipeline turns it into the fixed warning. `"RAG Fusion timed out"` is the warning for a model call that timed out (`timeout_seconds`); every other failure reads `"RAG Fusion expansion failed"`, as does a failed embedding of the query or its variants and variants whose every search failed. A failed call or an answer with no valid variant also logs one WARNING per process (the query fingerprint and the failure, never the query); an exhausted rate limit logs its own WARNING at most once a minute. A generation that returns some valid variants, fewer than `num_queries`, is not a failure: those variants are used (`rag_fusion_applied: true`, no warning) and one WARNING per process notes the shortfall. `rag_fusion=true` on an FTS-only collection, or while the embedder is cold, is not a failure and sets no warning; the search then continues without fusion. The `/explain` response additionally surfaces `rag_fusion_failure_reason` (`timeout`, `rate_limited`, `no_room_for_query`, `provider_failed` or `no_variants` for a failed generation; the name of the exception class for a failed embedding of the variants; `null` when every search failed) and a per-sub-query `rag_fusion_sub_queries` breakdown.

## CLI `archon-search search`

`archon-search search` is an HTTP client of REST `POST /search` (`archon_search/cli/search.py`): the server must be running, and the command sends one request and prints the answer. It checks no value's range or meaning itself (`--top-k` must be an integer) — the server validates every option and enforces every limit (`[search].top_k_max`, `[search].max_fanout`, `graph_mode`, `scope_filter`), and the command prints the server's error text.

```bash
archon-search search "how does the router work?" --collection docs
archon-search search "retry loop" --collection docs --collection code --top-k 10 --file-type md
archon-search search "retry loop" --collection docs --json | jq '.results[].source_path'
```

| Argument / option | Meaning |
| --- | --- |
| `QUERY` | Required. The query text. |
| `--collection NAME` | Required; repeat it to search several collections. One name is sent as `collection`, several as `collections` (the fan-out of [Multi-collection search](#multi-collection-search-b3--e0e)). |
| `--top-k N` | Number of results (see principle 3). Sent in the request body only when given; the server's `422` text is printed for a value below 1 or above `[search].top_k_max`. |
| `--file-type`, `--source-path-prefix`, `--source-path-glob`, `--indexed-after`, `--indexed-before`, `--language` | The fields of [Filtering results](#filtering-results-a2--c2), sent as `filters` only when at least one is given. |
| `--include-metadata` | Ask for each result's stored `metadata`; only `--json` shows it. |
| `--hyde`, `--rag-fusion` | Flags: [HyDE](#hyde-query-expansion-c4) and [RAG Fusion](#rag-fusion-multi-query-recall-c5). |
| `--graph-mode MODE` | One of `naive`, `local`, `global`, `ppr`; the server validates the value. `ppr` with more than one `--collection` gets the server's `422` text. |
| `--scope-filter VALUE` | Exact tag or one trailing `*` prefix; the server refuses it together with `--graph-mode`. |
| `--acl-context` | Fill each result's `acl_gate`; only `--json` shows it. |
| `--json` | Print the full response instead of result lines. |
| `--api-url URL` | Server base URL; default `http://localhost:8765`. |
| `--api-key KEY` | API key; falls back to `ARCHON_SEARCH_API_KEY`, then the key file. |

Output. Without `--json`, each result is one line on stdout, in rank order: `<rank>.`, the score with four decimals, the collection, the source path and the chunk text, separated by two spaces. The text is collapsed to one line and cut at 200 characters, and control characters are replaced by spaces. An empty result prints `No results found.`. After the lines, a `Note:` line goes to stderr for an `expansion_warning` (`Note: <warning>`) and for every skipped collection (`Note: collection '<name>' skipped: <reason>`); a note does not change the exit code. With `--json`, stdout holds the complete response (`results` with their full text, every signal field, `applied_filters`, `excluded_collections`), indented and with sorted keys, and stderr gets no notes: the same information is in the JSON.

Exit codes: `0` for a `200` answer the command can read, including an empty result and notes. `1` for every failure: any answer other than `200` (stderr: `Error: <the server's message>`, with ` (retry after Ns)` appended when the answer carries a whole-second `Retry-After`, such as the `503` with `Retry-After: 30` for an embedder that is not ready; a body-less `401` prints `Error: the server rejected the API key. Check --api-key, ARCHON_SEARCH_API_KEY or the key file.`, and any other body-less error prints `Error: the server answered <status> without an error message.`), a server that cannot be reached or does not answer, a `200` body the plain output cannot read (`Error: server returned unexpected response: …`; `--json` prints a JSON-object body as it is), and no API key found. `2` for a command-line usage error, such as a missing `QUERY` or `--collection`, or a `--top-k` that is not an integer. The request timeout is 65 seconds: twice the 30 s search budget plus a 5 s margin, because a HyDE expansion runs before, and outside, the search budget.

## CLI `archon-search search-with-context`

`archon-search search-with-context` is an HTTP client of REST `POST /search-with-context` (`archon_search/cli/search_with_context.py`): the server must be running, and the command sends one request and prints each hit with its neighbour chunks. Like `archon-search search`, it checks no range itself — the server validates `--top-k` and `--context-window` and the command prints the server's error text.

```bash
archon-search search-with-context "how does the router work?" --collection docs
archon-search search-with-context "retry loop" --collection docs --context-window 2 --top-k 3 --file-type md
archon-search search-with-context "retry loop" --collection docs --json | jq '.results[] | {hit: .result.source_path, before: (.context_before | length)}'
```

| Argument / option | Meaning |
| --- | --- |
| `QUERY` | Required. The query text. |
| `--collection NAME` | Required: this command searches one collection and there is no multi-collection form (the option is not repeatable; a repeated one is not an error, the last value is used). |
| `--context-window N` | Neighbour chunks on each side of a hit; sent only when given, else the server's default of `1`. The server answers `422` for a value outside `[0, [search].context_window_max]`. |
| `--top-k N` | Number of hits (see principle 3); sent only when given. |
| `--file-type`, `--source-path-prefix`, `--source-path-glob`, `--indexed-after`, `--indexed-before`, `--language` | The fields of [Filtering results](#filtering-results-a2--c2), sent as `filters` only when at least one is given. |
| `--include-metadata` | Ask for the stored `metadata` of hits and neighbours; only `--json` shows it. |
| `--hyde`, `--rag-fusion` | Flags: [HyDE](#hyde-query-expansion-c4) and [RAG Fusion](#rag-fusion-multi-query-recall-c5). |
| `--scope-filter VALUE` | Exact tag or one trailing `*` prefix. |
| `--acl-context` | Fill each hit's `acl_gate`; only `--json` shows it. |
| `--json` | Print the full response instead of the text lines. |
| `--api-url URL` | Server base URL; default `http://localhost:8765`. |
| `--api-key KEY` | API key; falls back to `ARCHON_SEARCH_API_KEY`, then the key file. |

There is no `--graph-mode` (use `archon-search search`) and no `--collections` form.

Output. Without `--json`, each hit is one line on stdout in rank order, formatted exactly like a `search` line (`<rank>.`, the score with four decimals, the collection, the source path and the chunk text, separated by two spaces, the text collapsed to one line and cut at 200 characters), followed by its neighbours, each on its own line indented by four spaces and marked `before:` or `after:` with the neighbour's text cut the same way. The `before:` lines come first, in document order, then the `after:` lines. An empty result prints `No results found.`, and a note goes to stderr for an `expansion_warning` as for `search`. With `--json`, stdout holds the complete response (every field above, neighbours included), indented and with sorted keys, so it pipes into `jq`.

Exit codes and error output are those of `archon-search search` (see its exit codes above): `0` for a `200` answer the command can read, `1` for any other answer, an unreachable server, or a `200` body the plain output cannot read, with `Error: <the server's message>` on stderr.

## CLI `archon-search route`

`archon-search route` is an HTTP client of REST `POST /route` (`archon_search/cli/route.py`): the server must be running, and the command sends one request and prints the collection names the query routes to. Like the search commands, it checks no range itself: the server validates `--slots` and the command prints the server's error text.

```bash
archon-search route "how does the router work?"
archon-search route "how does the router work?" --slots 3
archon-search route "how does the router work?" --json | jq '.routable_names'
```

| Argument / option | Meaning |
| --- | --- |
| `QUERY` | Required. The query text. |
| `--slots N` | Number of routable collections to return; an integer, sent only when given (`--slots 0` is sent, and the server answers `400` `slots must be >= 1`). Omitted, the server uses `[routing].routing_shortlist_size`. |
| `--json` | Print the full response, `pre_context` included, instead of the name lists. |
| `--api-url URL` | Server base URL; default `http://localhost:8765`. |
| `--api-key KEY` | API key; falls back to `ARCHON_SEARCH_API_KEY`, then the key file. |

Output. Without `--json`, stdout holds `Pinned:` then each pinned name on its own line, then `Routable:` then each routable name on its own line, indented by two spaces and in the router's order; the `pre_context` block is never printed. When `pre_context` is `null`, one `Note:` line follows on stdout: `pre_context is null: few collections (3 or fewer), search them all.` when there are routable names, or `pre_context is null: no collections to search: nothing matched, nothing exists, or every collection is pinned.` when there are none. With `--json`, stdout holds the complete response, indented and with sorted keys.

Exit codes: `0` for a `200` answer the command can read, including empty lists. `1` for every other failure: any answer other than `200` (stderr: `Error: <the server's message>`; the `504` `Error: routing timed out` is followed by the line `The server may still be loading models. Run again.`; a plain-text `500` prints `Error: Internal Server Error`), a server that cannot be reached, a `200` body the plain output cannot read (`Error: server returned unexpected response: …`) and no API key found. `2` for a command-line usage error, such as a missing `QUERY` or a `--slots` that is not an integer. The request timeout is 35 seconds: the server's 30 s routing ceiling plus a 5 s margin. If the server sends nothing in that time, the command prints `No answer after 35 s. The server may still be loading models. Run again.` and exits `1`. A first call after a cold start is the usual cause; run it again once the models have loaded.

## Permission-aware snippets (`acl_context` → G15)

Set `acl_context: true` on REST `POST /search` to populate an `acl_gate` object on every result — useful for a client that renders "who can see this" alongside each snippet:

```bash
curl -s -X POST http://127.0.0.1:8765/search \
  -H "Authorization: Bearer $ARCHON_SEARCH_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"collection":"docs","query":"router","acl_context":true}'
```

Each `acl_gate` (`AclGateSchema`) carries:

| Field | Meaning |
| --- | --- |
| `allowed_principals` | The chunk's resolved ACL principal list (`null` when the chunk declares no ACL; `[]` is deny-all, which is also what a declaration that cannot be used resolves to — an invalid `_acl`, or an oversized, symlinked, non-UTF-8 or unreadable sidecar — with the reason in `warnings`). |
| `source` | `"frontmatter"`, `"sidecar"`, or `"collection_default"`; `null` when no provenance is stored (pre-G15 chunk, or a collection without the provenance columns) or the stored value is none of these. |
| `sidecar_path` | Path of the `.acl` sidecar, when `source="sidecar"` (also set when that sidecar was unusable, in which case the chunk is deny-all — see `warnings`). |
| `warnings` | Structured warnings raised while resolving the ACL (malformed value, oversized sidecar, …). |

When `acl_context` is `false` (the default), the `acl_gate` key is still present on every result, with the value `null` (`GET /openapi.json` lists the field as optional only because it defaults to `null`). `POST /explain` always populates `acl_gate` on its results regardless of this flag. `acl_context` is accepted by REST `POST /search`, by the MCP `search` tool (every result keeps an `acl_gate` key, `null` unless the flag is set) and by `archon-search search --acl-context` (shown by `--json`). `POST /search-with-context`, the MCP `search_with_context` tool and `archon-search search-with-context --acl-context` take it too: it fills `acl_gate` on each hit's `result` (`null` unless the flag is set), and a neighbour carries no `acl_gate`. ACL enforcement itself — how principals gate visibility, sidecar format, the `acl_filtered` response flag — lives in [`../SecurityGuide/03_authorization_and_acl.md`](../SecurityGuide/03_authorization_and_acl.md).

## Related documents

- [`00_index.md`](./00_index.md) — UserManual reading order.
- [`55_chunk_metadata_and_enrichment.md`](./55_chunk_metadata_and_enrichment.md) — the metadata (language, file_type, scopes) you filter on.
- [`65_graph_search.md`](./65_graph_search.md) — graph-aware retrieval (`graph_mode`: naive / local / global / ppr).
- [`70_code_graph_and_impact.md`](./70_code_graph_and_impact.md) — code def/ref graph and impact traversal.
- [`80_explain_and_debugging.md`](./80_explain_and_debugging.md) — `POST /explain` provenance and per-stage traces.
- [`85_openai_compatible_api.md`](./85_openai_compatible_api.md) — the OpenAI-compatible `/v1` shim.
- [`../Architecture/600_api_reference_or_public_interface.md`](../Architecture/600_api_reference_or_public_interface.md) — full REST + MCP + CLI reference (`GET /openapi.json` is authoritative for HTTP).
