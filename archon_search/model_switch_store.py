"""The store's model switch: replace every vector of a collection by another model's, all or nothing (C3).

``SearchStore`` owns one :class:`ModelSwitchStore` (``store.model_switch``). LanceDB cannot commit the chunk table and
the collection row together, so a switch tags the table version, replaces the vectors in one commit, writes the row and
drops the tag. The tag names the job and the promoting row write clears the row's ``reindex_job_id``, so one rule holds
after any failed or interrupted switch (:meth:`ModelSwitchStore.settle`): while the row still points to the tag's job,
the tagged version is restored; otherwise the switch landed and the table stays as it is.

A switch that can neither be restored nor dropped quarantines its collection: its reads and writes are refused, so the
tag and the row's job pointer stay as they are for the next start's ``settle``.

Between the two commits the vectors and the row disagree on the model, so every reader that pairs them runs its read
through :meth:`ModelSwitchStore.read_consistent`.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING
from uuid import uuid4

from archon_search.lance_session import list_all_table_names
from archon_search.store_filters import _where_eq

if TYPE_CHECKING:
    import lancedb
    import numpy as np

    from archon_search.collection_meta import CollectionMeta
    from archon_search.store import SearchStore

logger = logging.getLogger(__name__)

#: Restore point of a running switch; the job id follows.
SWITCH_TAG_PREFIX = "archon-switch-"
#: Keeps the version ``read_chunk_texts`` reads from being pruned under it.
READ_TAG_PREFIX = "archon-read-"

_TEXT_BATCH_SIZE = 512


@dataclass(frozen=True, slots=True)
class ChunkText:
    chunk_id: str
    text: str


@dataclass(frozen=True)
class Promotion:
    """What a landed switch writes on the collection row."""

    job_id: str
    target_model: str
    centroid: list[float] | None
    centroid_sum: list[float] | None


class ModelSwitchStore:
    """Reads the saved texts of a collection and switches its vectors to another model.

    A job must hold the collection's ``reindex_job_id`` pointer to switch, and nothing else may write the collection's
    chunks between the read of the texts and the switch.
    """

    def __init__(self, store: SearchStore) -> None:
        self._store = store
        # Per casefolded name, as the collection locks: see ``switch_sequence``.
        self._sequences: dict[str, int] = {}
        # Set when the running switch or restore of a casefolded name ends; no entry while none runs.
        self._switch_ended: dict[str, asyncio.Event] = {}
        # Casefolded names marked by ``mark_rebuilding``. In memory only: a restart has no rebuild running.
        self._rebuilding: set[str] = set()
        # Casefolded names whose switch could not be undone. In memory only: the next start settles them again.
        self._quarantined: set[str] = set()
        self._in_place_migrations = 0

    def mark_rebuilding(self, collection: str) -> None:
        """Refuse every chunk write of *collection* from now on; metadata edits and reads keep working.

        The caller holds ``lock_for(collection)``, so no chunk writer is past its check and still writing: a delete,
        a prune, a metadata reindex and a rewrite migration register nowhere else.

        Raises:
            CollectionLockNotHeldError: if ``lock_for(collection)`` is not held.
        """
        if not self._store.lock_for(collection).locked():
            # Lazy: store.py imports this module.
            from archon_search.store import CollectionLockNotHeldError

            raise CollectionLockNotHeldError(f"mark_rebuilding: lock_for({collection!r}) is not held")
        self._rebuilding.add(collection.casefold())

    def clear_rebuilding(self, collection: str) -> None:
        self._rebuilding.discard(collection.casefold())

    def refuses_writes(self, collection: str) -> bool:
        """The one admission question: whether *collection* takes no chunk write now.

        A caller that creates a job before it writes asks it under the collection lock, before the job exists.
        """
        return collection.casefold() in self._rebuilding or self.is_quarantined(collection)

    def refuses_any_writes(self) -> bool:
        """Whether some collection refuses writes: an in-place migration touches every table."""
        return bool(self._rebuilding or self._quarantined)

    def is_quarantined(self, collection: str) -> bool:
        """Whether *collection* takes neither a read of its chunks or vectors nor any write, metadata edits included."""
        return collection.casefold() in self._quarantined

    def has_quarantined(self) -> bool:
        return bool(self._quarantined)

    def refuse_quarantined(self, collection: str) -> None:
        """Raise ``StoreQuarantinedError`` if *collection* is quarantined."""
        if self.is_quarantined(collection):
            # Lazy: store.py imports this module.
            from archon_search.store import StoreQuarantinedError

            raise StoreQuarantinedError

    def lift_quarantine(self, collection: str) -> None:
        """For a collection whose chunk table is gone: there is nothing left to restore."""
        self._quarantined.discard(collection.casefold())

    @contextmanager
    def in_place_migration(self) -> Iterator[None]:
        """Report an in-place migration as running for the block (``SearchStore.apply_in_place_migrations``)."""
        self._in_place_migrations += 1
        try:
            yield
        finally:
            self._in_place_migrations -= 1

    def is_migrating_in_place(self) -> bool:
        """Whether an in-place migration is running. It creates no job, takes no lock and touches every table, so a
        model change asks here, with no ``await`` between the answer and ``mark_rebuilding``."""
        return self._in_place_migrations > 0

    def switch_sequence(self, collection: str) -> int:
        """Odd while a switch or a restore of *collection* is running, and larger after each one than before it.

        A reader that finds the same even number before and after its read saw no switch.
        """
        return self._sequences.get(collection.casefold(), 0)

    def switch_sequences(self) -> dict[str, int]:
        """The sequence of every collection that has switched, to hand to :meth:`switched_since` later."""
        return dict(self._sequences)

    def switched_since(self, collection: str, sequences: dict[str, int]) -> bool:
        """Whether a row of *collection* read just after *sequences* were taken may name another model by now: a switch
        was running then, or one has started since."""
        then = sequences.get(collection.casefold(), 0)
        return then % 2 == 1 or self.switch_sequence(collection) != then

    @contextmanager
    def _running(self, collection: str) -> Iterator[None]:
        """Keep ``switch_sequence`` odd for the block; inside a running switch it changes nothing."""
        key = collection.casefold()
        start = self._sequences.get(key, 0)
        if start % 2:
            yield
            return
        self._sequences[key] = start + 1
        ended = self._switch_ended[key] = asyncio.Event()
        try:
            yield
        finally:
            self._sequences[key] = start + 2
            del self._switch_ended[key]
            ended.set()

    async def read_consistent[T](self, collection: str, read: Callable[[], Awaitable[T]]) -> T:
        """Return ``await read()`` from a run that no switch or restore of *collection* overlapped.

        Waits out a running one first, and calls *read* again when one ran meanwhile, dropping that run's result or
        exception. So *read* must be safe to repeat and must span everything that has to be of one model: the row read,
        the query embedding and the last chunk read.

        Raises ``StoreQuarantinedError``, without calling *read* again, once *collection* is quarantined: a failed
        restore ends the running switch too, with the vectors and the row still disagreeing.
        """
        key = collection.casefold()
        while True:
            while (ended := self._switch_ended.get(key)) is not None:
                await ended.wait()
            self.refuse_quarantined(collection)
            before = self._sequences.get(key, 0)
            try:
                result = await read()
            except Exception:
                self.refuse_quarantined(collection)
                if self._sequences.get(key, 0) == before:
                    raise
                logger.info("A read of %r that crossed a model switch failed; reading again", collection, exc_info=True)
            else:
                self.refuse_quarantined(collection)
                if self._sequences.get(key, 0) == before:
                    return result

    async def read_consistent_each[T](self, collections: Sequence[str], read: Callable[[], Awaitable[T]]) -> T:
        """:meth:`read_consistent` nested once per name, for a *read* that pairs several collections with their rows."""
        for collection in collections:
            read = partial(self.read_consistent, collection, read)
        return await read()

    @asynccontextmanager
    async def _exclusive(self, collection: str) -> AsyncIterator[None]:
        """Hold the index lock and then the collection lock, however long the wait: no compaction and no write of the
        collection commits inside the block."""
        async with self._store.index_maintenance(collection), self._store.lock_for(collection):
            yield

    async def read_chunk_texts(
        self, collection: str, namespace: str, *, batch_size: int = _TEXT_BATCH_SIZE
    ) -> AsyncIterator[list[ChunkText]]:
        """Yield the saved text of every distinct ``chunk_id``, in batches of at most *batch_size*.

        All batches come from the table version current at the first one, whatever compaction or pruning runs between
        them. Close the iterator (``contextlib.aclosing``) when leaving it early: it holds a tag on that version.

        Raises:
            CollectionOwnershipError: if *namespace* may not access *collection*.
        """
        self._store._validate_collection(collection)
        db = self._store._require_connected()
        await self._store._require_collection_access(db, collection, namespace)
        tag = READ_TAG_PREFIX + uuid4().hex
        # Compaction between reading the version and tagging it could prune it.
        async with self._store.index_maintenance(collection):
            if collection not in await list_all_table_names(db):
                return
            table = await db.open_table(collection)
            # A collection has one rebuild at a time, so a read tag already there was left by a crash.
            await self._drop_tags(table, READ_TAG_PREFIX)
            version = await table.version()
            await table.tags.create(tag, version)
        try:
            await table.checkout(version)
            seen: set[str] = set()
            batches = await table.query().select(["chunk_id", "text"]).to_batches(max_batch_length=batch_size)
            async for batch in batches:
                texts: list[ChunkText] = []
                for chunk_id, text in zip(batch.column("chunk_id").to_pylist(), batch.column("text").to_pylist()):
                    if chunk_id not in seen:
                        seen.add(chunk_id)
                        texts.append(ChunkText(chunk_id, text))
                if texts:
                    yield texts
        finally:
            await self._drop_tag(table, tag)

    async def switch_model(
        self, collection: str, chunk_ids: Sequence[str], vectors: np.ndarray, promotion: Promotion
    ) -> bool:
        """Replace the vectors of *collection* and promote its row; return whether the new model is in use.

        *chunk_ids* names every distinct ``chunk_id`` of the table once. *vectors* is a float32 matrix whose row ``i``
        is the new vector of every table row stored under ``chunk_ids[i]``; packed (C-contiguous) it is written without
        being copied first. Nothing changes unless the row points to ``promotion.job_id``. Waits for the collection
        lock without a time limit.

        Raises:
            Exception: only when a failed switch could not be put back either, or its restore point could not be dropped
                while the row still points to the job. The tag and the row's job pointer are then kept, so a later
                ``settle`` can restore the old vectors, and the collection is quarantined.
        """
        self._store._validate_collection(collection)
        db = self._store._require_connected()
        async with self._exclusive(collection):
            with self._running(collection):
                landed = await self._switch_locked(db, collection, chunk_ids, vectors, promotion)
        if landed and chunk_ids:
            # Lazy: store.py imports this module.
            from archon_search.store import refresh_fts

            try:
                await refresh_fts(self._store, collection)
            except Exception:  # auxiliary: the switch has landed and search scans the unindexed rows
                logger.warning("Full-text refresh after the model switch of %r failed", collection, exc_info=True)
        return landed

    async def _switch_locked(
        self,
        db: lancedb.AsyncConnection,
        collection: str,
        chunk_ids: Sequence[str],
        vectors: np.ndarray,
        promotion: Promotion,
    ) -> bool:
        row = await self._row_of_job(db, collection, promotion.job_id)
        if row is None:
            logger.error("Collection %r does not point to job %s; model not switched", collection, promotion.job_id)
            return False
        table = await db.open_table(collection) if collection in await list_all_table_names(db) else None
        row_count = 0 if table is None else await table.count_rows()
        tag = SWITCH_TAG_PREFIX + promotion.job_id
        try:
            if table is not None and row_count:
                await table.tags.create(tag, await table.version())
                await self._commit_vectors(table, chunk_ids, vectors, row_count)
            await self._write_promoted_row(db, row, promotion)
        except Exception:
            logger.warning("Model switch of collection %r failed", collection, exc_info=True)
            await self._settle_locked(db, collection)
            # The write may have failed after the row landed: the pointer tells.
            return await self._row_of_job(db, collection, promotion.job_id) is None
        if table is not None and row_count:
            await self._drop_tag(table, tag)
        return True

    async def _commit_vectors(
        self, table: lancedb.AsyncTable, chunk_ids: Sequence[str], vectors: np.ndarray, row_count: int
    ) -> None:
        """Replace the vectors in one table version; every one of the *row_count* rows must get one."""
        import pyarrow as pa

        if vectors.ndim != 2 or vectors.dtype != "float32":
            raise ValueError(f"expected a 2-D float32 matrix, got {vectors.ndim}-D {vectors.dtype}")
        source = pa.table(
            {
                "chunk_id": pa.array(chunk_ids, pa.utf8()),
                # Arrow wraps the matrix's own buffer when its rows are packed.
                "vector": pa.FixedSizeListArray.from_arrays(pa.array(vectors.reshape(-1)), vectors.shape[1]),
            }
        )
        # A source with only these two columns leaves every other column of a matched row as it is.
        result = await table.merge_insert("chunk_id").when_matched_update_all().execute(source)
        if result.num_updated_rows != row_count:
            raise RuntimeError(f"the new vectors cover {result.num_updated_rows} of {row_count} rows")

    async def _write_promoted_row(
        self, db: lancedb.AsyncConnection, row: CollectionMeta, promotion: Promotion
    ) -> None:
        """Make the target model the row's active one and clear the job pointer; the caller holds the lock."""
        promoted = replace(
            row,
            active_embedding_model=promotion.target_model,
            pending_embedding_model=None,
            needs_reindex=False,
            reindex_job_id=None,
            centroid=promotion.centroid,
            centroid_sum=promotion.centroid_sum,
            mutations_since_recompute=0,
            # The old model's description vector must not route against the new one; the flag lets the next
            # recompute make a new one when its embedder has the target model.
            needs_recompute=row.needs_recompute or row.description_embedding is not None,
            description_embedding=None,
        )
        await self._store._do_write_meta_unlocked(db, row.name, promoted)

    async def settle(self, collection: str) -> bool:
        """Finish an interrupted switch of *collection*: restore the old vectors, or keep the new ones if it landed.

        Returns True when it kept a landed switch: the full-text index may then not cover the new rows, and the caller
        decides when to run ``refresh_fts``. A collection without a switch tag is left as it is.

        Raises:
            Exception: when the old vectors could not be restored, or the restore point of a switch the row still points
                to could not be dropped: it would restore again over later writes. The collection is then quarantined;
                a settle that succeeds lifts it.
        """
        self._store._validate_collection(collection)
        db = self._store._require_connected()
        async with self._exclusive(collection):
            return await self._settle_locked(db, collection)

    async def settle_interrupted_switches(self) -> list[str]:
        """:meth:`settle` every collection whose row has a reindex pointer, and return those that kept a landed switch.

        Server startup only (never the installer or eval), right after ``connect()`` and before the startup migrations
        and any request: a restore after a migration would drop the columns it added. A collection that cannot be
        settled stays quarantined and does not stop the others.
        """
        rows = await self._store.get_all_collections_meta()
        kept: list[str] = []
        for name in dict.fromkeys(row.name for row in rows if row.reindex_job_id is not None):
            try:
                if await self.settle(name):
                    kept.append(name)
            except Exception as exc:  # noqa: BLE001 — ``settle`` logged the traceback of a quarantine
                logger.warning("Could not settle the model switch of %r at startup: %s", name, type(exc).__name__)
        return kept

    async def _settle_locked(self, db: lancedb.AsyncConnection, collection: str) -> bool:
        try:
            if collection not in await list_all_table_names(db):
                return False
            kept_landed = False
            table = await db.open_table(collection)
            for tag, ref in (await table.tags.list()).items():
                if not tag.startswith(SWITCH_TAG_PREFIX):
                    continue
                row = await self._row_of_job(db, collection, tag.removeprefix(SWITCH_TAG_PREFIX))
                written = await table.version() > ref["version"]
                if row is None:
                    kept_landed = kept_landed or written
                    await self._drop_tag(table, tag)
                    continue
                if written:
                    with self._running(collection):
                        await table.restore(tag)
                    logger.warning("Restored the vectors of collection %r from before its unfinished switch", collection)
                # Not ``_drop_tag``: with the row still pointing to the job, a tag that stays would restore again.
                await table.tags.delete(tag)
        except Exception:
            # No await since a restore ended, so no reader that waited for it runs before the mark.
            self._quarantined.add(collection.casefold())
            logger.exception(
                "Collection %r is quarantined: its unfinished model switch could not be undone. Its reads and writes "
                "answer store_busy until a restart restores it or the collection is deleted",
                collection,
            )
            raise
        self.lift_quarantine(collection)
        await self._drop_tags(table, READ_TAG_PREFIX)
        return kept_landed

    async def _row_of_job(
        self, db: lancedb.AsyncConnection, collection: str, job_id: str
    ) -> CollectionMeta | None:
        """The row of *collection* that points to *job_id*, in whatever namespace, or None."""
        table = await self._store._open_meta_table(db)
        if table is None:
            return None
        rows = await table.query().where(_where_eq("name", collection)).to_list()
        row = next((r for r in rows if r.get("reindex_job_id") == job_id), None)
        return None if row is None else self._store._row_to_meta(row)

    async def drop_leftover_tags(self, table: lancedb.AsyncTable) -> None:
        """Drop the restore points of *table*; only for a collection that takes writes, under its index and collection
        locks, so no switch is running."""
        await self._drop_tags(table, SWITCH_TAG_PREFIX)

    async def _drop_tags(self, table: lancedb.AsyncTable, prefix: str) -> None:
        for tag in await table.tags.list():
            if tag.startswith(prefix):
                await self._drop_tag(table, tag)

    async def _drop_tag(self, table: lancedb.AsyncTable, tag: str) -> None:
        """For a tag no row can restore from: it only pins a version on disk, so failing to drop it fails nothing."""
        try:
            await table.tags.delete(tag)
        except Exception:
            logger.warning("Could not drop the version tag %s", tag, exc_info=True)
