---
id: 08-LIST
feature: List collections on one shared service (REST, MCP, CLI)
brief: 08_list_collections-brief.md
purpose: Operators, MCP agents and REST clients get the same collections with the same fields and values on every interface, each entry saying whether it can be searched and what its indexing status is.
audience: Maintainers of archon-search and the coding agents that build roadmap slice S8 without memory of this discussion.
status: done         # draft (open questions remain) → planned → in-progress → done
roles: [frontend, backend, tester]
architecture: clean
---

# 08-LIST · List collections on one shared service (REST, MCP, CLI) — Team Plan

**Story Points:** 20 — estimated 2026-12-28 with /estimate

**How to read this file**
- **Architecture approach:** Clean Architecture (default; no override skill was requested). **Layers:** Presentation · Use Cases · Interface Adapters · Entities · Frameworks & Drivers. In this repo (ADR 20): Use Cases are [services](../../../archon_search/services) plus core rules such as folder naming and [sync.py](../../../archon_search/sync.py); Interface Adapters are [server](../../../archon_search/server); Presentation is [cli](../../../archon_search/cli).
- **Deployment:** client+server. The CLI is an HTTP client of REST (**Frontend**); REST and MCP are adapters in one server process (**Backend**).
- **Contracts** are TypeSpec `.tsp` files in [tsp_contract](../../../tsp_contract); the one HTTP seam also has an emitted `openapi.yaml`.
- **Role tags** (`#frontend-role`, `#backend-role`, `#tester-role`) mark each role-owned section. IDs (`S#`, `C#`) are the traceability thread; "roadmap S8" is this slice in the [roadmap](./roadmap.md).
- **Tasks** are not in this file — task breakdown is a separate downstream step.
- **Rule:** change a contract only by team agreement.

---

## Background

The same question gets different answers. REST `GET /collections/` ([routes_collections.py](../../../archon_search/server/routes_collections.py) `list_collections`) merges configured folders with stored collections, counts live and reports a `status` that only the folder sync writes. MCP `list_collections` ([mcp.py](../../../archon_search/server/mcp.py)) returns stored collections only, with saved counts and other field names. Two configured folders with the same folder name collapse into one wrong entry, because the routes name folders differently from the sync.

---

## Goal

REST, MCP and the CLI return the same collections with the same fields and values, from one code path. Every entry says plainly whether it can be searched, and its `status` never says "not indexed" for a collection that has indexed content.

---

## Scope

### In Scope
- One `CollectionsService.list` for REST and MCP; the CLI stays an HTTP client of REST.
- One entry shape on all interfaces: `name`, `path`, `namespace`, `description`, `description_source`, `description_status`, `doc_count`, `chunk_count`, `status`, `searchable`, `active_embedding_model`, `pending_embedding_model`, `needs_reindex`, `last_indexed`, `last_described`.
- The new `searchable` field; the `indexed` status value; the same status, count and timestamp values on `GET /collections/{name}`.
- Live document and chunk counts on every interface.
- One folder name for the sync, the watcher and every route that resolves a configured folder, kept for as long as the folder stays in the config (sticky folder names).
- `collection add` (REST `POST /collections/`) names the new folder by that rule; adding or removing a folder renames no other folder.
- `POST /route` resolves pinned folders to their names by the same rule.
- REST `DELETE /collections/{name}` removes the collection's recorded sync progress, so a re-added name does not inherit it, and its sync manifest entry, so the next sync does not drop content added under that name.
- CLI `--json`; text rows with status and a mark for entries that are not searchable.
- [BREAKING.md](../../../BREAKING.md), API docs, tests, parity registry.

### Out of Scope
- MCP `get_collections_meta` / `get_collection_meta` and a REST route for all-collection metadata (roadmap S9).
- `GET /status` wording and counts (roadmap S25).
- Making direct ingests record progress.
- OpenAI shim `/v1/models` and `POST /route`: they keep listing stored collections only (only the pinned-name resolution of `POST /route` changes).
- Paging and filtering the list.

---

## Acceptance criteria
- REST `GET /collections/`, MCP `list_collections` and `collection list --json` return the same entries, the same 15 fields and the same values, sorted by `name`.
- The list holds every collection stored in the caller's namespace plus, in the default namespace only, every configured folder that no namespace has stored.
- `searchable` is true exactly when the collection is stored in the caller's namespace, the rule search uses to answer or return "not found".
- `status` is the recorded sync progress (`pending`, `in_progress`, `done`, `failed`), else `indexed` when the collection has chunks, else `not_yet_indexed`; a failed count does not turn an indexed collection into `not_yet_indexed` (one exception under Known limitations).
- `doc_count` and `chunk_count` are live for stored collections, 0 otherwise and 0 when a count fails.
- `GET /collections/{name}` reports the same values as the list entry of that name.
- Configured folders `a/docs` and `b/docs` seen for the first time together appear as `a_docs` and `b_docs` with their paths, with no `docs` entry, and the per-collection routes accept those names.
- `collection list` shows each entry's status and marks the ones that are not searchable; `--json` prints the REST body; an empty server prints "No collections found."
- A configured folder keeps the name it first got while it stays in the config: a restart, a sync, `collection add` and `DELETE` of another folder do not change it, and an upgrade keeps the names in the sync manifest.
- `collection add` saves a new folder under its folder name, or under a longer one when another configured folder holds that name (`b/docs` beside `a/docs` is saved as `b_docs`; `a/docs` stays `docs`). It refuses with `409` "collection name already registered" when that name is stored and with `409` "the folder's collection name is not valid or is longer than 64 characters" when it cannot be stored; config and store stay unchanged.
- REST `DELETE` of one of two same-named folders leaves the other's name and documents, with no sync needed.
- `POST /route` pins a configured folder under its clash-resolved name.
- REST `DELETE /collections/{name}` clears the recorded progress once the removal succeeded.
- After a REST `DELETE`, content added under the deleted name survives the next sync, also when the `DELETE` ran during a sync.
- A metadata read failure answers `503` `metadata_store_error` on `GET /collections/` and `GET /collections/{name}`.

---

## What does NOT change
- Who sees what: a non-default namespace never sees configured-only folders; a configured folder stored by any namespace is not listed as configured-only; no admin key is needed.
- No store schema, metadata column, `keys.json` or config change, and no migration step (one new data file, `folder_names.json`, seeded from the sync manifest).
- How the sync ingests and resumes collections, and how ingest records progress. Its drop rule is the same, but `DELETE` now takes the name off the sync manifest, so the sync no longer drops content added under a deleted name. How it names folders does change: recorded names come first, it skips a write under a name its folder no longer has, and its last manifest write keeps no such name.
- MCP collection tools other than `list_collections` keep their shape (`embedding_model` stays on them until roadmap S9).
- `GET /status` wording and counts (its path resolution changes for clashing folders), `GET /indexing-state`, `/v1/models`, the set of collections `POST /route` considers (pinned-name resolution changes for clashing folders), the `collection info` format (its `last_indexed`, `doc_count` and `chunk_count` values change).
- Tool count and route set.

---

## Known limitations / accepted trade-offs
- Two store counts per stored collection on every list; the document count reads every chunk's `doc_id`, so MCP `list_collections` goes from a metadata read to table scans (brief Key Decisions, "Live counts everywhere"). No paging, no latency budget.
- The first-ingest `last_indexed` stamp is skipped when the collection lock times out ([store.py](../../../archon_search/store.py) `touch_last_indexed`), so a failed count can then still show an indexed collection as `not_yet_indexed`.
- A direct ingest records no progress: `indexed` can mean "still ingesting"; `jobs list` shows the job.
- A folder keeps a longer name such as `b_docs` also when it is the only `docs` folder left.
- A folder removed from the config and added back after a restart gets a freshly derived name, unless the sync manifest still holds the old one.
- The filesystem watcher keeps the names it took at startup: changes in a folder re-added under another name are ignored until a restart (`POST /sync` still picks them up).
- Replacing `a/docs` with `b/docs` by a config edit can give `b/docs` the same name; the sync then treats the stored collection as its own, as today.
- A lost or unwritable name record fails nothing: names are then derived again from the sync manifest and the config, so a longer name such as `b_docs` kept by the only `docs` folder can be lost.
- With name clashes, `collection add` can answer `409` where today it succeeds.
- The `ingest` default name ([ingest.py](../../../archon_search/cli/ingest.py)) still uses the folder name only: it names a new collection, it does not resolve a configured folder.
- Recorded progress is keyed by name only; an import with `force_overwrite` keeps it.
- A clash-resolved name longer than 64 characters cannot be stored; it lists as not searchable, and `collection add` answers `409` for it.
- `collection info` does not print `status` or `searchable`.

---

## Approach & architecture

The list moves into one service in the Use Cases layer; REST and MCP become adapters that render its result into one wire model. The status and count rule and the folder-naming rule each get one home, used by the list and by the code that already depends on them. Folder names are recorded in a new file, `<db_path>/folder_names.json`, so they stay put when the config changes.

### Architecture

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  CLI["cli collection list *(mod)*"]
  REST["REST list_collections *(mod)*"]
  MCP["MCP list_collections *(mod)*"]
  DET["REST detail builder *(mod)*"]
  OTHER["per-collection routes, add, /status, update_collection *(mod)*"]
  ROUTE["route_service pinned names *(mod)*"]
  SYNC["sync and watcher: build_desired, write check *(mod)*"]
  APP["server/app.py *(mod)*"]
  SVC["CollectionsService + status rule + entry builder *(new)*"]
  PATHS["sync.py naming and name record *(new)*"]
  REC[("folder_names.json *(new)*")]
  MAN[("sync_manifest.json")]
  OLD["_all_collection_paths *(rm)*"]
  SUM["schemas.CollectionSummary *(mod)*"]
  MSCH["CollectionListItemSchema *(rm)*"]
  ST["SearchStore"]
  IS["IndexingStateStore"]
  CFG["SearchConfig"]
  DL["DescriptionLifecycle"]

  CLI --> REST
  REST --> SVC
  MCP --> SVC
  DET --> SVC
  REST --> SUM
  MCP --> SUM
  DET --> SUM
  REST -.-> OLD
  MCP -.-> MSCH
  SVC --> ST
  SVC --> IS
  SVC --> CFG
  SVC --> DL
  SVC --> PATHS
  DET --> PATHS
  OTHER --> PATHS
  OTHER --> IS
  ROUTE --> PATHS
  SYNC --> PATHS
  APP --> PATHS
  APP --> SYNC
  PATHS --> CFG
  PATHS --> REC
  PATHS --> MAN
  APP --> MCP
  APP --> IS

  class SVC,PATHS,REC newNode;
  class CLI,REST,MCP,DET,OTHER,ROUTE,SYNC,APP,SUM modNode;
  class OLD,MSCH rmNode;
```

| Component | Change | Why |
|-----------|--------|-----|
| `CollectionsService` in `services/collections_service.py` | new | The one list implementation, the one entry builder, the one membership predicate and the public status and count rule |
| Factory in `services/container.py` | modified | Builds the service (factories only) |
| `configured_collection_paths` and the name record in `sync.py` | new | Names configured folders, beside the clash rule and the manifest helpers |
| `SearchCollectionSync.build_desired` | modified | Uses the same naming function, so the sync and watcher read recorded names |
| `SearchCollectionSync._is_configured`, `app._sync_watched_collection` | modified | Skip a write unless the live config still maps that name to that path |
| `_all_collection_paths` | removed | Clash-unaware copy of the naming rule |
| `CollectionSummary` | modified | The one wire entry for REST, MCP and `--json` |
| `CollectionListItemSchema` | removed | MCP returns REST's model |
| REST `list_collections`, MCP `list_collections` | modified | Thin adapters over the service |
| REST detail builder | modified | Takes the shared fields from the service's entry builder and adds only the detail fields |
| `route_service.py` pinned names | modified | Resolves pinned folders by the naming helper |
| Per-collection routes, `/status`, MCP `update_collection` | modified | Use the new naming helper; `DELETE` also removes recorded progress, the folder's recorded name and the sync manifest entry |
| REST `add_collection` | modified | Names and records the new folder; refuses a name that is stored or invalid |
| `server/app.py` | modified | Records folder names at startup; passes the indexing state store to the MCP app |
| `install/installer.py` bootstrap sync | modified | Records folder names before it syncs the pinned paths |
| `cli collection list` | modified | `--json`, status, not-searchable mark |

**Layer map (and role mapping)**

| Layer | Role | Components |
|-------|------|-----------|
| Presentation | **Frontend** (CLI) | [cli/collection.py](../../../archon_search/cli/collection.py) `list_cmd` |
| Use Cases | Backend | `CollectionsService`, entry builder and status rule (new `collections_service.py` in [services](../../../archon_search/services)), [container.py](../../../archon_search/services/container.py) factory, [route_service.py](../../../archon_search/services/route_service.py), [sync.py](../../../archon_search/sync.py) naming, name record, `build_desired` and write check |
| Interface Adapters | Backend | [routes_collections.py](../../../archon_search/server/routes_collections.py), [routes_status.py](../../../archon_search/server/routes_status.py), [mcp.py](../../../archon_search/server/mcp.py), [schemas.py](../../../archon_search/server/schemas.py), [mcp_schemas.py](../../../archon_search/server/mcp_schemas.py) |
| Entities | Backend | `CollectionMeta` in [collection_meta.py](../../../archon_search/collection_meta.py), `IndexingStatus` in [progress.py](../../../archon_search/progress.py) (both unchanged) |
| Frameworks & Drivers | Backend | [store.py](../../../archon_search/store.py), [progress.py](../../../archon_search/progress.py) `IndexingStateStore`, [config.py](../../../archon_search/config.py), [app.py](../../../archon_search/server/app.py), [installer.py](../../../archon_search/install/installer.py) |

**What changes**
- `CollectionsService.list(caller)` reads all metadata rows once and the indexing state once, unites the caller's stored collections with the configured folders, counts the stored ones and sorts by name. It takes no command object: the listing has no inputs.
- One function in the service module builds the shared fields of an entry, for the list and for `GET /collections/{name}`; the detail builder only adds its extra fields. ACL counts are 0 for an entry that is not stored.
- Stored entries are keyed by the caller's namespace (today a same-named row of another namespace can win).
- One membership predicate in the service module decides what a namespace sees, for the list and for the detail/`DELETE` check (`_visible_meta_or_404`).
- MCP gains the indexing state: `create_mcp_http_app` already receives `config`, so [app.py](../../../archon_search/server/app.py) only adds `state_store` to `create_mcp_http_app` / `create_app`; the service is built on the first call and tolerates a missing config or state store.
- `searchable`, `pending_embedding_model`, `last_indexed`, `last_described` join `CollectionSummary`; `CollectionDetail` inherits all of them.
- The two allowlisted imports of the collections route (from `mcp.py` and `routes_status.py`) disappear from [test_layer_import_boundary.py](../../../tests/test_layer_import_boundary.py).
- **Name assignment** (read-only, no cache), for each configured path, deduplicated by resolved path: its recorded name; else the name `sync_manifest.json` holds for it (the upgrade seed; the legacy `archon-history` key is skipped, and the first entry in file order wins); else the clash rule over all the paths, lengthened (more path components, then a hash) until no other path holds the name. Recorded names are taken first, then manifest names, then derived ones; a recorded or manifest name another path already holds is skipped.
- **Three writes** of the record, each an `atomic_write_json` after `ensure_private_dir`: (1) `remember_folder_names` records the name of every configured path and drops the paths the config no longer holds; the server lifespan calls it before the watcher's `build_desired` and before the startup sync is spawned, and the install wizard's bootstrap sync ([installer.py](../../../archon_search/install/installer.py)) calls it first too, since it syncs only the pinned paths. (2) `add_collection` first records the names of all current config paths, without pruning, then computes the new name and records it with the config append; its rollback forgets the new path only. (3) `DELETE` forgets the path on every exit that leaves the config entry removed (success, and the `500` after the table was dropped), only if the config no longer holds it; the same condition removes the name's `sync_manifest.json` entry (best-effort), so a later lost record cannot give the name back to the deleted folder. Nothing else prunes, so a rolled-back `DELETE` keeps its name. A failed write is logged at WARNING and never fails the operation; a non-object, missing, unreadable or corrupt file reads as empty.
- `add_collection` takes the collection name from the naming rule, not from `path_to_collection_name`; the stub row, lock, job and rollback use that name. It takes the collection lock before the stub write (the one it pre-acquires for the ingest task), writes the stub with `update_collection_meta(..., _locked_by_caller=True)` (the lock is not reentrant; every early return releases it) and re-reads the stored names under it: a name an ingest stored meanwhile gives `409` "collection name already registered" and rolls back only the config entry and the record. Before the stub write it removes (best-effort) any recorded progress for that name, so a folder dropped by a config edit before it was stored leaves no stale `failed`.
- The sync's `_is_configured` and the watcher's `_sync_watched_collection` test the name too: they write only while `configured_collection_paths` over the live config maps their name to their path (`_is_configured` stays true without a config reader). A run holding a name from before a `DELETE` and re-add then writes nothing under it, and the sync's last manifest write keeps no name that no longer maps to its path, so a `DELETE` made during a sync is not undone.

**Key decisions**
- **One entry, REST names** (brief): `embedding_model` becomes `active_embedding_model`; `description` is `""` when absent (REST today; MCP today sends null); `active_embedding_model` falls back to the configured model.
- **Show never-indexed configured folders everywhere; sorted by `name`** in code-point order (brief).
- **`status` is a closed set:** the contracts and OpenAPI use the C3 `CollectionStatus` enum, `CollectionSummary` a `Literal`.
- **Timestamps** are `datetime.isoformat()` of the metadata row's value (`+00:00`); MCP today serialises the datetime itself (`Z`).
- **Names that cannot be stored** (invalid, or over 64 characters) count as not stored on the detail and `DELETE`: no store call is made with them (today `GET` and `DELETE` answer an unhandled `500`, from the `ValueError` in `_visible_meta_or_404`).
- **`searchable` = a metadata row in the caller's namespace** (brief), the same test as `lookup_collection` in [service_steps.py](../../../archon_search/services/service_steps.py).
- **Count failure:** the failed count shows 0; for `status` only, the collection has content if the saved `chunk_count` is above 0 **or** `last_indexed` is set. The saved count alone is not enough: after the first ingest into a `collection add` stub it stays 0 until the centroid recompute ([store.py](../../../archon_search/store.py) `_do_update_meta_on_add`), while `finalize_collection_change` in [pipeline.py](../../../archon_search/pipeline.py) stamps `last_indexed` first.
- **List and detail agree:** both use one rule, and store counts are taken only for stored collections (today the detail also counts the leftover table of an unstored configured folder, the list reports 0).
- **`last_indexed` comes from the metadata row**, on the list and the detail: it is stamped by every path that changes documents, while the sync's `completed_at` is empty for a direct ingest. `completed_at` stays on `GET /indexing-state`.
- **Sticky folder names** (owner decision): `configured_collection_paths(config)` = the assignment above over `pinned_collections + collections`, and `SearchCollectionSync.build_desired` is the same function over its argument with the store's `db_path`. The naming and record functions live in `sync.py`, beside the clash rule and the manifest helpers. The sync manifest alone cannot hold the names: it lacks folders that never synced or failed, and the sync's step 9 drops entries.
- **`collection add` uses the same rule** (owner decision): the name is assigned as for `pinned_collections + collections` with the new path appended to `collections`, so no other folder changes its name. It answers, before writing the config, `409` "the folder's collection name is not valid or is longer than 64 characters" when the name cannot be stored, else `409` "collection name already registered" when it is stored in any namespace.
- **No add lock:** after the metadata read, the path dedup check, the recording of the current names, the name assignment, the stored-name check, the config append and save, and the name record run with no `await` between them. A concurrent add therefore sees the earlier one in the config and the record. Today's dedup check runs before an `await`, so it is repeated in this block.
- **`DELETE` removes recorded progress** (best-effort) only after the drop and the metadata delete succeeded; for a config-only collection, after the config save. This also fixes a bug that exists today: recorded progress already wins in REST ([routes_collections.py](../../../archon_search/server/routes_collections.py) `_collection_status`), so a re-added name shows the old `done` or `failed`.
- **A metadata read failure** is the existing `METADATA_STORE_ERROR` on every interface, `GET /collections/{name}` included (REST `503` instead of an unhandled `500`; MCP code `metadata_store_error`). No new error kind.
- **MCP returns REST's model** (ADR 20 pattern) through one render in [schemas.py](../../../archon_search/server/schemas.py); the other collection tools keep their own base schema. MCP callers now see `path` and `namespace` (brief: any REST key already sees paths).
- **No new smoke test:** in-process e2e proves the three-interface equality; the existing `collection list` smoke assertions must stay green.

### Actors & Use Cases

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;
  classDef rmNode fill:#f4a4a4;

  OP["Operator"]
  AG["MCP agent"]
  RC["REST client"]
  UC1(["List collections via CLI *(mod)*"])
  UC2(["List as JSON via CLI *(new)*"])
  UC3(["List collections via MCP *(mod)*"])
  UC4(["List collections via REST *(mod)*"])
  UC5(["See never-indexed configured folders *(mod)*"])
  UC6(["See whether a collection is searchable *(new)*"])
  UC7(["View collection detail *(mod)*"])
  UC8(["Search a collection"])
  UC9(["Add a collection *(mod)*"])

  OP --> UC1
  OP --> UC2
  OP --> UC5
  OP --> UC9
  AG --> UC3
  AG --> UC6
  AG --> UC8
  RC --> UC4
  RC --> UC7

  class UC2,UC6 newNode;
  class UC1,UC3,UC4,UC5,UC7,UC9 modNode;
```

### Flows

#### User Flow

```mermaid
flowchart TD
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;

  A["List collections"]
  B["Read searchable and status *(new)*"]
  C{"searchable?"}
  D["Search the collection"]
  E["Check the path *(new)*"]
  F["Run a sync or read the logs"]

  A --> B
  B --> C
  C -- yes --> D
  C -- no --> E
  E --> F

  class B,E newNode;
```

#### Data Flow

```mermaid
flowchart LR
  classDef newNode fill:#a8d5a2;
  classDef modNode fill:#f9e4a1;

  CLI["cli collection list *(mod)*"]
  AD["REST and MCP adapters *(mod)*"]
  SVC["CollectionsService *(new)*"]
  CFG["configured folders"]
  META["metadata rows"]
  CNT["chunk tables"]
  ST["indexing state"]
  ADD["REST add_collection *(mod)*"]

  CFG -- "configured folders" --> ADD
  META -- "stored names" --> ADD
  NAMES["name record"]
  NAMES -- "held names" --> ADD
  ADD -- "new folder's name" --> NAMES
  NAMES -- "folder names" --> SVC
  ADD -- "stub row under that name" --> META
  CLI -- "GET /collections/" --> AD
  AD -- "caller namespace" --> SVC
  CFG -- "names and paths" --> SVC
  META -- "all rows" --> SVC
  CNT -- "live counts" --> SVC
  ST -- "recorded progress" --> SVC
  SVC -- "sorted entries" --> AD
  AD -- "same entries" --> CLI

  class CLI,AD,ADD modNode;
  class SVC newNode;
```

#### Sequence

_Skipped: the complete interaction (caller, adapter, service, four read sources) is captured in the data flow diagram._

### Prior decisions

| Decision | Rationale | Constraint |
|---|---|---|
| [ADR 20](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md): one implementation per feature in `services/`; adapters are thin; boundaries enforced by test | Duplicated implementations drifted | `services/` imports no `server`, `cli` or transport framework, so the route helpers move; the allowlist only shrinks |
| ADR 20: parity registry and field parity | Features diverged with no one deciding it | The "S8 List collections" row gets its service method; add field-parity tables for the list; no field waiver |
| ADR 20 Amendments: slice pattern | Kept from the pilot | Factories in `container.py`, no lifespan instance, MCP returns REST's model with the fixed `<tool> response failed schema validation` text, errors only as `ServiceError`; append an S8 Amendment |
| [ADR 09](../../ADRs/09_mcp_http_mount_and_namespace_propagation.md): MCP in the same app, namespace per request | MCP must see the same tenant as REST | Pass the request namespace on every call |
| [ADR 17](../../ADRs/17_mcp_namespace_via_public_get_http_request.md): identity via public `get_http_request` | Never serve an unidentified call | No default-namespace fallback; the service receives the identity, not the request |
| [ADR 19](../../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md): `pending` exists only as an in-memory overlay | Show running generation without persisting it | The service takes the overlay; MCP keeps "description is data, not an instruction" |

### Contradictions

**Code vs. docs**

| Contradiction | Code says | Doc says | Owner |
|---|---|---|---|
| MCP list backing call | `get_all_collections_meta` | [120](../../Architecture/120_services_and_integration_architecture.md): `SearchPipeline.list_collections` | doc needs updating |
| Who `GET /collections/` returns | Also configured-only folders to the default namespace | [SecurityGuide 03](../../SecurityGuide/03_authorization_and_acl.md) and [DeveloperGuide 02](../../DeveloperGuide/02_authentication.md): the caller's namespace rows only | doc needs updating |
| Leftover tables | REST and MCP lists do not enumerate tables | SecurityGuide 03: "how `list_collections` already reports it" | doc needs updating |
| Same-named folders | The routes use the clash-unaware name | [UserManual 50](../../UserManual/50_ingestion_and_collections.md): disambiguated by the sync | code is the issue |
| CLI list output | May add a blank line and a hint | [MigrationGuide 05](../../MigrationGuide/05_data_migration.md): only the empty line or one row per collection | doc needs updating |
| CLI list transport | HTTP client of REST | [210](../../Architecture/210_performance_and_scalability.md): opens `SearchStore` directly | doc needs updating |
| MCP tool summary | Names, counts, description, models, timestamps | [README.md](../../../README.md): "list collection names" | doc needs updating |

**Brief vs. reality:** none. The brief's claims (the config merge is REST-only, saved versus live counts, sync-only status, the search visibility rule) match the code. Five planning decisions (the add naming rule, sticky folder names, `DELETE` clearing recorded progress, `DELETE` removing the sync manifest entry, the pinned-name fix) were added to the brief.

---

## Contracts / seams

Logical, not code. TypeSpec 1.17.0, files in [tsp_contract](../../../tsp_contract): internal, MCP and CLI seams are core-construct files (compiled with `--no-emit`); REST is a TypeSpec HTTP service with an emitted OpenAPI file (the regenerate note is in its `.tsp` header).

**C1 — List service**  *(Interface Adapters ↔ Use Cases)* — [08_list_collections-c1-collections-service.tsp](../../../tsp_contract/08_list_collections-c1-collections-service.tsp)
`CollectionsService.list(caller)` returns the entries already merged, filtered and sorted, or raises the metadata-store error. Adapters add no membership, count or status logic. The same module's entry builder serves the REST detail.

**C2 — Collection entry**  *(wire shape of every interface)* — [08_list_collections-c2-collection-entry.tsp](../../../tsp_contract/08_list_collections-c2-collection-entry.tsp)
The 15 fields, their null and empty values, and the meaning of `searchable`.

**C3 — Counts and status rule**  *(Use Cases; list service and REST detail)* — [08_list_collections-c3-status-and-count-rule.tsp](../../../tsp_contract/08_list_collections-c3-status-and-count-rule.tsp)
Public in `services/collections_service.py`. Counts only for stored collections; the fallback on a failed count; recorded progress, else `indexed`, else `not_yet_indexed`.

**C4 — Configured folder names**  *(Use Cases; every caller of the old route helper, `collection add`, `POST /route` pinned names, `build_desired`, startup recording)* — [08_list_collections-c4-configured-collection-paths.tsp](../../../tsp_contract/08_list_collections-c4-configured-collection-paths.tsp)
Config lists and `db_path` in, `{name: resolved path}` out, recorded names first; the name an added folder gets, or one of two refusals; and the writes of the name record.

**C5 — REST list, detail and add**  *(client ↔ server)* — [08_list_collections-c5-rest-collections.tsp](../../../tsp_contract/08_list_collections-c5-rest-collections.tsp), [08_list_collections-c5-rest-collections.openapi.yaml](../../../tsp_contract/08_list_collections-c5-rest-collections.openapi.yaml)
`GET /collections/` returns C2 entries (`200`, `401`, `503`); `GET /collections/{name}` is a C2 entry plus the detail fields (`200`, `401`, `404`, `503`); `POST /collections/` names the job's collection by C4 (`202`, `409` with a text per refusal; its other answers are unchanged).

**C6 — MCP `list_collections`**  *(client ↔ server over MCP)* — [08_list_collections-c6-mcp-list-collections-tool.tsp](../../../tsp_contract/08_list_collections-c6-mcp-list-collections-tool.tsp)
No parameters; C2 entries or a coded error.

**C7 — CLI `collection list`**  *(Presentation ↔ REST)* — [08_list_collections-c7-cli-collection-list.tsp](../../../tsp_contract/08_list_collections-c7-cli-collection-list.tsp)
`--json` is the REST body; text rows carry status, and the not-searchable mark with the path; exit codes and texts.

---

## Data

No schema change and no migration step. The list reads these; `path`, `status`, `searchable` and the live counts are derived at read time. The one new file, `<db_path>/folder_names.json` (`{resolved path: name}`), gives the configured folders their names.

```mermaid
erDiagram
  meta["_archon_collection_meta"] {
    string name
    string namespace
    int doc_count
    int chunk_count
    datetime last_indexed
    datetime last_described
    string active_embedding_model
  }
  chunks["chunk table per collection"] {
    string doc_id
    string chunk_id
  }
  state["indexing state file"] {
    string name
    string status
    string completed_at
  }

  meta ||--o| chunks : "names"
  meta |o--o| state : "keyed by name"
```

**Migration notes**
- None. `indexed` is a wire value only and is never written to the indexing state (its reader turns unknown values into `pending`).

**Entity model changes**
- None.

---

## Scenarios #tester-role

| id | Scenario (Given / When / Then) |
|----|--------------------------------|
| **S1** | **Given** stored and configured collections · **When** the caller lists through REST, MCP and `collection list --json` · **Then** all three hold the same entries, fields and values, sorted by name |
| **S2** | **Given** a configured folder with a wrong path · **When** listed, then searched · **Then** `searchable` false, counts 0, empty description, `not_yet_indexed` on every interface; the search answers "not found" |
| **S3** | **Given** a configured folder the sync has ingested · **When** listed · **Then** `searchable` true, `done`, its path and live counts |
| **S4** | **Given** a collection made by direct ingest only · **When** listed · **Then** `indexed`, empty path, `searchable` true, `last_indexed` set; search returns results |
| **S5** | **Given** `collection add` whose ingest has not finished · **When** listed and searched · **Then** `searchable` true, 0 chunks, `not_yet_indexed`; search returns no results, not "not found" |
| **S6** | **Given** a stored collection with no documents · **When** listed · **Then** `searchable` true, 0 chunks, the recorded progress or `not_yet_indexed` |
| **S7** | **Given** recorded progress `pending`, `in_progress`, `done` or `failed` · **When** listed · **Then** that value shows, and a stored collection stays `searchable` with `failed` or `in_progress` |
| **S8** | **Given** documents deleted or expired · **When** listed · **Then** all three interfaces show the new live counts |
| **S9** | **Given** an indexed collection whose chunk or document count fails · **When** listed or viewed · **Then** the answer succeeds, the failed count is 0 and the status is not `not_yet_indexed`, also right after the first ingest of an added collection (unless the `last_indexed` stamp was skipped, see Known limitations) |
| **S10** | **Given** a missing, corrupt or unreadable indexing state · **When** listed · **Then** status comes from the content (`indexed` or `not_yet_indexed`), with no error |
| **S11** | **Given** a non-default namespace · **When** it lists on any interface · **Then** only its own stored collections, never configured-only folders |
| **S12** | **Given** a configured folder whose name another namespace has stored · **When** the default namespace lists · **Then** it is absent |
| **S13** | **Given** configured folders `a/docs` and `b/docs` · **When** synced and listed · **Then** `a_docs` and `b_docs` with their paths, both searchable, no `docs` |
| **S14** | **Given** the S13 setup · **When** detail, delete, `update_collection` and `/status` run · **Then** `a_docs` resolves to its folder and `docs` is unknown |
| **S15** | **Given** any listed collection, also a configured-only one with a leftover table · **When** `GET /collections/{name}` · **Then** `status`, `searchable`, counts, path, namespace and both timestamps equal the list entry, and an unstored one has ACL counts 0 |
| **S16** | **Given** a collection with recorded `done` or `failed` · **When** it is deleted by REST and the same name is added or ingested again · **Then** the old progress does not show, and the next sync keeps the new content |
| **S17** | **Given** no collections · **When** listed · **Then** `[]` on REST, MCP and `--json`; the text output says "No collections found." |
| **S18** | **Given** searchable and unsearchable entries · **When** `collection list` · **Then** every row shows status, unsearchable rows are marked and show the path, and the hint names path, sync and logs; control characters in server strings do not break rows |
| **S19** | **Given** a rejected key, an unreachable server, a non-200 or a malformed body · **When** `collection list`, with or without `--json` · **Then** a message on stderr and exit 1 |
| **S20** | **Given** the metadata read fails · **When** listed, or one collection is viewed · **Then** REST `503` with code `metadata_store_error` on both, MCP list the same code, CLI exit 1; never a partial list |
| **S21** | **Given** a restart of the server · **When** listed again · **Then** same order, and the same status for every entry no sync touches (the startup sync resets a stale `in_progress` to `pending`) |
| **S22** | **Given** no valid key · **When** REST or MCP is called · **Then** `401`, nothing listed |
| **S23** | **Given** a description that is absent, pending or failed · **When** listed · **Then** REST and MCP show the same `description` (`""` when absent), source and status |
| **S24** | **Given** one folder written two ways (`~` and absolute) or listed in both config lists · **When** listed · **Then** one entry |
| **S25** | **Given** many collections · **When** listed once · **Then** the indexing state is read once and the store counts only stored collections |
| **S26** | **Given** `a/docs` configured and never stored · **When** `b/docs` is added · **Then** `b_docs` is stored and searchable with its path and `a/docs` stays configured-only as `docs`, also after a restart and sync |
| **S27** | **Given** `a/docs` stored as `docs` · **When** `b/docs` is added · **Then** `202` with `b_docs`; a later sync leaves `docs` untouched |
| **S28** | **Given** a same-named pair `a_docs`, `b_docs`, with documents ingested directly into `b_docs` · **When** `a_docs` is deleted by REST · **Then** `b_docs` keeps its name and documents with no sync, and a restart and sync change nothing |
| **S29** | **Given** the new folder's derived name is stored by another namespace · **When** added · **Then** `409` "collection name already registered"; config and store unchanged |
| **S30** | **Given** concurrent adds · **When** they are `a/docs` and `b/docs` · **Then** both are accepted with distinct names; when they are the same path twice · **Then** one is refused |
| **S31** | **Given** the pair `a_docs`, `b_docs` · **When** `a/docs` is removed by a config edit while the server is stopped · **Then** after the restart `b_docs` keeps its name and the sync drops the sync-managed `a_docs` |
| **S32** | **Given** an upgrade with a sync manifest and no name record, one manifest name differing from today's derivation · **When** the server starts and syncs · **Then** every manifest name is kept, except one another path already holds |
| **S33** | **Given** `a/docs` pinned and `b/docs` configured, both stored · **When** `POST /route` runs · **Then** `a_docs` is pinned |
| **S34** | **Given** a name that is invalid or over 64 characters (a clash-resolved configured folder, or any requested one) · **When** detail or `DELETE`, or an `add` that derives it · **Then** no store call with it and no `500`: a configured one answers like any unstored entry, another is `404`, and `add` answers `409` "the folder's collection name is not valid or is longer than 64 characters" before writing the config |
| **S35** | **Given** recorded `failed` left by a folder removed from the config before it was stored · **When** a folder of that name is added · **Then** the old progress does not show |
| **S36** | **Given** a missing or corrupt name record · **When** names are read · **Then** they come from the sync manifest, else are derived, with no error |
| **S37** | **Given** the name record lost while the server runs and `a/docs` stored as `docs`, not in the sync manifest · **When** `b/docs` is added · **Then** `202` with `b_docs`, and `a/docs` stays `docs` |
| **S38** | **Given** a sync or watcher holding a folder's old name, the folder deleted by REST and re-added under another name · **When** it reaches that folder · **Then** it writes nothing under the old name |

---

## Frontend — Presentation (CLI) #frontend-role

**Scope:** `collection list` only, per C7: `--json`, the new row fields, the mark, the reworded hint, the shared CLI helpers (send, shape check, printable cleaning). The JSON printer's type hint in [_helpers.py](../../../archon_search/cli/_helpers.py) widens to accept the array. The CLI imports nothing from `services/` or `server/`. Writes its unit and integration tests.
**Owns layer:** Presentation.

**Done when**
- [x] `--json` prints the REST array unchanged in content; exit codes match text mode — S1, S17, S19
- [x] Every row keeps `<name>  docs=N  chunks=N` and appends the status; unsearchable rows are marked and show the path — S18
- [x] The hint also says to check the folder path and run a sync; the empty text is unchanged — S17, S18
- [x] Existing tests in [test_cli_collection.py](../../../tests/test_cli_collection.py) and [test_collection_list_info_210.py](../../../tests/cli/test_collection_list_info_210.py) stay green; `describe --all` still works on the name-sorted list — S18, S19

---

## Backend — Entities · Use Cases · Adapters · Frameworks (Python) #backend-role

**Scope:** the service, the status and count rule, the naming functions and name record, the sync and watcher write check, startup recording, the add route's naming, the `POST /route` pinned names, the REST and MCP adapters, the wire model, app wiring, guards and contract snapshots. Writes both unit and integration tests for its tasks.
**Owns layers:** Entities, Use Cases, Interface Adapters, Frameworks & Drivers.

**Done when**
- [x] REST and MCP `list_collections` only build the caller identity, call `CollectionsService.list` and render; [test_adapter_thinness.py](../../../tests/test_adapter_thinness.py) covers both — S1, S11, S12, S20, S22
- [x] MCP is wired with the indexing state store and returns REST's model; `CollectionListItemSchema` is deleted; the other collection tools are unchanged — S1, S23
- [x] Membership, `searchable`, sorting and namespace rules hold — S2–S5, S11, S12, S17, S21, S24
- [x] The count and status rule serves list and detail, including the failure fallback and the missing-state case — S6–S10, S15, S25
- [x] One entry builder in `collections_service.py` serves list and detail; the detail maps a metadata read failure to `503`; neither it nor `DELETE` makes a store call with an invalid name — S15, S20, S34
- [x] `_all_collection_paths` is gone and every former caller uses `configured_collection_paths`; the two allowlist entries are deleted — S13, S14, S24
- [x] `configured_collection_paths` assigns names as specified, `build_desired` uses it, and the server lifespan and the installer's bootstrap sync record them — S26–S28, S31, S32, S36
- [x] `POST /route` pinned names use `configured_collection_paths` — S33
- [x] The sync and watcher write check requires the live config to map the name to the path — S38
- [x] List and detail/`DELETE` visibility use the one membership predicate of `collections_service.py` — S11, S12
- [x] REST `DELETE` removes recorded progress after the removal succeeded, and the folder's recorded name and sync manifest entry whenever the config entry stays removed — S16, S28
- [x] `POST /collections/` saves and records the new folder under the C4 name, clears that name's recorded progress, refuses with the C4 `409` texts before the config write, records the current names before computing the new one, has no `await` between the dedup check and the name record, re-reads the stored names under the collection lock before the stub write, and forgets the new record on rollback — S26, S27, S29, S30, S34, S35, S37
- [x] The "S8 List collections" row in [registry.py](../../../tests/parity/registry.py) names `CollectionsService.list` (pinned in [test_parity.py](../../../tests/parity/test_parity.py)); response field parity is added to [field_registry.py](../../../tests/parity/field_registry.py) and [field_parity.py](../../../tests/parity/field_parity.py)
- [x] [openapi.json](../../../openapi.json), [the contract snapshot](../../../tests/contract/openapi_snapshot.json) and [the server snapshot](../../../tests/server/openapi_snapshot.json) are regenerated
- [x] Tests that pin changed behaviour are updated, not re-pinned: the MCP rename tests in [test_mcp.py](../../../tests/test_mcp.py), [test_mcp_schema_contract.py](../../../tests/integration/test_mcp_schema_contract.py) and [test_mcp_schemas.py](../../../tests/test_mcp_schemas.py); the basename-clash test in [test_routes_status.py](../../../tests/test_routes_status.py); the `CollectionListItemSchema` imports and cases in [test_no_internal_error_leak_mcp.py](../../../tests/server/test_no_internal_error_leak_mcp.py) and [test_be26_description_read_exposure.py](../../../tests/test_be26_description_read_exposure.py); the two `list_collections` namespace tests in [test_mcp_namespace_propagation_be5.py](../../../tests/server/test_mcp_namespace_propagation_be5.py) (they assert the pipeline call); the `list_collections` store-failure cases in [test_mcp_error_responses.py](../../../tests/server/test_mcp_error_responses.py) and `test_no_internal_error_leak_mcp.py` (they inject the failure into the pipeline and expect `internal_error`); the `list_collections` assertions in [test_mcp_search_service.py](../../../tests/server/test_mcp_search_service.py) and [test_mcp_explain_service.py](../../../tests/server/test_mcp_explain_service.py) (their mock pipeline has no awaitable store); the `_all_collection_paths` import in [test_lcd_be32_mcp_description_tools.py](../../../tests/integration/test_lcd_be32_mcp_description_tools.py)

---

## Tester #tester-role

**Scope:** the tester owns **e2e and manual** tests plus the project close-out. **Unit and integration** tests belong to the implementing dev.

E2e runs in-process with `make_real_app` ([conftest.py](../../../tests/integration/conftest.py): `mcp_enabled`, `namespaces`, `toml_content` for configured folders) and `cli_against_app` ([_cli_testclient_bridge.py](../../../tests/_cli_testclient_bridge.py)); configured-folder tests wait for the startup sync with `_await_startup_sync`. No new smoke test.

**Allocation** — each scenario at the cheapest level that proves it

| Scenario | Cheapest level |
|----------|----------------|
| S1, S2, S3, S4, S8, S13, S15, S26 | e2e |
| S11, S17, S18, S22 | e2e |
| S5, S6, S7, S9, S10, S20 | integration (needs held ingest, injected state or store fault) |
| S12, S14, S16, S21, S23, S27, S28, S29, S30 | integration |
| S19, S31, S32, S33, S34, S35, S37, S38 | integration |
| S24, S25, S36 | unit |

The name assignment of C4 (S26, S27, S31, S32) also gets unit tests from the dev.

**Manual** (checklist, no scenario depends on it): the CLI rows are readable on a real terminal with long paths; a real MCP agent on an installed server picks a searchable collection; documentation sweep for completeness.

**Done when**
- [x] The e2e set passes: the three-interface equality, the configured-folder and namespace cases, and detail equal to the list — S1–S4, S8, S11, S13, S15, S17, S18, S22, S26
- [x] The existing `collection list` smoke assertions stay green — no scenario
- [x] Manual checks pass, [BREAKING.md](../../../BREAKING.md) and its index row included
- [x] Close-out: the Documentation update list is worked through; S8 is ticked in [roadmap.md](./roadmap.md); the C5 `.openapi.yaml` is regenerated if the contract changed; [learnings.md](../../../learnings.md) was read before the work and is updated as the root [CLAUDE.md](../../../CLAUDE.md) requires

---

## Documentation update

- [x] [08_list_collections-brief.md](./08_list_collections-brief.md) — *no change needed* (source brief; already carries the planning decisions)
- [x] [08_list_collections-team-plan.md](./08_list_collections-team-plan.md) — *new feature* (this file)
- [x] [roadmap.md](./roadmap.md) — *new feature* (tick S8 at close-out)
- [x] [20_application_service_layer_with_enforced_boundaries_and_interface_parity.md](../../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md) — *new feature* (S8 Amendment: service, shared rules, the sticky-name decision, removed allowlist edges)
- [x] [BREAKING.md](../../../BREAKING.md) — *new feature*: MCP list shape (renamed and added fields, configured folders, live counts, `""` description, order, timestamp format `Z` → `+00:00`); REST fields, `indexed`, clash names, `503` on list and detail; detail `status`, counts, and `last_indexed` now from the metadata row instead of the sync's `completed_at`; names that cannot be stored answer `404`/`200` instead of `500`; `DELETE` clears progress and removes the sync manifest entry (content added under a deleted name is no longer dropped by the next sync); sticky folder names (`folder_names.json`, `collection add` naming for clashing folders and its new `409` text); `DELETE` of one of two same-named folders removes that folder from the config and the other keeps its name; `POST /route` pinned names; `/status` path resolution for clashing folders; `get_collections_meta` / `get_collection_meta` keep `embedding_model` until S9; `collection info` values (`last_indexed`, `doc_count`, `chunk_count`); CLI output
- [x] [06_error_handling.md](../../DeveloperGuide/06_error_handling.md) — *new feature* (list and detail `503`, the `POST /collections/` `409` texts, MCP `metadata_store_error` on `list_collections`)
- [x] [200_testing_strategy.md](../../Architecture/200_testing_strategy.md) — *new feature* (service tests list)
- [x] [90_incident_runbook.md](../../OperatorGuide/90_incident_runbook.md) — *new feature* (the `GET /collections/` triage step reads `searchable`)
- [x] [120_services_and_integration_architecture.md](../../Architecture/120_services_and_integration_architecture.md) — *contradiction with code*
- [x] [130_data_architecture_and_persistence.md](../../Architecture/130_data_architecture_and_persistence.md) — *new feature* (`folder_names.json` in the data layout)
- [x] [210_performance_and_scalability.md](../../Architecture/210_performance_and_scalability.md) — *contradiction with code* (`collection list` is an HTTP proxy)
- [x] [03_authorization_and_acl.md](../../SecurityGuide/03_authorization_and_acl.md) — *contradiction with code*
- [x] [02_authentication.md](../../DeveloperGuide/02_authentication.md) — *contradiction with code*
- [x] [50_ingestion_and_collections.md](../../UserManual/50_ingestion_and_collections.md) — *contradiction with code* (folder naming: a folder keeps its name, `collection add` and removal rename nothing; new output, `--json`, statuses)
- [x] [05_data_migration.md](../../MigrationGuide/05_data_migration.md) — *contradiction with code* (row format; the `awk` reindex loop must not feed hint lines or unsearchable rows into `reindex`)
- [x] [README.md](../../../README.md) — *contradiction with code*
- [x] [20_monitoring_and_alerts.md](../../OperatorGuide/20_monitoring_and_alerts.md) — *contradiction with code* (stale line reference into the status route)
- [x] [600_api_reference_or_public_interface.md](../../Architecture/600_api_reference_or_public_interface.md) — *new feature* (list, detail and add routes, MCP tool, CLI rows; the S9 tools no longer share the list's fields)
- [x] [110_component_catalog_and_layer_breakdown.md](../../Architecture/110_component_catalog_and_layer_breakdown.md) — *new feature*
- [x] [140_error_handling_strategy.md](../../Architecture/140_error_handling_strategy.md) — *new feature* (list `503`)
- [x] [03_rest_client_python.md](../../DeveloperGuide/03_rest_client_python.md) — *new feature*
- [x] [04_rest_client_typescript.md](../../DeveloperGuide/04_rest_client_typescript.md) — *new feature*
- [x] [05_mcp_integration.md](../../DeveloperGuide/05_mcp_integration.md) — *new feature*
- [x] [160_troubleshooting.md](../../UserManual/160_troubleshooting.md) — *new feature* (`searchable` and status in the diagnosis steps)
- [x] [03_breaking_changes_index.md](../../MigrationGuide/03_breaking_changes_index.md) — *new feature*
- [x] [CLAUDE.md](../../../CLAUDE.md) — *new feature* (services list)
- [x] [AGENTS.md](../../../AGENTS.md) — *new feature* (services list)
- [x] [tests/CLAUDE.md](../../../tests/CLAUDE.md) — *new feature* (parity and thinness coverage)
- [x] [learnings.md](../../../learnings.md) — *new feature* (read before work, update within its caps)
- [x] [160_operational_readiness_monitoring_and_reliability.md](../../Architecture/160_operational_readiness_monitoring_and_reliability.md) — *no change needed* (its status note is about `/status`, roadmap S25)
- [x] [520_api_design_and_contracts.md](../../Architecture/520_api_design_and_contracts.md) — *no change needed* (tool list unchanged)
- [x] [140_running_with_docker.md](../../UserManual/140_running_with_docker.md) — *no change needed*
- [x] [CHANGELOG.md](../../../CHANGELOG.md) — *no change needed*

**Consulted (read-only)**
- [00_service_layer_foundation_brief.md](./00_service_layer_foundation_brief.md), [07_keys-team-plan.md](./07_keys-team-plan.md) — rules C1–C14 and the slice conventions
- [09_mcp_http_mount_and_namespace_propagation.md](../../ADRs/09_mcp_http_mount_and_namespace_propagation.md), [17_mcp_namespace_via_public_get_http_request.md](../../ADRs/17_mcp_namespace_via_public_get_http_request.md), [19_shared_llm_client_and_provider_based_collection_descriptions.md](../../ADRs/19_shared_llm_client_and_provider_based_collection_descriptions.md) — constraints
- [530_technical_debt_refactoring_roadmap.md](../../Architecture/530_technical_debt_refactoring_roadmap.md) — resolved CLI-1 row is a historical record
- [01_threat_model.md](../../SecurityGuide/01_threat_model.md) — untrusted descriptions
- [20_wizard.md](../../UserManual/20_wizard.md), [40_running_the_server.md](../../UserManual/40_running_the_server.md) — how `collection list` is described

---

## Open questions

None.

---

## References

- **Brief:** [08_list_collections-brief.md](./08_list_collections-brief.md)
- **Tasks:** [08_list_collections-tasks.md](./08_list_collections-tasks.md)