"""Eval runner types and config loaders.

Provides threshold and runtime config dataclasses with their loaders, plus
the trace-executing eval suite runner (Task 3.3).
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from archon_search.pipeline import SearchPipeline

try:
    import tomllib  # Python 3.11+
except ImportError:  # pragma: no cover
    import tomli as tomllib  # type: ignore[no-redef]

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------

_REQUIRED_QUALITY_KEYS = (
    "recall_at_1",
    "recall_at_3",
    "recall_at_5",
    "mrr",
    "ndcg_at_5",
    "ndcg_at_10",
)

# Collections whose queries count toward graph_naive/local/global_recall_at_5.
# Standard "graph" collection queries are excluded — they use stub documents,
# not real multi-hop chains.
_MULTIHOP_COLLECTIONS = frozenset(("multihop-musique", "multihop-2wiki"))


@dataclass
class EvalQualityFloors:
    """Minimum acceptable quality metric thresholds."""

    recall_at_1: float
    recall_at_3: float
    recall_at_5: float
    mrr: float
    ndcg_at_5: float
    ndcg_at_10: float
    routing_accuracy: float | None = None
    routing_mrr_centroid: float | None = None
    routing_mrr_hybrid: float | None = None
    routing_precision_at_1_centroid: float | None = None
    routing_precision_at_1_hybrid: float | None = None
    graph_mrr: float | None = None
    graph_local_mrr: float | None = None
    graph_global_mrr: float | None = None
    graph_naive_recall_at_5: float | None = None
    graph_local_recall_at_5: float | None = None
    graph_global_recall_at_5: float | None = None
    graph_negative_control_recall_at_5: float | None = None
    synonym_bridge_recall_at_5: float | None = None
    code_chunking_recall_at_5: float | None = None
    code_defref_recall_at_5: float | None = None
    graph_ppr_bridge_recall_at_5: float | None = None
    graph_ppr_negative_control_recall_at_5: float | None = None


@dataclass
class EvalLatencyCeilings:
    """Maximum acceptable latency thresholds (None = not gated)."""

    latency_p50_ms: float | None = None
    latency_p95_ms: float | None = None


@dataclass
class EvalThresholds:
    """Combined eval thresholds loaded from thresholds.toml."""

    quality_floors: EvalQualityFloors
    latency_ceilings: EvalLatencyCeilings = field(default_factory=EvalLatencyCeilings)
    max_floor_drop_without_waiver: float = 0.05


@dataclass
class BenchmarkThresholds:
    """Real-model latency benchmark thresholds loaded from live_thresholds.toml."""

    steady_state_p95_ms: float
    cold_load_p90_ms: float  # p90: N=10 nearest-rank gives index 8 = 90th percentile


# ---------------------------------------------------------------------------
# Loaders
# ---------------------------------------------------------------------------

def load_benchmark_thresholds(path: Path) -> BenchmarkThresholds:
    """Parse ``[real_model_search]`` from *path* into :class:`BenchmarkThresholds`.

    Raises :class:`ValueError` if: file absent, TOML invalid, ``[real_model_search]``
    section missing, required keys missing, values not float-coercible, or any
    value ≤ 0.
    """
    if not path.exists():
        raise ValueError(f"Benchmark thresholds file not found: {path}")

    try:
        data = tomllib.loads(path.read_text())
    except Exception as exc:
        raise ValueError(f"Invalid TOML in {path}: {exc}") from exc

    if "real_model_search" not in data:
        raise ValueError(f"[real_model_search] section missing in {path}")

    section = data["real_model_search"]

    _BENCHMARK_KEYS = ("steady_state_p95_ms", "cold_load_p90_ms")
    for key in _BENCHMARK_KEYS:
        if key not in section:
            raise ValueError(f"{key} missing in [real_model_search]")
        val = section[key]
        if not isinstance(val, (int, float)):
            raise ValueError(  # noqa: TRY004 — documented contract: callers/tests catch ValueError for config errors
                f"{key} must be a positive number, got {val!r}"
            )
        if float(val) <= 0:
            raise ValueError(
                f"{key} must be a positive number, got {val}"
            )

    return BenchmarkThresholds(
        steady_state_p95_ms=float(section["steady_state_p95_ms"]),
        cold_load_p90_ms=float(section["cold_load_p90_ms"]),
    )


def load_thresholds(config_path: Path) -> EvalThresholds:
    """Parse *config_path* (a TOML file) into :class:`EvalThresholds`.

    Raises :class:`ValueError` on:
    - Invalid TOML syntax
    - Missing required quality floor keys
    - Wrong type for any quality floor value
    """
    try:
        data = tomllib.loads(config_path.read_text())
    except Exception as exc:
        raise ValueError(f"Invalid TOML in {config_path}: {exc}") from exc

    # --- quality_floors section -----------------------------------------------
    raw_floors = data.get("quality_floors", {})

    for key in _REQUIRED_QUALITY_KEYS:
        if key not in raw_floors:
            raise ValueError(
                f"Missing required key in [quality_floors]: {key!r}"
            )
        if not isinstance(raw_floors[key], (int, float)):
            raise ValueError(  # noqa: TRY004 — documented contract: callers/tests catch ValueError for config errors
                f"[quality_floors].{key} must be a float, got {type(raw_floors[key]).__name__!r}"
            )

    routing_accuracy = raw_floors.get("routing_accuracy")
    if routing_accuracy is not None and not isinstance(routing_accuracy, (int, float)):
        raise ValueError(
            f"[quality_floors].routing_accuracy must be a float, "
            f"got {type(routing_accuracy).__name__!r}"
        )

    _optional_float_fields = (
        "routing_mrr_centroid",
        "routing_mrr_hybrid",
        "routing_precision_at_1_centroid",
        "routing_precision_at_1_hybrid",
        "graph_mrr",
        "graph_local_mrr",
        "graph_global_mrr",
        "graph_naive_recall_at_5",
        "graph_local_recall_at_5",
        "graph_global_recall_at_5",
        "graph_negative_control_recall_at_5",
        "synonym_bridge_recall_at_5",
        "code_chunking_recall_at_5",
        "code_defref_recall_at_5",
        "graph_ppr_bridge_recall_at_5",
        "graph_ppr_negative_control_recall_at_5",
    )
    optional_floats: dict[str, float | None] = {}
    for opt_key in _optional_float_fields:
        val = raw_floors.get(opt_key)
        if val is not None and not isinstance(val, (int, float)):
            raise ValueError(
                f"[quality_floors].{opt_key} must be a float, "
                f"got {type(val).__name__!r}"
            )
        optional_floats[opt_key] = float(val) if val is not None else None

    quality_floors = EvalQualityFloors(
        recall_at_1=float(raw_floors["recall_at_1"]),
        recall_at_3=float(raw_floors["recall_at_3"]),
        recall_at_5=float(raw_floors["recall_at_5"]),
        mrr=float(raw_floors["mrr"]),
        ndcg_at_5=float(raw_floors["ndcg_at_5"]),
        ndcg_at_10=float(raw_floors["ndcg_at_10"]),
        routing_accuracy=float(routing_accuracy) if routing_accuracy is not None else None,
        routing_mrr_centroid=optional_floats["routing_mrr_centroid"],
        routing_mrr_hybrid=optional_floats["routing_mrr_hybrid"],
        routing_precision_at_1_centroid=optional_floats["routing_precision_at_1_centroid"],
        routing_precision_at_1_hybrid=optional_floats["routing_precision_at_1_hybrid"],
        graph_mrr=optional_floats["graph_mrr"],
        graph_local_mrr=optional_floats["graph_local_mrr"],
        graph_global_mrr=optional_floats["graph_global_mrr"],
        graph_naive_recall_at_5=optional_floats["graph_naive_recall_at_5"],
        graph_local_recall_at_5=optional_floats["graph_local_recall_at_5"],
        graph_global_recall_at_5=optional_floats["graph_global_recall_at_5"],
        graph_negative_control_recall_at_5=optional_floats["graph_negative_control_recall_at_5"],
        synonym_bridge_recall_at_5=optional_floats["synonym_bridge_recall_at_5"],
        code_chunking_recall_at_5=optional_floats["code_chunking_recall_at_5"],
        code_defref_recall_at_5=optional_floats["code_defref_recall_at_5"],
        graph_ppr_bridge_recall_at_5=optional_floats["graph_ppr_bridge_recall_at_5"],
        graph_ppr_negative_control_recall_at_5=optional_floats["graph_ppr_negative_control_recall_at_5"],
    )

    # --- latency_ceilings section (optional) ----------------------------------
    raw_latency = data.get("latency_ceilings", {})
    latency_ceilings = EvalLatencyCeilings(
        latency_p50_ms=float(raw_latency["latency_p50_ms"]) if "latency_p50_ms" in raw_latency else None,
        latency_p95_ms=float(raw_latency["latency_p95_ms"]) if "latency_p95_ms" in raw_latency else None,
    )

    # --- policy section -------------------------------------------------------
    raw_policy = data.get("policy", {})
    max_floor_drop = float(raw_policy.get("max_floor_drop_without_waiver", 0.05))

    return EvalThresholds(
        quality_floors=quality_floors,
        latency_ceilings=latency_ceilings,
        max_floor_drop_without_waiver=max_floor_drop,
    )


# ---------------------------------------------------------------------------
# EvalRuntimeConfig
# ---------------------------------------------------------------------------

_METRIC_K = 10  # nDCG@10 requires at least this depth


@dataclass
class EvalRuntimeConfig:
    """Eval runtime settings loaded from runtime.toml."""

    candidate_depth: int
    return_depth: int
    metric_depth: int
    routing_contract_enabled: bool


def load_runtime_config(config_path: Path) -> EvalRuntimeConfig:
    """Parse *config_path* (a TOML file) into :class:`EvalRuntimeConfig`.

    Raises :class:`ValueError` on:
    - Invalid TOML syntax
    - Missing [search] section
    - Wrong type for any depth field
    - Constraint violations (metric_depth >= 10, return_depth >= metric_depth,
      candidate_depth > return_depth)
    """
    try:
        data = tomllib.loads(config_path.read_text())
    except Exception as exc:
        raise ValueError(f"Invalid TOML in {config_path}: {exc}") from exc

    if "search" not in data:
        raise ValueError("Missing required [search] section in runtime config")

    raw_search = data["search"]

    for key in ("candidate_depth", "return_depth", "metric_depth"):
        if key not in raw_search:
            raise ValueError(f"Missing required key in [search]: {key!r}")
        if not isinstance(raw_search[key], int):
            raise ValueError(  # noqa: TRY004 — documented contract: callers/tests catch ValueError for config errors
                f"[search].{key} must be an integer, got {type(raw_search[key]).__name__!r}"
            )

    candidate_depth: int = raw_search["candidate_depth"]
    return_depth: int = raw_search["return_depth"]
    metric_depth: int = raw_search["metric_depth"]

    if metric_depth < _METRIC_K:
        raise ValueError(
            f"metric_depth must be >= {_METRIC_K} (required for nDCG@10), got {metric_depth}"
        )
    if return_depth < metric_depth:
        raise ValueError(
            f"return_depth ({return_depth}) must be >= metric_depth ({metric_depth})"
        )
    if candidate_depth <= return_depth:
        raise ValueError(
            f"candidate_depth ({candidate_depth}) must be > return_depth ({return_depth})"
        )

    raw_routing = data.get("routing", {})
    routing_contract_enabled: bool = bool(raw_routing.get("contract_enabled", False))

    return EvalRuntimeConfig(
        candidate_depth=candidate_depth,
        return_depth=return_depth,
        metric_depth=metric_depth,
        routing_contract_enabled=routing_contract_enabled,
    )


def validate_routing_contract(
    runtime_cfg: EvalRuntimeConfig,
    thresholds: EvalThresholds,
) -> None:
    """Validate that routing_accuracy threshold is set when routing contract is enabled.

    Raises :class:`ValueError` if ``runtime_cfg.routing_contract_enabled`` is True
    but ``thresholds.quality_floors.routing_accuracy`` is None.
    """
    if runtime_cfg.routing_contract_enabled and thresholds.quality_floors.routing_accuracy is None:
        raise ValueError(
            "routing_contract_enabled=True requires a numeric routing_accuracy floor "
            "in thresholds config, but routing_accuracy is None"
        )


# ---------------------------------------------------------------------------
# Task 3.3 — run_eval_suite / measure_eval_suite + EvalReport + EvalBaseline + load_baseline
# ---------------------------------------------------------------------------


from archon_search.eval._hashing import (
    compute_eval_hash,
    compute_runtime_config_hash,
    compute_thresholds_hash,
)
from archon_search.eval._tracing import collect_search_trace
from archon_search.eval.fixtures import (
    EvalCorpus,
    EvalQuery,
    build_doc_collection_map,
    load_eval_corpus,
)
from archon_search.eval.types import EvalMetrics, EvalSearchResult, QueryEvalTrace


@dataclass
class EvalBaseline:
    """Machine-readable baseline metadata loaded from a baseline.json file.

    Attributes:
        eval_hash: Stable hash identifying the eval run that produced this baseline.
        metrics: Mapping of metric name → numeric value (or None for absent metrics).
        runtime_config_hash: Hash of the runtime config used to produce the baseline.
        command: The CLI command (or invocation string) that produced this
            baseline — recorded so reviewers can reproduce it.
        thresholds_hash: Hash of the thresholds at acceptance time, or ``None`` for
            a calibration-only baseline (recorded before thresholds existed).
        waiver_ids: Mapping of metric name → waiver identifier for floors waived
            at the time the baseline was accepted. Empty by default.
    """

    eval_hash: str
    metrics: dict[str, float | None]
    runtime_config_hash: str
    command: str
    thresholds_hash: str | None = None
    waiver_ids: dict[str, str] = field(default_factory=dict)
    embedding_model_id: str | None = None
    embedding_model_version: str | None = None
    reranker_model_id: str | None = None
    reranker_model_version: str | None = None
    archon_search_version: str | None = None
    captured_at: str | None = None


_BASELINE_REQUIRED_FIELDS = ("eval_hash", "metrics", "runtime_config_hash", "command")
_BASELINE_MODEL_VERSION_FIELDS = (
    "embedding_model_id",
    "embedding_model_version",
    "reranker_model_id",
    "reranker_model_version",
    "archon_search_version",
    "captured_at",
)


def load_baseline(path: Path) -> EvalBaseline:
    """Parse *path* (a JSON file) into :class:`EvalBaseline`.

    Raises :class:`ValueError` on malformed JSON, missing required fields,
    or wrong field types.
    """
    try:
        raw = json.loads(Path(path).read_text())
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {path}: {exc}") from exc
    except OSError as exc:  # pragma: no cover — defensive
        raise ValueError(f"Cannot read baseline file {path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ValueError(f"Baseline must be a JSON object, got {type(raw).__name__}")  # noqa: TRY004 — documented contract: ValueError on malformed baseline

    for key in _BASELINE_REQUIRED_FIELDS:
        if key not in raw:
            raise ValueError(f"Baseline missing required field {key!r}")

    if not isinstance(raw["eval_hash"], str):
        raise ValueError("Baseline field 'eval_hash' must be a string")  # noqa: TRY004 — documented contract: ValueError on malformed baseline
    if not isinstance(raw["runtime_config_hash"], str):
        raise ValueError("Baseline field 'runtime_config_hash' must be a string")  # noqa: TRY004 — documented contract: ValueError on malformed baseline
    if not isinstance(raw["command"], str):
        raise ValueError("Baseline field 'command' must be a string")  # noqa: TRY004 — documented contract: ValueError on malformed baseline
    if not isinstance(raw["metrics"], dict):
        raise ValueError(  # noqa: TRY004 — documented contract: ValueError on malformed baseline
            f"Baseline field 'metrics' must be an object, got {type(raw['metrics']).__name__}"
        )

    thresholds_hash = raw.get("thresholds_hash")
    if thresholds_hash is not None and not isinstance(thresholds_hash, str):
        raise ValueError("Baseline field 'thresholds_hash' must be a string or null")

    raw_waivers = raw.get("waiver_ids", {})
    if not isinstance(raw_waivers, dict):
        raise ValueError(  # noqa: TRY004 — documented contract: ValueError on malformed baseline
            f"Baseline field 'waiver_ids' must be an object, got {type(raw_waivers).__name__}"
        )
    waiver_ids: dict[str, str] = {}
    for k, v in raw_waivers.items():
        if not isinstance(k, str) or not isinstance(v, str):
            raise ValueError(  # noqa: TRY004 — documented contract: ValueError on malformed baseline
                "Baseline field 'waiver_ids' must map string keys to string values"
            )
        waiver_ids[k] = v

    metrics: dict[str, float | None] = {}
    for k, v in raw["metrics"].items():
        if v is None:
            metrics[k] = None
        elif isinstance(v, (int, float)):
            metrics[k] = float(v)
        else:
            raise ValueError(
                f"Baseline metric {k!r} must be a number or null, got {type(v).__name__}"
            )

    model_version_kwargs: dict[str, str | None] = {}
    for fld in _BASELINE_MODEL_VERSION_FIELDS:
        val = raw.get(fld)
        if val is not None and not isinstance(val, str):
            raise ValueError(f"Baseline field {fld!r} must be a string or null")
        model_version_kwargs[fld] = val

    return EvalBaseline(
        eval_hash=raw["eval_hash"],
        metrics=metrics,
        runtime_config_hash=raw["runtime_config_hash"],
        command=raw["command"],
        thresholds_hash=thresholds_hash,
        waiver_ids=waiver_ids,
        **model_version_kwargs,
    )


@dataclass
class EvalReport:
    """Full in-memory eval report of one ``measure_eval_suite`` run; ``run_eval_suite`` / ``attach_gates`` add the gates."""

    metrics: EvalMetrics
    traces: list[QueryEvalTrace]
    corpus_root: Path
    runtime_config: EvalRuntimeConfig
    thresholds: EvalThresholds | None
    baseline: EvalBaseline | None
    notes: list[str] = field(default_factory=list)
    routing_disabled_queries: int = 0
    routing_bypassed_queries: int = 0
    query_count: int = 0
    document_count: int = 0
    generated_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    # Hashes of the current inputs used to produce this report, compared against
    # ``baseline`` in ``assert_thresholds`` to detect stale baselines. The eval and
    # runtime-config hashes come from ``measure_eval_suite``, the thresholds hash
    # from ``run_eval_suite`` / ``attach_gates``.
    current_eval_hash: str | None = None
    current_runtime_config_hash: str | None = None
    current_thresholds_hash: str | None = None


# ---------------------------------------------------------------------------
# Internal helpers for measure_eval_suite
# ---------------------------------------------------------------------------


def _resolve_corpus_relative_path(source_path: str, corpus_root: Path) -> str:
    """Resolve *source_path* to a path relative to the corpus/ subdirectory.

    Mirrors the normalization in ``_map_result`` so both regular and
    graph-mode result mapping use the same path convention.
    """
    corpus_dir = (corpus_root / "corpus").resolve()
    try:
        return str(Path(source_path).resolve().relative_to(corpus_dir))
    except ValueError:
        return source_path


def _map_result(
    raw: EvalSearchResult,
    path_to_fixture: dict[str, tuple[str, str]],
    corpus_root: Path,
) -> EvalSearchResult:
    """Replace runtime path-derived doc_id with the stable fixture doc_id.

    Raises ValueError if the result's source_path cannot be mapped.
    """
    # source_path is the absolute path used at ingest time.  Convert back to
    # a corpus-relative path (the key used by path_to_fixture) — relative to
    # the ``corpus/`` subdirectory, which is what build_doc_collection_map uses.
    rel = _resolve_corpus_relative_path(raw.source_path, corpus_root)

    entry = path_to_fixture.get(rel)
    if entry is None:
        available = sorted(path_to_fixture.keys())
        raise ValueError(
            f"unmapped source_path: cannot map {raw.source_path!r} (relative={rel!r}) "
            f"to any fixture doc_id. Available fixture paths: {available}"
        )
    fixture_doc_id, _ = entry
    return EvalSearchResult(
        doc_id=fixture_doc_id,
        runtime_doc_id=raw.runtime_doc_id,
        chunk_id=raw.chunk_id,
        text=raw.text,
        source_path=raw.source_path,
        collection=raw.collection,
        score_breakdown=raw.score_breakdown,
    )


def _unique_doc_count(results: list[EvalSearchResult]) -> int:
    return len({r.doc_id for r in results})


def _per_collection_unique_doc_counts(corpus: EvalCorpus) -> dict[str, int]:
    counts: dict[str, int] = {}
    for d in corpus.documents:
        counts[d.collection] = counts.get(d.collection, 0) + 1
    return counts


def _gold_collections_for(query_id: str, corpus: EvalCorpus) -> set[str]:
    doc_col = {d.doc_id: d.collection for d in corpus.documents}
    return {
        doc_col[lbl.doc_id]
        for lbl in corpus.labels
        if lbl.query_id == query_id and lbl.grade > 0 and lbl.doc_id in doc_col
    }


def _validate_queries(corpus: EvalCorpus, runtime_cfg: EvalRuntimeConfig) -> None:
    """Defensive check beyond the loader: reject retrieval queries with collection=None."""
    for q in corpus.queries:
        if q.metric_scope == "retrieval" and q.collection is None:
            raise ValueError(
                f"retrieval query {q.query_id!r} has collection=None — "
                "retrieval queries must specify an explicit collection"
            )
        if q.metric_scope == "routing" and not runtime_cfg.routing_contract_enabled:
            # routing-scope query with routing disabled is allowed; just emits a note.
            pass


@contextlib.contextmanager
def _db_path_context(
    lancedb_root: Path | None,
) -> Iterator[Path]:
    """Context manager for database path (temporary or supplied).

    Args:
        lancedb_root: Optional supplied root. If None, creates a temporary directory.

    Yields:
        Path to the lancedb subdirectory.
    """
    if lancedb_root is not None:
        # Use supplied path directly; caller is responsible for cleanup
        db_path = lancedb_root / "lancedb"
        yield db_path
    else:
        # Create temporary directory; context manager handles cleanup
        with tempfile.TemporaryDirectory(prefix="archon-search-eval-") as tmpdir:
            db_path = Path(tmpdir) / "lancedb"
            yield db_path


async def _build_pipeline_with_eval_backends(
    db_path: Path,
    *,
    backend: Literal["deterministic", "live"] = "deterministic",
    embedding_model_name: str = "BAAI/bge-small-en-v1.5",
    reranker_model_name: str = "Xenova/ms-marco-MiniLM-L-6-v2",
    community_backend_map: dict | None = None,
    lancedb_root: Path | None = None,
):
    from archon_search.chunker import DocumentChunker
    from archon_search.embedder import Embedder
    from archon_search.parser import DocumentParser
    from archon_search.pipeline import SearchPipeline
    from archon_search.reranker import Reranker
    from archon_search.store import SearchStore

    if backend == "live" and os.environ.get("ARCHON_SEARCH_EVAL_BACKENDS") == "1":
        raise RuntimeError(
            "live backend invoked while ARCHON_SEARCH_EVAL_BACKENDS=1 is set"
            " — deterministic fixture is active"
        )

    store = SearchStore(db_path)
    await store.connect()
    await store._run_startup_migrations()

    graph_expander = None
    if backend == "live":
        from archon_search.embedder import ModelEmbedder
        from archon_search.reranker import ModelReranker

        embedder = Embedder(ModelEmbedder(model_name=embedding_model_name))
        reranker = Reranker(ModelReranker(model_name=reranker_model_name))
    elif backend == "deterministic":
        from archon_search.eval.backends import (
            EVAL_GRAPH_ENTITY_MAP,
            CommunityStoreStub,
            DispatchingCommunityStore,
            EvalEmbedderBackend,
            EvalRerankerBackend,
            RealGraphExpander,
            StubGraphExpander,
        )

        embedder = Embedder(EvalEmbedderBackend())
        reranker = Reranker(EvalRerankerBackend())

        # Use provided community_backend_map or default to stub-only
        if community_backend_map is not None:
            # Dispatcher wraps per-collection backends
            community_backend = DispatchingCommunityStore(community_backend_map)
            # Use RealGraphExpander backed by the real GraphStore for multihop
            # collections so naive-mode entity expansion reads real graph nodes.
            # The first backend value carries the shared GraphStore instance.
            _real_gs = next(iter(community_backend_map.values()))._graph_store
            graph_expander = RealGraphExpander(_real_gs)
        else:
            # Legacy mode: use stub for all
            community_backend = CommunityStoreStub()
            graph_expander = StubGraphExpander(EVAL_GRAPH_ENTITY_MAP)
    else:
        raise ValueError(f"unknown backend: {backend!r}")

    chunker = DocumentChunker(chunk_size=256)
    parser = DocumentParser()
    # E2g BE-3: DefRefExtractor / calibrated ASTChunker intentionally NOT wired
    # onto THIS shared pipeline — every non-code-lane eval collection
    # (hotpotqa/multihop/synonym-bridge/graph, and the pre-existing `code`
    # collection used by q-code-01..11's plain retrieval-quality gates) is
    # ingested through this same instance, and both ASTChunker's chunk_size
    # and DefRefExtractor's extraction are pipeline-wide, not collection-scoped
    # (pipeline.py's `suffix in CODE_EXTENSIONS`/`DEFREF_SUPPORTED_EXTENSIONS`
    # gates are file-extension-only). Wiring the BE-10-calibrated
    # ASTChunker(chunk_size=65) here regressed the pre-existing `code`
    # collection's recall (confirmed empirically: q-code-04 dropped below the
    # under-depth diagnostic). BE-10 (the code-lane eval gate) therefore routes
    # code-chunking/code-defref through a SEPARATE real pipeline
    # (`_build_code_lane_ingest_pipeline`, invoked from `_ingest_corpus` when
    # `lancedb_root` is supplied) sharing the same on-disk LanceDB path, so the
    # real feature is exercised for exactly those two collections without
    # perturbing any other collection's chunking or graph behavior.
    # (`_build_code_lane_pipeline` is a SIBLING helper used only by
    # tests/eval/test_code_lane_eval_gate.py's A/B non-vacuity unit tests —
    # it is never called from this module's ingest path.)
    pipeline = SearchPipeline(
        store=store,
        embedder=embedder,
        reranker=reranker,
        chunker=chunker,
        parser=parser,
        top_k_retrieve=10,
        top_k_return=10,
        graph_expander=graph_expander,
        graph_store=community_backend if backend == "deterministic" else None,
    )
    return pipeline


async def _build_code_lane_pipeline(
    db_path: Path,
    *,
    chunking_mode: Literal["ast", "fixed_window"] = "ast",
    defref_enabled: bool = False,
    chunk_size: int = 65,
    external_graph_store=None,
):
    """Build a pipeline for the BE-10 code-lane collections (A/B gates and the gated ingest path).

    Unlike :func:`_build_pipeline_with_eval_backends` (whose deterministic
    community-backend stub cannot support DefRefExtractor — see the comment
    on that function), this helper constructs a REAL
    :class:`~archon_search.graph_store.GraphStore` and
    :class:`~archon_search.config.GraphConfig` when ``defref_enabled=True``, so
    the def/ref eval gate exercises the actual code-symbol calls/inherits
    graph, not a stub.

    This single builder serves two callers (C2-4: previously duplicated ~90%
    of this logic across two near-identical functions):

    - ``tests/eval/test_code_lane_eval_gate.py``'s A/B non-vacuity unit tests
      call it directly with ``external_graph_store=None`` — each arm gets its
      own isolated ``GraphStore`` (or none, for the co-occurrence-free
      control), created and owned by this function.
    - ``_build_code_lane_ingest_pipeline`` (the gated production path invoked
      from ``_ingest_corpus``) calls it with ``chunking_mode="ast"``,
      ``defref_enabled=True``, and ``external_graph_store=`` the caller's
      already-connected ``GraphStore``, so DefRefExtractor's writes land in
      the SAME graph tables the main pipeline's ``RealGraphExpander``/
      community backend reads from at query time — this function does not
      construct or own that store.

    Args:
        db_path: LanceDB path for the ``SearchStore`` (and, when
            ``defref_enabled`` and ``external_graph_store`` is ``None``, the
            same path is reused for a freshly-constructed ``GraphStore`` —
            both open the same on-disk LanceDB directory).
        chunking_mode: ``"ast"`` (default) uses the real
            :class:`~archon_search.chunker.ASTChunker`; ``"fixed_window"``
            forces plain Chonkie fixed-window chunking via
            :class:`~archon_search.eval.backends._FixedWindowChunkerAdapter`
            — the control arm for the chunking non-vacuity gate.
        chunk_size: Token/word budget passed to both chunkers. Default
            ``65`` is calibrated against the process-local chunking
            mini-fixture in ``tests/eval/test_code_lane_eval_gate.py``
            (``_TARGET_DOC_SOURCE``) — at this size plain fixed-window
            chunking's rolling window lands mid-function inside
            ``process_refund``, splitting its docstring's query terms
            ("refund", "settlement") from its code-body query terms
            ("reconciliation", "ledger", "quorum", "chargeback") badly enough
            that ``order_pipeline.py`` drops out of the eval embedder's
            top-5, while the AST chunker's scope-aligned boundaries keep the
            whole function (and both term groups) intact in one chunk,
            keeping the document in the top-5. Empirically verified stable
            for chunk_size in [60, 70]; values above ~72 or below ~58 either
            invert the split direction or make neither arm discriminate
            (both retrieve or both miss). The gated production path
            (``_build_code_lane_ingest_pipeline``) always uses this default.
        defref_enabled: When ``True``, wires a real ``GraphStore`` +
            ``GraphConfig(enabled=True)`` + ``DefRefExtractor`` +
            ``RealGraphExpander`` so ``graph_mode="naive"`` queries expand via
            real ``calls``/``imports``/``defines``/``inherits`` edges. When
            ``False`` (default), no graph store is wired at all — the
            control arm for the def/ref non-vacuity gate (co-occurrence-free:
            no graph edges of any kind, not even entity co-occurrence).
        external_graph_store: When not ``None``, this already-connected
            ``GraphStore`` is used instead of constructing a new one — the
            caller owns its lifecycle (connect/disconnect). Only meaningful
            when ``defref_enabled=True``; ignored otherwise. When ``None``
            (default) and ``defref_enabled=True``, a fresh ``GraphStore`` is
            constructed and connected against *db_path*, owned by this
            function's caller via the returned tuple.

    Returns:
        A tuple of ``(pipeline, graph_store)``. ``graph_store`` is ``None``
        when ``defref_enabled=False``. When ``external_graph_store`` was
        supplied, ``graph_store`` echoes it back (the caller already owns
        its lifecycle — do not call ``disconnect()`` on it via this return
        value in that case). Otherwise the caller is responsible for calling
        ``graph_store.disconnect()`` when non-``None``.
    """
    from archon_search.chunker import ASTChunker, DocumentChunker
    from archon_search.embedder import Embedder
    from archon_search.eval.backends import (
        EvalEmbedderBackend,
        EvalRerankerBackend,
        RealGraphExpander,
        _FixedWindowChunkerAdapter,
    )
    from archon_search.parser import DocumentParser
    from archon_search.pipeline import SearchPipeline
    from archon_search.reranker import Reranker
    from archon_search.store import SearchStore

    store = SearchStore(db_path)
    await store.connect()
    await store._run_startup_migrations()

    embedder = Embedder(EvalEmbedderBackend())
    reranker = Reranker(EvalRerankerBackend())
    chunker = DocumentChunker(chunk_size=chunk_size)
    ast_chunker = (
        ASTChunker(chunk_size=chunk_size)
        if chunking_mode == "ast"
        else _FixedWindowChunkerAdapter(chunk_size)
    )
    parser = DocumentParser()

    graph_store = None
    graph_config = None
    defref_extractor = None
    graph_expander = None
    if defref_enabled:
        from archon_search.config import GraphConfig
        from archon_search.defref_extractor import DefRefExtractor
        from archon_search.graph_store import GraphStore

        if external_graph_store is not None:
            graph_store = external_graph_store
        else:
            graph_store = GraphStore(db_path=str(db_path))
            await graph_store.connect()
        graph_config = GraphConfig(enabled=True)
        defref_extractor = DefRefExtractor(graph_store=graph_store)
        graph_expander = RealGraphExpander(graph_store)

    pipeline = SearchPipeline(
        store=store,
        embedder=embedder,
        reranker=reranker,
        chunker=chunker,
        parser=parser,
        top_k_retrieve=10,
        top_k_return=10,
        ast_chunker=ast_chunker,
        graph_store=graph_store,
        graph_config=graph_config,
        defref_extractor=defref_extractor,
        graph_expander=graph_expander,
    )
    return pipeline, graph_store


async def _build_code_lane_ingest_pipeline(db_path: Path, graph_store) -> SearchPipeline:  # type: ignore[name-defined]
    """Build the real code-lane ingest pipeline for use FROM WITHIN ``measure_eval_suite``.

    Delegates to :func:`_build_code_lane_pipeline` (C2-4: single source of
    truth for the calibrated ``chunk_size=65`` and pipeline-construction
    logic) with ``chunking_mode="ast"``, ``defref_enabled=True``, and
    ``external_graph_store=graph_store`` — *db_path* is a plain
    ``SearchStore`` path (no ``/lancedb`` suffix — the caller's
    ``pipeline.store._db_path`` already points at the LanceDB dir) and
    *graph_store* is the caller's already-connected ``GraphStore`` (the same
    ``RealCommunityEvalBackend``-backed store used for the multihop community
    lookups), so DefRefExtractor's writes land in the SAME graph tables that
    the main pipeline's ``RealGraphExpander``/community backend reads from at
    query time. This is the gated production path, not an A/B control arm
    (those are exercised directly via :func:`_build_code_lane_pipeline` by
    ``tests/eval/test_code_lane_eval_gate.py``'s non-vacuity unit tests).
    """
    pipeline, _ = await _build_code_lane_pipeline(
        db_path,
        chunking_mode="ast",
        defref_enabled=True,
        chunk_size=65,
        external_graph_store=graph_store,
    )
    return pipeline


async def _ingest_corpus(
    pipeline,
    corpus_root: Path,
    corpus: EvalCorpus,
    *,
    code_lane_graph_store=None,
) -> None:
    """Ingest all corpus documents grouped by collection.

    Args:
        pipeline: The shared eval pipeline (stub/default chunker) used for
            every collection EXCEPT the BE-10 code-lane collections.
        code_lane_graph_store: When not ``None`` (i.e. ``lancedb_root`` is
            active in ``measure_eval_suite``), ``code-chunking``/``code-defref``
            are ingested through a SEPARATE real pipeline
            (``_build_code_lane_ingest_pipeline``, real ``ASTChunker`` at the
            calibrated ``chunk_size=65`` + real ``DefRefExtractor`` wired to
            this ``GraphStore``) instead of ``pipeline``, so the real feature
            is exercised for exactly those two collections without changing
            chunking/graph behavior for every other collection sharing
            ``pipeline`` (see the BE-10 comment on
            ``_build_pipeline_with_eval_backends``). ``None`` (the default)
            ingests them through ``pipeline`` like every other collection —
            i.e. the stub/no-real-feature path.
    """
    by_collection: dict[str, list[Path]] = {}
    for d in corpus.documents:
        by_collection.setdefault(d.collection, []).append(
            (corpus_root / "corpus" / d.relative_path).resolve()
        )
    corpus_dir = (corpus_root / "corpus").resolve()

    code_lane_pipeline = None
    if code_lane_graph_store is not None and any(
        col in by_collection for col in _CODE_LANE_EVAL_COLLECTIONS
    ):
        code_lane_pipeline = await _build_code_lane_ingest_pipeline(
            pipeline.store._db_path, code_lane_graph_store
        )
        # DefRefExtractor's cross-file resolution (find_nodes_by_name) queries
        # the nodes table unconditionally, with no missing-table guard — it
        # raises ValueError on the very first ingested file in a fresh
        # LanceDB dir, which pipeline.ingest_file swallows (WARNING, per the
        # never-propagate contract) but silently drops that first file's
        # def/ref edges. Pre-create the table (mirrors
        # build_communities_for_eval's ensure_graph_tables calls for the
        # multihop/synonym-bridge collections) so every code-lane document,
        # including the first, is extracted successfully. The chunk table comes
        # first: creating a collection drops the graph tables its name holds.
        embedder = code_lane_pipeline._global_embedder
        await embedder.embed([""])  # initialises embedding_dim
        for _col in _CODE_LANE_EVAL_COLLECTIONS:
            if _col in by_collection:
                await code_lane_pipeline.store.ensure_collection(_col, embedder.embedding_dim, namespace="default")
                await code_lane_graph_store.ensure_graph_tables(_col, ns="default")

    try:
        for collection, paths in by_collection.items():
            active_pipeline = (
                code_lane_pipeline
                if code_lane_pipeline is not None and collection in _CODE_LANE_EVAL_COLLECTIONS
                else pipeline
            )
            for p in paths:
                result = await active_pipeline.ingest_file(
                    p, collection, rebuild_fts=False,
                    embedder=active_pipeline._global_embedder, collection_root=corpus_dir,
                )
                if result.status != "ok":
                    raise RuntimeError(
                        f"failed to ingest {p}: {result.error}"
                    )
            await pipeline.store.rebuild_fts_index(collection)
            # `ingest_file` does not persist a CollectionMeta (centroid, model). The
            # router needs that meta to rank — recompute it once per collection
            # after all files are ingested.
            await pipeline.recompute_collection_meta(collection, pipeline._global_embedder)
    finally:
        if code_lane_pipeline is not None:
            await code_lane_pipeline.store.disconnect()


async def _run_router_for_query(
    pipeline,
    query_text: str,
    collection_metas,
    *,
    strategy: str = "centroid",
    description_weight: float = 0.3,
) -> list[str]:
    """Rank collections via centroid similarity and return the full ranked order.

    Args:
        pipeline: The active :class:`SearchPipeline` instance.
        query_text: The query string to route.
        collection_metas: All ingested :class:`CollectionMeta` objects.
        strategy: Routing strategy name — passed to :class:`MultiCollectionRouter`.
            ``"centroid"`` (default) uses centroid cosine only; ``"hybrid"``
            blends centroid and description_embedding scores.
        description_weight: Blend weight for description-embedding cosine in
            hybrid routing — passed to the router constructor.

    Returns:
        Full score-ordered list of collection names.  With
        ``shortlist_size=len(collections)`` and ``confidence_threshold=0.0``
        the router never truncates, so this is the complete ranking —
        not just a shortlist.  ``routing_accuracy`` reads this as a set
        (same behaviour as before); ``routing_mrr_*`` / P@1 read the positional order.
    """
    from archon_search.router import MultiCollectionRouter

    # Eval-time router divergence from production `/route` semantics:
    # we set confidence_threshold=0.0 and shortlist_size=len(collections) so the
    # router never filters or truncates candidates. This isolates the routing
    # signal from production threshold tuning, which is owned by the live search
    # service and not part of the offline contract.
    router = MultiCollectionRouter(
        embedder=pipeline._global_embedder,
        shortlist_size=max(1, len(collection_metas)),
        confidence_threshold=0.0,  # accept any non-zero similarity
        embedding_model=pipeline._global_embedder.model_name,
        initial_metadata=list(collection_metas),
        strategy=strategy,
        description_weight=description_weight,
    )
    shortlist = await router.select(query_text)
    return [m.name for m in shortlist]


_MULTIHOP_EVAL_COLLECTIONS = ("multihop-musique", "multihop-2wiki", "hotpotqa")
# Collections that require Leiden community detection (local/global graph modes).
# hotpotqa uses naive mode only and has no pre-built graph nodes — excluded.
_COMMUNITY_EVAL_COLLECTIONS = ("multihop-musique", "multihop-2wiki")
# BE-10: code-lane collections routed to the real GraphStore (via
# RealCommunityEvalBackend + DispatchingCommunityStore) so DefRefExtractor's
# writes and naive-mode graph expansion both hit the same real backend, not
# the CommunityStoreStub/EVAL_GRAPH_ENTITY_MAP fallback. See
# _build_pipeline_with_eval_backends for the AST chunker / DefRefExtractor
# wiring these collections require.
_CODE_LANE_EVAL_COLLECTIONS = ("code-chunking", "code-defref")
# Deterministic Leiden seed used by both the eval fixture and measure_eval_suite.
_EVAL_LEIDEN_SEED: int = 42


@dataclass(frozen=True)
class _Gates:
    """What a measured report is checked against: the thresholds, the baseline and the hash of the thresholds file."""

    thresholds: EvalThresholds | None
    baseline: EvalBaseline | None
    thresholds_hash: str | None


def _load_gates(
    runtime_cfg: EvalRuntimeConfig, thresholds_path: Path | None, baseline_path: Path | None
) -> _Gates:
    thresholds: EvalThresholds | None = None
    thresholds_hash: str | None = None
    if thresholds_path is not None:
        thresholds = load_thresholds(Path(thresholds_path))
        validate_routing_contract(runtime_cfg, thresholds)
        thresholds_hash = compute_thresholds_hash(Path(thresholds_path))
    baseline = load_baseline(Path(baseline_path)) if baseline_path is not None else None
    return _Gates(thresholds=thresholds, baseline=baseline, thresholds_hash=thresholds_hash)


def _with_gates(report: EvalReport, gates: _Gates) -> EvalReport:
    # ``assert_thresholds`` appends to ``notes``: the copy gets its own list, so *report* stays as it was.
    return replace(
        report,
        thresholds=gates.thresholds,
        baseline=gates.baseline,
        current_thresholds_hash=gates.thresholds_hash,
        notes=list(report.notes),
    )


async def run_eval_suite(
    corpus_root: Path,
    runtime_config_path: Path,
    thresholds_path: Path | None = None,
    baseline_path: Path | None = None,
    *,
    backend: Literal["deterministic", "live"] = "deterministic",
    lancedb_root: Path | None = None,
) -> EvalReport:
    """Measure the eval suite over the corpus and attach the thresholds and the baseline to the report.

    Args:
        corpus_root: Root directory containing eval fixtures (corpus/, documents.jsonl, etc.)
        runtime_config_path: Path to eval runtime config TOML
        thresholds_path: Optional path to thresholds.toml for gated eval
        baseline_path: Optional path to baseline.json for staleness checks
        backend: Eval backend type ("deterministic" or "live")
        lancedb_root: see :func:`measure_eval_suite`

    The thresholds and the baseline are loaded, and the routing contract checked, before the measurement starts, so a
    bad file fails before the corpus is ingested.
    """
    runtime_cfg = load_runtime_config(Path(runtime_config_path))
    gates = _load_gates(runtime_cfg, thresholds_path, baseline_path)
    report = await _measure(corpus_root, runtime_config_path, runtime_cfg, backend=backend, lancedb_root=lancedb_root)
    return _with_gates(report, gates)


def attach_gates(
    report: EvalReport, thresholds_path: Path | None = None, baseline_path: Path | None = None
) -> EvalReport:
    """A copy of the measured *report* carrying the thresholds and the baseline, as :func:`run_eval_suite` returns it.

    *report* is left unchanged, so one measurement can be checked against several thresholds and baselines.
    """
    return _with_gates(report, _load_gates(report.runtime_config, thresholds_path, baseline_path))


async def measure_eval_suite(
    corpus_root: Path,
    runtime_config_path: Path,
    *,
    backend: Literal["deterministic", "live"] = "deterministic",
    lancedb_root: Path | None = None,
) -> EvalReport:
    """Execute the trace-enabled eval suite over the corpus; the report carries no thresholds and no baseline.

    Args:
        corpus_root: Root directory containing eval fixtures (corpus/, documents.jsonl, etc.)
        runtime_config_path: Path to eval runtime config TOML
        backend: Eval backend type ("deterministic" or "live")
        lancedb_root: Optional LanceDB root path. When supplied, uses this path
            instead of creating a temporary directory. Allows sharing a pre-built
            LanceDB instance (e.g., with pre-built communities) across
            multiple suite runs or fixtures.

    See the eval harness specification for full details.
    """
    runtime_cfg = load_runtime_config(Path(runtime_config_path))
    return await _measure(corpus_root, runtime_config_path, runtime_cfg, backend=backend, lancedb_root=lancedb_root)


async def _measure(
    corpus_root: Path,
    runtime_config_path: Path,
    runtime_cfg: EvalRuntimeConfig,
    *,
    backend: Literal["deterministic", "live"],
    lancedb_root: Path | None,
) -> EvalReport:
    from archon_search.constants import DEFAULT_ROUTING_DESCRIPTION_WEIGHT
    from archon_search.eval.metrics import (
        compute_latency_percentiles,
        compute_mrr,
        compute_ndcg_at_k,
        compute_recall_at_k,
        compute_reranker_lift,
        compute_routing_accuracy,
        compute_routing_mrr,
        compute_routing_precision_at_1,
    )

    corpus_root = Path(corpus_root)

    corpus = load_eval_corpus(corpus_root)
    _validate_queries(corpus, runtime_cfg)

    path_to_fixture = build_doc_collection_map(corpus)
    per_col_unique = _per_collection_unique_doc_counts(corpus)

    notes: list[str] = []
    routing_disabled_queries = 0
    routing_bypassed_queries = 0

    if not runtime_cfg.routing_contract_enabled:
        notes.append(
            "Routing accuracy not computed: routing.contract_enabled = false in runtime config."
        )

    traces: list[QueryEvalTrace] = []
    # routing_accuracy is computed from `traces` (centroid-only routing traces in v1,
    # retained for backward compatibility), while `routing_mrr_centroid` / P@1 centroid
    # is computed from `centroid_routing_traces` and `routing_mrr_hybrid` / P@1 hybrid
    # from `hybrid_routing_traces`. Future maintainers should not assume the same trace
    # set feeds all routing metrics.
    centroid_routing_traces: list[QueryEvalTrace] = []
    hybrid_routing_traces: list[QueryEvalTrace] = []
    # graph_traces: retrieval queries run with graph_mode set (excluded from
    # regular retrieval_traces so baseline metrics are unaffected).
    graph_traces: list[QueryEvalTrace] = []

    community_backend_map: dict | None = None
    _graph_store_for_communities = None
    if backend == "deterministic" and lancedb_root is not None:
        from archon_search.eval.backends import RealCommunityEvalBackend
        from archon_search.graph_store import GraphStore

        _graph_store_for_communities = GraphStore(db_path=str(lancedb_root))
        await _graph_store_for_communities.connect()
        community_backend_map = {
            col: RealCommunityEvalBackend(_graph_store_for_communities)
            for col in (*_MULTIHOP_EVAL_COLLECTIONS, *_CODE_LANE_EVAL_COLLECTIONS)
        }

    with _db_path_context(lancedb_root) as db_path:
        pipeline = await _build_pipeline_with_eval_backends(
            db_path, backend=backend, lancedb_root=lancedb_root,
            community_backend_map=community_backend_map,
        )
        try:
            await _ingest_corpus(
                pipeline, corpus_root, corpus,
                code_lane_graph_store=_graph_store_for_communities,
            )

            # Build communities for multihop eval collections AFTER corpus ingest.
            # CommunityBuilder._select_representative_chunk_ids requires chunks in the
            # search_store; they are only available after _ingest_corpus completes.
            # The fixture (build_communities_for_eval) only writes graph nodes/edges;
            # community detection runs here with the fully-populated search_store.
            if community_backend_map is not None and _graph_store_for_communities is not None:
                from archon_search.community_builder import CommunityBuilder
                from archon_search.config import GraphConfig

                _graph_config = GraphConfig(
                    enabled=True,
                    leiden_resolution=1.0,
                    community_summary_chunks=3,
                    max_community_size=10,
                )
                _community_builder = CommunityBuilder(
                    _graph_store_for_communities,
                    _graph_config,
                    search_store=pipeline.store,
                )
                for _col in _COMMUNITY_EVAL_COLLECTIONS:
                    await _community_builder.build(_col, ns="default", seed=_EVAL_LEIDEN_SEED)

            # Fetched after `_ingest_corpus` → `recompute_collection_meta`;
            # `description_embedding` is now load-bearing for hybrid routing,
            # do not move this fetch earlier.
            collection_metas = await pipeline.get_all_collections_meta()

            for q in corpus.queries:
                if q.metric_scope == "retrieval":
                    if q.graph_mode is not None:
                        trace = await _execute_graph_retrieval_query(
                            pipeline=pipeline,
                            query=q,
                            path_to_fixture=path_to_fixture,
                            corpus_root=corpus_root,
                        )
                        graph_traces.append(trace)
                        traces.append(trace)
                    else:
                        trace = await _execute_retrieval_query(
                            pipeline=pipeline,
                            query=q,
                            runtime_cfg=runtime_cfg,
                            path_to_fixture=path_to_fixture,
                            corpus_root=corpus_root,
                            per_col_unique=per_col_unique,
                            corpus=corpus,
                            collection_metas=collection_metas,
                        )
                        traces.append(trace)
                else:
                    # routing-scope query
                    if not runtime_cfg.routing_contract_enabled:
                        routing_disabled_queries += 1
                        traces.append(
                            QueryEvalTrace(
                                query_id=q.query_id,
                                query_text=q.text,
                                collection=None,
                                metric_scope="routing",
                                results=[],
                                pre_rerank_results=[],
                                router_correct=None,
                                latency_ms=0.0,
                            )
                        )
                        continue
                    if q.routing_bypass:
                        routing_bypassed_queries += 1
                        traces.append(
                            QueryEvalTrace(
                                query_id=q.query_id,
                                query_text=q.text,
                                collection=None,
                                metric_scope="routing",
                                results=[],
                                pre_rerank_results=[],
                                router_correct=None,
                                latency_ms=0.0,
                            )
                        )
                        continue

                    t0 = time.perf_counter()
                    shortlist_names = await _run_router_for_query(
                        pipeline, q.text, collection_metas, strategy="centroid"
                    )
                    elapsed = (time.perf_counter() - t0) * 1000.0
                    gold = _gold_collections_for(q.query_id, corpus)
                    router_correct = bool(set(shortlist_names) & gold) if gold else False
                    routing_trace = QueryEvalTrace(
                        query_id=q.query_id,
                        query_text=q.text,
                        collection=None,
                        metric_scope="routing",
                        results=[],
                        pre_rerank_results=[],
                        router_correct=router_correct,
                        ranked_collections=shortlist_names,
                        latency_ms=elapsed,
                    )
                    traces.append(routing_trace)
                    centroid_routing_traces.append(routing_trace)

                    # Second pass: hybrid routing for MRR/P@1 hybrid metrics.
                    hybrid_ranked = await _run_router_for_query(
                        pipeline, q.text, collection_metas,
                        strategy="hybrid",
                        description_weight=DEFAULT_ROUTING_DESCRIPTION_WEIGHT,
                    )
                    hybrid_router_correct = bool(set(hybrid_ranked) & gold) if gold else False
                    hybrid_trace = QueryEvalTrace(
                        query_id=q.query_id,
                        query_text=q.text,
                        collection=None,
                        metric_scope="routing",
                        results=[],
                        pre_rerank_results=[],
                        router_correct=hybrid_router_correct,
                        ranked_collections=hybrid_ranked,
                        latency_ms=0.0,
                    )
                    hybrid_routing_traces.append(hybrid_trace)
        finally:
            try:
                await pipeline.store.disconnect()
            except Exception as exc:  # pragma: no cover — defensive  # noqa: BLE001 — best-effort disconnect in finally; must not mask the eval result
                logger.debug("ignored disconnect error: %s", exc)

    # ----- metrics ----------------------------------------------------------
    # Exclude graph-mode traces from regular retrieval metrics so the committed
    # baseline is unaffected by graph fixture additions.
    graph_query_ids = {q.query_id for q in corpus.queries if q.graph_mode is not None}
    retrieval_traces = [
        t for t in traces
        if t.metric_scope == "retrieval" and t.query_id not in graph_query_ids
    ]

    # Per-collection corpus size for the under-depth diagnostic
    def _corpus_for_trace(t: QueryEvalTrace) -> int | None:
        return per_col_unique.get(t.collection) if t.collection else None

    # We pre-validated under-depth inside _execute_retrieval_query.  Now compute metrics
    # WITHOUT passing corpus_size (already enforced) to keep this layer simple.
    r1 = compute_recall_at_k(retrieval_traces, corpus.labels, 1)
    r3 = compute_recall_at_k(retrieval_traces, corpus.labels, 3)
    r5 = compute_recall_at_k(retrieval_traces, corpus.labels, 5)
    mrr = compute_mrr(retrieval_traces, corpus.labels)
    ndcg5 = compute_ndcg_at_k(retrieval_traces, corpus.labels, 5)
    ndcg10 = compute_ndcg_at_k(retrieval_traces, corpus.labels, 10)

    try:
        pre10 = compute_ndcg_at_k(retrieval_traces, corpus.labels, 10, use_pre_rerank=True)
        reranker_lift: float | None = compute_reranker_lift(pre10, ndcg10)
    except ValueError:
        reranker_lift = None

    routing_accuracy = compute_routing_accuracy(
        traces, routing_contract_enabled=runtime_cfg.routing_contract_enabled
    )

    # Build a gold-collections lookup for routing MRR/P@1 computation.
    def _gold_fn(query_id: str) -> set[str]:
        return _gold_collections_for(query_id, corpus)

    routing_mrr_centroid = compute_routing_mrr(centroid_routing_traces, _gold_fn)
    routing_precision_at_1_centroid = compute_routing_precision_at_1(centroid_routing_traces, _gold_fn)
    routing_mrr_hybrid = compute_routing_mrr(hybrid_routing_traces, _gold_fn)
    routing_precision_at_1_hybrid = compute_routing_precision_at_1(hybrid_routing_traces, _gold_fn)

    # Partition graph traces by graph_mode for per-mode MRR computation (BE-10).
    # graph_mrr covers naive-mode traces only (backward compatibility).
    # graph_local_mrr and graph_global_mrr cover local and global modes separately.
    graph_query_id_to_mode: dict[str, str | None] = {
        q.query_id: q.graph_mode for q in corpus.queries if q.graph_mode is not None
    }
    naive_graph_traces = [
        t for t in graph_traces if graph_query_id_to_mode.get(t.query_id) == "naive"
    ]
    local_graph_traces = [
        t for t in graph_traces if graph_query_id_to_mode.get(t.query_id) == "local"
    ]
    global_graph_traces = [
        t for t in graph_traces if graph_query_id_to_mode.get(t.query_id) == "global"
    ]

    graph_mrr: float | None = (
        compute_mrr(naive_graph_traces, corpus.labels) if naive_graph_traces else None
    )
    graph_local_mrr: float | None = (
        compute_mrr(local_graph_traces, corpus.labels) if local_graph_traces else None
    )
    graph_global_mrr: float | None = (
        compute_mrr(global_graph_traces, corpus.labels) if global_graph_traces else None
    )

    # graph_naive_recall_at_5 measures naive-mode recall on multi-hop collections only.
    # graph_mrr above covers ALL naive-mode traces; this partitions to _MULTIHOP_COLLECTIONS
    # so the gate measures real multi-hop retrieval, not the graph collection's stub results.
    naive_multihop_traces = [
        t for t in naive_graph_traces
        if t.collection in _MULTIHOP_COLLECTIONS
    ]
    graph_naive_recall_at_5: float | None = (
        compute_recall_at_k(naive_multihop_traces, corpus.labels, 5)
        if naive_multihop_traces else None
    )

    # Partition local/global traces by collection (multi-hop vs graph).
    # _MULTIHOP_COLLECTIONS (multihop-musique, multihop-2wiki) feed community recall.
    # hotpotqa is NOT in _MULTIHOP_COLLECTIONS — it feeds the negative control metric.
    # The graph collection's local/global traces (from CommunityStoreStub)
    # are not used for gating — they measure hybrid search, not real communities.
    local_multihop_traces = [
        t for t in local_graph_traces
        if t.collection in _MULTIHOP_COLLECTIONS
    ]
    global_multihop_traces = [
        t for t in global_graph_traces
        if t.collection in _MULTIHOP_COLLECTIONS
    ]
    graph_local_recall_at_5: float | None = (
        compute_recall_at_k(local_multihop_traces, corpus.labels, 5)
        if local_multihop_traces else None
    )
    graph_global_recall_at_5: float | None = (
        compute_recall_at_k(global_multihop_traces, corpus.labels, 5)
        if global_multihop_traces else None
    )

    # Negative control: naive-mode recall on HotpotQA (distractor questions).
    # This is a regression guard — a drop signals that naive-mode graph expansion
    # has degraded performance on simple queries. Computed separately from
    # naive_multihop_traces to keep the signal isolated.
    hotpotqa_collection = "hotpotqa"
    negative_control_traces = [
        t for t in naive_graph_traces
        if t.collection == hotpotqa_collection
    ]
    graph_negative_control_recall_at_5: float | None = (
        compute_recall_at_k(negative_control_traces, corpus.labels, 5)
        if negative_control_traces else None
    )

    # Synonym bridge: naive-mode recall on the synonym-bridge collection.
    # Measures whether synonym edges (relationship_type="synonym_of") allow
    # queries using one term to retrieve documents that use the synonymous term.
    _synonym_bridge_collection = "synonym-bridge"
    synonym_bridge_traces = [
        t for t in naive_graph_traces
        if t.collection == _synonym_bridge_collection
    ]
    synonym_bridge_recall_at_5: float | None = (
        compute_recall_at_k(synonym_bridge_traces, corpus.labels, 5)
        if synonym_bridge_traces else None
    )

    # Code-chunking / code-defref (BE-10): naive-mode recall on the two
    # BE-10 code-lane collections. When `lancedb_root` is active (the gated
    # CI path), these traces come from `naive_graph_traces`, which were
    # produced by ingesting code-chunking/code-defref through the SEPARATE
    # real code-lane pipeline (`_build_code_lane_ingest_pipeline` — real
    # ASTChunker at chunk_size=65, real DefRefExtractor/GraphStore wiring),
    # not `pipeline` (see `_ingest_corpus`'s `code_lane_graph_store` param).
    # Without `lancedb_root` (report-only calibration runs), these
    # collections are ingested through `pipeline` like every other
    # collection — the stub/default-chunker (chunk_size=256), no-defref
    # path (see `_build_pipeline_with_eval_backends`'s BE-10 comment). The
    # non-vacuity A/B comparison against fixed-window chunking /
    # co-occurrence-only graphs lives in
    # tests/eval/test_code_lane_eval_gate.py, which constructs its OWN
    # isolated pipelines via `_build_code_lane_pipeline()` (a sibling helper,
    # never called from this ingest path).
    _code_chunking_collection = "code-chunking"
    code_chunking_traces = [
        t for t in naive_graph_traces
        if t.collection == _code_chunking_collection
    ]
    code_chunking_recall_at_5: float | None = (
        compute_recall_at_k(code_chunking_traces, corpus.labels, 5)
        if code_chunking_traces else None
    )

    _code_defref_collection = "code-defref"
    code_defref_traces = [
        t for t in naive_graph_traces
        if t.collection == _code_defref_collection
    ]
    code_defref_recall_at_5: float | None = (
        compute_recall_at_k(code_defref_traces, corpus.labels, 5)
        if code_defref_traces else None
    )

    # PPR bridge: ppr-mode recall on multi-hop bridge collections (multihop-musique,
    # multihop-2wiki). The primary signal for the E2h PPR feature — measures whether
    # PPR walks surface lexically-absent bridge documents.
    ppr_graph_traces = [
        t for t in graph_traces if graph_query_id_to_mode.get(t.query_id) == "ppr"
    ]
    ppr_bridge_traces = [
        t for t in ppr_graph_traces
        if t.collection in _MULTIHOP_COLLECTIONS
    ]
    graph_ppr_bridge_recall_at_5: float | None = (
        compute_recall_at_k(ppr_bridge_traces, corpus.labels, 5)
        if ppr_bridge_traces else None
    )

    # PPR negative control: ppr-mode recall on HotpotQA (distractor questions).
    # Regression guard — a drop here signals PPR graph interference on simple queries.
    ppr_negative_control_traces = [
        t for t in ppr_graph_traces
        if t.collection == hotpotqa_collection
    ]
    graph_ppr_negative_control_recall_at_5: float | None = (
        compute_recall_at_k(ppr_negative_control_traces, corpus.labels, 5)
        if ppr_negative_control_traces else None
    )

    # Graph-mode traces are excluded from latency percentiles: the 2-document
    # graph fixture corpus is too small to produce meaningful latency samples,
    # and graph expansion latency will be tracked separately when the fixture
    # grows in E1b. (Latency regressions from graph expansion are not measured here.)
    latencies = [t.latency_ms for t in retrieval_traces]
    p50, p95 = compute_latency_percentiles(latencies)

    metrics = EvalMetrics(
        recall_at_1=r1,
        recall_at_3=r3,
        recall_at_5=r5,
        mrr=mrr,
        ndcg_at_5=ndcg5,
        ndcg_at_10=ndcg10,
        reranker_lift=reranker_lift,
        routing_accuracy=routing_accuracy,
        latency_p50_ms=p50,
        latency_p95_ms=p95,
        routing_mrr_centroid=routing_mrr_centroid,
        routing_mrr_hybrid=routing_mrr_hybrid,
        routing_precision_at_1_centroid=routing_precision_at_1_centroid,
        routing_precision_at_1_hybrid=routing_precision_at_1_hybrid,
        graph_mrr=graph_mrr,
        graph_local_mrr=graph_local_mrr,
        graph_global_mrr=graph_global_mrr,
        graph_naive_recall_at_5=graph_naive_recall_at_5,
        graph_local_recall_at_5=graph_local_recall_at_5,
        graph_global_recall_at_5=graph_global_recall_at_5,
        graph_negative_control_recall_at_5=graph_negative_control_recall_at_5,
        synonym_bridge_recall_at_5=synonym_bridge_recall_at_5,
        code_chunking_recall_at_5=code_chunking_recall_at_5,
        code_defref_recall_at_5=code_defref_recall_at_5,
        graph_ppr_bridge_recall_at_5=graph_ppr_bridge_recall_at_5,
        graph_ppr_negative_control_recall_at_5=graph_ppr_negative_control_recall_at_5,
    )

    current_eval_hash = compute_eval_hash(corpus_root)
    current_runtime_config_hash = compute_runtime_config_hash(Path(runtime_config_path))

    return EvalReport(
        metrics=metrics,
        traces=traces,
        corpus_root=corpus_root,
        runtime_config=runtime_cfg,
        thresholds=None,
        baseline=None,
        notes=notes,
        routing_disabled_queries=routing_disabled_queries,
        routing_bypassed_queries=routing_bypassed_queries,
        query_count=len(traces),
        document_count=len(corpus.documents),
        current_eval_hash=current_eval_hash,
        current_runtime_config_hash=current_runtime_config_hash,
    )


# ---------------------------------------------------------------------------
# Task 3.4 — assert_thresholds + render_report
# ---------------------------------------------------------------------------

_QUALITY_FLOOR_FIELDS = (
    "recall_at_1",
    "recall_at_3",
    "recall_at_5",
    "mrr",
    "ndcg_at_5",
    "ndcg_at_10",
    "routing_accuracy",
    "routing_mrr_centroid",
    "routing_mrr_hybrid",
    "routing_precision_at_1_centroid",
    "routing_precision_at_1_hybrid",
    "graph_mrr",
    "graph_local_mrr",
    "graph_global_mrr",
    "graph_naive_recall_at_5",
    "graph_local_recall_at_5",
    "graph_global_recall_at_5",
    "graph_negative_control_recall_at_5",
    "synonym_bridge_recall_at_5",
    "code_chunking_recall_at_5",
    "code_defref_recall_at_5",
    "graph_ppr_bridge_recall_at_5",
    "graph_ppr_negative_control_recall_at_5",
)


def _fmt(value: float | None) -> str:
    return f"{value:.4f}" if isinstance(value, (int, float)) else "n/a"


def assert_thresholds(
    report: EvalReport,
    skip_fields: frozenset[str] | None = None,
) -> None:
    """Gate an :class:`EvalReport` against its configured thresholds.

    *skip_fields* — when provided, the named quality-floor fields are excluded
    from enforcement.  Use this for metrics that are only meaningful under
    specific test conditions (e.g. ``synonym_bridge_recall_at_5`` requires
    ``lancedb_root`` to be active so synonym edges are visible to the expander).

    Raises :class:`AssertionError` on:
    - Missing thresholds (gating requires explicit thresholds).
    - Any required quality metric below its floor.
    - Any required quality metric ``None`` while a floor is configured.
    - Any gated latency metric above its ceiling.
    - Baseline present with ``thresholds_hash is None`` while gating is configured
      (calibration-only baseline cannot serve as a gating baseline).
    - Any quality floor set more than ``max_floor_drop_without_waiver`` below the
      corresponding baseline metric without a named waiver in
      ``baseline.waiver_ids``.

    Skipped without error:
    - Metric ``None`` AND floor ``None`` (note appended internally).
    - Latency percentile with no ceiling configured.
    """
    if report.thresholds is None:
        raise AssertionError(
            "Cannot gate eval results: no thresholds configured. "
            "Pass --thresholds <path> or set thresholds_path to enable gating. "
            "Report-only (calibration) mode does not assert."
        )

    thresholds = report.thresholds
    baseline = report.baseline

    # Calibration-only baseline cannot gate.
    if baseline is not None and baseline.thresholds_hash is None:
        raise AssertionError(
            "Baseline is calibration-only (thresholds_hash is None) but gating "
            "thresholds are configured. Refresh the baseline against the current "
            "thresholds (accept it as a gating baseline) before enabling gating."
        )

    # Staleness check: when both thresholds and baseline are present, the
    # baseline's recorded hashes must match the current inputs. Any drift means
    # the baseline no longer describes the system under test and must be
    # refreshed before gating can proceed.
    if baseline is not None:
        stale: list[str] = []
        if (
            report.current_eval_hash is not None
            and baseline.eval_hash != report.current_eval_hash
        ):
            stale.append(
                f"eval_hash: baseline={baseline.eval_hash} != "
                f"current={report.current_eval_hash}"
            )
        if (
            report.current_runtime_config_hash is not None
            and baseline.runtime_config_hash != report.current_runtime_config_hash
        ):
            stale.append(
                f"runtime_config_hash: baseline={baseline.runtime_config_hash} != "
                f"current={report.current_runtime_config_hash}"
            )
        if (
            report.current_thresholds_hash is not None
            and baseline.thresholds_hash != report.current_thresholds_hash
        ):
            stale.append(
                f"thresholds_hash: baseline={baseline.thresholds_hash} != "
                f"current={report.current_thresholds_hash}"
            )
        if stale:
            raise AssertionError(
                "Stale baseline — recorded hashes differ from current inputs. "
                "Refresh the baseline before re-enabling gating:\n  - "
                + "\n  - ".join(stale)
            )

    failures: list[str] = []
    floors = thresholds.quality_floors
    metrics = report.metrics

    # Quality floors --------------------------------------------------------
    for field_name in _QUALITY_FLOOR_FIELDS:
        if skip_fields and field_name in skip_fields:
            report.notes.append(
                f"{field_name}: skipped by caller (context-dependent gate)."
            )
            continue
        floor: float | None = getattr(floors, field_name)
        actual: float | None = getattr(metrics, field_name)
        baseline_value: float | None = (
            baseline.metrics.get(field_name) if baseline is not None else None
        )

        if floor is None:
            if actual is None:
                report.notes.append(
                    f"{field_name}: metric is None and no floor configured — skipped."
                )
            continue

        if actual is None:
            failures.append(
                f"{field_name}: metric is None but floor={floor:.4f} is configured "
                f"(baseline={_fmt(baseline_value)}). Configure the metric or remove "
                f"the floor."
            )
            continue

        if actual < floor:
            delta_threshold = actual - floor
            delta_baseline = (
                actual - baseline_value if baseline_value is not None else None
            )
            failures.append(
                f"{field_name}: actual={actual:.4f} < floor={floor:.4f} "
                f"(delta_from_threshold={delta_threshold:+.4f}, "
                f"baseline={_fmt(baseline_value)}, "
                f"delta_from_baseline="
                f"{f'{delta_baseline:+.4f}' if delta_baseline is not None else 'n/a'})"
            )

        # Floor-drop policy vs baseline
        if baseline_value is not None:
            drop = baseline_value - floor
            if (
                drop > thresholds.max_floor_drop_without_waiver
                and field_name not in baseline.waiver_ids
            ):
                failures.append(
                    f"{field_name}: floor={floor:.4f} is {drop:+.4f} below "
                    f"baseline={baseline_value:.4f} which exceeds "
                    f"max_floor_drop_without_waiver="
                    f"{thresholds.max_floor_drop_without_waiver:.4f}. "
                    f"Add a named waiver to baseline.waiver_ids[{field_name!r}]."
                )

    # Latency ceilings ------------------------------------------------------
    ceilings = thresholds.latency_ceilings
    for field_name in ("latency_p50_ms", "latency_p95_ms"):
        ceiling: float | None = getattr(ceilings, field_name)
        actual_l: float = getattr(metrics, field_name)
        baseline_l: float | None = (
            baseline.metrics.get(field_name) if baseline is not None else None
        )
        if ceiling is None:
            continue
        if actual_l > ceiling:
            delta_threshold = actual_l - ceiling
            delta_baseline = (
                actual_l - baseline_l if baseline_l is not None else None
            )
            failures.append(
                f"{field_name}: actual={actual_l:.2f}ms > ceiling={ceiling:.2f}ms "
                f"(delta_from_threshold={delta_threshold:+.2f}, "
                f"baseline={_fmt(baseline_l)}, "
                f"delta_from_baseline="
                f"{f'{delta_baseline:+.2f}' if delta_baseline is not None else 'n/a'})"
            )

    if failures:
        raise AssertionError(
            "Eval thresholds violated:\n  - " + "\n  - ".join(failures)
        )


_RENDERED_QUALITY_FIELDS = (
    "recall_at_1",
    "recall_at_3",
    "recall_at_5",
    "mrr",
    "ndcg_at_5",
    "ndcg_at_10",
    "reranker_lift",
    "routing_accuracy",
    "graph_mrr",
    "graph_local_mrr",
    "graph_global_mrr",
    "graph_naive_recall_at_5",
    "graph_local_recall_at_5",
    "graph_global_recall_at_5",
    "graph_negative_control_recall_at_5",
    "synonym_bridge_recall_at_5",
    "code_chunking_recall_at_5",
    "code_defref_recall_at_5",
    "graph_ppr_bridge_recall_at_5",
    "graph_ppr_negative_control_recall_at_5",
)

_RENDERED_LATENCY_FIELDS = ("latency_p50_ms", "latency_p95_ms")


def render_report(report: EvalReport) -> str:
    """Render *report* to a human-readable text block.

    Includes all metric categories, baseline deltas (when a baseline is present),
    notes (including routing skip), and a footer documenting that latency was
    measured using deterministic eval backends.
    """
    metrics = report.metrics
    baseline = report.baseline
    lines: list[str] = []

    lines.append("=== Archon Search Eval Report ===")
    lines.append(f"generated_at: {report.generated_at.isoformat()}")
    lines.append(f"corpus_root:  {report.corpus_root}")
    lines.append(
        f"queries:      {report.query_count} "
        f"(routing_disabled={report.routing_disabled_queries}, "
        f"routing_bypassed={report.routing_bypassed_queries})"
    )
    lines.append(f"documents:    {report.document_count}")
    lines.append("")
    lines.append("Quality metrics:")
    for field_name in _RENDERED_QUALITY_FIELDS:
        actual = getattr(metrics, field_name)
        line = f"  {field_name:18s} = {_fmt(actual)}"
        if baseline is not None:
            bv = baseline.metrics.get(field_name)
            if bv is not None and isinstance(actual, (int, float)):
                delta = actual - bv
                line += f"  (baseline={_fmt(bv)}, delta={delta:+.4f})"
            elif bv is not None:
                line += f"  (baseline={_fmt(bv)})"
        lines.append(line)

    if metrics.routing_accuracy is None:
        lines.append("  routing_accuracy: skipped (no routing-scope queries or routing disabled)")

    # Routing MRR and P@1 — centroid and hybrid
    mrr_c = metrics.routing_mrr_centroid
    p1_c = metrics.routing_precision_at_1_centroid
    mrr_h = metrics.routing_mrr_hybrid
    p1_h = metrics.routing_precision_at_1_hybrid
    mrr_c_line = f"  {'routing_mrr_centroid':24s} = {_fmt(mrr_c)}"
    if baseline is not None:
        bv = baseline.metrics.get("routing_mrr_centroid")
        if bv is not None and isinstance(mrr_c, (int, float)):
            mrr_c_line += f"  (baseline={_fmt(bv)}, delta={mrr_c - bv:+.4f})"
        elif bv is not None:
            mrr_c_line += f"  (baseline={_fmt(bv)})"
    lines.append(mrr_c_line)
    p1_c_line = f"  {'routing_p@1_centroid':24s} = {_fmt(p1_c)}"
    if baseline is not None:
        bv = baseline.metrics.get("routing_precision_at_1_centroid")
        if bv is not None and isinstance(p1_c, (int, float)):
            p1_c_line += f"  (baseline={_fmt(bv)}, delta={p1_c - bv:+.4f})"
        elif bv is not None:
            p1_c_line += f"  (baseline={_fmt(bv)})"
    lines.append(p1_c_line)
    mrr_h_line = f"  {'routing_mrr_hybrid':24s} = {_fmt(mrr_h)}"
    if baseline is not None:
        bv = baseline.metrics.get("routing_mrr_hybrid")
        if bv is not None and isinstance(mrr_h, (int, float)):
            mrr_h_line += f"  (baseline={_fmt(bv)}, delta={mrr_h - bv:+.4f})"
        elif bv is not None:
            mrr_h_line += f"  (baseline={_fmt(bv)})"
    lines.append(mrr_h_line)
    p1_h_line = f"  {'routing_p@1_hybrid':24s} = {_fmt(p1_h)}"
    if baseline is not None:
        bv = baseline.metrics.get("routing_precision_at_1_hybrid")
        if bv is not None and isinstance(p1_h, (int, float)):
            p1_h_line += f"  (baseline={_fmt(bv)}, delta={p1_h - bv:+.4f})"
        elif bv is not None:
            p1_h_line += f"  (baseline={_fmt(bv)})"
    lines.append(p1_h_line)

    lines.append("")
    lines.append("Latency (ms):")
    for field_name in _RENDERED_LATENCY_FIELDS:
        actual = getattr(metrics, field_name)
        line = f"  {field_name:18s} = {actual:.2f}"
        if baseline is not None:
            bv = baseline.metrics.get(field_name)
            if bv is not None:
                delta = actual - bv
                line += f"  (baseline={bv:.2f}, delta={delta:+.2f})"
        lines.append(line)

    if report.thresholds is not None:
        lines.append("")
        lines.append("Configured floors:")
        floors = report.thresholds.quality_floors
        for field_name in _QUALITY_FLOOR_FIELDS:
            v = getattr(floors, field_name)
            lines.append(f"  {field_name:18s} >= {_fmt(v)}")
        c = report.thresholds.latency_ceilings
        lines.append("Configured latency ceilings:")
        for field_name in _RENDERED_LATENCY_FIELDS:
            v = getattr(c, field_name)
            lines.append(f"  {field_name:18s} <= {_fmt(v)}")

    if report.notes:
        lines.append("")
        lines.append("Notes:")
        for n in report.notes:
            lines.append(f"  - {n}")

    if baseline is not None:
        lines.append("")
        lines.append(
            f"Baseline: eval_hash={baseline.eval_hash}, "
            f"thresholds_hash={baseline.thresholds_hash}, "
            f"command={baseline.command!r}"
        )

    lines.append("")
    lines.append(
        "Note: latency was measured using deterministic eval backends "
        "(EvalEmbedderBackend, EvalRerankerBackend); values are not comparable "
        "to production runtime latency."
    )

    return "\n".join(lines)


async def _execute_retrieval_query(
    *,
    pipeline,
    query: EvalQuery,
    runtime_cfg: EvalRuntimeConfig,
    path_to_fixture: dict[str, tuple[str, str]],
    corpus_root: Path,
    per_col_unique: dict[str, int],
    corpus: EvalCorpus,
    collection_metas,
) -> QueryEvalTrace:
    """Run a single retrieval-scope query and return a fully-populated trace."""
    if query.collection is None:
        # Defensive — should have been caught by _validate_queries.
        raise ValueError(
            f"retrieval query {query.query_id!r} has collection=None"
        )

    t0 = time.perf_counter()
    pre_raw, post_raw = await collect_search_trace(
        pipeline,
        query.text,
        query.collection,
        runtime_cfg.candidate_depth,
        runtime_cfg.return_depth,
        runtime_cfg.metric_depth,
    )
    elapsed = (time.perf_counter() - t0) * 1000.0

    pre_mapped = [_map_result(r, path_to_fixture, corpus_root) for r in pre_raw]
    post_mapped = [_map_result(r, path_to_fixture, corpus_root) for r in post_raw]

    # Deterministic tie-breaking on equal scores: primary key
    # is the ranking score (descending); ties break by doc_id then chunk_id
    # (ascending). Pre-rerank uses rrf_score; post-rerank uses reranker_score
    # when available, falling back to rrf_score. LanceDB tie ordering can
    # differ between cold and warm runs — this finalization pass guarantees
    # determinism in the eval harness without touching production search.
    def _pre_key(r: EvalSearchResult) -> tuple[float, str, str]:
        return (-r.score_breakdown.rrf_score, r.doc_id, r.chunk_id)

    def _post_key(r: EvalSearchResult) -> tuple[float, str, str]:
        score = r.score_breakdown.reranker_score
        if score is None:
            score = r.score_breakdown.rrf_score
        return (-score, r.doc_id, r.chunk_id)

    pre_mapped.sort(key=_pre_key)
    post_mapped.sort(key=_post_key)

    # Under-depth diagnostic — based on post-rerank unique-doc count vs metric_depth,
    # gated by per-collection fixture-corpus size.
    available = per_col_unique.get(query.collection, 0)
    unique_post = _unique_doc_count(post_mapped)
    if available >= runtime_cfg.metric_depth and unique_post < runtime_cfg.metric_depth:
        raise ValueError(
            f"under-depth diagnostic: query {query.query_id!r} on collection "
            f"{query.collection!r} returned {unique_post} unique documents after "
            f"dedup (need >= {runtime_cfg.metric_depth}); collection has "
            f"{available} unique documents in the fixture corpus. Increase "
            f"candidate_depth or improve retrieval quality — do not loop."
        )

    # Routing accuracy is computed across ALL non-bypassed queries regardless of
    # metric_scope. For retrieval queries with routing enabled,
    # run the router and record whether its shortlist includes the gold collection.
    router_correct: bool | None = None
    if runtime_cfg.routing_contract_enabled and not query.routing_bypass:
        shortlist_names = await _run_router_for_query(
            pipeline, query.text, collection_metas
        )
        gold = _gold_collections_for(query.query_id, corpus)
        router_correct = bool(set(shortlist_names) & gold) if gold else False

    return QueryEvalTrace(
        query_id=query.query_id,
        query_text=query.text,
        collection=query.collection,
        metric_scope="retrieval",
        results=post_mapped,
        pre_rerank_results=pre_mapped,
        router_correct=router_correct,
        latency_ms=elapsed,
    )


async def _execute_graph_retrieval_query(
    *,
    pipeline,
    query: EvalQuery,
    path_to_fixture: dict[str, tuple[str, str]],
    corpus_root: Path,
) -> QueryEvalTrace:
    """Run a single graph-mode retrieval query and return a populated trace.

    Uses ``pipeline.search()`` with ``graph_mode`` set, maps results to fixture
    doc_ids, and returns a ``QueryEvalTrace``.  Excluded from the regular
    ``retrieval_traces`` so it does not affect baseline metrics.

    No under-depth diagnostic: graph collections are typically small (2 docs),
    so the strict ``available >= metric_depth`` guard never triggers.
    """
    if query.collection is None:
        raise ValueError(
            f"graph retrieval query {query.query_id!r} has collection=None"
        )

    t0 = time.perf_counter()
    search_result = await pipeline.search(
        query.text,
        query.collection,
        embedder=pipeline._global_embedder,
        graph_mode=query.graph_mode,
    )
    elapsed = (time.perf_counter() - t0) * 1000.0

    from archon_search._diagnostics import SearchScoreBreakdown

    mapped: list[EvalSearchResult] = []
    for r in search_result.results:
        rel = _resolve_corpus_relative_path(r.source_path, corpus_root)
        entry = path_to_fixture.get(rel)
        if entry is None:
            available = sorted(path_to_fixture.keys())
            raise ValueError(
                f"unmapped source_path in graph query {query.query_id!r}: "
                f"cannot map {r.source_path!r} (relative={rel!r}) "
                f"to any fixture doc_id. Available fixture paths: {available}"
            )
        fixture_doc_id, _ = entry
        mapped.append(
            EvalSearchResult(
                doc_id=fixture_doc_id,
                runtime_doc_id=r.doc_id,
                chunk_id=r.chunk_id,
                text=r.text,
                source_path=r.source_path,
                collection=r.collection,
                score_breakdown=SearchScoreBreakdown(
                    vector_rank=None,
                    vector_score=None,
                    vector_score_kind=None,
                    fts_rank=None,
                    fts_score=None,
                    fts_score_kind=None,
                    rrf_score=r.score,
                    reranker_score=None,
                ),
            )
        )

    # Apply deterministic tie-breaking: primary key is rrf_score descending;
    # ties break by doc_id then chunk_id ascending — mirrors _execute_retrieval_query.
    mapped.sort(key=lambda r: (-r.score_breakdown.rrf_score, r.doc_id, r.chunk_id))

    return QueryEvalTrace(
        query_id=query.query_id,
        query_text=query.text,
        collection=query.collection,
        metric_scope="retrieval",
        results=mapped,
        pre_rerank_results=None,
        router_correct=None,
        latency_ms=elapsed,
    )
