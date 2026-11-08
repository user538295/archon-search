"""Standalone config loader for archon-search."""

from __future__ import annotations

import logging
import math
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import tomlkit

from archon_search._durable_io import atomic_write_bytes, ensure_private_dir
from archon_search.constants import (
    CONTAINER_BIND_HOST,
    CONTAINER_ENV_VAR,
    DEFAULT_CONTEXT_WINDOW,
    DEFAULT_CONTEXT_WINDOW_MAX,
    DEFAULT_DOCLING_MAX_TASKS_PER_CHILD,
    DEFAULT_DOCS_ENABLED,
    DEFAULT_FAST_MODEL,
    DEFAULT_GRACEFUL_SHUTDOWN_SECONDS,
    DEFAULT_MAX_CONCURRENT_INGEST_TASKS,
    DEFAULT_MAX_CROSS_COLLECTION_COLLECTIONS,
    DEFAULT_MAX_DISCOVERED_FILES,
    DEFAULT_MAX_FILE_MB,
    DEFAULT_MAX_REQUEST_BODY_MB,
    DEFAULT_MAX_ZIP_ENTRIES,
    DEFAULT_MAX_ZIP_UNCOMPRESSED_MB,
    DEFAULT_PARSE_TIMEOUT_SECONDS,
    DEFAULT_PARSE_TIMEOUT_SECONDS_PER_MB,
    DEFAULT_ROUTING_DESCRIPTION_WEIGHT,
    DEFAULT_VERSION_RETENTION_HOURS,
    LOG_FILE_DISABLED_WARNING,
    MAX_ROTATE_GRACE_SECONDS,
    _validate_namespace,
)
from archon_search.key_manager import namespace_token_problem
from archon_search.paths import DEFAULT_DATA_DIR_NAME, get_data_dir
from archon_search.torch_runtime import DEVICE_SETTINGS

if TYPE_CHECKING:  # pragma: no cover — import cycle guard, typing only
    from archon_search.collection_meta import CollectionMeta

_logger = logging.getLogger(__name__)

_VALID_LOG_LEVELS: frozenset[str] = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})

# ``scheme://host[:port]`` with no path, query or wildcard: the shape of a browser ``Origin`` header value.
_CORS_ORIGIN_RE = re.compile(r"https?://[A-Za-z0-9.\-\[\]:]+")


class ConfigError(Exception):
    """Raised on invalid configuration values."""


_CONFIG_FILE_NAME = "archon-search.toml"


_PROVIDER_REGISTRY: tuple[str, ...] = ("anthropic", "ollama", "openai", "claude_cli", "llama_cpp")
_VALID_PROVIDERS: frozenset[str] = frozenset(_PROVIDER_REGISTRY)
_CLAUDE_CLI_PROVIDER = "claude_cli"
OLLAMA_BASE_URL_DEFAULT: str = "http://localhost:11434"
LLAMA_CPP_BASE_URL_DEFAULT: str = "http://localhost:8080"


@dataclass
class HyDEConfig:
    enabled: bool = False
    model: str = field(default_factory=lambda: DEFAULT_FAST_MODEL)
    timeout_seconds: float = 10.0
    max_requests_per_minute: int = 60
    provider: str = "anthropic"
    ollama_base_url: str = OLLAMA_BASE_URL_DEFAULT
    llama_cpp_base_url: str = LLAMA_CPP_BASE_URL_DEFAULT
    ollama_context_tokens: int | None = None


@dataclass
class RAGFusionConfig:
    enabled: bool = False
    model: str = field(default_factory=lambda: DEFAULT_FAST_MODEL)
    timeout_seconds: float = 10.0
    max_requests_per_minute: int = 60
    num_queries: int = 2
    provider: str = "anthropic"
    ollama_base_url: str = OLLAMA_BASE_URL_DEFAULT
    llama_cpp_base_url: str = LLAMA_CPP_BASE_URL_DEFAULT
    ollama_context_tokens: int | None = None


_DESCRIPTION_DEFAULT_TIMEOUT_SECONDS: float = 30.0
_DESCRIPTION_DEFAULT_MAX_SAMPLE_CHUNKS: int = 100


@dataclass
class DescriptionConfig:
    """``[description]`` (C4): LLM-generated collection descriptions. Mirrors ``[hyde]`` except ``timeout_seconds`` and
    the missing ``max_requests_per_minute`` (generations are capped by a process-wide concurrency limit instead)."""

    enabled: bool = False
    provider: str = "anthropic"
    model: str = field(default_factory=lambda: DEFAULT_FAST_MODEL)
    ollama_base_url: str = OLLAMA_BASE_URL_DEFAULT
    llama_cpp_base_url: str = LLAMA_CPP_BASE_URL_DEFAULT
    ollama_context_tokens: int | None = None
    backfill_on_startup: bool = False
    timeout_seconds: float = _DESCRIPTION_DEFAULT_TIMEOUT_SECONDS
    """Per attempt; a cold local model can need more than the default."""
    max_sample_chunks: int = _DESCRIPTION_DEFAULT_MAX_SAMPLE_CHUNKS
    """Ceiling on the chunks sampled for one description."""
    think: bool | None = None
    """File values: ``true``, ``false`` and ``default`` (``None``: send no thinking control)."""
    include_restricted_chunks: bool = False
    """Local providers only: sample chunks that carry an ACL too. Ignored (with a startup WARNING) elsewhere."""


@dataclass
class TelemetryConfig:
    enabled: bool = False
    retention_days: int = 30
    export_enabled: bool = False
    log_dir: str = "~/.archon-search/search-logs"
    hash_doc_ids: bool = False


@dataclass
class ObservabilityConfig:
    stage_timings_enabled: bool = True
    request_id_header: str = "X-Request-ID"


@dataclass
class JobsConfig:
    max_concurrent_bulk: int = 1
    checkpoint_interval: int = 100


_BACKUP_OUTPUT_DIR_MIN_PARTS: int = 3


@dataclass
class BackupConfig:
    interval_hours: int = 0
    keep: int = 7
    exclude: list[str] = field(default_factory=list)
    output_dir: str = ""  # empty → resolved to get_data_dir() / "backups" at load time


@dataclass
class MaintenanceConfig:
    interval_hours: int = 0
    fts_optimize: bool = True
    orphan_cleanup: bool = True
    failed_ingest_retry: bool = True
    retry_max_attempts: int = 3
    retry_max_age_hours: int = 72
    exclude: list[str] = field(default_factory=list)
    prune_expired_chunks: bool = True
    graph_gc: bool = True
    """Enable the graph garbage-collection maintenance policy (E2d)."""
    version_retention_hours: int = DEFAULT_VERSION_RETENTION_HOURS
    """How long a superseded LanceDB table version is kept before a maintenance pass deletes it. Must be >= 1:
    a reader on an older version or an operator rolling back needs the window; the newest version is never removed."""


@dataclass
class AuthConfig:
    rotate_grace_seconds: int = 0


@dataclass
class McpConfig:
    enabled: bool = True


@dataclass
class IngestConfig:
    max_file_mb: int = DEFAULT_MAX_FILE_MB
    """Largest file (and largest inline document) one ingest accepts, in MiB. 0 disables the cap."""
    max_tasks_per_child: int = DEFAULT_DOCLING_MAX_TASKS_PER_CHILD
    """Files a docling parse worker handles before it is recycled. Must be >= 1 — worker exit
    is what returns the native OCR memory to the OS."""
    allowed_roots: list[str] = field(default_factory=list)
    """Absolute directories a client-supplied ingest path must lie under. Empty (the default) adds no restriction
    beyond the always-on deny list (the data directory, ``/proc``, ``/sys``, ``/dev`` and secret-named files);
    collection paths named in this file are operator-trusted and exempt (the secret deny list still applies)."""
    parse_timeout_seconds: float = DEFAULT_PARSE_TIMEOUT_SECONDS
    """Wall-clock bound on one docling (PDF / image) conversion; the parse worker is replaced on timeout.
    0 (the default) means no bound: a slow conversion is never abandoned."""
    parse_timeout_seconds_per_mb: float = DEFAULT_PARSE_TIMEOUT_SECONDS_PER_MB
    """Seconds added to a positive ``parse_timeout_seconds`` per MiB of the file being converted (0 = a flat bound).
    No effect while ``parse_timeout_seconds`` is 0."""
    max_zip_entries: int = DEFAULT_MAX_ZIP_ENTRIES
    """Most entries a zip-based Office file (docx, pptx, xlsx, epub) may hold."""
    max_zip_uncompressed_mb: int = DEFAULT_MAX_ZIP_UNCOMPRESSED_MB
    """Most uncompressed MiB a zip-based Office file may declare across its entries."""
    max_discovered_files: int = DEFAULT_MAX_DISCOVERED_FILES
    """Most files one directory ingest enumerates; a larger tree is refused."""
    max_concurrent_tasks: int = DEFAULT_MAX_CONCURRENT_INGEST_TASKS
    """Ingest jobs running at once across all collections; a further request is refused with 503 ``ingest_busy``."""


_GRAPH_BACKEND_THRESHOLD_EDGES_DEFAULT: int = 10_000
_GRAPH_LEIDEN_RESOLUTION_DEFAULT: float = 1.0
_GRAPH_MAX_COMMUNITY_SIZE_DEFAULT: int = 10
_GRAPH_COMMUNITY_SUMMARY_CHUNKS_DEFAULT: int = 3
_GRAPH_MAX_GLOBAL_CANDIDATES_DEFAULT: int = 100


@dataclass
class GraphConfig:
    enabled: bool = False
    extraction_model: str | None = None
    # BE-4 enrichment provider fields
    provider: str | None = None
    """Enrichment provider for community summarisation (BE-17/ADR 12 removed the
    relationship-labelling half). Defaults to `None` (disabled) — unlike [hyde]/[rag_fusion].provider,
    which default to "anthropic", graph enrichment has no separate `enabled` gate:
    this field IS the gate, so `None` is required to preserve the air-gap guarantee."""
    llama_cpp_base_url: str = LLAMA_CPP_BASE_URL_DEFAULT
    """Base URL for the llama_cpp enrichment provider."""
    ollama_base_url: str = OLLAMA_BASE_URL_DEFAULT
    """Base URL for the ollama enrichment provider."""
    ollama_context_tokens: int | None = None
    """Ollama context window in tokens. `None` = not configured (the consumer assumes 4096 and
    sends no `num_ctx`)."""
    extraction_timeout_seconds: float = 30.0
    """Per-request timeout (seconds) for enrichment LLM calls."""
    extraction_rate_limit_rpm: int = 60
    """Per-minute rate limit for enrichment LLM calls. Applies to the anthropic and claude_cli
    providers (account quotas); the others are not throttled."""
    extraction_token_budget: int = 1024
    """Max output tokens per enrichment LLM call; under a window it is held back from the prompt, so a higher value takes room from the passages."""
    backend_threshold_edges: int = _GRAPH_BACKEND_THRESHOLD_EDGES_DEFAULT
    # E1b community-detection fields
    leiden_resolution: float = _GRAPH_LEIDEN_RESOLUTION_DEFAULT
    """Leiden algorithm resolution parameter. Higher values → more, smaller communities."""
    max_community_size: int = _GRAPH_MAX_COMMUNITY_SIZE_DEFAULT
    """Maximum number of entities per community. Oversized communities are split
    by re-running Leiden at higher resolution (up to 5 recursion levels)."""
    community_summary_chunks: int = _GRAPH_COMMUNITY_SUMMARY_CHUNKS_DEFAULT
    """Number of MMR-selected representative chunks per community. Also used as
    the LLM context window size for optional abstractive summarisation."""
    max_global_candidates: int = _GRAPH_MAX_GLOBAL_CANDIDATES_DEFAULT
    """Operator cap on community representative chunks fed to the reranker in
    global mode. Prevents reranker overload on large corpora."""
    # E2b graph inspection fields
    max_inspection_nodes: int = 5000
    """Maximum number of nodes to return in GET /graph/{collection} responses.
    Nodes are truncated deterministically by highest salience-first sort."""
    max_cross_collection_collections: int = DEFAULT_MAX_CROSS_COLLECTION_COLLECTIONS
    """Most collection names one ``GET /graph/cross-collection`` (or MCP ``get_graph_cross_collection``) call may name."""
    max_inspection_edges: int = 25000
    """Maximum number of edges to return in GET /graph/{collection} responses.
    Edges are truncated deterministically by highest weight-first sort."""
    # E2d graph garbage-collection fields
    gc_rebuild_communities: bool = True
    """Automatically rebuild communities after graph GC removes nodes."""
    gc_rebuild_cpu_priority: str = "low"
    """CPU priority for the community rebuild thread after GC.
    Valid values: 'low' (nice 10), 'normal' (nice 0), 'high' (nice -5).
    Per-thread CPU priority reduction is a Linux-only feature; on other platforms,
    os.setpriority() affects the entire process rather than just the rebuild thread.
    A startup WARNING is logged when the GC rebuild pipeline is fully active
    (graph.enabled, graph_gc, gc_rebuild_communities all true) and running on a
    non-Linux platform."""
    # E2f synonym-detection fields
    synonym_threshold: float = 0.85
    """Cosine similarity threshold for automatic synonym detection.
    Pairs with similarity >= this value are written as synonym_of edges."""
    alias_file: str | None = None
    """Path to a TOML file of known aliases (manual synonyms).
    Entries have the form `"K8s" = "Kubernetes"`.
    When set, these pairs are written as synonym_of edges with
    extraction_method='manual'. A missing or unreadable file logs a
    WARNING and is treated as if the field is unset (handled in BE-6)."""
    enrichment_auto: bool = True
    """When True, synonym enrichment runs automatically after each ingest.
    When False, operators must trigger enrichment manually."""
    # E2h PPR retrieval-mode fields
    ppr_damping: float = 0.85
    """Damping factor for Personalised PageRank (PPR) graph traversal.
    Must be strictly in (0.0, 1.0). Higher values give more weight to the
    graph structure; lower values stay closer to the seed entities."""
    ppr_top_entities: int = 20
    """Maximum number of top-ranked entities returned by PPR before
    chunk retrieval. Must be >= 1."""
    naive_max_expansion_terms: int = 20
    """Maximum number of expansion terms added by the naive graph-expansion
    query rewriter. Must be >= 1."""
    # C5 — engine confidence knobs and torch device placement
    ner_confidence: float = 0.5
    """Minimum engine score for a span to become a node and a mention.
    Must be in the half-open range (0.0, 1.0]. Raising this starves
    relation_confidence of candidates, since relations only reference
    already-extracted spans."""
    relation_confidence: float = 0.75
    """Minimum engine score for a relation to become a typed edge. Only
    relations between spans that already cleared ner_confidence are
    candidates. Must be in the half-open range (0.0, 1.0]."""
    device: str = "cpu"
    """Torch device for the graph NER/RelEx engine: ``auto``, ``cpu``, ``mps`` or ``cuda``.
    Its own [graph] setting — never inherited from [database].device. Defaults to ``cpu``:
    the engine's guardrails are tuned for CPU and an accelerator is allowed but unmeasured."""


@dataclass
class OpenAIShimConfig:
    """Configuration for the OpenAI-compatible shim endpoint (G9).

    enabled: expose the /v1/chat/completions shim route (default: False).
    inject_citations: append source citations to the assistant reply (default: True).
    top_k: the shim's result count (default: unset, meaning `[database].top_k_return` like every other
        interface). A set value is an integer >= 1 and must not exceed `[search].top_k_max`; `load_config`
        raises `ConfigError` otherwise. The shim never takes a count from the request.
    """

    enabled: bool = False
    inject_citations: bool = True
    top_k: int | None = None


@dataclass
class SearchConfig:
    # [server]
    host: str = "127.0.0.1"
    port: int = 8765
    docs_enabled: bool = DEFAULT_DOCS_ENABLED
    """Serve the interactive ``/docs`` and ``/redoc`` pages (and leave ``/openapi.json`` public so they work)."""
    cors_origins: list[str] = field(default_factory=list)
    """Browser origins allowed to call the API cross-origin. Empty (the default) sends no CORS headers, so no page
    on another origin can use the API from a browser; the API authenticates with a Bearer header, never cookies."""
    max_request_body_mb: int = DEFAULT_MAX_REQUEST_BODY_MB
    """Largest request body the server accepts, in MiB; a larger one is refused with 413 before it is read."""
    graceful_shutdown_seconds: int = DEFAULT_GRACEFUL_SHUTDOWN_SECONDS
    """Seconds uvicorn waits for open requests (an in-flight ingest) after SIGTERM before cancelling them; keep it
    below the container runtime's stop grace period (30 s for ``docker stop``)."""
    # [database]
    db_path: str = "~/.archon-search/search"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    reranker_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    chunk_size: int = 512
    auto_reindex_on_chunk_size_change: bool = True
    device: str = "auto"
    """Torch device for the embedder and reranker: ``auto`` (cuda > mps > cpu), ``cpu``, ``mps`` or ``cuda``."""
    top_k_retrieve: int = 15
    top_k_return: int = 5
    # [database] — D6 install-time / background model validation
    validation_timeout_seconds: float = 60.0
    # [search] — multi-collection fan-out execution bounds (B3)
    max_fanout: int = 8
    fanout_leg_trim: int = 40
    fanout_timeout_seconds: float = 30.0
    # [search] — E0c operator-configurable top_k ceiling
    top_k_max: int = 100
    # [search] — ceiling on search_with_context's context_window (REST, MCP, CLI; enforced by the service, shown by /status)
    context_window_max: int = DEFAULT_CONTEXT_WINDOW_MAX
    # [routing]
    routing_shortlist_size: int = 8
    routing_confidence_threshold: float = 0.30
    routing_strategy: str = "centroid"
    routing_description_weight: float = DEFAULT_ROUTING_DESCRIPTION_WEIGHT
    # [database] — B5 incremental centroid
    centroid_recompute_threshold: int = 10_000
    # [database] — C0 tiered install profiles
    profile: str = ""
    multilingual: bool = False
    # [database] — C2 multilingual language detection
    language_detection_confidence_threshold: float = 0.7
    # [database] — C1 per-collection embedding model
    embedder_cache_size: int = 3
    eager_load_embedders: bool = False
    # [collections]
    pinned_collections: list[str] = field(default_factory=list)
    collections: list[str] = field(default_factory=list)
    watch: bool = False
    # [logging]
    level: str = "INFO"
    log_file: str = "~/.archon-search/logs/archon-search.log"
    log_format: str = "text"
    backup_count: int = 7
    # [telemetry]
    telemetry: TelemetryConfig = field(default_factory=TelemetryConfig)
    # [observability]
    observability: ObservabilityConfig = field(default_factory=ObservabilityConfig)
    # [namespaces]
    namespaces: dict[str, str] = field(default_factory=dict)
    # [hyde]
    hyde: HyDEConfig = field(default_factory=HyDEConfig)
    # [rag_fusion]
    rag_fusion: RAGFusionConfig = field(default_factory=RAGFusionConfig)
    # [description]
    description: DescriptionConfig = field(default_factory=DescriptionConfig)
    # Not a dataclass field (no annotation): it is a fact about the file, not a setting, so it stays out of equality,
    # ``asdict`` and the key-by-key config checks. ``True`` when the file has a ``[description]`` table, even one holding
    # only ``enabled = false``: the startup off-notice (S36) shows for an installation that has none.
    description_section_present = False
    # [jobs]
    jobs: JobsConfig = field(default_factory=JobsConfig)
    # [backup]
    backup: BackupConfig = field(default_factory=BackupConfig)
    # [maintenance]
    maintenance: MaintenanceConfig = field(default_factory=MaintenanceConfig)
    # [auth]
    auth: AuthConfig = field(default_factory=AuthConfig)
    # [mcp]
    mcp: McpConfig = field(default_factory=McpConfig)
    # [ingest]
    ingest: IngestConfig = field(default_factory=IngestConfig)
    # [graph]
    graph: GraphConfig = field(default_factory=GraphConfig)
    # [openai_shim]
    openai_shim: OpenAIShimConfig = field(default_factory=OpenAIShimConfig)


def resolve_active_model(meta: CollectionMeta | None, cfg: SearchConfig | None) -> str:
    """Return the embedding model a collection actually searches with.

    A collection pins its model in ``active_embedding_model``; the empty string
    (the dataclass default) means "use the global default". A missing meta record
    resolves to the global default too. Returns "" only when neither is available.
    """
    return (meta.active_embedding_model if meta is not None else "") or (
        cfg.embedding_model if cfg is not None else ""
    )


def save_config(config: SearchConfig, path: Path | str) -> None:
    """Write collections and pinned_collections back to the TOML file.

    Uses tomlkit for round-trip editing (preserves comments/formatting).
    If the file does not exist yet, creates it with the two arrays.
    """
    path = Path(path)
    if path.exists():
        text = path.read_text(encoding="utf-8")
        doc = tomlkit.parse(text)
    else:
        # Create the parent directory: neither the data dir (default config
        # location) nor an `ARCHON_SEARCH_CONFIG` / `--config` parent is
        # guaranteed to exist yet, so a first-ever `collection add` would
        # otherwise raise FileNotFoundError → 500.
        ensure_private_dir(path.parent)
        doc = tomlkit.document()

    if "collections" not in doc:
        doc.add("collections", tomlkit.table())  # type: ignore[arg-type]
    col_section = doc["collections"]
    col_section["collections"] = tomlkit.array()
    col_section["collections"].extend(config.collections)
    col_section["pinned_collections"] = tomlkit.array()
    col_section["pinned_collections"].extend(config.pinned_collections)

    atomic_write_bytes(path, tomlkit.dumps(doc).encode("utf-8"))


def _get_data_dir_or_config_error() -> Path:
    """Return `get_data_dir()`, translating its `ValueError` into `ConfigError`.

    `paths.py` raises `ValueError` to avoid importing this module; callers of
    the config API only ever catch `ConfigError`.
    """
    try:
        return get_data_dir()
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc


def _config_env_override() -> str | None:
    """Return the stripped `ARCHON_SEARCH_CONFIG` value, or ``None`` when it is unset or blank."""
    return os.environ.get("ARCHON_SEARCH_CONFIG", "").strip() or None


def get_default_config_path() -> Path:
    """Return the config file path: `ARCHON_SEARCH_CONFIG` if set, else `get_data_dir()/archon-search.toml`.

    A blank (empty or whitespace-only) `ARCHON_SEARCH_CONFIG` counts as unset — unlike
    a blank `ARCHON_SEARCH_DATA_DIR`, which `get_data_dir()` rejects.

    Raises:
        ConfigError: when `ARCHON_SEARCH_CONFIG` is unset and `get_data_dir()`
            rejects `ARCHON_SEARCH_DATA_DIR` (empty, relative, or HOME unset).
    """
    env_val = _config_env_override()
    if env_val is not None:
        expanded = os.path.expanduser(env_val)
        path = Path(expanded)
        # Relative paths are resolved against cwd (not the home directory).
        if not path.is_absolute():
            path = (Path.cwd() / path).resolve()
        return path
    return _get_data_dir_or_config_error() / _CONFIG_FILE_NAME


def warn_if_legacy_config_ignored(explicit_config: Path | str | None) -> None:
    """Log a WARNING when an upgrade leaves the config at the pre-data-dir default location.

    The default config used to be `~/.archon-search/archon-search.toml` whatever
    `ARCHON_SEARCH_DATA_DIR` said; it now follows the data dir, so with a custom
    data dir that old file is silently ignored. No-op when a config path was given
    (`explicit_config`, i.e. `--config`, or `ARCHON_SEARCH_CONFIG`), when the default
    config exists, or when HOME cannot be resolved.

    Raises:
        ConfigError: as `get_default_config_path()`.
    """
    if explicit_config or _config_env_override() is not None:
        return
    default_path = get_default_config_path()
    if default_path.exists():
        return
    try:
        legacy_path = Path.home() / DEFAULT_DATA_DIR_NAME / _CONFIG_FILE_NAME
    except RuntimeError:
        return
    if legacy_path.exists():
        _logger.warning(
            "Ignoring legacy config %s: the default config is now %s (under ARCHON_SEARCH_DATA_DIR). "
            "Move the file there, or set ARCHON_SEARCH_CONFIG=%s to keep using it.",
            legacy_path,
            default_path,
            legacy_path,
        )


def _coerce_int(value: object, field_name: str) -> int:
    """Coerce to int, rejecting bool (``int(True)`` is ``1``) and fractional floats (``int(5.9)`` truncates)."""
    message = f"Expected integer for '{field_name}', got {type(value).__name__}"
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ConfigError(message)
    if isinstance(value, float) and not value.is_integer():  # also rejects inf and nan
        raise ConfigError(message)
    try:
        return int(value)
    except ValueError as exc:
        raise ConfigError(message) from exc


def _coerce_float(value: object, field_name: str) -> float:
    """Coerce to a finite float, rejecting bool (``float(True)`` is ``1.0``) and inf/nan."""
    message = f"Expected float for '{field_name}', got {type(value).__name__}"
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ConfigError(message)
    try:
        result = float(value)
    except ValueError as exc:
        raise ConfigError(message) from exc
    except OverflowError as exc:  # float() of an int beyond float range
        raise ConfigError(f"Expected finite float for '{field_name}', got an int beyond float range") from exc
    if not math.isfinite(result):
        raise ConfigError(f"Expected finite float for '{field_name}', got {result}")
    return result


def _coerce_bounded_int(raw: object, field_name: str, *, minimum: int) -> int:
    if isinstance(raw, bool):
        raise ConfigError(f"Expected integer for '{field_name}', got bool")
    if not isinstance(raw, int):
        raise ConfigError(f"Expected integer for '{field_name}', got {type(raw).__name__}")
    if raw < minimum:
        raise ConfigError(f"'{field_name}' must be >= {minimum}, got {raw}")
    return raw


def _coerce_bounded_float(raw: object, field_name: str, *, minimum: float, maximum: float) -> float:
    """Coerce to float and validate against (minimum, maximum] — exclusive lower, inclusive upper bound."""
    value = _coerce_float(raw, field_name)
    if not (minimum < value <= maximum):
        raise ConfigError(f"{field_name} must be in ({minimum}, {maximum}], got {value}")
    return value


def _coerce_bool(value: object, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"Expected boolean for '{field_name}', got {type(value).__name__}")
    return value


def _coerce_device(raw: object, field_name: str) -> str:
    """Return *raw* if it is one of ``DEVICE_SETTINGS``, else raise ``ConfigError``."""
    if not isinstance(raw, str) or raw not in DEVICE_SETTINGS:
        raise ConfigError(f"{field_name} must be one of {list(DEVICE_SETTINGS)}, got {raw!r}")
    return raw


#: ``(section, key)`` pairs of the ONNX-providers settings the PyTorch runtime removed; each is replaced
#: by ``[section].device``.
REMOVED_KEYS: tuple[tuple[str, str], ...] = (
    ("database", "providers"),
    ("database", "reranker_providers"),
    ("graph", "providers"),
)


def _reject_removed_key(section: Mapping[str, object], key: str, section_name: str) -> None:
    """Raise ``ConfigError`` naming ``device`` when *section* still holds a removed ONNX-providers key."""
    if key in section:
        raise ConfigError(
            f"{section_name}.{key} was replaced by {section_name}.device (auto|cpu|mps|cuda); see BREAKING.md"
        )


def _reject_removed_keys(doc: Mapping[str, Mapping[str, object]]) -> None:
    """Raise ``ConfigError`` for the first ``REMOVED_KEYS`` entry *doc* still holds."""
    for section_name, key in REMOVED_KEYS:
        _reject_removed_key(doc.get(section_name, {}), key, f"[{section_name}]")


def removed_keys_in(doc: Mapping[str, Mapping[str, object]]) -> list[str]:
    """Return the ``[section].key`` names of the ``REMOVED_KEYS`` entries *doc* still holds."""
    return [f"[{section_name}].{key}" for section_name, key in REMOVED_KEYS if key in doc.get(section_name, {})]


def strip_removed_keys(doc: tomlkit.TOMLDocument) -> list[str]:
    """Delete the ``REMOVED_KEYS`` entries from *doc* in place and return their ``[section].key`` names."""
    dropped = removed_keys_in(doc)
    for section_name, key in REMOVED_KEYS:
        if key in doc.get(section_name, {}):
            del doc[section_name][key]
    return dropped


def validate_document(doc: tomlkit.TOMLDocument, *, setting: tuple[str, str] | None = None) -> None:
    """Raise ``ConfigError`` when *doc* would not load, ignoring ``REMOVED_KEYS`` entries the file still holds.

    Runs the loader's own `_apply_toml` and the config-level cross-check `_post_process_openai_shim` on a copy, so
    ``config set`` accepts exactly what ``load_config`` accepts.
    *setting* is the ``(section, key)`` just written: when it is itself a removed key the loader's
    ``ConfigError`` is raised for it, since only keys already in the file are tolerated.
    """
    if setting in REMOVED_KEYS:
        section_name, key = setting
        _reject_removed_key(doc[section_name], key, f"[{section_name}]")
    copy = tomlkit.parse(tomlkit.dumps(doc))
    strip_removed_keys(copy)
    candidate = SearchConfig()
    _apply_toml(candidate, copy)
    _post_process_openai_shim(candidate)


def _coerce_nonempty_str(raw: object, field_name: str) -> str:
    """Return the stripped string *raw*; a non-string or blank value is a ``ConfigError`` naming *field_name*."""
    if not isinstance(raw, str):
        raise ConfigError(f"Expected string for '{field_name}', got {type(raw).__name__}")
    value = raw.strip()
    if not value:
        raise ConfigError(f"{field_name} must be a non-empty string")
    return value


_THINK_DEFAULT_TEXT = "default"


def _coerce_think(raw: object, field_name: str) -> bool | None:
    """``true`` / ``false`` as given, the text ``default`` as ``None``; anything else is rejected."""
    if isinstance(raw, bool):
        return raw
    if raw == _THINK_DEFAULT_TEXT:
        return None
    raise ConfigError(f"{field_name} must be true, false or \"{_THINK_DEFAULT_TEXT}\", got {raw!r}")


def _coerce_str(value: object, field_name: str) -> str:
    try:
        return str(value)
    except Exception as exc:
        raise ConfigError(f"Expected string for '{field_name}', got {type(value).__name__}") from exc


def _coerce_str_list(value: object, field_name: str) -> list[str]:
    """Return *value* as a list of non-empty strings; anything else is a ``ConfigError``."""
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ConfigError(f"Expected a list of non-empty strings for '{field_name}'")
    return [str(item) for item in value]


def _coerce_cors_origins(value: object) -> list[str]:
    """Validate ``[server].cors_origins``: explicit ``scheme://host[:port]`` origins, never ``*``.

    The API authenticates with a Bearer header, so a browser page on another origin gets no access unless the
    operator names that origin here. A wildcard would let any page script the API from a user's browser.
    """
    origins = _coerce_str_list(value, "[server].cors_origins")
    for origin in origins:
        if not _CORS_ORIGIN_RE.fullmatch(origin):
            raise ConfigError(
                f"[server].cors_origins entries must be explicit origins like 'https://app.example.com' "
                f"(scheme://host[:port], no path, no wildcard), got {origin!r}"
            )
    return origins


def _validate_provider_config(provider: str | None, extraction_model: str | None, section: str) -> None:
    """Validate a nullable provider field, e.g. `[graph].provider`.

    Unlike `[hyde]`/`[rag_fusion]` (whose `provider` always defaults to a non-null
    `"anthropic"`), `[graph].provider` defaults to `None` — enrichment is disabled
    unless explicitly configured, preserving the air-gap guarantee. `None` bypasses
    validation entirely; a set-but-unknown provider still raises `ConfigError`.
    """
    if provider is None:
        return
    if provider not in _VALID_PROVIDERS:
        raise ConfigError(
            f"{section}.provider must be one of {sorted(_VALID_PROVIDERS)}, got {provider!r}"
        )
    if not extraction_model:
        _logger.warning(
            "%s.provider=%r is configured but %s.extraction_model is not set; "
            "graph enrichment will remain disabled until extraction_model is configured",
            section,
            provider,
            section,
        )


def load_config(path: Path | None = None, *, serve: bool = False, drop_removed_keys: bool = False) -> SearchConfig:
    """Load SearchConfig from a TOML file. Missing file returns all defaults.

    Args:
        path: Path to the TOML config file. Defaults to `get_default_config_path()`.
        serve: When True and ``ARCHON_SEARCH_CONTAINER=1``, set `host` default to `"0.0.0.0"` BEFORE TOML/env
            processing so the containerised server binds all interfaces by default. Natively the default stays
            loopback. TOML `[server].host` and `ARCHON_SEARCH_HOST` env var still override it.
        drop_removed_keys: When True, ignore the ``REMOVED_KEYS`` entries the file still holds instead of
            raising ``ConfigError`` (only the wizard, which rewrites the file, sets it).

    Env var overrides applied after TOML parsing:
        ARCHON_SEARCH_HOST: overrides `config.host` (any non-empty string).
        ARCHON_SEARCH_PORT: overrides `config.port` (validated int in 1..65535).
        ARCHON_SEARCH_DATA_DIR: when set, overrides `config.db_path`,
            `config.log_file`, and `config.telemetry.log_dir` (derived under
            the data directory). Wins over any TOML-sourced values for those
            three fields — except an explicit empty `log_file`, which is
            preserved as the file-logging-disable opt-out (S107).
    """
    if path is None:
        path = get_default_config_path()

    config = SearchConfig()
    if serve and os.environ.get(CONTAINER_ENV_VAR) == "1":
        # Inside the container the published port is only reachable through a non-loopback interface, so `serve`
        # binds all of them by default — set BEFORE TOML/env processing so those can override. Natively the
        # loopback default stands: binding every interface is an explicit operator decision.
        config.host = CONTAINER_BIND_HOST

    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        # Fall through to the env var application block — the container/serve
        # deployment path typically has no TOML file mounted.
        text = None

    if text is not None:
        try:
            doc = tomlkit.parse(text)
        except Exception as exc:
            raise ConfigError(f"Failed to parse {path}: {exc}") from exc

        if drop_removed_keys:
            strip_removed_keys(doc)
        _apply_toml(config, doc)

    _apply_env_overrides(config)
    if not config.log_file and os.environ.get("ARCHON_SEARCH_CONTAINER") != "1":
        _logger.warning(LOG_FILE_DISABLED_WARNING)
    _post_process_backup(config)
    _post_process_maintenance(config)
    _post_process_openai_shim(config)
    return config


def _apply_toml(config: SearchConfig, doc: tomlkit.TOMLDocument) -> None:
    """Apply TOML document values onto `config` in place."""
    _reject_removed_keys(doc)
    server = doc.get("server", {})
    if "host" in server:
        config.host = str(server["host"])
    if "port" in server:
        port = _coerce_int(server["port"], "port")
        if not 1 <= port <= 65535:
            raise ConfigError(f"port must be between 1 and 65535, got {port}")
        config.port = port
    if "docs_enabled" in server:
        config.docs_enabled = _coerce_bool(server["docs_enabled"], "[server].docs_enabled")
    if "cors_origins" in server:
        config.cors_origins = _coerce_cors_origins(server["cors_origins"])
    if "max_request_body_mb" in server:
        config.max_request_body_mb = _coerce_bounded_int(
            server["max_request_body_mb"], "[server].max_request_body_mb", minimum=1
        )
    if "graceful_shutdown_seconds" in server:
        config.graceful_shutdown_seconds = _coerce_bounded_int(
            server["graceful_shutdown_seconds"], "[server].graceful_shutdown_seconds", minimum=1
        )

    database = doc.get("database", {})
    if "db_path" in database:
        config.db_path = str(database["db_path"])
    if "embedding_model" in database:
        config.embedding_model = str(database["embedding_model"])
    if "reranker_model" in database:
        config.reranker_model = str(database["reranker_model"])
    if "chunk_size" in database:
        chunk_size = _coerce_int(database["chunk_size"], "chunk_size")
        if chunk_size <= 0:
            raise ConfigError(f"chunk_size must be > 0, got {chunk_size}")
        config.chunk_size = chunk_size
    if "auto_reindex_on_chunk_size_change" in database:
        config.auto_reindex_on_chunk_size_change = _coerce_bool(
            database["auto_reindex_on_chunk_size_change"], "auto_reindex_on_chunk_size_change"
        )
    if "device" in database:
        config.device = _coerce_device(database["device"], "[database].device")
    if "top_k_retrieve" in database:
        top_k_retrieve = _coerce_int(database["top_k_retrieve"], "top_k_retrieve")
        if top_k_retrieve <= 0:
            raise ConfigError(f"top_k_retrieve must be > 0, got {top_k_retrieve}")
        config.top_k_retrieve = top_k_retrieve
    if "top_k_return" in database:
        top_k_return = _coerce_int(database["top_k_return"], "top_k_return")
        if top_k_return <= 0:
            raise ConfigError(f"top_k_return must be > 0, got {top_k_return}")
        config.top_k_return = top_k_return
    if "validation_timeout_seconds" in database:
        validation_timeout = _coerce_float(
            database["validation_timeout_seconds"], "validation_timeout_seconds"
        )
        if validation_timeout > 0:
            config.validation_timeout_seconds = validation_timeout
        else:
            _logger.warning(
                "validation_timeout_seconds must be > 0, got %s; falling back to default %s",
                validation_timeout,
                config.validation_timeout_seconds,
            )
    if "centroid_recompute_threshold" in database:
        threshold = _coerce_int(database["centroid_recompute_threshold"], "centroid_recompute_threshold")
        if threshold < 1:
            raise ConfigError("centroid_recompute_threshold must be >= 1")
        config.centroid_recompute_threshold = threshold
    if "centroid_incremental_enabled" in database:
        _logger.warning(
            "centroid_incremental_enabled is deprecated and ignored; "
            "the B5 incremental centroid path is always used"
        )
    if "profile" in database:
        config.profile = str(database["profile"])
    if "multilingual" in database:
        config.multilingual = _coerce_bool(database["multilingual"], "multilingual")
    if "language_detection_confidence_threshold" in database:
        ldc_threshold = _coerce_float(
            database["language_detection_confidence_threshold"],
            "language_detection_confidence_threshold",
        )
        # 0.0 is excluded: a zero threshold would accept all detections, making it meaningless.
        if not (0.0 < ldc_threshold <= 1.0):
            raise ConfigError(
                f"language_detection_confidence_threshold must be in (0.0, 1.0], got {ldc_threshold}"
            )
        config.language_detection_confidence_threshold = ldc_threshold
    if "embedder_cache_size" in database:
        embedder_cache_size = _coerce_int(database["embedder_cache_size"], "embedder_cache_size")
        if embedder_cache_size < 1:
            raise ConfigError("embedder_cache_size must be >= 1")
        config.embedder_cache_size = embedder_cache_size
    if "eager_load_embedders" in database:
        config.eager_load_embedders = _coerce_bool(database["eager_load_embedders"], "eager_load_embedders")

    search = doc.get("search", {})
    if "max_fanout" in search:
        max_fanout = _coerce_int(search["max_fanout"], "max_fanout")
        if max_fanout < 1:
            raise ConfigError(f"max_fanout must be >= 1, got {max_fanout}")
        config.max_fanout = max_fanout
    if "fanout_leg_trim" in search:
        fanout_leg_trim = _coerce_int(search["fanout_leg_trim"], "fanout_leg_trim")
        if fanout_leg_trim < 1:
            raise ConfigError(f"fanout_leg_trim must be >= 1, got {fanout_leg_trim}")
        config.fanout_leg_trim = fanout_leg_trim
    if "fanout_timeout_seconds" in search:
        fanout_timeout_seconds = _coerce_float(
            search["fanout_timeout_seconds"], "fanout_timeout_seconds"
        )
        if fanout_timeout_seconds <= 0:
            raise ConfigError(
                f"fanout_timeout_seconds must be > 0, got {fanout_timeout_seconds}"
            )
        config.fanout_timeout_seconds = fanout_timeout_seconds
    if "top_k_max" in search:
        top_k_max = _coerce_int(search["top_k_max"], "top_k_max")
        if top_k_max <= 0:
            raise ConfigError(f"top_k_max must be > 0, got {top_k_max}")
        config.top_k_max = top_k_max
    if "context_window_max" in search:
        context_window_max = _coerce_int(search["context_window_max"], "context_window_max")
        # Floor is DEFAULT_CONTEXT_WINDOW, not 0: a ceiling below the default context_window
        # would reject every call that omits the argument.
        if context_window_max < DEFAULT_CONTEXT_WINDOW:
            raise ConfigError(f"context_window_max must be >= {DEFAULT_CONTEXT_WINDOW}, got {context_window_max}")
        config.context_window_max = context_window_max

    routing = doc.get("routing", {})
    if "routing_shortlist_size" in routing:
        routing_shortlist_size = _coerce_int(routing["routing_shortlist_size"], "routing_shortlist_size")
        if routing_shortlist_size <= 0:
            raise ConfigError(f"routing_shortlist_size must be > 0, got {routing_shortlist_size}")
        config.routing_shortlist_size = routing_shortlist_size
    if "routing_confidence_threshold" in routing:
        routing_threshold = _coerce_float(routing["routing_confidence_threshold"], "routing_confidence_threshold")
        if not 0.0 <= routing_threshold <= 1.0:
            raise ConfigError(f"routing_confidence_threshold must be in [0.0, 1.0], got {routing_threshold}")
        config.routing_confidence_threshold = routing_threshold
    if "max_parallel_collections" in routing:
        _logger.warning(
            "max_parallel_collections is deprecated and ignored; the knob was never "
            "wired into any search path. Fan-out breadth is governed by [search].max_fanout"
        )
    if "routing_strategy" in routing:
        strategy = str(routing["routing_strategy"])
        if strategy not in {"centroid", "hybrid"}:
            raise ConfigError(f"routing_strategy must be 'centroid' or 'hybrid', got {strategy!r}")
        config.routing_strategy = strategy
    if "routing_description_weight" in routing:
        description_weight = _coerce_float(routing["routing_description_weight"], "routing_description_weight")
        if not 0.0 <= description_weight <= 1.0:
            raise ConfigError(f"routing_description_weight must be in [0.0, 1.0], got {description_weight}")
        config.routing_description_weight = description_weight

    collections = doc.get("collections", {})
    if "pinned_collections" in collections:
        config.pinned_collections = list(collections["pinned_collections"])
    if "collections" in collections:
        config.collections = list(collections["collections"])
    if "watch" in collections:
        config.watch = _coerce_bool(collections["watch"], "watch")

    log_cfg = doc.get("logging", {})
    if "level" in log_cfg:
        raw_level = str(log_cfg["level"]).upper()
        if raw_level == "WARN":
            raw_level = "WARNING"
        if raw_level not in _VALID_LOG_LEVELS:
            raise ConfigError(
                f"[logging].level must be one of {sorted(_VALID_LOG_LEVELS)}, got {str(log_cfg['level'])!r}"
            )
        config.level = raw_level
    if "log_file" in log_cfg:
        config.log_file = str(log_cfg["log_file"])
    if "format" in log_cfg:
        fmt = str(log_cfg["format"])
        if fmt not in {"text", "json"}:
            raise ConfigError(f"[logging].format must be 'text' or 'json', got {fmt!r}")
        config.log_format = fmt
    if "backup_count" in log_cfg:
        bc = _coerce_int(log_cfg["backup_count"], "[logging].backup_count")
        if bc < 0:
            raise ConfigError(f"[logging].backup_count must be >= 0, got {bc}")
        config.backup_count = bc

    telemetry_cfg = doc.get("telemetry", {})
    telemetry = TelemetryConfig()
    if "enabled" in telemetry_cfg:
        telemetry.enabled = _coerce_bool(telemetry_cfg["enabled"], "[telemetry].enabled")
    if "retention_days" in telemetry_cfg:
        retention_days = _coerce_int(telemetry_cfg["retention_days"], "[telemetry].retention_days")
        if retention_days < 1:
            raise ConfigError("[telemetry].retention_days must be >= 1")
        telemetry.retention_days = retention_days
    if "export_enabled" in telemetry_cfg:
        export_enabled = _coerce_bool(
            telemetry_cfg["export_enabled"], "[telemetry].export_enabled"
        )
        if export_enabled:
            _logger.warning("telemetry: export_enabled is reserved for a future release and will be ignored")
            telemetry.export_enabled = False
        else:
            telemetry.export_enabled = export_enabled
    if "log_dir" in telemetry_cfg:
        log_dir = str(telemetry_cfg["log_dir"])
        if not log_dir:
            raise ConfigError("[telemetry].log_dir must be a non-empty string")
        telemetry.log_dir = log_dir
    if "hash_doc_ids" in telemetry_cfg:
        telemetry.hash_doc_ids = _coerce_bool(telemetry_cfg["hash_doc_ids"], "[telemetry].hash_doc_ids")
    config.telemetry = telemetry

    obs_cfg = doc.get("observability", {})
    observability = ObservabilityConfig()
    if "stage_timings_enabled" in obs_cfg:
        observability.stage_timings_enabled = _coerce_bool(
            obs_cfg["stage_timings_enabled"], "[observability].stage_timings_enabled"
        )
    if "request_id_header" in obs_cfg:
        header = str(obs_cfg["request_id_header"])
        if not header:
            raise ConfigError("[observability].request_id_header must be a non-empty string")
        observability.request_id_header = header
    config.observability = observability

    raw_ns = doc.get("namespaces", {})
    namespaces: dict[str, str] = {}
    for k, v in raw_ns.items():
        if not isinstance(v, str):
            raise ConfigError(
                "[namespaces] entries must be string key = string value; the value of each entry "
                "must be the namespace name"
            )
        try:
            _validate_namespace(v)
        except ValueError as exc:
            raise ConfigError(
                f"[namespaces] invalid namespace name {v!r}: {exc}"
            ) from exc
        # The table key IS the bearer token. TOML rejects a repeated key, so a token can never map to two
        # namespaces; what this guards is a token too weak to be a credential (an empty one would
        # authenticate an empty ``Bearer`` value). The message names the namespace, never the token.
        token_problem = namespace_token_problem(k)
        if token_problem is not None:
            raise ConfigError(f"[namespaces] the token for namespace {v!r} is not usable: {token_problem}")
        namespaces[k] = v
    config.namespaces = namespaces

    hyde_cfg = doc.get("hyde", {})
    hyde = HyDEConfig()
    if "enabled" in hyde_cfg:
        hyde.enabled = _coerce_bool(hyde_cfg["enabled"], "[hyde].enabled")
    if "model" in hyde_cfg:
        model = _coerce_str(hyde_cfg["model"], "[hyde].model")
        if not model:
            raise ConfigError("[hyde].model must be a non-empty string")
        hyde.model = model
    if "timeout_seconds" in hyde_cfg:
        timeout_seconds = _coerce_float(hyde_cfg["timeout_seconds"], "[hyde].timeout_seconds")
        if timeout_seconds <= 0:
            raise ConfigError(f"[hyde].timeout_seconds must be > 0, got {timeout_seconds}")
        hyde.timeout_seconds = timeout_seconds
    if "max_requests_per_minute" in hyde_cfg:
        max_rpm = _coerce_int(hyde_cfg["max_requests_per_minute"], "[hyde].max_requests_per_minute")
        if max_rpm < 1:
            raise ConfigError(f"[hyde].max_requests_per_minute must be >= 1, got {max_rpm}")
        hyde.max_requests_per_minute = max_rpm
    if "provider" in hyde_cfg:
        provider = _coerce_str(hyde_cfg["provider"], "[hyde].provider")
        if provider not in _VALID_PROVIDERS:
            raise ConfigError(
                f"[hyde].provider must be one of {sorted(_VALID_PROVIDERS)}, got {provider!r}"
            )
        hyde.provider = provider
    if "ollama_base_url" in hyde_cfg:
        ollama_base_url = _coerce_str(hyde_cfg["ollama_base_url"], "[hyde].ollama_base_url").strip()
        if not ollama_base_url:
            raise ConfigError("[hyde].ollama_base_url must be a non-empty string")
        hyde.ollama_base_url = ollama_base_url
    if "llama_cpp_base_url" in hyde_cfg:
        llama_cpp_base_url = _coerce_str(hyde_cfg["llama_cpp_base_url"], "[hyde].llama_cpp_base_url").strip()
        if not llama_cpp_base_url:
            raise ConfigError("[hyde].llama_cpp_base_url must be a non-empty string")
        hyde.llama_cpp_base_url = llama_cpp_base_url
    if "ollama_context_tokens" in hyde_cfg:
        hyde.ollama_context_tokens = _coerce_bounded_int(
            hyde_cfg["ollama_context_tokens"], "[hyde].ollama_context_tokens", minimum=1
        )
    config.hyde = hyde

    rag_fusion_cfg = doc.get("rag_fusion", {})
    rag_fusion = RAGFusionConfig()
    if "enabled" in rag_fusion_cfg:
        rag_fusion.enabled = _coerce_bool(rag_fusion_cfg["enabled"], "[rag_fusion].enabled")
    if "model" in rag_fusion_cfg:
        model = _coerce_str(rag_fusion_cfg["model"], "[rag_fusion].model")
        if not model:
            raise ConfigError("[rag_fusion].model must be a non-empty string")
        rag_fusion.model = model
    if "timeout_seconds" in rag_fusion_cfg:
        timeout_seconds = _coerce_float(rag_fusion_cfg["timeout_seconds"], "[rag_fusion].timeout_seconds")
        if timeout_seconds <= 0:
            raise ConfigError(f"[rag_fusion].timeout_seconds must be > 0, got {timeout_seconds}")
        rag_fusion.timeout_seconds = timeout_seconds
    if "max_requests_per_minute" in rag_fusion_cfg:
        max_rpm = _coerce_int(rag_fusion_cfg["max_requests_per_minute"], "[rag_fusion].max_requests_per_minute")
        if max_rpm < 1:
            raise ConfigError(f"[rag_fusion].max_requests_per_minute must be >= 1, got {max_rpm}")
        rag_fusion.max_requests_per_minute = max_rpm
    if "num_queries" in rag_fusion_cfg:
        num_queries = _coerce_int(rag_fusion_cfg["num_queries"], "[rag_fusion].num_queries")
        if num_queries < 1 or num_queries > 5:
            raise ConfigError(f"[rag_fusion].num_queries must be between 1 and 5, got {num_queries}")
        if num_queries == 1:
            _logger.warning(
                "[rag_fusion].num_queries = 1: LLM overhead rarely justifies a single variant; consider num_queries >= 2"
            )
        rag_fusion.num_queries = num_queries
    if "provider" in rag_fusion_cfg:
        provider = _coerce_str(rag_fusion_cfg["provider"], "[rag_fusion].provider")
        if provider not in _VALID_PROVIDERS:
            raise ConfigError(
                f"[rag_fusion].provider must be one of {sorted(_VALID_PROVIDERS)}, got {provider!r}"
            )
        rag_fusion.provider = provider
    if "ollama_base_url" in rag_fusion_cfg:
        ollama_base_url = _coerce_str(rag_fusion_cfg["ollama_base_url"], "[rag_fusion].ollama_base_url").strip()
        if not ollama_base_url:
            raise ConfigError("[rag_fusion].ollama_base_url must be a non-empty string")
        rag_fusion.ollama_base_url = ollama_base_url
    if "llama_cpp_base_url" in rag_fusion_cfg:
        llama_cpp_base_url = _coerce_str(
            rag_fusion_cfg["llama_cpp_base_url"], "[rag_fusion].llama_cpp_base_url"
        ).strip()
        if not llama_cpp_base_url:
            raise ConfigError("[rag_fusion].llama_cpp_base_url must be a non-empty string")
        rag_fusion.llama_cpp_base_url = llama_cpp_base_url
    if "ollama_context_tokens" in rag_fusion_cfg:
        rag_fusion.ollama_context_tokens = _coerce_bounded_int(
            rag_fusion_cfg["ollama_context_tokens"], "[rag_fusion].ollama_context_tokens", minimum=1
        )
    config.rag_fusion = rag_fusion

    description_cfg = doc.get("description", {})
    description = DescriptionConfig()
    if "enabled" in description_cfg:
        description.enabled = _coerce_bool(description_cfg["enabled"], "[description].enabled")
    if "provider" in description_cfg:
        provider = _coerce_nonempty_str(description_cfg["provider"], "[description].provider")
        if provider not in _VALID_PROVIDERS:
            raise ConfigError(
                f"[description].provider must be one of {sorted(_VALID_PROVIDERS)}, got {provider!r}"
            )
        description.provider = provider
    if "model" in description_cfg:
        description.model = _coerce_nonempty_str(description_cfg["model"], "[description].model")
    if "ollama_base_url" in description_cfg:
        description.ollama_base_url = _coerce_nonempty_str(
            description_cfg["ollama_base_url"], "[description].ollama_base_url"
        )
    if "llama_cpp_base_url" in description_cfg:
        description.llama_cpp_base_url = _coerce_nonempty_str(
            description_cfg["llama_cpp_base_url"], "[description].llama_cpp_base_url"
        )
    if "ollama_context_tokens" in description_cfg:
        description.ollama_context_tokens = _coerce_bounded_int(
            description_cfg["ollama_context_tokens"], "[description].ollama_context_tokens", minimum=1
        )
    if "backfill_on_startup" in description_cfg:
        description.backfill_on_startup = _coerce_bool(
            description_cfg["backfill_on_startup"], "[description].backfill_on_startup"
        )
    if "timeout_seconds" in description_cfg:
        timeout_seconds = _coerce_float(description_cfg["timeout_seconds"], "[description].timeout_seconds")
        if timeout_seconds <= 0:
            raise ConfigError(f"[description].timeout_seconds must be > 0, got {timeout_seconds}")
        description.timeout_seconds = timeout_seconds
    if "max_sample_chunks" in description_cfg:
        description.max_sample_chunks = _coerce_bounded_int(
            description_cfg["max_sample_chunks"], "[description].max_sample_chunks", minimum=1
        )
    if "think" in description_cfg:
        description.think = _coerce_think(description_cfg["think"], "[description].think")
    if "include_restricted_chunks" in description_cfg:
        description.include_restricted_chunks = _coerce_bool(
            description_cfg["include_restricted_chunks"], "[description].include_restricted_chunks"
        )
    config.description = description
    config.description_section_present = "description" in doc

    jobs_cfg = doc.get("jobs", {})
    jobs = JobsConfig()
    if "max_concurrent_bulk" in jobs_cfg:
        max_concurrent_bulk = _coerce_int(jobs_cfg["max_concurrent_bulk"], "[jobs].max_concurrent_bulk")
        if max_concurrent_bulk <= 0:
            raise ConfigError(f"[jobs].max_concurrent_bulk must be > 0, got {max_concurrent_bulk}")
        jobs.max_concurrent_bulk = max_concurrent_bulk
    if "checkpoint_interval" in jobs_cfg:
        checkpoint_interval = _coerce_int(jobs_cfg["checkpoint_interval"], "[jobs].checkpoint_interval")
        if checkpoint_interval <= 0:
            raise ConfigError(f"[jobs].checkpoint_interval must be > 0, got {checkpoint_interval}")
        jobs.checkpoint_interval = checkpoint_interval
    config.jobs = jobs

    backup_cfg = doc.get("backup", {})
    backup = BackupConfig()
    if "interval_hours" in backup_cfg:
        interval_hours = _coerce_int(backup_cfg["interval_hours"], "[backup].interval_hours")
        if interval_hours < 0:
            raise ConfigError(f"[backup].interval_hours must be >= 0, got {interval_hours}")
        backup.interval_hours = interval_hours
    if "keep" in backup_cfg:
        keep = _coerce_int(backup_cfg["keep"], "[backup].keep")
        if keep < 0:
            raise ConfigError(f"[backup].keep must be >= 0, got {keep}")
        backup.keep = keep
    if "exclude" in backup_cfg:
        backup.exclude = [str(p) for p in backup_cfg["exclude"]]
    if "output_dir" in backup_cfg:
        backup.output_dir = _coerce_str(backup_cfg["output_dir"], "[backup].output_dir")
    config.backup = backup

    maintenance_cfg = doc.get("maintenance", {})
    maintenance = MaintenanceConfig()
    if "interval_hours" in maintenance_cfg:
        maint_interval_hours = _coerce_int(maintenance_cfg["interval_hours"], "[maintenance].interval_hours")
        if maint_interval_hours < 0:
            raise ConfigError(f"[maintenance].interval_hours must be >= 0, got {maint_interval_hours}")
        maintenance.interval_hours = maint_interval_hours
    if "fts_optimize" in maintenance_cfg:
        maintenance.fts_optimize = _coerce_bool(maintenance_cfg["fts_optimize"], "[maintenance].fts_optimize")
    if "orphan_cleanup" in maintenance_cfg:
        maintenance.orphan_cleanup = _coerce_bool(maintenance_cfg["orphan_cleanup"], "[maintenance].orphan_cleanup")
    if "failed_ingest_retry" in maintenance_cfg:
        maintenance.failed_ingest_retry = _coerce_bool(
            maintenance_cfg["failed_ingest_retry"], "[maintenance].failed_ingest_retry"
        )
    if "retry_max_attempts" in maintenance_cfg:
        retry_max_attempts = _coerce_int(maintenance_cfg["retry_max_attempts"], "[maintenance].retry_max_attempts")
        if retry_max_attempts < 1:
            raise ConfigError(f"[maintenance].retry_max_attempts must be >= 1, got {retry_max_attempts}")
        maintenance.retry_max_attempts = retry_max_attempts
    if "retry_max_age_hours" in maintenance_cfg:
        retry_max_age_hours = _coerce_int(
            maintenance_cfg["retry_max_age_hours"], "[maintenance].retry_max_age_hours"
        )
        if retry_max_age_hours < 0:
            raise ConfigError(f"[maintenance].retry_max_age_hours must be >= 0, got {retry_max_age_hours}")
        maintenance.retry_max_age_hours = retry_max_age_hours
    if "exclude" in maintenance_cfg:
        maintenance.exclude = [str(p) for p in maintenance_cfg["exclude"]]
    if "prune_expired_chunks" in maintenance_cfg:
        maintenance.prune_expired_chunks = _coerce_bool(
            maintenance_cfg["prune_expired_chunks"], "[maintenance].prune_expired_chunks"
        )
    if "graph_gc" in maintenance_cfg:
        maintenance.graph_gc = _coerce_bool(maintenance_cfg["graph_gc"], "[maintenance].graph_gc")
    if "version_retention_hours" in maintenance_cfg:
        version_retention_hours = _coerce_int(
            maintenance_cfg["version_retention_hours"], "[maintenance].version_retention_hours"
        )
        if version_retention_hours < 1:
            raise ConfigError(f"[maintenance].version_retention_hours must be >= 1, got {version_retention_hours}")
        maintenance.version_retention_hours = version_retention_hours
    config.maintenance = maintenance

    auth_cfg = doc.get("auth", {})
    auth = AuthConfig()
    if "rotate_grace_seconds" in auth_cfg:
        grace = _coerce_int(auth_cfg["rotate_grace_seconds"], "[auth].rotate_grace_seconds")
        if grace < 0:
            raise ConfigError(f"[auth].rotate_grace_seconds must be >= 0, got {grace}")
        if grace > MAX_ROTATE_GRACE_SECONDS:
            raise ConfigError(f"[auth].rotate_grace_seconds must be <= {MAX_ROTATE_GRACE_SECONDS}, got {grace}")
        auth.rotate_grace_seconds = grace
    config.auth = auth

    mcp_cfg = doc.get("mcp", {})
    mcp = McpConfig()
    if "enabled" in mcp_cfg:
        mcp.enabled = _coerce_bool(mcp_cfg["enabled"], "[mcp].enabled")
    config.mcp = mcp

    ingest_cfg = doc.get("ingest", {})
    ingest = IngestConfig()
    if "max_file_mb" in ingest_cfg:
        raw = ingest_cfg["max_file_mb"]
        # _coerce_int not used here: it accepts integral floats (5.0 → 5) and numeric strings
        # ("5" → 5), but the spec requires a TOML integer here — any float or string is a ConfigError.
        if not isinstance(raw, int) or isinstance(raw, bool):
            raise ConfigError(
                f"Expected integer for '[ingest].max_file_mb', got {type(raw).__name__}"
            )
        if raw < 0:
            raise ConfigError(
                f"[ingest].max_file_mb must be >= 0, got {raw}"
            )
        ingest.max_file_mb = raw
    if "max_tasks_per_child" in ingest_cfg:
        raw_tasks = ingest_cfg["max_tasks_per_child"]
        # Same strictness as max_file_mb above: no silent float/string coercion, and bool is
        # rejected explicitly because it is an int subclass in Python.
        if not isinstance(raw_tasks, int) or isinstance(raw_tasks, bool):
            raise ConfigError(
                f"Expected integer for '[ingest].max_tasks_per_child', "
                f"got {type(raw_tasks).__name__}"
            )
        if raw_tasks < 1:
            raise ConfigError(
                f"[ingest].max_tasks_per_child must be >= 1, got {raw_tasks}"
            )
        ingest.max_tasks_per_child = raw_tasks
    if "allowed_roots" in ingest_cfg:
        ingest.allowed_roots = _coerce_str_list(ingest_cfg["allowed_roots"], "[ingest].allowed_roots")
        for root in ingest.allowed_roots:
            if not Path(root).expanduser().is_absolute():
                raise ConfigError(f"[ingest].allowed_roots entries must be absolute paths, got {root!r}")
    if "parse_timeout_seconds" in ingest_cfg:
        parse_timeout = _coerce_float(ingest_cfg["parse_timeout_seconds"], "[ingest].parse_timeout_seconds")
        if parse_timeout < 0:
            raise ConfigError(f"[ingest].parse_timeout_seconds must be >= 0, got {parse_timeout}")
        ingest.parse_timeout_seconds = parse_timeout
    if "parse_timeout_seconds_per_mb" in ingest_cfg:
        per_mb = _coerce_float(ingest_cfg["parse_timeout_seconds_per_mb"], "[ingest].parse_timeout_seconds_per_mb")
        if per_mb < 0:
            raise ConfigError(f"[ingest].parse_timeout_seconds_per_mb must be >= 0, got {per_mb}")
        ingest.parse_timeout_seconds_per_mb = per_mb
    if "max_zip_entries" in ingest_cfg:
        ingest.max_zip_entries = _coerce_bounded_int(ingest_cfg["max_zip_entries"], "[ingest].max_zip_entries", minimum=1)
    if "max_zip_uncompressed_mb" in ingest_cfg:
        ingest.max_zip_uncompressed_mb = _coerce_bounded_int(
            ingest_cfg["max_zip_uncompressed_mb"], "[ingest].max_zip_uncompressed_mb", minimum=1
        )
    if "max_discovered_files" in ingest_cfg:
        ingest.max_discovered_files = _coerce_bounded_int(
            ingest_cfg["max_discovered_files"], "[ingest].max_discovered_files", minimum=1
        )
    if "max_concurrent_tasks" in ingest_cfg:
        ingest.max_concurrent_tasks = _coerce_bounded_int(
            ingest_cfg["max_concurrent_tasks"], "[ingest].max_concurrent_tasks", minimum=1
        )
    config.ingest = ingest

    graph_cfg = doc.get("graph", {})
    graph = GraphConfig()
    if "enabled" in graph_cfg:
        graph.enabled = _coerce_bool(graph_cfg["enabled"], "[graph].enabled")
    if "extraction_model" in graph_cfg:
        extraction_model = _coerce_str(graph_cfg["extraction_model"], "[graph].extraction_model")
        if not extraction_model:
            raise ConfigError("[graph].extraction_model must be a non-empty string when set")
        graph.extraction_model = extraction_model
    if "backend_threshold_edges" in graph_cfg:
        raw_threshold = graph_cfg["backend_threshold_edges"]
        # Reject booleans and non-integers explicitly: bool is a subclass of int in Python,
        # so isinstance alone is not enough. _coerce_int would accept integral floats
        # (10000.0 → 10000) and numeric strings, so we require a TOML integer with an
        # isinstance guard instead (same pattern as max_file_mb).
        if not isinstance(raw_threshold, int) or isinstance(raw_threshold, bool):
            raise ConfigError(
                f"Expected integer for '[graph].backend_threshold_edges', got {type(raw_threshold).__name__}"
            )
        if raw_threshold < 1:
            raise ConfigError(
                f"[graph].backend_threshold_edges must be >= 1, got {raw_threshold}"
            )
        graph.backend_threshold_edges = raw_threshold
    if "leiden_resolution" in graph_cfg:
        leiden_resolution = _coerce_float(
            graph_cfg["leiden_resolution"], "[graph].leiden_resolution"
        )
        if leiden_resolution <= 0:
            raise ConfigError(
                f"[graph].leiden_resolution must be > 0, got {leiden_resolution}"
            )
        graph.leiden_resolution = leiden_resolution
    if "max_community_size" in graph_cfg:
        graph.max_community_size = _coerce_bounded_int(
            graph_cfg["max_community_size"], "[graph].max_community_size", minimum=1
        )
    if "community_summary_chunks" in graph_cfg:
        graph.community_summary_chunks = _coerce_bounded_int(
            graph_cfg["community_summary_chunks"], "[graph].community_summary_chunks", minimum=1
        )
    if "max_global_candidates" in graph_cfg:
        graph.max_global_candidates = _coerce_bounded_int(
            graph_cfg["max_global_candidates"], "[graph].max_global_candidates", minimum=1
        )
    if "max_inspection_nodes" in graph_cfg:
        graph.max_inspection_nodes = _coerce_bounded_int(
            graph_cfg["max_inspection_nodes"], "[graph].max_inspection_nodes", minimum=1
        )
    if "max_cross_collection_collections" in graph_cfg:
        graph.max_cross_collection_collections = _coerce_bounded_int(
            graph_cfg["max_cross_collection_collections"], "[graph].max_cross_collection_collections", minimum=2
        )
    if "max_inspection_edges" in graph_cfg:
        graph.max_inspection_edges = _coerce_bounded_int(
            graph_cfg["max_inspection_edges"], "[graph].max_inspection_edges", minimum=1
        )
    if "gc_rebuild_communities" in graph_cfg:
        graph.gc_rebuild_communities = _coerce_bool(
            graph_cfg["gc_rebuild_communities"], "[graph].gc_rebuild_communities"
        )
    if "gc_rebuild_cpu_priority" in graph_cfg:
        raw_priority = _coerce_str(graph_cfg["gc_rebuild_cpu_priority"], "[graph].gc_rebuild_cpu_priority")
        if raw_priority not in {"low", "normal", "high"}:
            raise ConfigError(
                f"[graph].gc_rebuild_cpu_priority must be 'low', 'normal', or 'high', got {raw_priority!r}"
            )
        graph.gc_rebuild_cpu_priority = raw_priority
    if "synonym_threshold" in graph_cfg:
        graph.synonym_threshold = _coerce_bounded_float(
            graph_cfg["synonym_threshold"], "[graph].synonym_threshold", minimum=0.0, maximum=1.0
        )
    if "alias_file" in graph_cfg:
        raw_af = graph_cfg["alias_file"]
        if not isinstance(raw_af, str):
            raise ConfigError(f"Expected string for '[graph].alias_file', got {type(raw_af).__name__}")
        if not raw_af.strip():
            raise ConfigError("[graph].alias_file must not be empty when set")
        graph.alias_file = raw_af.strip()
    if "enrichment_auto" in graph_cfg:
        graph.enrichment_auto = _coerce_bool(graph_cfg["enrichment_auto"], "[graph].enrichment_auto")
    if "ppr_damping" in graph_cfg:
        ppr_damping = _coerce_float(graph_cfg["ppr_damping"], "[graph].ppr_damping")
        if not (0.0 < ppr_damping < 1.0):
            raise ConfigError(
                f"[graph].ppr_damping must be in (0.0, 1.0) exclusive, got {ppr_damping}"
            )
        graph.ppr_damping = ppr_damping
    if "ppr_top_entities" in graph_cfg:
        graph.ppr_top_entities = _coerce_bounded_int(
            graph_cfg["ppr_top_entities"], "[graph].ppr_top_entities", minimum=1
        )
    if "naive_max_expansion_terms" in graph_cfg:
        graph.naive_max_expansion_terms = _coerce_bounded_int(
            graph_cfg["naive_max_expansion_terms"], "[graph].naive_max_expansion_terms", minimum=1
        )
    if "ner_confidence" in graph_cfg:
        graph.ner_confidence = _coerce_bounded_float(
            graph_cfg["ner_confidence"], "[graph].ner_confidence", minimum=0.0, maximum=1.0
        )
    if "relation_confidence" in graph_cfg:
        graph.relation_confidence = _coerce_bounded_float(
            graph_cfg["relation_confidence"], "[graph].relation_confidence", minimum=0.0, maximum=1.0
        )
    if "device" in graph_cfg:
        graph.device = _coerce_device(graph_cfg["device"], "[graph].device")
    if "provider" in graph_cfg:
        graph.provider = _coerce_str(graph_cfg["provider"], "[graph].provider")
    if "llama_cpp_base_url" in graph_cfg:
        llama_cpp_base_url = _coerce_str(
            graph_cfg["llama_cpp_base_url"], "[graph].llama_cpp_base_url"
        ).strip()
        if not llama_cpp_base_url:
            raise ConfigError("[graph].llama_cpp_base_url must be a non-empty string")
        graph.llama_cpp_base_url = llama_cpp_base_url
    if "ollama_base_url" in graph_cfg:
        ollama_base_url = _coerce_str(graph_cfg["ollama_base_url"], "[graph].ollama_base_url").strip()
        if not ollama_base_url:
            raise ConfigError("[graph].ollama_base_url must be a non-empty string")
        graph.ollama_base_url = ollama_base_url
    if "ollama_context_tokens" in graph_cfg:
        graph.ollama_context_tokens = _coerce_bounded_int(
            graph_cfg["ollama_context_tokens"], "[graph].ollama_context_tokens", minimum=1
        )
    if "extraction_timeout_seconds" in graph_cfg:
        extraction_timeout_seconds = _coerce_float(
            graph_cfg["extraction_timeout_seconds"], "[graph].extraction_timeout_seconds"
        )
        if extraction_timeout_seconds <= 0:
            raise ConfigError(
                f"[graph].extraction_timeout_seconds must be > 0, got {extraction_timeout_seconds}"
            )
        graph.extraction_timeout_seconds = extraction_timeout_seconds
    if "extraction_rate_limit_rpm" in graph_cfg:
        extraction_rate_limit_rpm = _coerce_int(
            graph_cfg["extraction_rate_limit_rpm"], "[graph].extraction_rate_limit_rpm"
        )
        if extraction_rate_limit_rpm < 1:
            raise ConfigError(
                f"[graph].extraction_rate_limit_rpm must be >= 1, got {extraction_rate_limit_rpm}"
            )
        graph.extraction_rate_limit_rpm = extraction_rate_limit_rpm
    if "extraction_token_budget" in graph_cfg:
        extraction_token_budget = _coerce_int(
            graph_cfg["extraction_token_budget"], "[graph].extraction_token_budget"
        )
        if extraction_token_budget < 1:
            raise ConfigError(
                f"[graph].extraction_token_budget must be >= 1, got {extraction_token_budget}"
            )
        graph.extraction_token_budget = extraction_token_budget
    if graph.provider == _CLAUDE_CLI_PROVIDER and graph.extraction_model is None:
        # As for [hyde]/[rag_fusion]: the Claude Code program picks its own model, so a missing one is not an error
        # and the enrichment gate (provider and model set) opens. The client sends no --model for this value.
        graph.extraction_model = DEFAULT_FAST_MODEL
    _validate_provider_config(graph.provider, graph.extraction_model, "[graph]")
    config.graph = graph

    openai_shim_cfg = doc.get("openai_shim", {})
    openai_shim = OpenAIShimConfig()
    if "enabled" in openai_shim_cfg:
        openai_shim.enabled = _coerce_bool(openai_shim_cfg["enabled"], "[openai_shim].enabled")
    if "inject_citations" in openai_shim_cfg:
        openai_shim.inject_citations = _coerce_bool(
            openai_shim_cfg["inject_citations"], "[openai_shim].inject_citations"
        )
    if "top_k" in openai_shim_cfg:
        openai_shim.top_k = _coerce_bounded_int(openai_shim_cfg["top_k"], "[openai_shim].top_k", minimum=1)
    config.openai_shim = openai_shim


def _post_process_openai_shim(config: SearchConfig) -> None:
    """Cross-check `[openai_shim].top_k` against `[search].top_k_max` once both sections are loaded."""
    shim_top_k = config.openai_shim.top_k
    if shim_top_k is not None and shim_top_k > config.top_k_max:
        raise ConfigError(f"[openai_shim].top_k must be <= [search].top_k_max ({config.top_k_max}), got {shim_top_k}")


def _post_process_maintenance(config: SearchConfig) -> None:
    """Validate and warn on maintenance config after TOML + env overrides are applied."""
    if config.maintenance.retry_max_age_hours == 0:
        _logger.warning(
            "[maintenance].retry_max_age_hours = 0: retry is disabled — each maintenance pass marks the failed "
            "ingest jobs of every file whose newest job failed FAILED_EXPIRED (those on excluded collections, "
            "and failures superseded by a newer pending, running, successful or client-cancelled job of the same "
            "file, stay FAILED)"
        )


def warn_gc_cpu_priority(config: SearchConfig) -> None:
    """Log a WARNING when gc_rebuild_cpu_priority is not 'normal' on a non-Linux platform.

    Per-thread CPU priority reduction via ``os.setpriority(os.PRIO_PROCESS, ...)``
    is a Linux-only feature.  On macOS, BSD, and Windows the setting is a no-op
    and operators should be alerted at startup so they are not surprised by
    the lack of effect.

    Call this from the server lifespan after config is loaded.
    """
    if (
        config.graph.enabled
        and config.maintenance.graph_gc
        and config.graph.gc_rebuild_communities
        and config.graph.gc_rebuild_cpu_priority != "normal"
        and sys.platform != "linux"
    ):
        _logger.warning(
            "[graph].gc_rebuild_cpu_priority = %r but per-thread CPU priority reduction "
            "is only supported on Linux; on this platform, os.setpriority() would affect "
            "the entire process. Setting will have no per-thread effect on %r",
            config.graph.gc_rebuild_cpu_priority,
            sys.platform,
        )


def _post_process_backup(config: SearchConfig) -> None:
    """Resolve and validate backup config after TOML + env overrides are applied."""
    default_output_dir = str(get_data_dir() / "backups")

    # Resolve empty output_dir to the default path.
    if not config.backup.output_dir:
        config.backup.output_dir = default_output_dir

    # Guard against near-root paths that could cause rotation to scan root-level dirs.
    output_path = Path(config.backup.output_dir)
    if len(output_path.parts) < _BACKUP_OUTPUT_DIR_MIN_PARTS:
        _logger.error(
            "[backup].output_dir %r has fewer than %d path components; "
            "falling back to default %r to prevent near-root directory scanning",
            config.backup.output_dir,
            _BACKUP_OUTPUT_DIR_MIN_PARTS,
            default_output_dir,
        )
        config.backup.output_dir = default_output_dir

    # Warn when rotation is effectively disabled while backups are enabled.
    if config.backup.interval_hours > 0 and config.backup.keep == 0:
        _logger.warning(
            "[backup] interval_hours=%d but keep=0: rotation is disabled; "
            "backup archives will accumulate without limit (unbounded disk growth risk)",
            config.backup.interval_hours,
        )


def _apply_env_overrides(config: SearchConfig) -> None:
    """Apply `ARCHON_SEARCH_*` env var overrides onto `config` in place.

    Precedence: env > TOML > dataclass default.

    Raises:
        ConfigError: on non-int or out-of-range `ARCHON_SEARCH_PORT`,
            or on misconfigured `ARCHON_SEARCH_DATA_DIR` (empty, relative,
            or otherwise rejected by `get_data_dir()`).
    """
    host_env = os.environ.get("ARCHON_SEARCH_HOST")
    if host_env:
        # Any non-empty string is a valid host at config time; empty string is
        # treated as "not set" (skip override) and preserves the existing value.
        config.host = host_env

    port_env = os.environ.get("ARCHON_SEARCH_PORT")
    if port_env:
        try:
            port = int(port_env)
        except ValueError as exc:
            raise ConfigError(
                f"ARCHON_SEARCH_PORT must be an integer, got {port_env!r}"
            ) from exc
        if not 1 <= port <= 65535:
            raise ConfigError(
                f"ARCHON_SEARCH_PORT must be between 1 and 65535, got {port}"
            )
        config.port = port

    # ARCHON_SEARCH_DATA_DIR override. Only the three TOML-backed config
    # fields are overridden here. The other four runtime-state paths in the
    # plan's "Path derivations" table (key file, jobs file, fasttext models,
    # ingest history) are non-config: their domain modules call
    # `get_data_dir()` lazily at use sites in Tasks 2.3–2.6, not here.
    #
    # The env var name is duplicated as a literal string — `paths.py` defines
    # the same string as a private `_ENV_VAR` constant, but env var names are
    # the operator-facing public contract and the codebase consistently
    # hardcodes them rather than centralising. Keep both in sync if you ever
    # rename — `ARCHON_SEARCH_DATA_DIR` is the canonical operator-facing name.
    #
    # `get_data_dir()` reads the env var itself and raises `ValueError` on
    # misconfiguration (empty, relative, HOME-unset with `~`). The
    # `is not None` check distinguishes "unset" (skip override, fall back to
    # TOML/default) from "set to empty" (loud error). DATA_DIR's strictness
    # is intentionally asymmetric with HOST/PORT (which silently skip empty
    # strings): an empty DATA_DIR in a container is almost certainly an
    # operator error worth surfacing. We translate `ValueError` →
    # `ConfigError` so callers of `load_config()` only catch one type.
    if os.environ.get("ARCHON_SEARCH_DATA_DIR") is not None:
        data_dir = _get_data_dir_or_config_error()
        # Path suffixes must match `SearchConfig`'s dataclass defaults
        # (search / logs/archon-search.log / search-logs); the plan's
        # "Path derivations" table is the canonical source of truth.
        config.db_path = str(data_dir / "search")
        # S107: preserve an explicit empty log_file (file-logging disable
        # opt-out) — only relocate a non-empty path under DATA_DIR.
        if config.log_file:
            config.log_file = str(data_dir / "logs" / "archon-search.log")
        config.telemetry.log_dir = str(data_dir / "search-logs")
