"""SearchPipeline — orchestrates ingest, search, and context retrieval."""
from __future__ import annotations

import asyncio
import fnmatch
import inspect
import logging
import math
import os
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any, Final, Literal, NamedTuple

from archon_search._diagnostics import (
    GraphProvenance,
    ScoredSearchCandidate,
    SearchScoreBreakdown,
    TraversalStep,
)
from archon_search._path_safety import IngestPathPolicy, PathUnsafeError
from archon_search._privacy import _query_fingerprint
from archon_search._types import (
    FILE_TOO_LARGE_CODE,
    INVALID_DOCUMENT_CODE,
    PARSE_ERROR_CODE,
    PATH_DENIED_CODE,
    PATH_DENIED_DETAIL,
    ChunkRecord,
    CollectionInfo,
    ExcludedCollection,
    FanoutTimings,
    IngestedBy,
    IngestError,
    IngestResult,
    IngestTooManyFilesError,
    SearchResult,
    _file_exceeds_limit,
    normalize_iso_utc,
)
from archon_search.acl import apply_acl_filter, resolve_acl
from archon_search.chunker import ASTChunker, DocumentChunker
from archon_search.code_enricher import (
    CODE_EXTENSIONS,
    CodeEnricher,
    missing_code_parser_extensions,
)
from archon_search.collection_meta import CollectionMeta
from archon_search.constants import (
    _INGEST_CHUNK_BATCH_SIZE,
    DEFAULT_CONTEXT_WINDOW,
    DEFAULT_MAX_DISCOVERED_FILES,
    DEFAULT_MAX_FILE_MB,
    DEFAULT_NAMESPACE,
    EMBED_WAIT_SECONDS,
    INLINE_CHUNK_METADATA_KEY,
    INLINE_CHUNK_METADATA_VALUE,
    GraphMode,
)
from archon_search.defref_extractor import DEFREF_SUPPORTED_EXTENSIONS
from archon_search.description_write import is_storable_vector
from archon_search.embedder import (
    Embedder,
    EmbedderBackend,
    EmbedderWarmupTimeout,
    ModelEmbedder,
)
from archon_search.enricher import (
    MarkdownEnricher,
    is_docling_source,
    source_subtype_for,
)
from archon_search.file_memory_store import FileMemory
from archon_search.filters import SearchFilters
from archon_search.graph_expander import (
    build_expanded_text,
    tokenize_and_generate_ngrams,
)
from archon_search.graph_types import ChunkInput, GraphNode
from archon_search.ingest_path_policy import ingest_path_policy
from archon_search.keyed_locks import KeyedLocks
from archon_search.observability import record_stage
from archon_search.parser import (
    PARSE_FAILED_REASON_TEMPLATE,
    DocumentParser,
    ParseError,
)
from archon_search.rag_fusion_failure import (
    RAG_FUSION_FAILED_WARNING,
    RAG_FUSION_TIMED_OUT_WARNING,
    RAGFusionFailure,
)
from archon_search.reranker import (
    ModelReranker,
    Reranker,
    RerankerBackend,
    RerankerWarmupTimeout,
)
from archon_search.store import (
    STORE_SCHEMA_VERSION,
    SearchStore,
    StoreBusyError,
    doc_id_for_source_path,
    elementwise_sum,
    refresh_fts,
    row_to_scored_candidate,
)
from archon_search.store_filters import GLOB_OVERFETCH_FACTOR
from archon_search.warmup_coordinator import WARMUP_TIMEOUT_SECONDS

if TYPE_CHECKING:
    from archon_search.config import GraphConfig, RAGFusionConfig, SearchConfig
    from archon_search.defref_extractor import DefRefExtractor
    from archon_search.description_lifecycle import DescriptionLifecycle
    from archon_search.graph_expander import ExpandedQuery, GraphExpander
    from archon_search.graph_extractor import GraphExtractor
    from archon_search.graph_store import GraphStore
    from archon_search.language_detector import LanguageDetector
    from archon_search.ppr_walker import PPRWalker
    from archon_search.rag_fusion import RAGFusionGenerator

logger = logging.getLogger(__name__)


@dataclass
class SearchPipelineResult:
    results: list[SearchResult]
    acl_filtered: bool
    excluded_collections: list[ExcludedCollection] = field(default_factory=list)
    fanout_timings: FanoutTimings | None = None
    rag_fusion_applied: bool = False
    rag_fusion_queries_used: int = 0
    rag_fusion_attempted: bool = False
    rag_fusion_warning: str | None = None
    graph_expansion_applied: bool = False
    ppr_entities_matched: int | None = None


@dataclass
class SearchWithContextResult:
    """Return type for search_with_context() — carries context results and the pipeline result."""

    results: list[dict[str, Any]]
    pipeline_result: SearchPipelineResult


class CollectionNotFoundError(Exception):
    """One or more requested collections were absent from the namespace metadata."""

    def __init__(self, names: list[str]) -> None:
        self.names = names
        super().__init__(f"collections not found: {names!r}")


class FanoutTimeoutError(Exception):
    """The multi-collection fan-out exceeded its wall-clock budget."""


class MetadataLookupError(Exception):
    """Loading collection metadata for the fan-out failed."""

    def __init__(self, cause: Exception) -> None:
        self.cause = cause
        super().__init__(f"metadata lookup failed: {cause}")


# Wire-facing body for a failed collection-metadata lookup: the REST 503 ``detail`` + ``code`` for
# ``MetadataLookupError`` and for the metadata lookups of the search and explain services (``ServiceErrorKind.METADATA_STORE_ERROR``),
# and the MCP ``error`` + ``code`` for the same failures
# (another MCP tool's own meta lookup failing answers ``internal_error``). The cause can embed store paths, so it is logged, never sent.
METADATA_STORE_UNAVAILABLE_DETAIL: Final[str] = "service unavailable: metadata store could not be reached"
METADATA_STORE_UNAVAILABLE_CODE: Final[str] = "metadata_store_error"
# ``IngestResult.error`` of a file whose size could not be read for the ``max_file_mb`` guard, and of a document
# whose write found the collection busy. Neither names the file: ``IngestResult.source_path`` does.
FILE_SIZE_UNKNOWN_DETAIL: Final[str] = "Cannot determine the file size"
WRITE_BUSY_DETAIL: Final[str] = "the collection was busy with another write; retry later"
FILE_INGEST_FAILED_DETAIL: Final[str] = "the file could not be ingested; see the server log"


@dataclass
class RagFusionSubQueryInfo:
    """Pipeline-internal type for per-sub-query RAG Fusion result info.

    ``render_explain_outcome`` (``server/schemas.py``) maps this to the Pydantic ``RagFusionSubQueryResult`` schema by field name.
    variant_index=0 is the original query; 1..N are LLM-generated variants.
    """

    variant_index: int
    result_count: int
    top_doc_ids: list[str]


@dataclass
class ExplainPipelineResult:
    top_results: list[ScoredSearchCandidate]
    near_misses: list[ScoredSearchCandidate]
    acl_filtered: bool
    excluded_collections: list[ExcludedCollection] = field(default_factory=list)
    rag_fusion_applied: bool = False
    rag_fusion_queries_used: int = 0
    rag_fusion_attempted: bool = False
    rag_fusion_failure_reason: str | None = None
    rag_fusion_sub_query_results: list[RagFusionSubQueryInfo] | None = None
    graph_mode_applied: GraphMode | None = None
    ppr_entities_matched: int | None = None


class ExplainMultiCollectionNoRerankError(Exception):
    """rerank=False is not permitted for multi-collection explain in v1."""

    def __init__(self) -> None:
        super().__init__("reranking cannot be disabled for multi-collection search in v1")


class ExplainStageError(Exception):
    """A pipeline stage (store / reranker) failed during explain.

    Carries the stage name so ``ExplainService`` can map it to the stage-specific
    500 detail (``<stage> error: <Type>``) without re-implementing the pipeline or inspecting tracebacks.
    """

    def __init__(self, stage: str, original: Exception) -> None:
        self.stage = stage
        self.original = original
        super().__init__(f"{stage} error: {original}")


class GraphCommunitiesNotBuiltError(Exception):
    """Raised when global graph mode is requested but no communities have been built."""

    #: Wire text, rendered from the typed ``collection`` (``!r`` keeps the quoting of today's text).
    MESSAGE_TEMPLATE: Final[str] = (
        "No community representatives found for collection {collection!r}. "
        "Run community detection first."
    )

    def __init__(self, collection: str) -> None:
        self.collection = collection
        super().__init__(self.MESSAGE_TEMPLATE.format(collection=collection))


#: The rrf_score of every graph-sourced candidate: graph paths have no retrieval rank to fuse.
_GRAPH_NEUTRAL_RRF_SCORE = 1.0

#: The candidate pool of a search is ``max(top_k_retrieve * 3, 20)``; a request ``top_k`` raises it to at least ``top_k``.
_CANDIDATE_POOL_MULTIPLIER = 3
_MIN_CANDIDATE_POOL = 20


def _row_to_graph_candidate(row: dict[str, Any], collection: str) -> ScoredSearchCandidate:
    """Convert a raw LanceDB chunk row to a graph-sourced ScoredSearchCandidate.

    Graph paths (global / local / PPR and their explain variants) have no retrieval
    rank, so every candidate gets the same neutral breakdown (``_GRAPH_NEUTRAL_RRF_SCORE``).
    """
    breakdown = SearchScoreBreakdown(
        vector_rank=None, vector_score=None, vector_score_kind=None,
        fts_rank=None, fts_score=None, fts_score_kind=None,
        rrf_score=_GRAPH_NEUTRAL_RRF_SCORE, reranker_score=None,
    )
    return row_to_scored_candidate(row, collection, breakdown)


_BINARY_EXTENSIONS = frozenset(
    {
        ".pyc", ".pyo", ".so", ".dll", ".exe", ".bin", ".o", ".a", ".lib",
        ".whl", ".egg", ".class",
        # Raster images (.png/.jpg/etc.) removed — OCR-indexed via _IMAGE_EXTENSIONS in parser.py
        # .gif and .svg reach the plain-text fallback in parser.py (S330)
        ".ico",
        ".mp3", ".mp4", ".wav", ".avi", ".mov", ".mkv",
        ".zip", ".tar", ".gz", ".bz2", ".7z", ".rar",
        ".db", ".sqlite", ".pkl", ".npy", ".npz", ".h5", ".hdf5",
        ".parquet", ".feather", ".wasm", ".dat", ".lance",
    }
)


# Directories a directory ingest never walks (besides every hidden one that is not a denied location): dependency and
# bytecode trees that hold thousands of files nobody indexed on purpose. They are pruned before they are listed, so
# they cost nothing.
_PRUNED_DIRECTORY_NAMES = frozenset({"node_modules", "__pycache__", "venv", "site-packages"})
# A name no credential file pattern matches: ``check_secrets`` on ``<directory>/<this>`` is denied only when the
# directory itself is a denied location (``.ssh``, a server state directory), not for a directory that merely carries
# a credential file name (a virtualenv called ``.env``).
_DENIED_DIRECTORY_PROBE_NAME = "probe"
_RECURSIVE_GLOB_SEGMENT = "**"


def _file_time(path: Path) -> str:
    """The modification time of *path* as chunks store it (``updated_at``); empty when it cannot be read."""
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).isoformat()
    except OSError:
        logger.debug("stat() failed for %s; updated_at will be empty", path)
        return ""


def _has_passed(expires_at: str | None) -> bool:
    return expires_at is not None and datetime.fromisoformat(expires_at) < datetime.now(UTC)


def _is_removed_for_good(memory: FileMemory, file_time: str) -> bool:
    """Whether a remembered file without chunks must stay out: its date has passed and it has not been edited.

    Times are compared as instants: the metadata refresh rewrites their format.
    """
    if not _has_passed(memory.expires_at) or not file_time:
        return False
    try:
        return datetime.fromisoformat(memory.updated_at) == datetime.fromisoformat(file_time)
    except ValueError:  # empty, or an imported archive's unchecked string: count the file as edited
        return False


def _matches_glob(parts: tuple[str, ...], segments: tuple[str, ...]) -> bool:
    """Whether a relative file path (its *parts*) matches a glob (its *segments*), as :meth:`pathlib.Path.glob` reads it.

    ``**`` stands for any number of directories (and, last in the pattern, for everything below); every other
    segment is an :func:`fnmatch.fnmatch` pattern for exactly one path component.
    """
    if not segments:
        return not parts
    head, rest = segments[0], segments[1:]
    if head == _RECURSIVE_GLOB_SEGMENT:
        if not rest:
            return bool(parts)
        return any(_matches_glob(parts[skipped:], rest) for skipped in range(len(parts)))
    return bool(parts) and fnmatch.fnmatch(parts[0], head) and _matches_glob(parts[1:], rest)


def _is_walked_directory(path: Path, policy: IngestPathPolicy) -> bool:
    """Whether a directory ingest opens *path*: every visible directory, and a hidden one only when *policy* denies it.

    A denied hidden directory (``.ssh``) is opened to count its files, not to index them. Denial is read off a
    probe child so that a directory merely named like a credential file (a virtualenv called ``.env``) stays unopened.
    """
    if not path.name.startswith("."):
        return True
    try:
        policy.check_secrets(path / _DENIED_DIRECTORY_PROBE_NAME)
    except PathUnsafeError:
        return True
    return False


def _discover_ingest_files(
    root: Path, glob_pattern: str, policy: IngestPathPolicy, max_files: int
) -> list[Path]:
    """The sorted files of *root* matching *glob_pattern* that a directory ingest indexes. Blocking: run it in a thread.

    Not walked at all: ``node_modules``, ``__pycache__``, ``venv``, ``site-packages`` and every hidden directory
    (``.git``, ``.venv``) except those *policy* denies as a whole (``.ssh``, ``.aws``, ``.gnupg``, a server state
    directory): those are opened only so their files can be counted, never indexed. A hidden directory that is denied
    only through a deeper component (``.config`` for ``.config/gcloud``) is not opened, so its files are not counted.
    Denied directories are walked in full to be counted (the count is not bounded by *max_files*; ``.archon-search`` and
    the like cost one ``check_secrets`` per file).
    Skipped: symlinks, non-files, hidden files, binary extensions, ``.acl`` sidecars and files in a location
    *policy* never ingests (credential names, the server's own state, hidden ones included); those last are counted
    in one INFO line for the whole run and never count toward *max_files*. A file with a hidden component in its
    path below *root* is never returned, whatever the policy says of it.

    Raises:
        IngestTooManyFilesError: more than *max_files* files qualify. The walk stops at the first one over the limit,
            so a request for ``/`` lists at most *max_files* qualifying files, never an unbounded list.
    """
    segments = tuple(glob_pattern.split("/"))
    files: list[Path] = []
    denied = 0
    directory_cache: dict[Path, frozenset[tuple[int, int]] | None] = {}
    for directory, subdirectories, names in os.walk(root):
        subdirectories[:] = [
            name for name in subdirectories
            if name not in _PRUNED_DIRECTORY_NAMES and _is_walked_directory(Path(directory, name), policy)
        ]
        relative_directory = Path(directory).relative_to(root).parts
        for name in names:
            if not _matches_glob((*relative_directory, name), segments):
                continue
            file_path = Path(directory, name)
            if file_path.is_symlink() or not file_path.is_file():
                continue
            if file_path.suffix.lower() in _BINARY_EXTENSIONS or file_path.name.endswith(".acl"):
                continue
            try:
                policy.check_secrets(file_path, directory_cache=directory_cache)
            except PathUnsafeError:
                denied += 1
                continue
            if any(part.startswith(".") for part in (*relative_directory, name)):
                continue
            if len(files) == max_files:
                raise IngestTooManyFilesError(max_files)
            files.append(file_path)
    if denied:
        logger.info("directory ingest of %s skipped %d file(s) in denied locations (credentials, server state)", root, denied)
    files.sort()
    return files


# File extensions for which YAML front matter detection is safe
# (text-based formats where `---\n...\n---` at the top is genuinely front matter).
# Binary formats (PDF, DOCX, etc.) are excluded — their extracted text may begin
# with `---` by coincidence and must not be parsed for front matter.
_FRONT_MATTER_EXTENSIONS = frozenset({".md", ".txt", ".rst", ".html"})
_MAX_LOCAL_EXPLAIN_COMMUNITY_CANDIDATES = 200


def _rag_fusion_failure_warning(exc: Exception, query: str) -> str:
    """The fixed ``expansion_warning`` for a variant generation that raised *exc*.

    A :class:`RAGFusionFailure` carries its own warning and was logged by the generator. Anything else is a pluggable
    generator misbehaving: logged here (query fingerprint only), a ``TimeoutError`` as a timeout, the rest as a failure.
    """
    if isinstance(exc, RAGFusionFailure):
        return exc.warning
    timed_out = isinstance(exc, TimeoutError)
    logger.warning(
        "rag_fusion generate_variants %s for query=%s; falling back",
        "timed out" if timed_out else "failed unexpectedly",
        _query_fingerprint(query),
    )
    return RAG_FUSION_TIMED_OUT_WARNING if timed_out else RAG_FUSION_FAILED_WARNING


def _rag_fusion_failure_reason(exc: Exception) -> str:
    """``rag_fusion_failure_reason`` of an explain whose RAG Fusion stage raised *exc*: the typed reason, else the exception class."""
    return exc.reason.value if isinstance(exc, RAGFusionFailure) else type(exc).__name__


def _fuse_rag_fusion_results(
    variant_results: list[list[ScoredSearchCandidate]],
    k: int = 60,
) -> list[ScoredSearchCandidate]:
    """Second-pass Reciprocal Rank Fusion across RAG Fusion variant result lists.

    For each variant result list, each candidate at index *i* (0-indexed) receives
    score = 1.0 / (k + i + 1).  When the same chunk_id appears in multiple variant
    lists, scores are accumulated.  The candidate instance kept is the one from the
    variant where it ranked highest (lowest index).

    Returns candidates sorted descending by accumulated fused RRF score.
    Returns [] for empty or all-empty input.

    k=60 matches the first-pass per-variant RRF constant used in store.py (_RRF_K).
    Do NOT import _rrf_score from store.py — implement inline to avoid coupling to
    store internals.
    """
    # accumulated score per chunk_id
    scores: dict[str, float] = {}
    # best candidate instance per chunk_id (from variant with lowest rank)
    best_candidate: dict[str, ScoredSearchCandidate] = {}
    best_rank: dict[str, int] = {}

    for variant_list in variant_results:
        for index, candidate in enumerate(variant_list):
            cid = candidate.chunk_id
            score = 1.0 / (k + index + 1)
            scores[cid] = scores.get(cid, 0.0) + score
            if cid not in best_rank or index < best_rank[cid]:
                best_rank[cid] = index
                best_candidate[cid] = candidate

    return sorted(best_candidate.values(), key=lambda c: scores[c.chunk_id], reverse=True)


def _apply_scope_wildcard_filter(
    candidates: list[ScoredSearchCandidate],
    scope_filter: str,
) -> list[ScoredSearchCandidate]:
    """Python-side wildcard post-filter for scope_filter ending with '*'.

    Unscoped chunks (scopes is None or scopes == []) are shared/global and
    always pass through, regardless of the wildcard prefix.

    Example: scope_filter='user:*' → prefix='user:'
    - scopes=['user:alice']       → passes (starts with 'user:')
    - scopes=['user:alice:thread']→ passes (starts with 'user:')
    - scopes=['admin:root']       → excluded
    - scopes=None                 → passes (unscoped/shared)
    - scopes=[]                   → passes (unscoped/shared)
    """
    prefix = scope_filter[:-1]  # strip trailing '*'
    result = []
    for c in candidates:
        if not c.scopes or any(s.startswith(prefix) for s in c.scopes):  # None or []
            result.append(c)
    return result


def _extract_front_matter(text: str) -> tuple[dict, str]:
    """Detect and strip YAML front matter from the top of a text document.

    Returns (front_matter_dict, body_text).  If no front matter is found, returns
    ({}, original_text).  Only the opening `---\\n...\\n---` block is parsed.
    Import of yaml is deferred to avoid adding a hard dependency.
    """
    if not text.startswith("---"):
        return {}, text

    # Find closing `---` delimiter (must be on its own line)
    rest = text[3:]
    # Accept both `---\n` and `---\r\n` line endings
    if rest and rest[0] in ("\n", "\r"):
        rest = rest.lstrip("\r\n")  # normalise
    else:
        # `---` not followed by newline → not a valid front matter block
        return {}, text

    # Re-scan for the closing delimiter from the start of the block
    try:
        end_idx = text.index("\n---", 3)
    except ValueError:
        return {}, text

    raw_yaml = text[4:end_idx]  # content between the two `---` markers

    try:
        import yaml

        parsed = yaml.safe_load(raw_yaml)
    except Exception:  # noqa: BLE001 — malformed YAML (or missing yaml) means "no front matter"; any parser failure falls back to the raw text
        return {}, text

    if not isinstance(parsed, dict):
        return {}, text

    # Body is everything after the closing `---\n` (or `---` at EOF)
    body_start = end_idx + 4  # skip `\n---`
    body = text[body_start:].lstrip("\r\n")
    return parsed, body


# Immutable (frozen dataclass), so safe as a shared default for ``SearchPipeline(path_policy=...)``.
_DEFAULT_PATH_POLICY = IngestPathPolicy()


class _LegacyDescriptionVector(NamedTuple):
    """The vector the recompute computed for a legacy description, with the text it was computed from."""

    text: str
    vector: list[float]


class SearchPipeline:
    """Orchestrates document ingest, vector search, and context retrieval."""

    def __init__(
        self,
        store: SearchStore,
        embedder: Embedder,
        reranker: Reranker | None,
        chunker: DocumentChunker,
        parser: DocumentParser,
        top_k_retrieve: int,
        top_k_return: int,
        fanout_leg_trim: int = 40,
        fanout_timeout_seconds: float = 30.0,
        language_detector: LanguageDetector | None = None,
        language_detection_confidence_threshold: float = 0.7,
        max_file_mb: int = DEFAULT_MAX_FILE_MB,
        graph_extractor: GraphExtractor | None = None,
        graph_store: GraphStore | None = None,
        graph_config: GraphConfig | None = None,
        graph_expander: GraphExpander | None = None,
        defref_extractor: DefRefExtractor | None = None,
        ast_chunker: ASTChunker | None = None,
        ppr_walker: PPRWalker | None = None,
        path_policy: IngestPathPolicy = _DEFAULT_PATH_POLICY,
        max_discovered_files: int = DEFAULT_MAX_DISCOVERED_FILES,
        description_lifecycle: DescriptionLifecycle | None = None,
    ) -> None:
        self.store = store
        # The documents being written now, keyed by (casefolded collection, doc_id): see ``_locked_document``.
        self._document_locks: KeyedLocks[tuple[str, str]] = KeyedLocks()
        self._global_embedder = embedder
        self._reranker = reranker
        self._chunker = chunker
        # BE-6: AST/cAST chunker for code files — splits/merges on the shared
        # ScopeTable's boundaries built by CodeEnricher.prepare(). Defaults to
        # a chunk_size derived from the injected `chunker` (DocumentChunker),
        # so callers that only pass `chunker=` (with a non-default chunk_size)
        # don't silently get mismatched chunk sizes between code and non-code
        # files. Falls back to DocumentChunker's own default (512) when
        # `chunker` doesn't carry a real int `_chunk_size` (e.g. a test double).
        _default_chunk_size = getattr(chunker, "_chunk_size", 512)
        if not isinstance(_default_chunk_size, int):
            _default_chunk_size = 512
        self._ast_chunker = ast_chunker if ast_chunker is not None else ASTChunker(_default_chunk_size)
        self._parser = parser
        self._top_k_retrieve = top_k_retrieve
        self._top_k_return = top_k_return
        self._fanout_leg_trim = fanout_leg_trim
        self._fanout_timeout_seconds = fanout_timeout_seconds
        self._language_detector = language_detector
        self._language_detection_confidence_threshold = language_detection_confidence_threshold
        self._max_file_mb = max_file_mb
        self._path_policy = path_policy
        self._max_discovered_files = max_discovered_files
        # Collection descriptions BE-24: the lifecycle owns every generation task. ``None`` makes the ingest request
        # nothing (the eval, installer and CLI pipelines, and the server's while ``[description]`` is off).
        self._description_lifecycle = description_lifecycle
        self._graph_extractor = graph_extractor
        self._graph_store = graph_store
        self._graph_config = graph_config
        self._graph_expander = graph_expander
        # E2g BE-3: DefRefExtractor — additive def/ref edge extraction for code
        # files, run alongside graph_extractor (which still produces the
        # lone code_symbol node + zero co-occurrence edges per chunk).
        self._defref_extractor = defref_extractor
        # E2h BE-6: PPRWalker for personalised PageRank retrieval.
        self._ppr_walker = ppr_walker
        # E2f BE-5: post-ingest synonym enrichment callback.
        # Assigned by app.py lifespan after MaintenanceLoop is constructed.
        # CLI/eval paths that construct SearchPipeline without a MaintenanceLoop
        # leave this as None — synonym enrichment is not triggered there.
        self.on_synonym_edges_written: Callable[[str, str], None] | None = None
        # E2g BE-7: post-ingest hook for code-symbol graph writes (fires only
        # after the BE-3 def/ref write persists new code-symbol nodes/edges —
        # never for the E1a co-occurrence/prose write). Assigned by app.py
        # lifespan after MaintenanceLoop is constructed. CLI/eval paths without
        # a MaintenanceLoop leave this None.
        self.on_defref_edges_written: Callable[[str, str], None] | None = None

    # ------------------------------------------------------------------
    # Warm-status accessors (used by health/readiness route handlers)
    # ------------------------------------------------------------------

    @property
    def reranker_is_warm(self) -> bool:
        return self._reranker.is_warm if self._reranker is not None else False

    @property
    def embedder_is_warm(self) -> bool:
        return self._global_embedder.is_warm

    @property
    def reranker(self) -> Reranker | None:
        """The pipeline's cross-encoder, ``None`` when reranking is disabled."""
        return self._reranker

    @property
    def global_embedder(self) -> Embedder:
        """The pipeline's global embedder — the one the fan-outs embed the query with."""
        return self._global_embedder

    async def warmup_models(
        self,
        embedder: Embedder | None = None,
        *,
        reranker_timeout: float | None = None,
        embedder_timeout: float | None = None,
    ) -> bool:
        """Build the lazy PyTorch models now, off any request-timeout budget (S184).

        Both ML backends load their weights on first use, inside the callers'
        ``asyncio.wait_for`` budget — so an uninitialised model turned a valid
        first search into a 504. Callers must invoke this *before* entering that
        budget. Pass the embedder actually serving the request; when *embedder*
        is omitted the pipeline's global embedder is warmed instead, because the
        fan-out paths (:meth:`search_many`) embed the query through
        ``self._global_embedder`` — leaving it cold there would burn the whole
        fan-out budget on the embedder build (S288).

        *embedder_timeout* bounds the embedder warm-up (S290); without one the
        wait is unbounded, which is right for the lifespan/ingest warm-ups but
        parks a request for the whole cold model build. Giving up on the wait does
        not abandon the build — it runs on in its worker thread — and the caller
        checks :attr:`embedder_is_warm` (or the embedder it passed) to decide:
        a still-cold embedder means the search must run ``fts_only=True`` rather
        than block on ``embed_one`` for the rest of the build.

        *reranker_timeout* bounds the reranker warm-up only (S286). Callers that
        cannot afford an unbounded wait pass one and act on the return value:
        ``False`` means the cross-encoder is still cold and the caller should
        search with ``rerank=False`` rather than block on the build a second
        time from inside ``rerank_candidates``. Abandoning the wait does not
        abandon the build — it runs in a worker thread and warms the backend for
        later requests.

        Never raises: a failed warm-up logs a WARNING and the search proceeds
        with a cold model rather than failing outright.
        """
        target_embedder = embedder if embedder is not None else self._global_embedder
        try:
            if embedder_timeout is None:
                await target_embedder.warmup()
            else:
                await asyncio.wait_for(target_embedder.warmup(), timeout=embedder_timeout)
        except EmbedderWarmupTimeout:
            # The build itself (model download / weight load) outran its own
            # limit — distinct from this caller merely giving up on waiting.
            logger.warning(
                "warm-up: embedder build exceeded its own %ss limit; this search runs FTS-only",
                WARMUP_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            if embedder_timeout is None:
                # An unbounded wait cannot time out, so this is not the caller
                # giving up: since 3.11 asyncio.TimeoutError *is* the builtin
                # TimeoutError (an OSError), so a socket ETIMEDOUT from a model
                # download lands here too.
                logger.warning("warm-up: embedder failed; first search will pay the init cost", exc_info=True)
            else:
                logger.warning(
                    "warm-up: embedder still cold after waiting %ss; this search runs FTS-only "
                    "(the build continues in the background)",
                    embedder_timeout,
                )
        except Exception:
            logger.warning("warm-up: embedder failed; first search will pay the init cost", exc_info=True)
        if self._reranker is None:
            return True
        try:
            if reranker_timeout is None:
                await self._reranker.warmup()
            else:
                await asyncio.wait_for(self._reranker.warmup(), timeout=reranker_timeout)
        except RerankerWarmupTimeout:
            # The build itself (model download / weight load) outran its own
            # limit — distinct from this caller merely giving up on waiting.
            logger.warning(
                "warm-up: reranker build exceeded its own %ss limit; this search skips reranking",
                WARMUP_TIMEOUT_SECONDS,
            )
            return self._reranker.is_warm
        except TimeoutError:
            if reranker_timeout is None:
                # An unbounded wait cannot time out, so this is not the caller giving up: a
                # socket ETIMEDOUT from a model download lands here too (see the embedder above).
                logger.warning("warm-up: reranker failed; first search will pay the init cost", exc_info=True)
            else:
                logger.warning(
                    "warm-up: reranker still cold after waiting %ss; this search skips reranking "
                    "(the build continues in the background)",
                    reranker_timeout,
                )
            return self._reranker.is_warm
        except Exception:
            logger.warning("warm-up: reranker failed; first search will pay the init cost", exc_info=True)
            return self._reranker.is_warm
        return True

    # ------------------------------------------------------------------
    # Ingest
    # ------------------------------------------------------------------

    async def ingest_file(
        self,
        path: Path,
        collection: str,
        rebuild_fts: bool = True,
        _vector_collector: list[list[float]] | None = None,
        _chunk_collector: list[str] | None = None,
        *,
        embedder: Embedder,
        namespace: str = DEFAULT_NAMESPACE,
        ingested_by: IngestedBy = "cli",
        collection_root: Path | None = None,
        chunk_ttl_seconds: int | None = None,
        chunk_scopes: list[str] | None = None,
        _access_checked: bool = False,
        _directory_cache: dict[Path, frozenset[tuple[int, int]] | None] | None = None,
        finalize: bool = True,
        reread: bool = False,
        _write_collector: list[str] | None = None,
    ) -> IngestResult:
        """Ingest one file.

        *reread* is ``True`` for a read the user did not ask for (folder sync, the watcher, the reindex job): the file
        keeps the tags and expiry date it had, and a file that cleanup removed is not added back until it is edited
        (the result is then ``ok`` with no chunks). ``False`` is a user's ingest: its arguments decide both.

        *finalize* is ``True`` for a caller that ingests this file on its own (REST, MCP, CLI): when a description
        lifecycle is injected, a successful ingest then settles the collection row and asks for a description through
        :meth:`finalize_collection_change` (without one the method does nothing extra). A caller that ingests many
        files and finalizes once (``ingest_directory``, the sync) passes ``False``.
        """
        # Ownership before anything else (the parse and the embed are the expensive part, and a foreign namespace,
        # or one naming a configured folder with nothing stored, must get neither, nor touch the owner's lock): a batch caller checked once for all its files already.
        if not _access_checked:
            await self.store.assert_collection_creatable(collection, namespace)
        doc_id = doc_id_for_source_path(path)
        source_path = str(path)

        # Skip .acl sidecar files — they are metadata, not indexable content
        if path.suffix == ".acl" or path.name.endswith(".acl"):
            return IngestResult(doc_id=doc_id, source_path=source_path, chunks_created=0, status="ok")

        # Never read the server's own state or credentials, whoever configured the path (operator-trusted collection
        # paths included); only the client-path scope (``allowed_roots``) is skipped for them.
        try:
            self._path_policy.check_secrets(path, directory_cache=_directory_cache)
        except PathUnsafeError:
            logger.warning("refusing to ingest a file in a denied location: %s", path)
            return IngestResult(
                doc_id=doc_id, source_path=source_path, chunks_created=0, status="error",
                error=PATH_DENIED_DETAIL, code=PATH_DENIED_CODE,
            )

        # Size guard — checked before parse; max_file_mb=0 disables the check.
        # Follows symlinks (os.path.getsize dereferences symlinks by design).
        # Boundary: strictly greater-than (size > limit), so a file exactly at
        # the limit is accepted.
        if self._max_file_mb > 0:
            try:
                exceeds = _file_exceeds_limit(path, self._max_file_mb)
                if exceeds:
                    _size_bytes = os.path.getsize(path)  # for human-readable message
            except OSError:
                logger.warning("Cannot stat file for size guard: %s", path, exc_info=True)
                return IngestResult(
                    doc_id=doc_id, source_path=source_path, chunks_created=0, status="error",
                    error=FILE_SIZE_UNKNOWN_DETAIL,
                )
            if exceeds:
                err = IngestError(
                    file_size_mb=math.ceil(_size_bytes / (1024 * 1024)),
                    limit_mb=self._max_file_mb,
                )
                return IngestResult(
                    doc_id=doc_id, source_path=source_path, chunks_created=0, status="error",
                    error=err.message, code=FILE_TOO_LARGE_CODE,
                )

        if reread and await self._stays_removed(collection, doc_id, path):
            return IngestResult(doc_id=doc_id, source_path=source_path, chunks_created=0, status="ok")

        # Parse
        try:
            with record_stage("parse"):
                markdown = await self._parser.parse(path)
        except ParseError as e:
            logger.warning("Failed to parse %s", path, exc_info=True)
            return IngestResult(
                doc_id=doc_id, source_path=source_path, chunks_created=0, status="error",
                error=PARSE_FAILED_REASON_TEMPLATE.format(reason=e.detail), code=PARSE_ERROR_CODE,
            )

        result = await self._ingest_text(
            markdown,
            path,
            collection,
            doc_id,
            rebuild_fts=rebuild_fts,
            _vector_collector=_vector_collector,
            _chunk_collector=_chunk_collector,
            embedder=embedder,
            namespace=namespace,
            ingested_by=ingested_by,
            collection_root=collection_root,
            chunk_ttl_seconds=chunk_ttl_seconds,
            chunk_scopes=chunk_scopes,
            reread=reread,
            _write_collector=_write_collector,
        )
        if finalize and result.status == "ok" and self._description_lifecycle is not None:
            # With ``rebuild_fts`` the ingest already ran the recompute its chunk writes asked for.
            await self._finalize_quietly(
                collection, namespace, recompute=result.needs_recompute and not rebuild_fts
            )
        return result

    def _locked_document(self, collection: str, doc_id: str) -> AbstractAsyncContextManager[None]:
        """Let only one write of a document run at a time.

        A write deletes the document's chunks and then adds the new ones, each under its own store call, so two
        overlapping writes of one document would both add. One lock for every letter case of the collection name, as
        ``SearchStore.lock_for``. The order is always document lock, then collection lock (the store calls made inside
        take that one). The wait is unbounded: the holder embeds its whole document.
        """
        return self._document_locks.hold((collection.casefold(), doc_id))

    async def _stays_removed(self, collection: str, doc_id: str, path: Path) -> bool:
        """Whether cleanup removed the file and it has not been edited since (a re-read then does not parse it)."""
        memory = await self.store.recall_file(collection, doc_id)
        if memory is None or not _is_removed_for_good(memory, _file_time(path)):
            return False
        return await self.store.document_retention(collection, doc_id) is None

    async def _apply_retention(
        self, collection: str, doc_id: str, records: list[ChunkRecord], file_time: str
    ) -> tuple[FileMemory | None, bool]:
        """Give a re-read's *records* the tags and expiry date the file had.

        Called under the document lock, before the delete. *records* carry a new file's values (no tags, the default
        expiry). The values of the stored chunks win over the remembered ones.

        Returns:
            The values the file had (None for a new file), and False when nothing may be written: cleanup removed the
            file and it has not been edited since.
        """
        kept = await self.store.document_retention(collection, doc_id)
        expires_at = kept.expires_at if kept is not None else None
        if kept is None:
            kept = await self.store.recall_file(collection, doc_id)
            if kept is None:
                return None, True
            if _is_removed_for_good(kept, file_time):
                return kept, False
            # An edited file whose date has passed comes back with its old tags and a new default expiry.
            expires_at = records[0].expires_at if _has_passed(kept.expires_at) else kept.expires_at
        for record in records:
            record.scopes = kept.scopes
            record.expires_at = expires_at
        return kept, True

    async def _ingest_text(
        self,
        markdown: str,
        path: Path,
        collection: str,
        doc_id: str,
        *,
        rebuild_fts: bool = True,
        _vector_collector: list[list[float]] | None = None,
        _chunk_collector: list[str] | None = None,
        embedder: Embedder,
        namespace: str = DEFAULT_NAMESPACE,
        ingested_by: IngestedBy = "cli",
        collection_root: Path | None = None,
        chunk_ttl_seconds: int | None = None,
        chunk_scopes: list[str] | None = None,
        disk_backed: bool = True,
        reread: bool = False,
        _write_collector: list[str] | None = None,
    ) -> IngestResult:
        """Enrich, chunk, embed, persist and graph-index already-materialised text.

        The whole post-parse half of ``ingest_file``, split out so the two ingest
        modes of ``POST /ingest`` share one implementation: ``ingest_file`` reads
        ``path`` off disk and calls this, while ``ingest_documents`` passes the
        client-supplied text directly. ``path`` is provenance only here — it names
        the document (source_path, file type, ACL sidecar lookup) and need not
        exist on disk.

        ``disk_backed=False`` says ``path`` names no file on this host (the inline
        mode, S293). It turns off the ``.acl`` sidecar probe — ``path`` is untrusted
        client input there, so reading beside it would apply a stranger's ACL and
        leak whether an arbitrary server path exists — and marks the chunks so the
        maintenance orphan sweep does not read the missing file as a deleted one.

        *_write_collector* receives *doc_id* once the stored chunks of the document may have changed, also when the
        write then fails or is cancelled.
        """
        source_path = str(path)

        # Extract front matter (text files only; binary files skipped to avoid false positives)
        is_text_type = path.suffix.lower() in _FRONT_MATTER_EXTENSIONS
        if is_text_type:
            front_matter, markdown = _extract_front_matter(markdown)
            _acl = front_matter.pop("_acl", None)
        else:
            _acl = None

        # Resolve effective ACL for this document (G15 BE-4)
        acl_result = resolve_acl(path, _acl, allow_sidecar=disk_backed)
        resolved_acl, acl_warnings = acl_result.acl, acl_result.warnings
        # Derive provenance triple for every ChunkRecord (G15 C4 / C5)
        # synthesis: 'collection_default' when resolve_acl found no rule at all
        if acl_result.source is not None:
            _acl_source: str | None = acl_result.source
        else:
            _acl_source = "collection_default"
        # Relativize sidecar_path to collection_root; fall back to basename when unavailable
        _acl_sidecar_path: str | None = None
        _provenance_warnings: list[str] = list(acl_warnings)
        if acl_result.sidecar_path is not None:
            try:
                _rel = Path(acl_result.sidecar_path).relative_to(collection_root)
                _acl_sidecar_path = _rel.as_posix()
            except (ValueError, TypeError):
                _acl_sidecar_path = Path(acl_result.sidecar_path).name
                _provenance_warnings.append(
                    "acl_sidecar_path truncated to filename: sidecar outside collection_root or collection_root unavailable"
                )

        # Derive metadata fields at the call site (Task 3.3).
        file_type = path.suffix.lower().lstrip(".")
        updated_at = _file_time(path)

        # C3a / C3b / C3c: enrichment routing — choose the correct enricher based on
        # source type. Code files go through CodeEnricher (C3c). Docling-parsed sources
        # (pdf, image) go through MarkdownEnricher.preprocess() (C3b). Text-format
        # sources go through MarkdownEnricher.prepare() (C3a).
        suffix = path.suffix.lower()
        if suffix in CODE_EXTENSIONS:
            # C3c path: code file → AST-based symbol enrichment.
            enricher: MarkdownEnricher | CodeEnricher = CodeEnricher()
            scope_table = enricher.prepare(markdown, suffix, path, collection_root)
            heading_table = None
            page_table = None
            # When the `[code]` tree-sitter grammar for this extension is not
            # installed, prepare() records it (via _get_grammar) and enrichment is
            # skipped — no `_symbol_type` metadata is emitted. Surface a per-file
            # warning so ingest callers see why code-aware metadata is absent.
            # Plain string append only — auxiliary-write style, never raises.
            if suffix in missing_code_parser_extensions():
                acl_warnings.append(
                    f"code-aware enrichment skipped for {path.name}: the [code] parser "
                    f"grammar for {suffix} is not installed, so _symbol_type metadata is absent"
                )
        else:
            enricher = MarkdownEnricher()
            subtype = source_subtype_for(path.suffix)
            if is_docling_source(subtype):
                # C3b path: strip markers, build page table; heading enrichment skipped for v1.
                markdown, page_table = enricher.preprocess(markdown)
                heading_table = None
            else:
                # C3a path: text-format sources get heading enrichment.
                heading_table = enricher.prepare(markdown) if is_text_type else []
                page_table = None
            scope_table = None

        # C2: language detection — runs after parse, before chunk
        if self._language_detector is not None:
            try:
                with record_stage("language_detect"):
                    lang = await self._language_detector.detect(
                        markdown,
                        confidence_threshold=self._language_detection_confidence_threshold,
                    )
            except Exception as e:  # noqa: BLE001 — language detector is a pluggable backend; failure degrades to untagged chunks
                logger.warning(
                    "language detection failed for %s — tagging chunks as untagged: %s",
                    path,
                    e,
                )
                lang = ""
        else:
            lang = ""

        # BE-6: code files chunk via the AST chunker, aligned to the scope_table
        # boundaries already built above by CodeEnricher.prepare() (one shared
        # parse pass). Non-code files chunk via DocumentChunker unchanged.
        if suffix in CODE_EXTENSIONS:
            records = self._ast_chunker.chunk(
                markdown,
                doc_id,
                source_path,
                file_type=file_type,
                updated_at=updated_at,
                ingested_by=ingested_by,
                scope_table=scope_table,
                language=lang,
            )
        else:
            records = self._chunker.chunk(
                markdown,
                doc_id,
                source_path,
                file_type=file_type,
                updated_at=updated_at,
                ingested_by=ingested_by,
                language=lang,
            )
        if not records:
            if not reread:
                await self.store.forget_file(collection, doc_id)
            return IngestResult(doc_id=doc_id, source_path=source_path, chunks_created=0, status="ok", warnings=acl_warnings)

        # E2a BE-3: compute expires_at (TTL precedence: request > collection default > null)
        # and assign scopes (normalize [] to None).
        # Validation of chunk_ttl_seconds range [1, 2^31-1] is enforced at the route/MCP
        # layer (BE-4/BE-5); the pipeline trusts its callers to pass valid values.
        if chunk_ttl_seconds is not None:
            # Request-level TTL wins; no meta read needed.
            _effective_ttl: int | None = chunk_ttl_seconds
        else:
            # Fall back to collection default (may itself be None = no expiry).
            # When called from ingest_directory, chunk_ttl_seconds is pre-resolved
            # to avoid N identical meta reads — so this branch only runs for
            # standalone ingest_file calls.
            meta = await self.store.get_collection_meta(collection, namespace=namespace)
            _effective_ttl = meta.default_ttl_seconds if meta is not None else None
        _expires_at: str | None = (
            normalize_iso_utc(datetime.now(UTC) + timedelta(seconds=_effective_ttl))
            if _effective_ttl is not None
            else None
        )
        _scopes: list[str] | None = chunk_scopes if chunk_scopes else None
        for record in records:
            record.expires_at = _expires_at
            record.scopes = _scopes

        # C3a / C3b / C3c: enrich every chunk with symbol or heading/page metadata.
        for record in records:
            if isinstance(enricher, CodeEnricher):
                enrichment = enricher.enrich_chunk(record, scope_table)
            else:
                enrichment = enricher.enrich_chunk(
                    record, heading_table=heading_table, page_table=page_table
                )
            record.metadata.update(enrichment)

        # Assign sequential chunk IDs and propagate ACL + provenance (G15 BE-4)
        for idx, record in enumerate(records):
            record.chunk_id = f"{doc_id}-{idx:06d}"
            record.acl = resolved_acl
            record.acl_source = _acl_source
            record.acl_sidecar_path = _acl_sidecar_path
            record.acl_warning = list(_provenance_warnings)
            if not disk_backed:
                record.metadata[INLINE_CHUNK_METADATA_KEY] = INLINE_CHUNK_METADATA_VALUE

        # Collect chunk texts if requested (before batching)
        if _chunk_collector is not None:
            _chunk_collector.extend(r.text for r in records)

        # E1a / BE-5: graph extraction — runs after chunk IDs are assigned, before embed/persist.
        _graph_enabled = (
            self._graph_extractor is not None
            and self._graph_store is not None
            and self._graph_config is not None
            and self._graph_config.enabled
        )
        _extraction_result = None
        if _graph_enabled:
            chunk_inputs = [
                ChunkInput(
                    chunk_id=r.chunk_id,
                    text=r.text,
                    symbol_type=r.metadata.get("_symbol_type") or None,
                    symbol_subtype=r.metadata.get("_symbol_subtype") or None,
                    containing_function=r.metadata.get("_containing_function") or None,
                    containing_class=r.metadata.get("_containing_class") or None,
                    source_path=r.source_path,
                )
                for r in records
            ]
            try:
                _extraction_result = await self._graph_extractor.extract(chunk_inputs, doc_id, collection)
                if _extraction_result.fatal_error:
                    return IngestResult(
                        doc_id=doc_id,
                        source_path=source_path,
                        chunks_created=0,
                        status="error",
                        error=_extraction_result.fatal_error,
                        warnings=acl_warnings,
                    )
            except Exception:
                logger.warning(
                    "Graph extraction raised unexpectedly; skipping graph for %r in %r",
                    doc_id, collection,
                    exc_info=True,
                )
                _extraction_result = None

        # Embed first batch to initialise embedding_dim before ensure_collection
        first_batch = records[:_INGEST_CHUNK_BATCH_SIZE]
        first_vectors = await embedder.embed([r.text for r in first_batch])
        for record, vector in zip(first_batch, first_vectors):
            record.vector = vector

        # Persist
        with record_stage("persist"):
            chunks_created = 0
            needs_recompute = False
            try:
                await self.store.ensure_collection(collection, embedder.embedding_dim, namespace=namespace)
                async with self._locked_document(collection, doc_id):
                    # What a failed write leaves behind for the next re-read: a user's ingest, what it asked for.
                    kept: FileMemory | None = None
                    if not reread:
                        kept = FileMemory(records[0].scopes, records[0].expires_at, updated_at)
                    else:
                        kept, may_write = await self._apply_retention(collection, doc_id, records, updated_at)
                        if not may_write:
                            return IngestResult(
                                doc_id=doc_id, source_path=source_path, chunks_created=0, status="ok",
                                warnings=acl_warnings,
                            )
                    written = False
                    try:
                        if _write_collector is not None:
                            _write_collector.append(doc_id)
                        try:
                            await self.store.delete_document(
                                collection, doc_id, namespace=namespace, skip_fts_optimize=True
                            )
                        except StoreBusyError:
                            if _write_collector is not None:
                                _write_collector.pop()  # the lock was never taken: nothing was removed
                            raise
                        for i in range(0, len(records), _INGEST_CHUNK_BATCH_SIZE):
                            batch = records[i : i + _INGEST_CHUNK_BATCH_SIZE]
                            if i == 0:
                                # First batch already embedded above; vectors are set on records
                                vectors = first_vectors
                            else:
                                vectors = await embedder.embed([r.text for r in batch])
                                for record, vector in zip(batch, vectors):
                                    record.vector = vector
                            if _vector_collector is not None:
                                _vector_collector.extend(vectors)
                            ingest_result = await self.store.ingest_chunks(
                                collection,
                                batch,
                                embedding_model=embedder.model_name,
                                namespace=namespace,
                                _is_continuation=(i > 0),
                            )
                            chunks_created += ingest_result.chunks_ingested
                            needs_recompute = needs_recompute or ingest_result.needs_recompute
                        written = True
                    finally:
                        # Also on a cancellation: the old chunks may be gone, and with them the only copy.
                        if not written and kept is not None:
                            try:
                                await self.store.remember_file(collection, doc_id, kept)
                            except Exception:  # the write's own failure is the one to report
                                logger.warning(
                                    "Could not remember the tags and expiry date of %s in %r", path, collection,
                                    exc_info=True,
                                )
            except StoreBusyError:
                return IngestResult(
                    doc_id=doc_id, source_path=source_path, chunks_created=0, status="error",
                    error=WRITE_BUSY_DETAIL, warnings=acl_warnings,
                )

            if rebuild_fts and needs_recompute:
                await self.recompute_collection_meta(collection, self._global_embedder, namespace=namespace)

            if rebuild_fts:
                await refresh_fts(self.store, collection)

        # E2g BE-7: tracks whether this ingest wrote new code-symbol graph
        # nodes/edges via the BE-3 def/ref write further down — drives the
        # on_defref_edges_written hook. Deliberately NOT set by the E1a
        # co-occurrence write above: that path also fires for prose-only
        # ingests with no code-symbol (calls/imports/defines/inherits) edges,
        # and a PageRank recompute over pure prose entities is wasted work.
        _code_symbol_edges_written = False

        # E1a / BE-5: write graph extraction results after persist completes.
        if _graph_enabled and _extraction_result is not None:
            if _extraction_result.warnings:
                acl_warnings.extend(_extraction_result.warnings)
            try:
                # Under the collection lock, as graph GC is: GC deletes every node that has no mention, so it must
                # not run between this document's nodes and its mentions.
                async with self.store.locked_collection(collection):
                    await self._graph_store.ensure_graph_tables(collection, ns=namespace)
                    if _extraction_result.degraded:
                        # Prose NER did not run, so this result carries code symbols
                        # only. The mention delete below would otherwise strip the
                        # document's prose mentions while its previous prose EDGES
                        # survived (the write is skipped when there are no nodes or
                        # edges to write) — edges asserting relations for a document
                        # that now records mentioning nothing, which mention-based
                        # orphan GC cannot clean because it bails on an empty
                        # mentions table. Delete the doc's graph rows so the
                        # contribution is consistently "code symbols only" rather
                        # than half-removed (2026-08-19-030 C2-I-2).
                        await self._graph_store.delete_graph_by_doc(collection, doc_id, ns=namespace)
                    if _extraction_result.nodes or _extraction_result.edges:
                        await self._graph_store.write_graph(
                            collection, _extraction_result.nodes, _extraction_result.edges, ns=namespace
                        )
                    # E2b: delete existing mentions for this doc, then write new ones
                    await self._graph_store.delete_mentions_by_doc(collection, doc_id, ns=namespace)
                    await self._graph_store.write_mentions(collection, _extraction_result.mentions, ns=namespace)
                    edge_count = await self._graph_store.edge_count(collection, ns=namespace)
                if edge_count >= self._graph_config.backend_threshold_edges:
                    hint = (
                        f"Graph edge count ({edge_count:,}) has reached "
                        f"backend_threshold_edges ({self._graph_config.backend_threshold_edges:,}). "
                        "NetworkX in-memory traversal may become latency-noticeable. "
                        "Consider pruning old documents or increasing backend_threshold_edges."
                    )
                    logger.warning(hint)
                    acl_warnings.append(hint)
            except Exception:
                logger.warning(
                    "Graph write failed for %r in %r; graph data may be incomplete",
                    doc_id, collection,
                    exc_info=True,
                )
                acl_warnings.append(
                    f"Graph write failed for {doc_id!r}: graph data may be incomplete"
                )

        # E2g BE-3 / Finding 3: when graph_extractor AND defref_extractor are both
        # wired (the real production configuration — see create_pipeline() and
        # app.py), both extractors compute the SAME node ID for a chunk's primary
        # code_symbol (both route through make_code_symbol_qualified_name(name,
        # source_path) — graph_extractor.py:218-219 vs defref_extractor.py's
        # _symbol_id()). write_graph()'s merge_insert().when_matched_update_all()
        # means whichever extractor writes second — DefRefExtractor, since this
        # block runs after the E1a graph-write block above — wins on ALL shared
        # columns for that node row. entity_name/entity_type always agree (both
        # write the bare symbol name + EntityType.code_symbol), so identity/type
        # are stable; entity_subtype differs (chunk.symbol_subtype vs
        # f"{lang}-{kind}") and DefRefExtractor's value wins because it writes
        # last. That subtype is also read by def/ref GC exemption and
        # delete_defref_graph_by_doc module-node classification.
        #
        # E2g BE-3: DefRefExtractor — post-persist def/ref edge extraction for
        # code files. Unlike the E1a graph-write block above (whose extraction
        # runs BEFORE persist and only its write runs after), BE-3 runs BOTH
        # extraction and write after persist completes — a deliberate, simpler
        # choice since DefRefExtractor needs only the whole-file text (already
        # available via `markdown`) and no post-chunk-ID data. Both steps live
        # inside one try/except that logs WARNING and never raises
        # (never-propagate contract, same as E1a). Extraction is atomic —
        # either extract() returns a full GraphExtractionResult or raises; a
        # mid-parse failure never reaches write_graph, so no partial edges are
        # ever persisted for the file.
        _defref_enabled = (
            self._defref_extractor is not None
            and self._graph_store is not None
            and self._graph_config is not None
            and self._graph_config.enabled
            and suffix in DEFREF_SUPPORTED_EXTENSIONS
        )
        if _defref_enabled:
            try:
                _defref_result = await self._defref_extractor.extract(
                    file_text=markdown,
                    file_path=str(path),
                    doc_id=doc_id,
                    collection=collection,
                    ns=namespace,
                )
                if _defref_result.warnings:
                    acl_warnings.extend(_defref_result.warnings)
                await self._graph_store.ensure_graph_tables(collection, ns=namespace)
                preserve_ids = frozenset(n.id for n in _defref_result.nodes)
                await self._graph_store.delete_defref_graph_by_doc(
                    collection,
                    doc_id,
                    namespace,
                    preserve_node_ids=preserve_ids,
                )
                if _defref_result.nodes or _defref_result.edges:
                    await self._graph_store.write_graph(
                        collection, _defref_result.nodes, _defref_result.edges, ns=namespace
                    )
                    _code_symbol_edges_written = True
            except Exception:
                logger.warning(
                    "DefRef extraction failed for %r in %r; def/ref edges may be incomplete",
                    doc_id, collection,
                    exc_info=True,
                )
                acl_warnings.append(
                    f"DefRef extraction failed for {doc_id!r}: def/ref edges may be incomplete"
                )

        # E2g BE-7: post-ingest PageRank recompute hook. Fires only after the
        # BE-3 def/ref write persists new code-symbol nodes/edges — never for
        # prose-only ingests that only wrote E1a co-occurrence edges — inside
        # the same auxiliary-write safety pattern (try/except + WARNING +
        # return normally, never-propagate invariant). pipeline.py holds only
        # a Callable — no import of MaintenanceLoop.
        if _code_symbol_edges_written and self.on_defref_edges_written is not None:
            try:
                self.on_defref_edges_written(collection, namespace)
            except Exception:
                logger.warning(
                    "PageRank recompute callback failed for %r in %r; "
                    "PageRank scores may be stale",
                    doc_id, collection,
                    exc_info=True,
                )

        # E2f BE-5: post-ingest synonym enrichment hook.
        # Fires after write_graph() completes, inside the same auxiliary-write safety
        # pattern (try/except + WARNING + return normally). Gated by enrichment_auto.
        # pipeline.py holds only a Callable — no import of MaintenanceLoop.
        if (
            _graph_enabled
            and self.on_synonym_edges_written is not None
            and self._graph_config is not None
            and getattr(self._graph_config, "enrichment_auto", True)
        ):
            try:
                self.on_synonym_edges_written(collection, namespace)
            except Exception:
                logger.warning(
                    "Synonym enrichment callback failed for %r in %r; "
                    "synonym edges may be incomplete",
                    doc_id, collection,
                    exc_info=True,
                )

        return IngestResult(
            doc_id=doc_id,
            source_path=source_path,
            chunks_created=chunks_created,
            status="ok",
            needs_recompute=needs_recompute,
            warnings=acl_warnings,
        )

    async def ingest_directory(
        self,
        path: Path,
        collection: str,
        glob_pattern: str = "**/*",
        progress_cb: Callable[[int, int], None | Awaitable[None]] | None = None,
        exclude_paths: frozenset[str] | None = None,
        on_file_complete: Callable[[Path], None] | None = None,
        namespace: str = DEFAULT_NAMESPACE,
        *,
        embedder: Embedder,
        ingested_by: IngestedBy = "cli",
        collection_root: Path | None = None,
        rebuild_fts: bool = True,
        chunk_ttl_seconds: int | None = None,
        chunk_scopes: list[str] | None = None,
        reread: bool = False,
        isolate_failures: bool = False,
        should_stop: Callable[[], bool] | None = None,
    ) -> list[IngestResult]:
        """Ingest every file of *path* that matches *glob_pattern*; *reread* as for :meth:`ingest_file`.

        By default a file that raises aborts the run. With *isolate_failures* it becomes an ``error`` result and the
        other files are still ingested; the batch is then finalized once any file was rewritten (old chunks deleted
        included), also when the run itself fails or is cancelled. *should_stop* is asked before each file: ``True``
        ends the run there.

        Returns:
            One result per file processed, so fewer than the files found when *should_stop* ended the run.

        Raises:
            IngestTooManyFilesError: more than ``max_discovered_files`` files qualify; nothing was read or written.
        """
        # Ownership first (once for the whole directory): a foreign namespace, or a configured folder's name
        # with nothing stored, is refused before the tree is walked,
        # any file is parsed or embedded, or the owner's collection lock is touched.
        await self.store.assert_collection_creatable(collection, namespace)
        # Collect and filter files: the walk runs off the event loop and stops at ``max_discovered_files``.
        files = await asyncio.to_thread(
            _discover_ingest_files, path, glob_pattern, self._path_policy, self._max_discovered_files
        )

        if exclude_paths is not None:
            files = [f for f in files if str(f) not in exclude_paths]

        if not files:
            return []

        results: list[IngestResult] = []
        total = len(files)

        effective_batch_ttl = await self._resolve_batch_ttl(
            collection, chunk_ttl_seconds, namespace=namespace
        )

        directory_cache: dict[Path, frozenset[tuple[int, int]] | None] = {}
        # Documents whose stored chunks may have changed; tracked only when a file's failure does not end the run.
        write_started: list[str] | None = [] if isolate_failures else None

        async def finalize() -> None:
            ok_ids = {r.doc_id for r in results if r.status == "ok"} if write_started else set()
            await self._finalize_batch_ingest(
                collection,
                results,
                namespace=namespace,
                rebuild_fts=rebuild_fts,
                partial_write=not ok_ids.issuperset(write_started or ()),
            )

        try:
            for done_count, file_path in enumerate(files, start=1):
                if should_stop is not None and should_stop():
                    break
                try:
                    result = await self.ingest_file(
                        file_path,
                        collection,
                        rebuild_fts=False,
                        embedder=embedder,
                        namespace=namespace,
                        collection_root=collection_root,
                        ingested_by=ingested_by,
                        chunk_ttl_seconds=effective_batch_ttl,
                        chunk_scopes=chunk_scopes,
                        _access_checked=True,
                        _directory_cache=directory_cache,
                        finalize=False,
                        reread=reread,
                        _write_collector=write_started,
                    )
                except Exception:
                    if not isolate_failures:
                        raise
                    logger.warning("directory ingest: %s failed; continuing", file_path, exc_info=True)
                    result = IngestResult(
                        doc_id=doc_id_for_source_path(file_path), source_path=str(file_path), chunks_created=0,
                        status="error", error=FILE_INGEST_FAILED_DETAIL,
                    )
                else:
                    if isolate_failures and result.status != "ok":
                        logger.warning("directory ingest: %s failed: %s", file_path, result.error)
                results.append(result)
                if on_file_complete is not None and result.status == "ok":
                    on_file_complete(file_path)
                if progress_cb is not None:
                    ret = progress_cb(done_count, total)
                    if inspect.isawaitable(ret):
                        await ret
        except BaseException:
            if isolate_failures:
                try:
                    await finalize()
                except Exception:  # the run's own failure or cancellation is the one to report
                    logger.warning(
                        "Could not finalize collection %r after an interrupted directory ingest", collection,
                        exc_info=True,
                    )
            raise

        await finalize()

        return results

    async def _resolve_batch_ttl(
        self, collection: str, chunk_ttl_seconds: int | None, *, namespace: str
    ) -> int | None:
        """Resolve the effective chunk TTL once for a whole batch (E2a BE-3).

        A per-request TTL always wins over the collection default; otherwise the
        default is read once here and passed down as ``chunk_ttl_seconds``, so the
        per-document ingest skips N identical metadata fetches.
        """
        if chunk_ttl_seconds is not None:
            return chunk_ttl_seconds
        meta = await self.store.get_collection_meta(collection, namespace=namespace)
        return meta.default_ttl_seconds if meta is not None else None

    async def _finalize_batch_ingest(
        self,
        collection: str,
        results: list[IngestResult],
        *,
        namespace: str,
        rebuild_fts: bool = True,
        partial_write: bool = False,
    ) -> None:
        """Rebuild FTS once, then finalize the collection after a batch ingest.

        Shared by ``ingest_directory`` and ``ingest_documents`` so a batch pays the FTS optimize and the centroid
        recompute once, not per document. No-op when no document in the batch was ingested successfully, unless
        *partial_write* says a document without an ``ok`` result may have changed the stored chunks (its own recompute
        signal is lost with it, so one is asked for); the finalizing itself is :meth:`finalize_collection_change`.
        """
        if not partial_write and not any(r.status == "ok" for r in results):
            return
        if rebuild_fts:
            await refresh_fts(self.store, collection)
        await self.finalize_collection_change(
            collection, namespace, recompute=partial_write or any(r.needs_recompute for r in results)
        )

    async def finalize_collection_change(
        self, collection: str, namespace: str, *, recompute: bool, force: bool = False
    ) -> None:
        """Settle a collection's row after its documents changed, then ask for a description: the one routine every
        path that adds, replaces or removes documents ends with (batch ingest, single-file ingest, incremental sync
        and watcher, document delete, orphan sweep, expired-chunk pruning).

        The order matters. The stamp comes first, so a recompute that fails (a busy collection lock) still leaves it.
        A re-ingest deletes a document's chunks before it adds them, and when that delete empties the collection it
        zeroes the incremental centroid sum, so the change leaves the row's counts stale and ``needs_recompute`` set
        until the recompute runs (*recompute* says the caller saw that signal; *force* runs it even when the row does
        not say so, for a caller that changed chunks without touching the row). The recompute therefore precedes the
        request: the lifecycle reads the row itself and applies its 20% rule to counts that are right (S18, S24). The
        request returns at once: the model call runs in the lifecycle's own task and this method never awaits it
        (S17, S25). Without a lifecycle (``[description]`` off, eval, installer) no request is made (S19).

        A failure of the stamp or the recompute propagates, as it always did for a batch ingest.
        """
        await self.store.touch_last_indexed(collection, datetime.now(UTC), namespace=namespace)
        if recompute:
            await self.recompute_collection_meta(collection, self._global_embedder, namespace=namespace, force=force)
        if self._description_lifecycle is not None:
            # Imported here, not at module level: the lifecycle module imports the generator and the LLM client
            # protocol, which a pipeline that never generates (CLI store commands, eval, installer) must not load.
            from archon_search.description_lifecycle import GenerationKind

            await self._description_lifecycle.request_generation(collection, namespace, GenerationKind.INGEST)

    async def _finalize_quietly(
        self, collection: str, namespace: str, *, recompute: bool, force: bool = False
    ) -> None:
        """:meth:`finalize_collection_change` for a caller whose documents are written and whose own result must not
        depend on it (a single-file ingest, a delete, a maintenance pass): a failure (a busy lock, an unreadable row)
        is logged and the counts or description lag until the next change."""
        try:
            await self.finalize_collection_change(collection, namespace, recompute=recompute, force=force)
        except Exception:
            logger.warning(
                "Could not settle collection %r after its documents changed; its counts or description may lag "
                "until the next change",
                collection,
                exc_info=True,
            )

    async def finalize_after_removal(self, collection: str, namespace: str, counts_stale: bool = False) -> None:
        """:meth:`_finalize_quietly` for a path that only removed documents (a document delete, the orphan sweep,
        expired-chunk pruning). A delete subtracts the removed chunks from the row itself, so a recompute is needed
        only when that subtraction could not run (``needs_recompute``); *counts_stale* says the caller removed chunks
        without touching the row (expiry pruning), which always needs a forced one. Without a lifecycle nothing is
        done: a removal without descriptions stays exactly what it was.
        """
        if self._description_lifecycle is None:
            return
        recompute = counts_stale
        if not recompute:
            try:
                meta = await self.store.get_collection_meta(collection, namespace=namespace)
            except Exception:
                logger.warning("Could not read the row of collection %r after a removal", collection, exc_info=True)
                return
            recompute = meta is not None and meta.needs_recompute
        await self._finalize_quietly(collection, namespace, recompute=recompute, force=counts_stale)

    async def ingest_documents(
        self,
        documents: list[dict[str, Any]],
        collection: str,
        *,
        embedder: Embedder,
        namespace: str = DEFAULT_NAMESPACE,
        ingested_by: IngestedBy = "http",
        chunk_ttl_seconds: int | None = None,
        chunk_scopes: list[str] | None = None,
    ) -> list[IngestResult]:
        """Ingest documents whose text is supplied inline, not read from disk.

        The ``documents`` mode of ``POST /ingest`` — the only ingest mode available
        to a network client, which cannot place files on the server host. Each item
        is ``{"text": str, "source_path": str}``; ``source_path`` is the document's
        logical identity (it need not exist on disk) and seeds the ``doc_id``, so
        re-ingesting the same ``source_path`` replaces that document's chunks.

        Everything after the file read is the path-based ingest: ``_ingest_text``
        enriches, chunks, embeds, persists and graph-indexes each document, then
        ``_finalize_batch_ingest`` rebuilds FTS and refreshes collection metadata
        once for the batch. It runs with ``disk_backed=False``, so no ``.acl``
        sidecar is read beside the client-supplied path and the chunks are marked
        as having no backing file for the maintenance orphan sweep.
        """
        await self.store.assert_collection_creatable(collection, namespace)
        if not documents:
            return []

        effective_batch_ttl = await self._resolve_batch_ttl(
            collection, chunk_ttl_seconds, namespace=namespace
        )

        results: list[IngestResult] = []
        for document in documents:
            raw_source_path = str(document.get("source_path") or "").strip()
            text = document.get("text") or ""
            if not raw_source_path or not text:
                # The HTTP boundary rejects these with 422/400, so this guards direct
                # library callers only; the code is deliberately not PARSE_ERROR_CODE,
                # which belongs to a genuine ParseError on a real document.
                results.append(IngestResult(
                    doc_id="",
                    source_path=str(Path(raw_source_path).resolve()) if raw_source_path else "",
                    chunks_created=0,
                    status="error",
                    error="document requires a non-empty 'text' and 'source_path'",
                    code=INVALID_DOCUMENT_CODE,
                ))
                continue
            # Resolve once: _ingest_text stores ``str(path)`` as the chunk source_path,
            # and the doc_id must come from the same normalized spelling or nothing can
            # ever delete these chunks again.
            path = Path(raw_source_path).resolve()
            results.append(await self._ingest_text(
                text,
                path,
                collection,
                doc_id_for_source_path(path),
                rebuild_fts=False,
                disk_backed=False,
                embedder=embedder,
                namespace=namespace,
                ingested_by=ingested_by,
                chunk_ttl_seconds=effective_batch_ttl,
                chunk_scopes=chunk_scopes,
            ))

        await self._finalize_batch_ingest(collection, results, namespace=namespace)
        return results

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    def _effective_top_k(self, top_k: int | None) -> int:
        """The result count of a search: the request's *top_k*, else the configured ``top_k_return``."""
        return self._top_k_return if top_k is None else top_k

    def _candidate_pool(self, top_k: int | None) -> int:
        """The candidate pool of a search: the configured pool, raised to at least *top_k*."""
        pool = max(self._top_k_retrieve * _CANDIDATE_POOL_MULTIPLIER, _MIN_CANDIDATE_POOL)
        return pool if top_k is None else max(pool, top_k)

    def _leg_trim(self, top_k: int | None) -> int:
        """The per-collection candidate trim of a multi-path search: the configured trim, raised to at least *top_k*."""
        trim = max(self._fanout_leg_trim, 1)
        return trim if top_k is None else max(trim, top_k)

    async def search(
        self,
        query: str,
        collection: str,
        namespace: str = DEFAULT_NAMESPACE,
        *,
        embedder: Embedder,
        filters: SearchFilters | None = None,
        query_vector: list[float] | None = None,
        rag_fusion: bool = False,
        rag_fusion_generator: RAGFusionGenerator | None = None,
        rag_fusion_config: RAGFusionConfig | None = None,
        graph_mode: str | None = None,
        scope_filter: str | None = None,
        rerank: bool = True,
        top_k: int | None = None,
        fts_only: bool = False,
    ) -> SearchPipelineResult:
        """*rerank=False* skips the cross-encoder stage and returns the fused
        vector+FTS ranking — how a caller degrades when the reranker is still
        cold rather than blocking a request on the model build (S286).

        *fts_only=True* is the same degrade one stage earlier: the query is never
        embedded, so the ranking comes from the FTS leg alone. Callers pass it
        when the embedder is still cold and waiting for its build would park the
        request past the client's read timeout (S290). RAG Fusion and graph modes
        both need to embed, so they are skipped in that mode; an already-computed
        *query_vector* removes the need to embed and cancels the degrade. HyDE
        does not reach that case during a cold window — generating its vector
        would itself use the cold embedder, so the routes skip it upstream.

        *top_k*, when given, is the number of results instead of the configured
        ``top_k_return`` and raises the candidate pool to at least that many, so up to
        *top_k* results return (exactly *top_k* when enough candidates survive the
        ACL, glob and wildcard-scope post-filters). ``None`` keeps the configured ``top_k_return`` and pool.
        ``graph_mode="global"`` has no pool: it ranks the community representatives, at most
        ``[graph].max_global_candidates``, so it can return fewer than *top_k*."""
        # --- Graph expansion (naive mode) — applied to original query before all other paths ---
        # Expansion is applied to the original query only.  RAG Fusion variants are generated
        # from the original (unexpanded) query.  HyDE uses the original query; when expansion
        # is active the expanded text is used for both FTS and vector embedding.
        effective_query = query
        graph_expansion_applied = False
        # S290 degrade: with no vector and no way to get one in time, only the FTS
        # leg can run — so drop the paths that exist solely to embed something.
        fts_only = fts_only and query_vector is None
        if fts_only:
            rag_fusion = False
            graph_mode = None
        if graph_mode == "ppr":
            return await self._search_ppr_mode(
                collection, query, namespace,
                filters=filters,
                scope_filter=scope_filter,
                rerank=rerank,
                top_k=top_k,
            )
        if graph_mode in ("local", "global"):
            return await self._search_graph_mode(  # type: ignore[return-value]
                graph_mode, collection, query, namespace,
                filters=filters,
                scope_filter=scope_filter,
                rerank=rerank,
                top_k=top_k,
            )
        if graph_mode == "naive" and self._graph_expander is not None:
            expanded_text = await self._search_graph_mode(
                "naive", collection, query, namespace, scope_filter=scope_filter, rerank=rerank,
            )
            if isinstance(expanded_text, str) and expanded_text != query:
                graph_expansion_applied = True
                effective_query = expanded_text

        # --- RAG Fusion path ---
        if (
            rag_fusion
            and rag_fusion_generator is not None
            and rag_fusion_config is not None
            and rag_fusion_config.enabled
        ):
            # 0. Vector conflict guard: ignore caller-supplied query_vector when RAG Fusion active.
            if query_vector is not None:
                logger.warning(
                    "rag_fusion=True received with pre-computed query_vector=%s; ignoring query_vector",
                    _query_fingerprint(query),
                )
                query_vector = None

            # 1. FTS-only guard.
            if not await self.store.has_vector_index(collection):
                result = await self._search_standard(
                    effective_query, collection, namespace, embedder=embedder,
                    filters=filters, query_vector=None,
                    rag_fusion_attempted=True, scope_filter=scope_filter, rerank=rerank, top_k=top_k,
                )
                result.graph_expansion_applied = graph_expansion_applied
                return result

            # 2. Generate variants from the ORIGINAL (unexpanded) query.
            try:
                variants = await rag_fusion_generator.generate_variants(query)
            except Exception as exc:  # noqa: BLE001 — pluggable LLM variant generator; any failure falls back to standard search
                warning = _rag_fusion_failure_warning(exc, query)
                fallback = await self._search_standard(
                    effective_query, collection, namespace, embedder=embedder,
                    filters=filters, query_vector=None,
                    rag_fusion_attempted=True, scope_filter=scope_filter, rerank=rerank, top_k=top_k,
                )
                fallback.rag_fusion_warning = warning
                fallback.graph_expansion_applied = graph_expansion_applied
                return fallback

            # 3. All queries: slot 0 = effective_query (expanded if applicable); variants from original.
            all_queries = [effective_query] + variants

            # 4. Embed all queries in parallel.
            try:
                vectors = await asyncio.gather(*[embedder.embed_one(q) for q in all_queries])
            except Exception:  # noqa: BLE001 — embedder backend failure falls back to single-query search
                logger.warning(
                    "rag_fusion embedding stage failed for query=%s; falling back to single-query search",
                    _query_fingerprint(query),
                )
                fallback = await self._search_standard(
                    effective_query, collection, namespace, embedder=embedder,
                    filters=filters, query_vector=None,
                    rag_fusion_attempted=True, scope_filter=scope_filter, rerank=rerank, top_k=top_k,
                )
                fallback.rag_fusion_warning = RAG_FUSION_FAILED_WARNING
                fallback.graph_expansion_applied = graph_expansion_applied
                return fallback

            # 5. Parallel variant searches using hybrid_search_with_trace.
            # Exact scope_filter is pushed to the store; wildcard is applied Python-side after fusion.
            _rag_scope = scope_filter if scope_filter and not scope_filter.endswith("*") else None
            _rag_candidate_depth = self._candidate_pool(top_k)
            search_calls = [
                self.store.hybrid_search_with_trace(
                    collection, v, query, candidate_depth=_rag_candidate_depth,
                    filters=filters, scope_filter=_rag_scope,
                )
                for v in vectors
            ]
            raw_results = await asyncio.gather(*search_calls, return_exceptions=True)

            # 6. Partition successes and failures.
            successful_results: list[list[ScoredSearchCandidate]] = []
            for idx, r in enumerate(raw_results):
                if isinstance(r, BaseException):
                    logger.warning(
                        "rag_fusion variant search %d failed for query=%s: %s",
                        idx, _query_fingerprint(query), type(r).__name__,
                    )
                else:
                    successful_results.append(r)  # type: ignore[arg-type]

            if not successful_results:
                # All searches failed — fall back to standard single-query search.
                result = await self._search_standard(
                    effective_query, collection, namespace, embedder=embedder,
                    filters=filters, query_vector=None,
                    rag_fusion_attempted=True, scope_filter=scope_filter, rerank=rerank, top_k=top_k,
                )
                result.rag_fusion_warning = RAG_FUSION_FAILED_WARNING
                result.graph_expansion_applied = graph_expansion_applied
                return result

            # rag_fusion_queries_used = successful variant searches (not counting original).
            # The original query is index 0; variants start at 1.
            num_successful_variants = sum(
                1 for idx, r in enumerate(raw_results)
                if idx > 0 and not isinstance(r, BaseException)
            )

            # 7. Fuse results.
            fused = _fuse_rag_fusion_results(successful_results)

            # 7b. Apply source_path_glob post-filter (store.hybrid_search_with_trace does not filter).
            if filters and filters.source_path_glob:
                _glob = filters.source_path_glob
                fused = [c for c in fused if fnmatch.fnmatchcase(c.source_path, _glob)]

            # 7c. Apply wildcard scope post-filter (exact scope was handled in store call above).
            if scope_filter and scope_filter.endswith("*"):
                fused = _apply_scope_wildcard_filter(fused, scope_filter)

            # 8. ACL filter on fused set.
            fused, acl_filtered = apply_acl_filter(fused, lambda c: c.acl, namespace)

            # 9. Rerank on fused set using the original query.
            if self._reranker is not None and rerank:
                fused = await self._reranker.rerank_candidates(
                    query, fused, top_k=self._effective_top_k(top_k)
                )
            else:
                fused = fused[:self._effective_top_k(top_k)]

            results = [self._candidate_to_search_result(c) for c in fused]
            # rag_fusion_applied=True only when at least one variant was generated and searched.
            # When variants=[], num_successful_variants=0 and rag_fusion_applied=False.
            rag_fusion_applied = num_successful_variants > 0
            return SearchPipelineResult(
                results=results,
                acl_filtered=acl_filtered,
                rag_fusion_applied=rag_fusion_applied,
                rag_fusion_queries_used=num_successful_variants,
                rag_fusion_attempted=True,
                rag_fusion_warning=None if rag_fusion_applied or not variants else RAG_FUSION_FAILED_WARNING,
                graph_expansion_applied=graph_expansion_applied,
            )

        # --- Standard path ---
        # When graph expansion is active, re-embed the expanded text (pass query_vector=None).
        # When no expansion, honour the caller-supplied query_vector (e.g. HyDE pre-computed vector).
        effective_query_vector = None if graph_expansion_applied else query_vector
        result = await self._search_standard(
            effective_query, collection, namespace, embedder=embedder,
            filters=filters, query_vector=effective_query_vector,
            scope_filter=scope_filter, rerank=rerank, fts_only=fts_only, top_k=top_k,
        )
        result.graph_expansion_applied = graph_expansion_applied
        return result

    async def _search_graph_mode(
        self,
        graph_mode: str,
        collection: str,
        query: str,
        namespace: str = DEFAULT_NAMESPACE,
        *,
        filters: SearchFilters | None = None,
        scope_filter: str | None = None,
        rerank: bool = True,
        top_k: int | None = None,
    ) -> SearchPipelineResult | str:
        """Dispatch for graph retrieval modes.

        Returns:
        - ``SearchPipelineResult`` for 'local' and 'global' modes.
        - ``str`` (expanded query text) for 'naive' mode.
        """
        assert scope_filter is None, (
            "scope_filter must be None in graph-mode paths — check the 422 guard"
        )
        if graph_mode == "naive":
            if self._graph_expander is None:
                return query
            expanded = await self._graph_expander.expand(query, collection, ns=namespace)
            return expanded.expanded_text if expanded.expansion_applied else query

        if graph_mode == "local":
            return await self._search_local_mode(query, collection, namespace, filters=filters, rerank=rerank, top_k=top_k)


        if graph_mode == "global":
            if self._graph_store is None:
                logger.warning(
                    "_search_graph_mode: graph_mode='global' but no graph_store; "
                    "falling back to standard search (collection=%r)", collection,
                )
                return await self._search_standard(
                    query, collection, namespace, embedder=self._global_embedder, filters=filters, rerank=rerank, top_k=top_k,
                )
            communities = await self._graph_store.list_community_representatives(collection, ns=namespace)
            if not communities:
                raise GraphCommunitiesNotBuiltError(collection)

            chunk_ids: list[str] = []
            for comm in communities:
                chunk_ids.extend(comm.representative_chunk_ids)
            max_cands = self._graph_config.max_global_candidates if self._graph_config else 100
            chunk_ids = chunk_ids[:max_cands]

            rows = await self.store.get_chunks_by_ids(collection, chunk_ids)
            if not rows:
                logger.warning(
                    "_search_graph_mode global: no chunks found for collection %r; "
                    "falling back to standard search", collection,
                )
                return await self._search_standard(
                    query, collection, namespace, embedder=self._global_embedder, filters=filters, rerank=rerank, top_k=top_k,
                )

            candidates = [_row_to_graph_candidate(r, collection) for r in rows]
            candidates, acl_filtered = apply_acl_filter(candidates, lambda c: c.acl, namespace)

            if not candidates:
                logger.warning(
                    "_search_graph_mode global: all candidates filtered by ACL for collection %r; "
                    "falling back to standard search", collection,
                )
                return await self._search_standard(
                    query, collection, namespace, embedder=self._global_embedder, filters=filters, rerank=rerank, top_k=top_k,
                )

            if rerank and self._reranker is not None:
                candidates = await self._reranker.rerank_candidates(query, candidates, top_k=self._effective_top_k(top_k))
            else:
                candidates = sorted(
                    candidates, key=lambda c: (-c.score_breakdown.rrf_score, c.chunk_id)
                )[:self._effective_top_k(top_k)]

            return SearchPipelineResult(
                results=[self._candidate_to_search_result(c) for c in candidates],
                acl_filtered=acl_filtered,
                graph_expansion_applied=True,
            )

        # Unknown mode — log and fall through to standard
        logger.warning("_search_graph_mode: unknown graph_mode=%r; falling back", graph_mode)
        return await self._search_standard(
            query, collection, namespace, embedder=self._global_embedder, filters=filters, rerank=rerank, top_k=top_k,
        )

    async def _search_ppr_mode(
        self,
        collection: str,
        query: str,
        namespace: str = DEFAULT_NAMESPACE,
        *,
        filters: SearchFilters | None = None,
        scope_filter: str | None = None,
        rerank: bool = True,
        top_k: int | None = None,
    ) -> SearchPipelineResult:
        """Personalized PageRank retrieval mode (E2h BE-6).

        Flow:
        S1. Walk the graph via PPRWalker to get top-K entity-linked chunk IDs.
            No walker / no graph_store → fall back to hybrid (ppr_entities_matched=0).
        S2. No entities matched → fall back to hybrid (ppr_entities_matched=0).
        S3. Fetch PPR chunk rows from store.
            No rows → fall back to hybrid (ppr_entities_matched=N).
        S4. Apply ACL filter on PPR candidates.
            All filtered → fall back to hybrid.
        S5. Embed query; run hybrid search for merge candidates.
        S6. Merge: PPR chunks first, then non-duplicate hybrid candidates.
        S7. Rerank merged set; return top-k with graph_expansion_applied=True.
        """
        assert scope_filter is None, (
            "scope_filter must be None in graph-mode paths — check the 422 guard"
        )
        fp = _query_fingerprint(query)

        # S1: guard — walker and graph_store must be configured.
        if self._ppr_walker is None or self._graph_store is None:
            logger.debug("_search_ppr_mode: no ppr_walker/graph_store; falling back (fp=%s)", fp)
            result = await self._search_standard(
                query, collection, namespace, embedder=self._global_embedder, filters=filters, rerank=rerank, top_k=top_k,
            )
            result.ppr_entities_matched = 0
            return result

        # Read PPR config (defaults match GraphConfig defaults when config absent).
        damping = self._graph_config.ppr_damping if self._graph_config is not None else 0.85
        top_entities = self._graph_config.ppr_top_entities if self._graph_config is not None else 20

        try:
            ppr_result = await self._ppr_walker.walk(
                query, collection, damping=damping, top_entities=top_entities, ns=namespace,
            )
        except Exception:
            logger.warning(
                "_search_ppr_mode: PPRWalker.walk failed for collection %r (fp=%s); falling back",
                collection, fp, exc_info=True,
            )
            result = await self._search_standard(
                query, collection, namespace, embedder=self._global_embedder, filters=filters, rerank=rerank, top_k=top_k,
            )
            result.ppr_entities_matched = 0
            return result

        # S2: no entities matched → standard hybrid fallback.
        if ppr_result.entities_matched == 0:
            logger.debug("_search_ppr_mode: no entities matched (fp=%s); falling back", fp)
            result = await self._search_standard(
                query, collection, namespace, embedder=self._global_embedder, filters=filters, rerank=rerank, top_k=top_k,
            )
            result.ppr_entities_matched = 0
            return result

        entities_matched = ppr_result.entities_matched

        # S3: fetch PPR chunk rows from store.
        ppr_rows = await self.store.get_chunks_by_ids(collection, ppr_result.chunk_ids)
        if not ppr_rows:
            logger.debug(
                "_search_ppr_mode: PPR chunk IDs not found in store for collection %r (fp=%s); falling back",
                collection, fp,
            )
            result = await self._search_standard(
                query, collection, namespace, embedder=self._global_embedder, filters=filters, rerank=rerank, top_k=top_k,
            )
            result.ppr_entities_matched = entities_matched
            return result

        # S4: convert to candidates; apply ACL filter.
        ppr_candidates = [_row_to_graph_candidate(r, collection) for r in ppr_rows]
        if filters and filters.source_path_glob:
            glob_pattern = filters.source_path_glob
            ppr_candidates = [
                c for c in ppr_candidates if fnmatch.fnmatchcase(c.source_path, glob_pattern)
            ]
        ppr_candidates, acl_filtered_ppr = apply_acl_filter(
            ppr_candidates, lambda c: c.acl, namespace
        )

        if not ppr_candidates:
            logger.warning(
                "_search_ppr_mode: all PPR chunks filtered by glob/ACL for collection %r (fp=%s); "
                "falling back to standard search",
                collection, fp,
            )
            result = await self._search_standard(
                query, collection, namespace, embedder=self._global_embedder, filters=filters, rerank=rerank, top_k=top_k,
            )
            result.ppr_entities_matched = entities_matched
            return result

        # S5: embed query; run hybrid search for merge candidates.
        vector = await self._global_embedder.embed_one(query)
        hybrid_candidates = await self.store.hybrid_search_with_trace(
            collection, vector, query,
            candidate_depth=self._candidate_pool(top_k),
            filters=filters,
        )
        if filters and filters.source_path_glob:
            glob_pattern = filters.source_path_glob
            hybrid_candidates = [
                c for c in hybrid_candidates if fnmatch.fnmatchcase(c.source_path, glob_pattern)
            ]
        hybrid_candidates, acl_filtered_hybrid = apply_acl_filter(
            hybrid_candidates, lambda c: c.acl, namespace
        )

        # S6: merge — PPR chunks first, then non-duplicate hybrid candidates.
        seen_chunk_ids: set[str] = {c.chunk_id for c in ppr_candidates}
        merged = list(ppr_candidates)
        for c in hybrid_candidates:
            if c.chunk_id not in seen_chunk_ids:
                merged.append(c)
                seen_chunk_ids.add(c.chunk_id)

        acl_filtered = acl_filtered_ppr or acl_filtered_hybrid

        # S7: rerank merged set; return top-k.
        if rerank and self._reranker is not None:
            final_candidates = await self._reranker.rerank_candidates(
                query, merged, top_k=self._effective_top_k(top_k)
            )
        else:
            final_candidates = sorted(
                merged, key=lambda c: (-c.score_breakdown.rrf_score, c.chunk_id)
            )[:self._effective_top_k(top_k)]

        return SearchPipelineResult(
            results=[self._candidate_to_search_result(c) for c in final_candidates],
            acl_filtered=acl_filtered,
            graph_expansion_applied=True,
            ppr_entities_matched=entities_matched,
        )

    async def _search_local_mode(
        self,
        query: str,
        collection: str,
        namespace: str = DEFAULT_NAMESPACE,
        *,
        filters: SearchFilters | None = None,
        rerank: bool = True,
        top_k: int | None = None,
    ) -> SearchPipelineResult:
        """Single-collection path for graph_mode='local' (BE-7a).

        Flow:
        1. Tokenise query → generate N-gram candidates.
        2. Look up matched graph nodes via find_nodes_by_name.
           No match → fall back to standard hybrid search (S10).
        3. Check communities table exists (build-communities must have run).
           Table absent → raise GraphCommunitiesNotBuiltError (HTTP 422); mirrors
           global search and the explain path (S60).
        4. Look up communities for matched entity IDs.
           No community membership (isolated nodes) → naive-expansion fallback (S9).
        5. Collect representative chunk IDs from all matched communities.
           Empty → fall back with WARNING.
        6. Fetch chunk rows; silently skip stale IDs (Q6).
           All stale → fall back with WARNING.
        7. Apply ACL filter.
           All filtered → fall back with WARNING.
        8. Embed query; run standard hybrid search to obtain hybrid candidates.
        9. Merge: community chunks first, then hybrid candidates not already present.
        10. Rerank merged set; return top-k with graph_expansion_applied=True.
        """
        fp = _query_fingerprint(query)

        # Step 1: N-gram tokenisation (CPU-bound).
        ngrams: list[str] = await asyncio.to_thread(
            tokenize_and_generate_ngrams, query
        )
        if not ngrams:
            logger.debug("_search_local_mode: empty query (fp=%s); falling back", fp)
            return await self._search_standard(
                query, collection, namespace, embedder=self._global_embedder, filters=filters, rerank=rerank, top_k=top_k,
            )

        # Step 2: entity matching.
        if self._graph_store is None:
            logger.debug("_search_local_mode: no graph_store; falling back (fp=%s)", fp)
            return await self._search_standard(
                query, collection, namespace, embedder=self._global_embedder, filters=filters, rerank=rerank, top_k=top_k,
            )

        try:
            matched_nodes = await self._graph_store.find_nodes_by_name(collection, ngrams, ns=namespace)
        except Exception:
            logger.warning(
                "_search_local_mode: find_nodes_by_name failed for collection %r (fp=%s); falling back",
                collection, fp, exc_info=True,
            )
            return await self._search_standard(
                query, collection, namespace, embedder=self._global_embedder, filters=filters, rerank=rerank, top_k=top_k,
            )

        if not matched_nodes:
            # S10: no entities recognised in query → standard hybrid search.
            logger.debug("_search_local_mode: no graph entities matched query (fp=%s)", fp)
            result = await self._search_standard(
                query, collection, namespace, embedder=self._global_embedder, filters=filters, rerank=rerank, top_k=top_k,
            )
            result.graph_expansion_applied = False
            return result

        # Step 3: check if communities table exists (build-communities must have run).
        try:
            table_exists = await self._graph_store.communities_table_exists(collection, ns=namespace)
        except Exception:
            logger.warning(
                "_search_local_mode: communities_table_exists check failed for collection %r (fp=%s); falling back",
                collection, fp, exc_info=True,
            )
            return await self._search_standard(
                query, collection, namespace, embedder=self._global_embedder, filters=filters, rerank=rerank, top_k=top_k,
            )

        if not table_exists:
            # Communities never built — local mode requires them, mirroring global search
            # and _explain_community_candidates (both raise here). The route maps this to
            # HTTP 422 {"code": "graph_communities_not_built"}. Do NOT silently degrade to
            # hybrid: the caller asked for a layer that was never consulted (S60).
            raise GraphCommunitiesNotBuiltError(collection)

        # Step 4: community lookup for matched entity IDs.
        entity_ids = [n.id for n in matched_nodes]
        try:
            communities = await self._graph_store.get_communities_for_entities(collection, entity_ids, ns=namespace)
        except Exception:
            logger.warning(
                "_search_local_mode: get_communities_for_entities failed for collection %r (fp=%s); falling back",
                collection, fp, exc_info=True,
            )
            return await self._search_standard(
                query, collection, namespace, embedder=self._global_embedder, filters=filters, rerank=rerank, top_k=top_k,
            )

        if not communities:
            # S9: isolated nodes — no community membership; fall back to naive expansion.
            logger.debug(
                "_search_local_mode: entities matched but no community found for collection %r (isolated nodes, fp=%s); "
                "falling back to naive expansion",
                collection, fp,
            )
            if self._graph_expander is not None:
                expanded = await self._graph_expander.expand(query, collection, ns=namespace)
                effective_query = expanded.expanded_text if expanded.expansion_applied else query
            else:
                effective_query = query
            std_result = await self._search_standard(
                effective_query, collection, namespace, embedder=self._global_embedder, filters=filters, rerank=rerank, top_k=top_k,
            )
            return SearchPipelineResult(
                results=std_result.results,
                acl_filtered=std_result.acl_filtered,
                graph_expansion_applied=True,  # per spec S9: always True even when falling back to naive
            )

        # Step 5: collect representative chunk IDs from all matched communities.
        chunk_ids: list[str] = []
        for comm in communities:
            chunk_ids.extend(comm.representative_chunk_ids)

        if not chunk_ids:
            logger.warning(
                "_search_local_mode: matched communities have no representative chunk IDs for collection %r (fp=%s); "
                "falling back to standard search",
                collection, fp,
            )
            result = await self._search_standard(
                query, collection, namespace, embedder=self._global_embedder, filters=filters, rerank=rerank, top_k=top_k,
            )
            result.graph_expansion_applied = False
            return result

        # Deduplicate (multiple communities may share representative chunks).
        chunk_ids = list(dict.fromkeys(chunk_ids))
        # Cap to avoid unbounded reranker input (mirrors global mode's max_global_candidates).
        _MAX_LOCAL_COMMUNITY_CANDIDATES = 200
        chunk_ids = chunk_ids[:_MAX_LOCAL_COMMUNITY_CANDIDATES]

        # Step 6: fetch chunk rows; silently skip stale IDs (Q6).
        community_rows = await self.store.get_chunks_by_ids(collection, chunk_ids)
        if not community_rows:
            logger.warning(
                "_search_local_mode: all community chunk IDs are stale for collection %r (fp=%s); "
                "falling back to standard search",
                collection, fp,
            )
            result = await self._search_standard(
                query, collection, namespace, embedder=self._global_embedder, filters=filters, rerank=rerank, top_k=top_k,
            )
            result.graph_expansion_applied = False
            return result

        # Step 7: convert to candidates; apply glob + ACL filter.
        community_candidates = [_row_to_graph_candidate(r, collection) for r in community_rows]
        if filters and filters.source_path_glob:
            glob_pattern = filters.source_path_glob
            community_candidates = [
                c for c in community_candidates
                if fnmatch.fnmatchcase(c.source_path, glob_pattern)
            ]
        community_candidates, acl_filtered_comm = apply_acl_filter(
            community_candidates, lambda c: c.acl, namespace
        )

        if not community_candidates:
            logger.warning(
                "_search_local_mode: all community chunks filtered by glob/ACL for collection %r (fp=%s); "
                "falling back to standard search",
                collection, fp,
            )
            result = await self._search_standard(
                query, collection, namespace, embedder=self._global_embedder, filters=filters, rerank=rerank, top_k=top_k,
            )
            result.graph_expansion_applied = False
            return result

        # Step 8: embed query once; run standard hybrid search for merge candidates.
        vector = await self._global_embedder.embed_one(query)
        hybrid_candidates = await self.store.hybrid_search_with_trace(
            collection, vector, query,
            candidate_depth=self._candidate_pool(top_k),
            filters=filters,
        )
        if filters and filters.source_path_glob:
            glob_pattern = filters.source_path_glob
            hybrid_candidates = [
                c for c in hybrid_candidates if fnmatch.fnmatchcase(c.source_path, glob_pattern)
            ]
        hybrid_candidates, acl_filtered_hybrid = apply_acl_filter(
            hybrid_candidates, lambda c: c.acl, namespace
        )

        # Step 9: merge — community chunks first, then non-duplicate hybrid candidates.
        seen_chunk_ids: set[str] = {c.chunk_id for c in community_candidates}
        merged = list(community_candidates)
        for c in hybrid_candidates:
            if c.chunk_id not in seen_chunk_ids:
                merged.append(c)
                seen_chunk_ids.add(c.chunk_id)

        acl_filtered = acl_filtered_comm or acl_filtered_hybrid

        # Step 10: rerank merged set; return top-k.
        if rerank and self._reranker is not None:
            final_candidates = await self._reranker.rerank_candidates(
                query, merged, top_k=self._effective_top_k(top_k)
            )
        else:
            final_candidates = sorted(
                merged, key=lambda c: (-c.score_breakdown.rrf_score, c.chunk_id)
            )[:self._effective_top_k(top_k)]

        return SearchPipelineResult(
            results=[self._candidate_to_search_result(c) for c in final_candidates],
            acl_filtered=acl_filtered,
            graph_expansion_applied=True,
        )

    async def _search_standard(
        self,
        query: str,
        collection: str,
        namespace: str,
        *,
        embedder: Embedder,
        filters: SearchFilters | None = None,
        query_vector: list[float] | None = None,
        rag_fusion_attempted: bool = False,
        scope_filter: str | None = None,
        rerank: bool = True,
        top_k: int | None = None,
        fts_only: bool = False,
    ) -> SearchPipelineResult:
        """Standard single-query search path (no RAG Fusion).

        *fts_only=True* leaves the vector ``None``, which makes the store skip its
        vector leg — the degraded ranking used when the embedder is still cold (S290).
        """
        if query_vector is not None:
            vector: list[float] | None = list(query_vector)
        elif fts_only:
            vector = None
        else:
            vector = await embedder.embed_one(query)
        # Exact scope_filter is pushed to the store as a SQL predicate via build_where.
        # Wildcard (ending '*') is skipped at the SQL level and applied Python-side below.
        store_scope = scope_filter if scope_filter and not scope_filter.endswith("*") else None
        candidates = await self.store.hybrid_search_with_trace(
            collection, vector, query, candidate_depth=self._candidate_pool(top_k),
            filters=filters, scope_filter=store_scope,
        )
        if filters and filters.source_path_glob:
            glob_pattern = filters.source_path_glob
            candidates = [c for c in candidates if fnmatch.fnmatchcase(c.source_path, glob_pattern)]
        # Wildcard scope post-filter: applied before ACL and reranking.
        if scope_filter and scope_filter.endswith("*"):
            candidates = _apply_scope_wildcard_filter(candidates, scope_filter)
        result_count = self._effective_top_k(top_k)
        candidates_before_acl = len(candidates)
        candidates, acl_filtered = apply_acl_filter(candidates, lambda r: r.acl, namespace)
        acl_denied = candidates_before_acl - len(candidates)
        if filters is not None and len(candidates) < result_count:
            filter_flags = {
                k: v
                for k, v in filters.model_dump().items()
                if k != "include_metadata" and v is not None and v is not False
            }
            if filter_flags:
                logger.warning(
                    "filter+ACL combined attrition: only %d/%d candidates reached reranker"
                    " (filter_flags=%r, acl_denied=%d)",
                    len(candidates),
                    result_count,
                    filter_flags,
                    acl_denied,
                )
        if self._reranker is not None and rerank:
            reranked = await self._reranker.rerank_candidates(query, candidates, top_k=result_count)
            results = [self._candidate_to_search_result(c) for c in reranked]
        else:
            candidates = candidates[:result_count]
            results = [self._candidate_to_search_result(c) for c in candidates]
        return SearchPipelineResult(
            results=results,
            acl_filtered=acl_filtered,
            rag_fusion_attempted=rag_fusion_attempted,
        )

    async def explain(
        self,
        query: str,
        collection: str | None = None,
        *,
        collections: list[str] | None = None,
        top_k: int = 5,
        rerank: bool = True,
        namespace: str = DEFAULT_NAMESPACE,
        query_vector: list[float] | None = None,
        embedder: Embedder | None = None,
        rag_fusion: bool = False,
        rag_fusion_generator: RAGFusionGenerator | None = None,
        rag_fusion_config: RAGFusionConfig | None = None,
        graph_mode: GraphMode | None = None,
        scope_filter: str | None = None,
    ) -> ExplainPipelineResult:
        """Fetch an amplified pool (``max(top_k_retrieve*3, 20)`` candidates) and, when
        ``rerank=True``, rerank the entire ACL-filtered pool so near-misses carry real
        reranker scores.  Top-k equality with ``search`` holds only when corpus ≤
        ``top_k_retrieve`` (identical pools) and all reranker scores are distinct.

        Pass ``collections`` (instead of ``collection``) to explain a multi-collection
        fan-out: legs are merged, ACL-filtered, and reranked as a single pool, with
        per-collection provenance preserved on each candidate.  ``ExplainService`` resolves
        routing before calling this method, so exactly one of ``collection`` /
        ``collections`` must be supplied.  Requested names absent from the namespace are
        reported in ``excluded_collections`` with ``reason="not_found"`` and never fail the
        request; ``CollectionNotFoundError`` is raised only when *every* requested name is
        absent.  This differs from ``search_many``, which fails loudly on *any* absent
        name: ``/explain`` is a debugging tool, and a 404 that withholds the trace defeats
        the purpose; ``/search`` is a data endpoint where silent under-retrieval corrupts
        downstream results, so failing loudly is correct there.

        When ``rag_fusion=True`` and a generator is supplied, the single-collection path
        decomposes the query into variants, searches in parallel, and fuses results via
        second-pass RRF. Multi-collection path (``collections``) ignores RAG Fusion in
        this version (falls back to standard explain).

        When ``graph_mode`` is set (``"naive"``, ``"local"``, or ``"global"``), the RAG Fusion
        path is bypassed entirely and ``_explain_standard`` is called directly. The returned
        ``ExplainPipelineResult.graph_mode_applied`` is set to the mode the pipeline *attempted*
        to execute (not whether it yielded graph-retrieved results). In this null pass-through
        stub (pre-E1a), no graph retrieval occurs and all candidates carry
        ``graph_provenance=None``. ``graph_mode`` is incompatible with multi-collection fanout
        (``collections`` kwarg) and raises ``ValueError`` if both are supplied.
        """
        if collection is not None and collections is not None:
            raise ValueError("supply either collection or collections, not both")
        if collection is None and collections is None:
            raise ValueError("supply either collection or collections")
        if graph_mode is not None and collections is not None:
            raise ValueError(
                "graph_mode is not supported with multi-collection explain; supply collection instead"
            )

        def _final_score(c: ScoredSearchCandidate) -> float:
            rs = c.score_breakdown.reranker_score
            return rs if rs is not None else c.score_breakdown.rrf_score

        if collections is not None:
            if rerank is False and len(collections) > 1 and self._reranker is not None:
                raise ExplainMultiCollectionNoRerankError()

            vector = query_vector if query_vector is not None else await self._global_embedder.embed_one(query)

            # Metadata lookup, validation, namespace + model partitioning.
            # Deliberately DIVERGES from search_many (:2608): search_many raises on ANY
            # missing name; explain only raises when ALL are absent (S340).
            try:
                all_meta = await self.get_all_collections_meta(namespace)
            except Exception as exc:
                raise MetadataLookupError(exc) from exc

            meta_by_name = {m.name: m for m in all_meta}
            missing = [name for name in collections if name not in meta_by_name]
            if missing and len(missing) == len(collections):
                # Only raise when EVERY requested name is absent — no leg left to fan
                # out over.  search_many raises on ANY missing name; the asymmetry is
                # deliberate (S340): /explain is a debugging tool, so a 404 that
                # withholds the trace defeats the purpose.
                raise CollectionNotFoundError(missing)

            excluded: list[ExcludedCollection] = []
            collections_in_scope: list[str] = []
            for name in collections:
                meta = meta_by_name.get(name)
                if meta is None:
                    logger.warning(
                        "explain: collection %r not found in namespace %r; excluded from fan-out",
                        name,
                        namespace,
                    )
                    excluded.append(ExcludedCollection(name=name, reason="not_found"))
                elif meta.active_embedding_model != self._global_embedder.model_name:
                    excluded.append(ExcludedCollection(name=name, reason="embedding_model_mismatch"))
                else:
                    collections_in_scope.append(name)

            if not collections_in_scope:
                return ExplainPipelineResult(
                    top_results=[],
                    near_misses=[],
                    acl_filtered=False,
                    excluded_collections=excluded,
                )

            candidate_depth = max(self._top_k_retrieve * 3, 20)
            merged, acl_filtered, _leg_times = await self._fanout_merge_acl(
                query, vector, collections_in_scope, namespace, candidate_depth,
                scope_filter=scope_filter,
            )

            if rerank and self._reranker is not None:
                candidates = await self._reranker.rerank_candidates(
                    query, merged, top_k=len(merged)
                )
            else:
                candidates = merged

            candidates.sort(key=lambda c: (-_final_score(c), c.doc_id, c.chunk_id))
            candidates = candidates[:self._top_k_retrieve]

            return ExplainPipelineResult(
                top_results=candidates[:top_k],
                near_misses=candidates[top_k:],
                acl_filtered=acl_filtered,
                excluded_collections=excluded,
            )

        # --- Graph mode path (bypasses RAG Fusion) ---
        if graph_mode is not None:
            _single_embedder = embedder if embedder is not None else self._global_embedder

            if graph_mode == "naive":
                # E1a wiring (BE-7): graph retrieval + standard hybrid merge.
                graph_candidates = await self._explain_naive_graph_candidates(
                    query, collection, namespace=namespace, embedder=_single_embedder,
                    scope_filter=scope_filter,
                )

                if not graph_candidates:
                    # No graph retrieval (graph disabled, no entity match, or no edges).
                    # Fall back to standard hybrid search with null provenance.
                    result = await self._explain_standard(
                        query, collection, top_k=top_k, rerank=rerank, namespace=namespace,
                        query_vector=query_vector, embedder=_single_embedder,
                        scope_filter=scope_filter,
                    )
                    result.graph_mode_applied = "naive"
                    result.rag_fusion_applied = False
                    result.rag_fusion_attempted = False
                    return result

                return await self._explain_merge_and_rank(
                    graph_candidates,
                    query, collection,
                    top_k=top_k, rerank=rerank, namespace=namespace,
                    query_vector=query_vector, embedder=_single_embedder,
                    graph_mode="naive",
                    scope_filter=scope_filter,
                )

            if graph_mode == "ppr":
                ppr_candidates, entities_matched = await self._explain_ppr_candidates(
                    query, collection, namespace=namespace,
                    scope_filter=scope_filter,
                )
                if not ppr_candidates:
                    result = await self._explain_standard(
                        query, collection, top_k=top_k, rerank=rerank, namespace=namespace,
                        query_vector=query_vector, embedder=_single_embedder,
                        scope_filter=scope_filter,
                    )
                    result.graph_mode_applied = "ppr"
                    result.ppr_entities_matched = entities_matched
                    result.rag_fusion_applied = False
                    result.rag_fusion_attempted = False
                    return result
                result = await self._explain_merge_and_rank(
                    ppr_candidates,
                    query, collection,
                    top_k=top_k, rerank=rerank, namespace=namespace,
                    query_vector=query_vector, embedder=_single_embedder,
                    graph_mode="ppr",
                    scope_filter=scope_filter,
                )
                result.ppr_entities_matched = entities_matched
                return result

            # local/global: E1b community traversal wiring (BE-8).
            community_candidates = await self._explain_community_candidates(
                query, collection, graph_mode,
                namespace=namespace,
                scope_filter=scope_filter,
            )

            if not community_candidates:
                # No community candidates (no entity match, no communities, or no chunks).
                # Fall back to standard hybrid explain and stamp graph_mode_applied.
                result = await self._explain_standard(
                    query, collection, top_k=top_k, rerank=rerank, namespace=namespace,
                    query_vector=query_vector, embedder=_single_embedder,
                    scope_filter=scope_filter,
                )
                result.graph_mode_applied = graph_mode
                result.rag_fusion_applied = False
                result.rag_fusion_attempted = False
                return result

            return await self._explain_merge_and_rank(
                community_candidates,
                query, collection,
                top_k=top_k, rerank=rerank, namespace=namespace,
                query_vector=query_vector, embedder=_single_embedder,
                graph_mode=graph_mode,
                scope_filter=scope_filter,
            )

        # --- Single-collection RAG Fusion path ---
        if (
            rag_fusion
            and rag_fusion_generator is not None
            and rag_fusion_config is not None
            and rag_fusion_config.enabled
        ):
            _single_embedder = embedder if embedder is not None else self._global_embedder
            candidate_depth = max(self._top_k_retrieve * 3, 20)

            # FTS-only guard.
            if not await self.store.has_vector_index(collection):
                return await self._explain_standard(
                    query, collection, top_k=top_k, rerank=rerank, namespace=namespace,
                    query_vector=query_vector, embedder=_single_embedder,
                    rag_fusion_attempted=True,
                    scope_filter=scope_filter,
                )

            # Generate variants.
            try:
                variants = await rag_fusion_generator.generate_variants(query)
            except Exception as exc:  # noqa: BLE001 — pluggable LLM variant generator; any failure falls back to standard explain
                logger.warning(
                    "rag_fusion explain generate_variants failed for query=%s; falling back",
                    _query_fingerprint(query),
                )
                return await self._explain_standard(
                    query, collection, top_k=top_k, rerank=rerank, namespace=namespace,
                    query_vector=None, embedder=_single_embedder,
                    rag_fusion_attempted=True,
                    rag_fusion_failure_reason=_rag_fusion_failure_reason(exc),
                    scope_filter=scope_filter,
                )

            # All queries = original + variants.
            all_queries = [query] + variants

            # Embed all queries in parallel.
            try:
                vectors = await asyncio.gather(*[_single_embedder.embed_one(q) for q in all_queries])
            except Exception as exc:  # noqa: BLE001 — embedder backend failure falls back to standard explain
                logger.warning(
                    "rag_fusion explain embedding stage failed for query=%s; falling back",
                    _query_fingerprint(query),
                )
                return await self._explain_standard(
                    query, collection, top_k=top_k, rerank=rerank, namespace=namespace,
                    query_vector=None, embedder=_single_embedder,
                    rag_fusion_attempted=True,
                    rag_fusion_failure_reason=type(exc).__name__,
                    scope_filter=scope_filter,
                )

            # Parallel variant searches using hybrid_search_with_trace.
            # Exact scope_filter is pushed to the store; wildcard is applied Python-side after fusion.
            _expl_rf_scope = scope_filter if scope_filter and not scope_filter.endswith("*") else None
            search_calls = [
                self.store.hybrid_search_with_trace(
                    collection, v, query, candidate_depth=candidate_depth,
                    scope_filter=_expl_rf_scope,
                )
                for v in vectors
            ]
            raw_results = await asyncio.gather(*search_calls, return_exceptions=True)

            # Partition successes and failures; track which variant_index each maps to.
            successful_results: list[list[ScoredSearchCandidate]] = []
            successful_indices: list[int] = []  # 0=original, 1..N=variants
            for idx, r in enumerate(raw_results):
                if isinstance(r, BaseException):
                    logger.warning(
                        "rag_fusion explain variant search %d failed for query=%s: %s",
                        idx, _query_fingerprint(query), type(r).__name__,
                    )
                else:
                    successful_results.append(r)  # type: ignore[arg-type]
                    successful_indices.append(idx)

            if not successful_results:
                # All searches failed — fall back to standard explain.
                return await self._explain_standard(
                    query, collection, top_k=top_k, rerank=rerank, namespace=namespace,
                    query_vector=None, embedder=_single_embedder,
                    rag_fusion_attempted=True,
                    scope_filter=scope_filter,
                )

            # rag_fusion_queries_used = successful variant searches (not counting original).
            num_successful_variants = sum(1 for idx in successful_indices if idx > 0)

            # Fuse results via second-pass RRF.
            fused = _fuse_rag_fusion_results(successful_results)

            # Wildcard scope post-filter (exact scope was handled in store calls above).
            if scope_filter and scope_filter.endswith("*"):
                fused = _apply_scope_wildcard_filter(fused, scope_filter)

            # ACL filter on fused set.
            fused, acl_filtered = apply_acl_filter(fused, lambda c: c.acl, namespace)

            # Rerank on fused set using the original query.
            if rerank and self._reranker is not None:
                try:
                    fused = await self._reranker.rerank_candidates(
                        query, fused, top_k=len(fused)
                    )
                except Exception as exc:
                    raise ExplainStageError("reranker", exc) from exc

            fused.sort(key=lambda c: (-_final_score(c), c.doc_id, c.chunk_id))
            fused = fused[:self._top_k_retrieve]

            top_results = fused[:top_k]
            near_misses = fused[top_k:]

            # Build sub_query_results — only for successful searches (failed variants omitted).
            sub_query_results = [
                RagFusionSubQueryInfo(
                    variant_index=variant_idx,
                    result_count=len(result_list),
                    top_doc_ids=[c.doc_id for c in result_list[:5]],
                )
                for variant_idx, result_list in zip(successful_indices, successful_results)
            ]

            return ExplainPipelineResult(
                top_results=top_results,
                near_misses=near_misses,
                acl_filtered=acl_filtered,
                rag_fusion_applied=num_successful_variants > 0,
                rag_fusion_queries_used=num_successful_variants,
                rag_fusion_attempted=True,
                rag_fusion_sub_query_results=sub_query_results,
            )

        # --- Standard single-collection path ---
        _single_embedder = embedder if embedder is not None else self._global_embedder
        return await self._explain_standard(
            query, collection, top_k=top_k, rerank=rerank, namespace=namespace,
            query_vector=query_vector, embedder=_single_embedder,
            scope_filter=scope_filter,
        )

    async def _explain_naive_graph_candidates(
        self,
        query: str,
        collection: str,
        namespace: str = DEFAULT_NAMESPACE,
        *,
        embedder: Embedder,
        scope_filter: str | None = None,
    ) -> list[ScoredSearchCandidate]:
        """Graph retrieval for naive-mode explain — E1a wiring (BE-7).

        Performs graph traversal (query entity matching → edge traversal → query
        expansion via neighbour names), runs hybrid search with the expanded query,
        and attaches ``GraphProvenance`` to every returned candidate.

        Returns ``[]`` when any of the following are true:
        - ``_graph_store`` is not configured (graph feature disabled)
        - no entity names from the query match graph nodes
        - matched nodes have no edges (``relationship`` would be missing)
        - the expanded query equals the original (all neighbour names already in query)

        Does NOT apply ACL filtering — the caller merges the graph candidates with
        the hybrid baseline and applies ACL once on the merged pool.
        """
        assert scope_filter is None, (
            "scope_filter must be None in graph-mode paths — check the 422 guard"
        )
        if self._graph_store is None:
            return []

        fp = _query_fingerprint(query)

        # Step 1: tokenise query → N-gram candidates.
        ngrams: list[str] = await asyncio.to_thread(tokenize_and_generate_ngrams, query)
        if not ngrams:
            logger.debug("_explain_naive_graph: empty query ngrams (fp=%s); returning []", fp)
            return []

        # Step 2: find matching graph nodes.
        try:
            matched_nodes = await self._graph_store.find_nodes_by_name(collection, ngrams, ns=namespace)
        except Exception:
            logger.warning(
                "_explain_naive_graph: find_nodes_by_name failed for collection %r (fp=%s); returning []",
                collection, fp, exc_info=True,
            )
            return []

        if not matched_nodes:
            logger.debug("_explain_naive_graph: no graph entities matched query (fp=%s); returning []", fp)
            return []

        matched_ids = [n.id for n in matched_nodes]

        # Step 3: fetch edges for matched nodes (needed for TraversalStep.relationship).
        try:
            edges = await self._graph_store.get_edges_for_nodes(collection, matched_ids, ns=namespace)
        except Exception:
            logger.warning(
                "_explain_naive_graph: get_edges_for_nodes failed for collection %r (fp=%s); using []",
                collection, fp, exc_info=True,
            )
            edges = []

        # Step 4: get first-degree neighbour nodes for query expansion.
        try:
            neighbour_nodes = await self._graph_store.get_neighbours(collection, matched_ids, ns=namespace)
        except Exception:
            logger.warning(
                "_explain_naive_graph: get_neighbours failed for collection %r (fp=%s); returning []",
                collection, fp, exc_info=True,
            )
            return []

        if not neighbour_nodes:
            logger.debug("_explain_naive_graph: matched nodes have no neighbours (fp=%s); returning []", fp)
            return []

        # Step 5: build expanded query text.
        neighbour_names = [n.entity_name for n in neighbour_nodes]
        expanded_text, appended_names = build_expanded_text(query, neighbour_names)

        if not appended_names:
            logger.debug("_explain_naive_graph: no new neighbour names appended (fp=%s); returning []", fp)
            return []

        # Step 6: build traversal steps from matched nodes + edges.
        # Each step records a matched entity and its outgoing/incoming edge relationship,
        # so the operator can trace: "query matched entity E via relationship R".
        matched_id_to_node = {n.id: n for n in matched_nodes}
        steps: list[TraversalStep] = []
        seen_step_keys: set[tuple[str, str]] = set()

        for edge in edges:
            if edge.source_node_id in matched_id_to_node:
                node = matched_id_to_node[edge.source_node_id]
            elif edge.target_node_id in matched_id_to_node:
                node = matched_id_to_node[edge.target_node_id]
            else:
                continue
            rel = edge.relationship_type.value
            key = (node.id, rel)
            if key not in seen_step_keys:
                steps.append(TraversalStep(
                    entity=node.entity_name,
                    entity_id=node.id,
                    relationship=rel,
                ))
                seen_step_keys.add(key)

        if not steps:
            # Matched nodes have no edges — relationship is required on TraversalStep.
            logger.debug(
                "_explain_naive_graph: matched nodes have no edges → no valid provenance (fp=%s); returning []",
                fp,
            )
            return []

        # Step 7: hybrid search with the expanded query.
        expanded_vector = await embedder.embed_one(expanded_text)
        candidate_depth = max(self._top_k_retrieve * 3, 20)
        try:
            candidates = await self.store.hybrid_search_with_trace(
                collection, expanded_vector, expanded_text, candidate_depth=candidate_depth
            )
        except Exception as exc:
            raise ExplainStageError("store", exc) from exc

        # Step 8: attach provenance to every graph-retrieved candidate (each gets its own instance).
        for c in candidates:
            c.graph_provenance = GraphProvenance(steps=list(steps))

        return candidates

    async def _explain_ppr_candidates(
        self,
        query: str,
        collection: str,
        namespace: str = DEFAULT_NAMESPACE,
        *,
        scope_filter: str | None = None,
    ) -> tuple[list[ScoredSearchCandidate], int]:
        """PPR-mode graph retrieval for explain.

        Returns (candidates, entities_matched) tuple.
        Returns ([], 0) when no walker/graph_store, empty graph, or no entity match.
        Returns ([], N) when entities matched but no chunk rows found.
        """
        assert scope_filter is None, "scope_filter must be None in graph-mode paths"

        if self._ppr_walker is None or self._graph_store is None:
            return [], 0

        fp = _query_fingerprint(query)
        damping = self._graph_config.ppr_damping if self._graph_config is not None else 0.85
        top_entities = self._graph_config.ppr_top_entities if self._graph_config is not None else 20

        try:
            ppr_result = await self._ppr_walker.walk(
                query, collection, damping=damping, top_entities=top_entities, ns=namespace,
            )
        except Exception:
            logger.warning(
                "_explain_ppr_candidates: PPRWalker.walk failed for collection %r (fp=%s)",
                collection, fp, exc_info=True,
            )
            return [], 0

        if ppr_result.entities_matched == 0:
            return [], 0

        rows = await self.store.get_chunks_by_ids(collection, ppr_result.chunk_ids)
        if not rows:
            return [], ppr_result.entities_matched

        candidates = [_row_to_graph_candidate(r, collection) for r in rows]

        # Build provenance steps from matched entity IDs with names from the graph.
        steps: list[TraversalStep] = []
        try:
            node_by_id = await self._graph_store.get_nodes_by_ids(
                collection, ppr_result.entity_ids, ns=namespace
            )
            for entity_id in ppr_result.entity_ids:
                node = node_by_id.get(entity_id)
                if node is not None:
                    steps.append(TraversalStep(
                        entity=node.entity_name,
                        entity_id=entity_id,
                        relationship="ppr",
                    ))
        except Exception:
            logger.warning(
                "_explain_ppr_candidates: node lookup failed for provenance (fp=%s)",
                fp, exc_info=True,
            )
            # Fallback: use entity IDs as names
            for entity_id in ppr_result.entity_ids:
                steps.append(TraversalStep(entity=entity_id, entity_id=entity_id, relationship="ppr"))

        for c in candidates:
            c.graph_provenance = GraphProvenance(steps=list(steps))

        return candidates, ppr_result.entities_matched

    async def _explain_merge_and_rank(
        self,
        winning_candidates: list[ScoredSearchCandidate],
        query: str,
        collection: str,
        *,
        top_k: int,
        rerank: bool,
        namespace: str,
        query_vector: list[float] | None,
        embedder: Embedder,
        graph_mode: GraphMode,
        scope_filter: str | None = None,
    ) -> ExplainPipelineResult:
        """Merge winning graph candidates with hybrid baseline, ACL filter, rerank, and return ExplainPipelineResult."""
        assert scope_filter is None, "scope_filter must be None in graph-mode paths — check the 422 guard"

        def _final_score(c: ScoredSearchCandidate) -> float:
            rs = c.score_breakdown.reranker_score
            return rs if rs is not None else c.score_breakdown.rrf_score

        orig_vector = (
            query_vector if query_vector is not None
            else await embedder.embed_one(query)
        )
        candidate_depth = max(self._top_k_retrieve * 3, 20)
        try:
            hybrid_candidates = await self.store.hybrid_search_with_trace(
                collection, orig_vector, query, candidate_depth=candidate_depth
            )
        except Exception as exc:
            raise ExplainStageError("store", exc) from exc

        # Merge: winning provenance wins for same chunk.
        winning_by_chunk: dict[str, ScoredSearchCandidate] = {
            c.chunk_id: c for c in winning_candidates
        }
        merged: list[ScoredSearchCandidate] = list(winning_candidates)
        for c in hybrid_candidates:
            if c.chunk_id not in winning_by_chunk:
                merged.append(c)

        # ACL filter on merged pool.
        merged, acl_filtered = apply_acl_filter(merged, lambda c: c.acl, namespace)

        # Rerank merged set using original query.
        if rerank and self._reranker is not None:
            try:
                merged = await self._reranker.rerank_candidates(
                    query, merged, top_k=len(merged)
                )
            except Exception as exc:
                raise ExplainStageError("reranker", exc) from exc

        merged.sort(key=lambda c: (-_final_score(c), c.doc_id, c.chunk_id))
        merged = merged[:self._top_k_retrieve]

        return ExplainPipelineResult(
            top_results=merged[:top_k],
            near_misses=merged[top_k:],
            acl_filtered=acl_filtered,
            rag_fusion_applied=False,
            rag_fusion_attempted=False,
            graph_mode_applied=graph_mode,
        )

    async def _explain_community_candidates(
        self,
        query: str,
        collection: str,
        graph_mode: Literal["local", "global"],
        *,
        namespace: str = DEFAULT_NAMESPACE,
        scope_filter: str | None = None,
    ) -> list[ScoredSearchCandidate]:
        """Community-mode graph retrieval for explain — E1b wiring (BE-8).

        For ``graph_mode='local'``: tokenises the query → matches entity names →
        looks up communities for those entities → fetches representative chunks →
        attaches ``GraphProvenance`` with ``community_id`` to every candidate.

        For ``graph_mode='global'``: lists all communities → fetches representative
        chunks (capped to ``max_global_candidates``) → attaches ``GraphProvenance``
        with ``community_id`` to every candidate.

        Returns ``[]`` when any of the following are true:
        - ``_graph_store`` is not configured
        - local: no query N-grams, no entity match, communities table absent, no community
          membership for matched entities, or no chunk rows returned
        - global: no chunk rows returned after a successful community fetch

        Raises:
            ``GraphCommunitiesNotBuiltError``: when ``graph_mode='global'`` and no
                communities have been built for the collection (matches search behaviour).
        """
        assert scope_filter is None, (
            "scope_filter must be None in graph-mode paths — check the 422 guard"
        )
        if self._graph_store is None:
            return []

        fp = _query_fingerprint(query)

        if graph_mode == "local":
            # Step 1: tokenise query → N-gram candidates.
            ngrams: list[str] = await asyncio.to_thread(tokenize_and_generate_ngrams, query)
            if not ngrams:
                logger.debug(
                    "_explain_community_candidates local: empty query ngrams (fp=%s); returning []", fp
                )
                return []

            # Step 2: entity matching.
            try:
                matched_nodes = await self._graph_store.find_nodes_by_name(collection, ngrams, ns=namespace)
            except Exception:
                logger.warning(
                    "_explain_community_candidates local: find_nodes_by_name failed for "
                    "collection %r (fp=%s); returning []",
                    collection, fp, exc_info=True,
                )
                return []

            if not matched_nodes:
                logger.debug(
                    "_explain_community_candidates local: no entities matched query (fp=%s); returning []",
                    fp,
                )
                return []

            # Step 2b: communities table guard.
            try:
                table_exists = await self._graph_store.communities_table_exists(collection, ns=namespace)
            except Exception:
                logger.warning(
                    "_explain_community_candidates local: communities_table_exists failed for "
                    "collection %r (fp=%s); returning []",
                    collection, fp, exc_info=True,
                )
                return []
            if not table_exists:
                raise GraphCommunitiesNotBuiltError(collection)

            # Step 3: community lookup for matched entity IDs.
            entity_ids = [n.id for n in matched_nodes]
            try:
                communities = await self._graph_store.get_communities_for_entities(
                    collection, entity_ids, ns=namespace
                )
            except Exception:
                logger.warning(
                    "_explain_community_candidates local: get_communities_for_entities failed for "
                    "collection %r (fp=%s); returning []",
                    collection, fp, exc_info=True,
                )
                return []

            if not communities:
                # No community membership for matched entities.
                # Note: unlike _search_local_mode (which falls back to naive expansion for
                # isolated nodes / S9 scenario), explain returns [] here and lets the caller
                # fall back to _explain_standard. This is intentional: explain's contract is
                # provenance transparency, not result maximisation — mixing community and naive
                # traversal in one explain response would be confusing to operators.
                logger.debug(
                    "_explain_community_candidates local: no communities found for matched entities "
                    "(fp=%s); returning []",
                    fp,
                )
                return []

            # Build chunk_id → (community_id, entity_name, entity_id) map for provenance.
            # Use the first matched entity that is listed in each community's entity_ids.
            matched_id_to_node: dict[str, GraphNode] = {n.id: n for n in matched_nodes}
            chunk_to_provenance: dict[str, tuple[str, str, str]] = {}
            chunk_ids: list[str] = []

            for comm in communities:
                rep_node = next(
                    (matched_id_to_node[eid] for eid in comm.entity_ids if eid in matched_id_to_node),
                    None,
                )
                entity_name: str = (
                    rep_node.entity_name
                    if rep_node is not None
                    else comm.community_id
                )
                entity_id: str = (
                    rep_node.id
                    if rep_node is not None
                    else comm.community_id
                )
                for chunk_id in comm.representative_chunk_ids:
                    if chunk_id not in chunk_to_provenance:
                        chunk_ids.append(chunk_id)
                        chunk_to_provenance[chunk_id] = (comm.community_id, entity_name, entity_id)
            chunk_ids = chunk_ids[:_MAX_LOCAL_EXPLAIN_COMMUNITY_CANDIDATES]

        else:  # global
            # Fetch all communities; raise if none (mirrors search global path).
            communities = await self._graph_store.list_community_representatives(collection, ns=namespace)
            if not communities:
                raise GraphCommunitiesNotBuiltError(collection)

            max_cands = self._graph_config.max_global_candidates if self._graph_config else 100
            chunk_to_provenance = {}
            chunk_ids = []
            for comm in communities:
                for chunk_id in comm.representative_chunk_ids:
                    if chunk_id not in chunk_to_provenance:
                        chunk_ids.append(chunk_id)
                        # Use community_id as the synthetic entity (no query entity matched in global).
                        chunk_to_provenance[chunk_id] = (
                            comm.community_id,
                            comm.community_id,
                            comm.community_id,
                        )
                if len(chunk_ids) >= max_cands:
                    break
            # Hard cap: the inner loop may overshoot by up to one community's chunk count.
            chunk_ids = chunk_ids[:max_cands]

        if not chunk_ids:
            logger.debug(
                "_explain_community_candidates: no chunk IDs to fetch for collection %r (fp=%s)",
                collection, fp,
            )
            return []

        # Fetch chunk rows from the store.
        rows = await self.store.get_chunks_by_ids(collection, chunk_ids)
        if not rows:
            logger.warning(
                "_explain_community_candidates: no chunk rows returned for collection %r (fp=%s)",
                collection, fp,
            )
            return []

        # Build candidates with graph provenance attached.
        candidates: list[ScoredSearchCandidate] = []
        for row in rows:
            candidate = _row_to_graph_candidate(row, collection)
            provenance_entry = chunk_to_provenance.get(candidate.chunk_id)
            if provenance_entry is not None:
                comm_id, e_name, e_id = provenance_entry
                candidate.graph_provenance = GraphProvenance(steps=[
                    TraversalStep(entity=e_name, entity_id=e_id, community_id=comm_id, chunk_id=candidate.chunk_id)
                ])
            candidates.append(candidate)

        return candidates

    async def _explain_standard(
        self,
        query: str,
        collection: str,
        *,
        top_k: int = 5,
        rerank: bool = True,
        namespace: str = DEFAULT_NAMESPACE,
        query_vector: list[float] | None = None,
        embedder: Embedder,
        rag_fusion_attempted: bool = False,
        rag_fusion_failure_reason: str | None = None,
        scope_filter: str | None = None,
    ) -> ExplainPipelineResult:
        """Standard single-collection explain path (no RAG Fusion)."""

        def _final_score(c: ScoredSearchCandidate) -> float:
            rs = c.score_breakdown.reranker_score
            return rs if rs is not None else c.score_breakdown.rrf_score

        vector = query_vector if query_vector is not None else await embedder.embed_one(query)
        candidate_depth = max(self._top_k_retrieve * 3, 20)
        # Exact scope_filter is pushed to the store as a SQL predicate; wildcard is Python-side.
        store_scope = scope_filter if scope_filter and not scope_filter.endswith("*") else None
        try:
            candidates = await self.store.hybrid_search_with_trace(
                collection, vector, query, candidate_depth=candidate_depth,
                scope_filter=store_scope,
            )
        except Exception as exc:
            raise ExplainStageError("store", exc) from exc

        # Wildcard scope post-filter: applied before ACL and reranking.
        if scope_filter and scope_filter.endswith("*"):
            candidates = _apply_scope_wildcard_filter(candidates, scope_filter)

        candidates, acl_filtered = apply_acl_filter(candidates, lambda c: c.acl, namespace)

        if rerank and self._reranker is not None:
            try:
                candidates = await self._reranker.rerank_candidates(
                    query, candidates, top_k=len(candidates)
                )
            except Exception as exc:
                raise ExplainStageError("reranker", exc) from exc

        candidates.sort(key=lambda c: (-_final_score(c), c.doc_id, c.chunk_id))
        candidates = candidates[:self._top_k_retrieve]

        top_results = candidates[:top_k]
        near_misses = candidates[top_k:]

        return ExplainPipelineResult(
            top_results=top_results,
            near_misses=near_misses,
            acl_filtered=acl_filtered,
            rag_fusion_attempted=rag_fusion_attempted,
            rag_fusion_failure_reason=rag_fusion_failure_reason,
        )

    async def search_many(
        self,
        query: str,
        collections: list[str],
        namespace: str = DEFAULT_NAMESPACE,
        query_vector: list[float] | None = None,
        rag_fusion: bool = False,
        rag_fusion_generator: RAGFusionGenerator | None = None,
        rag_fusion_config: RAGFusionConfig | None = None,
        filters: SearchFilters | None = None,
        graph_mode: str | None = None,
        scope_filter: str | None = None,
        *,
        rerank: bool = True,
        top_k: int | None = None,
        fts_only: bool = False,
    ) -> SearchPipelineResult:
        """Embed the query once, fan out hybrid retrieval across ``collections`` in
        parallel, merge with provenance, run a single global rerank pass, and return a
        unified result.

        ``rerank=False`` skips every rerank pass and returns the fused RRF ranking —
        callers pass it when the cross-encoder is still cold and blocking on its build
        would exceed the request budget (S288).  Deliberately asymmetric with
        ``explain()``, which raises ``ExplainMultiCollectionNoRerankError`` instead:
        per-collection RRF scores are not globally comparable, so an explanation built
        on them would be misleading, while a search degrades to a merely imperfect
        ordering that is still worth returning.

        ``fts_only=True`` degrades one stage earlier: the query is never embedded and
        every leg fuses its FTS results alone, for a caller whose embedder is still
        cold (S290).  RAG Fusion and graph expansion exist only to embed something, so
        they are skipped in that mode; an already-computed ``query_vector`` cancels it.

        ``top_k``, when given, is the number of results instead of the configured
        ``top_k_return``; it raises the candidate pool to at least that many and every leg
        trim to ``max(trim, top_k)``, so up to ``top_k`` results return (exactly ``top_k``
        when enough candidates survive the leg trim and the ACL, glob and wildcard-scope
        post-filters). ``None`` keeps the configured ``top_k_return``, pool and trim.
        ``graph_mode="global"`` has no pool or trim: it ranks the community representatives,
        at most ``[graph].max_global_candidates`` per collection.

        ``graph_mode="ppr"`` is single-collection only: passing it here fails an assertion."""
        # Belt-and-suspenders like the scope_filter asserts: PPR is single-collection only
        # and the service validation keeps it unreachable from every interface; a caller
        # that skipped it would otherwise get a silent ``ppr_entities_matched=0``.
        assert graph_mode != "ppr", (
            "graph_mode='ppr' is single-collection only — search_many must not receive it"
        )
        # One binding for every rerank call site below, so a future site cannot forget
        # the flag: `None` means "do not rerank", exactly as a pipeline built without a
        # reranker does.
        reranker = self._reranker if rerank else None
        # S290 degrade — see the docstring.
        fts_only = fts_only and query_vector is None
        if fts_only:
            rag_fusion = False
            graph_mode = None
        # Step 1: metadata lookup, validation, namespace + model partitioning.
        try:
            all_meta = await self.get_all_collections_meta(namespace)
        except Exception as exc:
            raise MetadataLookupError(exc) from exc

        meta_by_name = {m.name: m for m in all_meta}
        missing = [name for name in collections if name not in meta_by_name]
        if missing:
            # Raise on ANY missing name (fail loud — silent under-retrieval corrupts
            # downstream results).  explain() intentionally diverges: it only raises
            # when EVERY name is absent (S340 — see test_pipeline_explain_missing_collection_is_excluded_not_fatal).
            raise CollectionNotFoundError(missing)

        excluded_collections: list[ExcludedCollection] = []
        collections_in_scope: list[str] = []
        for name in collections:
            if meta_by_name[name].active_embedding_model != self._global_embedder.model_name:
                excluded_collections.append(
                    ExcludedCollection(name=name, reason="embedding_model_mismatch")
                )
            else:
                collections_in_scope.append(name)

        if not collections_in_scope:
            return SearchPipelineResult(
                results=[],
                acl_filtered=False,
                excluded_collections=excluded_collections,
            )

        # --- RAG Fusion path ---
        if (
            rag_fusion
            and rag_fusion_generator is not None
            and rag_fusion_config is not None
            and rag_fusion_config.enabled
        ):
            candidate_depth = self._candidate_pool(top_k)
            if filters and filters.source_path_glob:
                candidate_depth = max(candidate_depth * GLOB_OVERFETCH_FACTOR, 60)

            # Step A: Generate variants once (single LLM call, not per-collection).
            _rag_fusion_warning: str | None = None
            try:
                variants = await rag_fusion_generator.generate_variants(query)
            except Exception as exc:  # noqa: BLE001 — pluggable LLM variant generator; any failure falls back to no variants
                _rag_fusion_warning = _rag_fusion_failure_warning(exc, query)
                variants = []

            all_queries_rf = [query] + variants
            rag_fusion_attempted = True

            # Step B: Embed all queries in parallel.
            try:
                all_vectors: list[list[float]] = list(await asyncio.gather(
                    *[self._global_embedder.embed_one(q) for q in all_queries_rf]
                ))
            except Exception:  # noqa: BLE001 — embedder backend failure falls back to single-query search
                logger.warning(
                    "rag_fusion search_many embedding failed for query=%s; falling back to single-query",
                    _query_fingerprint(query),
                )
                _rag_fusion_warning = _rag_fusion_warning or RAG_FUSION_FAILED_WARNING
                # Explicit fallback: run standard fan-out with rag_fusion_attempted preserved.
                std_vector = await self._global_embedder.embed_one(query)
                std_merged, std_acl_filtered, std_leg_times = await self._fanout_merge_acl(
                    query, std_vector, collections_in_scope, namespace, candidate_depth, filters=filters,
                    scope_filter=scope_filter, top_k=top_k,
                )
                if reranker is not None:
                    t0 = monotonic()
                    std_ranked = await reranker.rerank_candidates(
                        query, std_merged, top_k=self._effective_top_k(top_k)
                    )
                    std_rerank_ms = (monotonic() - t0) * 1000.0
                else:
                    std_merged.sort(key=lambda c: (-c.score_breakdown.rrf_score, c.chunk_id))
                    std_ranked = std_merged[:self._effective_top_k(top_k)]
                    std_rerank_ms = 0.0
                return SearchPipelineResult(
                    results=[self._candidate_to_search_result(c) for c in std_ranked],
                    acl_filtered=std_acl_filtered,
                    excluded_collections=excluded_collections,
                    fanout_timings=FanoutTimings(leg_times=std_leg_times, rerank_time_ms=std_rerank_ms),
                    rag_fusion_attempted=True,
                    rag_fusion_warning=_rag_fusion_warning,
                )

            # Step C: Per-collection fan-out with fusion.
            trim = self._leg_trim(top_k)
            trimmed_per_coll: dict[str, list[ScoredSearchCandidate]] = {}
            # Track successful variant searches across all collections (variant idx > 0).
            # A variant is "successful" if its search succeeded for at least one collection.
            successful_variant_indices: set[int] = set()
            variant_search_ran = False  # a collection with a vector index ran the variant searches
            # Exact scope goes to the store; wildcard is handled as a Python-side post-filter.
            store_scope = scope_filter if scope_filter and not scope_filter.endswith("*") else None

            for coll in sorted(collections_in_scope):
                has_vi = await self.store.has_vector_index(coll)
                if has_vi:
                    variant_search_ran = variant_search_ran or len(all_vectors) > 1
                    # N+1 searches (original + variants) in parallel.
                    coll_raw = await asyncio.gather(
                        *[
                            self.store.hybrid_search_with_trace(
                                coll, v, query, candidate_depth=candidate_depth, filters=filters,
                                scope_filter=store_scope,
                            )
                            for v in all_vectors
                        ],
                        return_exceptions=True,
                    )
                    successful_coll: list[list[ScoredSearchCandidate]] = []
                    for idx, r in enumerate(coll_raw):
                        if not isinstance(r, BaseException):
                            successful_coll.append(r)  # type: ignore[arg-type]
                            if idx > 0:  # idx 0 = original query, idx 1..N = variants
                                successful_variant_indices.add(idx)
                    if successful_coll:
                        fused_coll = _fuse_rag_fusion_results(successful_coll)
                    else:
                        fused_coll = []
                else:
                    # FTS-only collection: single search with original query only.
                    fts_result = await self.store.hybrid_search_with_trace(
                        coll, all_vectors[0], query, candidate_depth=candidate_depth, filters=filters,
                        scope_filter=store_scope,
                    )
                    fused_coll = list(fts_result)

                # Apply source_path_glob post-filter per-collection before trim.
                if filters and filters.source_path_glob:
                    _glob = filters.source_path_glob
                    fused_coll = [c for c in fused_coll if fnmatch.fnmatchcase(c.source_path, _glob)]

                # Apply wildcard scope post-filter (exact scope was handled in store calls above).
                if scope_filter and scope_filter.endswith("*"):
                    fused_coll = _apply_scope_wildcard_filter(fused_coll, scope_filter)

                fused_sorted = sorted(
                    fused_coll, key=lambda c: (-c.score_breakdown.rrf_score, c.chunk_id)
                )
                trimmed_per_coll[coll] = fused_sorted[:trim]

            # Step D: Cross-collection merge.
            merged: list[ScoredSearchCandidate] = []
            for coll in sorted(trimmed_per_coll):
                merged.extend(trimmed_per_coll[coll])

            # Step E: ACL filter on merged set.
            merged, acl_filtered = apply_acl_filter(merged, lambda c: c.acl, namespace)

            # Step F: Rerank on merged set using original query.
            if reranker is not None:
                t0 = monotonic()
                ranked = await reranker.rerank_candidates(
                    query, merged, top_k=self._effective_top_k(top_k)
                )
                rerank_time_ms = (monotonic() - t0) * 1000.0
            else:
                merged.sort(key=lambda c: (-c.score_breakdown.rrf_score, c.chunk_id))
                ranked = merged[:self._effective_top_k(top_k)]
                rerank_time_ms = 0.0

            results = [self._candidate_to_search_result(c) for c in ranked]

            # rag_fusion_queries_used = successful LLM-generated variant searches.
            # Count unique variant indices that succeeded in at least one collection.
            num_successful_variants = len(successful_variant_indices)
            if variant_search_ran and not num_successful_variants:
                _rag_fusion_warning = _rag_fusion_warning or RAG_FUSION_FAILED_WARNING

            return SearchPipelineResult(
                results=results,
                acl_filtered=acl_filtered,
                excluded_collections=excluded_collections,
                rag_fusion_applied=num_successful_variants > 0,
                rag_fusion_queries_used=num_successful_variants,
                rag_fusion_attempted=rag_fusion_attempted,
                rag_fusion_warning=_rag_fusion_warning,
            )

        # --- Standard path with graph expansion (per-leg) ---
        # Graph-mode branches are protected by the 422 guard at the route layer; scope_filter
        # must be None here. The assertion is a belt-and-suspenders defensive check.
        if graph_mode == "naive" and self._graph_expander is not None:
            assert scope_filter is None, (
                "scope_filter must be None in graph-mode paths — check the 422 guard"
            )
            # Step 1: Expand query per collection in parallel.
            expansions: list[ExpandedQuery] = list(await asyncio.gather(*[
                self._graph_expander.expand(query, coll, ns=namespace)
                for coll in collections_in_scope
            ]))
            graph_expansion_applied = any(e.expansion_applied for e in expansions)

            # Step 2: Embed each unique effective query text (deduplicated).
            unique_texts: list[str] = list(dict.fromkeys(e.expanded_text for e in expansions))
            embedded_vecs: list[list[float]] = list(await asyncio.gather(*[
                self._global_embedder.embed_one(t) for t in unique_texts
            ]))
            text_to_vec: dict[str, list[float]] = dict(zip(unique_texts, embedded_vecs))

            # Step 3: Per-leg search in parallel with timeout protection.
            candidate_depth = self._candidate_pool(top_k)
            if filters and filters.source_path_glob:
                candidate_depth = max(candidate_depth * GLOB_OVERFETCH_FACTOR, 60)
            trim = self._leg_trim(top_k)

            async def _graph_leg(
                coll: str, exp: ExpandedQuery,
            ) -> tuple[str, list[ScoredSearchCandidate], float]:
                effective_text = exp.expanded_text
                effective_vec = text_to_vec[effective_text]
                t0 = monotonic()
                cands = await self.store.hybrid_search_with_trace(
                    coll, effective_vec, effective_text,
                    candidate_depth=candidate_depth, filters=filters,
                )
                return coll, cands, (monotonic() - t0) * 1000.0

            try:
                async with asyncio.timeout(self._fanout_timeout_seconds):
                    leg_raw_with_exc = await asyncio.gather(*[
                        _graph_leg(coll, exp)
                        for coll, exp in zip(collections_in_scope, expansions)
                    ], return_exceptions=True)
            except TimeoutError:
                raise FanoutTimeoutError()

            # Step 4: Trim, merge, ACL-filter, rerank.
            leg_times: dict[str, float] = {}
            all_cands: list[ScoredSearchCandidate] = []
            for coll, leg_result in zip(collections_in_scope, leg_raw_with_exc):
                if isinstance(leg_result, BaseException):
                    logger.warning(
                        "search_many graph expansion: leg %r failed: %s",
                        coll, type(leg_result).__name__,
                    )
                    continue
                coll_name, cands, leg_ms = leg_result
                if filters and filters.source_path_glob:
                    _glob = filters.source_path_glob
                    cands = [c for c in cands if fnmatch.fnmatchcase(c.source_path, _glob)]
                cands_sorted = sorted(
                    cands, key=lambda c: (-c.score_breakdown.rrf_score, c.chunk_id)
                )
                all_cands.extend(cands_sorted[:trim])
                leg_times[coll_name] = leg_ms

            all_cands, acl_filtered = apply_acl_filter(all_cands, lambda c: c.acl, namespace)

            if reranker is not None:
                t0 = monotonic()
                ranked = await reranker.rerank_candidates(query, all_cands, top_k=self._effective_top_k(top_k))
                rerank_time_ms = (monotonic() - t0) * 1000.0
            else:
                all_cands.sort(key=lambda c: (-c.score_breakdown.rrf_score, c.chunk_id))
                ranked = all_cands[:self._effective_top_k(top_k)]
                rerank_time_ms = 0.0

            results = [self._candidate_to_search_result(c) for c in ranked]
            return SearchPipelineResult(
                results=results,
                acl_filtered=acl_filtered,
                excluded_collections=excluded_collections,
                fanout_timings=FanoutTimings(leg_times=leg_times, rerank_time_ms=rerank_time_ms),
                graph_expansion_applied=graph_expansion_applied,
            )

        # --- Global graph mode ---
        if graph_mode == "global" and self._graph_store is not None:
            assert scope_filter is None, (
                "scope_filter must be None in graph-mode paths — check the 422 guard"
            )
            acl_filtered: bool = False
            all_candidates: list[ScoredSearchCandidate] = []
            for coll in collections_in_scope:
                communities = await self._graph_store.list_community_representatives(coll, ns=namespace)
                if not communities:
                    raise GraphCommunitiesNotBuiltError(coll)
                coll_chunk_ids: list[str] = []
                for comm in communities:
                    coll_chunk_ids.extend(comm.representative_chunk_ids)
                max_cands = self._graph_config.max_global_candidates if self._graph_config else 100
                coll_chunk_ids = coll_chunk_ids[:max_cands]
                rows = await self.store.get_chunks_by_ids(coll, coll_chunk_ids)
                if not rows:
                    logger.warning(
                        "search_many global mode: no chunks found for collection %r, skipping", coll
                    )
                    continue
                all_candidates.extend(_row_to_graph_candidate(r, coll) for r in rows)

            if all_candidates:
                all_candidates, acl_filtered = apply_acl_filter(all_candidates, lambda c: c.acl, namespace)

            if not all_candidates:
                logger.warning(
                    "search_many global mode: all candidates empty/filtered; falling through to standard path"
                )
            else:
                if reranker is not None:
                    all_candidates = await reranker.rerank_candidates(query, all_candidates, top_k=self._effective_top_k(top_k))
                else:
                    all_candidates = sorted(
                        all_candidates, key=lambda c: (-c.score_breakdown.rrf_score, c.chunk_id)
                    )[:self._effective_top_k(top_k)]
                return SearchPipelineResult(
                    results=[self._candidate_to_search_result(c) for c in all_candidates],
                    acl_filtered=acl_filtered,
                    graph_expansion_applied=True,
                    excluded_collections=excluded_collections,
                )

        # --- Local graph mode fanout ---
        if graph_mode == "local" and self._graph_store is not None:
            assert scope_filter is None, (
                "scope_filter must be None in graph-mode paths — check the 422 guard"
            )
            # Embed the query once so all per-collection hybrid legs share the same vector.
            local_vector = list(query_vector) if query_vector is not None else await self._global_embedder.embed_one(query)
            local_candidate_depth = self._candidate_pool(top_k)
            if filters and filters.source_path_glob:
                local_candidate_depth = max(local_candidate_depth * GLOB_OVERFETCH_FACTOR, 60)

            # Compute n-grams once — same query for every leg.
            ngrams_for_local: list[str] = await asyncio.to_thread(tokenize_and_generate_ngrams, query)

            async def _local_leg(coll: str) -> tuple[list[ScoredSearchCandidate], bool]:
                """Return (candidates, graph_match) for one collection leg.

                ``graph_match`` is True when community representative chunks were
                fetched for this leg (not a pure hybrid fallback).
                """
                trim = self._leg_trim(top_k)

                # Helper: run standard hybrid search and return (candidates, False).
                async def _hybrid_fallback() -> tuple[list[ScoredSearchCandidate], bool]:
                    cands = await self.store.hybrid_search_with_trace(
                        coll, local_vector, query,
                        candidate_depth=local_candidate_depth, filters=filters,
                    )
                    if filters and filters.source_path_glob:
                        _glob = filters.source_path_glob
                        cands = [c for c in cands if fnmatch.fnmatchcase(c.source_path, _glob)]
                    cands = cands[:trim]
                    return cands, False

                if not ngrams_for_local:
                    return await _hybrid_fallback()

                # 1. Entity matching for this collection.
                try:
                    matched_nodes = await self._graph_store.find_nodes_by_name(coll, ngrams_for_local, ns=namespace)
                except Exception:
                    logger.warning(
                        "search_many local: find_nodes_by_name failed for collection %r; falling back",
                        coll, exc_info=True,
                    )
                    return await _hybrid_fallback()

                if not matched_nodes:
                    # S10: no entities recognised → pure hybrid for this leg.
                    return await _hybrid_fallback()

                # 2. Check communities table exists.
                try:
                    table_exists = await self._graph_store.communities_table_exists(coll, ns=namespace)
                except Exception:
                    logger.warning(
                        "search_many local: communities_table_exists failed for collection %r; falling back",
                        coll, exc_info=True,
                    )
                    return await _hybrid_fallback()

                if not table_exists:
                    logger.warning(
                        "search_many local: communities table not found for collection %r — "
                        "run 'archon-search graph build-communities %s' first; falling back",
                        coll, coll,
                    )
                    return await _hybrid_fallback()

                # 3. Community lookup for matched entity IDs.
                entity_ids = [n.id for n in matched_nodes]
                try:
                    communities = await self._graph_store.get_communities_for_entities(coll, entity_ids, ns=namespace)
                except Exception:
                    logger.warning(
                        "search_many local: get_communities_for_entities failed for collection %r; falling back",
                        coll, exc_info=True,
                    )
                    return await _hybrid_fallback()

                if not communities:
                    # S9 in fanout context: isolated nodes → fall back to hybrid for this leg.
                    logger.debug(
                        "search_many local: entities matched but no community in collection %r (isolated); falling back",
                        coll,
                    )
                    return await _hybrid_fallback()

                # 4. Collect representative chunk IDs from matched communities.
                chunk_ids: list[str] = []
                for comm in communities:
                    chunk_ids.extend(comm.representative_chunk_ids)
                chunk_ids = list(dict.fromkeys(chunk_ids))  # deduplicate, preserve order
                _MAX_LOCAL_FANOUT_CANDIDATES = 200
                chunk_ids = chunk_ids[:_MAX_LOCAL_FANOUT_CANDIDATES]

                if not chunk_ids:
                    logger.warning(
                        "search_many local: no representative chunk IDs for collection %r; falling back", coll,
                    )
                    return await _hybrid_fallback()

                # 5. Fetch community chunk rows; silently skip stale IDs (Q6).
                community_rows = await self.store.get_chunks_by_ids(coll, chunk_ids)
                if not community_rows:
                    # All stale → fall back to hybrid for this leg.
                    logger.warning(
                        "search_many local: all community chunk IDs stale for collection %r; falling back", coll,
                    )
                    return await _hybrid_fallback()

                # 6. Convert community rows to candidates.
                community_candidates = [_row_to_graph_candidate(r, coll) for r in community_rows]
                if filters and filters.source_path_glob:
                    _glob = filters.source_path_glob
                    community_candidates = [
                        c for c in community_candidates if fnmatch.fnmatchcase(c.source_path, _glob)
                    ]

                if not community_candidates:
                    logger.warning(
                        "search_many local: community chunks filtered by glob for collection %r; falling back", coll,
                    )
                    return await _hybrid_fallback()

                # 7. Run hybrid search for merge candidates.
                hybrid_cands = await self.store.hybrid_search_with_trace(
                    coll, local_vector, query,
                    candidate_depth=local_candidate_depth, filters=filters,
                )
                if filters and filters.source_path_glob:
                    _glob = filters.source_path_glob
                    hybrid_cands = [c for c in hybrid_cands if fnmatch.fnmatchcase(c.source_path, _glob)]

                # 8. Merge: community candidates first, then non-duplicate hybrid candidates.
                seen_ids: set[str] = {c.chunk_id for c in community_candidates}
                merged_leg = list(community_candidates)
                for c in hybrid_cands:
                    if c.chunk_id not in seen_ids:
                        merged_leg.append(c)
                        seen_ids.add(c.chunk_id)

                # Trim to prevent one collection from dominating the reranker input.
                merged_leg = sorted(
                    merged_leg, key=lambda c: (-c.score_breakdown.rrf_score, c.chunk_id)
                )[:trim]
                return merged_leg, True

            # Run all legs in parallel.
            try:
                async with asyncio.timeout(self._fanout_timeout_seconds):
                    leg_raw = await asyncio.gather(
                        *[_local_leg(coll) for coll in collections_in_scope],
                        return_exceptions=True,
                    )
            except TimeoutError:
                raise FanoutTimeoutError()

            # Merge all-leg candidates; skip any failed legs.
            all_local_candidates: list[ScoredSearchCandidate] = []
            graph_expansion_applied = False
            for coll, leg_result in zip(collections_in_scope, leg_raw):
                if isinstance(leg_result, BaseException):
                    logger.warning(
                        "search_many local: leg %r failed: %s", coll, type(leg_result).__name__,
                    )
                    continue
                leg_cands, leg_graph_match = leg_result
                if leg_graph_match:
                    graph_expansion_applied = True
                all_local_candidates.extend(leg_cands)

            # Apply ACL filter globally.
            all_local_candidates, local_acl_filtered = apply_acl_filter(
                all_local_candidates, lambda c: c.acl, namespace
            )

            if reranker is not None:
                local_ranked = await reranker.rerank_candidates(
                    query, all_local_candidates, top_k=self._effective_top_k(top_k)
                )
            else:
                local_ranked = sorted(
                    all_local_candidates,
                    key=lambda c: (-c.score_breakdown.rrf_score, c.chunk_id),
                )[:self._effective_top_k(top_k)]

            return SearchPipelineResult(
                results=[self._candidate_to_search_result(c) for c in local_ranked],
                acl_filtered=local_acl_filtered,
                graph_expansion_applied=graph_expansion_applied,
                excluded_collections=excluded_collections,
            )

        elif graph_mode == "local":
            logger.warning(
                "search_many: graph_mode='local' requested but no graph_store configured; "
                "falling back to standard search"
            )

        # --- Standard path ---
        # Step 1: embed exactly once (or use caller-provided vector for HyDE; or skip
        # embedding altogether when degraded to FTS-only).
        if query_vector is not None:
            vector: list[float] | None = list(query_vector)
        elif fts_only:
            vector = None
        else:
            vector = await self._global_embedder.embed_one(query)

        # Step 3: fan-out + per-leg trim + merge + ACL.
        candidate_depth = self._candidate_pool(top_k)
        if filters and filters.source_path_glob:
            candidate_depth = max(candidate_depth * GLOB_OVERFETCH_FACTOR, 60)
        merged, acl_filtered, leg_times = await self._fanout_merge_acl(
            query, vector, collections_in_scope, namespace, candidate_depth, filters=filters,
            scope_filter=scope_filter, top_k=top_k,
        )

        # Step 7: single global rerank pass.
        if reranker is not None:
            t0 = monotonic()
            ranked = await reranker.rerank_candidates(query, merged, top_k=self._effective_top_k(top_k))
            rerank_time_ms = (monotonic() - t0) * 1000.0
        else:
            merged.sort(key=lambda c: (-c.score_breakdown.rrf_score, c.chunk_id))
            ranked = merged[:self._effective_top_k(top_k)]
            rerank_time_ms = 0.0

        # Step 8: convert to public results.
        results = [self._candidate_to_search_result(c) for c in ranked]

        fanout_timings = FanoutTimings(leg_times=leg_times, rerank_time_ms=rerank_time_ms)
        return SearchPipelineResult(
            results=results,
            acl_filtered=acl_filtered,
            excluded_collections=excluded_collections,
            fanout_timings=fanout_timings,
        )

    async def _fanout_merge_acl(
        self,
        query: str,
        vector,  # type: ignore[no-untyped-def]
        collections_in_scope: list[str],
        namespace: str,
        candidate_depth: int,
        filters: SearchFilters | None = None,
        scope_filter: str | None = None,
        top_k: int | None = None,
    ) -> tuple[list[ScoredSearchCandidate], bool, dict[str, float]]:
        """Fan out to every collection, trim each leg to ``max(fanout_leg_trim, 1)`` (raised to at least
        *top_k* when given; ``explain`` never passes it), merge and ACL-filter."""
        # Exact scope_filter → push to store; wildcard → store gets None, applied Python-side.
        store_scope = scope_filter if scope_filter and not scope_filter.endswith("*") else None

        async def _leg(coll: str):  # type: ignore[no-untyped-def]
            t0 = monotonic()
            cands = await self.store.hybrid_search_with_trace(
                coll, vector, query, candidate_depth=candidate_depth, filters=filters,
                scope_filter=store_scope,
            )
            return coll, cands, (monotonic() - t0) * 1000.0

        try:
            async with asyncio.timeout(self._fanout_timeout_seconds):
                try:
                    async with asyncio.TaskGroup() as tg:
                        tasks = [tg.create_task(_leg(c)) for c in collections_in_scope]
                except* Exception as eg:
                    logger.error(
                        "search_many fan-out: %d legs failed: %s", len(eg.exceptions), eg
                    )
                    # Re-raise the first leg failure as a plain exception (not an
                    # ExceptionGroup) so the route layer's 500 mapping fires; chain
                    # to the group to preserve sibling context.
                    raise eg.exceptions[0] from eg
        except TimeoutError:
            raise FanoutTimeoutError()

        leg_results = [t.result() for t in tasks]

        trim = self._leg_trim(top_k)
        trimmed: dict[str, list[ScoredSearchCandidate]] = {}
        leg_times: dict[str, float] = {}
        for coll, cands, leg_ms in leg_results:
            # Apply source_path_glob post-filter per-leg before trim.
            if filters and filters.source_path_glob:
                _glob = filters.source_path_glob
                cands = [c for c in cands if fnmatch.fnmatchcase(c.source_path, _glob)]
            # Apply wildcard scope post-filter per-leg before trim.
            if scope_filter and scope_filter.endswith("*"):
                cands = _apply_scope_wildcard_filter(cands, scope_filter)
            cands_sorted = sorted(
                cands, key=lambda c: (-c.score_breakdown.rrf_score, c.chunk_id)
            )
            trimmed[coll] = cands_sorted[:trim]
            leg_times[coll] = leg_ms

        merged: list[ScoredSearchCandidate] = []
        for coll in sorted(trimmed):
            merged.extend(trimmed[coll])

        merged, acl_filtered = apply_acl_filter(merged, lambda c: c.acl, namespace)
        return merged, acl_filtered, leg_times

    def _candidate_to_search_result(self, c: ScoredSearchCandidate) -> SearchResult:
        score = c.score_breakdown.reranker_score
        if score is None:
            score = c.score_breakdown.rrf_score
        return SearchResult(
            doc_id=c.doc_id,
            chunk_id=c.chunk_id,
            text=c.text,
            score=score,
            source_path=c.source_path,
            file_type=c.file_type,
            language=c.language,
            indexed_at=c.indexed_at,
            updated_at=c.updated_at,
            ingested_by=c.ingested_by,
            metadata=c.metadata,
            acl=c.acl,
            collection=c.collection,
            acl_source=c.acl_source,
            acl_sidecar_path=c.acl_sidecar_path,
            acl_warning=list(c.acl_warning or []),
            reranker_score=c.score_breakdown.reranker_score,
        )

    async def search_with_context(
        self,
        query: str,
        collection: str,
        context_window: int = DEFAULT_CONTEXT_WINDOW,
        namespace: str = DEFAULT_NAMESPACE,
        *,
        embedder: Embedder,
        filters: SearchFilters | None = None,
        query_vector: list[float] | None = None,
        rag_fusion: bool = False,
        rag_fusion_generator: RAGFusionGenerator | None = None,
        rag_fusion_config: RAGFusionConfig | None = None,
        scope_filter: str | None = None,
        top_k: int | None = None,
        rerank: bool = True,
        fts_only: bool = False,
    ) -> SearchWithContextResult:
        """Search with surrounding context chunks.

        Returns a :class:`SearchWithContextResult` containing the context-enriched
        result list and the underlying :class:`SearchPipelineResult` (which carries
        ``rag_fusion_applied``, ``rag_fusion_queries_used``, etc.).

        ``SearchService.search_with_context`` is the production caller: it validates ``context_window`` against the
        operator's ``[search].context_window_max`` (``normalize_search_with_context_command``) before calling this
        method, which does not bound it.

        ``context_window`` is the number of neighbour chunks fetched on each side of a
        hit; ``0`` fetches none.
        """
        result_obj = await self.search(
            query, collection, namespace=namespace, embedder=embedder,
            filters=filters, query_vector=query_vector,
            rag_fusion=rag_fusion, rag_fusion_generator=rag_fusion_generator,
            rag_fusion_config=rag_fusion_config,
            scope_filter=scope_filter,
            top_k=top_k, rerank=rerank, fts_only=fts_only,
        )
        output: list[dict[str, Any]] = []

        with record_stage("context"):
            for result in result_obj.results:
                try:
                    center_idx = int(result.chunk_id.split("-")[-1])
                except ValueError:
                    logger.warning("Malformed chunk_id %r — skipping adjacent fetch", result.chunk_id)
                    output.append({"result": result, "context_before": [], "context_after": []})
                    continue

                neighbors = await self.store.fetch_adjacent_chunks(
                    collection, result.doc_id, center_idx, context_window
                )
                neighbors, _ = apply_acl_filter(neighbors, lambda c: c.acl, namespace)

                context_before: list[ChunkRecord] = []
                context_after: list[ChunkRecord] = []
                for chunk in neighbors:
                    try:
                        neighbor_idx = int(chunk.chunk_id.split("-")[-1])
                    except ValueError:
                        logger.warning("Malformed neighbor chunk_id %r — skipping", chunk.chunk_id)
                        continue
                    if neighbor_idx < center_idx:
                        context_before.append(chunk)
                    else:
                        context_after.append(chunk)

                output.append({"result": result, "context_before": context_before, "context_after": context_after})

        return SearchWithContextResult(results=output, pipeline_result=result_obj)

    # ------------------------------------------------------------------
    # Document management
    # ------------------------------------------------------------------

    async def delete_document(
        self, doc_id: str, collection: str, namespace: str = DEFAULT_NAMESPACE, *, visible_to: str | None = None
    ) -> int:
        deleted = await self.store.delete_document(collection, doc_id, namespace=namespace, visible_to=visible_to)
        await self._cleanup_graph_for_doc(doc_id, collection, namespace)
        if deleted:
            await self.finalize_after_removal(collection, namespace)
        return deleted

    async def delete_by_source_path(
        self,
        collection: str,
        source_path: str,
        namespace: str = DEFAULT_NAMESPACE,
        *,
        skip_fts_optimize: bool = False,
    ) -> int:
        """Delete a source file and its graph rows (sync/watcher path)."""
        # Offloaded: resolve() walks the path with blocking readlink/stat syscalls.
        doc_id = await asyncio.to_thread(doc_id_for_source_path, source_path)
        deleted = await self.store.delete_document(
            collection, doc_id, namespace=namespace, skip_fts_optimize=skip_fts_optimize
        )
        await self._cleanup_graph_for_doc(doc_id, collection, namespace)
        return deleted

    async def _cleanup_graph_for_doc(
        self, doc_id: str, collection: str, namespace: str
    ) -> None:
        if self._graph_store is None:
            return
        try:
            await self._graph_store.delete_mentions_by_doc(collection, doc_id, ns=namespace)
        except Exception:
            logger.warning(
                "delete_document: graph mention cleanup failed for doc_id=%r collection=%r; "
                "stale mentions may persist until the next maintenance GC pass removes them",
                doc_id,
                collection,
                exc_info=True,
            )
        try:
            await self._graph_store.delete_graph_by_doc(collection, doc_id, ns=namespace)
        except Exception:
            logger.warning(
                "delete_document: graph node/edge cleanup failed for doc_id=%r collection=%r; "
                "stale graph data may persist",
                doc_id,
                collection,
                exc_info=True,
            )

    async def list_collections(self) -> list[CollectionInfo]:
        return await self.store.list_collections()

    async def get_all_collections_meta(self, namespace: str = DEFAULT_NAMESPACE) -> list[CollectionMeta]:
        all_meta = await self.store.get_all_collections_meta()
        return [m for m in all_meta if m.namespace == namespace]

    async def get_collection_meta(self, name: str, namespace: str = DEFAULT_NAMESPACE) -> CollectionMeta | None:
        return await self.store.get_collection_meta(name, namespace=namespace)

    async def recompute_collection_meta(
        self,
        collection: str,
        global_embedder: Embedder,
        namespace: str = DEFAULT_NAMESPACE,
        force: bool = False,
    ) -> None:
        """Recompute and persist CollectionMeta (centroid, centroid_sum, doc/chunk counts).

        Reads all vectors from the store, recomputes the centroid and centroid_sum,
        resets mutations_since_recompute to 0 and needs_recompute to False, and
        updates the collection metadata.

        The scan is slow, so the row is written back as read again under the collection lock: every field this
        method does not recompute, the description state and the description routing vector included, is carried
        as stored at write time, so a description write that landed during the scan is never overwritten (C3,
        C11). Only the shared write operation (``DescriptionWriter``) writes the vector of a changed description.
        The one exception is a legacy description with no vector: it gets one here, and only when *global_embedder*
        has the collection's model (``active_embedding_model``; an unpinned collection uses the default, this
        pipeline's own model), so a wrong-model vector is never written (S88). A vector that exists is never
        replaced, and a failure to embed the legacy description leaves it without one: it never blocks the
        centroid.

        A collection dropped during the scan is left dropped. A model switch (or the restore of one) that ran during the
        scan drops the whole result, as the scanned vectors may be the old model's: the store's ``switch_sequence``
        tells, because a promotion leaves the row's counter and flag at values the check below accepts. When an ingest
        or delete batch landed during the scan
        (the row's ``mutations_since_recompute`` or ``needs_recompute`` moved) the scanned totals may predate it, so
        the row keeps the totals it maintained incrementally, its counter and its flag (the next trigger recomputes
        again) and only the description repair is applied.

        Short-circuit: when force=False, skips the full scan if the meta row already
        has needs_recompute=False and mutations_since_recompute=0.

        force=True bypasses the short-circuit entirely (crash-recovery / reindex path).
        """
        switches_before_scan = self.store.model_switch.switch_sequence(collection)
        existing_meta = await self.store.get_collection_meta(collection, namespace=namespace)

        if not force and (
            existing_meta is not None
            and existing_meta.needs_recompute is False
            and existing_meta.mutations_since_recompute == 0
        ):
            return

        vectors = await self.store.get_all_vectors(collection)
        if not vectors and not (force or existing_meta is not None):
            return

        doc_count = await self.store.count_documents(collection)
        legacy_vector = await self._legacy_description_vector(existing_meta, global_embedder)
        if vectors:
            centroid_sum: list[float] | None = elementwise_sum(vectors)
            chunk_count = len(vectors)
            centroid: list[float] | None = [x / chunk_count for x in centroid_sum]
        else:
            centroid_sum = centroid = None
            chunk_count = 0

        async with self.store.locked_collection_meta(collection, namespace) as locked:
            if locked is None and existing_meta is not None:
                return  # dropped during the scan: a write would re-insert it
            # A switch holds this lock, so one that ran or was running since the read above has moved the number.
            if self.store.model_switch.switch_sequence(collection) != switches_before_scan:
                return
            # Start from the row under the lock (a new collection from the defaults), so every field the recompute
            # does not change survives by construction.
            base = locked or CollectionMeta(
                name=collection,
                namespace=namespace,
                active_embedding_model=global_embedder.model_name,
                schema_version=STORE_SCHEMA_VERSION,
            )
            description_embedding = base.description_embedding
            if (
                description_embedding is None
                and legacy_vector is not None
                and legacy_vector.text == base.description  # still the text it was computed from
                and self._collection_model_is(base, global_embedder)  # and still the model it was computed with
            ):
                description_embedding = legacy_vector.vector
            scanned_at = (
                (existing_meta.mutations_since_recompute, existing_meta.needs_recompute)
                if existing_meta is not None
                else (0, False)
            )
            if (base.mutations_since_recompute, base.needs_recompute) != scanned_at:
                # An ingest or delete batch landed during the scan, so the scanned totals may predate it. The row
                # keeps the totals it maintained incrementally and its counter and flag, which make the next
                # trigger recompute again; only the description repair is applied.
                if description_embedding != base.description_embedding:
                    await self.store.update_collection_meta(
                        replace(base, description_embedding=description_embedding), _locked_by_caller=True
                    )
                return
            meta = replace(
                base,
                centroid=centroid,
                centroid_sum=centroid_sum,
                doc_count=doc_count,
                chunk_count=chunk_count,
                last_indexed=datetime.now(UTC),
                namespace=namespace,
                description_embedding=description_embedding,
                mutations_since_recompute=0,
                needs_recompute=False,
            )
            await self.store.update_collection_meta(meta, _locked_by_caller=True)

    def _collection_model_is(self, row: CollectionMeta, embedder: Embedder) -> bool:
        """Whether *embedder* has the model *row*'s collection searches with (an unpinned one uses the default)."""
        return (row.active_embedding_model or self._global_embedder.model_name) == embedder.model_name

    async def _legacy_description_vector(
        self, row: CollectionMeta | None, embedder: Embedder
    ) -> _LegacyDescriptionVector | None:
        """The vector of a legacy description (text, no vector) from *embedder* when it has the row's model.

        ``None`` when the row has no description, already has a vector, or *embedder* is of another model than the
        collection's: that vector would route with the wrong model, so the description stays vectorless until it
        next changes through the shared write operation (C11). Also ``None``, after one WARNING that names the
        collection and the failure's class only, when the embedding fails or is unusable.
        """
        if (
            row is None
            or not row.description
            or row.description_embedding is not None
            or not self._collection_model_is(row, embedder)
        ):
            return None
        failure: str | None = None
        try:
            async with asyncio.timeout(EMBED_WAIT_SECONDS):  # the import path passes a cold, lazily built embedder
                vector = await embedder.embed_one(row.description)
        except Exception as exc:  # noqa: BLE001 — the repair is optional; it must not block the centroid
            failure = type(exc).__name__
        else:
            if not is_storable_vector(vector):
                failure = "unusable vector"
        if failure is not None:
            logger.warning("Collection %r: legacy description left without a routing vector (%s)", row.name, failure)
            return None
        return _LegacyDescriptionVector(row.description, vector)


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def create_pipeline(
    cfg: SearchConfig,
    embedder_backend: EmbedderBackend | None = None,
    reranker_backend: RerankerBackend | None = None,
) -> SearchPipeline:
    """Build a SearchPipeline from a SearchConfig.

    Does NOT call store.connect() — caller is responsible for connecting.
    """
    # 2026-08-19-030: same construction-time guard `create_app` applies. Without
    # it, non-server callers (e.g. `install/installer.py`) built a pipeline whose
    # every graph ingest would abort pre-persist on the not-importable path.
    from archon_search.graph_extractor import ensure_graph_engine_importable
    from archon_search.language_detector import (
        FASTTEXT_MODEL_FILENAME,
        LanguageDetector,
    )
    from archon_search.paths import get_fasttext_models_dir

    ensure_graph_engine_importable(cfg.graph)

    store = SearchStore(cfg.db_path, config=cfg)
    _embedder_backend: EmbedderBackend = embedder_backend or ModelEmbedder(
        cfg.embedding_model,
        device=cfg.device,
    )
    if cfg.reranker_model:
        _reranker_backend: RerankerBackend = reranker_backend or ModelReranker(
            cfg.reranker_model,
            device=cfg.device,
        )
        reranker: Reranker | None = Reranker(_reranker_backend)
    else:
        reranker = None
    embedder = Embedder(_embedder_backend)
    chunker = DocumentChunker(cfg.chunk_size)
    ast_chunker = ASTChunker(cfg.chunk_size)
    parser = DocumentParser.from_config(cfg.ingest)

    language_detector: LanguageDetector | None = None
    if cfg.multilingual:
        model_path = get_fasttext_models_dir() / FASTTEXT_MODEL_FILENAME
        language_detector = LanguageDetector(model_path)

    graph_extractor = None
    graph_store = None
    graph_expander = None
    defref_extractor = None
    if cfg.graph.enabled:
        from archon_search.defref_extractor import DefRefExtractor
        from archon_search.graph_expander import GraphExpander
        from archon_search.graph_extractor import GraphExtractor
        from archon_search.graph_store import GraphStore as _GraphStore
        graph_store = _GraphStore(cfg.db_path)
        graph_extractor = GraphExtractor(cfg.graph)
        graph_expander = GraphExpander(graph_store, naive_max_expansion_terms=cfg.graph.naive_max_expansion_terms)
        defref_extractor = DefRefExtractor(graph_store)

    return SearchPipeline(
        store=store,
        embedder=embedder,
        reranker=reranker,
        chunker=chunker,
        parser=parser,
        top_k_retrieve=cfg.top_k_retrieve,
        top_k_return=cfg.top_k_return,
        fanout_leg_trim=cfg.fanout_leg_trim,
        fanout_timeout_seconds=cfg.fanout_timeout_seconds,
        language_detector=language_detector,
        language_detection_confidence_threshold=cfg.language_detection_confidence_threshold,
        max_file_mb=cfg.ingest.max_file_mb,
        max_discovered_files=cfg.ingest.max_discovered_files,
        path_policy=ingest_path_policy(cfg),
        graph_extractor=graph_extractor,
        graph_store=graph_store,
        graph_config=cfg.graph,
        graph_expander=graph_expander,
        defref_extractor=defref_extractor,
        ast_chunker=ast_chunker,
    )
