"""``CollectionRegistryService``: the one place the rules of removing a collection live, the admin rule included.

Nothing here imports a transport: a failure is a :class:`ServiceError`, and "not visible" is a ``None`` result.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from archon_search import constants as _constants
from archon_search.config import save_config
from archon_search.services.collections_service import lookup_visible
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import is_valid_collection_name
from archon_search.sync import (
    configured_collection_paths,
    forget_folder_name,
    manifest_remove_entry,
    sync_manifest_path,
)

if TYPE_CHECKING:
    from archon_search.collection_meta import CollectionMeta
    from archon_search.config import SearchConfig
    from archon_search.jobs.store import JobStore
    from archon_search.progress import IndexingStateStore
    from archon_search.services.authz import AuthIdentity
    from archon_search.store import SearchStore
    from archon_search.types import IngestJob

logger = logging.getLogger(__name__)

#: Refusal when the job that may still write the collection belongs to another namespace than the caller's: its job id is
#: not disclosed.
COLLECTION_JOB_IN_PROGRESS_DETAIL: Final[str] = "a job is in progress on this collection; retry after it completes"
#: Refusal when that job belongs to the caller's namespace (``str.format`` with ``job_id``).
COLLECTION_JOB_IN_PROGRESS_DETAIL_TEMPLATE: Final[str] = "job {job_id} is in progress; retry after it completes"
#: Refusal when no job but a write that creates none — an MCP ``ingest_file`` / ``ingest_directory`` or a collection sync
#: (startup, ``POST /sync``, filesystem watcher), registered in ``SearchStore.collection_writer`` — may still write the
#: collection.
COLLECTION_WRITER_IN_PROGRESS_DETAIL: Final[str] = (
    "an MCP ingest or a collection sync is in progress on this collection; retry after it completes"
)


def collection_job_in_progress_detail(job: IngestJob, namespace: str) -> str:
    """The detail refusing a write to the collection of *job*, which may still write it, for a caller in *namespace*.

    The job id appears only when *job* belongs to *namespace*.
    """
    if job.namespace == namespace:
        return COLLECTION_JOB_IN_PROGRESS_DETAIL_TEMPLATE.format(job_id=job.job_id)
    return COLLECTION_JOB_IN_PROGRESS_DETAIL


@dataclass(frozen=True, slots=True)
class CollectionDeleteCommand:
    """What an adapter asks of ``CollectionRegistryService.delete``."""

    collection: str


@dataclass(frozen=True, slots=True)
class CollectionDeleteOutcome:
    """The confirmation of a delete."""

    name: str
    deleted: bool = True


@dataclass(frozen=True, slots=True)
class _DeleteTarget:
    """What an allowed delete removes: the configured folder (``""``: none) and the caller's row, if there is one."""

    folder: str
    meta: CollectionMeta | None


# ---------------------------------------------------------------------------
# Config lists, folder names and recorded progress
# ---------------------------------------------------------------------------


def _resolve_path(path: str) -> str:
    """The form config paths are compared in: ``~/x`` and its absolute spelling are one path."""
    return str(Path(path).expanduser().resolve())


def _resolved_paths(paths: Iterable[str]) -> set[str]:
    return {_resolve_path(p) for p in paths}


def _drop_path_from_config(config: SearchConfig, resolved: str) -> Callable[[], None] | None:
    """Remove *resolved* from both config path lists; return a callback re-inserting the removed entries, or ``None``
    when neither list held it (the lists are then untouched).

    The callback re-inserts only the removed entries at their original indexes, so running it after
    an ``await`` cannot discard a change another request made to the lists in between. Defensively, an
    entry is skipped rather than duplicated when its list already holds an entry resolving to the same
    path (matched like the removal, so ``~/x`` and its absolute spelling are one entry).
    """

    def _split(paths: list[str]) -> tuple[list[str], list[tuple[int, str]]]:
        kept: list[str] = []
        removed: list[tuple[int, str]] = []
        for index, p in enumerate(paths):
            if _resolve_path(p) == resolved:
                removed.append((index, p))
            else:
                kept.append(p)
        return kept, removed

    kept_collections, removed_collections = _split(config.collections)
    kept_pinned, removed_pinned = _split(config.pinned_collections)
    if not removed_collections and not removed_pinned:
        return None
    config.collections, config.pinned_collections = kept_collections, kept_pinned

    def _restore() -> None:
        for paths, removed in ((config.collections, removed_collections), (config.pinned_collections, removed_pinned)):
            present = _resolved_paths(paths)
            for index, p in removed:
                if _resolve_path(p) not in present:
                    paths.insert(index, p)

    return _restore


def _clear_recorded_progress(state_store: IndexingStateStore, name: str) -> None:
    """Drop the recorded indexing progress of *name*, best-effort: a failure is logged, never raised."""
    try:
        state_store.remove_collection(name)
    except Exception:
        logger.warning("Could not clear the recorded progress of collection %s", name, exc_info=True)


def _forget_deleted_folder(config: SearchConfig, name: str, resolved: str) -> None:
    """Forget the folder name and sync manifest entry of the deleted collection *name*, unless *resolved* is configured.

    Left in place they would let the next sync drop content added under *name*. *resolved* is ``""`` for a collection
    with no configured folder, which has no name to forget. Best-effort: a failure is logged, never raised.
    """
    try:
        if resolved in _resolved_paths(config.collections + config.pinned_collections):
            return
        if resolved:
            forget_folder_name(config.db_path, resolved)
        manifest_remove_entry(sync_manifest_path(config.db_path), name)
    except Exception:
        logger.warning("Could not forget the folder of deleted collection %s", name, exc_info=True)


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class CollectionRegistryService:
    """Removes a collection: its folder list entry, chunk table, metadata row and recorded progress."""

    def __init__(
        self,
        search_store: SearchStore,
        config: SearchConfig,
        state_store: IndexingStateStore,
        job_store: JobStore,
        *,
        config_path: Path | None = None,
    ) -> None:
        self._search_store = search_store
        self._config = config
        self._state_store = state_store
        self._job_store = job_store
        self._config_path = config_path

    async def delete(self, command: CollectionDeleteCommand, caller: AuthIdentity) -> CollectionDeleteOutcome | None:
        """Delete the collection; ``None``: *caller* does not see it.

        A refusal changes nothing, and the rules are applied again under the collection lock.  A delete that fails part
        way is finished by the same delete.  The files on disk stay.

        Raises ``ServiceError``: ``COLLECTION_CONFLICT`` (a pinned-only folder), ``ADMIN_REQUIRED`` (a folder of the
        collection list, caller not an admin), ``STORE_BUSY`` (the collection lock was not free in time),
        ``COLLECTION_IN_USE`` (a job or a job-less writer may still write), ``CONFIG_PERSIST_FAILED``,
        ``COLLECTION_DROP_FAILED`` or ``METADATA_STORE_ERROR``.
        """
        name = command.collection
        if await self._authorize_delete(name, caller) is None:
            return None
        # Not ``locked_collection``: a configured folder's invalid name stays deletable.
        lock = self._search_store.lock_for(name)
        try:
            await asyncio.wait_for(lock.acquire(), timeout=_constants.INGEST_LOCK_TIMEOUT_S)
        except TimeoutError as exc:
            logger.warning("Delete of collection %r refused: the collection lock was not free in time", name)
            raise ServiceError(ServiceErrorKind.STORE_BUSY) from exc

        folder = ""
        unlisted = False
        discard_entry = False
        try:
            # Again under the lock: a first ingest that held it may have created the table and row meanwhile, another
            # namespace's row may now hide a configured folder, or the folder may have moved between the config lists.
            target = await self._authorize_delete(name, caller)
            if target is None:
                discard_entry = True
                return None
            self._refuse_while_written(name, caller.namespace)
            await self._unlist_and_drop(name, target.folder, caller.namespace)
            folder, unlisted, discard_entry = target.folder, True, True
            # Best-effort, never fails the delete: no maintenance retry may re-create the table.
            self._job_store.cancel_ingest_retries(name)
            # The row goes last: it is what a repeat of a failed delete finds.
            if target.meta is not None:
                try:
                    await self._search_store.delete_collection_meta(name, caller.namespace)
                except Exception as exc:
                    logger.exception("Failed to delete the meta row of dropped collection %s", name)
                    raise ServiceError(ServiceErrorKind.COLLECTION_DROP_FAILED) from exc
            _clear_recorded_progress(self._state_store, name)
        finally:
            # Every exit that leaves the collection off the lists with its table gone: success, and a failed or
            # cancelled row delete.
            if unlisted:
                _forget_deleted_folder(self._config, name, folder)
            lock.release()
            # Only after the release: discard_lock keeps an entry a queued waiter still needs.
            if discard_entry:
                self._search_store.discard_lock(name)
        return CollectionDeleteOutcome(name)

    async def _unlist_and_drop(self, name: str, folder: str, namespace: str) -> None:
        """Take *folder* off the config lists, then drop the chunk table of *name*; call under its lock.

        A failure, and a cancellation during the drop, put the folder back: the list entry of a folder without a row is
        all a repeat of the delete can find.
        """
        restore_config_lists = _drop_path_from_config(self._config, folder)
        if restore_config_lists is not None:
            try:
                self._save_config()
            except Exception as exc:
                restore_config_lists()
                logger.exception("Failed to persist collection change to the config file")
                raise ServiceError(ServiceErrorKind.CONFIG_PERSIST_FAILED) from exc
        # With or without a row: a configured folder's leftover table goes too. An unstorable name has no table.
        if not is_valid_collection_name(name):
            return
        try:
            # KeyError: there is no table.
            with contextlib.suppress(KeyError):
                await self._search_store.drop_collection(name, namespace=namespace, _locked_by_caller=True)
        except BaseException as exc:
            if restore_config_lists is not None:
                restore_config_lists()
                self._save_config_after_rollback("collection drop failure")
            if not isinstance(exc, Exception):
                raise
            logger.exception("Failed to drop collection %s", name)
            raise ServiceError(ServiceErrorKind.COLLECTION_DROP_FAILED) from exc

    async def _authorize_delete(self, name: str, caller: AuthIdentity) -> _DeleteTarget | None:
        """The delete rules, in order: visibility, pinned-only, admin.  ``None``: *caller* does not see *name*."""
        paths = configured_collection_paths(self._config)
        try:
            visible, meta = await lookup_visible(self._search_store, name, caller.namespace, configured=name in paths)
        except Exception as exc:
            logger.exception("Reading the metadata of collection %r failed", name)
            raise ServiceError(ServiceErrorKind.METADATA_STORE_ERROR) from exc
        if not visible:
            return None
        folder = paths.get(name, "")
        listed = folder in _resolved_paths(self._config.collections)
        if not listed and folder in _resolved_paths(self._config.pinned_collections):
            raise ServiceError(
                ServiceErrorKind.COLLECTION_CONFLICT,
                f"Collection {name!r} is pinned-only; remove it from "
                "'pinned_collections' in config before deleting.",
            )
        if listed and not caller.admin:
            raise ServiceError(ServiceErrorKind.ADMIN_REQUIRED)
        return _DeleteTarget(folder, meta)

    def _refuse_while_written(self, name: str, namespace: str) -> None:
        """Raise ``COLLECTION_IN_USE`` if a job or a job-less writer may still write *name*; call under its lock.

        Holding the lock alone is not enough: no job holds it for its whole run, so the job store is the authoritative
        signal (also for a folder without a row, whose first ingest creates the table and row).  The check must run under
        the lock: an ingest that held the lock while the delete waited turns ``RUNNING`` and releases it.  No job can
        re-create the collection after the check, because every route that creates a writing job takes this lock first,
        and every writer without a job (an MCP ingest, a collection sync) registers under it in
        ``SearchStore.collection_writer``.
        """
        job = self._job_store.find_active_collection_job(name, namespace)
        if job is not None:
            logger.warning(
                "Delete of collection %r refused: %s %s is %s (job namespace=%s, caller namespace=%s)",
                name,
                type(job).__name__,
                job.job_id,
                job.status.value,
                job.namespace,
                namespace,
            )
            raise ServiceError(ServiceErrorKind.COLLECTION_IN_USE, collection_job_in_progress_detail(job, namespace))
        if self._search_store.has_active_writer(name):
            logger.warning(
                "Delete of collection %r refused: an MCP ingest or a collection sync is writing the collection", name
            )
            raise ServiceError(ServiceErrorKind.COLLECTION_IN_USE, COLLECTION_WRITER_IN_PROGRESS_DETAIL)

    def _save_config(self) -> None:
        """Persist the config lists; an app without a config file path keeps them in memory only."""
        if self._config_path is not None:
            save_config(self._config, self._config_path)

    def _save_config_after_rollback(self, reason: str) -> None:
        """Best-effort config save after an in-memory rollback; a failure is logged so the caller's error survives."""
        try:
            self._save_config()
        except Exception:
            logger.exception("Failed to rollback config after %s", reason)
