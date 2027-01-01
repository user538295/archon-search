"""MaintenanceLoop — in-process scheduled maintenance orchestrator.

The ``MaintenanceLoop`` runs a single trigger loop (``_trigger_loop``) that:

* Waits on ``asyncio.wait_for(_trigger_event.wait(), timeout=interval_seconds)``
  where ``timeout=None`` when ``interval_hours=0`` (wait indefinitely for a
  manual trigger) and ``timeout=interval_seconds`` for periodic operation.
* Fires ``_run_one_pass`` on interval timeout (``asyncio.TimeoutError``) or when
  the trigger event is set (``POST /maintenance/trigger``).
* Clears ``_trigger_event`` after each pass completes.

All operations are synchronous within the loop — no completion loop is needed.

State is persisted in ``data_dir / ".maintenance-state.json"`` after each pass.
Writes are atomic (temp file + ``os.replace``).

See ``Documentation/Backlog/D5-maintenance-jobs-policies-team-plan.md`` Task BE-2.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from archon_search._durable_io import atomic_write_json, ensure_private_dir
from archon_search.constants import (
    INGEST_LOCK_TIMEOUT_S,
    NOT_DISK_INGESTED_CHUNK_MARKERS,
)
from archon_search.jobs.store import PROCESS_RESTART_ERROR
from archon_search.store import (
    COLLECTION_UNAVAILABLE_DETAIL,
    FTSIndexNotFoundError,
    StoreRebuildingError,
    doc_id_for_source_path,
    parse_metadata,
)
from archon_search.types import (
    IngestJob,
    JobStatus,
    is_base_ingest,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

    from archon_search.config import GraphConfig, MaintenanceConfig
    from archon_search.graph_store import GraphStore
    from archon_search.jobs.store import JobStore
    from archon_search.llm_client.protocol import LlmClient
    from archon_search.store import SearchStore

logger = logging.getLogger(__name__)

_SECONDS_PER_HOUR: int = 3600

# Per-policy names: the log label and the stem of the policy's ``last_error`` text.
_FTS_OPTIMIZE = "fts_optimize"
_ORPHAN_CLEANUP = "orphan_cleanup"
_EXPIRED_CHUNK_PRUNING = "expired_chunk_pruning"
_GRAPH_GC = "graph_gc"
_VERSION_CLEANUP = "version_cleanup"


def _policy_failed_detail(policy: str) -> str:
    return f"{policy} failed; see the server log for details"


# Per-policy ``last_error`` text (wire-facing via GET /status): the caught
# exception's message may embed internals, so it goes to the server log only.
FTS_OPTIMIZE_FAILED_DETAIL = _policy_failed_detail(_FTS_OPTIMIZE)
ORPHAN_CLEANUP_FAILED_DETAIL = _policy_failed_detail(_ORPHAN_CLEANUP)
EXPIRED_CHUNK_PRUNING_FAILED_DETAIL = _policy_failed_detail(_EXPIRED_CHUNK_PRUNING)
GRAPH_GC_FAILED_DETAIL = _policy_failed_detail(_GRAPH_GC)

#: Wire-facing ``error`` (served by GET /jobs) of a re-enqueued retry job whose dispatch raised; the
#: exception text can embed internals, so it is logged only.
RETRY_DISPATCH_FAILED_DETAIL = "maintenance retry could not be started; see the server log for details"

# Statuses of a newer job that supersede an older FAILED job for the same retry key: a retry still outstanding
# (PENDING/RUNNING) or the work's settled outcome (DONE/FAILED). A CANCELLED, CANCELLING or FAILED_EXPIRED job is no
# outcome of the work, so the older FAILED job stays eligible — unless a client asked for that cancel (``_supersedes``).
_SUPERSEDING_STATUSES = frozenset({JobStatus.PENDING, JobStatus.RUNNING, JobStatus.DONE, JobStatus.FAILED})

# Empty health entry shape written per collection each pass.
_EMPTY_HEALTH_ENTRY: dict[str, Any] = {
    "fts_optimized_at": None,
    "orphans_removed_last_run": 0,
    "last_retry_at": None,
    "last_error": None,
    "meta_chunk_count": 0,
    "expired_chunks_removed_last_run": 0,
    "communities_invalidated": False,
}

# Top-level state keys for the .maintenance-state.json file (C3 contract).
_EMPTY_STATE: dict[str, Any] = {
    "last_run_at": None,
    "next_run_at": None,
    "collection_health": {},
    "last_expired_pruned_at": None,
    "last_graph_gc_at": None,
    "stale_mention_count": 0,
}


class _RetryKey(NamedTuple):
    """What the failed-ingest retry groups jobs by; ``glob_pattern`` is ``None`` for an ingest without one."""

    namespace: str
    collection: str
    source_path: str
    glob_pattern: str | None


def _retry_key(job: IngestJob) -> _RetryKey:
    """The failed-ingest retry key; the folder pattern the ingest was made with is part of it."""
    pattern = None if job.ingest_options is None else job.ingest_options.glob_pattern
    return _RetryKey(job.namespace, job.collection, job.source_path, pattern)


def _unretriable_reason(job: IngestJob) -> str | None:
    """Why the FAILED *job* must never be retried (a log phrase), or ``None`` when a retry is allowed.

    A job with no ``ingest_options`` has no known original request — a retry without its ``chunk_scopes`` would write
    chunks every scope filter matches. A job a client asked to cancel (``cancel_requested``) and that then failed must
    not be re-run against that request. A ``PROCESS_RESTART_ERROR`` job — the exact text ``JobStore``'s load recovery
    writes — was running when the process died, so re-running it could re-enter the workload the startup crash-loop
    guard keeps the server out of. A ``COLLECTION_UNAVAILABLE_DETAIL`` job was refused the collection name (ownership):
    a retry could claim it once it is free, e.g. after a configured folder leaves the list.
    """
    if job.ingest_options is None:
        return "has no stored ingest options (its original request is unknown)"
    if job.cancel_requested:
        return "was cancelled by a client (DELETE /jobs/{id})"
    if job.error == PROCESS_RESTART_ERROR:
        return "was running when the previous process died (a retry could re-enter the workload that killed it)"
    if job.error == COLLECTION_UNAVAILABLE_DETAIL:
        return "was refused the collection name (a retry could claim it once it is free)"
    return None


def _supersedes(job: IngestJob) -> bool:
    """Whether *job* settles its retry key's older FAILED jobs: an outstanding try or an outcome of the work
    (``_SUPERSEDING_STATUSES``), or a client's cancel (``cancel_requested``: CANCELLING / CANCELLED by DELETE
    /jobs/{id}). A CANCELLED written when the server shut down carries no ``cancel_requested``, so it never ends a
    retry chain."""
    return job.status in _SUPERSEDING_STATUSES or job.cancel_requested


def _created_at(job: IngestJob) -> datetime | None:
    """*job*'s timezone-aware ``created_at``; ``None`` when it does not parse or is naive (not comparable)."""
    try:
        created = datetime.fromisoformat(job.created_at)
    except (ValueError, TypeError):
        return None
    return created if created.tzinfo is not None else None


def _lineage(jobs: list[IngestJob], *, count_expired: bool = False) -> list[tuple[datetime, IngestJob]]:
    """The jobs of *jobs* that settle a retry key (``_supersedes``; with *count_expired* also the FAILED_EXPIRED ones)
    and have a usable ``created_at``, each with it."""
    return [
        (created, job)
        for job in jobs
        if (_supersedes(job) or (count_expired and job.status == JobStatus.FAILED_EXPIRED))
        and (created := _created_at(job)) is not None
    ]


@dataclass(frozen=True)
class _RetryKeyHistory:
    """What the jobs of one retry key say about retrying it.

    The key's lineage is its jobs that settle it (``_supersedes``): an outcome of the work, an outstanding try, or a
    client's cancel; other CANCELLED, CANCELLING and FAILED_EXPIRED jobs settle nothing and are left out.
    ``latest``: the newest lineage job — on equal ``created_at`` a non-FAILED job wins, then the greater ``job_id``, so
    the choice is deterministic. For a key with a folder pattern, ``latest`` also counts the jobs of the same path
    without one, which cover every pattern: their lineage, and their FAILED_EXPIRED jobs, so that a newer one still
    settles the pattern after its own chain ended. Nothing else crosses keys. ``origin_created``: when the retry chain
    began — the newest lineage job a client or backup submitted (``source`` other than ``"maintenance"``; the retries
    descend from it), else the oldest lineage job — so ``retry_max_age_hours`` bounds the whole chain, not each retry.
    Jobs whose ``created_at`` is unusable (``_created_at``) are ignored; ``None`` when none is left. ``failed``: every
    FAILED base ``IngestJob`` of the key, which ending the chain expires together. ``attempts_used``: the highest
    ``retry_count`` among the key's maintenance retries created since ``origin_created``, whatever their status — every
    retry of the current submission uses its attempt, even one a shutdown cancelled — so ``retry_max_attempts`` is a
    hard bound; 0 when there is none.
    """

    latest: IngestJob | None
    origin_created: datetime | None
    failed: tuple[IngestJob, ...]
    attempts_used: int

    @classmethod
    def of(cls, key: _RetryKey, jobs_by_key: Mapping[_RetryKey, list[IngestJob]]) -> _RetryKeyHistory:
        """The history of *key*, one of the keys of *jobs_by_key*."""
        key_jobs = jobs_by_key[key]
        lineage = _lineage(key_jobs)
        covering = []
        if key.glob_pattern is not None:
            covering = _lineage(jobs_by_key.get(key._replace(glob_pattern=None), []), count_expired=True)
        latest = max(
            lineage + covering,
            key=lambda pair: (pair[0], pair[1].status != JobStatus.FAILED, pair[1].job_id),
            default=None,
        )
        requested = [created for created, job in lineage if job.source != "maintenance"]
        origin = max(requested) if requested else min((created for created, _ in lineage), default=None)
        failed = tuple(job for job in key_jobs if is_base_ingest(job) and job.status == JobStatus.FAILED)
        attempts_used = max(
            (
                job.retry_count
                for job in key_jobs
                if job.source == "maintenance"
                and origin is not None
                and (created := _created_at(job)) is not None
                and created >= origin
            ),
            default=0,
        )
        return cls(
            latest=latest[1] if latest is not None else None, origin_created=origin, failed=failed,
            attempts_used=attempts_used,
        )


def _is_not_disk_ingested(chunk: dict[str, Any]) -> bool:
    """Whether raw *chunk* carries a marker saying it was not ingested from a file on this host.

    Inline-ingested (S293) and imported chunks: see ``NOT_DISK_INGESTED_CHUNK_MARKERS``.
    """
    metadata = parse_metadata(chunk.get("metadata") or "")
    return any(metadata.get(key) == value for key, value in NOT_DISK_INGESTED_CHUNK_MARKERS.items())


@dataclass(slots=True)
class _SourcePathDocIds:
    """The doc_ids of one source_path's chunks, split by whether the chunk was ingested from a file on this host."""

    disk_ingested: set[str] = field(default_factory=set)
    not_disk_ingested: set[str] = field(default_factory=set)


async def _should_delete_orphan(source_path: str, doc_ids: _SourcePathDocIds) -> bool:
    """Whether the sweep deletes *source_path*, whose file is missing.

    ``delete_by_source_path`` removes only the doc_id it derives from the path. A path without a
    marked chunk is deleted as always, and one without a disk-ingested chunk never is. With both,
    the delete must hit a disk-ingested document and no marked one: otherwise it destroys an inline
    or imported document, or removes nothing yet counts an orphan and triggers ``optimize_fts``.
    The rule is doc_id-precise rather than skipping every path with a marked chunk: disk-ingested
    rows under the locally derived doc_id at a marked path (e.g. a re-ingest on a host whose
    resolve() differs from the exporting host's) would otherwise never be swept.

    Raises whatever the doc_id derivation raises (``resolve()``: RuntimeError on a symlink loop,
    ValueError on a NUL byte, OSError); the caller logs it per path.
    """
    if not doc_ids.not_disk_ingested:
        return True
    if not doc_ids.disk_ingested:
        return False
    # Offloaded: resolve() walks the path with blocking readlink/stat syscalls.
    local_doc_id = await asyncio.to_thread(doc_id_for_source_path, source_path)
    return local_doc_id in doc_ids.disk_ingested and local_doc_id not in doc_ids.not_disk_ingested


@dataclass
class RebuildState:
    """Tracks in-flight async rebuild tasks for a single (namespace, collection) pair.

    Fields:
    - task: The asyncio.Task running the community rebuild
    - pending: True if another GC fired while this rebuild was running (needs re-enqueue)
    - completed: True after the task completes (used to clear communities_invalidated on the next maintenance pass)
    """

    task: asyncio.Task[Any]
    pending: bool = False
    completed: bool = False


class MaintenanceLoop:
    """Drives scheduled per-collection maintenance passes.

    Owns the ``.maintenance-state.json`` file. Implements four configurable
    policies per pass: three run per-non-excluded-collection — FTS optimize
    (``_run_fts_optimize``), orphan chunk cleanup (``_run_orphan_cleanup``),
    expired-chunk pruning (``_run_expired_chunk_pruning``), and graph GC
    (``_run_graph_gc``) — plus one pass-level policy: failed-ingest retry
    (``_run_failed_ingest_retry``).
    """

    def __init__(
        self,
        job_store: JobStore,
        search_store: SearchStore,
        config: MaintenanceConfig,
        data_dir: Path,
        *,
        dispatch_retry: Callable[[IngestJob], None],
        graph_store: GraphStore | None = None,
        graph_config: GraphConfig | None = None,
        graph_client: LlmClient | None = None,
        on_documents_removed: Callable[[str, str, bool], Awaitable[None]] | None = None,
    ) -> None:
        """*dispatch_retry* starts each PENDING retry job the failed-ingest retry creates
        (``routes_jobs.make_retry_dispatcher`` in the lifespan); required, as nothing else would run the job.
        *on_documents_removed* (collection, namespace, counts_stale) runs after a pass removed documents of a
        collection (the orphan sweep, expired-chunk pruning; *counts_stale* is true when the removal left the row's
        counts untouched): the lifespan passes the pipeline's ``finalize_after_removal`` so the removal can
        regenerate a description."""
        self._on_documents_removed = on_documents_removed
        self._job_store = job_store
        self._dispatch_retry = dispatch_retry
        self._search_store = search_store
        self._config = config
        self._graph_store = graph_store
        self._graph_config = graph_config
        self._graph_client = graph_client
        self._state_file: Path = data_dir / ".maintenance-state.json"
        # Manual trigger signal: POST /maintenance/trigger sets this event.
        self._trigger_event: asyncio.Event = asyncio.Event()
        # Rebuild state tracking: maps (namespace, collection) → RebuildState
        self._rebuild_state: dict[tuple[str, str], RebuildState] = {}
        # E2f BE-5: synonym enrichment state tracking (separate from _rebuild_state).
        # Maps (namespace, collection) → RebuildState for in-flight synonym enrichment tasks.
        self._synonym_state: dict[tuple[str, str], RebuildState] = {}
        # E2f BE-5: collections pending community rebuild after synonym enrichment.
        # Producer: schedule_synonym_enrichment / _run_synonym_enrichment add to this set.
        # Removers: _drain_communities_pending_rebuild (called in _run_one_pass) takes entries to rebuild them;
        # stop_graph_work discards those of a collection whose graph data goes.
        self._communities_pending_rebuild: set[tuple[str, str]] = set()
        # E2g BE-7: PageRank recompute state tracking (separate from _rebuild_state/
        # _synonym_state). Maps (namespace, collection) → RebuildState for in-flight
        # PageRank recompute tasks.
        self._pagerank_state: dict[tuple[str, str], RebuildState] = {}

    # ------------------------------------------------------------------
    # Exclusion
    # ------------------------------------------------------------------

    def _is_excluded(self, ns: str, col: str) -> bool:
        """Match against ``config.exclude`` patterns.

        Patterns are either bare ``"{col}"`` (matches the collection in any
        namespace) or qualified ``"{ns}/{col}"`` (matches only that namespace/collection).
        Same syntax as ``BackupLoop._is_excluded``.
        """
        qualified = f"{ns}/{col}"
        for pattern in self._config.exclude:
            if "/" in pattern:
                if pattern == qualified:
                    return True
            else:
                if pattern == col:
                    return True
        return False

    # ------------------------------------------------------------------
    # State file
    # ------------------------------------------------------------------

    def _load_state(self) -> dict[str, Any]:
        """Read the maintenance state. Returns empty state on missing or corrupt file."""
        if not self._state_file.exists():
            return copy.deepcopy(_EMPTY_STATE)
        try:
            raw = json.loads(self._state_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning(
                "MaintenanceLoop: state file %s unreadable (%s); treating as empty",
                self._state_file,
                exc,
            )
            return copy.deepcopy(_EMPTY_STATE)
        if not isinstance(raw, dict):
            logger.warning(
                "MaintenanceLoop: state file %s has unexpected format; treating as empty",
                self._state_file,
            )
            return copy.deepcopy(_EMPTY_STATE)
        # Ensure required top-level keys are present (tolerate partial/old files).
        return {
            "last_run_at": raw.get("last_run_at"),
            "next_run_at": raw.get("next_run_at"),
            "collection_health": raw.get("collection_health", {}),
            "last_expired_pruned_at": raw.get("last_expired_pruned_at"),
            "last_graph_gc_at": raw.get("last_graph_gc_at"),
            "stale_mention_count": raw.get("stale_mention_count", 0),
        }

    def _save_state(self, state: dict[str, Any]) -> None:
        """Atomic durable write of the state file via the shared helper."""
        ensure_private_dir(self._state_file.parent)
        atomic_write_json(self._state_file, state)

    # ------------------------------------------------------------------
    # Per-pass policies
    # ------------------------------------------------------------------

    async def _run_version_cleanup(self) -> None:
        """Delete table versions older than ``version_retention_hours`` from the search and graph tables.

        The newest version of every table is never removed, so a concurrent reader is unaffected. A store
        that fails is logged and the other still runs; never raises.
        """
        retention = timedelta(hours=self._config.version_retention_hours)
        stores = [self._search_store] if self._graph_store is None else [self._search_store, self._graph_store]
        for store in stores:
            try:
                await store.prune_versions(retention)
            except Exception:
                logger.exception("MaintenanceLoop: %s failed for %s", _VERSION_CLEANUP, type(store).__name__)

    async def _optimize_fts_holding_writes(self, collection: str) -> None:
        """``optimize_fts`` with no write of the collection running, so none overtakes the compaction.

        Unlike ``delete_document``, which optimizes outside the collection lock, a maintenance pass is infrequent
        and may block writers for its own run, never for another's: the index lock is taken first, so a running
        ingest refresh is waited for before the writers are stopped.

        Raises:
            TimeoutError: the collection lock was not free within ``INGEST_LOCK_TIMEOUT_S``.
        """
        async with self._search_store.index_maintenance(collection):
            lock = self._search_store.lock_for(collection)
            await asyncio.wait_for(lock.acquire(), timeout=INGEST_LOCK_TIMEOUT_S)
            try:
                await self._search_store.optimize_fts(collection, _index_locked=True)
            finally:
                lock.release()

    async def _run_fts_optimize(self, collection: str, namespace: str) -> None:
        """FTS optimize for a single collection (BE-5).

        Runs :meth:`_optimize_fts_holding_writes`.
        On ``FTSIndexNotFoundError``: WARNING + skip (no fts_optimized_at update).
        On lock timeout (``asyncio.TimeoutError``): DEBUG + skip.
        On success: updates ``fts_optimized_at`` in the current collection health dict.

        ``self._current_health`` is set by ``_run_one_pass`` to the per-collection
        health dict before calling this method.
        """
        if not self._config.fts_optimize:
            return

        try:
            await self._optimize_fts_holding_writes(collection)
        except TimeoutError:
            logger.debug(
                "MaintenanceLoop: FTS optimize skipped for %s/%s — collection locked",
                namespace,
                collection,
            )
            return
        except FTSIndexNotFoundError:
            logger.warning(
                "MaintenanceLoop: FTS optimize skipped for %s/%s — no FTS index found; "
                "rebuild_fts_index() must be called first",
                namespace,
                collection,
            )
            return

        # Update fts_optimized_at in the current pass health dict.
        if hasattr(self, "_current_health"):
            self._current_health["fts_optimized_at"] = datetime.now(UTC).isoformat()

    async def _scan_source_paths(self, collection: str, namespace: str) -> dict[str, _SourcePathDocIds]:
        """Map every local file ``source_path`` of the collection to its chunks' doc_ids.

        Empty paths and URLs (http:// or https://), which are not on the local filesystem, are skipped.
        """
        source_paths: dict[str, _SourcePathDocIds] = defaultdict(_SourcePathDocIds)
        async for chunk in self._search_store.list_chunks_raw(collection, namespace):
            source_path: str = chunk.get("source_path", "") or ""
            if not source_path:
                continue

            # Skip URLs — these are not on the local filesystem.
            if source_path.startswith(("http://", "https://")):
                logger.debug(
                    "MaintenanceLoop: skipping URL source_path for %s/%s: %s",
                    namespace,
                    collection,
                    source_path,
                )
                continue

            doc_ids = source_paths[source_path]
            if _is_not_disk_ingested(chunk):
                doc_ids.not_disk_ingested.add(chunk.get("doc_id", ""))
            else:
                doc_ids.disk_ingested.add(chunk.get("doc_id", ""))
        return source_paths

    async def _run_orphan_cleanup(self, collection: str, namespace: str) -> None:
        """Orphan chunk cleanup for a single collection (BE-6).

        Algorithm:
        1. Iterate all chunks via ``store.list_chunks_raw(collection, namespace)``.
        2. Group by unique ``source_path``, skipping URLs (http:// or https://) and
           empty paths, collecting each path's doc_ids split by whether the chunk
           carries a ``NOT_DISK_INGESTED_CHUNK_MARKERS`` marker — inline-ingested (S293)
           or imported from an export archive, whose source_path names a file on the
           exporting host. (Handles multi-chunk and multi-doc-id files.)
        3. For each unique file path that no longer exists on disk, call
           ``store.delete_by_source_path(source_path, skip_fts_optimize=True)``.
           That deletes only the doc_id derived from the path, so a path with a marked
           chunk is deleted only when that doc_id has disk-ingested chunks and no marked
           one (``_should_delete_orphan``): a missing file is the normal
           state of a marked document, not a deletion. Re-ingesting an imported path
           from disk replaces the imported rows only when the path derives the archived
           doc_id (typically a same-host restore); until then a same-host restore keeps
           its imported rows even after the file is deleted.
           Errors on individual paths (the existence check and the orphan decision's doc_id derivation included)
           are logged as WARNING; the loop continues.
        4. After all deletions, acquire the per-collection lock and call
           ``store.optimize_fts(collection)`` once.
           On lock timeout (``asyncio.TimeoutError``): WARNING + skip FTS optimize.
           On ``FTSIndexNotFoundError``: WARNING + skip (index not built yet).
        5. Log WARNING if total elapsed time (scan + delete + FTS) exceeds 60 s.
        6. Update ``orphans_removed_last_run`` in the current collection health dict.

        The lock is NOT pre-acquired for the scan/delete phase:
        ``delete_by_source_path`` acquires/releases the lock internally per call.
        Holding an external lock over the full scan + multiple deletes would create
        a reentrant-lock deadlock because ``asyncio.Lock`` is not reentrant.
        The separate post-deletion lock acquisition for ``optimize_fts`` is fine
        because by that point all deletions (and their internal lock releases) are done.
        """
        if not self._config.orphan_cleanup:
            return

        _ELAPSED_LIMIT_S: float = 60.0
        start = time.monotonic()

        # Phase 1: collect all unique source_paths with their chunks' doc_ids.
        source_paths = await self._scan_source_paths(collection, namespace)

        # Phase 2: identify orphans (paths that no longer exist on disk).
        # Sorted for deterministic deletion order.
        orphan_count = 0
        for sp in sorted(source_paths):
            try:
                if not Path(sp).exists() and await _should_delete_orphan(sp, source_paths[sp]):
                    await self._search_store.delete_by_source_path(
                        collection, sp, namespace=namespace, skip_fts_optimize=True
                    )
                    orphan_count += 1
            except StoreRebuildingError:  # the collection takes no write now: a later pass removes the rest
                logger.debug("MaintenanceLoop: orphan cleanup of %s/%s left for a later pass", namespace, collection)
                break
            except Exception as exc:  # noqa: BLE001 — one orphan's failure is logged and must not stop the orphan sweep
                logger.warning(
                    "MaintenanceLoop: orphan check or delete_by_source_path failed for %s in %s/%s: %s",
                    sp,
                    namespace,
                    collection,
                    exc,
                )

        # Phase 3: post-deletion FTS optimize (only when at least one orphan was removed).
        if orphan_count > 0:
            try:
                await self._optimize_fts_holding_writes(collection)
            except TimeoutError:
                logger.warning(
                    "MaintenanceLoop: could not acquire lock for post-orphan FTS optimize "
                    "for %s/%s; FTS index may be stale",
                    namespace,
                    collection,
                )
            except FTSIndexNotFoundError:
                logger.warning(
                    "MaintenanceLoop: FTS optimize skipped after orphan cleanup for %s/%s "
                    "— no FTS index found; rebuild_fts_index() must be called first",
                    namespace,
                    collection,
                )

            # The sweep shrank the collection: settle its row and let the description rule judge the new count.
            await self._notify_documents_removed(collection, namespace, counts_stale=False)

        # Phase 4: elapsed time warning (covers full operation: scan + delete + FTS).
        elapsed = time.monotonic() - start
        if elapsed > _ELAPSED_LIMIT_S:
            logger.warning(
                "MaintenanceLoop: orphan cleanup for %s/%s took %.1f s (> 60 s); "
                "consider increasing interval_hours or reducing collection size",
                namespace,
                collection,
                elapsed,
            )

        # Update per-collection health dict.
        if hasattr(self, "_current_health"):
            self._current_health["orphans_removed_last_run"] = orphan_count

    async def _notify_documents_removed(self, collection: str, namespace: str, *, counts_stale: bool) -> None:
        """Tell the removal hook (the pipeline's description finalize) that a pass removed documents; a failure of the
        hook is logged and never fails the pass that already deleted."""
        if self._on_documents_removed is None:
            return
        try:
            await self._on_documents_removed(collection, namespace, counts_stale)
        except Exception:
            logger.warning(
                "MaintenanceLoop: post-removal collection finalize failed for %s/%s",
                namespace,
                collection,
                exc_info=True,
            )

    async def _run_expired_chunk_pruning(self, collection: str, namespace: str) -> None:
        """Prune expired chunks for a single collection (BE-7, E2a).

        Checks ``config.maintenance.prune_expired_chunks`` first; returns
        immediately when the policy is disabled.

        On success, logs WARNING with the count and doc_ids of deleted chunks
        (only when at least one chunk was pruned), then sets
        ``expired_chunks_removed_last_run`` in the current collection health dict.
        This legacy field now records fully-pruned document IDs returned by
        ``SearchStore.prune_expired_chunks``; live expired-chunk counts are exposed
        separately by status via ``SearchStore.count_expired_chunks``.
        """
        if not self._config.prune_expired_chunks:
            return

        pruned_doc_ids = await self._search_store.prune_expired_chunks(collection, namespace)
        n = len(pruned_doc_ids)

        if n > 0:
            preview_doc_ids = pruned_doc_ids[:20]
            omitted_doc_ids = max(0, n - len(preview_doc_ids))
            logger.warning(
                "MaintenanceLoop: pruned %d expired document(s) from %s/%s — "
                "doc_ids_preview: %s omitted_doc_ids: %d",
                n,
                namespace,
                collection,
                preview_doc_ids,
                omitted_doc_ids,
            )

        if self._graph_store is not None:
            for doc_id in dict.fromkeys(pruned_doc_ids):
                try:
                    await self._graph_store.delete_defref_graph_by_doc(
                        collection,
                        doc_id,
                        namespace,
                        delete_doc_owned_code_symbols=True,
                    )
                except Exception as exc:  # noqa: BLE001 — one doc's graph cleanup failure is logged and must not stop the pass
                    logger.warning(
                        "MaintenanceLoop: def/ref graph cleanup failed for %s/%s doc_id=%s: %s",
                        namespace,
                        collection,
                        doc_id,
                        exc,
                    )

        if n > 0:
            # Expiry removes chunks without touching the collection row, so its counts are stale.
            await self._notify_documents_removed(collection, namespace, counts_stale=True)

        if hasattr(self, "_current_health"):
            self._current_health["expired_chunks_removed_last_run"] = n

    @property
    def _graph_gc_active(self) -> bool:
        """True when graph GC runs this pass: a graph store is wired and ``[maintenance].graph_gc`` is on.

        ``[graph].enabled=false`` reaches the loop as ``graph_store=None``.
        """
        return self._graph_store is not None and self._config.graph_gc

    async def _run_graph_gc(self, collection: str, namespace: str) -> tuple[int, Any]:
        """Graph garbage collection for a single collection (BE-7).

        Algorithm:
        1. Skip when ``_graph_gc_active`` is False — no graph store (``[graph].enabled=false``)
           or ``[maintenance].graph_gc=false``
        2. Take the collection lock (wait at most ``INGEST_LOCK_TIMEOUT_S``; skip the pass when it stays
           busy) and hold it across steps 3-6: an ingest writes chunks, then graph nodes/edges, then
           mentions, so a GC that interleaved would delete the nodes of a document whose mentions are not
           yet written, or prune the mentions of a chunk that appeared after the snapshot. The ingest
           takes the same lock around its chunk writes and around its graph write.
        3. Fetch live chunk IDs via store.list_chunks_raw(collection, namespace)
           On exception: WARNING logged, abort collection GC, return early
        4. Call graph_store.count_stale_mentions(collection, live_chunk_ids, namespace)
        5. Call graph_store.prune_stale_mentions(collection, live_chunk_ids, namespace)
        6. Call graph_store.delete_orphan_nodes_and_edges(collection, namespace,
           no_live_chunks=<no chunk is live>) → GcPassResult. With zero live chunks the
           mentions table is empty, and ``no_live_chunks`` makes that authoritative so the
           emptied collection's graph nodes/edges are removed instead of leaking.
        7. With the lock released, if communities_invalidated=True:
           - Check _rebuild_state[(namespace, collection)]:
             - If task exists and not done: set pending=True, don't spawn new task
             - If task done or no task: spawn new async rebuild task with done-callback

        The per-collection ``communities_invalidated`` health flag, including consuming a
        completed rebuild entry, is owned by ``_run_collection_graph_gc``.

        Returns: (stale_count, GcPassResult) tuple where stale_count is the count
                 measured BEFORE pruning. Returns (0, None) if skipped.
        """
        if not self._graph_gc_active:
            return (0, None)

        lock = self._search_store.lock_for(collection)
        try:
            await asyncio.wait_for(lock.acquire(), timeout=INGEST_LOCK_TIMEOUT_S)
        except TimeoutError:
            logger.debug("MaintenanceLoop: graph GC skipped for %s/%s — collection locked", namespace, collection)
            return (0, None)
        try:
            collected = await self._collect_graph_garbage(collection, namespace)
        finally:
            lock.release()
        if collected is None:
            return (0, None)
        stale_count, gc_result = collected

        # Spawn (or mark pending) a community rebuild when orphans were removed
        rebuild_key = (namespace, collection)
        if gc_result.communities_invalidated:
            # Check if rebuild already in flight
            if rebuild_key in self._rebuild_state:
                existing_state = self._rebuild_state[rebuild_key]
                if not existing_state.task.done():
                    # Task still running; set pending flag for re-enqueue
                    existing_state.pending = True
                else:
                    # Task completed; clear the entry and spawn a new one
                    del self._rebuild_state[rebuild_key]
                    self._spawn_rebuild_task(namespace, collection)
            else:
                # No existing rebuild; spawn a new task
                self._spawn_rebuild_task(namespace, collection)

        return (stale_count, gc_result)

    async def _collect_graph_garbage(self, collection: str, namespace: str) -> tuple[int, Any] | None:
        """Snapshot, count, prune, delete orphans: the part of graph GC that needs the collection lock.

        Returns ``(stale_count, GcPassResult)``, or ``None`` when the live chunks could not be listed.
        """
        # Fetch live chunk IDs from the search store
        live_chunk_ids: set[str] = set()
        try:
            async for chunk in self._search_store.list_chunks_raw(collection, namespace):
                chunk_id: str = chunk.get("chunk_id", "")
                if chunk_id:
                    live_chunk_ids.add(chunk_id)
        except Exception as exc:  # noqa: BLE001 — store failure skips graph GC for this collection; maintenance pass must survive
            logger.warning(
                "MaintenanceLoop: list_chunks_raw failed for %s/%s, skipping graph GC: %s",
                namespace,
                collection,
                exc,
            )
            return None

        # Convert to frozenset for GraphStore API
        live_chunk_ids_frozen = frozenset(live_chunk_ids)

        # Count stale mentions (read-only)
        stale_count = await self._graph_store.count_stale_mentions(collection, live_chunk_ids_frozen, ns=namespace)

        # Prune stale mentions
        await self._graph_store.prune_stale_mentions(collection, live_chunk_ids_frozen, ns=namespace)

        # Delete orphan nodes and edges. A successful, empty chunk listing means the
        # collection's last document is gone: the emptied mentions table is then authoritative.
        gc_result = await self._graph_store.delete_orphan_nodes_and_edges(
            collection, ns=namespace, no_live_chunks=not live_chunk_ids
        )
        return stale_count, gc_result

    async def _run_collection_graph_gc(
        self, collection: str, namespace: str, col_health: dict[str, Any]
    ) -> int:
        """Run graph GC for one collection and refresh its ``communities_invalidated`` health flag.

        The flag turns True when this pass removed nodes/edges. Otherwise it clears when no
        community rebuild is tracked or a tracked one has completed (the entry is consumed);
        it is kept while a rebuild is still in flight.

        Returns the collection's stale mention count, measured before pruning.
        """
        stale_count, gc_result = await self._run_graph_gc(collection, namespace)
        if gc_result is not None and gc_result.communities_invalidated:
            col_health["communities_invalidated"] = True
        elif (namespace, collection) not in self._rebuild_state:
            col_health["communities_invalidated"] = False
        else:
            rebuild_consumed = self._consume_completed_rebuild(namespace, collection)
            if rebuild_consumed:
                col_health["communities_invalidated"] = False
        return stale_count

    def _consume_completed_rebuild(self, namespace: str, collection: str) -> bool:
        """Remove a finished community-rebuild entry; True when one was consumed."""
        rebuild_key = (namespace, collection)
        existing = self._rebuild_state.get(rebuild_key)
        if existing is None or not existing.completed:
            return False
        del self._rebuild_state[rebuild_key]
        return True

    def _spawn_rebuild_task(self, namespace: str, collection: str) -> None:
        """Spawn an async community rebuild task for a collection.

        The task runs _rebuild_communities_async with CPU priority degradation.
        On completion, the done-callback checks the pending flag and either:
        - Clears the state entry (completed=True for next pass to consume)
        - Re-enqueues a new rebuild (if pending=True)
        """
        rebuild_key = (namespace, collection)
        task = asyncio.create_task(self._rebuild_communities_async(namespace, collection))

        # Create RebuildState to track this task
        rebuild_state = RebuildState(task=task, pending=False, completed=False)
        self._rebuild_state[rebuild_key] = rebuild_state

        # Attach done-callback
        def _on_rebuild_done(t: asyncio.Task[Any]) -> None:
            try:
                # If the task raised an exception, log it
                exc = t.exception()
                if exc is not None:
                    logger.error(
                        "MaintenanceLoop: community rebuild failed for %s/%s: %s",
                        namespace,
                        collection,
                        exc,
                    )
            except asyncio.CancelledError:
                pass  # Task was cancelled, no action needed

            # Check if a subsequent GC set pending=True (needs re-enqueue)
            if rebuild_key in self._rebuild_state:
                current_state = self._rebuild_state[rebuild_key]
                if current_state.pending:
                    # Re-enqueue a new rebuild task
                    current_state.pending = False
                    self._spawn_rebuild_task(namespace, collection)
                else:
                    # No pending rebuild; just mark completed for next GC pass to consume
                    current_state.completed = True

        task.add_done_callback(_on_rebuild_done)

    async def _rebuild_communities_async(self, namespace: str, collection: str) -> None:
        """Async community rebuild worker. Runs with CPU priority degradation (if enabled).

        Algorithm:
        1. Get CPU priority setting from config (if available) or default to "normal"
        2. On Linux only: attempt to set process priority
           - "low" (10), "normal" (0), "high" (-5)
           - Capture original nice value, restore in finally
           - Catch PermissionError/OSError, log WARNING, continue anyway
        3. Construct or import CommunityBuilder
        4. Call builder.build(collection, ns=namespace)
        5. Log completion
        """
        from archon_search.community_builder import CommunityBuilder

        # Get CPU priority setting
        cpu_priority = getattr(self._config, "gc_rebuild_cpu_priority", "normal")
        nice_values = {"low": 10, "normal": 0, "high": -5}
        target_nice = nice_values.get(cpu_priority, 0)

        original_nice = 0

        # Set CPU priority on Linux
        if sys.platform == "linux":
            try:
                # Capture original nice level before changing
                original_nice = os.getpriority(os.PRIO_PROCESS, 0)
            except (OSError, AttributeError) as exc:
                logger.warning(
                    "MaintenanceLoop: could not get original CPU priority: %s",
                    exc,
                )
                original_nice = 0

            try:
                os.setpriority(os.PRIO_PROCESS, 0, target_nice)
            except (OSError, AttributeError) as exc:
                logger.warning(
                    "MaintenanceLoop: could not set CPU priority to %d for community rebuild %s/%s: %s",
                    target_nice,
                    namespace,
                    collection,
                    exc,
                )

        try:
            # Build communities
            builder = CommunityBuilder(
                graph_store=self._graph_store,
                config=self._graph_config,  # GraphConfig
                search_store=self._search_store,
                graph_client=self._graph_client,
            )
            await builder.build(collection, ns=namespace)
            logger.info(
                "MaintenanceLoop: community rebuild completed for %s/%s",
                namespace,
                collection,
            )
        finally:
            # Restore CPU priority
            if sys.platform == "linux":
                try:
                    os.setpriority(os.PRIO_PROCESS, 0, original_nice)
                except (OSError, AttributeError) as exc:
                    logger.warning(
                        "MaintenanceLoop: could not restore CPU priority to %d: %s",
                        original_nice,
                        exc,
                    )

    async def stop_graph_work(self, collection: str) -> None:
        """Stop the community rebuild, synonym enrichment and PageRank tasks of *collection* in every namespace, and
        drop its queued rebuilds: they have no job or registered writer and would re-create its graph tables.

        The state entries go before the tasks are cancelled: a done-callback spawns the next run while its entry says
        ``pending``.
        """
        self._communities_pending_rebuild -= {key for key in self._communities_pending_rebuild if key[1] == collection}
        tasks = []
        for states in (self._rebuild_state, self._synonym_state, self._pagerank_state):
            for key in [key for key in states if key[1] == collection]:
                task = states.pop(key).task
                task.cancel()
                tasks.append(task)
        await asyncio.gather(*tasks, return_exceptions=True)

        # Only now: a cancelled rebuild releases its lock as it unwinds.
        from archon_search.community_builder import discard_rebuild_locks

        discard_rebuild_locks(collection)

    # ------------------------------------------------------------------
    # E2f BE-5: Synonym enrichment — scheduling, debounce, and run
    # ------------------------------------------------------------------

    def schedule_synonym_enrichment(self, collection: str, ns: str) -> None:
        """Schedule synonym enrichment for a (namespace, collection) pair.

        Called by ``SearchPipeline.on_synonym_edges_written`` callback after
        each ingest when ``config.graph.enrichment_auto = True``.

        Debounce (S12): if an enrichment task is already in-flight for this
        (ns, collection), set ``pending = True`` and return without spawning a
        new task.  The done-callback on the in-flight task will re-enqueue if
        pending is set.  This prevents duplicate concurrent enrichment tasks.

        After ``_run_synonym_enrichment`` writes synonym edges, ``(ns, collection)``
        is added to ``_communities_pending_rebuild`` so that the next maintenance
        pass triggers a community rebuild (S3/S4).

        ``pipeline.py`` calls this method via ``Callable`` only — no import of
        ``MaintenanceLoop``.
        """
        key = (ns, collection)
        if key in self._synonym_state:
            existing = self._synonym_state[key]
            if not existing.task.done():
                # Task still in-flight — set pending flag for re-enqueue, return.
                existing.pending = True
                return
            # Task completed; clear the entry and spawn a fresh one below.
            del self._synonym_state[key]

        task = asyncio.create_task(
            self._run_synonym_enrichment(collection, ns)
        )
        state = RebuildState(task=task, pending=False, completed=False)
        self._synonym_state[key] = state

        def _on_enrichment_done(t: asyncio.Task[Any]) -> None:
            try:
                exc = t.exception()
                if exc is not None:
                    logger.error(
                        "MaintenanceLoop: synonym enrichment failed for %s/%s: %s",
                        ns, collection, exc,
                    )
            except asyncio.CancelledError:
                pass

            if key in self._synonym_state:
                current = self._synonym_state[key]
                if current.pending:
                    current.pending = False
                    self.schedule_synonym_enrichment(collection, ns)
                else:
                    # Enrichment done, no re-enqueue pending — clear the state entry.
                    # Entry is only needed for debounce; once done, remove it to
                    # prevent unbounded growth of _synonym_state.
                    del self._synonym_state[key]

        task.add_done_callback(_on_enrichment_done)

    async def _run_synonym_enrichment(self, collection: str, ns: str) -> None:
        """Run synonym detection for a collection and write synonym_of edges.

        Algorithm:
        1. Check prerequisites (graph_store present, config available).
        2. Call AliasLoader.load(collection, ns) → (alias_edges, skip_pairs).
        3. Instantiate SynonymDetector with the graph_store and a stub embedder.
           (Name embeddings are pre-stored on GraphNode.name_embedding; the embedder
           is kept for forward-compatibility but is not called during detect().)
        4. Call detector.detect(collection, ns=ns, skip_pairs=skip_pairs) → list[GraphEdge].
        5. If any edges found (alias + ANN combined): call
           graph_store.write_graph(collection, [], all_edges, ns=ns),
           then add (ns, collection) to _communities_pending_rebuild.

        Errors are propagated to the caller (schedule_synonym_enrichment's done-callback
        logs them as ERROR).
        """
        if self._graph_store is None or self._graph_config is None:
            return

        from archon_search.alias_loader import AliasLoader
        from archon_search.config import SearchConfig
        from archon_search.embedder import Embedder
        from archon_search.synonym_detector import SynonymDetector

        # Step 1: Load manual alias edges and produce skip_pairs to exclude from ANN.
        # S319 race: this method runs as a background task scheduled by the
        # post-ingest callback.  When two documents contain the two alias
        # entities and are ingested concurrently, the background task may
        # execute before the second graph write completes — find_nodes_by_name
        # returns zero nodes for entities not yet persisted.  A single retry
        # after a grace period gives concurrent writes time to commit.
        alias_loader = AliasLoader(config=self._graph_config, graph_store=self._graph_store)
        try:
            alias_edges, skip_pairs = await alias_loader.load(collection, ns)
            if not alias_edges and self._graph_config.alias_file:
                await asyncio.sleep(0.5)
                alias_edges, skip_pairs = await alias_loader.load(collection, ns)
        except Exception:
            logger.warning(
                "MaintenanceLoop: AliasLoader.load() failed for %s/%s; proceeding with ANN only",
                ns, collection, exc_info=True,
            )
            alias_edges, skip_pairs = [], set()

        # Build a minimal SearchConfig shell carrying only the graph config.
        # SynonymDetector.detect() uses only config.graph.synonym_threshold,
        # so the other fields remain at defaults.
        cfg = SearchConfig()
        cfg.graph = self._graph_config

        # SynonymDetector requires an Embedder at __init__ (forward-compatibility).
        # detect() uses stored name_embedding only and never calls encode().
        class _NullEmbedderBackend:
            model_name: str = "null-embedder"
            is_warm: bool = False

            def encode(self, texts: list[str]) -> list[list[float]]:  # pragma: no cover
                raise NotImplementedError("SynonymDetector does not call embed() — stored name_embedding only")

        embedder = Embedder(_NullEmbedderBackend())

        detector = SynonymDetector(
            graph_store=self._graph_store,
            embedder=embedder,
            config=cfg,
        )
        # Pass skip_pairs so alias pairs are not duplicated as ANN edges.
        ann_edges = await detector.detect(collection, ns=ns, skip_pairs=skip_pairs)

        all_edges = alias_edges + ann_edges
        if all_edges:
            await self._graph_store.write_graph(
                collection, [], all_edges, ns=ns
            )
            logger.info(
                "MaintenanceLoop: wrote %d synonym_of edges (%d manual, %d ANN) for %s/%s",
                len(all_edges), len(alias_edges), len(ann_edges), ns, collection,
            )
            # Trigger community rebuild only when synonym edges were written.
            # Spurious rebuilds on every ingest are wasteful — Leiden is expensive.
            self._communities_pending_rebuild.add((ns, collection))

    def _drain_communities_pending_rebuild(self) -> None:
        """Drain ``_communities_pending_rebuild`` by spawning a community rebuild task
        for each pending (ns, collection) pair.

        Called once per maintenance pass in ``_run_one_pass``.  Producer is
        ``schedule_synonym_enrichment`` / ``_run_synonym_enrichment``, which only adds;
        this method is the only consumer that rebuilds (``stop_graph_work`` discards
        the entries of one collection).
        """
        if not self._communities_pending_rebuild:
            return

        # Snapshot and clear atomically before spawning to avoid re-processing
        # entries added by concurrent enrichment tasks during the loop.
        pending = set(self._communities_pending_rebuild)
        self._communities_pending_rebuild -= pending

        for ns, collection in pending:
            self._spawn_rebuild_task(ns, collection)
            logger.debug(
                "MaintenanceLoop: triggered community rebuild for %s/%s "
                "after synonym enrichment",
                ns, collection,
            )

    # ------------------------------------------------------------------
    # E2g BE-7: PageRank recompute — scheduling, debounce, and run
    # ------------------------------------------------------------------

    def schedule_pagerank_recompute(self, collection: str, ns: str) -> None:
        """Schedule a PageRank recompute for a (namespace, collection) pair.

        Called by ``SearchPipeline.on_defref_edges_written`` after any ingest
        that writes new code-symbol nodes/edges via the E2g BE-3 def/ref write
        (never for prose-only ingests that only wrote E1a co-occurrence edges).

        Debounce: mirrors ``schedule_synonym_enrichment`` exactly — if a
        recompute task is already in-flight for this (ns, collection), set
        ``pending = True`` and return without spawning a new task. The
        done-callback on the in-flight task re-enqueues if pending is set.

        ``pipeline.py`` calls this method via ``Callable`` only — no import of
        ``MaintenanceLoop``.
        """
        key = (ns, collection)
        if key in self._pagerank_state:
            existing = self._pagerank_state[key]
            if not existing.task.done():
                existing.pending = True
                return
            del self._pagerank_state[key]

        task = asyncio.create_task(
            self._run_pagerank_recompute(collection, ns)
        )
        state = RebuildState(task=task, pending=False, completed=False)
        self._pagerank_state[key] = state

        def _on_pagerank_done(t: asyncio.Task[Any]) -> None:
            try:
                exc = t.exception()
                if exc is not None:
                    logger.error(
                        "MaintenanceLoop: PageRank recompute failed for %s/%s: %s",
                        ns, collection, exc,
                    )
            except asyncio.CancelledError:
                pass

            if key in self._pagerank_state:
                current = self._pagerank_state[key]
                if current.pending:
                    current.pending = False
                    self.schedule_pagerank_recompute(collection, ns)
                else:
                    del self._pagerank_state[key]

        task.add_done_callback(_on_pagerank_done)

    async def _run_pagerank_recompute(self, collection: str, ns: str) -> None:
        """Compute and persist PageRank scores for a collection (E2g BE-7).

        No-op when ``graph_store`` is absent. Errors propagate to the caller
        (``schedule_pagerank_recompute``'s done-callback logs them as ERROR).
        """
        if self._graph_store is None:
            return

        from archon_search.pagerank_builder import PageRankBuilder

        builder = PageRankBuilder(self._graph_store)
        await builder.build(collection, ns)

    async def _run_failed_ingest_retry(self, health: dict[str, Any]) -> None:
        """Pass-level failed-ingest retry (BE-8).

        Called once per pass, after all per-collection policies complete.
        Processes ALL namespaces and collections. It contains no ``await``, so no route
        runs while it reads and changes the job store.

        Mutates ``health`` in-place; the caller (``_run_one_pass``) is responsible for
        persisting it. The attempt count is no loop state: it is the highest ``retry_count`` among
        the retries of the key's current submission, whatever their status
        (``_RetryKeyHistory.attempts_used``), so a new submission starts a new chain with the full
        ``retry_max_attempts``.

        Algorithm, per retry key ``(namespace, collection, source_path, glob_pattern)``
        (``_RetryKeyHistory`` summarises the key's jobs):
        1. Consider only FAILED base IngestJobs (``is_base_ingest``: not subclasses like ExportJob/MigrationJob);
           skip jobs where source_path == '' (pre-D5, inline and POST /collections/ ingests — log DEBUG) and
           jobs on a collection ``[maintenance].exclude`` names (DEBUG; neither retried nor expired).
        2. Superseded: a FAILED job that is not the key's latest job is skipped (DEBUG) — a
           newer retry is outstanding (PENDING/RUNNING) or settled (DONE/FAILED), or a client
           cancelled a newer job (``cancel_requested``). It is not marked seen, so the key's latest
           FAILED job is handled in the same pass; it stays FAILED until that chain ends (step 3)
           or the job store evicts it. A job with a folder pattern is also superseded by a newer job
           of the path without one, even after that job's chain ended (FAILED_EXPIRED): it stays
           FAILED until the job store evicts it.
        3. The key's latest FAILED job is retried or its chain ends (``_retry_or_end_chain``).
        4. Deduplicate: only ONE transition/re-enqueue per unique retry_key per pass.

        A collection that refuses writes (rebuilding for another model, or quarantined) is passed by: no job is
        created, no attempt is used and no chain ends; a later pass retries.
        """
        if not self._config.failed_ingest_retry:
            return

        all_jobs: list[Any] = self._job_store.list()

        jobs_by_key: dict[_RetryKey, list[Any]] = defaultdict(list)
        for job in all_jobs:
            if job.source_path:
                jobs_by_key[_retry_key(job)].append(job)
        histories = {key: _RetryKeyHistory.of(key, jobs_by_key) for key in jobs_by_key}

        now = datetime.now(UTC)
        # retry_max_age_hours=0 puts the cutoff at now, so every job is aged out: retry is disabled.
        cutoff = now - timedelta(hours=self._config.retry_max_age_hours)

        retried_collections: set[str] = set()
        seen_keys: set[_RetryKey] = set()

        for job in all_jobs:
            if not is_base_ingest(job) or job.status != JobStatus.FAILED:
                continue
            if not job.source_path:
                logger.debug("MaintenanceLoop: skipping pre-D5 FAILED job %s (no source_path)", job.job_id)
                continue
            retry_key = _retry_key(job)
            if retry_key in seen_keys:
                continue
            if self._is_excluded(job.namespace, job.collection):
                logger.debug(
                    "MaintenanceLoop: FAILED job %s for %s in excluded collection %s/%s; not retried",
                    job.job_id, job.source_path, job.namespace, job.collection,
                )
                seen_keys.add(retry_key)
                continue
            # No ``await`` between this and the retry's create(): a model change is admitted either before it, and
            # marked, or after it, and then finds the PENDING job.
            if self._search_store.model_switch.refuses_writes(job.collection):
                logger.debug("MaintenanceLoop: %s/%s refuses writes; not retried now", job.namespace, job.collection)
                seen_keys.add(retry_key)
                continue
            history = histories[retry_key]
            if self._is_superseded(job, history.latest):
                continue
            seen_keys.add(retry_key)
            if self._retry_or_end_chain(job, history, cutoff, health):
                retried_collections.add(f"{job.namespace}/{job.collection}")

        now_str = now.isoformat()
        for col_key in retried_collections:
            health.setdefault(col_key, dict(_EMPTY_HEALTH_ENTRY))["last_retry_at"] = now_str

    def _retry_or_end_chain(
        self, job: IngestJob, history: _RetryKeyHistory, cutoff: datetime, health: dict[str, Any]
    ) -> bool:
        """Retry *job*, the newest FAILED job of its key, or end the key's chain; True when a retry was attempted.

        Never retried — the chain ends (``_end_retry_chain``): a job ``_unretriable_reason`` names; a chain whose
        origin (``_RetryKeyHistory.origin_created``) is older than ``retry_max_age_hours`` (aged out); or one whose
        submission already used ``retry_max_attempts`` retries (``attempts_used``: exhausted). A key whose lineage
        has no usable created_at is skipped (WARNING). Otherwise the job is re-enqueued as attempt
        ``attempts_used + 1`` with its ``ingest_options`` and started (``_reenqueue_retry``) — True even when
        create() failed, which uses no attempt; a retry left PENDING with nothing to run it records
        ``RETRY_DISPATCH_FAILED_DETAIL`` as the collection's ``last_error``.
        """
        if (reason := _unretriable_reason(job)) is not None:
            self._end_retry_chain(job, history, reason)
            return False
        if history.origin_created is None:
            logger.warning(
                "MaintenanceLoop: FAILED job %s for %s in %s/%s has an unparseable "
                "created_at timestamp (%r); skipping",
                job.job_id, job.source_path, job.namespace, job.collection, job.created_at,
            )
            return False
        if history.origin_created < cutoff:
            self._end_retry_chain(
                job, history,
                f"has aged out (retries began {history.origin_created.isoformat()}, cutoff {cutoff.isoformat()})",
            )
            return False
        max_attempts = self._config.retry_max_attempts
        if history.attempts_used >= max_attempts:
            self._end_retry_chain(job, history, f"has reached max retry attempts ({max_attempts})")
            return False
        if self._reenqueue_retry(job, attempt=history.attempts_used + 1):
            col_key = f"{job.namespace}/{job.collection}"
            health.setdefault(col_key, dict(_EMPTY_HEALTH_ENTRY))["last_error"] = RETRY_DISPATCH_FAILED_DETAIL
        return True

    @staticmethod
    def _is_superseded(job: IngestJob, latest: IngestJob | None) -> bool:
        """True (logged at DEBUG) when *latest*, the newest superseding job of *job*'s retry key, is another job."""
        if latest is None or latest.job_id == job.job_id:
            return False
        logger.debug(
            "MaintenanceLoop: FAILED job %s for %s in %s/%s superseded by job %s (%s); not retried",
            job.job_id, job.source_path, job.namespace, job.collection, latest.job_id, latest.status.value,
        )
        return True

    def _end_retry_chain(self, job: IngestJob, history: _RetryKeyHistory, reason: str) -> None:
        """End *job*'s retry key for good: log *reason* (WARNING) and move every FAILED job of the key to
        FAILED_EXPIRED in this pass. Each write is best-effort: a failed one is logged (WARNING, with traceback) and
        the job stays FAILED for the next pass; a rejected transition (already handled or evicted) is logged at
        DEBUG."""
        logger.warning(
            "MaintenanceLoop: FAILED job %s for %s in %s/%s %s; transitioning its retry key's %d FAILED job(s) to "
            "FAILED_EXPIRED",
            job.job_id, job.source_path, job.namespace, job.collection, reason, len(history.failed),
        )
        for failed in history.failed:
            try:
                result = self._job_store.transition(
                    failed.job_id, from_statuses={JobStatus.FAILED}, to_status=JobStatus.FAILED_EXPIRED
                )
            except Exception:
                logger.warning(
                    "MaintenanceLoop: could not expire job %s; it stays FAILED until the next pass",
                    failed.job_id, exc_info=True,
                )
                continue
            if result is None:
                logger.debug(
                    "MaintenanceLoop: transition to FAILED_EXPIRED for job %s returned None — already handled or "
                    "evicted",
                    failed.job_id,
                )

    def _reenqueue_retry(self, job: IngestJob, *, attempt: int) -> bool:
        """Re-enqueue *job*'s ingest as a new ``source="maintenance"`` job — retry number *attempt* (its
        ``retry_count``), carrying *job*'s ``ingest_options`` — then start it (``_start_retry_job``); never raises.
        True when the retry is stranded (``_start_retry_job``).

        The options make the retry re-ingest as the original request did — without ``chunk_scopes`` its chunks would
        match every scope filter. A failed create() is logged (WARNING); nothing was created, so nothing is stranded.
        """
        try:
            retry_job = self._job_store.create(
                path=job.source_path,
                collection=job.collection,
                namespace=job.namespace,
                source="maintenance",
                ingest_options=job.ingest_options,
                retry_count=attempt,
            )
        except Exception as exc:  # noqa: BLE001 — re-enqueue failure is logged and reported as False; pass must survive
            logger.warning(
                "MaintenanceLoop: failed to re-enqueue job for %s in %s/%s: %s",
                job.source_path, job.namespace, job.collection, exc,
            )
            return False
        return self._start_retry_job(retry_job)

    def _start_retry_job(self, retry_job: IngestJob) -> bool:
        """Hand a re-enqueued PENDING retry job to ``dispatch_retry``; never raises. True when the job is stranded.

        A dispatch that raises would leave a PENDING job nothing runs, so the job is written FAILED
        (best-effort) with the sanitized ``RETRY_DISPATCH_FAILED_DETAIL``, which the next pass retries; the cause is
        logged only. When that write fails too, the job is stranded: it stays PENDING until a restart recovers it.
        """
        try:
            self._dispatch_retry(retry_job)
        except Exception:
            logger.exception("MaintenanceLoop: failed to dispatch retry job %s", retry_job.job_id)
            try:
                self._job_store.update(retry_job.job_id, status=JobStatus.FAILED, error=RETRY_DISPATCH_FAILED_DETAIL)
            except Exception:
                logger.exception("MaintenanceLoop: could not persist FAILED status for retry job %s", retry_job.job_id)
                return True
        return False

    # ------------------------------------------------------------------
    # Main pass
    # ------------------------------------------------------------------

    async def _run_one_pass(self) -> None:
        """Execute one full maintenance pass across all non-excluded collections.

        Per-collection processing:
        - Collect meta_chunk_count from store.
        - Run per-collection policies (FTS optimize, orphan cleanup) each wrapped
          in a per-policy try/except so a failure in one policy does not abort others.
        - Record last_error in collection health state on any unhandled exception.

        After all per-collection work: run _run_failed_ingest_retry() once.
        Then write the state file atomically.
        """
        now = datetime.now(UTC)
        now_str = now.isoformat()

        state = self._load_state()
        health: dict[str, Any] = state.get("collection_health", {})

        # Compute next_run_at for the state file.
        interval_hours = self._config.interval_hours
        if interval_hours > 0:
            next_run_at: str | None = (now + timedelta(hours=interval_hours)).isoformat()
        else:
            next_run_at = None

        # Discover all collections.
        try:
            collections = await self._search_store.list_collections()
        except Exception as exc:  # noqa: BLE001 — maintenance pass logs and aborts on any store failure instead of crashing the loop
            logger.error("MaintenanceLoop: list_collections failed during pass: %s", exc)
            return

        # Accumulate stale mention counts from per-collection GC runs.
        per_collection_stale_counts: list[int] = []

        for info in collections:
            col = info.name
            ns = info.namespace
            key = f"{ns}/{col}"

            if self._is_excluded(ns, col):
                logger.debug("MaintenanceLoop: skipping excluded collection %s", key)
                continue

            # Initialise or carry over health entry for this collection.
            col_health: dict[str, Any] = health.get(key, dict(_EMPTY_HEALTH_ENTRY))
            col_health["last_error"] = None

            # Collect O(1) metadata values.
            meta_chunk_count = 0
            mutations_since_recompute = 0
            try:
                meta = await self._search_store.get_collection_meta(col, ns)
                if meta is not None:
                    meta_chunk_count = meta.chunk_count
                    mutations_since_recompute = meta.mutations_since_recompute
            except Exception as exc:  # noqa: BLE001 — per-collection metadata failure is logged; pass continues
                logger.warning(
                    "MaintenanceLoop: get_collection_meta failed for %s: %s", key, exc
                )

            col_health["meta_chunk_count"] = meta_chunk_count
            col_health["mutations_since_recompute"] = mutations_since_recompute

            # Expose current collection's health dict to per-policy methods so they
            # can update it (e.g. fts_optimized_at, orphans_removed_last_run).
            self._current_health = col_health

            # Per-policy try/except: failures in one policy do not abort others.
            # Each runs in this order, with a fixed log label and the ``last_error``
            # its failure records; a later failure overwrites an earlier one (graph
            # GC runs separately: it is gated and returns a count).
            collection_policies = (
                (_FTS_OPTIMIZE, self._run_fts_optimize, FTS_OPTIMIZE_FAILED_DETAIL),
                (_ORPHAN_CLEANUP, self._run_orphan_cleanup, ORPHAN_CLEANUP_FAILED_DETAIL),
                (_EXPIRED_CHUNK_PRUNING, self._run_expired_chunk_pruning, EXPIRED_CHUNK_PRUNING_FAILED_DETAIL),
            )
            for label, policy, failed_detail in collection_policies:
                try:
                    await policy(col, ns)
                except StoreRebuildingError as exc:  # rebuilding or quarantined: nothing failed
                    logger.debug("MaintenanceLoop: %s passed %s by: %s", label, key, exc)
                except Exception:
                    logger.exception("MaintenanceLoop: %s failed for %s", label, key)
                    col_health["last_error"] = failed_detail

            if self._graph_gc_active:
                try:
                    per_collection_stale_counts.append(
                        await self._run_collection_graph_gc(col, ns, col_health)
                    )
                except Exception:
                    logger.exception("MaintenanceLoop: %s failed for %s", _GRAPH_GC, key)
                    col_health["last_error"] = GRAPH_GC_FAILED_DETAIL
            else:
                # GC is off, but a community rebuild (e.g. drained after synonym
                # enrichment) may have finished; consuming it clears the flag.
                rebuild_consumed = self._consume_completed_rebuild(ns, col)
                if rebuild_consumed:
                    col_health["communities_invalidated"] = False

            health[key] = col_health

        # S513: empty collections have metadata but no LanceDB table, so
        # list_collections() does not return them.  Consult collection metadata
        # to ensure every known collection gets a health entry.
        visited_keys: set[str] = {f"{i.namespace}/{i.name}" for i in collections}
        try:
            all_meta = await self._search_store.get_all_collections_meta()
            for meta in all_meta:
                meta_key = f"{meta.namespace}/{meta.name}"
                if meta_key in visited_keys:
                    continue
                if self._is_excluded(meta.namespace, meta.name):
                    continue
                col_health = health.get(meta_key, dict(_EMPTY_HEALTH_ENTRY))
                col_health["last_error"] = None
                col_health["meta_chunk_count"] = meta.chunk_count
                col_health["mutations_since_recompute"] = meta.mutations_since_recompute
                health[meta_key] = col_health
        except Exception as exc:  # noqa: BLE001 — health back-fill is best-effort; pass continues on any store failure
            logger.warning(
                "MaintenanceLoop: get_all_collections_meta failed; "
                "empty collections may lack health entries: %s",
                exc,
            )

        # After the per-collection loop, record the timestamp of the prune pass when
        # the policy is enabled; preserve the previous value when disabled.
        if self._config.prune_expired_chunks:
            last_expired_pruned_at: str | None = now_str
        else:
            last_expired_pruned_at = state.get("last_expired_pruned_at")

        # Record last_graph_gc_at and the SUM of per-collection stale counts only when
        # graph GC ran; otherwise preserve the cached values from the last GC pass.
        # The spec requires SUM — not last-collection-wins, average, or max.
        last_graph_gc_at: str | None = state.get("last_graph_gc_at")
        stale_mention_count: int = state.get("stale_mention_count", 0)
        if self._graph_gc_active:
            last_graph_gc_at = now_str
            stale_mention_count = sum(per_collection_stale_counts)

        # E2f BE-5: drain _communities_pending_rebuild — spawn community rebuild tasks
        # for any (ns, collection) pair added by synonym enrichment since the last pass.
        # This is separate from the GC-triggered rebuild path (_run_graph_gc) and runs
        # once per pass regardless of which collections had enrichment.
        try:
            self._drain_communities_pending_rebuild()
        except Exception as exc:  # noqa: BLE001 — community-rebuild drain failure is logged; pass must still finish and save state
            logger.error("MaintenanceLoop: _drain_communities_pending_rebuild failed: %s", exc)

        # Pass-level version cleanup: the collection-meta table is rewritten by every ingest batch and
        # no per-collection policy touches it, so superseded table versions accumulate on disk.
        await self._run_version_cleanup()

        # Pass-level retry (once per pass, after all per-collection work).
        # Passes the pass-level health dict so the method mutates it in-place;
        # no internal save is done by the method.
        try:
            await self._run_failed_ingest_retry(health)
        except Exception as exc:  # noqa: BLE001 — retry failure is logged; pass must still finish and save state
            logger.error("MaintenanceLoop: _run_failed_ingest_retry failed: %s", exc)

        # Write state atomically.
        new_state: dict[str, Any] = {
            "last_run_at": now_str,
            "next_run_at": next_run_at,
            "collection_health": health,
            "last_expired_pruned_at": last_expired_pruned_at,
            "last_graph_gc_at": last_graph_gc_at,
            "stale_mention_count": stale_mention_count,
        }
        self._save_state(new_state)

    # ------------------------------------------------------------------
    # Trigger loop
    # ------------------------------------------------------------------

    async def _trigger_loop(self) -> None:
        """Single trigger loop.

        ``interval_hours > 0``: uses ``asyncio.wait_for(_trigger_event.wait(),
        timeout=interval_seconds)`` — catches ``asyncio.TimeoutError`` to fire a
        scheduled pass; event being set fires an immediate pass.

        ``interval_hours == 0``: waits indefinitely (``timeout=None``) on
        ``_trigger_event`` — only manual triggers via ``POST /maintenance/trigger``
        will fire a pass.
        """
        interval_hours = self._config.interval_hours
        interval_seconds: float | None = (
            interval_hours * _SECONDS_PER_HOUR if interval_hours > 0 else None
        )

        while True:
            try:
                await asyncio.wait_for(
                    self._trigger_event.wait(),
                    timeout=interval_seconds,
                )
            except TimeoutError:
                # Scheduled interval elapsed.
                pass

            await self._run_one_pass()
            self._trigger_event.clear()

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    async def run(self) -> None:
        """Run the trigger loop. Cancellable on server shutdown; the community rebuilds it spawned end with it."""
        try:
            await self._trigger_loop()
        finally:
            await self._cancel_rebuilds()

    async def _cancel_rebuilds(self) -> None:
        """Cancel and await every in-flight community rebuild: they call the shared graph client, which the server
        closes right after, and a cleared ``pending`` flag keeps a done-callback from respawning one."""
        tasks = [state.task for state in self._rebuild_state.values() if not state.task.done()]
        for state in self._rebuild_state.values():
            state.pending = False
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
