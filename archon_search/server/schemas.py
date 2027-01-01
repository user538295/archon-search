"""Shared Pydantic response models for archon-search REST API.

Pure data models — no business logic.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict
from datetime import datetime
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal, Protocol

from fastapi.openapi.constants import REF_PREFIX
from pydantic import (
    AliasChoices,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from archon_search._types import IngestedBy
from archon_search.collection_meta import DescriptionSource, DescriptionStatus
from archon_search.constants import (
    MAX_ROTATE_GRACE_SECONDS,
    TTL_SECONDS_MAX,
    TTL_SECONDS_MIN,
    GraphMode,
)
from archon_search.description_write import check_description_text
from archon_search.jobs.model import job_to_dict
from archon_search.services.explain_command import check_explain_selection
from archon_search.services.search_command import (
    dedupe_collections,
    normalize_collection,
    normalize_query,
)
from archon_search.services.service_error import (
    GRAPH_COMMUNITIES_NOT_BUILT_CODE,
    ServiceError,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from archon_search._diagnostics import (
        GraphProvenance,
        ScoredSearchCandidate,
        SearchScoreBreakdown,
    )
    from archon_search._types import ChunkRecord, SearchResult
    from archon_search.services.collections_service import (
        CollectionDetailRecord,
        CollectionRecord,
    )
    from archon_search.services.documents_service import (
        DocumentsExpiringOutcome,
        DocumentsListOutcome,
    )
    from archon_search.services.explain_service import (
        ExplainHit,
        ExplainOutcome,
        RoutingRecord,
    )
    from archon_search.services.jobs_service import JobsListOutcome
    from archon_search.services.keys_command import (
        KeysCreateOutcome,
        KeysListOutcome,
        KeysRevokeOutcome,
        KeysRotateOutcome,
        KeyView,
    )
    from archon_search.services.route_service import RouteOutcome
    from archon_search.services.search_service import SearchHit, SearchWithContextHit
    from archon_search.services.service_steps import AclGate
    from archon_search.types import IngestJob


class CheckStatus(str, Enum):
    """Check result for readiness probes.

    ``PENDING`` and ``WARN`` (D6 C2) are additive values used by the model
    validation check: ``PENDING`` while background validation has not yet
    completed, ``WARN`` when both models loaded but validation reported warnings —
    e.g. a configured ``device`` the host lacks, so the models
    loaded on the CPU (S635). See contract C2 in
    ``Documentation/Completed/D6-provider-validation-team-plan.md``.
    """

    OK = "ok"
    FAIL = "fail"
    PENDING = "pending"
    WARN = "warn"


class WarmupResult(str, Enum):
    """Model warm-up progress, mirrored onto ``app.state.warmup_result``.

    Set by the lifespan's warm-up task, which runs on every startup (S279):
    ``PENDING`` before the task starts, ``DONE``/``FAILED`` once it finishes.
    ``None`` (not a member of this enum) means the lifespan has not run yet.
    ``eager_load_embedders`` only widens the task's scope from the default
    embedder to every per-collection model.
    """

    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"


class StartupSyncResult(str, Enum):
    """Startup collection-sync progress, mirrored onto ``app.state.sync_result``.

    Set by the lifespan's startup sync task: ``PENDING`` before/while the task
    runs, ``DONE`` on a clean completion, ``FAILED`` on a bounded timeout, a
    per-collection error (``SyncResult.errors`` non-empty), cancellation, or any
    other exception. ``SUPPRESSED`` is set instead of ``PENDING`` when the
    crash-loop guard refused to start the task at all because the job store
    marked an ingest-family job ``process_restart`` — collections are configured
    but the corpus is potentially stale until an operator runs ``POST /sync``.
    Degraded-but-ready: no sync task exists, so ``/ready`` stays 200 — it
    reports the state as ``checks.sync = "warn"``, which does not gate ``ready``.
    ``None`` (not a member of this enum) means no startup sync
    was ever run, i.e. no collections are configured. Named ``StartupSyncResult``
    rather than ``SyncResult`` to avoid colliding with
    ``archon_search.sync.SyncResult``, which is a different, unrelated type.

    The single rule governing every rewrite after startup: **a clean
    ``POST /sync`` clears any degraded startup state; boot history lives in the
    logs.** Concretely (``routes_sync._clear_degraded_sync_state``), a
    ``POST /sync`` that completes with no exception and no per-collection
    errors moves ``SUPPRESSED`` *or* ``FAILED`` to ``DONE`` — and clears
    ``app.state._startup_sync_failed`` in the same step, since ``GET /ready``
    reads that flag and ``GET /status`` reads this field; clearing one without
    the other would make the two endpoints contradict each other. ``SUPPRESSED``
    is additionally backed by a durable sentinel file
    (``sync_suppression.py``) so it survives a process restart — the clean
    sync clears that too. A sync that raises, times out, or completes with
    non-empty ``SyncResult.errors`` rewrites neither field.
    """

    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"
    SUPPRESSED = "suppressed"


class ReadinessChecks(BaseModel):
    storage: CheckStatus
    # D6 BE-5 — model validation check; PENDING until warm-up and background
    # validation complete (a failed warm-up ends it as FAIL), and a PENDING value
    # gates ``ready`` (S631).
    # ``routes_ready.ready`` always passes it explicitly; the default exists only
    # for direct constructions, and a PENDING value never pairs with
    # ``ready: true`` on the wire.
    models: CheckStatus = CheckStatus.PENDING
    # Startup-sync check: PENDING while the lifespan's startup sync task is
    # still running (the index is mid-(re)build), FAIL if it crashed or
    # returned with non-empty SyncResult.errors, else OK.
    # Defaults to PENDING (unknown ⇒ not ready), matching ``models`` above — the
    # safe direction for a field that can gate a 503. ``routes_ready.ready``
    # always passes this explicitly, so the default is only reachable from
    # other constructions.
    sync: CheckStatus = CheckStatus.PENDING


class ReadinessResponse(BaseModel):
    """Terse, unauthenticated response body for GET /ready."""

    ready: bool
    checks: ReadinessChecks


class WatcherReport(BaseModel):
    running: bool
    watching: list[str] = []


class JobCounts(BaseModel):
    """Job queue depth snapshot.

    ``running`` counts jobs in RUNNING status only; CANCELLING jobs are
    excluded — a cancelling job is in the process of stopping and does not
    represent available capacity.
    """

    pending: int = Field(ge=0)
    running: int = Field(ge=0)


class ReadinessDetail(BaseModel):
    """Rich readiness sub-object for authenticated GET /status."""

    storage_connected: bool
    embedder_warm: bool
    reranker_warm: bool
    jobs: JobCounts
    collections_indexing: int = Field(ge=0)
    collections_failed: int = Field(ge=0)
    watcher: WatcherReport


class HealthResponse(BaseModel):
    """Liveness probe body; it carries no version or bind address (``GET /status`` does, authenticated)."""

    status: str  # "running"


class StatusCollectionEntry(BaseModel):
    name: str
    path: str
    doc_count: int = 0
    chunk_count: int = 0
    status: str
    watching: bool
    eta_seconds: float | None = None
    processed_files: int = 0
    total_files: int = 0
    error: str | None = None
    error_count: int = 0
    needs_reindex: bool = False
    warning: str | None = None
    # E1b BE-8 — community stats (populated when graph.enabled=true and communities built)
    community_count: int = 0
    last_built_at: str | None = None


class CollectionBackupStatus(BaseModel):
    """Per-collection backup state surfaced under StatusResponse.backup (D2 Task 4.2)."""

    collection: str
    namespace: str = "default"
    last_backup_at: str | None = None
    archive_count: int = 0


class BackupStatusDetail(BaseModel):
    """Scheduled-backup state for the caller's namespace (D2 Task 4.2)."""

    enabled: bool
    interval_hours: int
    last_tick_at: str | None = None
    next_run_at: str | None = None
    collections_excluded: list[str] = []
    collection_status: list[CollectionBackupStatus] = []


class CollectionHealthEntry(BaseModel):
    """Per-collection health snapshot written after each maintenance pass (D5 C1)."""

    collection: str
    fts_optimized_at: str | None = None
    orphans_removed_last_run: int = Field(default=0, ge=0)
    last_retry_at: str | None = None
    last_error: str | None = None
    mutations_since_recompute: int = Field(default=0, ge=0)
    centroid_recompute_threshold: int = Field(default=0, ge=0)
    meta_chunk_count: int = Field(default=0, ge=0)
    expired_chunks_removed_last_run: int = Field(default=0, ge=0)
    communities_invalidated: bool = False


class MaintenanceStatusDetail(BaseModel):
    """Maintenance loop state for the caller's namespace (D5 C1)."""

    enabled: bool
    interval_hours: int = Field(default=0, ge=0)
    last_run_at: str | None = None
    next_run_at: str | None = None
    collection_health: list[CollectionHealthEntry] = []
    # E2a BE-8 — live count of chunks currently past their expires_at (never null)
    expired_chunk_count: int = Field(default=0, ge=0)
    # E2a BE-8 — timestamp of the last expired-chunk prune run (null until first run)
    last_expired_pruned_at: str | None = None
    # BE-8 (graph GC) — timestamp of the last graph GC pass (null until first GC run)
    last_graph_gc_at: str | None = None


class MaintenanceTriggerResponse(BaseModel):
    """Response body for POST /maintenance/trigger (D5 C2)."""

    status: Literal["triggered", "already_triggered"]


class ModelValidationStatus(BaseModel):
    """API-facing mirror of ModelValidationResult, nested under GET /status (D6 C1).

    A null (``None``) boolean field means the corresponding probe has not run /
    completed. ``validated_at`` is ``None`` while validation is pending and a UTC
    timestamp once it has finished. See ``D6-model-validation-status.tsp`` (C1).

    ``llama_cpp_ok`` (S7, S17): ``None`` while pending or when no ENABLED feature among
    ``[hyde]``/``[rag_fusion]``/``[graph]``/``[description]`` uses ``llama_cpp`` as its provider;
    otherwise ``True`` when every llama-server those features name answered and ``False`` when any
    did not. Warn-not-block — never feeds the ``checks.models`` FAIL status (S25).
    """

    embedder_ok: bool | None = None
    reranker_ok: bool | None = None
    llama_cpp_ok: bool | None = None
    provider_warnings: list[str] = Field(default_factory=list)
    validated_at: datetime | None = None


class TelemetryStatusDetail(BaseModel):
    """Telemetry status sub-object for GET /status (D8 BE-5 / C3).

    Present when ``telemetry.enabled = true``; the parent ``telemetry`` field
    being ``null`` signals that telemetry is disabled.

    ``hash_doc_ids_enabled`` is ``True`` only when both the config flag is on
    **and** a valid salt was loaded at startup (guards the salt-unreadable
    fallback case per S5).
    """

    enabled: bool
    hash_doc_ids_enabled: bool


class McpStatusDetail(BaseModel):
    """MCP server status sub-object for GET /status (D9 C3).

    ``bind_address`` is ``None`` when MCP is enabled but the mount has not
    succeeded (not yet bound), per the C3 contract; non-null only after a
    successful ``app.mount("/mcp", ...)`` in the lifespan.
    ``enabled`` is always ``True`` when this object is present; the parent ``mcp``
    field being ``null`` is the signal that MCP is disabled.

    The JSON field is ``bindAddress`` (camelCase) per the C3 contract
    (``api-contracts/archon-mcp-status.openapi.yaml``); the Python attribute is
    ``bind_address`` to match the snake_case convention used elsewhere.
    """

    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)

    enabled: bool
    # Required-and-nullable per the C3 contract: ``bindAddress`` is always present
    # in the response (the route always passes a value) but is ``null`` until the
    # mount succeeds. No ``default`` so the generated schema lists it under
    # ``required`` — matching ``archon-mcp-status.openapi.yaml``.
    bind_address: str | None = Field(
        serialization_alias="bindAddress",
        validation_alias=AliasChoices("bindAddress", "bind_address"),
    )


class SearchStatusDetail(BaseModel):
    """Search configuration status sub-object for GET /status (E0c BE-4 / C4).

    Exposes the operator-configured search limits so clients can introspect
    the active ceiling without reading TOML directly.  ``max_fanout`` and
    ``top_k_max`` reflect the live ``SearchConfig`` values — defaults or TOML
    overrides.  ``context_window_max`` is the ceiling the service enforces on
    ``search_with_context``'s ``context_window``, read from ``[search].context_window_max``.
    """

    max_fanout: int
    top_k_max: int
    context_window_max: int


class ExpiringDocumentItem(BaseModel):
    """One file of an ExpiringDocumentsResponse, counted over the chunks the caller may see.

    Mirrors the public fields of ``archon_search._types.ExpiringDocumentInfo``.
    """

    doc_id: str
    source_path: str
    earliest_expires_at: str
    expiring_chunk_count: int
    chunk_count: int
    overdue: bool


class ExpiringDocumentsResponse(BaseModel):
    """Response for GET /collections/{name}/expiring: one page of files that are overdue or expire in the window.

    ``within_hours`` is the window applied, ``next_cursor`` the opaque marker of the next page (``None`` on the last)
    and ``total`` the count of matching files visible to the caller, independent of pagination.
    """

    within_hours: int
    items: list[ExpiringDocumentItem]
    next_cursor: str | None
    total: int


class DocumentInfoItem(BaseModel):
    """One document entry in a DocumentListResponse (E0c BE-6).

    Mirrors the public fields of ``archon_search._types.DocumentInfo``.
    """

    doc_id: str
    source_path: str
    chunk_count: int
    indexed_at: str
    scopes: list[str] = []


class DocumentDeleteResponse(BaseModel):
    """Response of a document delete; ``deleted`` counts the removed chunks."""

    deleted: int


class DocumentListResponse(BaseModel):
    """Response for GET /collections/{name}/documents (E0c BE-6).

    Mirrors the shape of ``JobListResponse`` — ``items`` contains the current
    page, ``next_cursor`` is the opaque cursor for the next page (``None`` on
    the last page), and ``total`` is the count of documents visible to the caller,
    independent of pagination.
    """

    items: list[DocumentInfoItem]
    next_cursor: str | None
    total: int


class HydeStatusDetail(BaseModel):
    """HyDE feature status sub-object for GET /status (E0b BE-8 / C2, G10 BE-5).

    Present only when ``[hyde] enabled = true``; the parent ``hyde`` field
    being ``null`` signals that HyDE is not configured.

    ``key_available`` semantics are provider-aware: Anthropic → ``ANTHROPIC_API_KEY``
    set; OpenAI → ``OPENAI_API_KEY`` set; Ollama → always ``True``.
    """

    key_available: bool
    provider: str


class RagFusionStatusDetail(BaseModel):
    """RAG Fusion feature status sub-object for GET /status (E0b BE-8 / C2, G10 BE-5).

    Present only when ``[rag_fusion] enabled = true``; the parent ``rag_fusion``
    field being ``null`` signals that RAG Fusion is not configured.

    ``key_available`` semantics are provider-aware: Anthropic → ``ANTHROPIC_API_KEY``
    set; OpenAI → ``OPENAI_API_KEY`` set; Ollama → always ``True``.
    """

    key_available: bool
    provider: str


class DescriptionStatusDetail(BaseModel):
    """Collection-description feature status sub-object for GET /status (C7).

    Present only when ``[description] enabled = true``; the parent ``description`` field being ``null`` signals that
    the feature is off. Description health lives here and in the startup log only: it never feeds ``GET /ready`` or
    ``model_validation.provider_warnings``.

    ``reachable`` is the startup probe's verdict (``null`` until it has run; never refreshed). The context window
    fields are ``null`` for a provider that trims nothing (cloud, ``claude_cli``). The last attempt is the latest
    generation that ran to a verdict, held in memory (``null`` until one has run since start); it names no collection.
    """

    provider: str
    key_available: bool
    reachable: bool | None = None
    effective_context_tokens: int | None = None
    context_window_source: Literal["configured", "probed", "assumed"] | None = None
    backfill_on_startup: bool
    last_attempt_ok: bool | None = None
    last_attempt_at: datetime | None = None


class GraphCollectionStats(BaseModel):
    """Per-collection graph statistics (E1a FE-1 / C2).

    Each entry reports the number of nodes and edges in the collection's
    ``_archon_graph_{col}_nodes`` / ``_archon_graph_{col}_edges`` tables.
    ``communities_invalidated`` is ``True`` when graph GC removed nodes/edges
    but communities have not yet been rebuilt for this collection (BE-8).

    BE-7 health fields:
    ``synonym_edge_count`` — number of edges with relationship_type='synonym_of'.
    ``singleton_node_pct`` — percentage of nodes with no edges (isolated nodes, 0.0–100.0).
    ``synonym_link_rate`` — fraction of edges that are synonym edges (0.0–1.0). Proxy for
        enrichment coverage.
    """

    collection: str
    node_count: int = Field(ge=0)
    edge_count: int = Field(ge=0)
    # BE-8 — True when GC invalidated communities and rebuild is pending
    communities_invalidated: bool = False
    # BE-7 — health metrics
    synonym_edge_count: int = 0
    singleton_node_pct: float = 0.0
    synonym_link_rate: float = 0.0


class GraphStatusDetail(BaseModel):
    """Graph feature status sub-object for GET /status (E1a FE-1 / C2).

    Present when ``[graph] enabled = true``; the parent ``graph`` field
    being ``null`` signals that graph is disabled.

    ``backend_threshold_edges`` mirrors the configured operator threshold
    for the NetworkX backend — above this count a WARNING is emitted on
    ingest and a hint to prune old documents or raise
    ``backend_threshold_edges`` is surfaced.
    ``stale_mention_count`` is the aggregate count of stale mention rows
    detected during the last graph GC pass (BE-8); 0 before any GC pass.
    """

    enabled: bool
    backend_threshold_edges: int
    collections: list[GraphCollectionStats] = []
    # BE-8 — sum of stale mention rows detected across all collections during last GC
    stale_mention_count: int = 0


class CodeParsersStatusDetail(BaseModel):
    """Code parser (tree-sitter) status sub-object for GET /status (E2g BE-11).

    Present when ``[graph] enabled = true``; the parent ``code_parsers`` field
    being ``null`` signals that graph is disabled (this check is only
    meaningful alongside code graphing).

    ``degraded`` is ``True`` once any file extension has hit the missing-grammar
    branch in ``code_enricher._get_grammar`` (lazy, per-extension cache —
    reflects extensions actually attempted during this process's lifetime, not
    an eager scan of installed packages). ``missing_extensions`` lists the
    extensions with no available grammar so far. ``message`` names the fix.
    """

    degraded: bool
    missing_extensions: list[str] = []
    message: str = ""


class StatusResponse(BaseModel):
    running: bool
    pid: int
    version: str
    collections: list[StatusCollectionEntry]
    readiness: ReadinessDetail | None = None
    backup: BackupStatusDetail | None = None
    # D3 BE-15 — schema migration health fields
    store_schema_version: int = 0
    collections_schema_behind: int = Field(default=0, ge=0)
    # D5 BE-3 — maintenance health field (additive, nullable)
    maintenance: MaintenanceStatusDetail | None = None
    # D6 BE-2 — model validation health field; nullable like `search` below, which the route
    # also always populates; the builder emits the all-null object while pending (S488).
    model_validation: ModelValidationStatus | None = None
    # D8 BE-5 — telemetry status field (additive, nullable); null when telemetry disabled
    telemetry: TelemetryStatusDetail | None = None
    # D9 BE-8 — MCP status field (additive, nullable)
    mcp: McpStatusDetail | None = None
    # E0c BE-4 — search config limits; nullable for schema consistency with sibling sub-objects;
    # the builder always populates it — never null in practice.
    search: SearchStatusDetail | None = None
    # E0b BE-8 — HyDE key availability (additive, nullable); null when hyde.enabled=false
    hyde: HydeStatusDetail | None = None
    # E0b BE-8 — RAG Fusion key availability (additive, nullable); null when rag_fusion.enabled=false
    rag_fusion: RagFusionStatusDetail | None = None
    # E0b BE-10 — count of FAILED_EXPIRED IngestJob instances in the caller's namespace
    failed_expired_ingest_count: int = 0
    # E1a FE-1 — graph feature status (additive, nullable); null when graph.enabled=false
    graph: GraphStatusDetail | None = None
    # E2g BE-11 — code parser (tree-sitter) soft-degrade status (additive, nullable);
    # null when graph.enabled=false
    code_parsers: CodeParsersStatusDetail | None = None
    # Model warm-up progress; null only before the lifespan has started the
    # warm-up task (it runs on every startup — S279).
    warmup_result: WarmupResult | None = None
    # Startup collection-sync progress; null when no collections are configured
    # (no startup sync was ever run). Mirrors warmup_result above — see
    # StartupSyncResult for the state machine.
    sync_result: StartupSyncResult | None = None
    # Collection-description feature status (C7; additive, nullable); null when description.enabled=false
    description: DescriptionStatusDetail | None = None


class IndexingStateCollectionEntry(BaseModel):
    status: str
    processed_files: int = 0
    total_files: int = 0
    error: str | None = None
    error_count: int = 0
    started_at: str | None = None
    completed_at: str | None = None


class IndexingStateResponse(BaseModel):
    collections: dict[str, IndexingStateCollectionEntry]
    last_updated: str | None = None
    trigger: str | None = None


# Built from the service's ``CollectionRecord``; the docstring is client-facing OpenAPI text.
class CollectionSummary(BaseModel):
    """One collection entry, with the same fields and values on every interface."""

    name: str
    path: str
    namespace: str
    description: str
    description_source: DescriptionSource | None
    description_status: DescriptionStatus | None
    doc_count: int
    chunk_count: int
    status: Literal["pending", "in_progress", "done", "failed", "indexed", "not_yet_indexed"]
    searchable: bool
    active_embedding_model: str
    pending_embedding_model: str | None
    needs_reindex: bool
    last_indexed: str | None
    last_described: str | None


class CollectionDetail(CollectionSummary):
    reindex_job_id: str | None
    centroid_present: bool
    acl_protected_count: int
    acl_open_count: int
    default_ttl_seconds: int | None
    schema_version: int


def render_collection_summary(record: CollectionRecord) -> CollectionSummary:
    """The wire entry of the service's *record*."""
    return CollectionSummary.model_validate(record, from_attributes=True)


def render_collection_detail(record: CollectionDetailRecord) -> CollectionDetail:
    """The wire detail of the service's *record*."""
    return CollectionDetail.model_validate(record, from_attributes=True)


class JobResponse(BaseModel):
    job_id: str
    status: str
    created_at: str
    updated_at: str
    result: str | dict | None = None
    error: str | None = None
    namespace: str
    progress: dict | None = None
    # D5-BE-7: source, source_path, collection, retry_count are now on the
    # IngestJob base class. source defaults to "user"; collection and
    # source_path default to ""; retry_count defaults to 0.
    source: str = "user"
    source_path: str = ""
    collection: str = ""
    retry_count: int = 0
    output_path: str | None = None
    archive_path: str | None = None
    # D3 MigrationJob fields. Nullable and additive: non-migration jobs get None.
    kind: str | None = None
    migrations_applied: list[str] | None = None
    backup_confirmed: bool | None = None
    job_type: str = "ingest"


class JobListResponse(BaseModel):
    items: list[JobResponse]
    next_cursor: str | None
    total: int


class DeleteResponse(BaseModel):
    name: str
    deleted: bool


class ErrorDetail(BaseModel):
    detail: str
    code: str | None = None


class CodedErrorMessage(BaseModel):
    """The `detail` object of a CodedErrorDetail body."""

    code: str
    message: str


class CodedErrorDetail(BaseModel):
    """Error body whose `detail` is a `{code, message}` object (e.g. the POST /ingest 413)."""

    detail: CodedErrorMessage


def route_422_response() -> dict[str, Any]:
    """OpenAPI ``responses`` entry for the 422 of a route that also rejects requests itself
    (POST /search, POST /explain, POST /search-with-context).

    Declaring 422 replaces FastAPI's default request-validation entry, so its
    HTTPValidationError reference is kept by hand; FastAPI appends the model's two members to it.
    Built fresh per route: a FastAPI release that copies the entry only shallowly would append
    into one shared ``anyOf`` list on every route and every schema build.
    """
    return {
        "model": CodedErrorDetail | ErrorDetail,
        "description": (
            "Request validation failure (`HTTPValidationError`); a request the route rejects itself, "
            "with a string `detail` (`ErrorDetail`, e.g. an unsupported option combination); "
            "or a `{code, message}` `detail` (`CodedErrorDetail`, "
            f"code `{GRAPH_COMMUNITIES_NOT_BUILT_CODE}`)."
        ),
        "content": {"application/json": {"schema": {"anyOf": [{"$ref": f"{REF_PREFIX}HTTPValidationError"}]}}},
    }


def _validation_or_detail_422(description: str) -> dict[str, Any]:
    """OpenAPI ``responses`` entry for a 422 that is either FastAPI's ``HTTPValidationError`` or an ``ErrorDetail``.

    Declaring 422 replaces FastAPI's default request-validation entry, so both refs are written by
    hand: a single ``model`` would be merged as a ``$ref`` sibling of the ``anyOf`` instead of a
    member of it. ``ErrorDetail`` must be registered in the schema by another route.
    Built fresh per route, so no caller can mutate a shared ``anyOf`` list.
    """
    return {
        "description": description,
        "content": {
            "application/json": {
                "schema": {
                    "anyOf": [
                        {"$ref": f"{REF_PREFIX}HTTPValidationError"},
                        {"$ref": f"{REF_PREFIX}{ErrorDetail.__name__}"},
                    ]
                }
            }
        },
    }


def jobs_422_response() -> dict[str, Any]:
    """OpenAPI ``responses`` entry for the 422 of GET /jobs."""
    return _validation_or_detail_422(
        "Request validation failure (`HTTPValidationError`, e.g. a `limit` outside 1-200); or a "
        "`status`, `kind`, `source` or `cursor` the route rejects itself, with a string `detail` "
        "(`ErrorDetail`)."
    )


def ingest_422_response() -> dict[str, Any]:
    """OpenAPI ``responses`` entry for the 422 of POST /ingest."""
    return _validation_or_detail_422(
        "Request validation failure (`HTTPValidationError`, e.g. a `chunk_ttl_seconds` out of bounds); or a request "
        "the route rejects itself (both or neither of `path` and `documents`, an empty `documents` list, a collection "
        "name that cannot be stored), with a string `detail` (`ErrorDetail`)."
    )


def add_collection_422_response() -> dict[str, Any]:
    """OpenAPI ``responses`` entry for the 422 of POST /collections/."""
    return _validation_or_detail_422(
        "Request validation failure (`HTTPValidationError`, e.g. a missing `path`); or an unsupported "
        "`embedding_model` the route rejects itself, with a string `detail` (`ErrorDetail`)."
    )


def documents_422_response() -> dict[str, Any]:
    """OpenAPI ``responses`` entry for the 422 of GET /collections/{name}/documents."""
    return _validation_or_detail_422(
        "Request validation failure (`HTTPValidationError`, e.g. a `limit` outside 1-200); or a `cursor` "
        "the route rejects itself, with a string `detail` (`ErrorDetail`)."
    )


def expiring_422_response() -> dict[str, Any]:
    """OpenAPI ``responses`` entry for the 422 of GET /collections/{name}/expiring."""
    return _validation_or_detail_422(
        "Request validation failure (`HTTPValidationError`, e.g. a `within_hours` or `limit` out of bounds); or a "
        "`cursor`, or a `within_hours` that differs from the cursor's, the route rejects itself, with a string "
        "`detail` (`ErrorDetail`)."
    )


class ExcludedCollectionSchema(BaseModel):
    name: str
    reason: str


class SkippedItem(BaseModel):
    """One entry in BackupTriggerResponse.skipped — collection + machine-readable reason."""

    collection: str
    reason: str


class QueuedBackupJob(BaseModel):
    """One entry in BackupTriggerResponse.queued — collection name + job ID (brief 270)."""

    collection: str
    job_id: str


class BackupTriggerResponse(BaseModel):
    """Response body for POST /backup/trigger (D2 Task 4.1)."""

    queued: list[QueuedBackupJob]
    skipped: list[SkippedItem]


class PatchCollectionBody(BaseModel):
    embedding_model: str | None = None
    # E2a BE-4: optional default TTL in seconds for new chunks (None = no change;
    # explicit null clears the collection default).
    default_ttl_seconds: int | None = Field(default=None)

    @field_validator("default_ttl_seconds", mode="before")
    @classmethod
    def refuse_boolean_ttl(cls, v: object) -> object:
        # Pydantic reads ``true`` as 1, which the range check would accept.
        if isinstance(v, bool):
            raise ValueError("default_ttl_seconds must be an integer, not a boolean")  # noqa: TRY004 — pydantic answers 422 for ValueError only
        return v

    @field_validator("embedding_model")
    @classmethod
    def validate_embedding_model_not_empty(cls, v: str | None) -> str | None:
        if v is not None and not v:
            raise ValueError("embedding_model must not be empty string")
        return v

    @field_validator("default_ttl_seconds")
    @classmethod
    def validate_default_ttl_seconds(cls, v: int | None) -> int | None:
        if v is not None and not (TTL_SECONDS_MIN <= v <= TTL_SECONDS_MAX):
            raise ValueError(f"default_ttl_seconds must be in [{TTL_SECONDS_MIN}, {TTL_SECONDS_MAX}], got {v}")
        return v


class SetDescriptionBody(BaseModel):
    """The manual description to store: one line of plain text of at most ``MAX_DESCRIPTION_CHARS`` characters.

    Any other text is refused with 422 (never trimmed), by the same ``check_description_text`` the write operation uses.
    """

    description: str

    @field_validator("description")
    @classmethod
    def validate_description(cls, v: str) -> str:
        check_description_text(v)
        return v


class KeyResponse(BaseModel):
    """A single key record in list/revoke responses — no token field (D7 BE-6).

    ``id`` is ``str | None`` to accommodate TOML synthetic keys (which have
    ``id=None`` since they are not managed entries).  TOML synthetic keys
    cannot be targeted by ``DELETE /keys/{id}``.
    """

    id: str | None
    namespace: str
    label: str | None = None
    created_at: datetime
    expires_at: datetime | None = None
    status: Literal["active", "revoked"] = "active"
    admin: bool = False


class KeyListResponse(BaseModel):
    """Response body for GET /keys (D7 BE-6).

    ``hidden_revoked_count`` is the count of revoked keys excluded when the
    ``status`` filter is ``'active'`` (default).  Always 0 when the filter is
    ``'revoked'`` or ``'all'``.
    """

    keys: list[KeyResponse]
    hidden_revoked_count: int = 0


class KeyRevokeResponse(BaseModel):
    """Response body for DELETE /keys/{id} (D7 BE-6).

    ``status`` is always ``'revoked'`` — a successful DELETE always produces a revoked key.
    """

    id: str
    status: Literal["revoked"] = "revoked"


class KeyCreateRequest(BaseModel):
    """Request body for POST /keys (D7 BE-4)."""

    namespace: str
    label: str | None = None
    expires_at: AwareDatetime | None = None
    admin: bool = False


class KeyCreateResponse(BaseModel):
    """Response body for POST /keys (D7 BE-4).

    The ``token`` field is present only in the create response — it is printed
    once and never recoverable from the server thereafter.  ``status`` is always
    ``'active'`` at creation time (for consistency with ``KeyResponse`` which
    carries the live status value).

    See contract C3 in ``Documentation/Backlog/D7-multi-key-auth-rotation-team-plan.md``.
    """

    id: str
    token: str
    namespace: str
    label: str | None = None
    created_at: datetime
    expires_at: datetime | None = None
    status: Literal["active", "revoked"] = "active"
    admin: bool = False


class KeyRotateRequest(BaseModel):
    """Request body for POST /keys/rotate (D7 BE-8).

    ``grace_seconds`` overrides the TOML ``[auth].rotate_grace_seconds`` default.
    If absent, the TOML default is used.  If both are 0, rotation is immediate.
    """

    grace_seconds: int | None = Field(default=None, ge=0, le=MAX_ROTATE_GRACE_SECONDS)


class KeyRotateResponse(BaseModel):
    """Response body for POST /keys/rotate (D7 BE-8).

    The ``token`` field carries the new raw bearer token — printed once and
    never recoverable.  Optional ``old_key_*`` fields are populated when a
    previous default managed key was found and mutated (revoked or
    grace-expiring).
    """

    new_key_id: str
    token: str
    status: Literal["active"] = "active"
    old_key_id: str | None = None
    old_key_expires_at: datetime | None = None
    old_key_status: Literal["active", "revoked"] | None = Field(
        default=None,
        description=(
            "Status of the old key after rotation.  ``'active'`` with a non-null "
            "``old_key_expires_at`` means the key is grace-expiring — it will be "
            "rejected after ``old_key_expires_at`` but is still valid until then.  "
            "``'revoked'`` means the old key is immediately invalid.  ``null`` "
            "means no previous managed key was found (e.g., first rotation from "
            "an auto-generated key that was never in keys.json)."
        ),
    )


class MigrationSpecSchema(BaseModel):
    """Serialized representation of a MigrationSpec for REST responses."""

    name: str
    kind: str
    description: str
    introduced_at: int


class MigrationPendingResponse(BaseModel):
    """Response body for GET /collections/{name}/migrations/pending."""

    collection: str
    pending: list[MigrationSpecSchema]
    schema_version: int


class MigrateRequest(BaseModel):
    """Request body for POST /collections/{name}/migrate."""

    backup_confirmed: bool = False
    dry_run: bool = False


class MigrateInPlaceResponse(BaseModel):
    """Response body for POST /collections/{name}/migrate (in-place synchronous path)."""

    migrations_applied: list[str]


class GraphNodeResponse(BaseModel):
    """A node in a graph inspection response (E2b)."""

    entity_id: str
    """ID of the graph node (from make_stable_entity_id)."""
    entity_name: str
    """Human-readable name of the entity."""
    chunk_count: int
    """Number of distinct chunks where this entity was mentioned."""
    salience: float
    """Salience score for this entity. In frequency mode: chunk ratio clamped to [0.0, 1.0]. In tfidf mode: TF×max(IDF, 0), ≥ 0.0 and unbounded above."""
    entity_type: str
    """Entity type value from EntityType enum (e.g. 'person', 'concept', 'system', 'event', 'code_symbol') — E2j BE-1."""
    pagerank_score: float | None = None
    """Persisted unweighted PageRank importance score over code-symbol edges — E2g BE-7.
    ``None`` when not yet computed by the background recompute."""


class GraphEdgeResponse(BaseModel):
    """An edge in a graph inspection response (E2b)."""

    edge_id: str
    """ID of the edge (from make_stable_edge_id)."""
    source_entity_id: str
    """ID of the source node."""
    target_entity_id: str
    """ID of the target node."""
    weight: int
    """Number of chunks where both endpoints are mentioned (co-occurrence count)."""
    source_chunk_ids: list[str]
    """Chunk IDs where both endpoints co-occur; sorted lexicographically, capped at 20."""
    relationship_type: str = "related_to"
    """Semantic relationship type (e.g. 'related_to', 'synonym_of'). BE-7."""


class GraphViewTokenResponse(BaseModel):
    """Response body for POST /graph/{collection}/view-token: a short-lived token that opens the graph viewer.

    ``view_url`` is the viewer page URL carrying the token; the token reads this collection's graph in
    the minting namespace, only until ``expires_in`` seconds from now, and is accepted nowhere else.
    """

    view_token: str
    view_url: str
    expires_in: int


class GraphInspectionResponse(BaseModel):
    """Response body for GET /graph/{collection} (E2b)."""

    nodes: list[GraphNodeResponse]
    """List of nodes with derived metrics, sorted and truncated."""
    edges: list[GraphEdgeResponse]
    """List of edges where both endpoints survive node truncation, sorted and truncated."""
    truncated: bool
    """True if node cap, edge cap, or mention scan ceiling was reached."""
    node_count: int
    """Total number of nodes in the graph (before truncation)."""
    edge_count: int
    """Number of edges where BOTH endpoints exist (after node filter, before edge cap)."""
    salience_mode: Literal["frequency", "tfidf", "importance"] = "frequency"
    """Salience scoring mode used: 'frequency' (chunk ratio, clamped), 'tfidf' (TF×IDF), or 'importance' (persisted PageRank over code-symbol edges, nulls-last)."""


class CrossCollectionGraphInspectionResponse(BaseModel):
    """Response body for GET /graph/cross-collection (E2b)."""

    collections: list[str]
    """Names of the collections included in the merged graph."""
    nodes: list[GraphNodeResponse]
    """Merged nodes (deduplicated by entity_id, chunk counts summed)."""
    edges: list[GraphEdgeResponse]
    """Merged edges (deduplicated by edge id, weights summed)."""
    truncated: bool
    """True if node cap, edge cap, or mention scan ceiling was reached."""
    node_count: int
    """Total merged node count (before edge survival filter and truncation)."""
    edge_count: int
    """Total merged edge count (after node survival filter, before edge cap)."""
    salience_mode: Literal["frequency", "tfidf", "importance"] = "frequency"
    """Salience scoring mode used: 'frequency' (chunk ratio, clamped), 'tfidf' (TF×IDF), or 'importance' (persisted PageRank over code-symbol edges, nulls-last)."""


class ImpactEdgeResponse(BaseModel):
    """One caller/callee entry in an ``ImpactGroupResponse`` — E2g BE-9."""

    entity_id: str
    """ID of the neighbouring graph node reached by this traversal step."""
    entity_name: str
    """Display name of the neighbouring entity."""
    relationship_type: str
    """Relationship type of the edge connecting this hop."""
    extraction_method: str | None
    """Extraction method of the edge connecting this hop."""
    depth: int
    """Hop distance from the resolved root symbol (1 = direct, 2+ = indirect)."""


class ImpactGroupResponse(BaseModel):
    """Direct vs. indirect callers/callees with truncation visibility — E2g BE-9."""

    direct: list[ImpactEdgeResponse]
    """Hop-1 neighbours, ordered by PageRank descending (nulls-last)."""
    indirect: list[ImpactEdgeResponse]
    """Hop 2..depth neighbours, deduped by node ID, excluding anything already in ``direct``."""
    truncated: bool
    """``True`` when this group's combined ``direct``+``indirect`` population was capped."""
    omitted_count: int
    """Number of entries excluded by the group-size cap; ``0`` when ``truncated`` is ``False``."""


class AclGateSchema(BaseModel):
    """ACL provenance envelope attached to a result (g15 BE-5 / BE-7).

    ``POST /search``: every result always serializes the ``acl_gate`` key — this
    object when the request sets ``acl_context=true``, ``null`` otherwise.
    ``POST /explain`` (and the MCP ``explain`` tool): every top-level result always
    carries this object, no flag required; ``near_misses`` entries never carry it.
    ``warnings`` is always a non-null list (C3). ``allowed_principals`` is null when
    no ACL applies to the chunk (open to all); a declared-but-unusable ACL is deny-all
    (``[]``) and reported in ``warnings``. ``source`` is null when no provenance is stored (pre-G15 chunks, or
    a collection without the provenance columns) or the stored value is unrecognised;
    graph-sourced candidates (communities, PPR) carry the same stored provenance as
    hybrid hits. ``sidecar_path`` is non-null only when ``source`` is ``"sidecar"``,
    even if that sidecar was unusable (the document is then denied).
    """

    allowed_principals: list[str] | None = None
    source: Literal["frontmatter", "sidecar", "collection_default"] | None = None
    sidecar_path: str | None = None
    warnings: list[str] = Field(default_factory=list)

    @classmethod
    def from_gate(cls, gate: AclGate | None) -> AclGateSchema | None:
        """The wire form of a service hit's gate: ``None`` when the search did not ask for ``acl_context``."""
        return None if gate is None else cls(**asdict(gate))


class SearchResultSchema(BaseModel):
    doc_id: str
    chunk_id: str
    text: str
    score: float
    source_path: str
    file_type: str = ""
    language: str = ""
    indexed_at: str = ""
    updated_at: str = ""
    ingested_by: str = "cli"
    metadata: dict[str, str] = Field(default_factory=dict)
    acl: list[str] | None = None
    collection: str = ""
    reranker_score: float | None = None
    acl_gate: AclGateSchema | None = None

    @classmethod
    def from_result(cls, r: SearchResult) -> SearchResultSchema:
        return cls(
            doc_id=r.doc_id,
            chunk_id=r.chunk_id,
            text=r.text,
            score=r.score,
            source_path=r.source_path,
            file_type=r.file_type,
            language=r.language,
            indexed_at=r.indexed_at,
            updated_at=r.updated_at,
            ingested_by=r.ingested_by,
            metadata=r.metadata,
            acl=r.acl,
            collection=r.collection,
            reranker_score=r.reranker_score,
        )

    @classmethod
    def from_hit(cls, hit: SearchHit | SearchWithContextHit) -> SearchResultSchema:
        """Render a service hit: the ``acl_gate`` is the one the service built (present only when ``acl_context`` was set)."""
        schema = cls.from_result(hit.result)
        schema.acl_gate = AclGateSchema.from_gate(hit.acl_gate)
        return schema


class ContextChunkSchema(BaseModel):
    """One neighbouring chunk (``context_before`` / ``context_after``) of a search-with-context result.

    Transient fields (``vector``, ``start_offset``, ``end_offset``,
    ``custom_score``) are excluded.
    """

    model_config = ConfigDict(extra="forbid")

    doc_id: str
    chunk_id: str
    text: str
    source_path: str
    indexed_at: str
    file_type: str = ""
    language: str = ""
    metadata: dict[str, str] = {}
    ingested_by: str = "cli"
    updated_at: str = ""
    acl: list[str] | None = None

    @classmethod
    def from_result(cls, chunk: ChunkRecord) -> ContextChunkSchema:
        return cls(
            doc_id=chunk.doc_id,
            chunk_id=chunk.chunk_id,
            text=chunk.text,
            source_path=chunk.source_path,
            indexed_at=chunk.indexed_at,
            file_type=chunk.file_type,
            language=chunk.language,
            metadata=chunk.metadata,
            ingested_by=chunk.ingested_by,
            updated_at=chunk.updated_at,
            acl=chunk.acl,
        )


class _HasMetadata(Protocol):
    metadata: dict[str, str]


def blank_unrequested_metadata(items: Iterable[_HasMetadata], include_metadata: bool) -> None:
    """Empty each search result's ``metadata`` unless the outcome's ORed include-metadata flag is set.

    The one step REST and MCP share after rendering a search outcome; the service always carries the metadata.
    """
    if include_metadata:
        return
    for item in items:
        item.metadata = {}


class GraphImpactResponse(BaseModel):
    """Response body for GET /graph/{collection}/impact/{symbol} (E2g BE-9)."""

    symbol: str
    """The requested symbol name (as passed by the caller, not normalized)."""
    callers: ImpactGroupResponse
    """Callers-side blast radius; empty when not requested or the symbol could not be resolved."""
    callees: ImpactGroupResponse
    """Callees-side blast radius; empty when not requested or the symbol could not be resolved."""
    depth_used: int
    """Actual max hop reached (``<= min(depth, MAX_IMPACT_DEPTH)``); ``0`` when unresolved."""


def _final_score(b: SearchScoreBreakdown) -> float:
    """reranker_score when a reranker ran, else the fused RRF score."""
    return b.reranker_score if b.reranker_score is not None else b.rrf_score


class TraversalStepResponse(BaseModel):
    """Pydantic response model for a single graph traversal hop.

    Enforces the invariant that at least one of ``relationship``,
    ``community_id``, or ``chunk_id`` is set — degenerate steps (all three
    null) are meaningless and are rejected at the wire boundary.

    Populated from ``archon_search._diagnostics.TraversalStep`` dataclass
    instances by ``GraphProvenanceResponse.from_provenance()``.
    """

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    entity: str
    entity_id: str
    relationship: str | None = None
    community_id: str | None = None
    chunk_id: str | None = None

    @model_validator(mode="after")
    def _at_least_one_optional_set(self) -> TraversalStepResponse:
        if self.relationship is None and self.community_id is None and self.chunk_id is None:
            raise ValueError(
                "TraversalStep must have at least one of relationship, community_id, or chunk_id set"
            )
        return self


class GraphProvenanceResponse(BaseModel):
    """Pydantic response model for the full graph traversal chain of a chunk.

    An empty ``steps`` list is valid and signals a graph-layer bug (a chunk
    was attributed to graph retrieval but no traversal path was recorded).
    It is returned as-is rather than masked as null — surfacing it to the
    operator is the correct behaviour (S11).
    """

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    steps: list[TraversalStepResponse]

    @classmethod
    def from_provenance(cls, prov: GraphProvenance) -> GraphProvenanceResponse:
        """Build from a ``GraphProvenance`` dataclass instance.

        Uses ``TraversalStepResponse.model_validate`` (enabled by ``from_attributes=True``)
        to map each ``TraversalStep`` dataclass to its Pydantic response model.  The
        ``_at_least_one_optional_set`` validator runs during this coercion, so
        degenerate steps (all three optional fields null) raise ``ValidationError``.
        """
        return cls(
            steps=[TraversalStepResponse.model_validate(s) for s in prov.steps]
        )


class ExplainScoreBreakdown(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vector_rank: int | None
    vector_score: float | None
    vector_score_kind: str | None  # "distance" for LanceDB cosine (lower is closer); surfaced verbatim
    fts_rank: int | None
    fts_score: float | None
    fts_score_kind: str | None  # "bm25" when raw score present; null when LanceDB omits _score
    rrf_score: float
    reranker_score: float | None  # null when rerank=false


class ExplainResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc_id: str
    chunk_id: str
    source_path: str
    text: str
    score: float
    breakdown: ExplainScoreBreakdown
    file_type: str = ""
    indexed_at: str = ""
    updated_at: str = ""
    ingested_by: IngestedBy = "cli"
    language: str = ""
    metadata: dict[str, str] = Field(default_factory=dict)
    acl: list[str] | None = None
    collection: str = ""
    graph_provenance: GraphProvenanceResponse | None = None
    # g15 BE-7 — ACL provenance gate; always present on /explain (no flag required)
    acl_gate: AclGateSchema

    @classmethod
    def from_hit(cls, hit: ExplainHit) -> ExplainResult:
        """The wire form of a service hit: its scored candidate plus the gate the service built for it."""
        c = hit.candidate
        graph_prov: GraphProvenanceResponse | None = None
        if c.graph_provenance is not None:
            graph_prov = GraphProvenanceResponse.from_provenance(c.graph_provenance)
        return cls(
            doc_id=c.doc_id,
            chunk_id=c.chunk_id,
            source_path=c.source_path,
            text=c.text,
            score=_final_score(c.score_breakdown),
            breakdown=ExplainScoreBreakdown.model_validate(c.score_breakdown, from_attributes=True),
            file_type=c.file_type,
            indexed_at=c.indexed_at,
            updated_at=c.updated_at,
            ingested_by=c.ingested_by,
            language=c.language,
            metadata=c.metadata,
            acl=c.acl,
            collection=c.collection,
            graph_provenance=graph_prov,
            acl_gate=AclGateSchema(**asdict(hit.acl_gate)),
        )


class ExplainNearMiss(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc_id: str
    chunk_id: str
    source_path: str
    score: float
    breakdown: ExplainScoreBreakdown
    file_type: str = ""
    indexed_at: str = ""
    updated_at: str = ""
    ingested_by: IngestedBy = "cli"
    language: str = ""
    metadata: dict[str, str] = Field(default_factory=dict)
    acl: list[str] | None = None
    collection: str = ""
    # NOTE: no `text` field. Absence is structural.


class RoutingCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    collection: str
    centroid_score: float | None  # null for mismatched-model / no-centroid collections


class RoutingExplain(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoked: bool
    chosen_collection: str
    confidence_threshold: float
    chosen_below_threshold: bool
    candidates: list[RoutingCandidate]


def _routing_explain(record: RoutingRecord) -> RoutingExplain:
    return RoutingExplain(
        invoked=record.invoked,
        chosen_collection=record.chosen_collection,
        confidence_threshold=record.confidence_threshold,
        chosen_below_threshold=record.chosen_below_threshold,
        candidates=[
            RoutingCandidate(collection=c.collection, centroid_score=c.centroid_score) for c in record.candidates
        ],
    )


class RagFusionSubQueryResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    variant_index: int
    result_count: int
    top_doc_ids: list[str]


def _call_normaliser[**P, R](rule: Callable[P, R], *args: P.args, **kwargs: P.kwargs) -> R:
    """Run one service normaliser rule as transport parsing: its ``ServiceError`` becomes the framework's 422 ``ValueError``.

    The rule's fixed detail is the whole message, so every text lives once, in ``services/explain_command.py`` and
    ``services/search_command.py``; pydantic prefixes it with ``Value error, `` exactly as the inline ``ValueError`` did.
    """
    try:
        return rule(*args, **kwargs)
    except ServiceError as error:
        raise ValueError(error.detail) from error


class RouteRequest(BaseModel):
    query: str
    slots: int | None = None


class RouteResponse(BaseModel):
    pre_context: str | None
    pinned_names: list[str]
    routable_names: list[str]
    decomposer_invoked: bool


class ExplainRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str
    collection: str | None = None
    collections: list[str] | None = None
    top_k: int = Field(default=5, ge=1)
    rerank: bool = True
    hyde: bool = False
    rag_fusion: bool = False
    graph_mode: GraphMode | None = None
    scope_filter: str | None = None

    @field_validator("query")
    @classmethod
    def _query_nonempty(cls, v: str) -> str:
        return _call_normaliser(normalize_query, v)

    @field_validator("collection")
    @classmethod
    def _collection_nonempty(cls, v: str | None) -> str | None:
        return _call_normaliser(normalize_collection, v)

    @field_validator("collections")
    @classmethod
    def _collections_clean(cls, v: list[str] | None) -> list[str] | None:
        deduped = _call_normaliser(dedupe_collections, v)
        return None if deduped is None else list(deduped)

    @model_validator(mode="after")
    def _validate_collection_selection(self) -> ExplainRequest:
        # Neither set stays valid: explain falls back to centroid routing.
        _call_normaliser(check_explain_selection, self.collection, self.collections, rerank=self.rerank)
        return self


class ExplainResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rerank: bool
    routing: RoutingExplain | None
    collection: str = ""
    acl_filtered: bool
    results: list[ExplainResult]
    near_misses: list[ExplainNearMiss]
    excluded_collections: list[ExcludedCollectionSchema] = Field(default_factory=list)
    embedding_model: str = ""
    hyde_applied: bool = False
    stage_timings_ms: dict[str, float] | None = None
    rag_fusion_applied: bool = False
    rag_fusion_queries_used: int = 0
    rag_fusion_attempted: bool = False
    rag_fusion_failure_reason: str | None = None
    rag_fusion_sub_queries: list[RagFusionSubQueryResult] | None = None
    graph_mode_applied: GraphMode | None = None
    # BE-2 — PPR retrieval: count of seed entities matched during PPR graph walk
    ppr_entities_matched: int | None = None


def _render_near_miss(c: ScoredSearchCandidate) -> ExplainNearMiss:
    """The wire near-miss of a scored candidate: no ``text``, no gate."""
    return ExplainNearMiss(
        doc_id=c.doc_id,
        chunk_id=c.chunk_id,
        source_path=c.source_path,
        score=_final_score(c.score_breakdown),
        breakdown=ExplainScoreBreakdown.model_validate(c.score_breakdown, from_attributes=True),
        file_type=c.file_type,
        indexed_at=c.indexed_at,
        updated_at=c.updated_at,
        ingested_by=c.ingested_by,
        language=c.language,
        metadata=c.metadata,
        acl=c.acl,
        collection=c.collection,
    )


def render_explain_outcome(outcome: ExplainOutcome) -> ExplainResponse:
    """The one render from a service outcome to the explain response, called by REST and MCP.

    Every field maps one to one; nulls stay (``routing`` for a pinned call, ``stage_timings_ms`` when stage timings are off),
    results carry their ``acl_gate`` and near-misses neither ``text`` nor ``acl_gate``.  Each adapter decides how to dump
    the model (REST drops ``stage_timings_ms`` when it is ``None``).
    """
    sub_queries: list[RagFusionSubQueryResult] | None = None
    if outcome.rag_fusion_sub_queries is not None:
        sub_queries = [
            RagFusionSubQueryResult(
                variant_index=r.variant_index,
                result_count=r.result_count,
                top_doc_ids=r.top_doc_ids,
            )
            for r in outcome.rag_fusion_sub_queries
        ]
    return ExplainResponse(
        rerank=outcome.rerank,
        routing=None if outcome.routing is None else _routing_explain(outcome.routing),
        collection=outcome.collection,
        acl_filtered=outcome.acl_filtered,
        results=[ExplainResult.from_hit(h) for h in outcome.results],
        near_misses=[_render_near_miss(c) for c in outcome.near_misses],
        excluded_collections=[
            ExcludedCollectionSchema(name=e.name, reason=e.reason) for e in outcome.excluded_collections
        ],
        embedding_model=outcome.embedding_model,
        hyde_applied=outcome.hyde_applied,
        stage_timings_ms=outcome.stage_timings_ms,
        rag_fusion_applied=outcome.rag_fusion_applied,
        rag_fusion_queries_used=outcome.rag_fusion_queries_used,
        rag_fusion_attempted=outcome.rag_fusion_attempted,
        rag_fusion_failure_reason=outcome.rag_fusion_failure_reason,
        rag_fusion_sub_queries=sub_queries,
        graph_mode_applied=outcome.graph_mode_applied,
        ppr_entities_matched=outcome.ppr_entities_matched,
    )


def render_route_outcome(outcome: RouteOutcome) -> RouteResponse:
    """The one render from a route outcome to the route response, called by REST and MCP.

    Every field maps one to one; a null ``pre_context`` stays null.
    """
    return RouteResponse(
        pre_context=outcome.pre_context,
        pinned_names=outcome.pinned_names,
        routable_names=outcome.routable_names,
        decomposer_invoked=outcome.decomposer_invoked,
    )


def render_job_outcome(job: IngestJob) -> JobResponse:
    """The one render from a domain job to the job response, called by REST and MCP.

    Built from the 18 ``job_to_dict`` keys; ``result`` and ``progress`` keep their values and types.
    """
    return JobResponse(**job_to_dict(job))


def _render_key_view(view: KeyView) -> KeyResponse:
    """One key as the list row: every field maps one to one (``id`` is ``None`` for a TOML namespace token); never the token hash."""
    return KeyResponse(
        id=view.id,
        namespace=view.namespace,
        label=view.label,
        created_at=view.created_at,
        expires_at=view.expires_at,
        status=view.status,
        admin=view.admin,
    )


def render_key_create_outcome(outcome: KeysCreateOutcome) -> KeyCreateResponse:
    """The one render from a create outcome to the create response (the raw token appears only here), called by REST and MCP."""
    key = outcome.key
    return KeyCreateResponse(
        id=key.id,
        token=outcome.token,
        namespace=key.namespace,
        label=key.label,
        created_at=key.created_at,
        expires_at=key.expires_at,
        status=key.status,
        admin=key.admin,
    )


def render_key_list_outcome(outcome: KeysListOutcome) -> KeyListResponse:
    """The one render from a list outcome to the list response, called by REST and MCP."""
    return KeyListResponse(
        keys=[_render_key_view(view) for view in outcome.keys],
        hidden_revoked_count=outcome.hidden_revoked_count,
    )


def render_key_revoke_outcome(outcome: KeysRevokeOutcome) -> KeyRevokeResponse:
    """The one render from a revoke outcome to the revoke response (status ``revoked``), called by REST and MCP."""
    return KeyRevokeResponse(id=outcome.id, status="revoked")


def render_key_rotate_outcome(outcome: KeysRotateOutcome) -> KeyRotateResponse:
    """Render the new default key and the previous key's status and expiry for REST and MCP."""
    return KeyRotateResponse(
        new_key_id=outcome.new_key_id,
        token=outcome.token,
        status="active",
        old_key_id=outcome.old_key_id,
        old_key_expires_at=outcome.old_key_expires_at,
        old_key_status=outcome.old_key_status,
    )


def render_jobs_list_outcome(outcome: JobsListOutcome) -> JobListResponse:
    """The one render from a jobs list outcome to the list response, called by REST and MCP."""
    return JobListResponse(
        items=[render_job_outcome(job) for job in outcome.items],
        next_cursor=outcome.next_cursor,
        total=outcome.total,
    )


def render_documents_list_outcome(outcome: DocumentsListOutcome) -> DocumentListResponse:
    """The one render from a document list outcome to the list response, called by REST and MCP."""
    return DocumentListResponse(
        items=[DocumentInfoItem.model_validate(document, from_attributes=True) for document in outcome.items],
        next_cursor=outcome.next_cursor,
        total=outcome.total,
    )


def render_documents_expiring_outcome(outcome: DocumentsExpiringOutcome) -> ExpiringDocumentsResponse:
    """The one render from an expiring-files outcome to its response."""
    return ExpiringDocumentsResponse(
        within_hours=outcome.within_hours,
        items=[ExpiringDocumentItem.model_validate(document, from_attributes=True) for document in outcome.items],
        next_cursor=outcome.next_cursor,
        total=outcome.total,
    )
