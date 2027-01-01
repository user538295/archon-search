"""Standalone constants for archon-search — defined independently of archon.ai.constants."""

import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, Literal, get_args

# The graph retrieval modes a search or explain request may name; REST's OpenAPI enum is these four values.
GraphMode = Literal["naive", "local", "global", "ppr"]
VALID_GRAPH_MODES: Final[tuple[GraphMode, ...]] = get_args(GraphMode)

# Where a chunk's ACL rule came from; any other stored string is shown as ``None`` on the wire.
VALID_ACL_SOURCES: Final[frozenset[str]] = frozenset({"frontmatter", "sidecar", "collection_default"})

# Inclusive bounds of a TTL in seconds (a collection's default expiry and a chunk's) on every interface: 1 to int32 max.
TTL_SECONDS_MIN: Final[int] = 1
TTL_SECONDS_MAX: Final[int] = 2**31 - 1
# Limits of an ingest's ``chunk_scopes``: tags per request, characters per tag.
INGEST_SCOPES_MAX_ITEMS: Final[int] = 100
INGEST_SCOPE_MAX_LEN: Final[int] = 255
# The folder pattern that selects every file, the same as no pattern.
INGEST_ALL_FILES_GLOB: Final[str] = "**/*"
# How long one progress report of a waiting ingest may take before no more are sent.
INGEST_PROGRESS_TIMEOUT_S: Final[float] = 5.0

# Lowest per-request ``top_k`` a search accepts.
TOP_K_MIN: Final[int] = 1

# The window of the expiring-files list, in hours from now: the default and the accepted bounds on every interface.
EXPIRING_DEFAULT_WITHIN_HOURS: Final[int] = 24
EXPIRING_MIN_WITHIN_HOURS: Final[int] = 1
EXPIRING_MAX_WITHIN_HOURS: Final[int] = 365 * 24

# Overall wall-clock budget of one search request on every interface.
# TODO: make configurable via config.py (see ROUTING_TIMEOUT_SECONDS for parity)
SEARCH_TIMEOUT_SECONDS: Final[float] = 30.0

# Overall wall-clock budget of one route request (the embedding wait) on every interface.
ROUTING_TIMEOUT_SECONDS: Final[float] = 30.0

# Slack, beyond ``ROUTING_TIMEOUT_SECONDS``, before ``archon-search route`` gives up (C8): the collection listing and
# the router build run before the bounded wait, so the server's 504 beats the CLI only when they take under this.
CLI_ROUTE_REQUEST_TIMEOUT_MARGIN_SECONDS: Final[float] = 5.0

# ``archon-search route`` request timeout (a plain float, as every CLI command passes): the routing limit plus the
# margin, 35 s.
CLI_ROUTE_REQUEST_TIMEOUT_SECONDS: Final[float] = (
    ROUTING_TIMEOUT_SECONDS + CLI_ROUTE_REQUEST_TIMEOUT_MARGIN_SECONDS
)

# Margin added to ``2 * SEARCH_TIMEOUT_SECONDS`` to form the CLI search request timeout; it covers the
# warm-up and embedder-handoff bounds of 0.5 s each (``services/search_budget.py``, which this module cannot import).
CLI_SEARCH_REQUEST_TIMEOUT_MARGIN_SECONDS: Final[float] = 5.0

# ``archon-search search`` request timeout: HyDE runs before and outside the search budget with its own
# bound of the same size, so the worst-case server path is about twice the budget plus the warm-up bounds.
CLI_SEARCH_REQUEST_TIMEOUT_SECONDS: Final[float] = (
    2 * SEARCH_TIMEOUT_SECONDS + CLI_SEARCH_REQUEST_TIMEOUT_MARGIN_SECONDS
)

# Pre-A1 sentinel for ``ingested_by``. Stored on legacy rows; normalized to
# ``"cli"`` at read/header-parse boundaries (see _types.IngestedBy). Reindex
# (Task 6.2) rewrites legacy stored values to ``"reindex"``.
LEGACY_INGESTED_BY: Final[str] = "archon-search-cli"

# Canonical ``ingested_by`` values (must mirror the ``IngestedBy`` Literal in
# ``_types.py`` — drift is pinned by tests/test_types_ingested_by.py). Legacy
# is intentionally NOT included.
INGESTED_BY_VALUES: Final[tuple[str, ...]] = ("cli", "http", "watcher", "reindex", "mcp")

# Per-collection ingest-lock acquisition timeout (Task 6.1). Hardcoded for v1;
# the only externally-visible knob is the 503 ``Retry-After`` header derived
# from this value (rounded up to integer seconds per RFC 7231).
INGEST_LOCK_TIMEOUT_S: Final[float] = 30.0

# ``[maintenance].version_retention_hours`` default: LanceDB keeps each superseded table version
# (manifest, transaction and data files) until it is older than this. Long enough that a reader
# still on an old version, or an operator rolling a table back, is never cut off; short enough that
# an ingest-heavy server's disk use stays bounded. LanceDB's own default is 7 days.
DEFAULT_VERSION_RETENTION_HOURS: Final[int] = 24

# asyncio.wait_for timeout used by SearchStore.ping() (B2 Task 1.1).
PING_TIMEOUT_SECONDS: Final[float] = 1.0

# In-process cache TTL for the ping result (B2 Task 1.1).
PING_TTL_SECONDS: Final[float] = 1.0

# Pinned dated version for internal fast-model tasks (description generation).
DEFAULT_FAST_MODEL: str = "claude-haiku-4-5-20251001"

# Default model for description generation when a more capable model is preferred.
DEFAULT_MODEL: str = "claude-sonnet-4-6"

# Context window (tokens) the shared LLM client assumes when an Ollama ``ollama_context_tokens`` is unset or a
# ``llama_cpp`` ``GET /props`` probe fails (C1 ``assumedContextTokens``). An assumption, not a guarantee: an unset
# Ollama value is not sent as ``num_ctx``, so the server's own window applies.
ASSUMED_CONTEXT_TOKENS: Final[int] = 4096

# Longest wait for one answer from a local model server (Ollama, llama-server) at startup, one request. The context-window
# lookup, the reachability probe of the model validation and the description probe all ask the same server, so they share
# it: with different bounds a server that answers in 4 s would be up for one and down for another.
LOCAL_SERVER_PROBE_TIMEOUT_SECONDS: Final[float] = 5.0

# Spare share added on top of the token estimate (``TokenCounter.count``: gpt2 tokens plus the digit, non-BMP and
# special-token surcharges) before an ``ollama`` prompt is sized to its window (C1 ``ollamaEstimateMargin``, 20%): the
# estimate only approximates the model's own tokenizer.
OLLAMA_ESTIMATE_MARGIN: Final[float] = 0.20

# Tokens of slack ``exact_budget`` (``llama_cpp``) holds back on top of window, answer ceiling and counted template. The
# server counts the template alone and the query alone, but the prompt is the two joined, and a token may span the join:
# the blank line of the empty HyDE template is ONE token ("\n\n"), the same two lines around a query are TWO ("\n", "\n").
# Measured on a real llama-server 0.7.0 (Qwen2.5-0.5B), 1514 queries (every text class, every edge character at both
# ends) over 9 template shapes: the assembled prompt had at most 2 tokens more than template + query counted apart (and
# at most 2 fewer). 4 is twice the worst case, which also covers the two slots of the graph template.
LLAMA_CPP_JOIN_SLACK_TOKENS: Final[int] = 4

# REAL tokens an Ollama ``/api/chat`` call adds around the one user message (role markers, a default system prompt) and
# the token estimate does not count. Measured as ``/api/chat`` minus raw ``prompt_eval_count`` of the same text:
# 9 (llama3.1:8b), 29 (qwen2.5), 8 (gemma3:1b), 33 (tinyllama, T-2 run); 64 is about twice the worst. ``estimated_budget``
# takes it off the window BEFORE dividing by ``1 + OLLAMA_ESTIMATE_MARGIN``, because it is real tokens, not estimate tokens.
OLLAMA_CHAT_FRAMING_TOKENS: Final[int] = 64

# Base answer ceiling of a description call (its ``LlmCallRequest.max_output_tokens`` and the ``max_output_tokens`` its
# input budget is sized against). Not a global reserve: every other feature sizes against its OWN ceiling (HyDE 200,
# RAG Fusion 150 per variant, graph ``extraction_token_budget``). A description call on a model that may think adds
# ``DESCRIPTION_THINKING_HEADROOM_TOKENS`` and pays for it out of its sample.
ANSWER_RESERVE_TOKENS: Final[int] = 1024

# Extra answer tokens a description call asks for unless ``[description].think`` is false (S54): a reasoning model
# thinks before its one-line answer and the thinking counts against the answer ceiling. Measured on a real
# ``qwen3.6:35b-a3b`` with a ~4k-token prompt: 1.9k to 2.4k tokens, so ``ANSWER_RESERVE_TOKENS`` alone returned only
# thinking. A bounded input budget gives up at most half of itself for it (the window still holds prompt and answer),
# and none of it when that would leave no room for one excerpt.
DESCRIPTION_THINKING_HEADROOM_TOKENS: Final[int] = 3072

# Longest description, in characters (C4 ``maxDescriptionChars``): generated text is trimmed to it and manual text over it
# is rejected.
MAX_DESCRIPTION_CHARS: Final[int] = 600

# Providers that may be given restricted (ACL) chunks when ``[description].include_restricted_chunks`` is on (S56): the
# two the operator hosts (their server may still be remote, which the startup WARNINGs report). The switch is ignored
# for every other provider (cloud and ``claude_cli``).
RESTRICTED_CHUNK_PROVIDERS: Final[frozenset[str]] = frozenset({"ollama", "llama_cpp"})

# Most description generation requests that may wait for the process-wide generation slot at once (C4
# ``maxQueuedGenerations``). Not configurable: a loop over hundreds of collections must not grow an unbounded queue.
MAX_QUEUED_GENERATIONS: Final[int] = 64

# Caller-side bound, in seconds, on loading a collection's embedder and embedding its description (C11
# ``embedWaitSeconds``); equal to the embedder cache's waiter bound so one number serves both.
EMBED_WAIT_SECONDS: Final[int] = 120

# Slack, beyond the embedder wait and the HyDE bound, before ``archon-search explain`` gives up (C8): the brief's
# patience limit for a cold first call, not a server bound (explain has no search budget).
CLI_EXPLAIN_REQUEST_TIMEOUT_MARGIN_SECONDS: Final[float] = 5.0

# ``archon-search explain`` request timeout (a plain float, as every CLI command passes): the embedder wait, the HyDE
# bound (``SEARCH_TIMEOUT_SECONDS``) and the margin, 155 s.
CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS: Final[float] = (
    EMBED_WAIT_SECONDS + SEARCH_TIMEOUT_SECONDS + CLI_EXPLAIN_REQUEST_TIMEOUT_MARGIN_SECONDS
)

# Seconds a blocking CLI call may run before ``_wait_notice`` prints its one stderr line (C8). Read at call time, so a
# test can patch it.
CLI_WAIT_NOTICE_DELAY_SECONDS: Final[float] = 5.0

# 409 ``detail`` of ``POST /collections/{name}/describe`` while descriptions are not configured: it says how to set one
# up, so a client prints it as it is (S32). No job exists then. Shared by the route and the CLI, which tells the two
# 409 bodies apart by comparing ``detail``.
DESCRIBE_NOT_CONFIGURED_DETAIL: Final[str] = (
    "collection descriptions are not configured: set enabled = true and a provider in the [description] section of "
    "the server config (`archon-search wizard` asks for it), then restart the server"
)
# 409 ``detail`` for a collection whose description was set by hand (S59): generation never replaces it.
DESCRIBE_MANUAL_DETAIL: Final[str] = (
    "the collection has a manual description: clear it first "
    "(`archon-search collection clear-description <name>` or DELETE /collections/<name>/description), then describe it"
)

# Default namespace used when no explicit namespace is specified.
DEFAULT_NAMESPACE: str = "default"

# Upper bound for a key-rotation grace period (``POST /keys/rotate`` / MCP ``rotate_key``
# ``grace_seconds``, TOML ``[auth].rotate_grace_seconds``). It exists only so
# ``now + timedelta(seconds=grace)`` cannot overflow ``datetime`` (year 9999, reached at
# ~2.5e11 s from now); 100 years (365-day years) restricts no realistic grace window.
MAX_ROTATE_GRACE_SECONDS: Final[int] = 100 * 365 * 24 * 60 * 60

# Minimum length (characters) of any bearer token the server accepts from configuration: the default
# key (``ARCHON_SEARCH_API_KEY`` / ``.search.env``) and every TOML ``[namespaces]`` token. Keys the server
# generates are 64 hex characters (``secrets.token_hex(32)``); 32 hex characters is 128 bits of entropy.
MIN_API_KEY_LENGTH: Final[int] = 32

# Lifetime of a graph-viewer view token (``POST /graph/{collection}/view-token``). The viewer page loads
# the token from its URL and fetches the graph with it immediately, so a minute is ample; the token is
# scoped to one namespace and one collection and grants read access to that collection's graph only.
GRAPH_VIEW_TOKEN_TTL_SECONDS: Final[int] = 60

# Query parameter carrying a graph-viewer view token; the access log redacts its value.
VIEW_TOKEN_QUERY_PARAM: Final[str] = "view_token"

# ``[server].docs_enabled`` default: the interactive ``/docs`` and ``/redoc`` pages (Swagger UI loads its
# JavaScript from a CDN) are not served unless the operator opts in.
DEFAULT_DOCS_ENABLED: Final[bool] = False

# Bytes in one MiB: the unit of every ``*_mb`` size limit in the configuration.
BYTES_PER_MIB: Final[int] = 1024 * 1024

# The environment variable ``archon-search`` reads as "I run inside a container". The Dockerfile sets it to ``1``;
# it selects the container-only defaults (the bind address below, stderr logging).
CONTAINER_ENV_VAR: Final[str] = "ARCHON_SEARCH_CONTAINER"

# Bind address ``archon-search serve`` defaults to inside a container, where the published port is only reachable
# through a non-loopback interface. Natively the default stays ``SearchConfig.host`` (loopback); the operator's
# ``[server].host`` / ``ARCHON_SEARCH_HOST`` win in both.
CONTAINER_BIND_HOST: Final[str] = "0.0.0.0"

# ``[server].max_request_body_mb`` default: the largest request body the server buffers (inline ``documents``
# ingest, a bulk collection payload). 32 MiB fits a batch of inline documents several times over at the default
# per-document ``[ingest].max_file_mb`` of one file; a larger body is refused with 413 before it is read.
DEFAULT_MAX_REQUEST_BODY_MB: Final[int] = 32

# ``[server].graceful_shutdown_seconds`` default: how long uvicorn lets open requests (an in-flight ingest) finish
# after SIGTERM before it cancels them. Shorter than the 30 s ``docker stop`` waits before SIGKILL, so the server
# always gets to finish its own shutdown (flushing state, releasing the data directory) before the kill arrives.
DEFAULT_GRACEFUL_SHUTDOWN_SECONDS: Final[int] = 25

# ``[ingest].max_file_mb`` default. A chosen cap, not a measured limit: it bounds the memory one parse (a plain-text
# read, a docling or markitdown conversion) can pin, so a single hostile or runaway file cannot exhaust the host.
# 0 disables the cap, at the operator's risk.
DEFAULT_MAX_FILE_MB: Final[int] = 100

# ``[ingest].parse_timeout_seconds`` default: 0 = NO wall-clock bound on one docling (PDF / image) conversion. A slow
# conversion is not a wedged one (a large scan takes minutes, the first parse of a fresh worker also pays spawn, import,
# model load and hub checks, and the host may be under load), and abandoning a document for being slow loses it, which
# is worse than waiting. A positive value opts in to protection against a truly wedged worker: the parse is then
# abandoned after that many seconds (plus the per-MiB allowance), the worker is killed and replaced.
DEFAULT_PARSE_TIMEOUT_SECONDS: Final[float] = 0.0

# ``[ingest].parse_timeout_seconds_per_mb`` default: seconds added to the parse bound per MiB of the file, so a big
# scanned PDF is judged by its size and not by the flat bound a one-page file needs. Measured on an Apple-silicon
# Mac (docling on CPU, which ``parser._pin_docling_off_mps`` forces there): 3.8 s per MiB of a 150-dpi scanned PDF
# (2.1 s per page, 0.55 MiB per page). The default is 2.5 times that, for slower hosts and container CPUs.
# 0 turns the scaling off: the bound is then ``parse_timeout_seconds`` alone.
DEFAULT_PARSE_TIMEOUT_SECONDS_PER_MB: Final[float] = 10.0

# ``[ingest].max_zip_entries`` / ``max_zip_uncompressed_mb`` defaults: bounds checked on the central directory of a
# zip-based Office file (.docx, .pptx, .xlsx, .epub) before markitdown opens it, so a zip bomb is refused rather
# than inflated. A real document has tens to low thousands of entries; 512 MiB uncompressed is above any real
# document and still a quarter of a typical container memory limit.
DEFAULT_MAX_ZIP_ENTRIES: Final[int] = 10_000
DEFAULT_MAX_ZIP_UNCOMPRESSED_MB: Final[int] = 512

# ``[ingest].max_discovered_files`` default: the most files one directory ingest enumerates. The walk is bounded so a
# request for ``/`` (or a glob that matches a whole disk) cannot build an unbounded list in memory; a directory with
# more files is refused with an explanation instead of being silently truncated.
DEFAULT_MAX_DISCOVERED_FILES: Final[int] = 100_000

# ``[ingest].max_concurrent_tasks`` default: ingest jobs (``POST /ingest``, ``POST /collections/``) running at once
# across all collections. Each one parses, embeds and writes; more than a few at once only contend for the CPU and
# the embedder. A further request is refused with 503 ``ingest_busy`` and a ``Retry-After``.
DEFAULT_MAX_CONCURRENT_INGEST_TASKS: Final[int] = 4

# ``[graph].max_cross_collection_collections`` default: the collection names one ``GET /graph/cross-collection``
# (or MCP ``get_graph_cross_collection``) call may name. Equal to the default multi-collection search fan-out
# (``max_fanout``), so graph reads are bounded like searches are.
DEFAULT_MAX_CROSS_COLLECTION_COLLECTIONS: Final[int] = 8

# Default blend weight for description-embedding cosine in hybrid routing.
# Shared by router.py, config.py, and eval/runner.py to avoid hardcoding 0.3.
DEFAULT_ROUTING_DESCRIPTION_WEIGHT: Final[float] = 0.3

# Default neighbour chunks per side for search_with_context (every interface), and the
# floor config.py enforces on [search].context_window_max so a default call is never rejected.
DEFAULT_CONTEXT_WINDOW: Final[int] = 1

# Default [search].context_window_max: ceiling on search_with_context's context_window,
# the neighbour chunks fetched on each side of a hit — at most 2 * context_window_max chunks
# per hit (top_k_return hits), each up to [database].chunk_size tokens. A chosen cap (10x
# DEFAULT_CONTEXT_WINDOW), not a measured limit. A constant (unlike the top_k_max literal)
# because the MCP schema description needs it too.
DEFAULT_CONTEXT_WINDOW_MAX: Final[int] = 10

# S107: emitted when [logging].log_file is empty (file logging disabled) outside
# container mode. Shared by config.load_config and logging_setup.configure_logging
# so the two call sites never drift.
LOG_FILE_DISABLED_WARNING: Final[str] = (
    "[logging].log_file is set to an empty string — file logging is disabled. "
    "To re-enable, set [logging].log_file to a path, "
    "or set ARCHON_SEARCH_CONTAINER=1 to use stderr output instead."
)

# Maximum number of chunks passed to a single store.ingest_chunks() call during
# ingest_file() batch-emit (D4). At ~4 KB per chunk, 512 chunks ≈ 2 MB per
# batch — safe on any memory-constrained host.
# ponytail: profile on large PDFs before changing
# ponytail: monitor for LanceDB fragmentation on large corpora
_INGEST_CHUNK_BATCH_SIZE: Final[int] = 512

# Files a docling parse worker handles before it is recycled (`[ingest].max_tasks_per_child`).
# Shared by parser.DocumentParser and config.IngestConfig so the two never drift.
# Worker exit is the only complete reclaim of the native OCR memory docling/onnxruntime retain
# (2026-08-19 OOM incident). At the measured ~9 MB retained per image with OCR scale 1.0,
# 25 files bounds a worker's excess at ~225 MB; the respawn costs ~9 s (docling re-import plus
# the first conversion's model load), i.e. ~0.4 s per file amortised.
DEFAULT_DOCLING_MAX_TASKS_PER_CHILD: Final[int] = 25

# S293: chunk-metadata marker for a document ingested inline (`POST /ingest` with a
# `documents` payload). Its source_path is a logical identity naming no file on the
# server, so the maintenance orphan sweep must not read "file missing" as "file
# deleted" and destroy the document. Absence means disk-backed — correct for every
# row written before the inline mode existed, so no schema migration is needed.
# The value is a string because `store.parse_metadata` coerces every value to `str`.
INLINE_CHUNK_METADATA_KEY: Final[str] = "_inline"
INLINE_CHUNK_METADATA_VALUE: Final[str] = "true"

# Chunk-metadata marker for a chunk written by `POST /collections/{name}/import`. The
# archive keeps the exporting host's source_path verbatim, so the maintenance orphan sweep
# must not read its missing file as a deleted one. Re-ingest semantics: see
# `MaintenanceLoop._run_orphan_cleanup` and OperatorGuide/50_maintenance_and_jobs.md.
# The value is the string "true" because chunk metadata is dict[str, str].
IMPORTED_CHUNK_METADATA_KEY: Final[str] = "_imported"
IMPORTED_CHUNK_METADATA_VALUE: Final[str] = "true"

# Every system-set marker of a chunk not ingested from a file on this host (inline or
# imported), by key. The orphan sweep never deletes a document carrying any of them. The
# keys count toward the metadata field cap like any other key.
NOT_DISK_INGESTED_CHUNK_MARKERS: Final[Mapping[str, str]] = MappingProxyType({
    INLINE_CHUNK_METADATA_KEY: INLINE_CHUNK_METADATA_VALUE,
    IMPORTED_CHUNK_METADATA_KEY: IMPORTED_CHUNK_METADATA_VALUE,
})

_NAMESPACE_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")


def _validate_segment_safe(name: str, label: str) -> None:
    """Raise ValueError if *name* contains patterns that break the __ table-name separator."""
    if name.endswith("_"):
        raise ValueError(
            f"Invalid {label} {name!r}: must not end with '_'"
        )
    if "__" in name:
        raise ValueError(
            f"Invalid {label} {name!r}: must not contain consecutive underscores '__'"
        )


def _validate_namespace(name: str) -> None:
    """Raise ValueError if name is not a valid namespace identifier."""
    if name == "deny-all":
        raise ValueError("Namespace name 'deny-all' is reserved and cannot be used.")
    if not _NAMESPACE_RE.fullmatch(name):
        raise ValueError(
            f"Invalid namespace {name!r}: must match ^[a-zA-Z0-9][a-zA-Z0-9_-]{{0,63}}$"
        )
    _validate_segment_safe(name, "namespace")
