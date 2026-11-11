**Purpose**: State the API design principles that govern the REST and MCP surfaces of `archon-search`, the discipline around schemas, and how versioning and breaking changes are managed.
**Audience**: Maintainers changing the API surface, integrators consuming it, and reviewers evaluating proposed contract changes.
**Status**: Draft
**Last reviewed**: 2026-11-10
**Next review**: 2027-02-10

# API Design and Contracts

`archon-search` exposes two surfaces over the same internal pipeline: a FastAPI REST control plane and an MCP endpoint. They share auth, share Pydantic schemas where possible, and are governed by a single compatibility contract.

## Principles

1. **OpenAPI is authoritative.** The schema at `GET /openapi.json` is the source of truth for request and response shapes. `GET /docs` (only with `[server].docs_enabled = true`) is the human explorer over the same schema. When code and OpenAPI disagree, the bug is in the code (or in the route signatures that generate the schema).
2. **MCP and REST share internal services, and where a service exists they share one implementation.** Both surfaces wrap the same internal pipeline and, for the search budget and warm-up, HyDE resolution, scope-filter validation and the authorization policy, import the same `archon_search/services/` modules ([ADR 20](../ADRs/20_application_service_layer_with_enforced_boundaries_and_interface_parity.md)). Search, search-with-context, explain and route are the capabilities implemented once: `SearchService` (`services/search_service.py`, methods `search` and `search_with_context`) sits behind REST `POST /search` and `POST /search-with-context`, the MCP `search` and `search_with_context` tools and (`search` only) the OpenAI shim, `ExplainService` (`services/explain_service.py`, method `explain`) sits behind REST `POST /explain` and the MCP `explain` tool, `RouteService` (`services/route_service.py`, method `route`) sits behind REST `POST /route` and the MCP `route` tool, each adapter only parsing its request, calling the service and rendering the outcome or the `ServiceError`, and the CLI `archon-search search`, `archon-search search-with-context`, `archon-search explain` and `archon-search route` are HTTP clients of REST, so REST, MCP and the CLI share one behaviour by construction; the shim shares the service but keeps its own protocol policy (its own envelopes, a request `top_k` it ignores). Every other workflow is still implemented once per surface, and their tool/route lists overlap rather than match. Three MCP tools have no REST counterpart (`ingest_file`, `ingest_directory`, `delete_document`; `list_documents` pairs with `GET /collections/{name}/documents`); REST exposes `/jobs/*`, `/status`, `/indexing-state`, and `/telemetry/*` with no MCP equivalent. The `explain` and `route` tools are *not* among the MCP-only set — they pair with REST `POST /explain` and `POST /route`. The full MCP tool list is under "MCP and REST: Two Surfaces, Shared Internals" below. New capability should be exposed on whichever surface its callers actually need; do not invent control-plane behaviour on only one surface when both make sense.
3. **Bearer auth on everything except `/health` and `/ready`.** There are exactly two exempt paths (`_EXEMPT_PATHS` in `server/middleware_auth.py`; `/docs`, `/redoc` and `/openapi.json` are open only while `[server].docs_enabled` is true), and the OpenAPI schema reflects that exemption explicitly.
4. **Schemas are Pydantic, schemas are typed, schemas have no logic.** Request and response models live in `server/schemas.py` and `server/schemas_telemetry.py`. They are pure data; behaviour lives in routes and services.
5. **Privacy invariants are structural, not procedural.** The "no raw query in telemetry" rule is enforced by the absence of a `query` parameter on telemetry entry factories — not by code review.

## OpenAPI is Authoritative

`server/app.py` overrides FastAPI's default OpenAPI generation with `_configure_openapi`. The customisation does two things:

- Declares a single `BearerAuth` security scheme (`type: http`, `scheme: bearer`).
- Walks every path operation and attaches `security: [{BearerAuth: []}]` — except for paths in `_EXEMPT_PATHS`. `_EXEMPT_PATHS` is a `frozenset[str]` of paths (`/health`, `/ready`), so the exemption is path-scoped, not method-scoped: every HTTP method on `/health` is exempt, not only `GET`. `/docs`, `/redoc` and `/openapi.json` are not in the set; with `[server].docs_enabled = true` the middleware exempts them through `DOCS_PATHS`, and FastAPI never includes them in the schema anyway.

The `version` field of the OpenAPI document is the package version resolved through `importlib.metadata`. It tracks the CalVer release; it is not separately maintained.

**Consequences:**

- Adding an endpoint without a Pydantic response model means OpenAPI loses fidelity. Every new route should declare `response_model=` and an explicit `responses=` map for non-200 cases. This is a target convention, not the current norm: `POST /route` declares only `response_model=` today, so its non-200 error contract in OpenAPI is whatever FastAPI emits by default.
- Adding a new exempt path is a security decision, not a documentation one. Update `_EXEMPT_PATHS` in `middleware_auth.py` and document the exemption in `150_security_and_privacy_architecture.md`.

## Authentication

Authentication is a single middleware: `APIKeyMiddleware` in `server/middleware_auth.py`. Every request to every path is checked against the configured API key (loaded by `key_manager.load_or_generate_key`), with the exception of `/health` and `/ready`. There are no per-route auth opt-outs. Admin-only operations (key issuance across namespaces, default-key rotation, `/sync`, the backup and maintenance triggers, `/telemetry/*`, `POST /collections/`) are authorized by the policy in `services/authz.py`, which REST applies through `require_admin_dependency` and MCP through the same `require_admin`.

The key itself is bootstrapped by `key_manager.py` (auto-generated at `~/.archon-search/.search.env`, mode `600`, on first start). `ARCHON_SEARCH_API_KEY` overrides the file; `ARCHON_SEARCH_KEY_FILE` redirects it. See `150_security_and_privacy_architecture.md` for the full auth model.

## MCP and REST: Two Surfaces, Shared Internals

`server/mcp.py` exposes an MCP endpoint that uses the same `APIKeyMiddleware` and wraps the same internal pipeline as the REST routes, sharing the `archon_search/services/` modules with them (ADR 20). The two surfaces overlap but do not mirror each other:

- **MCP tools** (25 total, from `server/mcp.py`; the 4 key-management tools register only when a `key_store` is present): `search`, `search_with_context`, `explain`, `route`, `ingest_file`, `ingest_directory`, `list_collections`, `get_collections_meta`, `get_collection_meta`, `list_documents`, `delete_document`, `update_collection`, `export_collection`, `import_collection`, `get_graph`, `get_graph_cross_collection`, `graph_impact`, `set_collection_description`, `clear_collection_description`, `create_key`, `list_keys`, `revoke_key`, `rotate_key`, `list_jobs`, `get_job`.
- **REST routes** (from `routes_*.py`): `GET /health`, `GET /status`, `GET /indexing-state`, collection ops on `/{name}` (`GET`/`POST`/`DELETE`/`PATCH`) plus `PUT`/`DELETE /{name}/description`, `POST /{name}/describe` (REST-only: a description job, no MCP tool) and `POST /{name}/reindex`, `POST /ingest`, `GET /jobs/{job_id}`, `DELETE /jobs/{job_id}`, `POST /search`, `POST /search-with-context`, `POST /route`, `POST /explain`, `GET /telemetry/stats`, `GET /telemetry/entries`.

MCP-only (no REST counterpart): `ingest_file`, `ingest_directory` (REST exposes only the async job-based `POST /ingest`, not these synchronous per-path tools), `delete_document`. REST-only (no MCP counterpart): `/jobs/*`, `/status`, `/indexing-state`, `/telemetry/*`. Mirrored pairs: `search_with_context` ↔ `POST /search-with-context` (one `SearchService.search_with_context`, so the same hits, neighbours and error kinds; the wire text differs per transport, e.g. `504` `Search timed out` against MCP `search timed out`); `explain` ↔ `POST /explain` (one `ExplainService.explain`, so the same results, routing and error kinds; both render the one `ExplainResponse`, `render_explain_outcome` in `server/schemas.py`); `route` ↔ `POST /route` (one `RouteService.route`, so the same four fields and error kinds; both render the one `RouteResponse`, `render_route_outcome` in `server/schemas.py`; the wire shape differs per transport: REST `504` `{"detail": "routing timed out"}` against MCP `{error: "routing timed out", code: "timeout"}`); `list_documents` ↔ `GET /collections/{name}/documents` (the tool returns only the items, REST adds `next_cursor` and `total`); `update_collection` ↔ `PATCH /collections/{name}`; `export_collection` ↔ `POST /collections/{name}/export`; `import_collection` ↔ `POST /collections/{name}/import`; `set_collection_description` / `clear_collection_description` ↔ `PUT` / `DELETE /collections/{name}/description` (one shared core, `description_change.apply_description_change`); `create_key`/`list_keys`/`revoke_key`/`rotate_key` ↔ `POST /keys` / `GET /keys` / `DELETE /keys/{id}` / `POST /keys/rotate`.

When adding capability, prefer this order:

1. Decide which surface(s) the capability belongs on. If a behaviour makes sense on both REST and MCP, expose it on both; if it is genuinely MCP-only or REST-only (as several existing endpoints are), say so in the PR description.
2. Add the REST endpoint with a Pydantic response model, and/or add the MCP tool in `mcp.py` that wraps the same service call.
3. Document both in `BREAKING.md` if either changes an existing surface. Adding or renaming an MCP tool is recorded there too, because the tool list and count are part of the contract (the 11 → 13, 16 → 18 and 22 → 23 entries).

When a behaviour exists on both surfaces, divergence in shape between them is a contract bug. Example, currently logged in `BREAKING.md` under `[next release]` (unreleased at time of writing): "MCP `search` response carries REST's fields and a per-result `acl_gate` behind the new `acl_context` argument" — the MCP `search` response had been a subset of REST's. The divergence is now checked, not just reviewed: `tests/parity/` compares the capability registry (`registry.py`, one claim per interface, the CLI included) with the live REST, MCP and CLI surfaces, and the field-level mapping (`field_registry.py`) of every command field and result field of `search`, `search-with-context` and `explain` with the live schemas; the shim is waived wholesale there as adapter policy (it has its own protocol envelope and ignores a request `top_k`).

**A2 filter parity**: A2 added `SearchFilters` as a shared model across both surfaces. REST receives it as `SearchRequest.filters` or `SearchWithContextRequest.filters` (a nested object); MCP receives the same fields as individual tool kwargs (`file_type`, `source_path_prefix`, `source_path_glob`, `indexed_after`, `indexed_before`, `language`, `include_metadata`); the six filter fields are assembled into a `SearchFilters` instance by `build_search_filters` (`services/search_command.py`, called from the tool handler; `None` when no filter was given), while `include_metadata` is not a filter: it fills `SearchCommand.include_metadata`, which the service ORs with `filters.include_metadata` (`wants_metadata`); `archon-search search` and `archon-search search-with-context` send the same six filter options inside `filters`. The filter parity contract is verified by `tests/server/test_mcp_search.py`, and the fields of the `search`, `search-with-context` and `explain` commands by the field-level check in `tests/parity/`. **S274**: because MCP took `include_metadata` as a flat kwarg while REST only read it nested under `SearchRequest.filters`, REST now also accepts a top-level `SearchRequest.include_metadata` (OR-ed with the nested flag) to restore that parity.

## Schema Discipline

Request and response shapes that cross the API boundary are Pydantic `BaseModel` subclasses. Most live in two centralised files; two routers currently keep their schemas inline:

- `archon_search/server/schemas.py` — control-plane and collection responses: `HealthResponse`, `StatusCollectionEntry`, `StatusResponse`, `IndexingStateCollectionEntry`, `IndexingStateResponse`, `CollectionSummary`, `CollectionDetail`, `JobResponse`, `DeleteResponse`, `ErrorDetail`, `CodedErrorDetail`, `CodedErrorMessage`, plus `route_422_response()` (the OpenAPI `422` entry of `POST /search`, `POST /search-with-context` and `POST /explain`), and the explain shapes `ExplainRequest`, `ExplainResponse`, `ExplainResult`, `ExplainNearMiss` and `ExplainScoreBreakdown` with `render_explain_outcome` (the one place an `ExplainOutcome` becomes the response, shared by REST and MCP), and the route shapes `RouteRequest` and `RouteResponse` with `render_route_outcome` (the one place a `RouteOutcome` becomes the response, shared by REST and MCP).
- `archon_search/server/schemas_telemetry.py` — telemetry-specific shapes: `StatsResponse`, `EntriesResponse`, `DisabledResponse`, plus the sub-models `LatencyPercentiles`, `EndpointStats`, `CollectionStats`, `ErrorBreakdown`.
- `archon_search/server/schemas.py`: `SearchResultSchema` (a search hit) and `ContextChunkSchema` (a neighbour of a hit), shared by `/search`, `/search-with-context` and the MCP tools (`mcp_schemas.py` adds `McpSearchToolResultSchema` over the hit).
- Inline in `archon_search/server/routes_search.py`: `SearchRequest`, `SearchResponse` (the MCP `search` tool's `McpSearchResponse` in `mcp_schemas.py` has the same field set).
- Inline in `archon_search/server/routes_search_with_context.py`: `SearchWithContextRequest`, `SearchWithContextItem`, `SearchWithContextResponse` (the MCP tool's `McpSearchWithContextResponse` in `mcp_schemas.py` has the same field set).
- `archon_search/filters.py`: `SearchFilters` — the shared filter model used by both REST (`SearchRequest.filters`, `SearchWithContextRequest.filters`) and MCP (`search` / `search_with_context` tool kwargs). It lives outside `schemas.py` and `_types.py` deliberately: `_types.py` is dataclass-only by convention (no Pydantic), and `SearchFilters` is reused across the REST and MCP surfaces without being a server schema itself.
The inline schemas in the search routers are the current reality; consolidating them into `schemas.py` is a possible future cleanup but is not a hard rule today.

Rules:

- **No business logic in schemas.** `schemas.py` and `schemas_telemetry.py` both carry the docstring "Pure data models — no business logic." Validation derives from types; transformations happen in route handlers or services. The inline models in `routes_search.py` and `routes_search_with_context.py` follow the same convention.
- **Routes declare `response_model=` explicitly.** This is what populates the OpenAPI schema with typed response bodies.
- **Errors should use `ErrorDetail` or `CodedErrorDetail`.** The intended error envelope is `ErrorDetail` (`server/schemas.py`, `{"detail": str, "code": str | None}`: a human-readable `detail`, plus an optional machine-readable `code` on errors a client needs to branch on), declared via `responses={401: {"model": ErrorDetail}, ...}`. When a client must branch, set `code` from a sanitized `DETAIL`/`CODE` constant pair; bodies that carry `code` today include `store_busy` (`503` + `Retry-After`, `POST /ingest`, `DELETE /collections/{name}`, `POST /collections/{name}/reindex`, `POST /collections/{name}/reindex-metadata` and `POST /graph/{collection}/rebuild-communities`), `config_persist_failed` (`500`, `POST /collections/` and `DELETE /collections/{name}`), `collection_drop_failed` (`500`, `DELETE /collections/{name}`), `embedder_not_ready` (`503`), and `metadata_store_error` (`503`, `POST /search`, `POST /search-with-context` and `POST /explain`). This is aspirational rather than enforced: `POST /route` does not currently declare a `responses=` map at all, so its error envelope comes from FastAPI defaults. `POST /search`, `POST /search-with-context` and `POST /explain` declare `500` and `503` with `ErrorDetail`; on `/search` and `/search-with-context` the declared `500` covers only the HyDE failure — its pipeline-failure `500` is still undeclared plain text — and on `/explain` it covers the stage-failure and `explain failed` bodies, while `embedder_load_failed` (loading the collection's embedder failing for a reason other than the embedder not being ready yet) is a plain-text `500` that `_error_response` renders (`embedder_not_ready` is the JSON `503` with `Retry-After: 30`). The one other declared shape is `CodedErrorDetail` (`{"detail": {"code": str, "message": str}}`, `detail` being a `CodedErrorMessage`), for an error a client branches on by code: `POST /ingest` `413` (`file_too_large`), `POST /search`, `POST /search-with-context` and `POST /explain` `400` (`invalid_scope_filter`), and their `422` `graph_communities_not_built`. Those three routes also answer some `422`s themselves with a string `detail`, so they declare `422` as `route_422_response()` — `anyOf` FastAPI's `HTTPValidationError`, `CodedErrorDetail` and `ErrorDetail` — and their `404` / `504` as `ErrorDetail`. Do not invent new ad-hoc error shapes; prefer wiring `ErrorDetail` (or `CodedErrorDetail` when the client needs a code) into new routes, and declare every status a route sends. **Two ingest-path responses are documented in their `responses=` maps:** `POST /collections/` and `POST /ingest` declare `400` (`ErrorDetail`, `"path is unsafe: <reason>"` when `validate_ingest_path` rejects the caller's path) and `503` (store busy). `POST /ingest`'s `503` body is `{"detail": "collection is busy with another write; retry after Retry-After seconds", "code": "store_busy"}` with `Retry-After: 30`; `POST /collections/` returns `{"detail": "store busy; retry in N seconds"}` with `Retry-After: N` and no `code`. `POST /ingest` also declares its `413` (`CodedErrorDetail`) and its `500` (`ErrorDetail`, `{"detail": "internal error"}` when the job cannot be recorded).

### The structural privacy invariant

Telemetry response models in `schemas_telemetry.py` carry an `enabled: bool` flag; `StatsResponse` and `EntriesResponse` additionally include `schema_version: int = 1` (`DisabledResponse` carries only `enabled: bool = False`). None of them include a raw query field. This is mirrored on the write side: the factory methods in `archon_search/telemetry/entry.py` do not accept a `query` parameter. The absence of that parameter is the invariant.

If a future change appears to need a `query` argument on a telemetry factory, the answer is "no". The invariant is structural so it cannot be eroded by a well-meaning patch. See `150_security_and_privacy_architecture.md` for the privacy rationale.

## API Versioning

The API version equals the package version. There is no version prefix and no parallel-version surface; the `/v1/*` routes of the OpenAI-compatible shim follow the OpenAI protocol and are not an Archon API version.

- The OpenAPI document's `info.version` is the CalVer release (`YY.M.<rev-count>`), populated from `importlib.metadata.version("archon-search")`.
- CalVer encodes time, not compatibility. A new month does not mean a breaking change; a tag in the same month can still break consumers.
- **Breaking changes are documented in `BREAKING.md`**, with the surface (REST or MCP), the change, and the migration path. This is the contract; the version string is not.

If a future release ever introduces a parallel-version surface (e.g. `/v2/`), the rationale and migration window must be recorded in `BREAKING.md` before the new surface is shipped.

## Adding or Changing an Endpoint

The expected sequence:

1. Define or extend a Pydantic model in `schemas.py` (or `schemas_telemetry.py` for telemetry). New shared shapes should land in the centralised files; only keep schemas inline when there is a specific reason (matching the precedent in `routes_search.py` / `routes_search_with_context.py`).
2. Add the route under `archon_search/server/routes_*.py` with `response_model=` and, where practical, an explicit `responses=` map for error cases using `ErrorDetail`.
3. If the endpoint should also be reachable over MCP, add a tool in `mcp.py` that wraps the same service call. Conversely, if the capability is genuinely MCP-only (e.g. a per-path synchronous tool like `ingest_file`) or REST-only (e.g. `/jobs/*`), document the asymmetry in the PR rather than forcing parity.
4. Write tests first (REST and/or MCP depending on which surfaces the change touches, plus success + auth-rejected + error paths). See `200_testing_strategy.md`.
5. If the change alters an existing contract — request shape, response shape, status codes, path — add a `BREAKING.md` entry in the same PR.

The full enumerated list of currently-exposed routes lives in `600_api_reference_or_public_interface.md`. This document deliberately does not duplicate it; the route map should have exactly one home.

## Related Documents

- Endpoint catalogue and MCP tool list: `600_api_reference_or_public_interface.md`
- Auth bootstrap, key rotation, ACL, telemetry privacy: `150_security_and_privacy_architecture.md`
- Test layout for routes, schemas, and MCP parity: `200_testing_strategy.md`
- Release and versioning mechanics: `510_release_and_environment_strategy.md`
- Day-to-day development workflow: `500_development_workflows_and_conventions.md`
- Compatibility log: `../../BREAKING.md`
