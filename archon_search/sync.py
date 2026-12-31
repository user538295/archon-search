"""RAG collection synchronisation utilities."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum, auto
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from archon_search._durable_io import atomic_write_json, ensure_private_dir
from archon_search.constants import DEFAULT_NAMESPACE
from archon_search.embedder import Embedder, make_embedder
from archon_search.store import (
    StoreBusyError,
    is_valid_collection_name,
    other_spelling_in,
    refresh_fts,
)
from archon_search.torch_runtime import AUTO_DEVICE

if TYPE_CHECKING:
    from archon_search.collection_meta import CollectionMeta
    from archon_search.config import SearchConfig
    from archon_search.jobs.store import JobStore
    from archon_search.pipeline import SearchPipeline
    from archon_search.progress import (
        CollectionProgress,
        IndexingState,
        IndexingStateStore,
    )
    from archon_search.store import SearchStore

logger = logging.getLogger(__name__)

_LEGACY_COLLECTION = "archon-history"
_DEFAULT_SESSIONS_NAME = "sessions"
_HASH_SUFFIX_LENGTH = 6
_MANIFEST_FILE = "sync_manifest.json"
_FOLDER_NAMES_FILE = "folder_names.json"


def _file_key(file: Path) -> str:
    """The key an added folder's snapshot and indexing record hold *file* under."""
    return str(file.resolve())


def collection_sync_failed_detail(name: str) -> str:
    """Wire-facing error for a collection whose sync raised.

    It is both ``SyncResult.errors`` (``POST /sync`` job ``result["errors"]``) and
    ``CollectionProgress.error`` (``GET /status`` ``collections[].error`` and
    ``GET /indexing-state`` ``collections.<name>.error``). The caught
    exception's message may embed internals (LanceDB / model / OSError paths), so it goes
    to the server log only; the collection name is already public on ``GET /collections``.
    """
    return f"sync of collection {name!r} failed; see the server log for details"


def collection_sync_busy_detail(name: str) -> str:
    """Wire-facing error for a collection the sync did not write because another write was using it.

    Its collection lock was not acquired in time or was held, or a job may still write it. It is ``SyncResult.errors``
    (``POST /sync`` job ``result["errors"]``) only: the sync leaves the collection as it was until the next one.
    """
    return f"sync of collection {name!r} skipped: the collection is busy with another write; the next sync retries it"


def collection_drop_deferred_detail(name: str) -> str:
    """Wire-facing error for a collection gone from the config that the sync did not drop.

    A job or a registered writer (an MCP ingest, another sync) may still write it, or its lock was not acquired in
    time; it stays in the manifest, so the next sync retries the drop.
    """
    return f"collection {name!r} is no longer configured but was not removed: it is busy; the next sync retries"


def path_to_collection_name(path: str) -> str:
    """Derive a deterministic, sanitized LanceDB collection name from a filesystem path.

    Rules:
    - Expand ``~`` and resolve to absolute path.
    - Use the last path component (``Path.name``) as the raw name.
    - Sanitize: lowercase, replace non-alphanumeric runs with ``_``,
      strip leading/trailing ``_``.
    - Fall back to ``"collection"`` if the result is empty.

    This function is collision-unaware by design.  Collision resolution is
    applied in :func:`configured_collection_paths`.
    """
    resolved = Path(path).expanduser().resolve()
    name = resolved.name.lower()
    name = re.sub(r"[^a-z0-9]+", "_", name).strip("_")
    return name or "collection"


def _sanitize(raw: str) -> str:
    """Sanitize a string into a valid collection name fragment."""
    name = raw.lower()
    name = re.sub(r"[^a-z0-9]+", "_", name).strip("_")
    return name or "collection"


def _name_at_depth(resolved_path: str, depth: int) -> str:
    """Build a collection name using `depth` path components from the right."""
    parts = Path(resolved_path).parts
    components = parts[-depth:] if depth <= len(parts) else parts
    return _sanitize("_".join(components))


def _lengthen_clashing_names(resolved_paths: list[str], names: list[str]) -> None:
    """Give clashing names more path components, in place, until all differ or the paths run out."""
    max_depth = max((len(Path(p).parts) for p in resolved_paths), default=1)
    depth = 1
    while depth <= max_depth and len(set(names)) < len(names):
        # Find collision groups and increase depth for colliders
        seen: dict[str, int] = {}
        for i, name in enumerate(names):
            if name in seen:
                # collision — increase depth for both
                prev_i = seen[name]
                names[i] = _name_at_depth(resolved_paths[i], depth + 1)
                names[prev_i] = _name_at_depth(resolved_paths[prev_i], depth + 1)
            else:
                seen[name] = i
        depth += 1


def _hashed_name(resolved_path: str, length: int) -> str:
    """Return the folder's base name plus ``length`` characters of the hash of its path."""
    digest = hashlib.sha1(resolved_path.encode()).hexdigest()
    return f"{path_to_collection_name(resolved_path)}_{digest[:length]}"


def _hash_clashing_names(resolved_paths: list[str], names: list[str]) -> None:
    """Rename, in place, every entry of a still-clashing name to its base name plus a hash of its path."""
    if len(set(names)) == len(names):
        return
    name_to_indices: dict[str, list[int]] = {}
    for i, name in enumerate(names):
        name_to_indices.setdefault(name, []).append(i)
    for group_indices in name_to_indices.values():
        if len(group_indices) > 1:
            for i in group_indices:
                names[i] = _hashed_name(resolved_paths[i], _HASH_SUFFIX_LENGTH)


def _resolve_unique(paths: Iterable[str]) -> list[str]:
    """Return the resolved form of ``paths``, each once, in first-seen order."""
    return list(dict.fromkeys(str(Path(p).expanduser().resolve()) for p in paths))


def _warn_bad_name_file(path: Path, message: str, *args: object) -> None:
    """Warn about a bad name file once per state of the file: the files are read on every name lookup."""
    # At the point of use: CLI start-up imports this module and must not load the LLM client package.
    from archon_search.llm_client.once_per_process import warn_once

    try:
        stat = path.stat()
        state = f"{stat.st_ino}:{stat.st_mtime_ns}:{stat.st_size}"
    except OSError:
        state = "unknown"
    warn_once(logger, f"name_file:{path}:{state}", message, *args)


def _read_name_map(path: Path) -> dict[str, str]:
    """Return the string entries of the JSON object in *path*.

    ``{}`` when the file is absent. A file that is unreadable or holds no JSON object also reads as ``{}``, and an
    entry whose value is not a string is left out; both are warned about.
    """
    return _read_name_map_or_none(path) or {}


def _read_name_map_or_none(path: Path) -> dict[str, str] | None:
    """As :func:`_read_name_map`, but ``None`` when no JSON object could be read from *path*."""
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:  # ValueError covers undecodable bytes and corrupt JSON
        _warn_bad_name_file(path, "Could not read %s: %s", path, exc)
        return None
    if not isinstance(data, dict):
        _warn_bad_name_file(path, "Ignoring %s: it is not a JSON object", path)
        return None
    entries = {key: value for key, value in data.items() if isinstance(value, str)}
    if len(entries) < len(data):
        _warn_bad_name_file(path, "Ignoring the entries of %s whose value is not a string", path)
    return entries


def _lengthen_held_name(resolved_path: str, derived: str, held: set[str]) -> str:
    """Return a name for ``resolved_path`` not in ``held``: more components than ``derived`` has, else a hash."""
    depths = range(1, len(Path(resolved_path).parts) + 1)
    # A hashed ``derived`` is no depth's name: every longer depth is then open.
    derived_depth = next((d for d in depths if _name_at_depth(resolved_path, d) == derived), 1)
    for depth in depths[derived_depth:]:
        name = _name_at_depth(resolved_path, depth)
        if name not in held:
            return name
    return next(
        name
        for length in range(_HASH_SUFFIX_LENGTH, hashlib.sha1().digest_size * 2 + 1)
        if (name := _hashed_name(resolved_path, length)) not in held
    )


def _name_resolved(
    resolved_paths: list[str], db_dir: Path, held_names: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Return {collection_name: resolved_path} for distinct resolved paths, in their order. Writes nothing.

    ``held_names`` ({resolved path: name}) count as recorded.

    A path takes its name in ``<db_dir>/folder_names.json``, else the first one ``<db_dir>/sync_manifest.json`` holds
    for it, else the derived one: folders whose names clash take more path components, then a hash of the path. All
    recorded names are taken before any manifest name, and those before any derived one; no name is given twice.
    """
    if not resolved_paths:
        return {}
    recorded = _read_name_map(db_dir / _FOLDER_NAMES_FILE)
    if held_names:
        recorded |= held_names
    manifest_names: dict[str, str] = {}
    manifest_path = sync_manifest_path(db_dir)
    for name, path in _read_name_map(manifest_path).items():
        if name == _LEGACY_COLLECTION:
            continue
        try:
            resolved = str(Path(path).expanduser().resolve())
        except (OSError, RuntimeError, ValueError) as exc:  # an unknown ``~user``, a NUL byte
            _warn_bad_name_file(manifest_path, "Ignoring the path of %r in the sync manifest: %s", name, exc)
            continue
        manifest_names.setdefault(resolved, name)

    names: dict[str, str] = {}
    held: set[str] = set()
    for source in (recorded, manifest_names):
        for path in resolved_paths:
            name = source.get(path)
            if path not in names and name is not None and name not in held:
                names[path] = name
                held.add(name)

    unnamed = [path for path in resolved_paths if path not in names]
    if unnamed:
        # The clash rule runs over all the paths, so a new folder is told apart from an already named one.
        derived = [path_to_collection_name(p) for p in resolved_paths]
        _lengthen_clashing_names(resolved_paths, derived)
        _hash_clashing_names(resolved_paths, derived)
        derived_names = dict(zip(resolved_paths, derived))
        clashing: list[str] = []
        for path in unnamed:
            if derived_names[path] in held:
                clashing.append(path)
            else:
                names[path] = derived_names[path]
                held.add(names[path])
        for path in clashing:
            names[path] = _lengthen_held_name(path, derived_names[path], held)
            held.add(names[path])
    return {names[path]: path for path in resolved_paths}


def _db_dir(db_path: str | Path) -> Path:
    return Path(db_path).expanduser()


def configured_collection_paths(config: SearchConfig) -> dict[str, str]:
    """Return {collection_name: resolved_path} over the pinned then the plain folders of ``config``."""
    paths = _resolve_unique((*config.pinned_collections, *config.collections))
    return _name_resolved(paths, _db_dir(config.db_path))


def _resolvable_folder_names(config: SearchConfig, *, warn: bool = True) -> dict[str, str]:
    """:func:`configured_collection_paths` over the folders that resolve; each other one is left out, logged if *warn*."""
    resolved: dict[str, None] = {}
    for path in (*config.pinned_collections, *config.collections):
        try:
            resolved[str(Path(path).expanduser().resolve())] = None
        except (OSError, RuntimeError, ValueError) as exc:  # an unknown ``~user``, a NUL byte
            if warn:
                logger.warning("Configured folder %r cannot be resolved and has no collection name: %s", path, exc)
    return _name_resolved(list(resolved), _db_dir(config.db_path))


def reserve_configured_names(store: SearchStore, config: SearchConfig) -> None:
    """Give *store* the names of the configured folders, which only ``default`` may create a collection under.

    Never raises: a path that cannot be resolved is logged and left out, so the other folders' names stay reserved, and
    any other failure is logged and keeps the names the store already has.
    """
    try:
        store.set_reserved_collection_names(_resolvable_folder_names(config))
    except Exception:
        logger.warning("Could not reserve the configured folder names", exc_info=True)


def first_listed_collection_name(config: SearchConfig) -> str | None:
    """The collection name of the first folder of ``config.collections`` that resolves; None with no such folder.

    Never raises: the server's startup asks for it. An unresolvable folder is not logged here:
    :func:`reserve_configured_names` does that.
    """
    try:
        names = {path: name for name, path in _resolvable_folder_names(config, warn=False).items()}
        for folder in config.collections:
            with contextlib.suppress(OSError, RuntimeError, ValueError):
                return names.get(str(Path(folder).expanduser().resolve()))
    except Exception:
        logger.warning("Could not name the first configured folder", exc_info=True)
    return None


def pinned_collection_names(config: SearchConfig) -> list[str]:
    """Return the names :func:`configured_collection_paths` gives the pinned folders, in pinned config order."""
    if not config.pinned_collections:
        return []
    # The plain folders are named too: a clash with one of them lengthens a pinned folder's name.
    path_to_name = {path: name for name, path in configured_collection_paths(config).items()}
    return [path_to_name[path] for path in _resolve_unique(config.pinned_collections)]


class AddRefusal(Enum):
    """Why a folder cannot be added under its collection name. Never equal to a name, which is a ``str``."""

    NAME_TAKEN = auto()
    NAME_INVALID = auto()


def added_collection_name(
    config: SearchConfig, folder_path: str, stored_names: Collection[str], table_names: Collection[str] = ()
) -> str | AddRefusal:
    """Return the name adding the folder ``folder_path`` (in neither config list yet) saves, or why it is refused.

    ``stored_names`` are the stored collections of all namespaces and ``table_names`` the tables: a folder may be added
    over a table without a row, but no name is added that a row or a table holds in another letter case. Writes nothing.
    """
    [added_path] = _resolve_unique((folder_path,))
    # The configured folders keep the names they have, recorded or not.
    current = {path: name for name, path in configured_collection_paths(config).items()}
    paths = _resolve_unique((*config.pinned_collections, *config.collections, added_path))
    named = _name_resolved(paths, _db_dir(config.db_path), current)
    name = next(name for name, path in named.items() if path == added_path)
    if not is_valid_collection_name(name):
        return AddRefusal.NAME_INVALID
    if name in stored_names or other_spelling_in(name, stored_names, table_names) is not None:
        return AddRefusal.NAME_TAKEN
    return name


def _write_folder_names(db_dir: Path, record: dict[str, str]) -> None:
    """Replace the name record ({resolved path: name}); a failure is logged, never raised."""
    try:
        ensure_private_dir(db_dir)
        atomic_write_json(db_dir / _FOLDER_NAMES_FILE, record)
    except OSError as exc:
        logger.warning("Could not write %s: %s", db_dir / _FOLDER_NAMES_FILE, exc)


def remember_folder_names(config: SearchConfig) -> None:
    """Record the name of every configured folder and drop the folders ``config`` no longer holds."""
    record = {path: name for name, path in configured_collection_paths(config).items()}
    _write_folder_names(_db_dir(config.db_path), record)


def record_folder_names(db_path: str | Path, names: dict[str, str]) -> None:
    """Merge ``names`` ({resolved path: name}) into the name record; drops nothing, and writes only a change."""
    db_dir = _db_dir(db_path)
    record = _read_name_map(db_dir / _FOLDER_NAMES_FILE)
    merged = record | names
    if merged != record:
        _write_folder_names(db_dir, merged)


def forget_folder_name(db_path: str | Path, resolved_path: str) -> None:
    """Drop ``resolved_path`` from the name record."""
    db_dir = _db_dir(db_path)
    record = _read_name_map(db_dir / _FOLDER_NAMES_FILE)
    if record.pop(resolved_path, None) is not None:
        _write_folder_names(db_dir, record)


class _Changes(NamedTuple):
    """The file changes of one collection, with the recorded progress and meta row they were detected from."""

    entry: CollectionProgress | None
    meta: CollectionMeta | None
    file_mtimes: dict[str, float]
    new_files: list[Path]
    changed_files: list[Path]
    deleted_paths: list[str]
    force_reindex: bool

    @property
    def pending(self) -> bool:
        return bool(self.new_files or self.changed_files or self.deleted_paths)


@dataclass
class SyncResult:
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)


def manifest_lookup_by_path(manifest_path: Path, resolved_path: str) -> str | None:
    """Return collection name for path, or None. Used by CLI commands."""
    if not manifest_path.exists():
        return None
    manifest: dict[str, str] = json.loads(manifest_path.read_text())
    for col_name, src_path in manifest.items():
        if str(Path(src_path).expanduser().resolve()) == resolved_path:
            return col_name
    return None


def sync_manifest_path(db_path: str | Path) -> Path:
    """Return the path of the folder sync's manifest, ``{collection_name: path}``, of the store at ``db_path``."""
    return _db_dir(db_path) / _MANIFEST_FILE


def manifest_remove_entry(manifest_path: Path, col_name: str) -> None:
    """Remove col_name from manifest JSON. Best-effort: a failed write is logged, never raised.

    A manifest that is absent, unreadable or holds no JSON object is left as it is. Every other entry is kept as read.
    """
    try:
        data = json.loads(manifest_path.read_text())
    except (OSError, ValueError):  # ValueError covers undecodable bytes and corrupt JSON
        return
    if not isinstance(data, dict) or col_name not in data:
        return
    del data[col_name]
    try:
        atomic_write_json(manifest_path, data)
    except OSError as exc:
        logger.warning("Could not write %s: %s", manifest_path, exc)


class SearchCollectionSync:
    """Synchronises LanceDB collections with a declarative list of filesystem paths."""

    def __init__(
        self,
        pipeline: SearchPipeline,
        state_store: IndexingStateStore | None = None,
        pinned_collections: list[str] | None = None,
        chunk_size: int = 0,
        auto_reindex_on_chunk_size_change: bool = False,
        device: str = AUTO_DEVICE,
        job_store: JobStore | None = None,
        configured_paths: Callable[[], Iterable[str]] | None = None,
    ) -> None:
        """
        *job_store* is consulted before the sync writes a collection or drops one gone from the config
        (``JobStore.find_active_collection_job``, as ``DELETE /collections/{name}`` does); without it only registered
        writers refuse a drop. *configured_paths* returns the paths the live config holds now: a collection whose
        name those paths no longer give its folder — ``DELETE /collections/{name}`` removed it after the sync's list
        was taken, and it may since have been added under another name — is not written. Without it the sync's own list
        is trusted.
        """
        self._pipeline = pipeline
        self._state_store = state_store
        self._pinned_collections = pinned_collections or []
        self._collection_locks: dict[str, asyncio.Lock] = {}
        self._chunk_size = chunk_size
        self._auto_reindex_on_chunk_size_change = auto_reindex_on_chunk_size_change
        # [database].device for the per-collection embedders built below — without it the
        # re-embed path would silently use the default device instead of the configured one.
        self._device = device
        self._job_store = job_store
        self._configured_paths = configured_paths

    async def sync(
        self,
        collections: list[str],
        progress_cb: Callable[[int, int], None | Awaitable[None]] | None = None,
    ) -> SyncResult:
        """Synchronise LanceDB collections with the given filesystem paths.

        Steps:
        0. Run migration: archon-history → sessions if needed; get existing collections from the store.
        1. Build desired: {collection_name: resolved_path}.
        3. Load manifest → managed_names.
        4. Drop undesired managed collections (not one a job or writer may still write: it stays managed and the next
           sync retries).
        5. Record skipped (unmanaged, not in desired).
        6. Ingest new collections.
        6.5. Resume incomplete existing collections.
        7. Apply the file changes of the other existing collections.
        8. Unchanged = those with no change.
        9. Update manifest atomically, keeping no name the live config no longer gives its folder.

        Each collection's write runs as a registered writer of that collection (``SearchStore.collection_writer``),
        for that write only, and is skipped when the live config no longer maps its name to its path, or (reported in
        ``errors``) while another write is using the collection — see :meth:`_write_collection`.
        ``DELETE /collections/{name}`` therefore refuses while the collection is being written, and a collection it
        removed before the sync reached it is not re-created.

        A write embeds with the model the collection's record names once the writer is registered (the global model
        without a record). One whose record cannot be read, or whose model cannot be loaded, writes nothing and is
        reported in ``errors``, so the next sync retries it.
        """
        from archon_search.progress import CollectionProgress, IndexingStatus

        result = SyncResult()
        store = self._pipeline.store
        manifest_path = sync_manifest_path(store._db_path)

        # Crash recovery: reset stale IN_PROGRESS → PENDING
        self._reset_stale_in_progress()

        # Step 0: migration
        existing_info = await store.list_collections()
        existing: set[str] = {c.name for c in existing_info}
        await self._maybe_migrate(store, existing, manifest_path)
        # Refresh after potential migration
        existing_info = await store.list_collections()
        existing = {c.name for c in existing_info}

        # Build a name→namespace lookup from stored meta so ingest/delete calls use the
        # correct namespace for each collection rather than always defaulting to 'default'.
        all_meta = await store.get_all_collections_meta()
        name_to_ns: dict[str, str] = {m.name: m.namespace for m in all_meta}
        name_to_chunk_count: dict[str, int] = {c.name: c.chunk_count for c in existing_info}

        # Step 1: build desired {name: resolved_path}
        desired = self.build_desired(collections)

        # Step 3: load manifest
        manifest = self._load_manifest(manifest_path)
        managed_names = set(manifest)

        # Step 4: drop (existing ∩ managed) - desired
        to_remove = (existing & managed_names) - desired.keys()
        deferred_drops: set[str] = set()
        for name in to_remove:
            try:
                dropped = await self._drop_if_idle(name, name_to_ns.get(name, DEFAULT_NAMESPACE))
            except KeyError:
                logger.warning(
                    "Collection %r in manifest but not in LanceDB; skipping drop", name
                )
                result.errors.append(
                    f"Collection {name!r} in manifest but not in LanceDB; skipping drop"
                )
                continue
            if dropped:
                result.removed.append(name)
                # Clean removed collection from state
                self._safe_state_remove(name)
            else:
                result.errors.append(collection_drop_deferred_detail(name))
                deferred_drops.add(name)

        # Step 5: skipped = existing - managed_names - desired
        skipped = existing - managed_names - desired.keys()
        result.skipped.extend(sorted(skipped))

        # Managed names not written because another write was using them; they stay in the manifest (step 9).
        busy: set[str] = set()

        # Step 6: ingest new collections
        to_add = desired.keys() - existing
        successfully_added: set[str] = set()
        sorted_to_add = self._sort_ingestion_order(to_add, desired)
        for name in sorted_to_add:
            path_str = desired[name]
            p = Path(path_str)
            if not p.exists():
                result.errors.append(f"path does not exist: {path_str}")
                continue
            still_configured, error = await self._write_collection(
                name,
                path_str,
                partial(
                    self._ingest_collection,
                    name, p, progress_cb, CollectionProgress, IndexingStatus,
                    namespace=name_to_ns.get(name, DEFAULT_NAMESPACE),
                ),
                namespace=name_to_ns.get(name, DEFAULT_NAMESPACE),
            )
            if not still_configured:
                continue
            if error is None:
                result.added.append(name)
                successfully_added.add(name)
            else:
                result.errors.append(error)
                if error == collection_sync_busy_detail(name):
                    busy.add(name)

        # Step 6.5: resume incomplete existing collections
        to_resume: set[str] = set()
        existing_and_desired = existing & desired.keys()
        for name in existing_and_desired:
            try:
                state = self._state_store.read() if self._state_store else None
                if state and name in state.collections and state.collections[name].status != IndexingStatus.DONE:
                    to_resume.add(name)
            except Exception:  # noqa: BLE001, S110 — state read failure is treated as DONE (collection not resumed)
                pass

        for name in sorted(to_resume):
            path_str = desired[name]
            p = Path(path_str)
            if not p.exists():
                result.errors.append(f"path does not exist: {path_str}")
                continue
            still_configured, error = await self._write_collection(
                name,
                path_str,
                partial(
                    self._ingest_collection,
                    name, p, progress_cb, CollectionProgress, IndexingStatus,
                    namespace=name_to_ns.get(name, DEFAULT_NAMESPACE),
                ),
                namespace=name_to_ns.get(name, DEFAULT_NAMESPACE),
            )
            if not still_configured:
                continue
            if error is None:
                result.added.append(name)
                successfully_added.add(name)
            else:
                result.errors.append(error)
                if error == collection_sync_busy_detail(name):
                    busy.add(name)

        # Step 7: check existing DONE collections for file changes
        # (only when state_store is available; without it we can't track mtimes)
        to_check = existing_and_desired - to_resume
        to_update: set[str] = set()
        successfully_updated: set[str] = set()
        if self._state_store is not None:
            sorted_to_check = self._sort_ingestion_order(to_check, desired)
            # Read state once for all Step 7 collections (avoids O(n) JSON reads)
            state = self._state_store.read()
            for name in sorted_to_check:
                path_str = desired[name]
                p = Path(path_str)
                if not p.exists():
                    result.errors.append(f"path does not exist: {path_str}")
                    continue
                _ns = name_to_ns.get(name, DEFAULT_NAMESPACE)
                try:
                    meta = await store.get_collection_meta(name, _ns)
                except Exception:
                    logger.exception("Sync of collection %r skipped: its record could not be read", name)
                    to_update.add(name)  # neither unchanged nor managed
                    result.errors.append(collection_sync_failed_detail(name))
                    continue
                changes = self._detect_changes(name, p, meta, state)
                if changes.pending:
                    to_update.add(name)
                    still_configured, error = await self._write_collection(
                        name,
                        path_str,
                        partial(
                            self._apply_detected_changes,
                            name, p, _ns, changes, progress_cb,
                            stored_chunks=name_to_chunk_count.get(name, 0),
                        ),
                        namespace=_ns,
                    )
                    if not still_configured:
                        continue  # in to_update, so neither unchanged nor managed
                    if error is None:
                        result.updated.append(name)
                        successfully_updated.add(name)
                    else:
                        result.errors.append(error)
                        if error == collection_sync_busy_detail(name):
                            busy.add(name)

        # Step 8: unchanged
        unchanged = to_check - to_update
        result.unchanged.extend(sorted(unchanged))

        # Step 9: update manifest atomically. A DELETE made while this sync ran must stay: a name the live config no
        # longer gives its folder is left out, and so is a deferred drop or busy skip whose entry the DELETE already
        # removed.
        # No await from here to the write, so no DELETE can fall between the check and the write.
        live = None if self._configured_paths is None else self.build_desired(list(self._configured_paths()))
        new_manifest = {
            name: path_str
            for name, path_str in desired.items()
            if (name in successfully_added or name in unchanged or name in successfully_updated)
            and (live is None or live.get(name) == path_str)
        }
        retained = deferred_drops | busy
        if retained:
            on_disk = _read_name_map_or_none(manifest_path)
            # An unreadable manifest says nothing about a DELETE: keep what the sync started with.
            kept = manifest if on_disk is None else on_disk
            new_manifest.update((name, kept[name]) for name in retained & kept.keys())
        self._write_manifest(manifest_path, new_manifest)

        return result

    async def sync_collection(self, collection_name: str, source_path: Path) -> None:
        """Perform a watch-triggered incremental sync for a single collection.

        Call it once registered as a writer of *collection_name*: the record read here names the model it embeds with.
        Nothing is written when the record cannot be read or that model cannot be loaded.

        No-op if no state_store is configured (change detection requires it).
        """
        if self._state_store is None:
            return

        logger.info("Watch-triggered sync for collection %r", collection_name)

        state = self._state_store.read()
        if state is None:
            return

        file_mtimes = self._load_file_mtimes(collection_name, state=state)
        cp = state.collections.get(collection_name)
        indexed_embedding_model = cp.indexed_embedding_model if cp else ""
        indexed_chunk_size = cp.indexed_chunk_size if cp else None
        # Resolve the collection's namespace from stored meta so watcher-triggered
        # ingest/delete use the right namespace rather than always defaulting to 'default'.
        try:
            _all_meta = await self._pipeline.store.get_all_collections_meta()
            _col_ns = next((m.namespace for m in _all_meta if m.name == collection_name), DEFAULT_NAMESPACE)
            meta = await self._pipeline.store.get_collection_meta(collection_name, _col_ns)
        except Exception:
            logger.exception(
                "Watch-triggered sync of collection %r skipped: its record could not be read", collection_name
            )
            return

        new_f, changed_f, deleted_p, force_reindex = self._check_collection_changes(
            collection_name,
            source_path,
            file_mtimes,
            indexed_embedding_model=indexed_embedding_model,
            indexed_chunk_size=indexed_chunk_size,
            meta=meta,
        )

        if new_f or changed_f or deleted_p:
            result = await self._apply_collection_changes(
                collection_name, source_path, new_f, changed_f, deleted_p, file_mtimes,
                meta=meta, namespace=_col_ns,
                # `force_reindex` fires whenever `indexed_chunk_size is None`, which covers
                # two different states that must NOT be labeled the same way:
                #   1. `cp` exists but is mid-flight (IN_PROGRESS/PENDING) — e.g. the startup
                #      sync for this collection hasn't finished yet and the watcher raced it
                #      (S276). Not a genuine reindex: keep "watcher" regardless of chunk_count.
                #   2. `cp is None` — the collection was never tracked by the state store (e.g.
                #      ingested once via HTTP/MCP) and already holds chunks (`meta.chunk_count
                #      > 0`). This mirrors the `chunk_count > 0` fallback `sync()` Step 7 uses
                #      for the exact same "no recorded prior size" case (S483/6bfecf64) — a
                #      full re-chunk of pre-existing content is a genuine reindex.
                # A real chunk-size/embedding-model change on an already-DONE collection always
                # carries a recorded `indexed_chunk_size`, so it is covered by the first arm.
                ingested_by="reindex" if (
                    force_reindex
                    and (
                        indexed_chunk_size is not None
                        or (cp is None and meta is not None and meta.chunk_count > 0)
                    )
                ) else "watcher",
            )
            if result is not None:
                logger.warning(
                    "Watch-triggered sync of collection %r failed (traceback logged above)",
                    collection_name,
                )
        else:
            logger.debug("No changes detected for %r (watcher)", collection_name)

    # ------------------------------------------------------------------
    # State store helpers (all writes are safe — never abort sync)
    # ------------------------------------------------------------------

    def _safe_state_update(self, name: str, progress: CollectionProgress) -> None:
        """Update collection progress in state store. Swallows all errors."""
        if self._state_store is None:
            return
        try:
            self._state_store.update_collection(name, progress)
        except Exception:
            logger.warning("Failed to write indexing state for %r", name, exc_info=True)

    def _safe_state_remove(self, name: str) -> None:
        """Remove collection from state store. Swallows all errors."""
        if self._state_store is None:
            return
        try:
            self._state_store.remove_collection(name)
        except Exception:
            logger.warning("Failed to remove indexing state for %r", name, exc_info=True)

    def _reset_stale_in_progress(self) -> None:
        """Reset any IN_PROGRESS entries to PENDING (crash recovery), as a single
        locked read-modify-write inside the store so concurrent mutators can't race it."""
        if self._state_store is None:
            return
        try:
            from archon_search.progress import IndexingStatus

            self._state_store.reset_in_progress(
                lambda cp: cp.status == IndexingStatus.IN_PROGRESS
            )
        except Exception:
            logger.warning("Failed to reset stale IN_PROGRESS states", exc_info=True)

    def _load_processed_paths(self, name: str) -> list[str]:
        """Return processed_paths for a collection from state, or [] on any failure."""
        if self._state_store is None:
            return []
        try:
            state = self._state_store.read()
            if state is None or name not in state.collections:
                return []
            return state.collections[name].processed_paths
        except Exception:  # noqa: BLE001 — documented: [] on any state read failure
            return []

    def _load_file_mtimes(self, name: str, state: IndexingState | None = None) -> dict[str, float]:
        """Return file_mtimes for collection from state, or {} on any failure/absence.

        If state is provided, use it directly. Otherwise read from state_store.
        """
        if state is not None:
            cp = state.collections.get(name)
            return dict(cp.file_mtimes) if cp is not None else {}
        if self._state_store is None:
            return {}
        try:
            loaded = self._state_store.read()
            if loaded is None or name not in loaded.collections:
                return {}
            return dict(loaded.collections[name].file_mtimes)
        except Exception:  # noqa: BLE001 — documented: {} on any state read failure
            return {}

    def _check_collection_changes(
        self,
        name: str,
        source_path: Path,
        file_mtimes: dict[str, float],
        indexed_embedding_model: str,
        indexed_chunk_size: int | None,
        meta: CollectionMeta | None = None,
    ) -> tuple[list[Path], list[Path], list[str], bool]:
        """Detect new, changed, and deleted files compared to stored file_mtimes.

        Returns (new_files, changed_files, deleted_paths, force_full_reindex).
        """
        force_full_reindex = False

        # Embedding model guard: use the collection's own active model if available.
        effective_model = (meta.active_embedding_model or "") if meta else ""
        if effective_model != indexed_embedding_model and indexed_embedding_model != "":
            logger.info(
                "Embedding model changed (%s → %s), triggering full re-index of '%s'",
                indexed_embedding_model,
                effective_model,
                name,
            )
            force_full_reindex = True

        # Chunk size guard.
        # None means prior size unknown — collection was not indexed via sync (HTTP/job/MCP
        # ingest paths do not write to IndexingStateStore). Treat as a potential mismatch and
        # reindex if the flag permits; skip the warning (we have no "before" value to report).
        if indexed_chunk_size is None:
            if self._auto_reindex_on_chunk_size_change:
                force_full_reindex = True
        elif self._chunk_size != indexed_chunk_size:
            if self._auto_reindex_on_chunk_size_change:
                logger.info(
                    "Chunk size changed (%d → %d), triggering full re-index of '%s'",
                    indexed_chunk_size,
                    self._chunk_size,
                    name,
                )
                force_full_reindex = True
            else:
                logger.warning(
                    "Chunk size mismatch for '%s' (indexed: %d, config: %d) — run `archon-search collection reindex <name>` to update",
                    name,
                    indexed_chunk_size,
                    self._chunk_size,
                )

        eligible_raw = self._iter_eligible_files(source_path)
        eligible: list[tuple[Path, str]] = [(p, str(p.resolve())) for p in eligible_raw]
        eligible_keys = {key for _, key in eligible}

        # Deleted: in file_mtimes but not in eligible (symlinks and non-files excluded by _iter_eligible_files)
        deleted_paths = [p for p in file_mtimes if p not in eligible_keys]

        if force_full_reindex:
            return [], [p for p, _ in eligible], deleted_paths, True

        new_files: list[Path] = []
        changed_files: list[Path] = []
        for file, key in eligible:
            if key not in file_mtimes:
                new_files.append(file)
            else:
                try:
                    mtime = file.stat().st_mtime
                except OSError:
                    changed_files.append(file)
                    continue
                if mtime != file_mtimes[key]:
                    changed_files.append(file)

        return new_files, changed_files, deleted_paths, False

    def _detect_changes(
        self, name: str, path: Path, meta: CollectionMeta | None, state: IndexingState | None
    ) -> _Changes:
        """Compare the files under *path* with what *state* and the row *meta* say was indexed for *name*."""
        entry = state.collections.get(name) if state else None
        file_mtimes = self._load_file_mtimes(name, state=state)
        new_files, changed_files, deleted_paths, force_reindex = self._check_collection_changes(
            name, path, file_mtimes,
            indexed_embedding_model=entry.indexed_embedding_model if entry else "",
            indexed_chunk_size=entry.indexed_chunk_size if entry else None,
            meta=meta,
        )
        return _Changes(entry, meta, file_mtimes, new_files, changed_files, deleted_paths, force_reindex)

    async def _apply_detected_changes(
        self,
        name: str,
        path: Path,
        namespace: str,
        changes: _Changes,
        progress_cb: Callable[[int, int], None | Awaitable[None]] | None,
        stored_chunks: int,
    ) -> str | None:
        """Apply *changes*, the body of one Step 7 write; return as :meth:`_apply_collection_changes` does.

        They were detected before this writer registered: if the recorded progress or the meta row changed since (a
        ``DELETE`` and re-add under the same name, say), they are detected again.
        """
        state = self._state_store.read() if self._state_store else None
        entry = state.collections.get(name) if state else None
        try:
            meta = await self._pipeline.store.get_collection_meta(name, namespace)
        except Exception:
            logger.exception("Sync of collection %r skipped: its record could not be read", name)
            return collection_sync_failed_detail(name)
        if entry != changes.entry or meta != changes.meta:
            changes = self._detect_changes(name, path, meta, state)
        indexed_chunk_size = changes.entry.indexed_chunk_size if changes.entry else None
        return await self._apply_collection_changes(
            name, path, changes.new_files, changes.changed_files, changes.deleted_paths, changes.file_mtimes,
            progress_cb, meta=changes.meta, namespace=namespace,
            ingested_by="reindex" if (
                changes.force_reindex and (indexed_chunk_size is not None or stored_chunks > 0)
            ) else "watcher",
        )

    # ------------------------------------------------------------------
    # Collection ingestion (shared by to_add and to_resume)
    # ------------------------------------------------------------------

    def _iter_eligible_files(self, path: Path) -> list[Path]:
        """Return sorted list of eligible files under path, applying the standard filter.

        Excludes: symlinks, non-files, hidden path components (starting with '.'),
        and binary extensions (as defined in archon.search.pipeline._BINARY_EXTENSIONS).
        """
        from archon_search.pipeline import _BINARY_EXTENSIONS

        result: list[Path] = []
        for file_path in path.glob("**/*"):
            if file_path.is_symlink() or not file_path.is_file():
                continue
            rel_parts = file_path.relative_to(path).parts
            if any(part.startswith(".") for part in rel_parts):
                continue
            if file_path.suffix.lower() in _BINARY_EXTENSIONS:
                continue
            result.append(file_path)
        return sorted(result)

    async def _embedder_for(self, meta: CollectionMeta | None, *, load: bool) -> Embedder:
        """Return the embedder of the model the record *meta* names; the global one without a record or model.

        There is no fallback from a named model to the global one: a collection's vectors come from one model. With
        *load* (files are about to be embedded) a non-global model is loaded now, so that one that cannot be loaded
        fails before anything is written: ``make_embedder`` loads no weights.

        Raises:
            Exception: an unknown model name, or whatever loading the model raised.
        """
        global_embedder = self._pipeline._global_embedder
        model = (meta.active_embedding_model or "") if meta else ""
        if not model or model == global_embedder.model_name:
            return global_embedder
        embedder = make_embedder(model, device=self._device)
        if load:
            await embedder.warmup()
        return embedder

    async def _ingest_collection(
        self,
        name: str,
        p: Path,
        progress_cb: Callable[[int, int], None | Awaitable[None]] | None,
        CollectionProgress: type,
        IndexingStatus: type,
        namespace: str = DEFAULT_NAMESPACE,
    ) -> str | None:
        """Ingest a single collection with resume support. Returns None on success, error string on failure.

        Run it as a registered writer of *name*: the record it reads names the model it embeds with.
        """
        resume_paths = self._load_processed_paths(name)
        resume_offset = len(resume_paths)
        exclude_set = frozenset(resume_paths)

        # Compute total_new by enumerating the source directory (same filter as ingest_directory)
        all_files = [f for f in self._iter_eligible_files(p) if str(f) not in exclude_set]
        total_new = len(all_files)

        try:
            meta = await self._pipeline.store.get_collection_meta(name, namespace)
            embedder = await self._embedder_for(meta, load=bool(all_files))
        except Exception:
            logger.exception("Sync of collection %r skipped: its record or embedding model could not be loaded", name)
            return collection_sync_failed_detail(name)
        _active_model = (meta.active_embedding_model or "") if meta else ""

        new_paths: list[str] = []

        async with self._get_lock(name):
            # Write PENDING state (for fresh collections)
            if not resume_paths:
                self._safe_state_update(name, CollectionProgress(
                    status=IndexingStatus.PENDING, total_files=0,
                ))

            # Transition to IN_PROGRESS — preserve resume state
            started_at = datetime.now(UTC).isoformat()
            self._safe_state_update(name, CollectionProgress(
                status=IndexingStatus.IN_PROGRESS,
                total_files=resume_offset,
                processed_files=resume_offset,
                started_at=started_at,
                processed_paths=resume_paths,
            ))

            def _make_on_file_complete(col_name: str):
                def callback(file_path: Path) -> None:
                    new_paths.append(str(file_path))
                    if len(new_paths) % 50 == 0:
                        self._safe_state_update(col_name, CollectionProgress(
                            status=IndexingStatus.IN_PROGRESS,
                            total_files=resume_offset + total_new,
                            processed_files=resume_offset + len(new_paths),
                            started_at=started_at,
                            processed_paths=resume_paths + new_paths,
                        ))
                return callback

            def _make_progress_wrapper(col_name: str):
                def wrapper(done_count: int, total: int):
                    if progress_cb is not None:
                        return progress_cb(done_count, total)
                    return None
                return wrapper

            on_complete = _make_on_file_complete(name)
            wrapped_cb = _make_progress_wrapper(name)

            try:
                results = await self._pipeline.ingest_directory(
                    p, name,
                    progress_cb=wrapped_cb,
                    exclude_paths=exclude_set,
                    on_file_complete=on_complete,
                    embedder=embedder,
                    ingested_by="watcher",
                    collection_root=p,
                    namespace=namespace,
                )

                # Compute file_mtimes for all successfully ingested paths
                all_ingested_paths = resume_paths + new_paths
                partial_mtimes: dict[str, float] = {}
                for p_str in all_ingested_paths:
                    try:
                        resolved = str(Path(p_str).resolve())
                        partial_mtimes[resolved] = Path(resolved).stat().st_mtime
                    except OSError:
                        pass

                # Handle full-resume overlap (all files excluded)
                if not results and resume_offset > 0:
                    self._safe_state_update(name, CollectionProgress(
                        status=IndexingStatus.DONE,
                        total_files=resume_offset,
                        processed_files=resume_offset,
                        started_at=started_at,
                        completed_at=datetime.now(UTC).isoformat(),
                        processed_paths=resume_paths,
                        file_mtimes=partial_mtimes,
                        indexed_embedding_model=_active_model,
                        indexed_chunk_size=self._chunk_size,
                    ))
                else:
                    ok_count = sum(1 for r in results if r.status == "ok")
                    error_count = sum(1 for r in results if r.status != "ok")
                    self._safe_state_update(name, CollectionProgress(
                        status=IndexingStatus.DONE,
                        total_files=resume_offset + total_new,
                        processed_files=resume_offset + ok_count,
                        error_count=error_count,
                        started_at=started_at,
                        completed_at=datetime.now(UTC).isoformat(),
                        processed_paths=resume_paths + new_paths,
                        file_mtimes=partial_mtimes,
                        indexed_embedding_model=_active_model,
                        indexed_chunk_size=self._chunk_size,
                    ))
                return None
            except Exception:
                logger.exception("Sync of collection %r failed during ingest", name)
                error = collection_sync_failed_detail(name)
                # Compute partial file_mtimes for files processed before the exception
                all_ingested_paths = resume_paths + new_paths
                partial_mtimes: dict[str, float] = {}
                for p_str in all_ingested_paths:
                    try:
                        resolved = str(Path(p_str).resolve())
                        partial_mtimes[resolved] = Path(resolved).stat().st_mtime
                    except OSError:
                        pass
                self._safe_state_update(name, CollectionProgress(
                    status=IndexingStatus.FAILED,
                    total_files=resume_offset + total_new,
                    processed_files=resume_offset + len(new_paths),
                    started_at=started_at,
                    completed_at=datetime.now(UTC).isoformat(),
                    error=error,
                    processed_paths=resume_paths + new_paths,
                    file_mtimes=partial_mtimes,
                    indexed_embedding_model=_active_model,
                    indexed_chunk_size=self._chunk_size,
                ))
                return error

    async def _apply_collection_changes(
        self,
        name: str,
        source_path: Path,
        new_files: list[Path],
        changed_files: list[Path],
        deleted_paths: list[str],
        file_mtimes: dict[str, float],
        progress_cb=None,
        meta=None,
        namespace: str = DEFAULT_NAMESPACE,
        ingested_by: str = "watcher",
    ) -> str | None:
        """Apply incremental file changes (add/update/delete) to an existing collection.

        *meta* is the record as read after the writer registration. When its model cannot be loaded, a change with
        new or changed files writes nothing; a deletion-only change needs no model and applies.

        Returns None on success, an error string on failure.
        """
        from archon_search.progress import CollectionProgress, IndexingStatus

        embedder = None
        if new_files or changed_files:
            try:
                embedder = await self._embedder_for(meta, load=True)
            except Exception:
                logger.exception("Sync of collection %r skipped: its embedding model could not be loaded", name)
                return collection_sync_failed_detail(name)
        _active_model = (meta.active_embedding_model or "") if meta else ""

        async with self._get_lock(name):
            # Read current state and get processed_paths
            state = self._state_store.read() if self._state_store else None
            cp = state.collections.get(name) if state else None
            processed_paths: list[str] = list(cp.processed_paths) if cp else []

            # Write IN_PROGRESS, preserving current file_mtimes and processed_paths
            self._safe_state_update(name, CollectionProgress(
                status=IndexingStatus.IN_PROGRESS,
                total_files=len(file_mtimes),
                processed_files=len(file_mtimes),
                processed_paths=processed_paths,
                file_mtimes=dict(file_mtimes),
                indexed_embedding_model=_active_model,
                indexed_chunk_size=self._chunk_size,
            ))

            file_count = 0
            # IngestResult.warnings is otherwise dropped on this path — the
            # watcher/startup-sync path is exactly where the 2026-08-19-030
            # incident ran, and a per-file degradation notice that reaches
            # nobody is the same as no notice at all (C2-I-3). Aggregated to
            # one line per collection rather than one per file.
            degraded_files = 0
            # Whether any document was added, replaced or removed: only then is there anything to settle and describe.
            collection_changed = False
            degrade_reasons: set[str] = set()

            try:
                # Deletions
                for path in deleted_paths:
                    deleted_chunks = await self._pipeline.delete_by_source_path(
                        name, path, namespace=namespace, skip_fts_optimize=True
                    )
                    if deleted_chunks:
                        collection_changed = True
                    file_mtimes.pop(path, None)
                    if path in processed_paths:
                        processed_paths.remove(path)
                    file_count += 1
                    if file_count % 50 == 0:
                        self._safe_state_update(name, CollectionProgress(
                            status=IndexingStatus.IN_PROGRESS,
                            total_files=len(file_mtimes),
                            processed_files=len(file_mtimes),
                            processed_paths=processed_paths,
                            file_mtimes=dict(file_mtimes),
                            indexed_embedding_model=_active_model,
                            indexed_chunk_size=self._chunk_size,
                        ))

                # Changed files
                for file in changed_files:
                    ingest_result = await self._pipeline.ingest_file(file, name, rebuild_fts=False, embedder=embedder, ingested_by=ingested_by, collection_root=source_path, namespace=namespace, finalize=False)
                    resolved_str = str(file.resolve())
                    if ingest_result.warnings:
                        degraded_files += 1
                        degrade_reasons.update(ingest_result.warnings)
                    if ingest_result.status == "ok":
                        collection_changed = True
                        try:
                            file_mtimes[resolved_str] = file.stat().st_mtime
                        except OSError:
                            pass  # keep old mtime
                        if resolved_str not in processed_paths:
                            processed_paths.append(resolved_str)
                    else:
                        # Soft-ingest failure: remove from processed_paths so the file is retried
                        if resolved_str in processed_paths:
                            processed_paths.remove(resolved_str)
                    file_count += 1
                    if file_count % 50 == 0:
                        self._safe_state_update(name, CollectionProgress(
                            status=IndexingStatus.IN_PROGRESS,
                            total_files=len(file_mtimes),
                            processed_files=len(file_mtimes),
                            processed_paths=processed_paths,
                            file_mtimes=dict(file_mtimes),
                            indexed_embedding_model=_active_model,
                            indexed_chunk_size=self._chunk_size,
                        ))

                # New files
                for file in new_files:
                    ingest_result = await self._pipeline.ingest_file(file, name, rebuild_fts=False, embedder=embedder, ingested_by=ingested_by, collection_root=source_path, namespace=namespace, finalize=False)
                    if ingest_result.warnings:
                        degraded_files += 1
                        degrade_reasons.update(ingest_result.warnings)
                    if ingest_result.status == "ok":
                        collection_changed = True
                        try:
                            file_mtimes[str(file.resolve())] = file.stat().st_mtime
                        except OSError:
                            pass  # file won't be in mtimes → treated as new on next sync
                    resolved_str = str(file.resolve())
                    if ingest_result.status == "ok" and resolved_str not in processed_paths:
                        processed_paths.append(resolved_str)
                    file_count += 1
                    if file_count % 50 == 0:
                        self._safe_state_update(name, CollectionProgress(
                            status=IndexingStatus.IN_PROGRESS,
                            total_files=len(file_mtimes),
                            processed_files=len(file_mtimes),
                            processed_paths=processed_paths,
                            file_mtimes=dict(file_mtimes),
                            indexed_embedding_model=_active_model,
                            indexed_chunk_size=self._chunk_size,
                        ))

                if degraded_files:
                    logger.warning(
                        "Collection %r: %d file(s) indexed with warnings: %s",
                        name, degraded_files, "; ".join(sorted(degrade_reasons)),
                    )

                # Optimize FTS once after all file operations
                await refresh_fts(self._pipeline.store, name)

                # Centroid maintenance: the incremental path recomputes when the checkpoint signal is raised. When this
                # sync changed documents, the shared routine of every ingest path also stamps the row and asks for a
                # description, after that recompute.
                try:
                    store_cfg = getattr(self._pipeline.store, "_config", None)
                    threshold = int(getattr(store_cfg, "centroid_recompute_threshold", 10_000))
                    centroid_meta = await self._pipeline.store.get_collection_meta(name, namespace)
                    recompute = bool(
                        centroid_meta
                        and (
                            centroid_meta.needs_recompute
                            or centroid_meta.mutations_since_recompute >= threshold
                        )
                    )
                    if recompute:
                        logger.debug("Recompute collection meta for %r after sync", name)
                    # TODO(C1): pass per-collection embedder once centroid IoC is updated
                    if collection_changed:
                        await self._pipeline.finalize_collection_change(name, namespace, recompute=recompute)
                    elif recompute:
                        await self._pipeline.recompute_collection_meta(
                            name, self._pipeline._global_embedder, namespace=namespace
                        )
                except Exception:
                    logger.warning(
                        "Failed to recompute collection meta for %r after sync; centroid may be stale",
                        name,
                        exc_info=True,
                    )

                # Write DONE state
                self._safe_state_update(name, CollectionProgress(
                    status=IndexingStatus.DONE,
                    total_files=len(file_mtimes),
                    processed_files=len(file_mtimes),
                    processed_paths=processed_paths,
                    file_mtimes=file_mtimes,
                    indexed_embedding_model=_active_model,
                    indexed_chunk_size=self._chunk_size,
                ))
                return None

            except Exception:
                logger.exception("Sync of collection %r failed while applying file changes", name)
                error = collection_sync_failed_detail(name)
                self._safe_state_update(name, CollectionProgress(
                    status=IndexingStatus.FAILED,
                    total_files=len(file_mtimes),
                    processed_files=len(file_mtimes),
                    error=error,
                    processed_paths=processed_paths,
                    file_mtimes=dict(file_mtimes),
                    indexed_embedding_model=_active_model,
                    indexed_chunk_size=self._chunk_size,
                ))
                return error

    # ------------------------------------------------------------------
    # Guarding a collection's write against DELETE /collections/{name}
    # ------------------------------------------------------------------

    async def is_configured(self, name: str, path: str) -> bool:
        """Whether the live config still maps *name* to *path* (resolved); true when no config reader was given.

        The write check of the sync and of the filesystem watcher. Call it once registered as a writer of *name*: a
        ``DELETE`` of that name then cannot run between the answer and the write.
        """
        if self._configured_paths is None:
            return True
        # Copied on the event loop, where requests edit the config; naming reads two files and resolves every path.
        paths = list(self._configured_paths())
        live = await asyncio.to_thread(self.build_desired, paths)
        return live.get(name) == path

    async def _write_collection(
        self,
        name: str,
        path: str,
        write: Callable[[], Awaitable[str | None]],
        namespace: str = DEFAULT_NAMESPACE,
    ) -> tuple[bool, str | None]:
        """Run *write*, one collection's ingest or update, as a registered writer of *name*; skip a deleted or busy one.

        A collection is not written when, at the check made just before the write, a job may still write it
        (``JobStore.find_active_collection_job``, an add's first indexing for one) or its lock is held (a job about to
        claim it). A job that starts after that check is not covered and can run beside the write.

        A sync creates no job and names no collection to ``JobStore.find_active_collection_job``, yet it writes every
        collection it started with, and the pipeline re-creates a missing table and meta row. It therefore registers
        in ``SearchStore.collection_writer`` for *this* collection's write only — never for the whole sync, so a
        ``DELETE`` of a collection the sync is not writing stays possible — and ``DELETE /collections/{name}`` then
        refuses (503 ``store_busy``). The registration is made under the collection lock ``DELETE`` holds across its
        config edit and drop, and *name* and *path* are checked against the live config after it: a collection
        ``DELETE`` removed before the sync reached it is skipped, not re-created from the list the sync started with,
        and so is a folder added back under another name.

        Returns:
            ``(still_configured, error)``: ``(False, None)`` when *name* no longer names *path* in the config (nothing
            written, not an error); ``(True, <wire-facing error>)`` when its collection lock was not acquired within
            ``INGEST_LOCK_TIMEOUT_S``, its lock is held at the check or a job may still write it (nothing written; the
            next sync retries); otherwise ``(True, write()'s result)``.
        """
        async with AsyncExitStack() as stack:
            registered = False
            try:
                await stack.enter_async_context(self._pipeline.store.collection_writer(name))
                registered = True
            except StoreBusyError:
                logger.warning(
                    "sync: collection %r skipped — its collection lock was not acquired in time; the next sync retries it",
                    name,
                )
                return True, collection_sync_busy_detail(name)
            except ValueError:
                # Not a valid collection name (more than 64 characters, say): no such collection can exist for a
                # DELETE to drop, so nothing needs registering, and the write fails and reports it as it always did.
                logger.debug("sync: %r is no valid collection name; writing it unregistered", name)
            if not await self.is_configured(name, path):
                logger.info(
                    "sync: collection %r skipped — its folder is no longer configured under that name (deleted)", name
                )
                return False, None
            # Both checks come after the registration, which waits for the lock an add holds while its job is PENDING
            # (not counted), and have no await up to the write. The registration released the lock, so a held one is
            # another writer's: a job retry holds it until it has claimed RUNNING.
            if registered and self._pipeline.store.lock_for(name).locked():
                logger.warning(
                    "sync: collection %r skipped — its collection lock is held by another write; the next sync retries it",
                    name,
                )
                return True, collection_sync_busy_detail(name)
            active_job = (
                self._job_store.find_active_collection_job(name, namespace) if self._job_store is not None else None
            )
            if active_job is not None:
                logger.warning(
                    "sync: collection %r skipped — %s %s is %s; the next sync retries it",
                    name, type(active_job).__name__, active_job.job_id, active_job.status.value,
                )
                return True, collection_sync_busy_detail(name)
            return True, await write()

    async def _drop_if_idle(self, name: str, namespace: str) -> bool:
        """Drop the table and graph data of *name*, a collection gone from the config, unless a job or a writer may
        still write it. A failed graph removal is logged and the table is dropped all the same.

        The check and the drop run under ``lock_for(name)`` — as ``DELETE /collections/{name}``'s do — and make the
        checks it makes: ``JobStore.find_active_collection_job`` (any namespace) and
        ``SearchStore.has_active_writer``. Dropping under either would race its writes (a reindex, an import or a
        migration writes the table without holding the lock for its whole run; a registered writer re-creates what is
        dropped). Not dropping is retried by the next sync, which is why the caller keeps the collection managed.

        Returns:
            Whether the table was dropped; ``False`` (logged at WARNING) when a job or writer may still write it, or
            its lock was not acquired within ``INGEST_LOCK_TIMEOUT_S``.

        Raises:
            KeyError: if the table does not exist.
        """
        store = self._pipeline.store
        try:
            async with store.locked_collection(name):
                active_job = (
                    self._job_store.find_active_collection_job(name, namespace) if self._job_store is not None else None
                )
                if active_job is not None:
                    logger.warning(
                        "sync: collection %r is no longer configured but %s %s is %s; not dropped, the next sync retries",
                        name, type(active_job).__name__, active_job.job_id, active_job.status.value,
                    )
                    return False
                if store.has_active_writer(name):
                    logger.warning(
                        "sync: collection %r is no longer configured but a registered writer (an MCP ingest or a "
                        "sync) is writing it; not dropped, the next sync retries",
                        name,
                    )
                    return False
                # Never removes the graph of a name the drop below refuses.
                await store.assert_collection_access(name, namespace)
                try:
                    await store.drop_collection_graph(name)
                except Exception:
                    logger.warning(
                        "sync: removing the graph data of collection %r failed; dropping it all the same",
                        name,
                        exc_info=True,
                    )
                await store.drop_collection(name, namespace=namespace, _locked_by_caller=True)
                return True
        except StoreBusyError:
            logger.warning(
                "sync: collection %r is no longer configured but its collection lock was not acquired in time; "
                "not dropped, the next sync retries",
                name,
            )
            return False
        finally:
            # Only after the release (the block above): discard_lock keeps an entry a queued waiter still needs.
            store.discard_lock(name)

    # ------------------------------------------------------------------
    # Lock helpers
    # ------------------------------------------------------------------

    def _get_lock(self, name: str) -> asyncio.Lock:
        """Return the per-collection lock, creating it on first access."""
        if name not in self._collection_locks:
            self._collection_locks[name] = asyncio.Lock()
        return self._collection_locks[name]

    # ------------------------------------------------------------------
    # The indexing record of a just added folder
    # ------------------------------------------------------------------

    async def snapshot_folder(self, path: Path) -> dict[str, float]:
        """``{resolved file: mtime}`` of the eligible files under *path*, read off the event loop.

        Take it before the folder's first ingest, for :meth:`record_added_folder`. A file whose time cannot be read
        (removed during the walk) is left out; a failed walk is logged and gives an empty snapshot.
        """

        def _scan() -> dict[str, float]:
            mtimes: dict[str, float] = {}
            for file in self._iter_eligible_files(path):
                try:
                    mtimes[_file_key(file)] = file.stat().st_mtime
                except OSError:
                    logger.debug("Could not take the time of %s", file, exc_info=True)
            return mtimes

        try:
            return await asyncio.to_thread(_scan)
        except OSError:
            logger.warning("Could not take the file times of %s", path, exc_info=True)
            return {}

    def record_added_folder(
        self,
        name: str,
        *,
        done: bool,
        model: str,
        snapshot: Mapping[str, float],
        ingested_files: Iterable[str],
    ) -> None:
        """Record what the first ingest of an added folder indexed, so later syncs compare against it.

        *done* says the ingest job ended ``DONE``, *model* is the collection's pinned model and *ingested_files* are the
        paths the job ingested. A file whose mtime still equals the one in *snapshot* is recorded with it and as
        processed. Any other one (edited or removed since, or not in the snapshot) is recorded with mtime 0 and not as
        processed, so a resume or the next sync reads it again. A removed one is dropped from the index by a sync of a
        ``DONE`` record; after ``FAILED`` the resume does not look for removed files, so its chunks stay.

        Synchronous on purpose: the caller checks the config and records without yielding to a delete or a re-add.
        """
        from archon_search.progress import CollectionProgress, IndexingStatus

        file_mtimes: dict[str, float] = {}
        processed: list[str] = []
        for ingested in ingested_files:
            path = Path(ingested)
            file = _file_key(path)
            try:
                mtime = path.stat().st_mtime
            except OSError:
                mtime = None
            if mtime is not None and snapshot.get(file) == mtime:
                file_mtimes[file] = mtime
                processed.append(file)
            else:
                file_mtimes[file] = 0
        self._safe_state_update(name, CollectionProgress(
            status=IndexingStatus.DONE if done else IndexingStatus.FAILED,
            total_files=len(file_mtimes),
            processed_files=len(file_mtimes),
            completed_at=datetime.now(UTC).isoformat(),
            error=None if done else collection_sync_failed_detail(name),
            processed_paths=processed,
            file_mtimes=file_mtimes,
            indexed_embedding_model=model,
            indexed_chunk_size=self._chunk_size,
        ))

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _sort_ingestion_order(
        self, to_add: set[str], desired: dict[str, str],
    ) -> list[str]:
        """Sort collections for ingestion: pinned first (declaration order), then alphabetical."""
        if not self._pinned_collections:
            return sorted(to_add)

        # Reverse lookup: resolved_path → collection name
        path_to_name = {resolved: name for name, resolved in desired.items()}

        # Resolve pinned paths and map to collection names (preserving declaration order)
        pinned_names: list[str] = []
        for p in self._pinned_collections:
            resolved = str(Path(p).expanduser().resolve())
            name = path_to_name.get(resolved)
            if name is not None and name in to_add and name not in pinned_names:
                pinned_names.append(name)

        # Non-pinned: alphabetical
        non_pinned = sorted(to_add - set(pinned_names))
        return pinned_names + non_pinned

    async def _maybe_migrate(
        self, store, existing: set[str], manifest_path: Path
    ) -> None:
        """Rename archon-history → sessions if only legacy table exists."""
        has_legacy = _LEGACY_COLLECTION in existing
        has_sessions = _DEFAULT_SESSIONS_NAME in existing

        if has_legacy and not has_sessions:
            logger.info(
                "Migrating legacy collection %r → %r",
                _LEGACY_COLLECTION,
                _DEFAULT_SESSIONS_NAME,
            )
            try:
                await store.rename_collection(_LEGACY_COLLECTION, _DEFAULT_SESSIONS_NAME)
                logger.info("Migrated LanceDB table %r → %r", _LEGACY_COLLECTION, _DEFAULT_SESSIONS_NAME)
                # Update manifest: replace archon-history key with sessions
                manifest = self._load_manifest(manifest_path)
                if _LEGACY_COLLECTION in manifest:
                    try:
                        path = manifest.pop(_LEGACY_COLLECTION)
                        manifest[_DEFAULT_SESSIONS_NAME] = path
                        self._write_manifest(manifest_path, manifest)
                    except OSError:
                        pass  # the next sync's manifest write replaces the legacy key
            except NotImplementedError:
                logger.warning(
                    "rename_table not supported by this LanceDB version. "
                    "%r remains as an unmanaged collection. "
                    "Manually drop it once migration to %r is confirmed.",
                    _LEGACY_COLLECTION,
                    _DEFAULT_SESSIONS_NAME,
                )
            except ValueError:
                logger.warning(
                    "Could not rename %r to %r; it remains as an unmanaged collection",
                    _LEGACY_COLLECTION,
                    _DEFAULT_SESSIONS_NAME,
                    exc_info=True,
                )
        elif has_legacy and has_sessions:
            logger.warning(
                "Both %r and %r exist in LanceDB — skipping migration. "
                "Remove %r manually if it is no longer needed.",
                _LEGACY_COLLECTION,
                _DEFAULT_SESSIONS_NAME,
                _LEGACY_COLLECTION,
            )

    def build_desired(self, collections: list[str]) -> dict[str, str]:
        """Return {collection_name: resolved_path}, named as :func:`configured_collection_paths` names them."""
        return _name_resolved(_resolve_unique(collections), self._pipeline.store._db_path)

    def _load_manifest(self, manifest_path: Path) -> dict[str, str]:
        """Return the manifest's ``{collection_name: path}``, or ``{}`` when it is absent or unreadable."""
        return _read_name_map(manifest_path)

    def _write_manifest(self, manifest_path: Path, manifest: dict[str, str]) -> None:
        ensure_private_dir(manifest_path.parent)
        atomic_write_json(manifest_path, manifest)
