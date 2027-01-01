"""``CollectionRegistryService``: the one place the rules of adding and removing a collection live, the admin rule
included.

Nothing here imports a transport: a failure is a :class:`ServiceError`, and "not visible" is a ``None`` result.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from archon_search._path_safety import (
    PathUnsafeError,
    unsafe_path_detail,
    validate_ingest_source,
)
from archon_search.collection_meta import CollectionMeta
from archon_search.config import save_config
from archon_search.services.collection_lock import acquire_collection_lock
from archon_search.services.collection_runtime import IngestOutcome, JobIngest
from archon_search.services.collections_service import (
    lookup_visible,
    supported_model_dimension,
)
from archon_search.services.ingest_command import IngestCommand, ResolvedIngest
from archon_search.services.service_error import ServiceError, ServiceErrorKind
from archon_search.store import (
    STORE_SCHEMA_VERSION,
    CollectionOwnershipError,
    is_valid_collection_name,
    other_spelling_in,
)
from archon_search.sync import (
    AddRefusal,
    added_collection_name,
    configured_collection_paths,
    forget_folder_name,
    manifest_remove_entry,
    record_folder_names,
    reserve_configured_names,
    sync_manifest_path,
)
from archon_search.types import IngestJob, JobStatus

if TYPE_CHECKING:
    from archon_search._path_safety import IngestPathPolicy
    from archon_search._types import IngestedBy
    from archon_search.config import SearchConfig
    from archon_search.jobs.store import JobStore
    from archon_search.progress import IndexingStateStore
    from archon_search.services.authz import AuthIdentity
    from archon_search.services.collection_runtime import (
        CollectionRuntime,
        IngestSlot,
        PendingIngest,
    )
    from archon_search.store import SearchStore
    from archon_search.sync import SearchCollectionSync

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
#: Refusals of an add: the folder is in a config list, or its collection name cannot be taken.
COLLECTION_REGISTERED_DETAIL: Final[str] = "collection already registered"
COLLECTION_NAME_REGISTERED_DETAIL: Final[str] = "collection name already registered"
ADD_REFUSAL_DETAILS: Final[dict[AddRefusal, str]] = {
    AddRefusal.NAME_TAKEN: COLLECTION_NAME_REGISTERED_DETAIL,
    AddRefusal.NAME_INVALID: "the folder's collection name is not valid or is longer than 64 characters",
}


def collection_job_in_progress_detail(job: IngestJob, namespace: str) -> str:
    """The detail refusing a write to the collection of *job*, which may still write it, for a caller in *namespace*.

    The job id appears only when *job* belongs to *namespace*.
    """
    if job.namespace == namespace:
        return COLLECTION_JOB_IN_PROGRESS_DETAIL_TEMPLATE.format(job_id=job.job_id)
    return COLLECTION_JOB_IN_PROGRESS_DETAIL


@dataclass(frozen=True, slots=True)
class CollectionAddCommand:
    """What an adapter asks of ``CollectionRegistryService.add``."""

    #: As the caller typed it.
    path: str
    ingested_by: IngestedBy
    #: ``None``: the server's default model.
    embedding_model: str | None = None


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


@contextlib.contextmanager
def _log_lock_refusal(name: str) -> Iterator[None]:
    """Log the refusal of an add or delete whose collection lock was not free in time."""
    try:
        yield
    except ServiceError:
        logger.warning("Add or delete of collection %r refused: the collection lock was not free in time", name)
        raise


class CollectionRegistryService:
    """Adds a folder as a collection, and removes a collection: its folder list entry, chunk table, metadata row and
    recorded progress. An added folder is watched, a removed one no longer."""

    def __init__(
        self,
        search_store: SearchStore,
        config: SearchConfig,
        state_store: IndexingStateStore,
        job_store: JobStore,
        *,
        config_path: Path | None = None,
        path_policy: IngestPathPolicy | None = None,
        runtime: CollectionRuntime | None = None,
        collection_sync: SearchCollectionSync | None = None,
    ) -> None:
        self._search_store = search_store
        self._config = config
        self._state_store = state_store
        self._job_store = job_store
        self._config_path = config_path
        self._path_policy = path_policy
        self._runtime = runtime
        self._collection_sync = collection_sync

    async def add(self, command: CollectionAddCommand, caller: AuthIdentity) -> IngestJob:
        """Add the folder to the collection list and start its first ingest; return the ingest job.

        With watching on, a directory is watched: its changes are held until that ingest ends and then synced
        (:meth:`_index_added_folder`).

        A refusal, a failure and a cancellation take back the folder's list entry, name, stub row, job and watch entry.

        Raises ``ServiceError``: ``ADMIN_REQUIRED``, ``INGEST_BUSY``, ``VALIDATION`` (unsupported model),
        ``PATH_UNSAFE``, ``COLLECTION_CONFLICT`` (folder registered, name taken or not valid),
        ``CONFIG_PERSIST_FAILED``, ``STORE_BUSY`` (the collection lock was not free in time) or ``ADD_FAILED``.
        """
        if not caller.admin:
            raise ServiceError(ServiceErrorKind.ADMIN_REQUIRED)
        runtime, path_policy, sync = self._runtime, self._path_policy, self._collection_sync
        if runtime is None or path_policy is None or sync is None:
            raise RuntimeError(
                "adding a collection needs the server runtime, the ingest path policy and the collection sync"
            )
        # Before any validation: a refused add reads nothing and writes nothing.
        slot = runtime.reserve_ingest_slot()
        if slot is None:
            raise ServiceError(ServiceErrorKind.INGEST_BUSY)
        try:
            return await self._add_in_slot(command, caller, runtime, path_policy, sync, slot)
        finally:
            slot.release_unless_attached()

    async def _add_in_slot(
        self,
        command: CollectionAddCommand,
        caller: AuthIdentity,
        runtime: CollectionRuntime,
        path_policy: IngestPathPolicy,
        sync: SearchCollectionSync,
        slot: IngestSlot,
    ) -> IngestJob:
        """:meth:`add` after the slot is reserved; *slot* passes to the ingest task it starts."""
        # The model the collection will pin, checked first: an unsupported default must not leave a stub row.
        model = command.embedding_model if command.embedding_model is not None else self._config.embedding_model
        await supported_model_dimension(model)
        try:
            resolved = str(
                await asyncio.to_thread(validate_ingest_source, command.path, path_policy, admin=caller.admin)
            )
        except PathUnsafeError as exc:
            raise ServiceError(ServiceErrorKind.PATH_UNSAFE, unsafe_path_detail(exc.reason)) from exc

        name = await self._register_folder(resolved)

        lock: asyncio.Lock | None = None
        job: IngestJob | None = None
        stub_attempted = False
        watched = False
        try:
            # Taken before the stub write and then held for the ingest task, so no other write of this name interleaves.
            with _log_lock_refusal(name):
                lock = await acquire_collection_lock(self._search_store, name)
            # An ingest may have stored the name since the first read; its row must not be overwritten by the stub.
            # A table without a row counts too when its name differs only in letter case.
            row_names, table_names = await self._stored_names()
            if name in row_names or other_spelling_in(name, row_names, table_names) is not None:
                raise ServiceError(ServiceErrorKind.COLLECTION_CONFLICT, COLLECTION_NAME_REGISTERED_DETAIL)
            # A new collection starts with no graph data, also before it has any content.
            try:
                await self._search_store.drop_orphan_graph(name)
            except Exception:
                logger.warning("Failed to remove old graph data of collection %s; adding it anyway", name, exc_info=True)
            stub_attempted = True
            await self._search_store.update_collection_meta(
                CollectionMeta(
                    name=name,
                    namespace=caller.namespace,
                    active_embedding_model=model,
                    schema_version=STORE_SCHEMA_VERSION,
                ),
                _locked_by_caller=True,
            )
            job = self._job_store.create(namespace=caller.namespace, collection=name)
            # Under the lock, so no delete interleaves; the observer starts in the background work.
            watched = runtime.watch(name, resolved)
            ingest = runtime.run_ingest(
                JobIngest(
                    job_id=job.job_id,
                    namespace=caller.namespace,
                    ingest=ResolvedIngest(
                        IngestCommand(
                            collection=name, ingested_by=command.ingested_by, path_kind="any", path=command.path
                        ),
                        resolved,
                    ),
                    cancel_if_unstarted=True,
                ),
                lock,
                collect_files=True,
            )
            work = self._index_added_folder(runtime, sync, ingest, name, resolved, model, watched)
            try:
                runtime.start_tracked(slot, work, ingest=ingest)
            except BaseException:
                work.close()
                # It may have taken the slot before it failed.
                slot.release()
                raise
        except BaseException as exc:
            # A cancellation too: take back what the add wrote, while the lock is still held.
            try:
                if watched:
                    runtime.unwatch(name)
                self._unregister_added_folder(resolved)
                if job is not None:
                    self._cancel_added_job(job.job_id)
                # The write may have failed after storing the row, which would refuse every later add of the name.
                if stub_attempted:
                    await self._delete_stub_row(name, caller.namespace)
            finally:
                if lock is not None:
                    lock.release()
                    # Only after the release: discard_lock keeps an entry a queued waiter still needs.
                    self._search_store.discard_lock(name)
            if isinstance(exc, ServiceError) or not isinstance(exc, Exception):
                raise
            logger.exception("Failed to start the first ingest of collection %s", name)
            raise ServiceError(ServiceErrorKind.ADD_FAILED) from exc
        return job

    async def _index_added_folder(
        self,
        runtime: CollectionRuntime,
        sync: SearchCollectionSync,
        ingest: PendingIngest,
        name: str,
        resolved: str,
        model: str,
        watched: bool,
    ) -> None:
        """The background work of an add, which holds the collection lock until *ingest* releases it.

        A *watched* folder's observer starts and its file times are taken before the ingest, so a change made meanwhile
        is either read by the ingest or differs from the record written after it, which the watcher's sync on release
        then finds. Nothing that fails around the ingest fails it.
        """
        snapshot: dict[str, float] = {}
        if watched:
            try:
                watched = await runtime.start_watch(name)
            except Exception:
                logger.warning("Could not watch the folder of collection %s", name, exc_info=True)
                watched = False
        if watched:
            try:
                snapshot = await sync.snapshot_folder(Path(resolved))
            except Exception:
                logger.warning("Could not take the file times of collection %s", name, exc_info=True)

        outcome: IngestOutcome | None = None
        try:
            outcome = await ingest
            # No await from here to the release: no delete or re-add falls between the check, the record and the release.
            if watched and configured_collection_paths(self._config).get(name) == resolved:
                try:
                    sync.record_added_folder(
                        name,
                        done=outcome.done,
                        model=model,
                        snapshot=snapshot,
                        ingested_files=outcome.ingested_files,
                    )
                except Exception:
                    logger.warning("Could not record the indexing state of collection %s", name, exc_info=True)
        finally:
            # Also when the ingest raised: a held entry would ignore every later change.
            if watched:
                try:
                    runtime.release_watch(name, sync=outcome is not None and outcome.done)
                except Exception:
                    logger.warning("Could not release the watch of collection %s", name, exc_info=True)

    async def _register_folder(self, resolved: str) -> str:
        """Put the folder on the collection list, save the config and record its collection name; return the name."""
        config = self._config
        if resolved in _resolved_paths(config.collections + config.pinned_collections):
            raise ServiceError(ServiceErrorKind.COLLECTION_CONFLICT, COLLECTION_REGISTERED_DETAIL)
        row_names, table_names = await self._stored_names()

        # No await from here to the name record: a concurrent add sees this one in the config and the record.
        current = configured_collection_paths(config)
        # Checked again: another add may have registered the path during the read above.
        if resolved in current.values():
            raise ServiceError(ServiceErrorKind.COLLECTION_CONFLICT, COLLECTION_REGISTERED_DETAIL)
        name = added_collection_name(config, resolved, row_names, table_names)
        if isinstance(name, AddRefusal):
            raise ServiceError(ServiceErrorKind.COLLECTION_CONFLICT, ADD_REFUSAL_DETAILS[name])
        # Before the list changes, the current folders' names: a lost or never-written record renames none of them.
        record_folder_names(config.db_path, {path: held for held, path in current.items()})
        # A folder that left the config before it was stored may have left progress under this name.
        _clear_recorded_progress(self._state_store, name)
        config.collections.append(resolved)
        try:
            self._save_config()
        except Exception as exc:
            config.collections.remove(resolved)
            logger.exception("Failed to persist collection change to the config file")
            raise ServiceError(ServiceErrorKind.CONFIG_PERSIST_FAILED) from exc
        record_folder_names(config.db_path, {resolved: name})
        # Reserved from here, but the caller takes the lock and writes the stub row later: until then nothing is stored,
        # so a non-``default`` ingest of this name (the adding admin's namespace included) is refused.
        reserve_configured_names(self._search_store, self._config)
        return name

    async def _stored_names(self) -> tuple[set[str], set[str]]:
        """The names with a meta row (all namespaces; a name is global) and the table names; ``ADD_FAILED`` if they
        cannot be read."""
        try:
            row_names = {meta.name for meta in await self._search_store.get_all_collections_meta()}
            return row_names, set(await self._search_store.table_names())
        except Exception as exc:
            logger.exception("Failed to read the stored collection names for an add")
            raise ServiceError(ServiceErrorKind.ADD_FAILED) from exc

    def _cancel_added_job(self, job_id: str) -> None:
        """Best-effort: end the never-started job of a failed add as ``CANCELLED``, which no retry picks up."""
        try:
            self._job_store.transition(job_id, {JobStatus.PENDING}, JobStatus.CANCELLED)
        except Exception:
            logger.exception("Failed to cancel job %s of a failed add", job_id)

    async def _delete_stub_row(self, name: str, namespace: str) -> None:
        """Best-effort: delete the stub row of a failed add."""
        try:
            await self._search_store.delete_collection_meta(name, namespace)
        except Exception:
            logger.exception("Failed to rollback meta of collection %s", name)

    def _unregister_added_folder(self, resolved: str) -> None:
        """Take a failed add's folder off the list and forget its name; the config is saved best-effort.

        A concurrent delete may have removed the entry already. The name stays while the config still holds the path.
        """
        config = self._config
        if resolved in config.collections:
            config.collections.remove(resolved)
        if resolved not in _resolved_paths(config.collections + config.pinned_collections):
            forget_folder_name(config.db_path, resolved)
        reserve_configured_names(self._search_store, self._config)
        self._save_config_after_rollback("a failed add")

    async def delete(self, command: CollectionDeleteCommand, caller: AuthIdentity) -> CollectionDeleteOutcome | None:
        """Delete the collection; ``None``: *caller* does not see it.

        A refusal changes nothing, and the rules are applied again under the collection lock.  A delete that fails part
        way is finished by the same delete.  The files on disk stay, and their folder is no longer watched.

        Raises ``ServiceError``: ``COLLECTION_CONFLICT`` (a pinned-only folder), ``ADMIN_REQUIRED`` (a folder of the
        collection list, caller not an admin), ``STORE_BUSY`` (the collection lock was not free in time),
        ``COLLECTION_IN_USE`` (a job or a job-less writer may still write), ``CONFIG_PERSIST_FAILED``,
        ``COLLECTION_DROP_FAILED`` or ``METADATA_STORE_ERROR``.
        """
        name = command.collection
        if await self._authorize_delete(name, caller) is None:
            return None
        with _log_lock_refusal(name):
            lock = await acquire_collection_lock(self._search_store, name)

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
                if self._runtime is not None:
                    self._runtime.unwatch(name)
            lock.release()
            # Only after the release: discard_lock keeps an entry a queued waiter still needs.
            if discard_entry:
                self._search_store.discard_lock(name)
        return CollectionDeleteOutcome(name)

    async def _unlist_and_drop(self, name: str, folder: str, namespace: str) -> None:
        """Take *folder* off the config lists, then drop the graph tables and chunk table of *name*; call under its lock.

        A failure, and a cancellation during a drop, put the folder back: the list entry of a folder without a row is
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
            reserve_configured_names(self._search_store, self._config)
        # With or without a row: a configured folder's leftover table goes too. An unstorable name has no table.
        if not is_valid_collection_name(name):
            return
        try:
            # The graph goes first: its removal is part of the delete, so a failure fails it.
            await self._search_store.drop_collection_graph(name)
            # KeyError: there is no table.
            with contextlib.suppress(KeyError):
                try:
                    await self._search_store.drop_collection(name, namespace=namespace, _locked_by_caller=True)
                except CollectionOwnershipError:
                    # Stored only in another letter case: nothing of this name to drop, the folder is just delisted.
                    if await self._search_store.other_spelling(name) is None:
                        raise
        except BaseException as exc:
            if restore_config_lists is not None:
                restore_config_lists()
                reserve_configured_names(self._search_store, self._config)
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
